"""Statistics tab: callbacks of the entity lists and dialogs."""

import logging

import dash
from dash import ALL, Input, Output, State
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.gui.utils.ticks import active_tab_state, live_callback, require_active_tab, tab_tick
from src.gui.utils.triggers import parse_component_id
from src.models.database import engine as _engine
from src.models.predictions import Prediction

from .entities import get_entity_details_table, get_top_negative_entities, get_top_positive_entities
from .entity_details import get_entity_full_details
from .stocks import get_stock_predictions_detail
from .utils import _resolve_stats_date_range

logger = logging.getLogger(__name__)


# The browser pays for every mounted component on each update, so the lists start short
ENTITY_PAGE_SIZE = 20


def _next_entity_limit(trigger_id: str, scroll_value: str | None, limit: int) -> int:
    """Grow the entity list when scrolled to its end, reset it when a filter changes."""
    if "scroll-trigger" in trigger_id:
        return limit + ENTITY_PAGE_SIZE if scroll_value else limit
    elif any(part in trigger_id for part in ("search-input", "date-range", "active-filter")):
        return ENTITY_PAGE_SIZE
    return limit


def _load_entity_page(fetch, search_term, date_range, scroll_value, limit):
    """Load one of the infinitely scrolling entity lists; returns (children, limit)."""
    limit = limit or ENTITY_PAGE_SIZE
    triggered = dash.callback_context.triggered
    if triggered:
        limit = _next_entity_limit(triggered[0]["prop_id"], scroll_value, limit)
    result = fetch(_engine, search_term or "", show_all=True, date_range=date_range, limit=limit)
    # On failure the loader returns a bare error component instead of a tuple.
    entities = result[0] if isinstance(result, tuple) else result
    return entities, limit


def register_entity_callbacks(app) -> None:
    @live_callback(
        app,
        [Output("top-positive-entities", "children"),
         Output("positive-entities-limit", "data")],
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data"),
         Input("positive-entity-search-input", "value"),
         Input("positive-entities-scroll-trigger", "value")],
        [State("positive-entities-limit", "data"), active_tab_state()],
        prevent_initial_call=True,
    )
    def update_top_positive_entities(n, start_date, end_date, active_filter, search_term, scroll_trigger_value, current_limit,
                                     active_tab):
        require_active_tab(active_tab, "statistics")
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return _load_entity_page(
            get_top_positive_entities, search_term, date_range, scroll_trigger_value, current_limit
        )

    @live_callback(
        app,
        [Output("top-negative-entities", "children"),
         Output("negative-entities-limit", "data")],
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data"),
         Input("negative-entity-search-input", "value"),
         Input("negative-entities-scroll-trigger", "value")],
        [State("negative-entities-limit", "data"), active_tab_state()],
        prevent_initial_call=True,
    )
    def update_top_negative_entities(n, start_date, end_date, active_filter, search_term, scroll_trigger_value, current_limit,
                                     active_tab):
        require_active_tab(active_tab, "statistics")
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        return _load_entity_page(
            get_top_negative_entities, search_term, date_range, scroll_trigger_value, current_limit
        )

    @live_callback(
        app,
        [Output("entity-details-table", "children"),
         Output("entity-table-sort-store", "data")],
        [tab_tick("statistics"),
         Input("stats-date-range", "start_date"),
         Input("stats-date-range", "end_date"),
         Input("active-filter-store", "data"),
         Input("entity-search-input", "value"),
         Input({"type": "sort-column-btn", "column": ALL}, "n_clicks")],
        [State("entity-table-sort-store", "data"),
         State({"type": "sort-column-btn", "column": ALL}, "id"),
         active_tab_state()],
        prevent_initial_call=True,
    )
    def update_entity_details_table(n, start_date, end_date, active_filter, search_term, sort_clicks, sort_state, button_ids,
                                    active_tab):
        require_active_tab(active_tab, "statistics")
        from dash import callback_context
        if sort_state is None:
            sort_state = {"column": None, "direction": None}
        current_column = sort_state.get("column")
        current_direction = sort_state.get("direction")
        if callback_context.triggered:
            trigger_id = callback_context.triggered[0]["prop_id"]
            if "sort-column-btn" in trigger_id and sort_clicks and any(c for c in sort_clicks if c):
                for i, clicks in enumerate(sort_clicks):
                    if clicks and clicks > 0:
                        clicked_column = button_ids[i]["column"]
                        if current_column == clicked_column:
                            if current_direction == "asc":
                                current_direction = "desc"
                            elif current_direction == "desc":
                                current_column = None
                                current_direction = None
                            else:
                                current_direction = "asc"
                        else:
                            current_column = clicked_column
                            current_direction = "asc"
                        break
        date_range = _resolve_stats_date_range(start_date, end_date, active_filter)
        table = get_entity_details_table(
            _engine, search_term or "", current_column, current_direction, date_range=date_range
        )
        return table, {"column": current_column, "direction": current_direction}


