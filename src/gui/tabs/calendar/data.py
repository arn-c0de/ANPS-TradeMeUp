"""Calendar tab: events from the database and from Yahoo, and the filters.

Which securities the user holds must not reach a log or ``cached_query`` (Redis).
"""
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.config.settings import settings
from src.gui.tabs.calendar.kinds import ORDER
from src.gui.tabs.calendar.recommendations import Outlook, load_outlook, signal_events
from src.gui.tabs.portfolio.news import HeldSecurity, held_securities
from src.gui.utils.article_companies import companies_of
from src.gui.utils.event_names import event_name
from src.gui.utils.time_format import day_end, day_start, local_time
from src.models.analysis import ImpactScore
from src.models.data_quality import DataQualityScore
from src.models.database import engine, get_scoped_session
from src.models.entities import Entity
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.entity_queries import most_mentioned_companies
from src.services.event_calendar import (
    US,
    CalendarEvent,
    close_of,
    economic_events,
    ended_predictions,
    ending_predictions,
    exchange_events,
    expiry_events,
    region_of,
    regions_of,
    trading_hours,
)
from src.services.event_hit_rate import Score, event_scores
from src.services.market_data import market_data
from src.strategies.catalog import EVIDENCE, load_strategies
from src.strategies.schedule import (
    REPORT_MARGIN,
    Slot,
    dated_trades,
    day_trades,
    trades_around_reports,
)
from src.utils.cache import cached_query
from src.utils.company_names import short_name
from src.utils.urls import public_web_link

# Companies whose report dates are shown without being asked for: those most in the news
REPORTING_COMPANIES = 40
_COMPANIES_TTL = 300
_NEWS_TTL = 60
_NEWS_PER_DAY = 5
NEXT_DAYS = 92  # how far ahead the next event of a kind is looked for


@dataclass(frozen=True)
class Filters:
    kinds: Collection[str]
    companies: Collection[str] = ()
    regions: Collection[str] = ()
    search: str = ""
    only_holdings: bool = False
    strategies: Collection[str] = ()
    actions: Collection[str] = ()  # what the predictions suggest: buy, sell


@cached_query(key_prefix="calendar:companies", ttl=_COMPANIES_TTL, skip_empty=True)
def companies_in_the_news(db_engine) -> list[list]:
    """[symbol, name] of the companies most in the news."""
    with Session(db_engine) as db:
        symbols = most_mentioned_companies(db, REPORTING_COMPANIES)
        names = dict(db.execute(select(Entity.entity_id, Entity.entity_name)
                                .where(Entity.entity_id.in_(symbols))).tuples().all())
    return [[symbol, names[symbol]] for symbol in symbols if symbol in names]


def report_event(symbol: str, name: str, at: pd.Timestamp, estimate: float, reported: float,
                 now: datetime) -> CalendarEvent:
    """One quarterly report, published or announced."""
    at = at.to_pydatetime()
    company, name = ((symbol, name),), short_name(name)
    expected = "" if pd.isna(estimate) else f"{estimate:.2f}"
    tone = ""
    if not pd.isna(reported):
        title, detail = f"{name} reported", f"EPS {reported:.2f}"
        if expected:
            surprise = f" ({(reported - estimate) / abs(estimate):+.1%})" if estimate else ""
            detail += f", expected {expected}{surprise}"
            tone = "text-success" if reported > estimate else "text-danger" if reported < estimate else ""
    else:
        title = f"{name} reports" if at > now else f"{name} reported"
        detail = f"Expected EPS {expected}" if expected else "No estimate"
        detail += ". The date can still change" if at > now else ". No figures yet"
    return CalendarEvent("earnings", local_time(at).date(), title, detail, at, company, regions_of(company), tone=tone)


def earnings_events(companies: dict[str, str], start: date, end: date, now: datetime) -> tuple[list[CalendarEvent], int]:
    """Reports of the companies, and for how many of them the dates are still being loaded."""
    events, loading = [], 0
    for symbol, name in companies.items():
        reports, loaded = market_data.known_earnings(symbol)
        loading += not loaded
        if reports is None:
            continue
        # A quarter can be listed twice, with and without its figures
        by_day = {}
        for at, row in reports.iterrows():
            event = report_event(symbol, name, at, row["estimate"], row["reported"], now)
            if start <= event.day <= end and (event.day not in by_day or not pd.isna(row["reported"])):
                by_day[event.day] = event
        events.extend(by_day.values())
    return events, loading


