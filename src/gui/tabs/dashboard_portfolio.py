"""Portfolio card of the dashboard.

The figures are calculated on every refresh. They never go to a log, nor through
``cached_query``, which would copy them to Redis.
"""
from dash import Input, Output, State, html

from src.gui.tabs.dashboard_overview import chart_link, kv_row, note
from src.gui.tabs.portfolio.news import holdings_news
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.price_format import format_money, percent_change
from src.gui.utils.ticks import calm_tick, live_callback, tab_tick
from src.services.market_data import serve_stale
from src.services.portfolio_valuation import Portfolio, combine_brokers, load_portfolio

_ARTICLES = 3


def portfolio_card(portfolio: Portfolio) -> html.Div:
    """Value, gains and the largest moves of the last session."""
    base, holdings = portfolio.base, combine_brokers(portfolio.holdings)
    if not holdings:
        return html.Div(note("No holdings yet. Enter your trades in the ",
                              html.A("Portfolio", href="#portfolio"), " tab to see their value here."))
    priced = [h for h in holdings if h.value is not None]
    if not priced:
        return html.Div(note("No prices for your holdings at the moment."))

    value = sum(h.value for h in priced)
    change = sum(h.day_change or 0.0 for h in priced)
    with_cost = [h for h in priced if h.cost is not None]
    cost, gain = sum(h.cost for h in with_cost), sum(h.gain for h in with_cost)

    def money_and_percent(amount: float, before: float) -> html.Strong:
        text, tone = percent_change(amount / before * 100 if before else None)
        return html.Strong(f"{format_money(amount, base, signed=True)} ({text})", className=tone)

    moves = [(h, h.day_change / (h.value - h.day_change) * 100) for h in priced
             if h.day_change and h.value != h.day_change]
    moves.sort(key=lambda item: -abs(item[1]))
    unpriced = len(holdings) - len(priced)
    return html.Div([
        html.Div(format_money(value, base), className="metric-value"),
        html.Div(f"{len(holdings)} securities" + (f", {unpriced} without price" if unpriced else ""),
                 className="metric-meta mb-1"),
        kv_row("Last session", money_and_percent(change, value - change)),
        kv_row("Open gain", money_and_percent(gain, cost)) if with_cost else None,
        html.Div("Largest moves", className="overview-heading") if moves else None,
        *(kv_row(chart_link("portfolio", h.symbol, h.name), html.Strong(text, className=tone))
          for h, (text, tone) in ((h, percent_change(pct)) for h, pct in moves[:3])),
    ])


def register_callbacks(app) -> None:
    # Apart from the other cards: the first prices after a start can take a while
    @live_callback(
        app, Output("overview-portfolio", "children"),
        [tab_tick("dashboard"), Input("portfolio-changed", "data")],
        [State("portfolio-base", "value")],
        card="overview-portfolio-card",
    )
    @safe_callback(default_return=note("The portfolio could not be loaded."), log_errors=False)
    @serve_stale()
    def update_overview_portfolio(_tick, _changed, base):
        return portfolio_card(load_portfolio(base or "EUR"))

    # Finding the news of a company goes through all recent predictions
    @live_callback(
        app, Output("overview-portfolio-news", "children"),
        [calm_tick(), Input("portfolio-changed", "data")],
        card="overview-portfolio-card",
    )
    @safe_callback(default_return=note("The news could not be loaded."), log_errors=False)
    @serve_stale()
    def update_overview_portfolio_news(_tick, _changed):
        holdings = combine_brokers(load_portfolio("EUR").holdings)
        if not holdings:
            return None
        return html.Div([html.Div("Latest news about them", className="overview-heading"),
                         holdings_news(holdings, _ARTICLES)], className="overview-news")
