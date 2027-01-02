"""
Dashboard Tab - Overview and Key Metrics
"""

import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import Input, Output, State, dcc, html
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from src.gui.components import metric_card
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import icon, icon_text, strip_emoji
from src.gui.utils.plot_theme import (
    ACCENT,
    OVERVIEW_CONFIG,
    apply_dark_theme,
    loading_figure,
    message_figure,
)
from src.gui.utils.ticks import live_callback, tab_tick
from src.gui.utils.time_format import format_time_ago, format_time_left
from src.gui.utils.triggers import parse_component_id
from src.models.analysis import FactVerification, MarketRegime, SurpriseScore
from src.models.database import engine
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.utils.file_tail import iter_lines_reversed, tail_lines
from src.utils.json_helpers import ensure_dict as _ensure_dict
from src.utils.log_retention import LOG_RETENTION_HOURS
from src.utils.prediction_math import FLAT_RETURN_TOLERANCE_PCT
from src.utils.redact import redact_text
from src.utils.urls import public_web_link

logger = logging.getLogger(__name__)

# Below this many finished predictions an accuracy is mostly chance
MIN_ACCURACY_SAMPLES = 30

_SERVER_LOG_CARD_LIMIT = 120
_SERVER_LOG_MODAL_LIMIT = 500
_FLAT_LOG_FILES = (
    Path("logs/pipeline_activity.log"),
    Path("logs/dashboard.log"),
)
_FLAT_LOG_PATTERN = re.compile(
    r"^\[(?P<timestamp>[^\]]+)\]\s+(?P<level>[A-Z]+):\s*(?P<message>.*)$"
)


def _as_naive_datetime(value):
    if value is None:
        return datetime.min
    return value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value


def _build_log_viewer(content_id: str, end_marker_id: str) -> html.Div:
    return html.Div([
        html.Pre(id=content_id, style={"whiteSpace": "pre-wrap", "wordBreak": "break-word", "font": "inherit"}),
        html.Div(id=end_marker_id, style={"height": "1px"}),
    ])


_CLIENTSCRIPT_SERVER_LOGS_SCROLL = """
function(cardLogs, modalLogs, modalOpen, liveEnabled) {
    window.serverLogFollowState = window.serverLogFollowState || {};

    const configs = [
        ['server-logs-scroll-container', 'server-logs-end-marker'],
        ['server-logs-modal-scroll-container', 'server-logs-modal-end-marker']
    ];

    function bindScroll(containerId) {
        const container = document.getElementById(containerId);
        if (!container || container.dataset.logFollowBound === '1') {
            return;
        }
        container.dataset.logFollowBound = '1';
        window.serverLogFollowState[containerId] = true;
        container.addEventListener('scroll', function() {
            const nearBottom = container.scrollTop + container.clientHeight >= container.scrollHeight - 80;
            window.serverLogFollowState[containerId] = nearBottom;
        });
    }

    configs.forEach(function(config) {
        bindScroll(config[0]);
    });

    if (!liveEnabled) {
        return '';
    }

    setTimeout(function() {
        configs.forEach(function(config) {
            const containerId = config[0];
            const container = document.getElementById(containerId);
            if (!container) {
                return;
            }
            if (containerId === 'server-logs-modal-scroll-container' && !modalOpen) {
                return;
            }
            const shouldFollow = window.serverLogFollowState[containerId] !== false;
            if (shouldFollow) {
                container.scrollTop = Math.max(container.scrollHeight - container.clientHeight, 0);
            }
        });
    }, 0);

    return '';
}
"""


