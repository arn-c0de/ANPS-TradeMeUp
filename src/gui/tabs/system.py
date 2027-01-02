"""System Health Tab — agent status, DB stats, and centralised log viewer."""

import json
import logging
import re

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from src.gui.tabs.system_status import (
    agent_status,
    funnel_view,
    load_agent_results,
    load_funnel,
)
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text, strip_emoji
from src.gui.utils.ticks import (
    active_tab_state,
    live_callback,
    require_active_tab,
    tab_opened,
    tab_tick,
)
from src.gui.utils.time_format import local_time
from src.models.analysis import (
    FactVerification,
    ImpactScore,
    MarketRegime,
    SignalDecayModel,
    SurpriseScore,
)
from src.models.data_quality import DataQualityScore
from src.models.database import engine as _engine
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.system_logs import SystemLog
from src.utils.cache import cached_query
from src.utils.pipeline_control import not_control_row
from src.utils.redact import redact_log_details, redact_text

# ── constants ─────────────────────────────────────────────────────────────────
# The stats panels refresh on the shared 5-second interval. A slightly longer
# TTL collapses that polling - across every open tab - into one query round.
logger = logging.getLogger(__name__)

DB_STATS_TTL = 10

_SOURCES = ["all", "pipeline", "agent", "simulation", "ingestion", "api", "gui", "system", "control"]
_LEVELS  = ["all", "problems", "ERROR", "WARNING", "SUCCESS", "INFO", "DEBUG"]
_COUNTS  = [50, 100, 250, 500]

_LEVEL_COLOR = {
    "ERROR":   "danger",
    "WARNING": "warning",
    "SUCCESS": "success",
    "INFO":    "secondary",
    "DEBUG":   "light",
}


# ── layout ────────────────────────────────────────────────────────────────────
def create_layout():
    return dbc.Container([
        # Row 1 — agent status
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("bot", "Agent Pipeline Status"))),
                    dbc.CardBody(html.Div(id="agent-status", className="load-area"))
                ])
            ], width=12)
        ], className="mb-3"),

        # Row 2 — DB stats + pipeline stats
        dbc.Row([
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("chart-column", "Database Statistics"))),
                    dbc.CardBody(html.Div(id="db-statistics", className="load-area"))
                ])
            ], lg=6),
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("zap", "Processing Pipeline"))),
                    dbc.CardBody(html.Div(id="pipeline-stats", className="load-area"))
                ])
            ], lg=6)
        ], className="g-3 mb-3"),

        # Row 3 — Server Log Viewer
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("server", "Server Logs")),
                        html.Div([
                            html.Div(id="logs-count-badge"),
                            dbc.Switch(id="logs-live-toggle", label="Live tail", value=False, className="mb-0"),
                            dbc.Button(icon_text("refresh-cw", "Refresh"), id="logs-refresh-btn",
                                       size="sm", color="secondary", outline=True),
                            dbc.Button(icon_text("download", "Export"), id="logs-export-btn",
                                       size="sm", color="secondary", outline=True),
                            dcc.ConfirmDialogProvider(
                                dbc.Button(icon_text("trash-2", "Clear"), size="sm", color="danger", outline=True),
                                id="logs-clear-btn", message="Delete all server logs? This cannot be undone."),
                        ], className="card-tools"),
                    ]),
                    dbc.CardBody([
                        # Filter bar
                        dbc.Row(className="g-2 mb-3", children=[
                            dbc.Col([
                                dbc.Label("Source", html_for="logs-source-filter", className="small text-muted mb-1"),
                                dcc.Dropdown(
                                    id="logs-source-filter",
                                    options=[{"label": s.capitalize(), "value": s}
                                             for s in _SOURCES],
                                    value="all",
                                    clearable=False,
                                    className="mb-0",
                                )
                            ], md=2),
                            dbc.Col([
                                dbc.Label("Level", html_for="logs-level-filter", className="small text-muted mb-1"),
                                dcc.Dropdown(
                                    id="logs-level-filter",
                                    options=[{"label": level.capitalize(), "value": level} for level in _LEVELS],
                                    value="all",
                                    clearable=False,
                                )
                            ], md=2),
                            dbc.Col([
                                dbc.Label("Show last", html_for="logs-count-filter", className="small text-muted mb-1"),
                                dcc.Dropdown(
                                    id="logs-count-filter",
                                    options=[{"label": str(n), "value": n} for n in _COUNTS],
                                    value=100,
                                    clearable=False,
                                )
                            ], md=2),
                            dbc.Col([
                                dbc.Label("Search", html_for="logs-search", className="small text-muted mb-1"),
                                dbc.Input(
                                    id="logs-search",
                                    placeholder="Filter messages…",
                                    size="sm",
                                    debounce=True,
                                    maxLength=200,
                                )
                            ], md=6),
                        ]),

                        # Log table
                        html.Div(
                            id="logs-table-container",
                            className="load-area",
                            style={
                                "maxHeight": "520px",
                                "overflowY": "auto",
                                "fontFamily": "monospace",
                                "fontSize": "0.74rem",
                            }
                        ),
                        html.Div(id="logs-action-status", className="mt-2"),
                        dcc.Download(id="logs-download"),

                        # Live-tail interval (only active when toggle is on)
                        dcc.Interval(
                            id="logs-live-interval",
                            interval=5_000,
                            n_intervals=0,
                            disabled=True,
                        ),
                    ])
                ])
            ], width=12)
        ])
    ], fluid=True)


