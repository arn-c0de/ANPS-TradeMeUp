"""Databases tab: callbacks of the statistics and the record browsers."""

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

from src.gui.helpers.record_browser import delete_result, register_record_browser
from src.gui.utils.ticks import active_tab_state, require_active_tab, tab_opened

from .cells import _news_cells, _news_delete_body, _prediction_cells, _simulation_cells, _stat_card
from .records import (
    PAGE_SIZE,
    _delete_news_cascade,
    _delete_prediction,
    _delete_simulation,
    _get_db_stats,
    _get_news_page,
    _get_predictions_page,
    _get_simulations_page,
    _query_db_stats,
)


def register_browser_callbacks(app) -> None:
    # ── stats refresh ─────────────────────────────────────────────────────────
    @app.callback(
        Output("db-stats-row", "children"),
        [tab_opened("databases"), Input("db-refresh-stats", "n_clicks")],
        active_tab_state(),
        prevent_initial_call=True,
    )
    def _refresh_stats(_opened, _n, active_tab):
        require_active_tab(active_tab, "databases")
        # An explicit refresh click must re-query, not re-serve the cache.
        if dash.callback_context.triggered_id == "db-refresh-stats":
            _query_db_stats.cache_invalidate()

        stats = _get_db_stats()
        if "_error" in stats:
            return dbc.Alert("The database cannot be read. Details are in the server log.", color="danger")
        cards = [
            _stat_card("Raw News", stats.get("raw_news", 0)),
            _stat_card("Processed News", stats.get("processed_news", 0)),
            _stat_card("Predictions", stats.get("predictions", 0)),
            _stat_card("Simulations", stats.get("trading_simulations", 0)),
            _stat_card("Entities", stats.get("entities", 0)),
            _stat_card("Entity Relations", stats.get("entity_relationships", 0)),
            _stat_card("News–Entity Maps", stats.get("news_entity_mapping", 0)),
            _stat_card("Impact Scores", stats.get("impact_scores", 0)),
            _stat_card("Surprise Scores", stats.get("surprise_scores", 0)),
            _stat_card("Outcomes", stats.get("prediction_outcomes", 0)),
            _stat_card("Market Regimes", stats.get("market_regimes", 0)),
            _stat_card("Chart Overlays", stats.get("chart_overlays", 0)),
            _stat_card("Backtest Results", stats.get("backtest_results", 0)),
            _stat_card("Market Data", stats.get("market_data", 0)),
            _stat_card("Fact Verif.", stats.get("fact_verifications", 0)),
            _stat_card("DB Size", stats.get("_db_size", "N/A")),
        ]
        return html.Div(cards, className="kv-grid")

    # ── news browser ──────────────────────────────────────────────────────────
    register_record_browser(
        app, "news",
        fetch_page=_get_news_page,
        page_size=PAGE_SIZE,
        headers=["Title", "Source", "Published", "Status", "Predictions"],
        row_cells=_news_cells,
        id_field="news_id",
        empty_text="No news articles found.",
        hidden_on_phones=("Source", "Published", "Status"),
        delete_body=_news_delete_body,
    )

    @app.callback(
        [Output("db-news-delete-status", "children"),
         Output("db-news-page", "data")],
        Input("db-news-delete-confirm", "n_clicks"),
        [State("db-delete-news-id", "data"),
         State("db-news-delete-also-preds", "value"),
         State("db-news-page", "data")],
        prevent_initial_call=True,
    )
    def _execute_news_delete(n_clicks, news_id, also_preds, page):
        if not n_clicks or not news_id:
            return dash.no_update, dash.no_update
        n, p = _delete_news_cascade(news_id, also_preds)
        msg = None
        if n:
            msg = f"Deleted 1 article and {p} predictions." if p else "Deleted 1 article."
        return delete_result(msg, page)

    # ── predictions browser ───────────────────────────────────────────────────
    register_record_browser(
        app, "pred",
        fetch_page=_get_predictions_page,
        page_size=PAGE_SIZE,
        headers=["Prediction ID", "Entity", "Horizon", "Confidence", "News", "Created"],
        row_cells=_prediction_cells,
        id_field="prediction_id",
        empty_text="No predictions found.",
        hidden_on_phones=("Prediction ID", "News", "Created"),
        delete_body=lambda pred_id: html.P(f"Prediction ID: {pred_id[:36]}", className="text-muted small"),
    )

    @app.callback(
        [Output("db-pred-delete-status", "children"),
         Output("db-pred-page", "data")],
        Input("db-pred-delete-confirm", "n_clicks"),
        [State("db-delete-pred-id", "data"), State("db-pred-page", "data")],
        prevent_initial_call=True,
    )
    def _execute_pred_delete(n_clicks, pred_id, page):
        if not n_clicks or not pred_id:
            return dash.no_update, dash.no_update
        n = _delete_prediction(pred_id)
        return delete_result("Prediction deleted." if n else None, page)

    # ── simulations browser ───────────────────────────────────────────────────
    register_record_browser(
        app, "sim",
        fetch_page=_get_simulations_page,
        page_size=PAGE_SIZE,
        headers=["ID", "Entity", "Horizon", "Decision", "Expected", "Actual", "Risk", "Created"],
        row_cells=_simulation_cells,
        id_field="simulation_id",
        empty_text="No simulations found.",
        hidden_on_phones=("ID", "Risk", "Created"),
        delete_body=lambda sim_id: html.P(f"Simulation ID: {sim_id[:36]}", className="text-muted small"),
    )

    @app.callback(
        [Output("db-sim-delete-status", "children"),
         Output("db-sim-page", "data")],
        Input("db-sim-delete-confirm", "n_clicks"),
        [State("db-delete-sim-id", "data"), State("db-sim-page", "data")],
        prevent_initial_call=True,
    )
    def _execute_sim_delete(n_clicks, sim_id, page):
        if not n_clicks or not sim_id:
            return dash.no_update, dash.no_update
        n = _delete_simulation(sim_id)
        return delete_result("Simulation deleted." if n else None, page)
