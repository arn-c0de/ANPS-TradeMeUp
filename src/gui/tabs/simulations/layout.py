"""Simulations tab: layout."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs import backtest, portfolio_simulation, strategy_comparison
from src.gui.utils.date_filter import date_range_picker
from src.gui.utils.filter_reset import reset_button
from src.gui.utils.form_fields import SAVED_IN_BROWSER, confirm_modal, labeled_field
from src.gui.utils.icons import icon_text
from src.gui.utils.key_figures import key_figure_row
from src.gui.utils.options import HORIZON_FILTER_OPTIONS
from src.gui.utils.tables import page_buttons


def create_layout():
    """The simulations of the live predictions, and the backtest on past news."""
    return dbc.Tabs([
        dbc.Tab(_create_trading_layout(), label="Trading", tab_id="sim-tab-trading",
                tab_class_name="nav-icon icon-flask-conical"),
        dbc.Tab(dbc.Container(backtest.create_layout(), fluid=True), label="Backtest",
                tab_id=backtest.SUBTAB_ID, tab_class_name="nav-icon icon-history"),
        dbc.Tab(dbc.Container(strategy_comparison.create_layout(), fluid=True), label="Strategies and news",
                tab_id=strategy_comparison.SUBTAB_ID, tab_class_name="nav-icon icon-lightbulb"),
    ], id="sim-subtabs", active_tab="sim-tab-trading", className="mb-3")


def _create_trading_layout() -> html.Div:
    return html.Div([
        dcc.Store(id="sim-action-result"),
        dcc.Store(id="sim-filter-sync-store", data={"entities": None, "horizon": None}),

        # Note: Shared stores are now in main app.py layout

        dbc.Container([
            portfolio_simulation.create_card(),
            dbc.Row([
                dbc.Col([dbc.Card([_portfolio_settings(), _new_simulations()])], width=12)
            ], className="mb-3"),
            key_figure_row("simulations-figures"),
            dbc.Row([dbc.Col([_simulations_card()], width=12)]),
            html.Div(id="resimulate-status"),
            _clear_all_modal(),
            _resimulate_modal(),
        ], fluid=True),

        # Toast for refresh feedback (simulations-specific)
        html.Div(id="simulations-toast-area"),
    ])


def _dropdown(component_id: str, options: list[dict], value) -> dcc.Dropdown:
    """Choice of exactly one option."""
    return dcc.Dropdown(id=component_id, options=options, value=value, clearable=False, **SAVED_IN_BROWSER)


def _entity_dropdown(component_id: str) -> dcc.Dropdown:
    """Choice of any number of entities; a callback fills in the options."""
    return dcc.Dropdown(id=component_id, multi=True, placeholder="All entities...", **SAVED_IN_BROWSER)


def _number(component_id: str, value, **limits) -> dcc.Input:
    return dcc.Input(id=component_id, type="number", value=value, className="form-control form-control-sm",
                     **limits, **SAVED_IN_BROWSER)


def _details(icon_name: str, title: str, body: list, class_name: str) -> html.Details:
    """Closed section (native <details>: instant, no JS)."""
    return html.Details([
        html.Summary(icon_text(icon_name, title), className="create-sim-summary"),
        dbc.CardBody(body, className=class_name),
    ], className="create-sim-details", open=False)


def _portfolio_settings() -> html.Details:
    return _details("briefcase", "Portfolio Settings", [
        dbc.Row([
            labeled_field("Portfolio Capital", _number("portfolio-capital-input", 100000, min=0, step="any"),
                          portfolio_simulation.create_capital_switch(), width=6, md=3),
            labeled_field("Currency", _dropdown("portfolio-currency-dropdown", [
                {"label": "USD ($)", "value": "USD"},
                {"label": "EUR (\u20AC)", "value": "EUR"},
                {"label": "GBP (\u00A3)", "value": "GBP"},
            ], "USD"), width=6, md=2),
            labeled_field("Risk Adjustment", _dropdown("portfolio-risk-adjustment", [
                {"label": "Conservative (50%)", "value": 0.5},
                {"label": "Moderate (30%)", "value": 0.3},
                {"label": "Aggressive (10%)", "value": 0.1},
                {"label": "None (0%)", "value": 0.0},
            ], 0.3), width=12, md=3),
            dbc.Col([html.Div(id="portfolio-summary-display", className="mt-2")], width=12, md=4),
        ], className="g-3"),
    ], "py-2")


def _new_simulations() -> html.Details:
    return _details("plus", "Create New Simulations", [
        dbc.Row([
            labeled_field("Entities", _entity_dropdown("create-sim-entity-filter"),
                          width=12, md=6, className="mb-2 mb-md-0"),
            dbc.Col([
                html.Small("Selection Mode", className="field-label"),
                dcc.RadioItems(
                    id="create-sim-mode",
                    options=[
                        {"label": "Date Range", "value": "date_range"},
                        {"label": "Last N", "value": "last_n"},
                    ],
                    value="last_n",
                    inline=True,
                    **SAVED_IN_BROWSER,
                ),
            ], width=12, md=6),
        ], className="g-3 mb-2"),
        html.Div([
            dbc.Row([
                labeled_field("Date Range", date_range_picker("create-sim-date-range", presets=True, **SAVED_IN_BROWSER),
                              width=12),
            ], className="g-3"),
        ], id="create-sim-date-range-container", className="mb-2"),
        dbc.Row([
            labeled_field("Horizon", _dropdown("create-sim-horizon-filter", HORIZON_FILTER_OPTIONS, "all"),
                          width=6, md=2),
            labeled_field("Limit", _number("create-sim-limit", 50, min=1, max=500), width=4, md=2),
            dbc.Col([
                html.Small("\u00a0", className="field-label"),
                dbc.Button("Create", id="btn-create-simulations", color="primary", className="w-100", size="sm"),
            ], width=12, md=2, className="mt-2 mt-md-0 align-self-end"),
        ], className="g-3"),
        html.Div(id="create-sim-status", className="mt-2"),
    ], "py-3")


def _simulations_card() -> dbc.Card:
    """Filters and table."""
    return dbc.Card([
        dbc.CardHeader([
            html.H5(icon_text("flask-conical", "Trading Simulations")),
            html.Div([
                reset_button("sim-reset-filters"),
                dbc.Button(
                    icon_text("refresh-cw", "Resimulate Open"),
                    id="btn-resimulate-all-simulations",
                    color="primary", outline=True,
                    size="sm",
                    title="Calculate the simulations again whose horizon still runs, with the latest market data",
                ),
                dbc.Button(
                    icon_text("trash-2", "Clear All"),
                    id="btn-clear-all-simulations",
                    color="danger", outline=True,
                    size="sm",
                    title="Delete all simulations from database",
                ),
            ], className="card-tools"),
        ]),
        dbc.CardBody([
            dbc.Row([
                labeled_field("Entity/Ticker", _entity_dropdown("sim-entity-filter"), width=12, md=4),
                labeled_field("Date Range", date_range_picker("sim-date-filter", days=7, presets=True, **SAVED_IN_BROWSER),
                              width=3),
                labeled_field("Horizon", _dropdown("sim-horizon-filter", HORIZON_FILTER_OPTIONS, "all"), width=2),
                labeled_field("Decision", _dropdown("sim-decision-filter", [
                    {"label": "All", "value": "all"},
                    {"label": "Buy", "value": "buy"},
                    {"label": "Sell", "value": "sell"},
                    {"label": "Hold", "value": "hold"},
                ], "all"), width=3),
            ]),
        ], className="filter-bar"),
        dbc.CardBody([
            html.Div(
                id="simulation-table",
                className="load-area",
                style={"maxHeight": "calc(100vh - 280px)", "minHeight": "320px", "overflow": "auto"},
            ),
            page_buttons("simulation-pages"),
        ], className="py-1"),
    ])


def _clear_all_modal() -> dbc.Modal:
    return confirm_modal(
        "modal-clear-all-simulations", icon_text("triangle-alert", "Confirm Delete All Simulations"), [
            html.P("Are you sure you want to delete ALL simulations? This action cannot be undone."),
            html.P(html.Strong("This will permanently remove all simulation data from the database."),
                   className="text-danger"),
        ],
        confirm="Delete All", confirm_id="btn-confirm-clear-simulations", cancel_id="btn-cancel-clear-simulations",
    )


def _resimulate_modal() -> dbc.Modal:
    return confirm_modal(
        "modal-resimulate-all-simulations", icon_text("refresh-cw", "Confirm Resimulate Open"), [
            html.P("This calculates all simulations again whose horizon still runs, with the latest market data."),
            html.P("Depending on the number of simulations, this may take a few moments."),
            html.P(html.Strong("Decision, stop loss and take profit can change. Finished simulations stay as they are."),
                   className="text-info"),
        ],
        confirm="Resimulate Open", confirm_id="btn-confirm-resimulate-simulations",
        cancel_id="btn-cancel-resimulate-simulations", color="primary",
    )
