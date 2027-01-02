#!/usr/bin/env python3
"""Test and tune the algorithms on past news, in a database of its own.

    python scripts/backtest.py init                     create the database
    python scripts/backtest.py import --from 2026-07-01 copy articles of the live one
    python scripts/backtest.py fetch --from 2026-09-01 --to 2026-10-01
    python scripts/backtest.py analyze --max-tokens 300000
    python scripts/backtest.py prices                   download daily prices
    python scripts/backtest.py run --set threshold=0.5  score past predictions
    python scripts/backtest.py tune --grid threshold=0.4,0.5,0.6
    python scripts/backtest.py verify --set threshold=0.5
    python scripts/backtest.py signals                  what the strategies would trade next
    python scripts/backtest.py strategies               trading strategies, alone and with news
    python scripts/backtest.py portfolios --year 2026  compare listed strategy ETFs with benchmarks

The live database is only read, by ``import``. Only ``analyze`` costs tokens.
``--json`` prints one JSON document on stdout. Exit codes: 0 done, 1 failed,
2 wrong usage. Guide: docs/technical/BACKTESTING.md
"""
import argparse
import json
import logging
import os
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import and_, create_engine, func, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError

from src.config.settings import settings
from src.utils.script_logging import configure_script_logging

logger = logging.getLogger("backtest")

SUFFIX = "_backtest"
# Next to the other logs: shared between host and containers, not in Git
EXPERIMENT_LOG = PROJECT_ROOT / "logs" / "backtest" / "experiments.jsonl"

FETCH_TOPICS = ("business", "markets", "shares")
FETCH_PAUSE_SECONDS = 4.0  # Google answers faster requests with 429
FETCH_ATTEMPTS = 3
ANALYZE_BATCH = 20
PRICE_LEAD_DAYS = 420  # the trend needs 200 sessions before the first article
TREND_LEAD_DAYS = 300  # calendar days of 200 sessions, with holidays
BACKTEST_MARK = "themes_only"
# They create or migrate the database themselves, and only one may run at a time
DATA_COMMANDS = ("import", "fetch", "analyze", "prices")


class UsageError(Exception):
    """A request that cannot be carried out, with a message for the user."""


def _url(engine_url: str) -> URL:
    url = make_url(engine_url)
    return url.set(drivername="postgresql+psycopg") if url.drivername == "postgresql" else url


def _database_name(url: URL) -> str:
    return url.query.get("dbname") or url.database


def _with_database(url: URL, name: str) -> URL:
    if "dbname" in url.query:
        return url.update_query_dict({"dbname": name})
    return url.set(database=name)


