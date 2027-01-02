"""Cards of the dashboard that sum up the other tabs: signals, news mood, pipeline health.

Each card links to the tab with the details. The portfolio card is filled by
dashboard_portfolio.py, as only files without a log may read portfolio data.
"""
import logging
from collections import Counter
from datetime import datetime, timedelta

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, html
from dash.exceptions import PreventUpdate
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.gui.tabs.charts.callbacks.tab_management import open_chart
from src.gui.tabs.control.layout import BACKFILL_PHASES
from src.gui.tabs.graph import load_graph
from src.gui.tabs.simulations.figures import simulation_totals
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import direction_icon, icon, icon_text, strip_emoji
from src.gui.utils.key_figures import return_figure, share_figure
from src.gui.utils.price_format import percent_change
from src.gui.utils.ticks import HIDDEN_CARDS, calm_tick, live_callback
from src.gui.utils.time_format import format_time_ago, local_time
from src.models.data_quality import DataQualityScore
from src.models.database import engine, utc_now
from src.models.entities import Entity, NewsEntityMapping, NewsTopic
from src.models.predictions import Prediction
from src.models.processed_news import SENTIMENT_THRESHOLD, ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.models.system_logs import SystemLog
from src.models.trading_simulation import TradingSimulation
from src.services.backlog import count_backlog
from src.services.entity_queries import stands_for_something
from src.services.portfolio_advice import (
    BUY_SCORE,
    HIT_RATE_DAYS,
    MIN_SCORED,
    REDUCE_SCORE,
    SIGNAL_HORIZONS,
    SIGNAL_MAX_AGE_DAYS,
    load_hit_rate,
    load_signals,
    signals_fail,
    signals_unproven,
    yardstick,
)
from src.utils.cache import cached_query
from src.utils.news_relations import TOPICS
from src.utils.redact import redact_text

logger = logging.getLogger(__name__)

# Seconds a result is reused; the dashboard asks every five
_SIGNALS_TTL = 60
_MOOD_TTL = 60
_HEALTH_TTL = 15
_BACKLOG_TTL = 60
_SIMULATIONS_TTL = 60
# The graph takes a while to build, and its findings change slowly
_CONNECTIONS_TTL = 600

_SIMULATION_DAYS = 30
_CONNECTION_DAYS = 7

_LIST_LENGTH = 8
_SIGNAL_COUNT = 10  # the signals have the largest card
_TOPIC_COUNT = 6
_FULL_MOOD = 0.6  # fills the bar; averages of several articles rarely go beyond
_ERROR_LENGTH = 160

# (hours, label): the longer window only if the shorter one has no analyzed article
_MOOD_WINDOWS = ((24, "last 24 hours"), (24 * 7, "last 7 days"))

# Without anything new for this long, the pipeline is probably not running
_OLD_AFTER = timedelta(hours=24)


# (icon, title, tab, label of the link, id of the body); dashboard_portfolio.py fills the second.
# The first two lead the page, the others share the row below
_CARDS = (
    ("target", "Strongest Signals", "predictions", "Predictions", "overview-signals"),
    ("briefcase", "My Portfolio", "portfolio", "Portfolio", "overview-portfolio"),
    ("smile", "News Mood", "statistics", "Statistics", "overview-mood"),
    ("flask-conical", "Simulated Trades", "simulations", "Simulations", "overview-simulations"),
    ("waypoints", "Connections", "graph", "Graph", "overview-connections"),
    ("activity", "Pipeline Health", "system", "System Health", "overview-health"),
)

# The other cards of the dashboard by the id of what is hidden; layout.py builds them
_MORE_CARDS = (
    ("recent-news-card", "Recent News"), ("market-regime-card", "Market Regime"),
    ("top-performers-card", "Top Performers"), ("accuracy-card", "Model Accuracy"),
    ("calendar-card", "Coming Up"), ("server-logs-card", "Server Logs"), ("agent-activity-card", "Agent Activity"),
)
_HIDEABLE = (*((f"{body_id}-card", title) for _, title, _, _, body_id in _CARDS), *_MORE_CARDS)

