"""
Shared GUI components for ANPS-TradeMeUp Dashboard
"""

import dash_bootstrap_components as dbc
from dash import html

from src.config.settings import VERSION
from src.gui.utils.icons import icon, icon_text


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


def create_navbar():
    """Create the top bar: brand, live status and global actions"""
    return html.Header([
        html.Div([
            html.Img(src="/assets/ANPS-LOGO.png", alt="", className="app-logo"),
            html.Div([
                html.Div(["ANPS-TradeMeUp", html.Span(f"v{VERSION}", className="app-version")],
                         className="app-title"),
                html.Div("AI News Prediction System", className="app-subtitle"),
            ]),
        ], className="app-brand"),
        html.Div([
            html.Div(id="continuous-status"),
            html.Div(id="live-status"),
        ], className="app-status"),
        html.Div([
            _action("rss", "Fetch RSS", "btn-fetch-rss-only", "secondary", outline=True,
                    title="Fetch news from the RSS feeds once (no AI analysis)"),
            dbc.ButtonGroup([
                _action("play", "Start Auto", "btn-start-continuous", "success", outline=True),
                _action("pause", "Pause", "btn-pause-continuous", "warning", outline=True,
                        disabled=True, title="Finish the current phase, then wait"),
                _action("play", "Resume", "btn-resume-continuous", "warning",
                        style={"display": "none"}, title="Continue the paused pipeline"),
                _action("square", "Stop Auto", "btn-stop-continuous", "danger", outline=True),
            ], size="sm"),
            dbc.Button(icon("settings"), id="btn-open-settings", color="secondary", size="sm",
                       outline=True, title="Settings"),
        ], className="app-actions"),
    ], className="app-header")