# ── helpers ───────────────────────────────────────────────────────────────────
def _query_logs(source: str, level: str, count: int, search: str) -> list:
    count = count if type(count) is int and count in _COUNTS else 100
    try:
        with Session(_engine) as db:
            stmt = select(SystemLog).order_by(SystemLog.timestamp.desc())
            if source and source != "all":
                stmt = stmt.where(SystemLog.source == source)
            if level == "problems":
                stmt = stmt.where(SystemLog.level.in_(["WARNING", "ERROR", "CRITICAL"]))
            elif level and level != "all":
                stmt = stmt.where(SystemLog.level == level)
            if isinstance(search, str) and search:
                stmt = stmt.where(SystemLog.message.icontains(search[:200], autoescape=True))
            # Without the "-----" lines that only structure the terminal output
            stmt = stmt.where(SystemLog.message.regexp_match(r"\w"))
            rows = db.scalars(stmt.limit(count)).all()
            return [{
                "log_id":    r.log_id,
                "timestamp": local_time(r.timestamp).strftime("%Y-%m-%d %H:%M:%S") if r.timestamp else "",
                "level":     r.level or "INFO",
                "source":    redact_text(r.source or ""),
                "component": redact_text(r.component or ""),
                "message":   redact_text(r.message or ""),
                "details":   redact_log_details(r.details),
            } for r in rows]
    except Exception:
        return []


def _group_repeats(rows: list) -> list[tuple[dict, int]]:
    """Merge neighbours that differ only in numbers, ids or symbols: (newest, how many)."""
    groups = []
    last = None
    for row in rows:
        # Words with digits or in capitals are what changes: counts, ids, tickers
        pattern = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}|\b(?:\w*\d\w*|[A-Z]{2,})\b", "#",
                         f"{row['message']} {row['details'] or ''}")
        key = (row["level"], row["source"], row["component"], pattern)
        if key == last:
            groups[-1][1] += 1
        else:
            groups.append([row, 1])
        last = key
    return [tuple(group) for group in groups]


def _split_traceback(row: dict) -> tuple[str, str]:
    """Message with the error itself, and the technical details as text."""
    message, _, trace = row["message"].partition("Traceback (most recent call last)")
    details = row["details"]
    if isinstance(details, dict) and isinstance(details.get("exception"), str):
        rest = {key: value for key, value in details.items() if key != "exception"}
        text = details["exception"] + (f"\n{json.dumps(rest, indent=2, default=str)}" if rest else "")
    elif details:
        text = json.dumps(details, indent=2, default=str)
    else:
        text = f"Traceback (most recent call last){trace}" if trace else ""
    return message.strip(), text.strip()