_HIDE_CARDS = f"""
function(hidden) {{
    return {[card for card, _ in _HIDEABLE]}.map(function(card) {{
        return (hidden || []).includes(card) ? {{display: "none"}} : {{}};
    }});
}}
"""


def _card(icon_name: str, title: str, tab: str, link: str, body_id: str, **width) -> dbc.Col:
    return dbc.Col(dbc.Card([
        dbc.CardHeader([
            html.H5(icon_text(icon_name, title)),
            html.A([link, icon("arrow-right", "ms-1")], href=f"#{tab}", className="card-link small"),
        ]),
        dbc.CardBody([
            html.Div(id=body_id, className="load-area"),
            html.Div(id="overview-portfolio-news") if body_id == "overview-portfolio" else None,
        ], className="py-2"),
    ], className="h-100"), id=f"{body_id}-card", **width)


def create_overview() -> html.Div:
    """The row of cards, filled by callbacks, and the choice which ones to hide."""
    return html.Div([
        html.Details([
            html.Summary("Hide cards"),
            # The hidden ones are stored, not the visible ones: a card added later shows up
            dbc.Checklist(
                id=HIDDEN_CARDS, inline=True, value=[], persistence=True, persistence_type="local",
                options=[{"label": title, "value": card} for card, title in _HIDEABLE],
            ),
        ], className="card-chooser"),
        dbc.Row([_card(*_CARDS[0], lg=7, xl=8), _card(*_CARDS[1], lg=5, xl=4)], className="row-gap-3 mb-3 fill-row"),
        dbc.Row([_card(*card, md=6, xxl=3) for card in _CARDS[2:]], className="row-gap-3 mb-3 fill-row"),
    ])


def kv_row(label, value) -> html.Div:
    return html.Div([label if isinstance(label, (html.Span, dbc.Button)) else html.Span(label), value], className="kv-row")


def direction_bar(value: float | None, limit: float, tone: str, title: str, zero: float = 50) -> html.Span:
    """Bar to the right (rise, good) or left (fall, bad) of ``zero``, in percent of the width; full at ``limit``."""
    rises = (value or 0) >= 0
    room = 100 - zero if rises else zero
    share = min(abs(value or 0) / limit, 1) * room if limit else 0
    side, start = ("left", zero) if rises else ("right", 100 - zero)
    return html.Span(html.Span(className=f"{tone} {'rises' if rises else 'falls'}",
                               style={side: f"{start:.1f}%", "width": f"{share:.1f}%"}),
                     className="direction-bar", title=title, style={"--zero": f"{zero:.1f}%"})


def chart_link(card: str, symbol: str, name: str) -> dbc.Button:
    """Company name that opens its live chart; ``card`` keeps the ids of two cards apart."""
    return dbc.Button(company_label(symbol, name), id={"type": "overview-chart", "card": card, "symbol": symbol},
                      color="link", className="kv-link", title="Open the live chart")


def note(*content) -> html.P:
    return html.P(list(content), className="text-muted small mb-0")


# ----- Signals -----

def _latest_predictions(db: Session, entity_ids: list[str]) -> dict[str, str]:
    """Id of the newest prediction of each entity that its signal is made of."""
    return {entity_id: str(prediction_id) for entity_id, prediction_id in db.execute(
        select(Prediction.entity_id, Prediction.prediction_id)
        .where(Prediction.entity_id.in_(entity_ids), Prediction.horizon.in_(SIGNAL_HORIZONS),
               Prediction.model_version != ENSEMBLE_MODEL_VERSION)
        .distinct(Prediction.entity_id).order_by(Prediction.entity_id, Prediction.created_at.desc())
    )}


def _direction(score: float) -> str:
    return "up" if score >= BUY_SCORE else "down" if score <= REDUCE_SCORE else "flat"