def register_dialog_callbacks(app) -> None:
    @app.callback(
        [Output("entity-details-modal", "is_open"),
         Output("selected-entity-store", "data")],
        [Input({"type": "entity-detail-btn", "list": ALL, "index": ALL}, "n_clicks"),
         Input("close-entity-modal", "n_clicks")],
        [State("entity-details-modal", "is_open"),
         State({"type": "entity-detail-btn", "list": ALL, "index": ALL}, "id")],
        prevent_initial_call=True
    )
    def toggle_entity_modal(detail_clicks, close_click, is_open, button_ids):
        from dash import callback_context
        if not callback_context.triggered:
            return dash.no_update, dash.no_update
        trigger_id = callback_context.triggered[0]["prop_id"]
        if "close-entity-modal" in trigger_id:
            return False, None
        if "entity-detail-btn" in trigger_id and detail_clicks and any(c for c in detail_clicks if c):
            # Earlier clicks stay counted, so only the trigger names the button
            if callback_context.triggered[0]["value"]:
                return True, {"entity_id": parse_component_id(trigger_id)["index"]}
        return dash.no_update, dash.no_update

    @app.callback(
        [Output("entity-modal-title", "children"),
         Output("entity-modal-body", "children")],
        Input("selected-entity-store", "data"),
        State("entity-details-modal", "is_open"),
        prevent_initial_call=True
    )
    def update_entity_modal_content(entity_data, is_open):
        if not is_open or not entity_data or "entity_id" not in entity_data:
            return dash.no_update, dash.no_update
        title, body = get_entity_full_details(_engine, entity_data["entity_id"])
        return title, body

    @app.callback(
        [Output("stock-predictions-modal", "is_open"),
         Output("stock-modal-title", "children"),
         Output("stock-modal-body", "children")],
        [Input({"type": "stock-pred-btn", "index": ALL}, "n_clicks"),
         Input("close-stock-modal", "n_clicks")],
        [State({"type": "stock-pred-btn", "index": ALL}, "id"),
         State("stock-predictions-modal", "is_open")],
        prevent_initial_call=True
    )
    def toggle_stock_predictions_modal(stock_clicks, close_click, button_ids, is_open):
        from dash import callback_context
        if not callback_context.triggered:
            return dash.no_update, dash.no_update, dash.no_update
        trigger_id = callback_context.triggered[0]["prop_id"]
        if "close-stock-modal" in trigger_id:
            return False, dash.no_update, dash.no_update
        if "stock-pred-btn" in trigger_id and stock_clicks and any(c for c in stock_clicks if c):
            stock_symbol = parse_component_id(trigger_id)["index"]
            title, body = get_stock_predictions_detail(_engine, stock_symbol)
            return True, title, body
        return dash.no_update, dash.no_update, dash.no_update

    @app.callback(
        [Output("prediction-modal", "is_open", allow_duplicate=True),
         Output("prediction-detail-cache", "data", allow_duplicate=True),
         Output("current-prediction-id", "data", allow_duplicate=True),
         Output("entity-details-modal", "is_open", allow_duplicate=True),
         Output("no-prediction-toast", "is_open", allow_duplicate=True)],
        Input({"type": "news-pred-detail-btn", "index": ALL}, "n_clicks"),
        [State({"type": "news-pred-detail-btn", "index": ALL}, "id"),
         State("prediction-modal", "is_open"),
         State("entity-details-modal", "is_open"),
         State("selected-entity-store", "data")],
        prevent_initial_call=True
    )
    def open_news_prediction_detail(n_clicks_list, button_ids, pred_modal_open, entity_modal_open, entity_data):
        if not n_clicks_list or not any(n_clicks_list):
            return dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update
        ctx = dash.callback_context
        if not ctx.triggered:
            return dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update
        news_id = parse_component_id(ctx.triggered[0]["prop_id"])["index"]
        try:
            with Session(_engine) as db:
                # JSONB containment, served by idx_predictions_related_news_gin.
                # An article can have predictions for several companies
                matching_prediction = db.scalar(
                    select(Prediction)
                    .where(Prediction.related_news_ids.contains([str(news_id)]),
                           Prediction.entity_id == (entity_data or {}).get("entity_id"))
                    .order_by(Prediction.created_at)
                    .limit(1)
                )
                if not matching_prediction:
                    return dash.no_update, dash.no_update, dash.no_update, dash.no_update, True
                prediction_id = str(matching_prediction.prediction_id)
                return True, {"prediction_id": prediction_id, "load_performance": True}, prediction_id, False, False
        except Exception as e:
            logger.error("Error loading prediction for news_id %s: %s", news_id, e, exc_info=True)
            return dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update