def _render_log_table(rows: list) -> html.Div:
    if not rows:
        return html.Div(html.P("No log entries found.", className="text-muted small p-2"))

    tr_list = []
    for r, repeats in _group_repeats(rows):
        color = _LEVEL_COLOR.get(r["level"], "secondary")
        badge = dbc.Badge(r["level"], color=color, className="me-1",
                          style={"minWidth": "64px", "textAlign": "center"})

        message, details = _split_traceback(r)
        detail_section = html.Details([
            html.Summary("Details", className="text-muted small"),
            html.Pre(details, className="text-muted small mt-1 mb-0 p-1", style={
                "background": "var(--surface-2)", "borderRadius": "4px", "fontSize": "0.72rem",
                "whiteSpace": "pre-wrap", "maxHeight": "320px", "overflowY": "auto"}),
        ]) if details else None

        tr_list.append(html.Tr([
            html.Td(r["timestamp"], className="text-muted small pe-2",
                    style={"whiteSpace": "nowrap", "verticalAlign": "top"}),
            html.Td(badge, style={"verticalAlign": "top"}),
            html.Td(
                dbc.Badge(r["source"], color="dark", className="me-1 small"),
                style={"verticalAlign": "top", "whiteSpace": "nowrap"},
            ),
            html.Td([
                html.Span(f"{r['component']} · ", className="text-muted small")
                if r["component"] else html.Span(),
                html.Span(strip_emoji(message)),
                dbc.Badge(f"{repeats} similar", color="secondary", className="ms-2",
                          title="Messages that differ only in numbers, ids or symbols. Search or export to see each one.")
                if repeats > 1 else None,
                detail_section,
            ], style={"wordBreak": "break-word"}),
        ], className=f"table-{'danger' if r['level']=='ERROR' else 'warning' if r['level']=='WARNING' else ''}"))

    return dbc.Table(
        [html.Tbody(tr_list)],
        bordered=False, hover=True, responsive=True,
        size="sm", className="text-light mb-0 log-table",
    )


def get_agent_status(engine):
    return agent_status(load_agent_results(engine))


@cached_query(key_prefix="system:table_counts", ttl=DB_STATS_TTL)
def _table_counts(engine) -> dict:
    """Row counts per pipeline table, labelled for display.

    Cached because the panel refreshes on the 5-second interval and every one
    of these is a full COUNT(*) - previously ten sequential scans per tick,
    per open browser tab.
    """
    with Session(engine) as db:
        return {
            "Raw News":           db.scalar(select(func.count(RawNews.news_id))) or 0,
            "Quality Scores":     db.scalar(select(func.count(DataQualityScore.news_id))) or 0,
            "Processed News":     db.scalar(select(func.count(ProcessedNews.news_id))) or 0,
            "Entities":           db.scalar(select(func.count(Entity.entity_id))) or 0,
            "Impact Scores":      db.scalar(select(func.count(ImpactScore.score_id))) or 0,
            "Surprise Scores":    db.scalar(select(func.count(SurpriseScore.surprise_id))) or 0,
            "Fact Verifications": db.scalar(select(func.count(FactVerification.verification_id))) or 0,
            "Market Regimes":     db.scalar(select(func.count(MarketRegime.regime_id))) or 0,
            "Signal Decay":       db.scalar(select(func.count(SignalDecayModel.news_id))) or 0,
            "Predictions":        db.scalar(select(func.count(Prediction.prediction_id))) or 0,
        }


def get_db_statistics(engine):
    try:
        stats = _table_counts(engine)
        return html.Div([
            html.Div([html.Span(k), html.Strong(f"{v:,}")], className="kv-row")
            for k, v in stats.items()
        ], className="kv-grid")
    except Exception:
        logger.exception("System health: the table counts failed")
        return html.Div([
            html.P(icon_text("triangle-alert", "Unable to load statistics"), className="text-warning mb-2"),
            html.Small("Details are in the server log.", className="text-muted")
        ])


@cached_query(key_prefix="system:pipeline_progress", ttl=DB_STATS_TTL)
def _pipeline_progress(engine) -> dict:
    """How much of the ingested news has made it through NLP."""
    with Session(engine) as db:
        return {
            "total_news": db.scalar(select(func.count(RawNews.news_id))) or 0,
            "processed": db.scalar(select(func.count(ProcessedNews.news_id))) or 0,
        }


def get_pipeline_stats(engine):
    try:
        counts = _pipeline_progress(engine)
        total_news = counts["total_news"]
        processed = counts["processed"]
        rate = (processed / total_news * 100) if total_news > 0 else 0
        return html.Div([
            html.Div([
                html.Span("Articles analysed", className="text-muted small"),
                html.Div(f"{rate:.1f}%", className="metric-value"),
            ], className="mb-2"),
            dbc.Progress(value=rate, color="success", className="mb-2"),
            html.Small(f"{processed:,} of {total_news:,} articles", className="text-muted d-block mb-3"),
            funnel_view(load_funnel(engine)),
        ])
    except Exception:
        logger.exception("System health: the pipeline progress failed")
        return html.Div([
            html.P(icon_text("triangle-alert", "Unable to load pipeline stats"), className="text-warning mb-2"),
            html.Small("Details are in the server log.", className="text-muted"),
        ])