def create_layout():
    """Create dashboard tab layout"""
    return html.Div([
        # Note: Shared stores are now in main app.py layout

        dbc.Container([
        html.Div(id="dashboard-metrics", className="load-area"),

        # Market: what came in and what it means
        dbc.Row([
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("newspaper", "Recent News"))),
                    dbc.CardBody(
                        html.Div(id="recent-news-table", className="load-area",
                                 style={"height": "430px", "overflowY": "auto"}),
                        className="py-1",
                    ),
                ], className="h-100"),
                lg=8,
            ),
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("thermometer", "Market Regime"))),
                    dbc.CardBody(html.Div(id="market-regime-display", className="load-area"), className="py-2"),
                ], className="mb-3"),
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("trophy", "Top Performers")),
                        dcc.Dropdown(
                            id="top-performers-timeframe",
                            options=[
                                {'label': '1h', 'value': '1h'},
                                {'label': '12h', 'value': '12h'},
                                {'label': '24h', 'value': '24h'},
                                {'label': '5d', 'value': '5d'},
                                {'label': '30d', 'value': '30d'},
                                {'label': '1y', 'value': '1y'},
                                {'label': 'All', 'value': 'all'}
                            ],
                            value='24h',
                            clearable=False,
                            style={"width": "84px", "flex": "none"}
                        )
                    ]),
                    dbc.CardBody(html.Div(id="top-performers-list", className="load-area fill-scroll"),
                                 className="py-1"),
                ]),
            ], lg=4, className="fill-col"),
        ], className="row-gap-3 mb-3"),

        # Pipeline: how well and what it is doing
        dbc.Row([
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("chart-line", "Model Accuracy")),
                        html.Span("Last 30 days", className="text-muted small"),
                    ]),
                    dbc.CardBody([
                        html.Div(id="horizon-accuracy", className="load-area mb-2"),
                        dcc.Graph(id="performance-chart", figure=loading_figure(), config=OVERVIEW_CONFIG, style={"height": "220px"}),
                    ], className="py-2"),
                ], className="h-100"),
                lg=8,
            ),
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("activity", "Agent Activity"))),
                    dbc.CardBody(
                        html.Div(id="live-agent-activity", className="load-area",
                                 style={"maxHeight": "320px", "overflowY": "auto"}),
                        className="py-2",
                    ),
                ], className="h-100"),
                lg=4,
            ),
        ], className="row-gap-3 mb-3"),

        dbc.Card([
            dbc.CardHeader([
                html.H5(icon_text("scroll-text", "Server Logs")),
                html.Div([
                    html.Span(f"Last {LOG_RETENTION_HOURS}h, pauses while scrolled up",
                              className="text-muted small"),
                    dbc.Switch(id="server-logs-live-toggle", label="Live", value=True, className="mb-0"),
                    dbc.Button(icon("maximize"), id="open-server-logs-modal", color="secondary",
                               outline=True, size="sm", title="Fullscreen"),
                ], className="card-tools"),
            ]),
            dbc.CardBody([
                html.Div(
                    id="server-logs-scroll-container",
                    className="log-view",
                    style={"height": "220px", "overflowY": "auto"},
                    children=_build_log_viewer("server-logs-display", "server-logs-end-marker"),
                ),
                html.Div(id="server-logs-scroll-trigger", style={"display": "none"}),
            ]),
        ]),
        dbc.Modal(
            [
                dbc.ModalHeader(
                    dbc.ModalTitle(icon_text("scroll-text", "Server Logs Fullscreen")),
                    close_button=False,
                ),
                dbc.ModalBody(
                    [
                        html.Small(
                            "Live view only follows new entries while you stay at the bottom.",
                            className="text-muted d-block mb-2",
                        ),
                        html.Div(
                            id="server-logs-modal-scroll-container",
                            className="log-view",
                            style={"height": "68vh", "overflowY": "auto"},
                            children=_build_log_viewer("server-logs-modal-display", "server-logs-modal-end-marker"),
                        ),
                    ]
                ),
                dbc.ModalFooter(
                    dbc.Button("Close", id="close-server-logs-modal", color="secondary")
                ),
            ],
            id="server-logs-modal",
            is_open=False,
            size="xl",
            scrollable=False,
            centered=True,
        )
        ], fluid=True)
    ])


