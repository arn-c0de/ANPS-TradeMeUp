"""
ANPS-TradeMeUp Dashboard - Main Application
Multi-tab dashboard for monitoring news, predictions, and system health
"""

import logging
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
from dash import dcc, html

from src.config.settings import VERSION, settings
from src.gui.access import dashboard_bind_host, protect_dashboard
from src.gui.callbacks import register_charts_callbacks, register_common_callbacks
from src.gui.components import create_navbar
from src.gui.helpers.prediction_details import create_prediction_modal
from src.gui.tabs import (
    calendar,
    charts,
    control,
    dashboard,
    databases,
    graph,
    news,
    portfolio,
    predictions,
    simulations,
    statistics,
    strategies,
    system,
    testing,
    trade,
)
from src.gui.tabs import settings as settings_tab
from src.gui.utils.dropdowns import enlarge_dropdown_menus
from src.gui.utils.page_load import cache_versioned_assets
from src.gui.utils.page_version import META_NAME, code_version, send_version
from src.gui.utils.ticks import register_tick_callback, tick_stores
from src.utils.script_logging import configure_script_logging
from src.utils.warning_filters import silence_third_party_warnings

silence_third_party_warnings()
configure_script_logging(settings.log_level)

# Attach DB log handler for the GUI process
try:
    from src.utils.db_log_handler import attach_db_handler as _attach_db_handler
    _attach_db_handler(source="gui")
except Exception as e:
    # Only the type: the message of a connection error can carry the DB URL.
    logging.getLogger(__name__).warning("DB log handler not attached (%s)", type(e).__name__)

APP_VERSION = code_version(Path(__file__).resolve().parents[1])

# Plain Bootstrap in dark mode; the look comes from assets/theme_dark.css
enlarge_dropdown_menus()  # before any layout is built

app = dash.Dash(
    __name__,
    external_stylesheets=[{
        "href": "https://cdn.jsdelivr.net/npm/bootstrap@5.3.9/dist/css/bootstrap.min.css",
        "rel": "stylesheet",
        "integrity": "sha384-yEPZ7jP9S0QKiUQ0m3jjsO4ProIW7wvR9gXkI7JOGa2XVsw53Yke2bsdkBbjmmiX",
        "crossorigin": "anonymous",
    }],
    meta_tags=[{"name": META_NAME, "content": APP_VERSION}],
    suppress_callback_exceptions=True,
    # Included by index_string at a fixed position; the 3D library only once it is needed
    assets_ignore="react_suppress\\.js|export_a4\\.js|graph3d\\.vendor\\.js",
    # Improve asset loading reliability
    serve_locally=True,
    compress=False,  # Disable compression to avoid cache issues during dev
)

app.title = f"ANPS-TradeMeUp v{VERSION} - AI Trading Intelligence"
send_version(app.server, APP_VERSION)
cache_versioned_assets(app.server)

# Custom dark theme CSS for dropdowns, date pickers and news cards
app.index_string = '''
<!DOCTYPE html>
<html lang="en" data-bs-theme="dark">
    <head>
        <script src="/assets/react_suppress.js"></script>
        {%metas%}
        <meta name="color-scheme" content="dark">
        <title>{%title%}</title>
        <link rel="icon" type="image/png" href="/assets/ANPS-LOGO.png">
        <link rel="shortcut icon" type="image/png" href="/assets/ANPS-LOGO.png">
        <link rel="apple-touch-icon" href="/assets/ANPS-LOGO.png">
        {%css%}
    </head>
    <body>
        {%app_entry%}
        <footer>
            {%config%}
            {%scripts%}
            <script src="/assets/export_a4.js"></script>
            {%renderer%}
        </footer>
    </body>
</html>
'''

# ============================================================================
# MAIN LAYOUT
# ============================================================================

def _nav_tab(module, label: str, tab_id: str, icon_name: str, group: str = "") -> dbc.Tab:
    """One page in the sidebar; ``group`` opens a new, titled section."""
    return dbc.Tab(
        module.create_layout(), label=label, tab_id=tab_id,
        tab_class_name=f"nav-icon icon-{icon_name}" + (f" nav-group nav-group-{group}" if group else ""),
    )


