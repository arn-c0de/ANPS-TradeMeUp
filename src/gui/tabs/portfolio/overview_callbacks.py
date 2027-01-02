"""Portfolio tab: callbacks that show holdings, history and suggestions."""

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, html
from dash.exceptions import PreventUpdate
from sqlalchemy import select

from src.gui.utils.callbacks import handle_private_callback_error, safe_callback
from src.gui.utils.icons import icon
from src.gui.utils.ticks import live_callback, tab_tick
from src.gui.utils.time_format import local_time
from src.models.database import get_scoped_session, utc_now
from src.models.predictions import Prediction
from src.services.market_data import serve_stale
from src.services.portfolio_advice import (
    OrderRules,
    link_news,
    load_news_names,
    make_plan,
    unbooked_money,
)
from src.services.portfolio_ledger import plain_number
from src.services.portfolio_valuation import (
    combine_brokers,
    holdings_history,
    load_portfolio,
    pence_as_pounds,
    results_by_year,
    unrecorded_splits,
    value_history,
)

from .advice import _advice, _for_entity, _settings
from .common import _PERIODS, DEFAULT_BASE, TAB, _sum
from .crisis import emergency_active, emergency_view
from .entry import entry_plan
from .news import holdings_news
from .views import (
    _allocation,
    _cash_list,
    _filter,
    _highlights,
    _history_figure,
    _holdings_table,
    _last_days,
    _metrics,
    _sorted,
    _trade_matches,
    _trades_table,
    _years_table,
)

# Inputs that several parts of the tab react to
_REFRESH = [tab_tick(TAB), Input("portfolio-changed", "data"), Input("portfolio-base", "value")]
_FILTERS = [Input("portfolio-filter-broker", "value"), Input("portfolio-filter-sector", "value"),
           Input("portfolio-filter-text", "value")]