def get_metrics(engine):
    """Get dashboard metrics"""
    try:
        with Session(engine) as db:
            # Use timezone-aware UTC time for PostgreSQL compatibility
            now = datetime.now(UTC)
            hour_ago = now - timedelta(hours=1)
            day_ago = now - timedelta(hours=24)

            def counts(timestamp_column):
                """(total, last hour, last 24h) in a single scan."""
                return db.execute(select(
                    func.count(),
                    func.count().filter(timestamp_column >= hour_ago),
                    func.count().filter(timestamp_column >= day_ago),
                )).one()

            total_news, news_1h, news_24h = counts(RawNews.fetched_at)
            total_processed, processed_1h, processed_24h = counts(ProcessedNews.processing_timestamp)
            total_predictions, predictions_1h, predictions_24h = counts(Prediction.created_at)
            total_surprises, surprises_1h, surprises_24h = counts(SurpriseScore.created_at)
            total_fact_checks, fact_checks_1h, fact_checks_24h = counts(FactVerification.verified_at)
            total_simulations, simulations_1h, simulations_24h = counts(TradingSimulation.created_at)

        # Show different layout depending on whether data exists
        if total_news == 0:
            return dbc.Row([
                dbc.Col([
                    dbc.Alert([
                        html.H4(icon_text("rocket", "Welcome to ANPS-TradeMeUp!"), className="alert-heading"),
                        html.Hr(),
                        html.P("The database is empty. Start the pipeline to collect data:", className="mb-3"),
                        html.Ul([
                            html.Li([html.Strong("Option 1:"), " Go to the Agent Control tab and click 'Run Full Pipeline'"]),
                            html.Li([html.Strong("Option 2:"), " Run: ", html.Code("python scripts/run_mvp_pipeline.py")]),
                            html.Li([html.Strong("Option 3:"), " Quick test: ", html.Code("python scripts/run_ingestion.py")])
                        ]),
                        html.P([icon("book-open", "me-1"), "More info: ", html.Code("docs/setup/QUICKSTART.md")], className="mb-0")
                    ], color="info", className="shadow")
                ], width=12)
            ])

        def count_card(icon_name, label, value, inc_1h, inc_24h):
            return dbc.Col(
                metric_card(icon_name, label, f"{value:,}",
                            meta_left=f"+{inc_1h} 1h", meta_right=f"+{inc_24h} 24h"),
                xs=6, sm=4, lg=2,
            )

        return html.Div([
            dbc.Row([
                count_card("newspaper", "Articles", total_news, news_1h, news_24h),
                count_card("brain", "LLM", total_processed, processed_1h, processed_24h),
                count_card("sparkles", "Predictions", total_predictions, predictions_1h, predictions_24h),
                count_card("target", "Surprises", total_surprises, surprises_1h, surprises_24h),
                count_card("shield-check", "Fact Checks", total_fact_checks, fact_checks_1h, fact_checks_24h),
                count_card("flask-conical", "Simulations", total_simulations, simulations_1h, simulations_24h),
            ], className="g-2 mb-3")
        ])
    except Exception:
        return dbc.Row([
            dbc.Col([
                dbc.Alert(
                    icon_text("triangle-alert", "Unable to load metrics. Database may be empty. Run the pipeline to generate data."),
                    color="warning"
                )
            ], width=12)
        ])


def get_recent_news(engine, limit=50):
    """Get recent news table with configurable limit"""
    try:
        with Session(engine) as db:
            recent = db.execute(select(
                RawNews.fetched_at, RawNews.source, RawNews.title, RawNews.url
            ).order_by(desc(RawNews.fetched_at)).limit(limit)).all()

            if not recent:
                return html.P("No news available. Run Agent 1 (Ingestion) to fetch news.", className="text-muted")

        rows = []
        for news in recent:
            rows.append(html.Tr([
                html.Td(news.fetched_at.strftime("%H:%M") if news.fetched_at else "N/A", className="text-muted"),
                html.Td(
                    html.A(news.title, href=public_web_link(news.url), target="_blank",
                           rel="noopener noreferrer", className="news-title", title=news.title),
                    className="cell-fill",
                ),
                html.Td(news.source, className="text-muted text-nowrap"),
            ]))

        return dbc.Table([
            html.Thead(html.Tr([
                html.Th("Time"),
                html.Th("Title"),
                html.Th("Source")
            ])),
            html.Tbody(rows)
        ], hover=True, size="sm")
    except Exception:
        return html.P(icon_text("triangle-alert", "Unable to load recent news. Database may be empty."), className="text-warning")