def _read_news(db_engine, start: str, end: str, symbols: Collection[str] | None) -> list[dict]:
    """The articles with the largest impact of each local day.

    The days of PostgreSQL are those of UTC, so it ranks per hour and the rest happens here.
    """
    first, last = day_start(date.fromisoformat(start)), day_end(date.fromisoformat(end))
    impact = func.max(ImpactScore.impact_score)
    statement = (
        select(RawNews.news_id, RawNews.title, RawNews.url, RawNews.source, RawNews.published_at,
               ProcessedNews.event_type, sentiment_overall_sql().label("sentiment"), impact.label("impact"),
               func.row_number().over(partition_by=func.date_trunc("hour", RawNews.published_at),
                                      order_by=(impact.desc(), RawNews.news_id)).label("place"))
        .join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
        .join(ImpactScore, ImpactScore.news_id == RawNews.news_id)
        .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
        .where(RawNews.published_at.between(first, last), DataQualityScore.duplicate_of.is_(None),
               ImpactScore.impact_score >= settings.min_prediction_impact_threshold)
        .group_by(RawNews.news_id, ProcessedNews.news_id)
    )
    if symbols is not None:
        statement = statement.where(ImpactScore.entity_id.in_(list(symbols)))
    ranked = statement.subquery()
    with Session(db_engine) as db:
        rows = db.execute(select(ranked).where(ranked.c.place <= _NEWS_PER_DAY)
                          .order_by(ranked.c.published_at)).mappings().all()
        by_day: dict[date, list] = {}
        for row in rows:
            by_day.setdefault(local_time(row["published_at"]).date(), []).append(row)
        top = {row["news_id"] for found in by_day.values()
               for row in sorted(found, key=lambda row: (-row["impact"], str(row["news_id"])))[:_NEWS_PER_DAY]}
        rows = [row for row in rows if row["news_id"] in top]
        companies = companies_of(db, [row["news_id"] for row in rows])
    return [{
        "title": row["title"], "url": row["url"], "source": row["source"], "event_type": row["event_type"],
        "published_at": row["published_at"].isoformat(), "sentiment": row["sentiment"],
        "companies": companies[row["news_id"]],
    } for row in rows]


_cached_news = cached_query(key_prefix="calendar:news", ttl=_NEWS_TTL)(_read_news)


def news_events(start: date, end: date, symbols: Collection[str] | None, private: bool) -> list[CalendarEvent]:
    """Important articles; ``private`` keeps the symbols out of the cache."""
    read = _read_news if private else _cached_news
    events = []
    for row in read(engine, start.isoformat(), end.isoformat(), None if symbols is None else sorted(symbols)):
        at = datetime.fromisoformat(row["published_at"])
        companies = tuple((symbol, name) for symbol, name in row["companies"])
        events.append(CalendarEvent(
            "news", local_time(at).date(), row["title"], f"{event_name(row['event_type'])}, {row['source']}", at,
            companies, regions_of(companies), public_web_link(row["url"]) or "", sentiment=row["sentiment"]))
    return events


def _slot_events(slots: Iterable[Slot], start: date, end: date, kind: str = "strategy") -> list[CalendarEvent]:
    events = []
    for slot in slots:
        day = local_time(slot.at).date()
        if not start <= day <= end:
            continue
        detail = slot.detail
        if slot.until:
            entry = (f"Entry until {local_time(slot.until):%H:%M}" if slot.until > slot.at
                     else f"Entry at {local_time(slot.at):%H:%M}")
            detail = f"{entry}, out by {local_time(slot.out_by):%H:%M}"
        evidence = EVIDENCE[load_strategies()[slot.strategy_id].evidence].lower()
        regions = regions_of(slot.companies) if slot.companies else frozenset({US})
        events.append(CalendarEvent(
            kind, day, slot.title, f"{detail}. Evidence: {evidence}", slot.at, slot.companies, regions,
            until=slot.out_by, strategy_id=slot.strategy_id, routine=slot.routine))
    return events


_DAY = timedelta(days=1)  # a time in New York can fall on the next day of the user


