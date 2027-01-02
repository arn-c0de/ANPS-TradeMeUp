"""
Shared GUI components for ANPS-TradeMeUp Dashboard
"""

import json
from uuid import uuid4

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.config.settings import VERSION
from src.gui.utils.icons import icon, icon_text
from src.models.database import utc_now
from src.services.market_hours import market_schedule, upcoming_events


def metric_card(icon_name: str, label: str, value: str, value_class: str = "",
                meta_left=None, meta_right=None) -> dbc.Card:
    """Compact tile: icon and label, one prominent value, optional small print."""
    return dbc.Card(
        dbc.CardBody([
            html.Div(icon_text(icon_name, label), className="metric-label"),
            html.Div(value, className=f"metric-value {value_class}".strip()),
            html.Div([
                html.Span(meta_left) if meta_left else None,
                html.Span(meta_right) if meta_right else None,
            ], className="metric-meta") if meta_left or meta_right else None,
        ]),
        className="metric-card h-100",
    )


def _action(icon_name: str, label: str, button_id: str, color: str, **props) -> dbc.Button:
    return dbc.Button(icon_text(icon_name, label), id=button_id, color=color, size="sm", **props)


def market_schedule_json() -> str:
    """The trading hours of the next days, as assets/market_clock.js reads them."""
    now = utc_now()
    return json.dumps({"markets": market_schedule(now), "events": upcoming_events(now)}, ensure_ascii=False)


def _market_clock() -> html.Div:
    """Date, time and the exchanges; assets/market_clock.js fills the empty elements."""
    return html.Div([
        html.Div([
            html.Div(id="clock-time", className="clock-time"),
            html.Div(id="clock-date", className="clock-date"),
        ], className="app-clock", title="Your local time"),
        html.Details([
            html.Summary([
                html.Span(id="market-strip", className="market-strip"),
                html.Span(id="market-count", className="market-count"),
                icon("chevron-down"),
            ], className="market-toggle", title="Show all exchanges"),
            html.Div([
                html.Div([
                    html.Span("Stock exchanges", className="market-heading"),
                    html.Span("Hours in local time of the exchange, opening and closing in yours",
                              className="market-sub"),
                ], className="market-panel-head"),
                html.Div(id="market-next", className="market-next"),
                html.Ul(id="market-list", className="market-list"),
                html.Div([
                    html.Div("Upcoming holidays and short days", className="market-heading"),
                    html.Ul(id="market-events", className="market-list"),
                    html.Div("Index levels can be delayed by 15 minutes or more. Lunar holidays in Hong Kong "
                             "and Shanghai are not listed.", className="market-sub"),
                ], className="market-panel-foot"),
            ], className="market-panel"),
        ], id="market-menu", className="market-menu"),
        html.Div(market_schedule_json(), id="market-schedule", hidden=True),
        html.Div(id="market-quotes", hidden=True),
        dcc.Store(id="market-chart-request"),  # set by a click on an index
        dcc.Interval(id="market-schedule-interval", interval=3600 * 1000),
        dcc.Interval(id="market-quotes-interval", interval=120 * 1000),
    ], className="app-markets")


def action_toast(text: str, color: str, header: str = "Pipeline") -> dbc.Toast:
    """Message about an action, for the children of a container.

    The new key gives every message its full time: the timer of a toast that is
    already open would go on and close the next message early.
    """
    return dbc.Toast(text, key=uuid4().hex, header=header, icon=color, is_open=True, dismissable=True, duration=6000,
                     style={"position": "fixed", "top": 66, "right": 10, "width": 350, "zIndex": 9999})


def create_navbar():
    """Create the top bar: brand, clock, exchanges, live status and global actions"""
    return html.Header([
        html.Div([
            html.Img(src="/assets/ANPS-LOGO.png", alt="ANPS", className="app-logo"),
            html.Div([
                html.Div(["TradeMeUp", html.Span(f"v{VERSION}", className="app-version")],
                         className="app-title"),
                html.Div("AI News Prediction System", className="app-subtitle"),
            ]),
        ], className="app-brand"),
        _market_clock(),
        html.Div([
            html.Div(id="continuous-status"),
            html.Div(id="live-status"),
        ], className="app-status"),
        html.Div([
            _action("rss", "Fetch RSS", "btn-fetch-rss-only", "secondary", outline=True,
                    title="Fetch news from the RSS feeds once (no AI analysis)"),
            dbc.ButtonGroup([
                _action("play", "Start Auto", "btn-start-continuous", "success", outline=True,
                        title="Run the pipeline continuously"),
                _action("pause", "Pause", "btn-pause-continuous", "warning", outline=True,
                        disabled=True, title="Finish the current phase, then wait"),
                _action("play", "Resume", "btn-resume-continuous", "warning",
                        style={"display": "none"}, title="Continue the paused pipeline"),
                _action("square", "Stop Auto", "btn-stop-continuous", "danger", outline=True,
                        title="Stop the continuous pipeline"),
            ], size="sm"),
            dbc.Button(icon("settings"), id="btn-open-settings", color="secondary", size="sm",
                       outline=True, title="Settings"),
        ], className="app-actions"),
    ], className="app-header")