@cached_query(key_prefix="dashboard:signals", ttl=_SIGNALS_TTL)
def _strongest_signals(db_engine, limit: int) -> dict:
    """The strongest signals in either direction, as the Portfolio tab uses them."""
    with Session(db_engine) as db:
        signals = sorted(load_signals(db).values(), key=lambda s: (-abs(s.score), s.entity_id))
        top = signals[:limit]
        latest = _latest_predictions(db, [s.entity_id for s in top])
        ended, hit_rate, always_up = load_hit_rate(db)
    directions = Counter(_direction(s.score) for s in signals)
    return {
        **{name: directions[name] for name in ("up", "down", "flat")},
        "ended": ended, "hit_rate": hit_rate, "always_up": always_up,
        "top": [{"id": s.entity_id, "name": s.name, "direction": _direction(s.score),
                 "expected": s.expected_return_pct, "count": s.predictions,
                 "prediction": latest.get(s.entity_id)} for s in top],
    }


def _hit_rate_row(ended: int, rate: float | None, always_up: float | None = None) -> html.Div:
    if ended < MIN_SCORED:
        value = html.Strong(f"too few to judge ({ended})", className="text-muted")
    else:
        value = html.Strong(f"{rate:.0%} of {ended:,}", className="text-danger" if signals_fail(ended, rate, always_up) else "",
                            title=f"Has to beat {yardstick(always_up)}")
    return html.Div([html.Span(f"Right direction, {HIT_RATE_DAYS} days", title="Share of the ended 5- and 20-day predictions of a rise or fall"),
                     value], className="kv-row")


def signals_card(data: dict) -> html.Div:
    if not data["top"]:
        return html.Div(note(f"No predictions in the last {SIGNAL_MAX_AGE_DAYS} days."))
    rows = []
    # One scale for all rows; without a fall the bars start at the left edge
    moves = [signal["expected"] or 0 for signal in data["top"]]
    highest, lowest = max(*moves, 0), -min(*moves, 0)
    zero = lowest / (highest + lowest) * 100 if highest + lowest else 0
    unproven = signals_unproven(data["ended"], data["hit_rate"], data.get("always_up"))
    for signal in data["top"]:
        text, tone = percent_change(signal["expected"])
        if signal["direction"] == "flat":
            tone = "text-muted"
        count, label = signal["count"], company_label(signal["id"], signal["name"])
        if signal["prediction"]:
            label = dbc.Button(label, id={"type": "overview-prediction", "index": signal["prediction"]},
                               color="link", className="kv-link", title="Show the latest prediction")
        hint = f"Average expected return of {count} prediction{'' if count == 1 else 's'}"
        rows.append(html.Div([
            label if signal["prediction"] else html.Span(label),
            direction_bar(signal["expected"], highest if (signal["expected"] or 0) >= 0 else lowest, tone, hint, zero),
            html.Strong([direction_icon(signal["direction"]), f" {text}"], className=f"{tone} text-nowrap", title=hint),
        ], className="kv-row with-bar"))
    return html.Div([
        html.Div([
            html.Span([direction_icon("up"), f" {data['up']} rising"]),
            html.Span([direction_icon("down"), f" {data['down']} falling"]),
            html.Span(f"{data['flat']} unclear"),
        ], className="metric-meta mb-1"),
        *rows,
        _hit_rate_row(data["ended"], data["hit_rate"], data.get("always_up")),
        html.Small(f"From the 5 and 20 day predictions of the last {SIGNAL_MAX_AGE_DAYS} days"
                   + (". Hatched: not proven by past results" if unproven else ""),
                   className="text-muted d-block mt-2"),
    ], className="signal-chart unproven" if unproven else "signal-chart")


# ----- News mood -----

