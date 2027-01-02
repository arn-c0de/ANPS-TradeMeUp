"""System Health tab: what each agent stored last, and how far the articles of the day got."""
from datetime import datetime, timedelta

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.gui.utils.time_format import format_time_ago, local_time
from src.models.analysis import (
    FactVerification,
    ImpactScore,
    MarketRegime,
    SignalDecayModel,
    SurpriseScore,
)
from src.models.data_quality import DataQualityScore
from src.models.database import utc_now
from src.models.entities import NewsEntityMapping
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.utils.cache import cached_query

_TTL = 30
_RECENT = timedelta(hours=24)

# (number, name, column with the time of a result, condition). Without a column the
# agent stores nothing that has a time, so nothing can be said about its last run.
AGENTS = (
    ("1", "Data Ingestion", RawNews.fetched_at, None),
    ("1.5", "Data Quality", DataQualityScore.created_at, None),
    ("2", "Content Understanding", ProcessedNews.processing_timestamp, None),
    ("2.5", "Fact Verification", FactVerification.verified_at, None),
    ("3", "Entity Mapping", NewsEntityMapping.created_at, None),
    ("4", "Impact Scoring", ImpactScore.created_at, None),
    ("4.5", "Surprise Quantification", SurpriseScore.created_at, None),
    ("5", "Market Regime Detection", MarketRegime.created_at, None),
    ("5.5", "Signal Decay", SignalDecayModel.created_at, None),
    ("5.6", "Correlation Analysis", None, None),
    ("6", "Predictions", Prediction.created_at, Prediction.model_version != ENSEMBLE_MODEL_VERSION),
    ("6.5", "Confidence Calibration", None, None),
    ("7", "Meta-Strategy", Prediction.created_at, Prediction.model_version == ENSEMBLE_MODEL_VERSION),
    ("7.5", "Scenario Generation", None, None),
    ("8.5", "Trading Simulation", TradingSimulation.created_at, None),
    ("12.5", "Model Performance Monitor", None, None),
    ("13", "A/B Testing Framework", None, None),
)


@cached_query(key_prefix="system:agents", ttl=_TTL)
def load_agent_results(engine) -> dict[str, list]:
    """Agent number -> [time of the latest result, results of the last 24 hours]."""
    since, found = utc_now() - _RECENT, {}
    with Session(engine) as db:
        for number, _, column, condition in AGENTS:
            if column is None:
                continue
            where = () if condition is None else (condition,)
            latest = db.scalar(select(func.max(column)).where(*where))
            recent = db.scalar(select(func.count()).select_from(column.class_).where(column >= since, *where))
            found[number] = [latest and latest.isoformat(), recent]
    return found


def _chip(number: str, name: str, result: list | None) -> html.Div:
    if result is None:
        dot, text, title = "idle", "not recorded", "This agent stores no result with a time, so its last run is unknown"
    elif result[0] is None:
        dot, text, title = "idle", "no result", "Nothing stored yet"
    else:
        time = datetime.fromisoformat(result[0])
        age = utc_now() - time
        dot = "" if age <= _RECENT else "idle"
        text = format_time_ago(age)
        title = f"Latest result {local_time(time):%Y-%m-%d %H:%M}, {result[1]:,} in the last 24 hours"
    return html.Div([
        html.Span(className=f"status-dot {dot}".strip()),
        html.Span(name, className="agent-name"),
        html.Span(text, className="agent-result"),
        html.Span(number, className="agent-id"),
    ], className="agent-chip", title=title)


def agent_status(results: dict[str, list]) -> html.Div:
    return html.Div([
        html.Div([_chip(number, name, results.get(number)) for number, name, *_ in AGENTS], className="agent-grid"),
        html.Small("Green: a result in the last 24 hours. Gray: none, which is normal for an agent that found "
                   "nothing to do. Errors are in the server logs below.", className="text-muted d-block mt-2"),
    ])


@cached_query(key_prefix="system:funnel", ttl=_TTL)
def load_funnel(engine) -> list[list]:
    """[step, articles] for what was fetched in the last 24 hours."""
    recent = RawNews.fetched_at >= utc_now() - _RECENT
    with Session(engine) as db:
        def reached(model, *criteria):
            return db.scalar(select(func.count()).select_from(RawNews).where(
                recent, select(model.news_id).where(model.news_id == RawNews.news_id, *criteria).exists()))

        return [
            ["Fetched", db.scalar(select(func.count()).select_from(RawNews).where(recent))],
            ["Quality checked", reached(DataQualityScore)],
            ["No reprint of another", reached(DataQualityScore, DataQualityScore.duplicate_of.is_(None))],
            ["Analyzed", reached(ProcessedNews)],
            ["Mapped to a company", reached(NewsEntityMapping)],
            ["Impact scored", reached(ImpactScore)],
        ]


def funnel_view(steps: list[list]) -> html.Div:
    fetched = steps[0][1]
    if not fetched:
        return html.Div(html.Small("No article fetched in the last 24 hours.", className="text-muted"))
    return html.Div([
        html.Div("Articles of the last 24 hours", className="overview-heading mt-0 mb-1"),
        *(html.Div([
            html.Span(name), dbc.Progress(value=count / fetched * 100, color="success"),
            html.Strong(f"{count:,}"), html.Span(f"{count / fetched:.0%}"),
        ], className="funnel-row") for name, count in steps),
    ])