def strategy_events(start: date, end: date) -> list[CalendarEvent]:
    """What the strategies with fixed days do."""
    return _slot_events(dated_trades(start - _DAY, end + _DAY), start, end)


def day_trading_events(start: date, end: date) -> list[CalendarEvent]:
    """Trading hours, and the times at which the day trading strategies look for an entry."""
    return trading_hours(start, end) + _slot_events(day_trades(start - _DAY, end + _DAY), start, end, "day_trading")


def report_strategy_events(reports: Iterable[CalendarEvent], start: date, end: date) -> list[CalendarEvent]:
    """What strategies do around quarterly reports."""
    # Their times are those of New York, at which other exchanges are closed
    american = [(*report.companies[0], report.at) for report in reports if region_of(report.companies[0][0]) == US]
    slots = trades_around_reports(american, start - _DAY, end + _DAY)
    return _slot_events(slots, start, end)


def prediction_events(waiting: Iterable[list], results: Iterable[list], start: date, end: date, now: datetime,
                      symbols: Collection[str] | None, regions: Collection[str]) -> list[CalendarEvent]:
    """One event per day on which predictions end, with how many were right.

    ``waiting``: [ISO day, symbol, name, number]; ``results`` also have how many were judged and right.
    """
    days: dict[datetime, dict[tuple[str, str], list[int]]] = {}
    for text, symbol, name, *numbers in (*([*row, 0, 0] for row in waiting), *results):
        at = close_of(date.fromisoformat(text))
        if (start <= local_time(at).date() <= end and (symbols is None or symbol in symbols)
                and (not regions or regions_of([(symbol, name)]) & set(regions))):
            sums = days.setdefault(at, {}).setdefault((symbol, name), [0, 0, 0])
            sums[:] = [a + b for a, b in zip(sums, numbers, strict=True)]
    events = []
    for at, companies in days.items():
        ordered = tuple(sorted(companies, key=lambda company: (-companies[company][0], company[1])))
        total, judged, right = (sum(numbers) for numbers in zip(*companies.values(), strict=True))
        ended = at <= now
        detail = "After the close in New York"
        if ended:
            detail = f"{right:,} of {judged:,} right ({right / judged:.0%})" if judged else "No result yet"
            if judged and total > judged:
                detail += f", {total - judged:,} without a result"
        events.append(CalendarEvent(
            "prediction", local_time(at).date(),
            f"{total:,} {'prediction' if total == 1 else 'predictions'} "
            f"{'ended' if ended else 'ends' if total == 1 else 'end'}",
            detail, at, ordered, regions_of(ordered)))
    return events


def _matches(event: CalendarEvent, words: list[str]) -> bool:
    text = " ".join((event.title, event.detail, *(part for company in event.companies for part in company))).casefold()
    return all(word in text for word in words)


def filter_events(events: Iterable[CalendarEvent], *, symbols: Collection[str] | None = None,
                  regions: Collection[str] = (), search: str = "", strategies: Collection[str] = (),
                  actions: Collection[str] = ()) -> list[CalendarEvent]:
    """Events that fit all filters, in the order of the calendar.

    Events without a company do not fit a choice of companies, nor do those without a region one of regions;
    the same goes for strategies and recommendations.
    """
    words = search.casefold().split()
    return sorted(
        (event for event in events
         if (symbols is None or any(symbol in symbols for symbol, _ in event.companies))
         and (not regions or event.regions & set(regions))
         and (not strategies or event.strategy_id in strategies)
         and (not actions or any(verdict.action in actions for verdict in event.verdicts))
         and _matches(event, words)),
        key=lambda event: (event.day, ORDER[event.kind], not event.held, event.at.timestamp() if event.at else 0, event.title))


def mark_holdings(events: Iterable[CalendarEvent], held: Collection[str]) -> list[CalendarEvent]:
    """Events about something the user holds, marked and with these companies first."""
    marked = []
    for event in events:
        mine = [company for company in event.companies if company[0] in held]
        others = [company for company in event.companies if company[0] not in held]
        marked.append(replace(event, held=True, companies=(*mine, *others)) if mine else event)
    return marked