@cached_query(key_prefix="dashboard:mood", ttl=_MOOD_TTL)
def _news_mood(db_engine) -> dict:
    """Sentiment, most mentioned companies and topics, without reprints."""
    score = sentiment_overall_sql()
    with Session(db_engine) as db:
        for hours, label in _MOOD_WINDOWS:  # noqa: B007 (the last one is used below)
            original = (RawNews.fetched_at >= utc_now() - timedelta(hours=hours),
                        DataQualityScore.duplicate_of.is_(None))
            positive, negative, scored, total = db.execute(
                select(func.count().filter(score > SENTIMENT_THRESHOLD),
                       func.count().filter(score < -SENTIMENT_THRESHOLD), func.count(score), func.count())
                .select_from(RawNews)
                .join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
                .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
                .where(*original)
            ).one()
            if total:
                break
        else:
            return {"total": 0}

        articles = func.count(NewsEntityMapping.news_id.distinct())
        companies = db.execute(
            select(Entity.entity_id, Entity.entity_name, articles,
                   func.avg(func.coalesce(NewsEntityMapping.sentiment, score)))
            .join(NewsEntityMapping, NewsEntityMapping.entity_id == Entity.entity_id)
            .join(RawNews, RawNews.news_id == NewsEntityMapping.news_id)
            .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
            .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
            .where(*original, Entity.entity_type == "company", stands_for_something())
            .group_by(Entity.entity_id, Entity.entity_name)
            .order_by(articles.desc(), Entity.entity_id).limit(_LIST_LENGTH)
        ).all()
        topics = db.execute(
            select(NewsTopic.topic, func.count())
            .join(RawNews, RawNews.news_id == NewsTopic.news_id)
            .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
            .where(*original, NewsTopic.topic.in_(list(TOPICS)))
            .group_by(NewsTopic.topic).order_by(func.count().desc(), NewsTopic.topic).limit(_TOPIC_COUNT)
        ).all()
    return {
        "window": label, "total": total, "positive": positive, "negative": negative,
        "unknown": total - scored,
        "companies": [[entity_id, name, count, None if mood is None else float(mood)]
                      for entity_id, name, count, mood in companies],
        "topics": [[topic, count] for topic, count in topics],
    }


def _mood_tone(mood: float | None) -> str:
    if mood is None or abs(mood) <= SENTIMENT_THRESHOLD:
        return "text-muted"
    return "text-success" if mood > 0 else "text-danger"


def mood_card(data: dict) -> html.Div:
    total = data["total"]
    if not total:
        return html.Div(note("No analyzed articles in the last 7 days."))
    positive, negative = data["positive"], data["negative"]
    unknown = data.get("unknown", 0)  # missing in a cached answer of an older version
    neutral = total - positive - negative - unknown
    return html.Div([
        dbc.Progress([
            dbc.Progress(value=count / total * 100, color=color, bar=True)
            for count, color in ((positive, "success"), (neutral, "secondary"), (negative, "danger")) if count
        ], className="mb-1"),
        html.Div([
            html.Span(f"{positive} positive", className="text-success"),
            html.Span(f"{neutral} neutral"),
            html.Span(f"{negative} negative", className="text-danger"),
            html.Span(f"{unknown} unknown", className="text-muted") if unknown else None,
            html.Span(data["window"], className="ms-auto"),
        ], className="metric-meta mb-1"),
        *(html.Div([
            chart_link("mood", entity_id, name),
            direction_bar(mood, _FULL_MOOD, _mood_tone(mood),
                          "Mood unknown" if mood is None else f"Average mood {mood:+.2f}, from -1 to 1"),
            html.Strong(f"{count} article{'' if count == 1 else 's'}", className="text-nowrap"),
        ], className="kv-row with-bar") for entity_id, name, count, mood in data["companies"]),
        html.Div([
            html.A(dbc.Badge(f"{TOPICS[topic][0]} {count}", color="secondary"), href="#graph",
                   title="Topic and number of articles, details in the Graph tab")
            for topic, count in data["topics"]
        ], className="overview-topics") if data["topics"] else None,
    ])


# ----- Simulated trades -----

