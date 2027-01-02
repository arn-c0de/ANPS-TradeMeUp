"""Dashboard tab: metrics, news, market regime and activity."""

import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from src.gui.components import metric_card
from src.gui.tabs import dashboard_overview
from src.gui.utils.article_companies import companies_of, company_logos
from src.gui.utils.article_list import mood_icon
from src.gui.utils.icons import icon, icon_text, strip_emoji
from src.gui.utils.tables import hide_on_phones
from src.gui.utils.time_format import local_time
from src.models.analysis import FactVerification, SurpriseScore
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.services.market_regime import latest_regime
from src.utils.cache import cached_query
from src.utils.file_tail import tail_lines
from src.utils.json_helpers import ensure_dict as _ensure_dict
from src.utils.redact import redact_text
from src.utils.urls import public_web_link

logger = logging.getLogger(__name__)


# Seconds a result is reused. Counting whole tables and scoring 30 days of
# outcomes on every tick of every open browser grows with the data.
_TOTALS_TTL = 30

# Card -> column that tells when a row was added
_COUNTED = {
    "news": RawNews.fetched_at,
    "processed": ProcessedNews.processing_timestamp,
    "predictions": Prediction.created_at,
    "surprises": SurpriseScore.created_at,
    "fact_checks": FactVerification.verified_at,
    "simulations": TradingSimulation.created_at,
}


@cached_query(key_prefix="dashboard:totals", ttl=_TOTALS_TTL)
def _table_totals(engine) -> dict[str, int]:
    """Number of rows per counted table; each one scans its whole table."""
    with Session(engine) as db:
        return {
            name: db.scalar(select(func.count()).select_from(column.class_)) or 0
            for name, column in _COUNTED.items()
        }


def _recent_counts(engine) -> dict[str, tuple[int, int]]:
    """(last hour, last 24 hours) per counted table, read from the index of its time column."""
    now = datetime.now(UTC)
    hour_ago = now - timedelta(hours=1)
    day_ago = now - timedelta(hours=24)
    with Session(engine) as db:
        return {
            name: tuple(db.execute(select(
                func.count().filter(column >= hour_ago), func.count(),
            ).where(column >= day_ago)).one())
            for name, column in _COUNTED.items()
        }


def get_metrics(engine):
    """Get dashboard metrics"""
    try:
        recent = _recent_counts(engine)
        # A total may be some seconds old, but never below what came in since
        totals = {name: max(total, recent[name][1]) for name, total in _table_totals(engine).items()}
        total_news = totals["news"]

        # Show different layout depending on whether data exists
        if total_news == 0:
            return dbc.Row([
                dbc.Col([
                    dbc.Alert([
                        html.H4(icon_text("rocket", "Welcome to ANPS-TradeMeUp!"), className="alert-heading"),
                        html.Hr(),
                        html.P("The database is empty. The buttons at the top right fill it:", className="mb-3"),
                        html.Ul([
                            html.Li([html.Strong("Fetch RSS"), " collects news once, without a language model."]),
                            html.Li([html.Strong("Start Auto"), " collects and analyses news until you stop it. "
                                     "It needs a language model, see the settings."]),
                            html.Li(["To try it with three articles, click ", html.Strong("Run Quick Test"), " in Agent Control."]),
                        ]),
                        html.P([icon("book-open", "me-1"), "More info: ", html.Code("docs/setup/QUICKSTART.md")], className="mb-0")
                    ], color="info", className="shadow")
                ], width=12)
            ])

        def count_card(icon_name, label, name, tab):
            inc_1h, inc_24h = recent[name]
            return dbc.Col(
                html.A(metric_card(icon_name, label, f"{totals[name]:,}",
                                   meta_left=f"+{inc_1h} 1h", meta_right=f"+{inc_24h} 24h"),
                       href=f"#{tab}", className="card-target"),
                xs=6, sm=4, lg=2,
            )

        return html.Div([
            dbc.Row([
                count_card("newspaper", "Articles", "news", "news"),
                count_card("brain", "Analyzed", "processed", "news"),
                count_card("sparkles", "Predictions", "predictions", "predictions"),
                count_card("target", "Surprises", "surprises", "statistics"),
                count_card("shield-check", "Fact Checks", "fact_checks", "statistics"),
                count_card("flask-conical", "Simulations", "simulations", "simulations"),
            ], className="g-2 mb-3")
        ])
    except Exception:
        logger.exception("Dashboard: the counters failed")
        return dashboard_overview.load_failed()


def _short_time(fetched: datetime | None) -> str:
    """Time of day, with the weekday if it was not today."""
    if not fetched:
        return "N/A"
    fetched = local_time(fetched)
    return fetched.strftime("%H:%M" if fetched.date() == datetime.now().date() else "%a %H:%M")