def serve_layout() -> html.Div:
    """Build the page per request: default date ranges end today, not at server start."""
    return html.Div([
        dcc.Location(id="url", refresh=False),
        dcc.Interval(id="url-tab-startup", interval=400, n_intervals=0, max_intervals=1),  # once after 400ms for hash-ready
        dcc.Interval(id="interval-component", interval=5*1000, n_intervals=0),  # 5 seconds for live updates
        *tick_stores(),  # per-tab refresh, so hidden tabs do not query the database
        dcc.Store(id="continuous-pipeline-state", data={"running": False, "pid": None}),
        dcc.Store(id="delete-action-store", data={"action": None, "params": None}),
        control.create_action_toast(),
        dcc.Store(id="portfolio-capital-store", storage_type="local", data={"capital": 100000, "currency": "USD", "risk_adjustment": 0.3}),

        # Shared stores for prediction modal (used by multiple tabs)
        dcc.Store(id="prediction-detail-cache", data={}),
        dcc.Store(id="prediction-live-request"),  # the dialog shows saved figures and waits for live prices
        dcc.Store(id="current-prediction-id", data=None),
        dcc.Store(id="refresh-loading-state", data={}),
        dcc.Store(id="simulation-sync-trigger", data={}),

        html.Button(id='refresh-all-panels', style={'display': 'none'}),

        # Shared prediction details modal (used by dashboard, predictions, simulations tabs)
        create_prediction_modal(),

        create_navbar(),
        html.Div(
            dbc.Tabs([
                # "nav-group" starts a group; its heading comes from theme_dark.css
                _nav_tab(dashboard, "Dashboard", "dashboard", "layout-dashboard", group="overview"),
                _nav_tab(news, "News Feed", "news", "newspaper"),
                _nav_tab(trade, "Trade", "trade", "coins"),
                _nav_tab(portfolio, "Portfolio", "portfolio", "briefcase"),
                _nav_tab(calendar, "Calendar", "calendar", "calendar-days"),
                _nav_tab(predictions, "Predictions", "predictions", "target", group="analysis"),
                _nav_tab(strategies, "Strategies", "strategies", "lightbulb"),
                _nav_tab(simulations, "Simulations", "simulations", "flask-conical"),
                _nav_tab(statistics, "Statistics", "statistics", "chart-column"),
                _nav_tab(charts, "Live Charts", "charts", "chart-candlestick"),
                _nav_tab(graph, "Graph", "graph", "waypoints"),
                _nav_tab(control, "Agent Control", "control", "sliders-horizontal", group="operations"),
                _nav_tab(testing, "Testing", "testing", "shield-check"),
                _nav_tab(system, "System Health", "system", "activity"),
                _nav_tab(databases, "Databases", "databases", "database"),
                _nav_tab(settings_tab, "Settings", "settings", "settings"),
            ], id="tabs", active_tab="dashboard", persistence=False),
            className="app-shell",
        ),
    ], className="app-root")


app.layout = serve_layout

register_common_callbacks(app)
register_tick_callback(app)
register_charts_callbacks(app)
dashboard.register_callbacks(app)
news.register_callbacks(app)
control.register_callbacks(app)
predictions.register_callbacks(app)
simulations.register_callbacks(app)
strategies.register_callbacks(app)
portfolio.register_callbacks(app)
trade.register_callbacks(app)
calendar.register_callbacks(app)
statistics.register_callbacks(app)
graph.register_callbacks(app)
testing.register_callbacks(app)
system.register_callbacks(app)
settings_tab.register_callbacks(app)
databases.register_callbacks(app)
protect_dashboard(app.server, inline_script_hashes=app.csp_hashes())

if __name__ == "__main__":
    host = dashboard_bind_host()

    print(f"Starting ANPS-TradeMeUp Dashboard v{VERSION}...")
    print(f"Dashboard will be available at: http://{host}:8050")
    app.run(debug=False, use_debugger=False, host=host, port=8050)
