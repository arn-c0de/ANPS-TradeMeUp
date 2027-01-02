"""Reminder on the dashboard of day trades that were not sold yet."""
from datetime import datetime

import dash_bootstrap_components as dbc
from dash import Input, Output, html

from src.gui.tabs.portfolio.common import DEFAULT_BASE
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text
from src.gui.utils.ticks import calm_tick, live_callback
from src.gui.utils.time_format import local_time
from src.models.database import utc_now
from src.services.day_trading import trading_session
from src.services.market_data import serve_stale
from src.services.portfolio_valuation import combine_brokers, load_portfolio
from src.strategies.schedule import session_hours

from .data import OpenDayTrade, find_open_day_trades


def _names(items: list[OpenDayTrade]) -> str:
    return ", ".join(dict.fromkeys(item.name for item in items))


def reminder(items: list[OpenDayTrade], now: datetime) -> dbc.Alert | None:
    """Which day trades to sell, and by when. Red once their session is over."""
    if not items:
        return None
    session = trading_session(now)
    late = [item for item in items if item.session < session]
    due = [item for item in items if item.session >= session]
    lines = []
    if late:
        lines.append(html.Div([html.Strong("Should have been sold already: "), _names(late)]))
    if due:
        close = local_time(session_hours(due[0].session)[1])
        lines.append(html.Div([html.Strong(f"Sell by {close:%a, %H:%M}: "), _names(due)]))
    return dbc.Alert([
        html.H6(icon_text("clock", "Open day trades"), className="mb-1"), *lines,
        html.A("Open the Trade tab", href="#trade", className="alert-link small"),
    ], color="danger" if late else "warning", className="mb-3")


def register_reminder(app) -> None:
    @live_callback(app, Output("dashboard-day-trades", "children"), [calm_tick(), Input("portfolio-changed", "data")])
    @safe_callback(default_return=None, log_traceback=False)
    @serve_stale()
    def update_reminder(_tick, _changed):
        portfolio = load_portfolio(DEFAULT_BASE)
        return reminder(find_open_day_trades(portfolio, combine_brokers(portfolio.holdings)), utc_now())