def get_recent_news(engine, limit=50):
    """Get recent news table with configurable limit"""
    try:
        with Session(engine) as db:
            recent = db.execute(select(
                RawNews.news_id, RawNews.fetched_at, RawNews.source, RawNews.title, RawNews.url,
                sentiment_overall_sql().label("sentiment"),
            ).outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id).order_by(desc(RawNews.fetched_at)).limit(limit)).all()

            if not recent:
                return html.P("No news yet. \"Fetch RSS\" at the top right collects some.", className="text-muted small mb-0")
            companies = companies_of(db, [news.news_id for news in recent])

        rows = []
        for news in recent:
            rows.append(html.Tr([
                html.Td(_short_time(news.fetched_at), className="text-muted text-nowrap"),
                html.Td(
                    html.A(news.title, href=public_web_link(news.url), target="_blank",
                           rel="noopener noreferrer", className="news-title", title=news.title),
                    className="cell-fill",
                ),
                html.Td(company_logos(companies.get(news.news_id, []))),
                html.Td(mood_icon(news.sentiment), className="text-center"),
                html.Td(news.source, className="text-muted text-nowrap"),
            ]))

        return hide_on_phones(dbc.Table([
            html.Thead(html.Tr([
                html.Th("Time"),
                html.Th("Title"),
                html.Th("Companies"),
                html.Th("Mood", title="Sentiment of the article, empty until it is analyzed"),
                html.Th("Source")
            ])),
            html.Tbody(rows)
        ], hover=True, size="sm"), "Companies", "Source")
    except Exception:
        logger.exception("Dashboard: the recent news failed")
        return dashboard_overview.load_failed()


def get_market_regime(engine):
    """Get current market regime"""
    try:
        with Session(engine) as db:
            regime = latest_regime(db)

            if not regime:
                return html.Small("No current market regime. The pipeline determines it on every run.", className="text-muted")

            # Extract data within session context to avoid lazy loading issues
            # regime is a JSONB column with volatility, trend, risk_appetite, liquidity
            regime_dict = _ensure_dict(regime.regime, {})
            vol_regime = regime_dict.get('volatility', 'unknown')
            trend_regime = regime_dict.get('trend', 'unknown')
            risk_appetite = regime_dict.get('risk_appetite', 'unknown')
            liquidity = regime_dict.get('liquidity', 'unknown')
            created_str = local_time(regime.created_at).strftime('%Y-%m-%d %H:%M') if regime.created_at else "N/A"

            vol_colors = {"low": "success", "medium": "warning", "high": "danger"}
            trend_colors = {"bull": "success", "bear": "danger", "sideways": "secondary"}

            return html.Div([
                *(
                    html.Div([html.Span(label), dbc.Badge(value.replace("_", " ").upper(), color=color)],
                             className="kv-row")
                    for label, value, color in (
                        ("Volatility", vol_regime, vol_colors.get(vol_regime, "secondary")),
                        ("Trend", trend_regime, trend_colors.get(trend_regime, "secondary")),
                        ("Risk Appetite", risk_appetite, "info"),
                        ("Liquidity", liquidity, "primary"),
                    )
                ),
                html.Small(
                    f"Detected {created_str}",
                    className="text-muted d-block mt-2"
                )
            ])
    except Exception as e:
        logger.error("Error loading market regime: %s", e, exc_info=True)
        return html.Div([
            html.P(icon_text("triangle-alert", "Error loading regime data"), className="text-warning mb-2"),
            html.Small("Details are in the server log", className="text-muted")
        ])


def get_live_agent_activity():
    """Get live agent activity status"""
    # Check if pipeline log file exists
    log_file = Path("logs/pipeline_activity.log")

    if not log_file.exists():
        # Show friendly startup message instead of "No logs available"
        return html.Div([
            html.Div([
                html.Span(className="status-dot me-2"),
                html.Strong("Dashboard Active", className="text-success")
            ], className="mb-2"),
            html.P(["No activity yet. Start the pipeline at the top right or in ",
                    html.A("Agent Control", href="#control"), "."], className="text-muted small mb-0"),
        ])

    try:
        recent_lines = tail_lines(log_file, 10)

        if not recent_lines:
            return html.Div([
                html.Div([
                    html.Span(className="status-dot idle me-2"),
                    html.Strong("System Idle", className="text-muted")
                ], className="mb-2")
            ])

        # Parse and display activity
        activities = []
        for line in recent_lines:
            line = line.strip()
            # Skip blank messages and "-----" separators
            if not re.search(r"\w", line.split(": ", 1)[-1].rpartition("]")[2]) or line.endswith(":"):
                continue

            line = redact_text(line)

            # Determine status color based on keywords
            if "ERROR" in line or "FAILED" in line:
                color = "danger"
                icon_name = "circle-x"
            elif "SUCCESS" in line or "COMPLETED" in line:
                color = "success"
                icon_name = "circle-check"
            elif "PROCESSING" in line or "RUNNING" in line:
                color = "primary"
                icon_name = "loader-circle"
            elif "STARTING" in line:
                color = "info"
                icon_name = "play"
            else:
                color = "secondary"
                icon_name = "circle-dot"

            # "[2027-01-02 02:15:53] INFO: >> PHASE 17" -> 02:15 and "PHASE 17"; the icon shows the level
            parts = re.fullmatch(r"\[\S+ (\d\d:\d\d)[^\]]*\] \w+:\s*(?:>>\s*)?(.+)", line)
            time, message = parts.groups() if parts else ("", line)
            activities.append(
                html.Div([
                    icon(icon_name, f"text-{color}"),
                    html.Span(time, className="news-time") if time else None,
                    html.Small(strip_emoji(message)[:100], title=line)
                ], className="activity-row")
            )

        return html.Div(activities if activities else [
            html.Div([
                html.Span(className="status-dot idle me-2"),
                html.Strong("System Idle", className="text-muted")
            ])
        ])

    except Exception as e:
        logger.error("Error reading the activity log: %s", e, exc_info=True)
        return html.Div([
            icon("triangle-alert", "text-warning me-1"),
            html.Small("The activity log could not be read", className="text-muted")
        ])