@cached_query(key_prefix="dashboard:simulations", ttl=_SIMULATIONS_TTL)
def _simulated_trades(db_engine) -> dict:
    """Results of the last simulations, in total and per horizon."""
    recent = TradingSimulation.created_at >= utc_now() - timedelta(days=_SIMULATION_DAYS)
    with Session(db_engine) as db:
        total = db.execute(select(*simulation_totals()).select_from(TradingSimulation).where(recent)).one()
        horizons = db.execute(
            select(TradingSimulation.horizon, *simulation_totals()).where(recent)
            .group_by(TradingSimulation.horizon).order_by(func.length(TradingSimulation.horizon),
                                                          TradingSimulation.horizon)
        ).all()
    return {**total._mapping, "horizons": [dict(row._mapping) for row in horizons]}


def simulations_card(data: dict) -> html.Div:
    if not data["total"]:
        return html.Div(note(f"No simulations in the last {_SIMULATION_DAYS} days."))
    won, won_tone, won_note = share_figure(data["won"], data["results"])
    result, tone = return_figure(data["result"], data["results"])

    def horizon_row(row):
        text, row_tone = return_figure(row["result"], row["results"])
        return kv_row(row["horizon"], html.Strong(
            f"{text}, {share_figure(row['won'], row['results'])[0]} in profit" if row["results"] else "no result yet",
            className=f"{row_tone} text-nowrap", title=f"{row['results']:,} trades with a result"))

    return html.Div([
        html.Div([
            html.Span([direction_icon("up"), f" {data['buy']:,} buy"]),
            html.Span([direction_icon("down"), f" {data['sell']:,} sell"]),
            html.Span(f"{data['total'] - data['buy'] - data['sell']:,} hold"),
        ], className="metric-meta mb-1"),
        kv_row("Trades in profit", html.Strong([won, html.Small(f" ({won_note})")], className=won_tone)),
        kv_row("Average result", html.Strong(result, className=tone)),
        kv_row("Average expected", html.Strong(percent_change(data["expected"])[0])),
        html.Div("Average result by horizon", className="overview-heading"),
        *map(horizon_row, data["horizons"]),
        html.Small(f"Last {_SIMULATION_DAYS} days, before costs", className="text-muted d-block mt-2"),
    ])


# ----- Connections -----

@cached_query(key_prefix="dashboard:connections", ttl=_CONNECTIONS_TTL)
def _connections() -> dict:
    """The findings of the Graph tab, without the graph."""
    graph = load_graph(_CONNECTION_DAYS, [])
    nodes = {node["id"]: node for node in graph["nodes"]}

    def name(node_id):
        return [node_id, nodes[node_id]["name"]]

    return {
        "companies": sum(node["kind"] == "company" and node["mentions"] > 0 for node in graph["nodes"]),
        "shared": sum(link["kind"] == "news" for link in graph["links"]),
        "stated": sum(link["kind"] == "relation" for link in graph["links"]),
        "central": [[*name(node_id), nodes[node_id]["mentions"]] for node_id in graph["bridges"][:3]],
        "against": [[*name(node_id), nodes[node_id]["prediction"]["move"]] for node_id in graph["contradictions"][:3]],
        "candidates": [[*name(item["id"]), nodes[item["via"]]["name"], item["score"]]
                       for item in graph["candidates"][:3]],
        "fresh": [[nodes[link["source"]]["name"], nodes[link["target"]]["name"]] for link in graph["fresh"][:3]],
    }