def _reporting_companies(holdings: Iterable, chosen: Collection[str], symbols: Collection[str] | None) -> dict[str, str]:
    """Name by symbol; only those that remain after the filters, so that nothing is downloaded in vain."""
    companies = {holding.ticker: holding.name for holding in holdings if holding.has_reports}
    companies |= dict(companies_in_the_news(engine))
    if missing := chosen - companies.keys():
        with get_scoped_session() as db:
            companies |= dict(db.execute(select(Entity.entity_id, Entity.entity_name).where(
                Entity.entity_id.in_(missing), Entity.entity_type == "company")).tuples().all())
    return {symbol: name for symbol, name in companies.items() if symbols is None or symbol in symbols}


def symbols_of(holdings: Iterable[HeldSecurity]) -> set[str]:
    return {symbol for holding in holdings for symbol in (holding.symbol, holding.ticker)}


def load_events(start: date, end: date, now: datetime, filters: Filters, outlook: Outlook | None = None,
                holdings: list[HeldSecurity] | None = None) -> tuple[list[CalendarEvent], int]:
    """Filtered events from ``start`` to ``end``, and the number of companies whose reports are loading.

    ``outlook`` and ``holdings`` are read from the database unless the caller has them already.
    """
    kinds, chosen = set(filters.kinds), set(filters.companies)
    today = local_time(now).date()
    holdings = held_securities() if holdings is None else holdings
    held = symbols_of(holdings)
    symbols = chosen or None
    if filters.only_holdings:
        symbols = held & chosen if chosen else held
    outlook = outlook or load_outlook(held)

    events, loading = [], 0
    if symbols is None:  # these concern no single company
        if {"central_bank", "economy"} & kinds:
            events += [event for event in economic_events(start, end) if event.kind in kinds]
        if "holiday" in kinds:
            events += exchange_events(start, end)
        if "expiry" in kinds:
            events += expiry_events(start, end)
        if "strategy" in kinds:
            events += strategy_events(start, end)
        if "day_trading" in kinds:
            events += day_trading_events(start, end)
    if {"earnings", "strategy"} & kinds:
        companies = _reporting_companies(holdings, chosen, symbols)
        reports, loading = earnings_events(companies, start - REPORT_MARGIN, end + REPORT_MARGIN, now)
        if "earnings" in kinds:
            events += [event for event in reports if start <= event.day <= end]
        if "strategy" in kinds:
            events += report_strategy_events(reports, start, end)
    if "signal" in kinds:
        events += [event for event in signal_events(outlook, now, symbols, filters.regions) if start <= event.day <= end]
    if "prediction" in kinds:
        results = (ended_predictions(engine, (start - _DAY).isoformat(), (end + _DAY).isoformat())
                   if start <= today else [])
        events += prediction_events(ending_predictions(engine), results, start, end, now, symbols, filters.regions)
    if "news" in kinds and start <= today + _DAY:
        events += news_events(start, end, symbols, private=filters.only_holdings)
    events = [outlook.judge(event, today) for event in mark_holdings(events, held)]
    return filter_events(events, symbols=symbols, regions=filters.regions, search=filters.search,
                         strategies=filters.strategies, actions=filters.actions), loading


def load_scores() -> dict[str, Score]:
    """How predictions did around events. Reports only of companies in the news: the key of the cache names them."""
    reports = {}
    for symbol, _ in companies_in_the_news(engine):
        known, _ = market_data.known_earnings(symbol)
        if known is not None:
            reports[symbol] = [at.to_pydatetime() for at in known.index]
    return event_scores(engine, reports)


def next_events(now: datetime, filters: Filters, outlook: Outlook | None = None,
                holdings: list[HeldSecurity] | None = None) -> list[CalendarEvent]:
    """The next event of each chosen kind; for companies one of the holdings, if there is any."""
    today = local_time(now).date()
    kinds = set(filters.kinds) - {"news", "day_trading"}
    events, _ = load_events(today, today + timedelta(days=NEXT_DAYS), now, replace(filters, kinds=kinds), outlook, holdings)
    found: dict[str, CalendarEvent] = {}
    for event in events:
        if event.routine or (event.at and event.at <= now):
            continue
        known = found.get(event.kind)
        if known is None or (event.kind == "earnings" and event.held and not known.held):
            found[event.kind] = event
    return sorted(found.values(), key=lambda event: (event.day, ORDER[event.kind]))
