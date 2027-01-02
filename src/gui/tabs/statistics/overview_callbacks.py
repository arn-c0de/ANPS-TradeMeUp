"""Statistics tab: callbacks of the date filter, key figures and charts."""

from datetime import datetime, timedelta

import dash
from dash import Input, Output, State, html
from dash.exceptions import PreventUpdate

from src.gui.utils.callbacks import safe_callback
from src.gui.utils.date_filter import follow_today
from src.gui.utils.plot_theme import message_figure
from src.gui.utils.ticks import live_callback, tab_tick
from src.models.database import engine as _engine
from src.services.market_data import serve_stale

from .charts import (
    get_entity_sentiment_chart,
    get_event_distribution_chart,
    get_impact_distribution_chart,
    get_news_volume_chart,
    get_quality_distribution_chart,
    get_sentiment_distribution_chart,
)
from .entities import get_top_entities_list
from .metrics import get_statistics_metrics
from .stocks import get_index_trends
from .utils import (
    LOAD_FAILED,
    _filter_after_date_change,
    _range_after_midnight,
    _resolve_stats_date_range,
)


def register_overview_callbacks(app) -> None:
    @live_callback(
        app,
        Output("statistics-metrics", "children"),
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("stats-granularity", "value"),
         Input("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=html.Div("Unable to load statistics", className="text-warning p-3"))
    def update_statistics_metrics(n, start_date, end_date, granularity, active_filter):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return get_statistics_metrics(_engine, date_range=date_range, granularity=granularity)

    @live_callback(
        app,
        [Output("event-distribution-chart", "figure"),
         Output("quality-distribution-chart", "figure")],
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=(message_figure(LOAD_FAILED), message_figure(LOAD_FAILED)))
    def update_statistics_charts(n, start_date, end_date, active_filter):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return (
            get_event_distribution_chart(_engine, date_range=date_range),
            get_quality_distribution_chart(_engine, date_range=date_range),
        )

    @live_callback(
        app,
        Output("sentiment-distribution-chart", "figure"),
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    def update_sentiment_chart(n, start_date, end_date, active_filter):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return get_sentiment_distribution_chart(_engine, date_range=date_range)

    @live_callback(
        app,
        Output("impact-distribution-chart", "figure"),
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    def update_impact_chart(n, start_date, end_date, active_filter):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return get_impact_distribution_chart(_engine, date_range=date_range)

    @live_callback(
        app,
        Output("top-entities-list", "children"),
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    def update_top_entities(n, start_date, end_date, active_filter):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return get_top_entities_list(_engine, date_range=date_range)

    @live_callback(
        app,
        Output("news-volume-chart", "figure"),
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    def update_news_volume(n, start_date, end_date, active_filter):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return get_news_volume_chart(_engine, date_range=date_range)

    @live_callback(
        app,
        Output("entity-sentiment-chart", "figure"),
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data"),
         Input("sentiment-timeframe-selector", "value")],
        prevent_initial_call=True,
    )
    def update_entity_sentiment_chart(n, start_date, end_date, active_filter, timeframe):
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return get_entity_sentiment_chart(_engine, date_range=date_range, timeframe=timeframe)

    @live_callback(
        app,
        Output("index-trends-display", "children"),
        tab_tick("statistics"),
        prevent_initial_call=True,
    )
    def update_index_trends(n_intervals):
        with serve_stale():
            return get_index_trends(_engine)


def register_filter_callbacks(app) -> None:
    @app.callback(
        [Output("stats-date-range", "start_date"),
         Output("stats-date-range", "end_date"),
         Output("active-filter-store", "data")],
        [Input("quick-1h", "n_clicks"),
         Input("quick-12h", "n_clicks"),
         Input("quick-24h", "n_clicks"),
         Input("quick-7d", "n_clicks"),
         Input("quick-30d", "n_clicks"),
         Input("quick-90d", "n_clicks"),
         Input("quick-1y", "n_clicks"),
         Input("quick-all", "n_clicks"),
         Input("custom-hours-input", "value"),
         Input("stats-reset-filter", "n_clicks")],
        prevent_initial_call=True
    )
    def update_stats_date_range(btn_1h, btn_12h, btn_24h, btn_7d, btn_30d, btn_90d, btn_1y, btn_all, custom_hours, btn_reset):
        from dash import callback_context
        if not callback_context.triggered:
            raise PreventUpdate
        trigger_id = callback_context.triggered[0]["prop_id"].split(".")[0]
        now = datetime.now().date()
        now_dt = datetime.now()
        if trigger_id == "quick-1h":
            return (now_dt - timedelta(hours=1)).date(), now, "1h"
        elif trigger_id == "quick-12h":
            return (now_dt - timedelta(hours=12)).date(), now, "12h"
        elif trigger_id == "quick-24h":
            return (now - timedelta(days=1)), now, "24h"
        elif trigger_id == "quick-7d":
            return (now - timedelta(days=7)), now, "7d"
        elif trigger_id == "quick-30d":
            return (now - timedelta(days=30)), now, "30d"
        elif trigger_id == "quick-90d":
            return (now - timedelta(days=90)), now, "90d"
        elif trigger_id == "quick-1y":
            return (now - timedelta(days=365)), now, "1y"
        elif trigger_id == "custom-hours-input" and custom_hours:
            try:
                h = int(custom_hours)
                if 0 < h <= 8760:
                    return (now_dt - timedelta(hours=h)).date(), now, f"custom-{h}h"
            except (TypeError, ValueError):
                pass
        elif trigger_id in ("quick-all", "stats-reset-filter"):
            return None, None, "all"
        raise PreventUpdate

    # A page left open over midnight: a quick filter moves as a whole, other dates only at their end
    @app.callback(
        [Output("stats-date-range", "start_date", allow_duplicate=True),
         Output("stats-date-range", "end_date", allow_duplicate=True)],
        tab_tick("statistics"),
        [State("stats-date-range", "start_date"),
         State("stats-date-range", "end_date"),
         State("active-filter-store", "data")],
        prevent_initial_call=True,
    )
    def move_quick_filter(_tick, start_date, end_date, active_filter):
        return _range_after_midnight(start_date, end_date, active_filter) or (dash.no_update, dash.no_update)

    follow_today(app, "stats-date-range", "statistics", unless="active-filter-store")

    @app.callback(
        Output("active-filter-store", "data", allow_duplicate=True),
        [Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date")],
        State("active-filter-store", "data"),
        prevent_initial_call=True
    )
    def clear_quick_filter_on_manual_dates(start_date, end_date, active_filter):
        kept = _filter_after_date_change(start_date, end_date, active_filter)
        return dash.no_update if kept == active_filter else kept

    # Another choice empties the field, so that the same hours can be entered again
    app.clientside_callback(
        """function(active) {
            return (active || '').startsWith('custom-') ? window.dash_clientside.no_update : null;
        }""",
        Output("custom-hours-input", "value"),
        Input("active-filter-store", "data"),
        prevent_initial_call=True,
    )

    @app.callback(
        [Output("quick-1h", "outline"),
         Output("quick-12h", "outline"),
         Output("quick-24h", "outline"),
         Output("quick-7d", "outline"),
         Output("quick-30d", "outline"),
         Output("quick-90d", "outline"),
         Output("quick-1y", "outline"),
         Output("quick-all", "outline")],
        Input("active-filter-store", "data"),
        prevent_initial_call=True,
    )
    def update_button_styles(active_filter):
        styles = [True, True, True, True, True, True, True, True]
        if active_filter == "1h":
            styles[0] = False
        elif active_filter == "12h":
            styles[1] = False
        elif active_filter == "24h":
            styles[2] = False
        elif active_filter == "7d":
            styles[3] = False
        elif active_filter == "30d":
            styles[4] = False
        elif active_filter == "90d":
            styles[5] = False
        elif active_filter == "1y":
            styles[6] = False
        elif active_filter == "all":
            styles[7] = False
        return styles