def connections_card(data: dict) -> html.Div:
    if not data["companies"]:
        return html.Div(note(f"No company in the news of the last {_CONNECTION_DAYS} days."))

    def section(title, hint, rows):
        return [html.Div(title, title=hint, className="overview-heading"), *rows] if rows else []

    def move(value):
        text, tone = percent_change(value)
        return html.Strong(text, className=tone)

    found = [
        *section("Price against the news", "The news said one thing, the price did the other", [
            kv_row(chart_link("against", symbol, name), move(value)) for symbol, name, value in data["against"]]),
        *section("No news, but closely connected", "An estimate from companies with news, not a signal", [
            kv_row(chart_link("candidate", symbol, name), html.Strong(
                f"via {via}", className="text-success" if score > 0 else "text-danger",
                title="Estimated effect: " + ("positive" if score > 0 else "negative")))
            for symbol, name, via, score in data["candidates"]]),
        *section("New connections", "Since this week, not in the month before", [
            html.Div(f"{first} / {second}", className="small") for first, second in data["fresh"]]),
        *section("Key companies", "They connect the most others", [
            kv_row(chart_link("central", symbol, name), html.Strong(f"{count} article{'' if count == 1 else 's'}"))
            for symbol, name, count in data["central"]]),
    ]
    return html.Div([
        kv_row("Companies in the news", html.Strong(f"{data['companies']:,}")),
        kv_row("Pairs that share articles", html.Strong(f"{data['shared']:,}")),
        kv_row("Relations stated by the news", html.Strong(f"{data['stated']:,}")),
        *(found or [html.Div(note("Nothing unusual stands out."), className="mt-2")]),
        html.Small(f"Last {_CONNECTION_DAYS} days", className="text-muted d-block mt-2"),
    ])


# ----- Pipeline health -----

@cached_query(key_prefix="dashboard:health", ttl=_HEALTH_TTL)
def _pipeline_health(db_engine) -> dict:
    """Time of the latest result of each step, and the problems logged in a day."""
    with Session(db_engine) as db:
        latest = {
            label: db.scalar(select(func.max(column)))
            for label, column in (
                ("Article fetched", RawNews.fetched_at),
                ("Article analyzed", ProcessedNews.processing_timestamp),
                ("Prediction made", Prediction.created_at),
            )
        }
        levels = dict(db.execute(
            select(SystemLog.level, func.count())
            .where(SystemLog.level.in_(("ERROR", "WARNING")),
                   SystemLog.timestamp >= utc_now() - timedelta(hours=24))
            .group_by(SystemLog.level)
        ).tuples().all())
        last_error = db.execute(
            select(SystemLog.timestamp, SystemLog.component, SystemLog.message)
            .where(SystemLog.level == "ERROR", SystemLog.timestamp >= utc_now() - timedelta(hours=24))
            .order_by(SystemLog.timestamp.desc()).limit(1)
        ).first()
    return {"latest": {label: time and time.isoformat() for label, time in latest.items()},
            "errors": levels.get("ERROR", 0), "warnings": levels.get("WARNING", 0),
            "last_error": last_error and {
                "time": last_error.timestamp.isoformat(), "component": last_error.component,
                # The first line names the problem, the rest is a traceback
                "message": redact_text((last_error.message or "").strip().partition("\n")[0])[:_ERROR_LENGTH]}}


@cached_query(key_prefix="dashboard:backlog", ttl=_BACKLOG_TTL)
def _backlog(db_engine) -> dict[str, int]:
    with Session(db_engine) as db:
        return count_backlog(db)


def _waiting(backlog: dict[str, int]) -> list:
    """The steps with open articles, or that there are none."""
    waiting = [(BACKFILL_PHASES[step], count) for step, count in backlog.items() if count]
    if not waiting:
        return [kv_row("Articles waiting", html.Strong("none"))]
    return [
        html.Div("Articles waiting for", className="overview-heading", title="One article can wait for several steps"),
        html.Div([html.A(dbc.Badge(f"{name} {count:,}", color="secondary"), href="#control",
                         title="The next pipeline run continues here. Single steps start in Agent Control.")
                  for name, count in waiting], className="overview-topics mt-0"),
    ]