def get_market_regime(engine):
    """Get current market regime"""
    try:
        with Session(engine) as db:
            # timestamp, not created_at: the rest of the pipeline picks the
            # current regime by effective time, and the index is on timestamp.
            regime = db.scalar(select(MarketRegime).order_by(desc(MarketRegime.timestamp)).limit(1))

            if not regime:
                return html.Div([
                    html.Small(icon_text("thermometer", "No market regime data yet"), className="text-muted mb-1", style={"fontSize": "0.75rem"}),
                    html.Small("Run Agent 5 (Regime Detection)", className="text-muted", style={"fontSize": "0.65rem"})
                ])

            # Extract data within session context to avoid lazy loading issues
            # regime is a JSONB column with volatility, trend, risk_appetite, liquidity
            regime_dict = _ensure_dict(regime.regime, {})
            vol_regime = regime_dict.get('volatility', 'unknown')
            trend_regime = regime_dict.get('trend', 'unknown')
            risk_appetite = regime_dict.get('risk_appetite', 'unknown')
            liquidity = regime_dict.get('liquidity', 'unknown')
            created_str = regime.created_at.strftime('%Y-%m-%d %H:%M') if regime.created_at else "N/A"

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
        import traceback
        error_detail = str(e)
        traceback.print_exc()
        return html.Div([
            html.P(icon_text("triangle-alert", "Error loading regime data"), className="text-warning mb-2"),
            html.Small(f"Error: {error_detail}", className="text-muted")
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
            html.P(["Start the pipeline in ", html.A("Agent Control", href="#control"), " or run:"],
                   className="text-muted small mb-2"),
            html.Code("python scripts/run_mvp_pipeline.py"),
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
        return html.Div([
            icon("triangle-alert", "text-warning me-1"),
            html.Small(f"Error reading activity log: {str(e)}", className="text-muted")
        ])


def get_top_performers(engine, timeframe='24h', limit=10):
    """Get top performing simulations with validity check based on horizon"""
    try:
        with Session(engine, expire_on_commit=False) as db:
            # Use timezone-aware datetime for PostgreSQL compatibility
            now = datetime.now(UTC)

            # Calculate timeframe cutoff
            timeframe_map = {
                '1h': timedelta(hours=1),
                '12h': timedelta(hours=12),
                '24h': timedelta(hours=24),
                '5d': timedelta(days=5),
                '30d': timedelta(days=30),
                '1y': timedelta(days=365),
                'all': timedelta(days=10000)  # Effectively no limit
            }
            cutoff = now - timeframe_map.get(timeframe, timedelta(hours=24))

            # How long a prediction is valid. Horizons count trading sessions,
            # and five of them take a calendar week.
            horizon_validity = {
                '1d': timedelta(days=1),
                '5d': timedelta(days=7),
                '20d': timedelta(days=28)
            }

            # Everything below used to run in Python over every simulation in
            # the timeframe. The database now picks the rows to display.
            has_market_data = or_(
                func.abs(TradingSimulation.actual_return_pct) > 0.001,
                select(PredictionOutcome.outcome_id).where(
                    PredictionOutcome.prediction_id == TradingSimulation.prediction_id,
                    func.abs(PredictionOutcome.actual_return) > 0.001,
                ).exists(),
            )
            # Valid until prediction date + horizon; unknown horizons never expire
            still_valid = or_(
                TradingSimulation.horizon.not_in(horizon_validity),
                *(
                    and_(TradingSimulation.horizon == horizon,
                         Prediction.created_at >= now - validity)
                    for horizon, validity in horizon_validity.items()
                ),
            )
            # Larger expected gain first, lower risk second (no risk score ranks
            # last). A sell gains from the fall it expects.
            expected_gain = func.abs(TradingSimulation.expected_return_pct)
            risk_rank = func.coalesce(func.nullif(TradingSimulation.risk_score, 0), 1.0)
            best_per_entity = select(
                TradingSimulation.simulation_id,
                expected_gain.label("expected"),
                risk_rank.label("risk"),
            ).join(
                Prediction, TradingSimulation.prediction_id == Prediction.prediction_id
            ).where(
                TradingSimulation.created_at >= cutoff,
                TradingSimulation.decision != 'hold',  # Only active positions
                TradingSimulation.expected_return_pct.isnot(None),
                has_market_data,
                still_valid,
            ).distinct(TradingSimulation.entity_id).order_by(
                TradingSimulation.entity_id,
                expected_gain.desc(),
                risk_rank,
            ).subquery()

            top_sims = db.scalars(
                select(TradingSimulation)
                .join(best_per_entity,
                      TradingSimulation.simulation_id == best_per_entity.c.simulation_id)
                .options(
                    joinedload(TradingSimulation.entity),
                    joinedload(TradingSimulation.prediction).selectinload(Prediction.outcome),
                )
                .order_by(best_per_entity.c.expected.desc(), best_per_entity.c.risk)
                .limit(min(limit, 10))
            ).all()

            if not top_sims:
                return html.Div([
                    html.Small("No valid simulations in this timeframe", className="text-muted text-center d-block my-2", style={"fontSize": "0.75rem"}),
                    html.Small("Run simulations to see top performers", className="text-muted", style={"fontSize": "0.65rem"})
                ], className="text-center")

            items = []
            for i, sim in enumerate(top_sims, 1):
                entity = sim.entity

                # Get actual performance from PredictionOutcome
                actual_performance = None
                time_ago_str = ""
                if sim.prediction and sim.prediction.outcome:
                    outcome = sim.prediction.outcome[0] if isinstance(sim.prediction.outcome, list) and len(sim.prediction.outcome) > 0 else None
                    if outcome and outcome.actual_return is not None:
                        actual_performance = outcome.actual_return

                        # Calculate time ago
                        if outcome.evaluation_timestamp:
                            time_ago_str = format_time_ago(now - outcome.evaluation_timestamp)

                # Calculate time remaining
                if sim.prediction:
                    pred_created = sim.prediction.created_at
                    horizon = sim.horizon
                    if horizon in horizon_validity:
                        validity_end = pred_created + horizon_validity[horizon]
                        # An elapsed horizon produced a nonsensical positive
                        # "N m left" before, because .seconds is never negative.
                        time_left_str = format_time_left(validity_end - now)
                    else:
                        time_left_str = "N/A"
                else:
                    time_left_str = "N/A"

                # Color coding
                decision_color = {
                    "buy": "success",
                    "sell": "danger"
                }.get(sim.decision, "secondary")

                risk_color = "success" if sim.risk_score and sim.risk_score < 0.3 else "warning" if sim.risk_score and sim.risk_score < 0.6 else "danger"

                return_color = "text-success" if sim.expected_return_pct and sim.expected_return_pct > 0 else "text-danger"
                actual_color = "text-success" if actual_performance and actual_performance > 0 else "text-danger" if actual_performance and actual_performance < 0 else "text-muted"

                items.append(html.Div([
                    html.Span(i, className="text-muted"),
                    html.Div([
                        dbc.Button(
                            company_label(sim.entity_id, entity.entity_name if entity else None),
                            id={"type": "top-perf-detail-btn", "index": str(sim.prediction_id)},
                            color="link",
                            title="View prediction details"
                        ),
                        dbc.Badge(sim.decision.upper(), color=decision_color, className="ms-2")
                    ]),
                    html.Strong(
                        f"{sim.expected_return_pct:+.2f}%" if sim.expected_return_pct is not None else "N/A",
                        className=return_color,
                        title="Expected return"
                    ),
                    html.Div([
                        html.Span([
                            "Actual ",
                            html.Span(
                                f"{actual_performance:+.2f}%" if actual_performance is not None else "—",
                                className=actual_color
                            ),
                            f" ({time_ago_str})" if time_ago_str else "",
                        ]),
                        html.Span([
                            "Risk ",
                            html.Span(f"{sim.risk_score:.2f}" if sim.risk_score else "N/A",
                                      className=f"text-{risk_color}"),
                        ]),
                        html.Span(icon_text("clock", f"{sim.horizon or 'N/A'}, {time_left_str}")),
                    ], className="rank-meta"),
                ], className="rank-item"))

            return html.Div(items)

    except Exception as e:
        import traceback
        traceback.print_exc()
        return html.Div([
            html.Small(icon_text("triangle-alert", "Error loading top performers"), className="text-warning mb-1 d-block", style={"fontSize": "0.75rem"}),
            html.Small(f"Error: {str(e)}", className="text-muted", style={"fontSize": "0.65rem"})
        ])


def _get_server_log_lines(limit: int):
    """Get recent server log lines, including historical flat-file entries."""
    db_rows = []
    earliest_db_timestamp = None

    try:
        from src.models.system_logs import SystemLog

        with Session(engine) as db:
            db_rows = db.scalars(
                select(SystemLog)
                .order_by(SystemLog.timestamp.desc())
                .limit(limit)
            ).all()
        if db_rows:
            timestamps = [row.timestamp for row in db_rows if row.timestamp]
            if timestamps:
                earliest_db_timestamp = min(timestamps)
    except Exception:
        db_rows = []

    entries = []
    seen = set()

    for row in db_rows:
        timestamp = row.timestamp.strftime("%Y-%m-%d %H:%M:%S") if row.timestamp else ""
        level = (row.level or "INFO").ljust(7)
        source = (row.source or "system").ljust(12)
        component = f"[{row.component}] " if row.component else ""
        line = f"[{timestamp}] {level} {source} {component}{row.message}"
        key = ("db", timestamp, row.level or "INFO", row.source or "system", row.component or "", row.message or "")
        if key in seen:
            continue
        seen.add(key)
        entries.append((_as_naive_datetime(row.timestamp), line))

    # File entries only fill up what the database could not provide: they are all
    # older than the oldest row above. Read backwards, so a long history in the
    # file costs nothing.
    missing = limit - len(entries)
    for log_file in _FLAT_LOG_FILES:
        if missing <= 0 or not log_file.exists():
            continue
        file_entries = []
        try:
            for raw_line in iter_lines_reversed(log_file):
                line = raw_line.strip()
                match = _FLAT_LOG_PATTERN.match(line)
                if not match:
                    continue
                try:
                    parsed_ts = datetime.strptime(match.group("timestamp"), "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                if earliest_db_timestamp and parsed_ts >= _as_naive_datetime(earliest_db_timestamp):
                    continue
                key = ("file", parsed_ts.isoformat(), match.group("level"), match.group("message"))
                if key in seen:
                    continue
                seen.add(key)
                file_entries.append((parsed_ts, line))
                if len(file_entries) >= missing:
                    break
        except OSError:
            continue
        entries.extend(reversed(file_entries))

    if not entries:
        return []

    entries.sort(key=lambda item: item[0])
    lines = [line for _, line in entries[-limit:]]
    return lines


def _format_server_logs(lines: list) -> str:
    if not lines:
        return "No logs yet. Start the pipeline or wait for activity...\n"
    return strip_emoji("\n".join(redact_text(line) for line in lines)) + "\n"


def get_daily_accuracy(db_engine, days: int = 30) -> list[tuple]:
    """(day, correct, total) by the day the horizon ended, oldest first."""
    day = func.date(PredictionOutcome.horizon_resolved_at)
    stmt = select(
        day,
        func.count().filter(PredictionOutcome.horizon_correct.is_(True)),
        func.count(),
    ).where(
        PredictionOutcome.horizon_correct.is_not(None),
        PredictionOutcome.horizon_resolved_at >= datetime.now(UTC) - timedelta(days=days),
    ).group_by(day).order_by(day)
    try:
        with Session(db_engine) as db:
            return [tuple(row) for row in db.execute(stmt)]
    except Exception as e:
        logger.error(f"Error loading prediction accuracy: {e}", exc_info=True)
        return []


def build_accuracy_figure(daily: list[tuple]) -> go.Figure:
    """Accuracy per day, sized by the number of predictions, and over the last 7 days.

    A day with two predictions is easily at 0% or 100%. The line weighs every
    prediction the same, so such days hardly move it.
    """
    days = [day for day, _, _ in daily]
    week = []
    for day in days:
        recent = [(correct, total) for other, correct, total in daily if timedelta(0) <= day - other < timedelta(days=7)]
        week.append(sum(correct for correct, _ in recent) / sum(total for _, total in recent))
    most = max(total for _, _, total in daily)
    fig = go.Figure([
        go.Scatter(
            x=days, y=[correct / total for _, correct, total in daily], mode="markers", name="One day",
            marker={"color": "#8f9bb0", "opacity": 0.6, "size": [6 + 12 * (total / most) ** 0.5 for _, _, total in daily]},
            customdata=[(correct, total) for _, correct, total in daily],
            hovertemplate="%{y:.0%} (%{customdata[0]:,} of %{customdata[1]:,} correct)<extra>Day</extra>",
        ),
        go.Scatter(x=days, y=week, mode="lines+markers", name="Last 7 days", line={"color": ACCENT, "width": 2},
                   marker={"size": 4}, hovertemplate="%{y:.0%}<extra>Last 7 days</extra>"),
    ])
    apply_dark_theme(
        fig, yaxis={"range": [-0.04, 1.06], "tickformat": ".0%", "dtick": 0.25}, hovermode="x unified", dragmode=False,
        margin={"l": 44, "r": 12, "t": 24, "b": 28},
        legend={"orientation": "h", "x": 0, "xanchor": "left", "y": 1.02, "yanchor": "bottom", "itemsizing": "constant"},
    )
    return fig.update_xaxes(showgrid=False, hoverformat="%a, %d %b %Y")


def get_horizon_accuracy(db_engine, days: int = 30) -> dict[str, dict]:
    """Hits per horizon, next to what always naming the same direction had scored.

    The baseline picks the direction that turned out most frequent, so a model
    has to beat it to have learned anything.
    """
    change = PredictionOutcome.horizon_return
    stmt = select(
        Prediction.horizon,
        func.count().label("total"),
        func.count().filter(PredictionOutcome.horizon_correct.is_(True)).label("correct"),
        # The same rules as direction_was_correct(). With the flat band applied
        # to "up" and "down" too, the baseline was scored more strictly than
        # the model and looked easier to beat than it is.
        func.count().filter(change > 0).label("up"),
        func.count().filter(change < 0).label("down"),
        func.count().filter(func.abs(change) <= FLAT_RETURN_TOLERANCE_PCT).label("flat"),
    ).join(
        Prediction, PredictionOutcome.prediction_id == Prediction.prediction_id
    ).where(
        change.is_not(None),
        PredictionOutcome.horizon_resolved_at >= datetime.now(UTC) - timedelta(days=days),
    ).group_by(Prediction.horizon)
    try:
        with Session(db_engine) as db:
            rows = db.execute(stmt).all()
    except Exception as e:
        logger.error(f"Error loading accuracy per horizon: {e}", exc_info=True)
        return {}
    return {
        row.horizon: {
            "total": row.total,
            "correct": row.correct,
            "baseline": max(row.up, row.down, row.flat) / row.total,
        }
        for row in rows
    }


def create_horizon_accuracy(stats: dict[str, dict]) -> dbc.Row:
    """One tile per horizon with accuracy, sample size and baseline."""
    tiles = []
    for horizon, label in (("1d", "1 day"), ("5d", "5 days"), ("20d", "20 days")):
        entry = stats.get(horizon)
        if not entry:
            tile = metric_card("target", f"Accuracy after {label}", "—",
                               meta_left="No finished predictions")
        else:
            few = entry["total"] < MIN_ACCURACY_SAMPLES
            tile = metric_card(
                "target", f"Accuracy after {label}",
                f"{entry['correct'] / entry['total']:.0%}",
                value_class="text-muted" if few else "",
                meta_left=f"{entry['correct']} of {entry['total']} correct"
                          + (", too few to judge" if few else ""),
                meta_right=html.Span(
                    f"Baseline {entry['baseline']:.0%}",
                    title="Score of always naming the direction that was most frequent"),
            )
        tiles.append(dbc.Col(tile, md=4))
    return dbc.Row(tiles, className="g-3")


def get_server_logs(limit: int):
    """Get recent server logs as a formatted string."""
    return _format_server_logs(_get_server_log_lines(limit))


def register_callbacks(app):
    """Register dashboard tab callbacks."""

    app.clientside_callback(
        _CLIENTSCRIPT_SERVER_LOGS_SCROLL,
        Output("server-logs-scroll-trigger", "children"),
        Input("server-logs-display", "children"),
        Input("server-logs-modal-display", "children"),
        Input("server-logs-modal", "is_open"),
        Input("server-logs-live-toggle", "value"),
        prevent_initial_call=False,
    )

    @live_callback(
        app,
        Output("dashboard-metrics", "children"),
        tab_tick("dashboard"),
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load metrics"), className="text-warning"))
    def update_dashboard_metrics(n):
        return get_metrics(engine)

    @live_callback(
        app,
        Output("recent-news-table", "children"),
        tab_tick("dashboard"),
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load news"), className="text-warning"))
    def update_recent_news(n):
        return get_recent_news(engine, limit=50)

    @live_callback(
        app,
        Output("market-regime-display", "children"),
        tab_tick("dashboard"),
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load market regime"), className="text-warning"))
    def update_market_regime(n):
        return get_market_regime(engine)

    @live_callback(
        app,
        Output("live-agent-activity", "children"),
        tab_tick("dashboard"),
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load activity"), className="text-warning"))
    def update_live_agent_activity(n):
        return get_live_agent_activity()

    @app.callback(
        [
            Output("server-logs-display", "children"),
            Output("server-logs-modal-display", "children"),
        ],
        tab_tick("dashboard"),
    )
    @safe_callback(default_return=["", ""])
    def update_server_logs(n):
        # The card shows the tail of what the fullscreen view shows
        lines = _get_server_log_lines(_SERVER_LOG_MODAL_LIMIT)
        return (
            _format_server_logs(lines[-_SERVER_LOG_CARD_LIMIT:]),
            _format_server_logs(lines),
        )

    @app.callback(
        Output("server-logs-modal", "is_open"),
        [
            Input("open-server-logs-modal", "n_clicks"),
            Input("close-server-logs-modal", "n_clicks"),
        ],
        State("server-logs-modal", "is_open"),
        prevent_initial_call=True,
    )
    def toggle_server_logs_modal(open_clicks, close_clicks, is_open):
        from dash import callback_context

        if not callback_context.triggered:
            return is_open

        trigger = callback_context.triggered[0]["prop_id"].split(".")[0]
        if trigger == "open-server-logs-modal" and open_clicks:
            return True
        if trigger == "close-server-logs-modal" and close_clicks:
            return False
        return is_open

    @live_callback(
        app,
        Output("horizon-accuracy", "children"),
        tab_tick("dashboard"),
    )
    def update_horizon_accuracy(n):
        return create_horizon_accuracy(get_horizon_accuracy(engine))

    @live_callback(
        app,
        Output("performance-chart", "figure"),
        tab_tick("dashboard"),
    )
    def update_performance_chart(n):
        daily = get_daily_accuracy(engine)
        if not daily:
            return message_figure("No finished predictions in the last 30 days")
        return build_accuracy_figure(daily)

    @live_callback(
        app,
        Output("top-performers-list", "children"),
        [tab_tick("dashboard"),
         Input("top-performers-timeframe", "value")]
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load top performers"), className="text-warning"))
    def update_top_performers(n, timeframe):
        return get_top_performers(engine, timeframe=timeframe or '24h', limit=10)

    @app.callback(
        [Output("prediction-modal", "is_open", allow_duplicate=True),
         Output("prediction-detail-cache", "data", allow_duplicate=True),
         Output("current-prediction-id", "data", allow_duplicate=True)],
        [Input({"type": "top-perf-detail-btn", "index": dash.ALL}, "n_clicks"),
         Input("close-prediction-modal", "n_clicks")],
        [State("prediction-modal", "is_open"),
         State({"type": "top-perf-detail-btn", "index": dash.ALL}, "id")],
        prevent_initial_call=True
    )
    def toggle_top_performer_modal(detail_clicks, close_click, is_open, button_ids):
        """Open/close prediction detail modal from top performers"""
        from dash import callback_context

        if not callback_context.triggered:
            return dash.no_update, dash.no_update, dash.no_update

        trigger_id = callback_context.triggered[0]["prop_id"]
        trigger_value = callback_context.triggered[0].get("value")

        # Skip if no actual click (None or 0)
        if trigger_value is None or trigger_value == 0:
            return dash.no_update, dash.no_update, dash.no_update

        # Close button clicked
        if "close-prediction-modal" in trigger_id:
            return False, dash.no_update, dash.no_update

        # Detail button clicked
        if "top-perf-detail-btn" in trigger_id and ".n_clicks" in trigger_id:
            try:
                prediction_id = parse_component_id(trigger_id).get("index")

                if prediction_id:
                    logger.info(f"Opening modal for prediction: {prediction_id}")
                    # Load live performance to get price data
                    return True, {"prediction_id": prediction_id, "load_performance": True}, prediction_id
            except Exception as e:
                logger.error(f"Error parsing top performer button: {e}")

        return dash.no_update, dash.no_update, dash.no_update

    # NOTE: Modal content update is now handled by predictions tab callback
    # to avoid duplicate callback conflicts. The predictions tab callback
    # reads from both portfolio-capital-input and portfolio-capital-store.
