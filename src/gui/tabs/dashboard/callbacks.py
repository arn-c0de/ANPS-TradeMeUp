"""Dashboard tab: callbacks."""

import logging
from datetime import timedelta

import dash
from dash import Input, Output, State, html

from src.gui.tabs import (
    dashboard_calendar,
    dashboard_crisis,
    dashboard_overview,
    dashboard_portfolio,
)
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text
from src.gui.utils.plot_theme import message_figure
from src.gui.utils.ticks import calm_tick, live_callback, tab_tick
from src.gui.utils.time_format import local_time
from src.gui.utils.triggers import parse_component_id
from src.models.database import engine, utc_now

from .accuracy import (
    ACCURACY_DAYS,
    build_accuracy_figure,
    create_horizon_accuracy,
    get_daily_accuracy,
    get_horizon_accuracy,
)
from .data import get_live_agent_activity, get_market_regime, get_metrics, get_recent_news
from .logs import (
    _CLIENTSCRIPT_SERVER_LOGS_SCROLL,
    _SERVER_LOG_CARD_LIMIT,
    _SERVER_LOG_MODAL_LIMIT,
    _format_server_logs,
    _get_server_log_lines,
)
from .performers import get_top_performers

logger = logging.getLogger(__name__)


def register_overview_callbacks(app) -> None:
    dashboard_overview.register_callbacks(app)
    dashboard_portfolio.register_callbacks(app)
    dashboard_calendar.register_callbacks(app)
    dashboard_crisis.register_callbacks(app)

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
        card="recent-news-card",
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load news"), className="text-warning"))
    def update_recent_news(n):
        return get_recent_news(engine, limit=50)

    @live_callback(
        app,
        Output("market-regime-display", "children"),
        calm_tick(),
        card="market-regime-card",
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load market regime"), className="text-warning"))
    def update_market_regime(n):
        return get_market_regime(engine)

    @live_callback(
        app,
        Output("live-agent-activity", "children"),
        tab_tick("dashboard"),
        card="agent-activity-card",
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load activity"), className="text-warning"))
    def update_live_agent_activity(n):
        return get_live_agent_activity()


def register_log_callbacks(app) -> None:
    @live_callback(
        app,
        Output("server-logs-display", "children"),
        tab_tick("dashboard"),
        card="server-logs-card",
    )
    @safe_callback(default_return="")
    def update_server_logs(n):
        return _format_server_logs(_get_server_log_lines(_SERVER_LOG_CARD_LIMIT))

    @live_callback(
        app,
        Output("server-logs-modal-display", "children"),
        [tab_tick("dashboard"), Input("server-logs-modal", "is_open")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return="")
    def update_fullscreen_server_logs(n, is_open):
        if not is_open:
            raise dash.exceptions.PreventUpdate
        return _format_server_logs(_get_server_log_lines(_SERVER_LOG_MODAL_LIMIT))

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


def register_performance_callbacks(app) -> None:
    @live_callback(
        app,
        Output("horizon-accuracy", "children"),
        calm_tick(),
        card="accuracy-card",
    )
    def update_horizon_accuracy(n):
        return create_horizon_accuracy(get_horizon_accuracy(engine))

    @live_callback(
        app,
        Output("performance-chart", "figure"),
        calm_tick(),
        card="accuracy-card",
    )
    def update_performance_chart(n):
        daily = get_daily_accuracy(engine)
        if daily is None:
            return message_figure("Could not be loaded<br>Details are in the server log")
        since = local_time(utc_now()).date() - timedelta(days=ACCURACY_DAYS - 1)
        if not daily or daily[-1][0] < since:
            return message_figure(f"No finished predictions in the last {ACCURACY_DAYS} days")
        return build_accuracy_figure(daily, since)

    @live_callback(
        app,
        Output("top-performers-list", "children"),
        [calm_tick(),
         Input("top-performers-timeframe", "value")],
        card="top-performers-card",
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