def health_card(data: dict) -> html.Div:
    rows, old = [], False
    for label, stored in data["latest"].items():
        if not stored:
            old = True
            rows.append(kv_row(label, html.Strong("never", className="text-muted")))
            continue
        time = datetime.fromisoformat(stored)
        age = utc_now() - time
        old = old or age > _OLD_AFTER
        rows.append(kv_row(label, html.Strong(
            format_time_ago(age), className="text-warning" if age > _OLD_AFTER else "",
            title=f"{local_time(time):%Y-%m-%d %H:%M}")))
    errors, warnings = data["errors"], data["warnings"]
    if errors:
        dot, state = "danger", "Errors in the last 24 hours"
    elif old:
        dot, state = "idle", "Some steps have no new results"
    else:
        dot, state = "", "Everything is up to date"
    return html.Div([
        html.Div([html.Span(className=f"status-dot {dot} me-2".replace("  ", " ")), html.Strong(state)],
                 className="mb-1"),
        *rows,
        kv_row("Errors, 24 hours", html.Strong(f"{errors:,}", className="text-danger" if errors else "")),
        kv_row("Warnings, 24 hours", html.Strong(f"{warnings:,}", className="text-warning" if warnings else "")),
        *(_waiting(data["waiting"]) if "waiting" in data else []),
        html.Div([
            html.Div(f"Latest error, {local_time(datetime.fromisoformat(error['time'])):%H:%M}"
                     + (f", {error['component']}" if error["component"] else ""), className="overview-heading"),
            html.Div(strip_emoji(error["message"]), className="small"),
        ]) if (error := data.get("last_error")) else None,
        note("Start or check the pipeline in ", html.A("Agent Control", href="#control"), ".") if old else None,
    ])


# ----- Callbacks -----

def load_failed() -> html.Div:
    """Shown instead of a card's content: a failed query is no empty database."""
    return html.Div(icon_text("triangle-alert", "Could not be loaded. Details are in the server log."),
                    className="text-warning small")


def _safely(render, load) -> html.Div:
    """One failing card must not take the others with it."""
    try:
        return render(load())
    except Exception:
        logger.exception("Dashboard: %s failed", render.__name__)
        return load_failed()


def register_callbacks(app) -> None:
    app.clientside_callback(_HIDE_CARDS, [Output(card, "style") for card, _ in _HIDEABLE],
                            Input(HIDDEN_CARDS, "value"))

    # One callback per card: a hidden card costs nothing, and building the graph delays no other
    for body_id, render, load in (
        ("overview-signals", signals_card, lambda: _strongest_signals(engine, _SIGNAL_COUNT)),
        ("overview-mood", mood_card, lambda: _news_mood(engine)),
        ("overview-health", health_card, lambda: {**_pipeline_health(engine), "waiting": _backlog(engine)}),
        ("overview-simulations", simulations_card, lambda: _simulated_trades(engine)),
        ("overview-connections", connections_card, _connections),
    ):
        def update_card(_tick, render=render, load=load):
            return _safely(render, load)

        live_callback(app, Output(body_id, "children"), calm_tick(), card=f"{body_id}-card")(update_card)

    @app.callback(
        [Output("prediction-modal", "is_open", allow_duplicate=True),
         Output("prediction-detail-cache", "data", allow_duplicate=True),
         Output("current-prediction-id", "data", allow_duplicate=True)],
        Input({"type": "overview-prediction", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def open_prediction(_clicks):
        # A refresh adds new buttons, which also triggers this callback
        if not ctx.triggered[0]["value"]:
            raise PreventUpdate
        prediction_id = ctx.triggered_id["index"]
        return True, {"prediction_id": prediction_id, "load_performance": True}, prediction_id

    @app.callback(
        [Output("tabs", "active_tab", allow_duplicate=True),
         Output("chart-tabs-store", "data", allow_duplicate=True)],
        Input({"type": "overview-chart", "card": ALL, "symbol": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )
    def open_company_chart(_clicks, charts):
        if not ctx.triggered[0]["value"] or not charts:
            raise PreventUpdate
        return "charts", open_chart(charts, "", ctx.triggered_id["symbol"], "3mo")[0]