def register_overview_callbacks(app) -> None:

    @live_callback(
        app,
        [Output("portfolio-metrics", "children"), Output("portfolio-holdings", "children"),
         Output("portfolio-allocation", "children"), Output("portfolio-trades", "children"),
         Output("portfolio-cash", "children"), Output("portfolio-years", "children"),
         Output("portfolio-filter-broker", "options"), Output("portfolio-filter-sector", "options"),
         Output("portfolio-broker-names", "children"), Output("portfolio-highlights", "children")],
        [*_REFRESH, *_FILTERS, Input("portfolio-combine", "value"), Input("portfolio-sort", "value")],
        prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_overview(_tick, _changed, base, brokers, sectors, text, combine, sort_by):
        portfolio = load_portfolio(base)
        holdings = _filter(portfolio.holdings, brokers, sectors, text)
        selected = (brokers, sectors, text)
        sales = [item for item in portfolio.ledger.sales if _trade_matches(portfolio, item, *selected)]
        payments = [item for item in portfolio.ledger.dividends if _trade_matches(portfolio, item, *selected)]
        realized = [portfolio.realized_gain(sale) for sale in sales]
        dividends = _sum(portfolio.dividend_value(item) for item in payments)
        trades = [t for t in portfolio.transactions if _trade_matches(portfolio, t, *selected)]
        # Chosen values stay in the options, or the dropdown could not clear them
        broker_names = sorted({item.broker for item in (*portfolio.transactions, *portfolio.cash)}
                              | set(brokers or []))
        sector_names = sorted({h.sector for h in portfolio.holdings} | set(sectors or []))
        return (
            # Cash has no sector or name
            _metrics(holdings, realized, dividends,
                     0.0 if sectors or text else max(portfolio.cash_value(brokers) + unbooked_money(portfolio, brokers), 0.0),
                     base),
            _holdings_table(_sorted(combine_brokers(holdings) if combine else holdings, sort_by),
                            _sum(h.value for h in holdings), base, empty=not portfolio.transactions),
            _allocation(holdings, base),
            _trades_table(portfolio, trades),
            _cash_list(portfolio, brokers),
            _years_table(results_by_year(portfolio, sales, payments), base),
            broker_names, sector_names, [html.Option(value=name) for name in broker_names],
            _highlights(holdings),
        )

    @live_callback(
        app, Output("portfolio-news", "children"), [*_REFRESH, *_FILTERS],
        prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_news(_tick, _changed, base, brokers, sectors, text):
        return holdings_news(_filter(load_portfolio(base).holdings, brokers, sectors, text))

    @live_callback(
        app, [Output("portfolio-history", "figure"), Output("portfolio-history-note", "children"),
              Output("portfolio-splits", "children")],
        [*_REFRESH, *_FILTERS, Input("portfolio-period", "value")], prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_history(_tick, _changed, base, brokers, sectors, text, period):
        portfolio = load_portfolio(base)
        symbols = None
        if sectors or text:
            symbols = {t.symbol for t in portfolio.transactions
                       if _trade_matches(portfolio, t, brokers, sectors, text)}
        frame, missing = value_history(portfolio, set(brokers or []), symbols)
        note = "Past prices are adjusted for dividends and splits."
        if len(frame) == 1:
            # A pasted list gets one date for all its purchases, today unless it was changed
            day = frame.index[0]
            frame, missing = holdings_history(portfolio, set(brokers or []), symbols, _PERIODS.get(period) or 365)
            note = (f"All purchases are dated {day:%Y-%m-%d}, so the chart shows what today's holdings were worth "
                    "before you bought them, not your own result. Enter the real days with Set dates under "
                    "Trades to see that. " + note)
        if missing:
            note += f" Without past prices, and therefore left out: {', '.join(missing)}."
        splits = [
            html.Li(f"{symbol} at {broker}: {ratio:g} : 1 on {day}")
            for symbol, broker, day, ratio in unrecorded_splits(portfolio)
        ]
        warnings = [dbc.Alert([
            "Your purchases look like the numbers from before a stock split. Add a trade of the type Split, "
            "or the value of these holdings is wrong:", html.Ul(splits),
        ], color="warning")] if splits else []
        if pence := pence_as_pounds(portfolio):
            warnings.append(dbc.Alert([
                "These prices look like pence that were stored as pounds. Divide the price, and the fee if it was "
                "in pence too, by 100:",
                html.Ul([html.Li(f"{t.symbol} at {t.broker}: {plain_number(t.price)} {t.currency} on {t.traded_on}")
                         for t in pence]),
            ], color="warning"))
        if unknown := portfolio.unconverted():
            warnings.append(dbc.Alert(
                f"There is no exchange rate to {base} for {', '.join(unknown)} at the moment. Cash, sales and "
                "dividends in it are missing from the totals.", color="warning"))
        return _history_figure(_last_days(frame, period), base), note, warnings

    @app.callback(
        [Output("portfolio-filter-broker", "value"), Output("portfolio-filter-sector", "value"),
         Output("portfolio-filter-text", "value")],
        Input({"type": "portfolio-filter-clear", "index": ALL}, "n_clicks"), prevent_initial_call=True,
    )
    def clear_filter(clicks):
        # The button triggers this without a click when it appears
        if not any(clicks):
            raise PreventUpdate
        return None, None, ""


def register_advice_callbacks(app) -> None:
    @live_callback(
        app, Output("portfolio-advice", "children"),
        [*_REFRESH, Input("portfolio-budget", "value"), Input("portfolio-limit-position", "value"),
         Input("portfolio-limit-sector", "value"), Input("portfolio-limit-risk", "value"),
         Input("portfolio-fee-order", "value"), Input("portfolio-whole-shares", "value"),
         Input("portfolio-emergency-mode", "value"), Input("portfolio-emergency-needed", "value")],
        prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_advice(_tick, _changed, base, budget, *settings):
        *settings, mode, needed = settings
        return _advice(base, budget, *_settings(*settings), emergency_active(mode), None if budget is not None else needed)

    @live_callback(
        app, Output("portfolio-emergency", "children"),
        [*_REFRESH, Input("portfolio-emergency-mode", "value"), Input("portfolio-emergency-needed", "value"),
         Input("portfolio-limit-position", "value"), Input("portfolio-limit-sector", "value"),
         Input("portfolio-limit-risk", "value"), Input("portfolio-fee-order", "value"),
         Input("portfolio-whole-shares", "value")],
        prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_emergency(_tick, _changed, base, mode, needed, *settings):
        return emergency_view(base, mode, needed, *_settings(*settings))

    @live_callback(
        app, Output("portfolio-entry", "children"),
        [*_REFRESH, Input("portfolio-entry-market", "value"), Input("portfolio-budget", "value"),
         Input("portfolio-emergency-needed", "value"), Input("portfolio-fee-order", "value")],
        prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_entry(_tick, _changed, base, market, budget, needed, fee):
        return entry_plan(market, base, budget, needed, OrderRules(max(fee or 0, 0)))

    # Beside the body of the dialog, so that its export as an image leaves it out
    @app.callback(
        Output("prediction-portfolio", "children"),
        Input("prediction-detail-cache", "data"),
        [State("portfolio-base", "value"), State("portfolio-budget", "value"),
         State("portfolio-limit-position", "value"), State("portfolio-limit-sector", "value"),
         State("portfolio-limit-risk", "value"), State("portfolio-fee-order", "value"),
         State("portfolio-whole-shares", "value"), State("portfolio-emergency-mode", "value"),
         State("portfolio-emergency-needed", "value")],
        # The text of the previous prediction must not stand beside the next one
        running=[(Output("prediction-portfolio", "style"), {"visibility": "hidden"}, {})],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=None, log_traceback=False)
    @serve_stale()
    def show_in_prediction(shown, base, budget, *settings):
        if not shown or not shown.get("prediction_id"):
            raise PreventUpdate
        with get_scoped_session() as db:
            entity_id = db.scalar(select(Prediction.entity_id)
                                  .where(Prediction.prediction_id == shown["prediction_id"]))
        if entity_id is None:
            return None
        *settings, mode, needed = settings
        plan = make_plan(base or DEFAULT_BASE, budget, *_settings(*settings), emergency_active(mode),
                         local_time(utc_now()).date(), needed)
        if not plan.holdings and plan.budget <= 0 and not plan.cash:
            return None
        return dbc.Alert([icon("briefcase", "me-2"), html.Strong("Your portfolio: "),
                          *_for_entity(plan, entity_id, base or DEFAULT_BASE)],
                         color="secondary", className="mb-0 py-2 small")

    @app.callback(
        [Output("pred-entity-filter", "value"), Output("refresh-toast", "is_open", allow_duplicate=True),
         Output("refresh-toast", "children", allow_duplicate=True),
         Output("refresh-toast", "icon", allow_duplicate=True)],
        Input("pred-own-securities", "n_clicks"),
        [State("pred-entity-filter", "value"), State("pred-entity-filter", "options")],
        prevent_initial_call=True,
    )
    @safe_callback(log_traceback=False)
    @serve_stale()
    def filter_predictions(clicks, chosen, options):
        """Limit the predictions to the user's holdings; a second click shows all again."""
        if not clicks:
            raise PreventUpdate
        keep = dash.no_update
        with get_scoped_session() as db:
            names = load_news_names(db)
        holdings = link_news(load_portfolio(DEFAULT_BASE).holdings, names)
        known = {option["value"] for option in options or []}
        own = sorted({ticker for h in holdings for ticker in (h.symbol, h.prediction_ticker)} & known)
        if not own:
            return keep, True, "There are no predictions for the securities in your portfolio.", "info"
        return (None if set(chosen or []) == set(own) else own), keep, keep, keep