# ── callbacks ─────────────────────────────────────────────────────────────────
def register_callbacks(app):

    # ── existing callbacks ────────────────────────────────────────────────────
    @live_callback(app, Output("agent-status", "children"),
                  tab_tick("system"),
                  prevent_initial_call=True)
    @safe_callback(default_return=html.Div("Unable to load the agents", className="text-warning"))
    def _agent_status(n):
        return get_agent_status(_engine)

    @live_callback(app, Output("db-statistics", "children"),
                  tab_tick("system"),
                  prevent_initial_call=True)
    @safe_callback(default_return=html.Div("Unable to load statistics", className="text-warning"))
    def _db_stats(n):
        return get_db_statistics(_engine)

    @live_callback(app, Output("pipeline-stats", "children"),
                  tab_tick("system"),
                  prevent_initial_call=True)
    @safe_callback(default_return=html.Div("Unable to load pipeline statistics", className="text-warning"))
    def _pipeline_stats(n):
        return get_pipeline_stats(_engine)

    # ── live tail toggle ──────────────────────────────────────────────────────
    @app.callback(
        Output("logs-live-interval", "disabled"),
        Input("logs-live-toggle", "value"),
        prevent_initial_call=True,
    )
    def _toggle_live(enabled):
        return not enabled

    # ── main log refresh ──────────────────────────────────────────────────────
    @app.callback(
        [Output("logs-table-container", "children"),
         Output("logs-count-badge", "children")],
        [Input("logs-refresh-btn",   "n_clicks"),
         Input("logs-live-interval", "n_intervals"),
         Input("logs-source-filter", "value"),
         Input("logs-level-filter",  "value"),
         Input("logs-count-filter",  "value"),
         Input("logs-search",        "value"),
         Input("logs-action-status", "children"),
         tab_opened("system")],
        active_tab_state(),
        prevent_initial_call=True,
    )
    def _refresh_logs(btn, live_n, source, level, count, search, _action, _opened, active_tab):
        require_active_tab(active_tab, "system")
        rows = _query_logs(source or "all", level or "all", count or 100, search or "")
        badge = dbc.Badge(f"{len(rows)} entries", color="secondary", className="small")
        return _render_log_table(rows), badge

    # ── export ────────────────────────────────────────────────────────────────
    @app.callback(
        Output("logs-download", "data"),
        Input("logs-export-btn", "n_clicks"),
        [State("logs-source-filter", "value"),
         State("logs-level-filter",  "value"),
         State("logs-count-filter",  "value"),
         State("logs-search",        "value")],
        prevent_initial_call=True,
    )
    def _export_logs(n_clicks, source, level, count, search):
        if not n_clicks:
            return dash.no_update
        rows = _query_logs(source or "all", level or "all", count or 100, search or "")
        lines = [
            f"[{r['timestamp']}] [{r['level']:7}] [{r['source']:12}] "
            f"{(r['component'] + ' | ') if r['component'] else ''}{r['message']}"
            + (f"\n  details: {json.dumps(r['details'])}" if r['details'] else "")
            for r in rows
        ]
        from datetime import datetime
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        return dcc.send_string("\n".join(lines), f"trademeup_logs_{ts}.txt")

    # ── clear ─────────────────────────────────────────────────────────────────
    @app.callback(
        Output("logs-action-status", "children"),
        Input("logs-clear-btn", "submit_n_clicks"),
        prevent_initial_call=True,
    )
    def _clear_logs(n_clicks):
        if not n_clicks:
            return dash.no_update
        try:
            with Session(_engine) as db:
                deleted = db.execute(delete(SystemLog).where(not_control_row())).rowcount
                db.commit()
            return dbc.Alert(f"Cleared {deleted:,} log entries.",
                             color="success", dismissable=True, duration=4000)
        except Exception as e:
            return dbc.Alert(f"Clear failed: {redact_text(str(e))}", color="danger", dismissable=True)