def _reachable(url: URL) -> bool:
    engine = create_engine(url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


def live_url() -> URL:
    """The live database, also from the host, where the container's port is published."""
    url = _url(settings.database_url)
    if _reachable(url):
        return url
    for port in (os.environ.get("POSTGRES_PORT"), "5433", "5432"):
        if not port or not port.isdigit():
            continue
        published = URL.create(
            url.drivername, url.username, url.password, "127.0.0.1", int(port), _database_name(url))
        if _reachable(published):
            return published
    raise UsageError("the database is not reachable - start the stack with ./run.sh start")


def use_backtest_database(live: URL) -> URL:
    """Point every model and agent of this process to the backtest database.

    Has to run before src.models.database is imported, which creates the engine.
    """
    if "src.models.database" in sys.modules:
        raise RuntimeError("the database was opened before it was selected")
    name = _database_name(live)
    target = live if name.endswith(SUFFIX) else _with_database(live, name + SUFFIX)
    settings.database_url = target.render_as_string(hide_password=False)
    return target


def require_backtest_database() -> None:
    """Refuse to write anywhere else, whatever the settings say."""
    from src.models.database import engine

    with engine.connect() as connection:
        name = connection.scalar(text("select current_database()"))
    if not name.endswith(SUFFIX):
        raise RuntimeError(f"{name} is not a backtest database")


def lock_data():
    """Connection that holds the lock of the commands that change the data.

    An analysis during a fetch spends its budget on the days that are there
    already, and two analyses would pay for the same articles twice.
    """
    from src.models.database import engine

    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    if not connection.scalar(text("select pg_try_advisory_lock(hashtext('backtest-data'))")):
        connection.close()
        raise UsageError("another command is changing the backtest data - wait until it is done")
    return connection


def parse_day(value: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a date like 2026-07-31") from None


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("has to be at least 1")
    return number


# --- data -------------------------------------------------------------------

def cmd_init(args, live: URL, target: URL) -> dict:
    name = _database_name(target)
    admin = create_engine(live, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            exists = connection.scalar(text("select 1 from pg_database where datname = :n"), {"n": name})
            if not exists:
                quoted = connection.dialect.identifier_preparer.quote(name)
                connection.execute(text(f"CREATE DATABASE {quoted}"))
    finally:
        admin.dispose()
    require_backtest_database()

    from alembic import command
    from alembic.config import Config

    from src.models.database import Base, engine

    # Not from alembic.ini, whose logging section would replace the one of this script
    migrations = Config()
    migrations.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    command.upgrade(migrations, "head")
    import src.models  # noqa: F401 - registers the tables on Base
    Base.metadata.create_all(bind=engine)
    return {"database": name, "created": not exists}


def cmd_import(args, live: URL, target: URL) -> dict:
    """Copy articles with what was derived from them; known ones are kept.

    A fetched article has another id than the same one in the live database. Its
    analysis stays as well: the live one belongs to an id that is not copied.
    """
    from sqlalchemy.dialects.postgresql import insert

    from src.agents.entity_mapping_agent import _ATTEMPTS_KEY
    from src.models import (
        DataQualityScore,
        Entity,
        NewsEntityMapping,
        ProcessedNews,
        RawNews,
        SurpriseScore,
    )
    from src.models.database import engine

    # One snapshot: the running pipeline could add rows that belong to ones not read
    source = create_engine(live, isolation_level="REPEATABLE READ",
                           connect_args={"options": "-c default_transaction_read_only=on"})
    copied = {}
    try:
        with source.connect() as reader, engine.begin() as writer:
            window = [RawNews.published_at >= args.start]
            if args.end:
                window.append(RawNews.published_at < args.end)
            # As a query: a list of more than 65,535 ids exceeds what one statement can take
            ids = select(RawNews.news_id).where(*window)
            entities = select(NewsEntityMapping.entity_id).where(NewsEntityMapping.news_id.in_(ids))
            stored_as = {}  # id in the live database: id of the same article here
            steps = [
                (RawNews.__table__, RawNews.news_id.in_(ids)),
                (Entity.__table__, Entity.entity_id.in_(entities)),
                *((model.__table__, model.news_id.in_(ids)) for model in
                  (DataQualityScore, ProcessedNews, NewsEntityMapping, SurpriseScore)),
            ]
            for table, criterion in steps:
                rows = [dict(row) for row in reader.execute(select(table).where(criterion)).mappings()]
                if "news_id" in table.c and table is not RawNews.__table__:
                    rows = [row for row in rows if stored_as.get(row["news_id"]) == row["news_id"]]
                for row in rows:
                    if table is ProcessedNews.__table__ and row.get("llm_metadata"):
                        row["llm_metadata"].pop(_ATTEMPTS_KEY, None)  # the limit is for the live one
                    if table is DataQualityScore.__table__:
                        row["duplicate_of"] = stored_as.get(row["duplicate_of"])
                size = select(func.count()).select_from(table)
                before = writer.scalar(size)
                if rows:
                    writer.execute(insert(table).on_conflict_do_nothing(), rows)
                copied[table.name] = writer.scalar(size) - before
                if table is RawNews.__table__:
                    stored_as = _stored_ids(writer, rows)
    finally:
        source.dispose()
    other_id = sum(news_id != stored for news_id, stored in stored_as.items())
    return {"articles_in_window": len(stored_as), "known_under_another_id": other_id, "copied": copied}


def _stored_ids(connection, articles: list[dict]) -> dict:
    """Id under which each article is stored here; the address and the content are unique."""
    from src.models import RawNews

    by_id, by_url, by_content = set(), {}, {}
    for news_id, url, content in connection.execute(
            select(RawNews.news_id, RawNews.url, RawNews.content_hash)):
        by_id.add(news_id)
        by_url[url] = news_id
        if content:
            by_content[content] = news_id
    return {row["news_id"]: row["news_id"] if row["news_id"] in by_id
            else by_url.get(row["url"]) or by_content[row["content_hash"]] for row in articles}


def cmd_fetch(args, live: URL, target: URL) -> dict:
    """Headlines of Reuters from past days, through the search of Google News."""
    from src.agents import ingestion_agent
    from src.models.database import get_scoped_session

    end = args.end or datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    days = (end - args.start).days
    if days < 1:
        raise UsageError("--to has to be after --from")
    saved = failed = 0
    with get_scoped_session() as db:
        agent = ingestion_agent.IngestionAgent(db)
        # A bare headline must not replace an article that was collected live, and
        # with it discard an analysis that was paid for
        agent._update_article = lambda *_: False
        for number in range(days):
            day = args.start + timedelta(days=number)
            for topic in FETCH_TOPICS:
                if saved >= args.max_articles:
                    break
                query = quote_plus(f"site:reuters.com {topic} after:{day:%Y-%m-%d} "
                                   f"before:{day + timedelta(days=1):%Y-%m-%d}")
                articles = []
                for attempt in range(FETCH_ATTEMPTS):
                    time.sleep(FETCH_PAUSE_SECONDS * (1 + 4 * attempt))
                    articles = agent._parse_rss_feed(
                        f"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en",
                        f"Reuters {topic.title()} (via Google News)")
                    if articles:
                        break
                failed += not articles
                articles = [a for a in articles if args.start <= a.published_at < end]
                saved += agent._save_articles(articles, limit=args.max_articles - saved)
                db.commit()
            logger.info("%s: %d articles so far", f"{day:%Y-%m-%d}", saved)
    _check_quality()
    return {"saved": saved, "requests_without_result": failed}


def _check_quality() -> None:
    """Only checked articles are analysed."""
    from src.agents.data_quality_agent import DataQualityAgent

    while DataQualityAgent().process_batch(limit=200).get("processed"):
        pass


def cmd_analyze(args, live: URL, target: URL) -> dict:
    """Analysis and entities of all open articles, until the token budget is spent."""
    settings.max_news_age_days = 36_500  # is_recent() would skip every past article
    if args.themes_only:
        return {"mapped_by_theme": _map_themes()}
    if args.stored_only:
        return {"mapped": _map_stored(), "open": _open_articles(args.start, args.end)}

    from src.agents.content_understanding_agent import ContentUnderstandingAgent
    from src.agents.entity_mapping_agent import EntityMappingAgent
    from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent

    _forget_theme_mappings()
    _check_quality()  # what an interrupted fetch left behind

    class EvenlyOverDays(ContentUnderstandingAgent):
        def _find_unprocessed_articles(self, db, limit):
            return _evenly_over_days(
                db, super()._find_unprocessed_articles(db, 100_000), args.start, args.end)[:limit]

    content, mapper = EvenlyOverDays(), EntityMappingAgent()
    usage = {agent.llm for agent in (content, mapper)}  # usually one shared service

    def tokens() -> int:
        return sum(service.get_usage()["total_tokens"] for service in usage)

    start = tokens()

    def spend(name, agent, after_batch=lambda: 0) -> int:
        """Run batches until the budget is spent or nothing moves any more."""
        total = 0
        while (before := tokens()) - start < args.max_tokens:
            done = agent.process_batch(limit=ANALYZE_BATCH).get("processed", 0)
            total += done
            after_batch()
            logger.info("%s: %d articles, %d tokens", name, total, tokens() - start)
            # Without either the rest is unusable or the provider is down
            if not done and tokens() == before:
                break
        return total

    # The analysis names the companies as well. They are mapped at once: a spent
    # budget must not leave articles that are paid for without them.
    analyzed = spend("Analysis", content, _map_stored)
    _map_stored()
    spend("Companies", mapper)  # analyses from before both shared a call
    surprises = SurpriseQuantificationAgent().process_batch(limit=500)["processed"]
    used = tokens() - start
    return {"analyzed": analyzed, "surprises": surprises, "tokens": used, "budget": args.max_tokens,
            "budget_spent": used >= args.max_tokens, "open": _open_articles(args.start, args.end)}


def _evenly_over_days(db, articles: list, start=None, end=None) -> list:
    """Order articles so that the day with the fewest analyses comes first.

    Trades of one day move together, so ten days with ten articles tell far more
    than one day with a hundred, for the same tokens.
    """
    from collections import Counter

    from src.models import ProcessedNews, RawNews

    done = Counter(moment.date() for moment in db.scalars(
        select(RawNews.published_at).join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)))
    ranked = []
    for article in sorted(articles, key=lambda article: str(article.news_id)):  # random, but stable
        moment = article.published_at
        if (start and moment < start) or (end and moment >= end):
            continue
        ranked.append((done[moment.date()], moment.date(), len(ranked), article))
        done[moment.date()] += 1
    return [article for *_, article in sorted(ranked, key=lambda row: row[:3])]


def _map_stored() -> int:
    """Map the articles whose analysis already names the companies. Costs no tokens."""
    from types import SimpleNamespace

    from src.agents.entity_mapping_agent import EntityMappingAgent
    from src.models.processed_news import ENTITIES_KEY, ProcessedNews

    class StoredOnly(EntityMappingAgent):
        found = 0

        def _find_articles_without_mappings(self, db, limit, offset=0):
            articles = super()._find_articles_without_mappings(db, 100_000)
            stored = {
                news_id for news_id, entities in db.execute(
                    select(ProcessedNews.news_id, ProcessedNews.llm_metadata[ENTITIES_KEY]))
                if isinstance(entities, list)}
            chosen = [article for article in articles if article.news_id in stored][:limit]
            self.found = len(chosen)
            return chosen

    agent = StoredOnly()
    agent.llm = SimpleNamespace(concurrency=1)  # has no way to ask a model
    mapped = 0
    # Ends: every pass maps an article or uses up one of its few attempts
    while True:
        mapped += agent.process_batch(limit=100).get("processed", 0)
        if not agent.found:
            return mapped


def _map_themes() -> int:
    """Map articles to funds by the words of their headline, without a language model."""
    from src.agents.entity_mapping_agent import EntityMappingAgent
    from src.models import NewsEntityMapping, ProcessedNews, RawNews
    from src.models.database import get_scoped_session

    agent = EntityMappingAgent.__new__(EntityMappingAgent)
    mapped = 0
    with get_scoped_session() as db:
        for article, processed in db.execute(
            select(RawNews, ProcessedNews)
            .join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
            .where(~select(NewsEntityMapping.mapping_id).where(
                NewsEntityMapping.news_id == RawNews.news_id).exists())
        ).all():
            entities, mappings = agent._process_article_no_commit(db, article, {"entities": []})
            if not mappings:
                continue
            for entity in entities:
                db.merge(entity)
            db.add_all(mappings)
            db.flush()
            processed.llm_metadata = {**(processed.llm_metadata or {}), BACKTEST_MARK: True}
            mapped += 1
    return mapped


def _forget_theme_mappings() -> None:
    """Let the full extraction see the articles that only have theme mappings."""
    from sqlalchemy import delete

    from src.models import NewsEntityMapping, ProcessedNews
    from src.models.database import get_scoped_session

    with get_scoped_session() as db:
        marked = list(db.scalars(select(ProcessedNews).where(
            ProcessedNews.llm_metadata[BACKTEST_MARK].astext == "true")))
        db.execute(delete(NewsEntityMapping).where(
            NewsEntityMapping.news_id.in_([row.news_id for row in marked])))
        for row in marked:
            row.llm_metadata = {k: v for k, v in row.llm_metadata.items() if k != BACKTEST_MARK}


def _is_open():
    """Condition for articles that an analysis would still take: reprints and poor ones never are."""
    from src.models import DataQualityScore, ProcessedNews, RawNews
    from src.models.data_quality import MIN_ANALYSIS_QUALITY

    return and_(
        RawNews.news_id.not_in(select(ProcessedNews.news_id)),
        RawNews.news_id.not_in(select(DataQualityScore.news_id).where(
            DataQualityScore.quality_score < MIN_ANALYSIS_QUALITY)))


def _open_articles(start=None, end=None) -> int:
    from src.models import RawNews
    from src.models.database import SessionLocal

    statement = select(func.count()).select_from(RawNews).where(_is_open())
    if start:
        statement = statement.where(RawNews.published_at >= start)
    if end:
        statement = statement.where(RawNews.published_at < end)
    with SessionLocal() as db:
        return db.scalar(statement)


def cmd_prices(args, live: URL, target: URL) -> dict:
    """Store the daily bars of all mapped tickers, so that later runs need no network."""
    from sqlalchemy.dialects.postgresql import insert

    from src.models import NewsEntityMapping, RawNews
    from src.models.database import SessionLocal, get_scoped_session
    from src.models.predictions import MarketData
    from src.services.backtest import BENCHMARK, VOLATILITY_INDEX
    from src.services.entity_queries import predictable_entity_ids
    from src.services.horizon_outcomes import completed_bars, normalize_daily_bars
    from src.services.market_data import market_data, period_covering

    with SessionLocal() as db:
        oldest = db.scalar(select(func.min(RawNews.published_at)).where(
            RawNews.news_id.in_(select(NewsEntityMapping.news_id))))
        if oldest is None:
            raise UsageError("no article has a ticker yet - run import and analyze first")
        tickers = set(db.scalars(select(NewsEntityMapping.entity_id).where(
            NewsEntityMapping.entity_id.in_(predictable_entity_ids())).distinct()))
        stored = {} if args.refresh else {
            ticker: (first, last) for ticker, first, last in db.execute(select(
                MarketData.ticker, func.min(MarketData.timestamp), func.max(MarketData.timestamp)
            ).group_by(MarketData.ticker))}
    tickers |= {BENCHMARK, VOLATILITY_INDEX}
    known = {ticker for ticker, bars_from_to in stored.items()
             if _covers(*bars_from_to, oldest, datetime.now(UTC),
                        TREND_LEAD_DAYS if ticker == BENCHMARK else 30)}
    current = len(tickers & known)
    tickers -= known
    oldest = max(oldest, datetime.now(UTC) - timedelta(days=5 * 365))
    period = period_covering((datetime.now(UTC) - oldest).days + PRICE_LEAD_DAYS)
    market_data.warm_up(tickers, period=period, quotes=False)

    missing, bars = [], 0
    now = datetime.now(UTC)
    with get_scoped_session() as db:
        for ticker in sorted(tickers):
            frame = normalize_daily_bars(market_data.get_historical_data(ticker, period=period))
            # By the end of the bar, not by its date: today's bar of Frankfurt or Tokyo
            # begins on the day before in UTC, and its running price was stored as final
            if frame is None or (frame := completed_bars(frame, now)).empty:
                missing.append(ticker)
                continue
            rows = [{"ticker": ticker, "timestamp": moment.to_pydatetime().replace(tzinfo=UTC),
                     "close": float(close)}
                    for moment, close in frame["Close"].items()]
            # Closes are adjusted for dividends in hindsight: replace, never mix
            db.execute(MarketData.__table__.delete().where(MarketData.ticker == ticker))
            for offset in range(0, len(rows), 1000):
                db.execute(insert(MarketData.__table__).on_conflict_do_nothing(), rows[offset:offset + 1000])
            bars += len(rows)
    return {"downloaded": len(tickers) - len(missing), "already_current": current, "bars": bars,
            "missing": missing}


def _covers(
    first: datetime, last: datetime, oldest_article: datetime, now: datetime, lead_days: int = 30
) -> bool:
    """Whether stored bars suffice: Yahoo blocks who downloads hundreds of histories again.

    The live charts and the pipeline would be blocked as well. Four days bridge a
    weekend with a holiday. A company listed after the first article starts late
    for good, and is downloaded again each time. Only the benchmark needs a longer
    lead: without 200 sessions before an article, its trend was silently neutral.
    """
    return last >= now - timedelta(days=4) and first <= oldest_article - timedelta(days=lead_days)


def cmd_status(args, live: URL, target: URL) -> dict:
    from src.models import NewsEntityMapping, ProcessedNews, RawNews
    from src.models.database import SessionLocal
    from src.models.predictions import MarketData
    from src.services.backtest import holdout_start
    from src.services.entity_queries import predictable_entity_ids

    month = func.to_char(RawNews.published_at, "YYYY-MM")
    with SessionLocal() as db:
        months = {
            name: {"articles": articles, "analyzed": analyzed, "with_entities": mapped, "open": still_open}
            for name, articles, analyzed, mapped, still_open in db.execute(
                select(month, func.count(),
                       func.count().filter(RawNews.news_id.in_(select(ProcessedNews.news_id))),
                       func.count().filter(RawNews.news_id.in_(select(NewsEntityMapping.news_id))),
                       func.count().filter(_is_open()))
                .group_by(month).order_by(month))}
        tickers, newest = db.execute(select(
            func.count(MarketData.ticker.distinct()), func.max(MarketData.timestamp))).one()
        unpriced = db.scalar(select(func.count(NewsEntityMapping.entity_id.distinct())).where(
            NewsEntityMapping.entity_id.in_(predictable_entity_ids()),
            NewsEntityMapping.entity_id.not_in(select(MarketData.ticker))))
    return {"months": months, "priced_tickers": tickers, "tickers_without_prices": unpriced,
            "prices_until": f"{newest:%Y-%m-%d}" if newest else None,
            "holdout_from": f"{holdout_start():%Y-%m-%d}",
            "experiments": len(_experiments()),
            "holdout_checks": sum(e["command"] == "verify" for e in _experiments())}


# --- evaluation --------------------------------------------------------------

def _experiments() -> list[dict]:
    if not EXPERIMENT_LOG.exists():
        return []
    return [json.loads(line) for line in EXPERIMENT_LOG.read_text().splitlines() if line.strip()]


def _record(command: str, **details) -> None:
    """Keep every trial: the more there were, the less the best one means."""
    EXPERIMENT_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "command": command, **details}
    with EXPERIMENT_LOG.open("a") as file:
        file.write(json.dumps(entry) + "\n")


def _parameters(items: list[str]) -> dict[str, float]:
    from src.services.backtest import parse_parameter

    result = {}
    for item in items or []:
        name, values = parse_parameter(item)
        if len(values) != 1:
            raise ValueError(f"{name}: --set takes one value, tune --grid several")
        result[name] = values[0]
    return result


def _load(start, end, delay, *, exact_time: bool = False):
    from src.models.database import SessionLocal
    from src.services.backtest import load_samples

    with SessionLocal() as db:
        samples, left_out = load_samples(db, start, end, delay, exact_time=exact_time)
    if not samples:
        raise UsageError(f"nothing to evaluate in this period (left out: {left_out or 'no articles'}) "
                         "- see the status command")
    return samples, left_out


def _timing_details(samples, exact_time: bool) -> dict:
    return {"exact_time": exact_time,
            "publication_timing": dict(Counter(sample.publication_precision for sample in samples))}


def cmd_run(args, live: URL, target: URL) -> dict:
    """Scorecard of the time before the holdout."""
    from src.services.backtest import (
        before_holdout,
        by_day,
        by_event_type,
        holdout_start,
        replay,
        summarize,
    )

    parameters = _parameters(args.set)
    border = holdout_start(args.holdout_days)
    samples, left_out = _load(args.start, min(args.end or border, border), args.delay, exact_time=args.exact_time)
    trades = before_holdout(replay(samples, parameters, args.delay), border)
    cards = summarize(trades, args.cost)
    _record("run", parameters=parameters, exact_time=args.exact_time, net_bps={h: c.get("net_bps") for h, c in cards.items()})
    return {"period": [f"{samples[0].as_of:%Y-%m-%d}", f"{samples[-1].as_of:%Y-%m-%d}"],
            "samples": len(samples), "left_out": left_out, "parameters": parameters,
            "horizon": args.horizon, "horizons": cards, **_timing_details(samples, args.exact_time),
            "by_day": by_day(trades, args.horizon, args.cost), "by_event_type": by_event_type(trades, args.horizon, args.cost)}


def cmd_tune(args, live: URL, target: URL) -> dict:
    """Compare combinations before the holdout, which is never touched."""
    from src.services.backtest import holdout_start, parse_parameter, tune

    grid = dict(parse_parameter(item) for item in args.grid)
    border = holdout_start(args.holdout_days)
    samples, left_out = _load(args.start, min(args.end or border, border), args.delay, exact_time=args.exact_time)
    result = tune(samples, grid, args.horizon, border, args.cost, args.delay)
    result["results"] = result["results"][:args.top]
    result.update(left_out=left_out, **_timing_details(samples, args.exact_time))
    _record("tune", grid=grid, horizon=args.horizon, combinations=result["combinations"], exact_time=args.exact_time,
            recommended=result["recommended"])
    return result


def cmd_verify(args, live: URL, target: URL) -> dict:
    """Final check of one set of parameters on the holdout."""
    from src.services.backtest import MIN_DAYS, compare, holdout_start

    parameters = _parameters(args.set)
    if not parameters:
        raise UsageError("verify needs the parameters to check: --set name=value")
    border = holdout_start(args.holdout_days)
    samples, left_out = _load(border, None, args.delay, exact_time=args.exact_time)
    days = len({sample.outcomes["1d"].day for sample in samples if "1d" in sample.outcomes})
    if days < MIN_DAYS:
        # Looking would use the holdout up without an answer
        raise UsageError(f"the newest {args.holdout_days} days have outcomes for {days} days, {MIN_DAYS} are "
                         "needed - nothing was checked; analyse more recent news first")
    earlier = sum(e["command"] == "verify" for e in _experiments())
    result = compare(samples, parameters, args.cost, args.delay)
    _record("verify", parameters=parameters, exact_time=args.exact_time, verdict={h: r["verdict"] for h, r in result.items()})
    return {"holdout_from": f"{border:%Y-%m-%d}", "samples": len(samples), "left_out": left_out,
            "parameters": parameters, "earlier_holdout_checks": earlier, "horizons": result,
            **_timing_details(samples, args.exact_time)}


def _missing_database() -> str | None:
    """Select the backtest database; the reason if there is none."""
    try:
        target = use_backtest_database(live_url())
        if not _reachable(target):
            return "there is no backtest database yet - fetch or import news first"
        require_backtest_database()
    except UsageError as error:
        return str(error)
    return None


def _news_trades(args, border: datetime):
    """Trades of the live parameters before the holdout, as a table, or the reason why there are none."""
    import pandas as pd

    from src.services.backtest import before_holdout, replay

    try:
        samples, _ = _load(args.start, min(args.end or border, border), args.delay)
    except UsageError as error:
        return None, str(error)
    trades = [trade for trade in before_holdout(replay(samples, {}, args.delay), border)
              if trade.horizon == args.horizon]
    if not trades:
        return None, "the news of this period led to no trade"
    table = pd.DataFrame([{"symbol": trade.entity_id, "day": pd.Timestamp(trade.day), "sign": trade.sign,
                           "gross": trade.sign * trade.realised, "net": trade.net(args.cost / 10_000)}
                          for trade in trades])
    table["day"] = table["day"].astype("datetime64[ns]")
    return table, None


def cmd_strategies(args, live, target) -> dict:
    """Known strategies alone over years, and together with the news. Needs no database for the first part."""
    reason = _missing_database()  # first: the imports below open the database

    import pandas as pd

    from src.services.backtest import holdout_start
    from src.services.horizon_outcomes import HORIZON_SESSIONS
    from src.services.price_archive import MAX_DOWNLOADS, load_bars
    from src.strategies.catalog import testable
    from src.strategies.comparison import MARKET, evaluate_alone, evaluate_with_news
    from src.strategies.universe import large_us_stocks

    chosen = args.only.split(",") if args.only else testable()
    if unknown := set(chosen) - set(testable()):
        raise UsageError(f"no rule for {', '.join(sorted(unknown))}")
    chosen = [name for name in testable() if name in chosen]  # the same order every time
    border = holdout_start(args.holdout_days)
    end = pd.Timestamp(border.date())
    market = load_bars([MARKET], "max").get(MARKET)
    if market is None:
        raise UsageError("the prices of the S&P 500 fund could not be loaded - try again later")
    stocks = load_bars(large_us_stocks())
    if not stocks:
        raise UsageError("no prices could be loaded - try again later")
    alone = evaluate_alone(chosen, stocks, market, args.cost, end)

    trades = None
    if reason is None:
        trades, reason = _news_trades(args, border)
    if trades is None:
        news = {"reason": reason}
    else:
        named = trades["symbol"].value_counts().index[:MAX_DOWNLOADS]  # the ones with the most trades
        news = evaluate_with_news(chosen, trades, load_bars(named), market[market.index < end],
                                  HORIZON_SESSIONS[args.horizon], args.cost)
    _record("strategies", strategies=chosen, horizon=args.horizon,
            verdict={name: row["verdict"] for name, row in news.get("rows", {}).items()})
    return {"horizon": args.horizon, "cost_bps": args.cost, "strategies": chosen, "alone": alone, "news": news}


def cmd_portfolios(args, live, target) -> dict:
    """Compare listed strategy ETFs over completed calendar years."""
    from src.services.market_hours import EXCHANGES, last_session_day
    from src.services.price_archive import load_bars
    from src.strategies.portfolio_comparison import (
        ETF_PAIRS,
        compare_etfs,
        compare_years,
        year_bounds,
    )

    last = last_session_day(next(exchange for exchange in EXCHANGES if exchange.code == "NYC"), datetime.now(UTC))
    first = args.start_year if args.start_year is not None else args.year
    if first > args.year:
        raise UsageError("the first year must be at or before the final year")
    if args.year > last.year:
        raise UsageError("choose a completed trading year")
    end = year_bounds(args.year)[1].date()
    if end > last:
        raise UsageError("choose a completed trading year")
    year_bounds(first)
    symbols = {symbol for pair in ETF_PAIRS.values() for symbol in pair}
    bars = load_bars(symbols, "max", until=last, required_close=end)
    if args.start_year is None:
        result = compare_etfs(bars, args.year)
        if all("reason" in row for row in result["rows"].values()):
            raise UsageError(f"no ETF pair has a complete price history for {args.year}")
        return result
    result = compare_years(bars, first, args.year)
    if not any(row["complete_years"] for row in result["rows"].values()):
        raise UsageError(f"no ETF pair has a complete calendar year from {first} to {args.year}")
    return result


def cmd_signals(args, live, target) -> dict:
    """What the strategies would trade at the next open of New York. Needs no database."""
    from datetime import UTC

    from src.services.market_hours import EXCHANGES, last_session_day
    from src.services.price_archive import load_bars
    from src.strategies.outlook import current_signals
    from src.strategies.universe import large_us_stocks

    last = last_session_day(next(exchange for exchange in EXCHANGES if exchange.code == "NYC"), datetime.now(UTC))
    signals = current_signals(load_bars(large_us_stocks(), "5y", until=last), last)
    if not signals["stocks"]:
        raise UsageError("no prices of the last session could be loaded - try again later")
    return signals


def cmd_params(args, live, target) -> dict:
    from src.services.backtest import PARAMETERS, default_parameters

    values = default_parameters()
    return {name: {"live": values[name], "min": low, "max": high,
                   "where": f"{owner}.{attribute}" + (f"[{key!r}]" if key else "")}
            for name, (owner, attribute, key, low, high) in PARAMETERS.items()}


# --- output ------------------------------------------------------------------

def _card_line(horizon: str, card: dict) -> str:
    if not card["trades"]:
        return f"  {horizon:>3}  no trades"
    ic = "   -" if card["rank_ic"] is None else f"{card['rank_ic']:+.2f}"
    held = "" if card.get("interval_coverage") is None else f"  90% range held {card['interval_coverage']:.0%}"
    return (f"  {horizon:>3}  {card['trades']:5d} trades on {card['days']:3d} days  "
            f"hit {card['hit_rate']:5.1%} (always up {card['always_up']:5.1%})  "
            f"net {card['net_bps']:+7.1f} bp [{card['net_bps_low']:+.0f} .. {card['net_bps_high']:+.0f}]  "
            f"at double costs {card['net_bps_double_costs']:+.1f}  IC {ic}{held}  {card['verdict']}")


def show(command: str, result: dict) -> None:
    if "publication_timing" in result:
        counts = ", ".join(f"{name}: {count}" for name, count in sorted(result["publication_timing"].items()))
        scope = "source-stamped articles only" if result["exact_time"] else "all timing types"
        print(f"Publication timing ({scope}): {counts}")
    if command == "run":
        print(f"{result['samples']} article-ticker pairs, {' to '.join(result['period'])}, "
              f"left out: {result['left_out'] or 'none'}")
        for horizon, card in result["horizons"].items():
            print(_card_line(horizon, card))
        print("by event type:")
        for event, row in result["by_event_type"].items():
            print(f"  {event:12} {row['trades']:5d} trades  hit {row['hit_rate']:5.1%}  "
                  f"net {row['net_bps']:+7.1f} bp")
    elif command == "tune":
        print(f"{result['combinations']} combinations, before the holdout")
        print("live" + _card_line(result["horizon"], result["live"]))
        for row in result["results"]:
            print(_card_line(result["horizon"], row), f"thirds better: {row['thirds_better']}/3",
                  row["parameters"])
        print("recommended for verify:", result["recommended"] or "nothing - keep the live parameters")
    elif command == "verify":
        print(f"holdout from {result['holdout_from']}, looked at {result['earlier_holdout_checks']} "
              "times before")
        for horizon, row in result["horizons"].items():
            print("live   " + _card_line(horizon, row["live"]))
            print("changed" + _card_line(horizon, row["changed"]))
            print(f"         {row['verdict']}", *(
                [f"({row['difference_bps']:+.1f} bp a day, {row['difference_low']:+.0f} .. "
                 f"{row['difference_high']:+.0f})"] if "difference_bps" in row else []))
    elif command == "strategies":
        alone, news = result["alone"], result["news"]
        print(f"alone: {alone['stocks']} stocks, {alone['from']} to {alone['to']}, beyond their average after costs")
        for name, card in alone["rows"].items():
            print(f"  {name:36}", _short_card(card))
        if "reason" in news:
            print("with news: not possible,", news["reason"])
            return
        print(f"news alone, {news['from']} to {news['to']}, {result['horizon']}: {_short_card(news['news'])}")
        for name, row in news["rows"].items():
            print(f"  {name:36} alone {_short_card(row['alone'])}")
            print(f"  {'':36} both  {_short_card(row['together'])}  -> {row['verdict']}")
    elif command == "portfolios":
        for year in result.get("years", [result]):
            _show_portfolio_year(year)
        if "years" in result:
            print("Full-period annualized returns")
            for name, row in result["rows"].items():
                coverage = f"{row['years_ahead']}/{len(row['complete_years'])} complete years ahead"
                if "reason" in row:
                    print(f"{name:28} {coverage}  ({row['reason']})")
                else:
                    print(f"{name:28} {row['fund_annualized']:+.2%} vs {row['benchmark_annualized']:+.2%}  {coverage}")
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def _show_portfolio_year(result: dict) -> None:
    print(f"USD total returns, {result['from']} to {result['to']}")
    for name, row in result["rows"].items():
        label = f"{name:28} {row['fund']}/{row['benchmark']}"
        if "reason" in row:
            print(f"{label}: {row['reason']}")
            continue
        print(f"{label}: {row['fund_return']:+.2%} vs {row['benchmark_return']:+.2%}"
              f"  ({100 * row['excess_return']:+.2f} pp)")


def _short_card(card: dict) -> str:
    if not card["trades"]:
        return "no trades"
    return (f"{card['trades']:6d} trades  hit {card['hit_rate']:5.1%}  net {card['net_bps']:+7.1f} bp "
            f"[{card['net_bps_low']:+.0f} .. {card['net_bps_high']:+.0f}]  {card['verdict']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="print one JSON document")
    parser.add_argument("--verbose", action="store_true", help="show the log of the agents")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, function, text_, window=False, evaluation=False):
        sub = commands.add_parser(name, help=text_)
        sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sub.set_defaults(function=function)
        if window:
            sub.add_argument("--from", dest="start", type=parse_day, required=window == "required")
            sub.add_argument("--to", dest="end", type=parse_day, help="first day left out")
        if evaluation:
            sub.add_argument("--holdout-days", type=positive, default=30,
                             help="newest days kept for verify (default 30)")
            sub.add_argument("--cost", type=float, default=10.0, help="round trip in basis points")
            sub.add_argument("--delay", type=positive, default=30,
                             help="minutes from publication to the prediction")
        return sub

    add("init", cmd_init, "create or migrate the backtest database")
    add("import", cmd_import, "copy articles from the live database", window="required")
    add("fetch", cmd_fetch, "collect past headlines", window="required").add_argument(
        "--max-articles", type=positive, default=1000)
    analyze = add("analyze", cmd_analyze, "analyse open articles (costs tokens)", window=True)
    analyze.add_argument("--max-tokens", type=positive, default=300_000)
    analyze.add_argument("--themes-only", action="store_true",
                         help="map funds by headline, without tokens")
    analyze.add_argument("--stored-only", action="store_true",
                         help="map the companies of finished analyses, without tokens")
    add("prices", cmd_prices, "download the daily prices").add_argument(
        "--refresh", action="store_true", help="also those that are already stored")
    add("status", cmd_status, "what the database holds")
    add("params", cmd_params, "parameters that can be tuned")
    run = add("run", cmd_run, "score the live or changed parameters", window=True, evaluation=True)
    run.add_argument("--set", action="append", metavar="NAME=VALUE")
    run.add_argument("--horizon", choices=("1d", "5d", "20d"), default="1d")
    tuning = add("tune", cmd_tune, "compare combinations of parameters", window=True, evaluation=True)
    tuning.add_argument("--grid", action="append", required=True, metavar="NAME=V1,V2")
    tuning.add_argument("--horizon", choices=("1d", "5d", "20d"), default="1d")
    tuning.add_argument("--top", type=positive, default=10)
    strategies = add("strategies", cmd_strategies, "known trading strategies, alone and with the news",
                     window=True, evaluation=True)
    strategies.add_argument("--only", metavar="ID,ID", help="strategies to test (default: all with a rule)")
    strategies.add_argument("--horizon", choices=("1d", "5d", "20d"), default="5d",
                            help="of the news trades (default 5d)")
    portfolios = add("portfolios", cmd_portfolios, "calendar-year comparisons of listed strategy ETFs")
    portfolios.add_argument("--year", type=int, required=True, help="final completed calendar year")
    portfolios.add_argument("--start-year", type=int, help="first year of a multi-year comparison")
    add("signals", cmd_signals, "what the strategies would trade at the next open")
    verify = add("verify", cmd_verify, "final check on the newest days", evaluation=True)
    verify.add_argument("--set", action="append", metavar="NAME=VALUE")
    for evaluation in (run, tuning, verify):
        evaluation.add_argument("--exact-time", action="store_true",
                                help="keep only articles with a recorded source publication time")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_script_logging(logging.INFO if args.verbose else logging.WARNING)
    logger.setLevel(logging.INFO)
    try:
        live = target = None
        if args.command not in ("params", "signals", "strategies", "portfolios"):
            live = live_url()
            target = use_backtest_database(live)
            if args.command != "init":
                if not _reachable(target):
                    if args.command not in DATA_COMMANDS:
                        raise UsageError("there is no backtest database yet - fetch or import news first")
                    cmd_init(args, live, target)
                require_backtest_database()
            if args.command in DATA_COMMANDS:
                lock = lock_data()
                cmd_init(args, live, target)
            elif args.command == "init" and _reachable(target):
                require_backtest_database()
                lock = lock_data()  # noqa: F841 - held until the process ends
        result = args.function(args, live, target)
    except (UsageError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        logger.error("%s failed (%s)", args.command, type(error).__name__, exc_info=args.verbose)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        show(args.command, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
