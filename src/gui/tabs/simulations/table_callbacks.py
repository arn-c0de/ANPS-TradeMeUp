"""Simulations tab: callbacks of the table and its filters."""

from dash import ALL, Input, Output, State, html
from dash.exceptions import PreventUpdate

from src.gui.utils.callbacks import safe_callback
from src.gui.utils.date_filter import follow_today, keep_preset
from src.gui.utils.filter_reset import register_filter_reset
from src.gui.utils.key_figures import NO_FIGURES, clicked_filter
from src.gui.utils.price_format import currency_prefix
from src.gui.utils.tables import page_count, page_outputs, register_pages
from src.gui.utils.ticks import active_tab_state, live_callback, require_active_tab, tab_tick
from src.models.database import engine as _engine

from .figures import load_simulation_figures, simulation_figures
from .options import get_entity_options
from .table import get_simulation_table


def register_table_callbacks(app) -> None:
    follow_today(app, "sim-date-filter", "simulations")
    keep_preset(app, "sim-date-filter")
    register_filter_reset(app, "sim-reset-filters", "sim-date-filter", 7, {
        "sim-entity-filter": None, "sim-horizon-filter": "all", "sim-decision-filter": "all"})
    filters = [Input("sim-entity-filter", "value"), Input("sim-date-filter", "start_date"),
               Input("sim-date-filter", "end_date"), Input("sim-horizon-filter", "value"),
               Input("sim-decision-filter", "value")]
    register_pages(app, "simulation-pages", "simulation-table", filters)

    @live_callback(
        app,
        Output("sim-entity-filter", "options"),
        [tab_tick("simulations"),
         Input("sim-date-filter", "start_date"),
         Input("sim-date-filter", "end_date")],
        prevent_initial_call=True,
    )
    def update_simulation_entity_options(n, start_date, end_date):
        date_range = (start_date, end_date) if start_date or end_date else None
        return get_entity_options(_engine, date_range=date_range)

    @live_callback(
        app,
        [Output("simulations-figures", "children"), *page_outputs("simulation-pages")],
        [*filters,
         Input("create-sim-status", "children"),
         Input("sim-action-result", "data"),
         tab_tick("simulations")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=(NO_FIGURES, *page_count(0)))
    def update_simulation_figures(entities, start_date, end_date, horizon, decision, _created, _action, _tick):
        data = load_simulation_figures(
            _engine, entity_filter=entities, date_range=(start_date, end_date),
            decision_filter=decision, horizon_filter=horizon)
        return simulation_figures(data), *page_count(data["total"])

    @app.callback(
        Output("sim-decision-filter", "value"),
        Input({"type": "figure-filter", "tab": "simulations", "field": ALL, "value": ALL}, "n_clicks"),
        State("sim-decision-filter", "value"),
        prevent_initial_call=True,
    )
    def filter_by_figure(_clicks, decision):
        _, value = clicked_filter()
        return "all" if decision == value else value

    @live_callback(
        app,
        Output("simulation-table", "children"),
        [*filters,
         Input("create-sim-status", "children"),
         Input("sim-action-result", "data"),
         tab_tick("simulations"),
         Input("portfolio-capital-input", "value"),
         Input("portfolio-currency-dropdown", "value"),
         Input("portfolio-risk-adjustment", "value"),
         Input("simulation-pages", "active_page")],
        [active_tab_state()],
        prevent_initial_call=True,
    )
    def update_simulation_table(entities, start_date, end_date, horizon, decision, _, __, n_intervals, portfolio_capital, currency, risk_adjustment, page, active_tab):
        require_active_tab(active_tab, "simulations")
        date_range = (start_date, end_date) if start_date or end_date else None

        # Use default values if portfolio settings not configured
        # An entered 0 is a value: it shows "not configured" instead of
        # amounts for a capital nobody entered
        portfolio_capital = 100000 if portfolio_capital is None else portfolio_capital
        currency = currency or "USD"
        risk_adjustment = risk_adjustment if risk_adjustment is not None else 0.3

        return get_simulation_table(
            _engine,
            entity_filter=entities,
            date_range=date_range,
            decision_filter=decision or "all",
            horizon_filter=horizon or "all",
            portfolio_capital=portfolio_capital,
            risk_adjustment=risk_adjustment,
            currency=currency,
            page=page,
        )

    @app.callback(
        [Output("sim-entity-filter", "value"),
         Output("sim-horizon-filter", "value")],
        Input("sim-filter-sync-store", "data"),
        [State("sim-entity-filter", "value"),
         State("sim-horizon-filter", "value")],
        prevent_initial_call=True
    )
    def sync_simulation_filters(sync_data, current_entities, current_horizon):
        if not sync_data or not sync_data.get("timestamp"):
            raise PreventUpdate
        new_entities = sync_data.get("entities")
        new_horizon = sync_data.get("horizon")
        if new_entities:
            return new_entities, new_horizon if new_horizon else current_horizon
        if new_horizon:
            return current_entities, new_horizon
        raise PreventUpdate

    @app.callback(
        [Output("portfolio-summary-display", "children"),
         Output("portfolio-capital-store", "data")],
        [Input("portfolio-capital-input", "value"),
         Input("portfolio-currency-dropdown", "value"),
         Input("portfolio-risk-adjustment", "value")]
    )
    def update_portfolio_summary(capital, currency, risk_adj):
        # Update store data
        store_data = {
            "capital": 100000 if capital is None else capital,
            "currency": currency or "USD",
            "risk_adjustment": risk_adj if risk_adj is not None else 0.3
        }

        if not capital or capital <= 0:
            return html.Small("Enter portfolio capital to see summary", className="text-muted fst-italic"), store_data

        currency_symbol = currency_prefix(currency)
        risk_adj_pct = (risk_adj if risk_adj is not None else 0.3) * 100

        summary = html.Div([
            html.Small("Portfolio Summary:", className="field-label"),
            html.Div([
                html.Strong(f"{currency_symbol}{capital:,.0f}", className="text-success d-block"),
                html.Small(f"Risk Adjustment: {risk_adj_pct:.0f}%", className="text-muted")
            ])
        ])

        return summary, store_data
