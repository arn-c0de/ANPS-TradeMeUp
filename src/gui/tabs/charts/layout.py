"""
Charts Tab - Layout Definition
"""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs.charts.chart_options import CHART_TOGGLES, CHART_TYPES, TIMEFRAME_LABELS
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.options import CHART_TIMEFRAME_OPTIONS

# Type of the button -> store that receives its clicks
PANEL_BUTTONS = {
    "panel-settings-btn": "chart-clicked-settings",
    "overlay-manage-btn": "chart-clicked-levels",
    "overlay-list-item": "chart-clicked-chip",
    "chart-news": "chart-clicked-news",
}

CHART_TYPE_CHOICES = [{"label": label, "value": kind} for kind, (label, _, _) in CHART_TYPES.items()]


def _setting_button(key, value, content, title):
    """Toolbar button that changes the active chart."""
    return dbc.Button(content, id={"type": "chart-setting", "key": key, "value": value}, color="secondary",
                      outline=True, size="sm", title=title)


SHORTCUTS = (
    ("1 - 8", "Timeframe"), ("J / K", "Next / previous chart"), ("N", "New chart"), ("F", "Fullscreen"),
    ("U", "Open the last closed chart again"),
    ("Left / Right", "Move in time"), ("+ / -", "Zoom"), ("0", "Back to the timeframe"),
    ("M", "Measure: then drag from one point to another"), ("Esc", "Remove the measurement, leave fullscreen"),
    ("Wheel", "Zoom; with Shift move in time"), ("Double-click", "Back to the timeframe"),
    ("Shift + click", "Add a level at this price"), ("Drag a tab", "Change the order of the charts"),
)


def _shortcut_help():
    rows = [html.Tr([html.Td(html.Kbd(keys)), html.Td(text)]) for keys, text in SHORTCUTS]
    return dbc.Popover(
        [dbc.PopoverHeader("Keys and mouse"), dbc.PopoverBody(html.Table(html.Tbody(rows), className="chart-shortcuts"))],
        target="chart-help-btn", trigger="legacy", placement="bottom-end", className="chart-help",
    )


def _toolbar():
    """Timeframe, chart type and indicators of the active chart."""
    timeframes = [
        _setting_button("timeframe", option["value"], TIMEFRAME_LABELS[option["value"]],
                        f"{option['label']} (key {number})")
        for number, option in enumerate(CHART_TIMEFRAME_OPTIONS, start=1)
    ]
    types = [
        _setting_button("chart_type", kind, icon_text(icon_name, label), title)
        for kind, (label, icon_name, title) in CHART_TYPES.items()
    ]
    toggles = [_setting_button("toggle", name, label, title) for name, (label, title, _) in CHART_TOGGLES.items()]
    return html.Div([
        dbc.ButtonGroup(timeframes, size="sm", className="chart-timeframes"),
        dbc.ButtonGroup(types, size="sm"),
        html.Div(toggles, className="chart-toggles"),
    ], className="chart-toolbar")


def _view_tools():
    """Arrangement of all charts, and actions that are no setting of a chart."""
    views = [
        dbc.Button(icon(icon_name), id=f"layout-{mode}", color="secondary", outline=True, size="sm", title=title)
        for mode, icon_name, title in (
            ("single", "square", "One chart"), ("split-h", "columns-2", "Two charts side by side"),
            ("split-v", "rows-2", "Two charts stacked"), ("quad", "grid-2x2", "Four charts"),
        )
    ]
    return html.Div([
        html.Div(
            dcc.Dropdown(
                id="layout-preset-dropdown",
                options=[
                    {"label": "Equal columns", "value": "equal"},
                    {"label": "Wide left", "value": "left-focus"},
                    {"label": "Wide right", "value": "right-focus"},
                ],
                value="equal", clearable=False, searchable=False,
            ),
            id="layout-preset", className="d-none",
        ),
        dbc.ButtonGroup(views, size="sm"),
        dbc.Button(icon("ruler"), id="chart-measure-btn", color="secondary", outline=True, size="sm",
                   title="Measure change, percent and bars between two points (key M)"),
        dbc.Button(icon("download"), id="chart-csv-btn", color="secondary", outline=True, size="sm",
                   title="Download the bars of the active chart as CSV"),
        dbc.Button(icon("refresh-cw"), id="refresh-all-panels-btn", color="secondary", outline=True, size="sm",
                   title="Load current prices"),
        dbc.Button(icon("maximize"), id="toggle-fullscreen-btn", color="info", size="sm", outline=True,
                   title="Fullscreen (key F, Esc to leave)"),
        dbc.Button(icon("circle-question-mark"), id="chart-help-btn", color="secondary", outline=True, size="sm",
                   title="Keys and mouse"),
        _shortcut_help(),
        dcc.Download(id="chart-csv-download"),
    ], className="chart-view-tools")


def create_layout():
    """Create charts tab layout with modern tab-based interface"""
    return dbc.Container([
        # Auto-refresh interval for price updates
        dcc.Interval(id='chart-price-update-interval', interval=30000, n_intervals=0),  # 30 seconds
        dcc.Interval(id='chart-update-interval', interval=300000, n_intervals=0),  # set by choose_refresh_interval

        # Store for cached price data (non-blocking)
        dcc.Store(id='chart-price-cache-store', storage_type='memory', data={}),

        # Store for open chart tabs. Ids without the symbol are renamed on opening, which draws everything twice
        dcc.Store(id='chart-tabs-store', storage_type='local', data={
            'tabs': [
                {'id': 'tab-AAPL-1', 'symbol': 'AAPL', 'timeframe': '1mo', 'chart_type': 'candlestick', 'show_volume': True, 'show_ma': False},
                {'id': 'tab-MSFT-1', 'symbol': 'MSFT', 'timeframe': '1mo', 'chart_type': 'candlestick', 'show_volume': True, 'show_ma': False},
                {'id': 'tab-GOOGL-1', 'symbol': 'GOOGL', 'timeframe': '1mo', 'chart_type': 'candlestick', 'show_volume': True, 'show_ma': False},
            ],
            'active_tab': 'tab-AAPL-1'
        }),

        # The same while this tab is open. Callbacks listen to it, as the browser restores the
        # store above on every page load, which made requests for charts nobody saw
        dcc.Store(id='open-charts'),

        # Store for bracket/break overlays per chart (DB-backed, memory storage only)
        dcc.Store(id='chart-overlays-store', storage_type='memory', data={
            'tabs': {}
        }),

        # Store for chart zoom/pan state (persisted in browser localStorage)
        dcc.Store(id='chart-view-state', storage_type='local', data={
            'tabs': {}  # {tab_id: {'timeframe', 'bar', 'offset', 'span', 'follow', 'right_gap', 'level'}}
        }),

        # Store for loaded chart data metadata (for infinite scroll)
        dcc.Store(id='chart-loaded-data-store', storage_type='memory', data={
            'tabs': {}  # {tab_id: {'symbol': str, 'timeframe': str, 'data_points': int, 'complete': bool}}
        }),

        # Written by price_charts.js when the first loaded bar comes into view
        # A store without ``data`` runs no callback when the page loads; with data=None it does
        dcc.Store(id='chart-scroll-request', storage_type='memory'),

        # Written by price_charts.js: clicked prediction marker, price of a Shift+click, dragged line
        dcc.Store(id='chart-clicked-prediction', storage_type='memory'),
        dcc.Store(id='chart-clicked-level', storage_type='memory'),
        dcc.Store(id='chart-moved-line', storage_type='memory'),

        # Written by price_charts.js: last clicked button of a chart. The buttons themselves are no inputs of
        # the server: after a partial redraw, Dash sends the old clicks of the unchanged charts again
        *(dcc.Store(id=store, storage_type='memory') for store in PANEL_BUTTONS.values()),

        # Indicators of a chart that has not chosen any, for price_charts.js
        dcc.Store(id='chart-toggle-defaults', storage_type='memory',
                  data={name: shown for name, (_, _, shown) in CHART_TOGGLES.items()}),

        # Message of a failed action, shown above the charts
        dcc.Store(id='chart-notice', storage_type='memory'),

        # Order of the chart tabs after dragging one of them
        dcc.Store(id='chart-tab-order', storage_type='memory'),

        # What the display area currently shows, see callbacks/render.py
        dcc.Store(id='chart-drawn', storage_type='memory'),

        # Counter that redraws the charts without changing their settings
        dcc.Store(id='chart-redraw', storage_type='memory', data=0),

        # Selected view: single, split-h, split-v or quad
        dcc.Store(id='quad-mode-store', storage_type='session', data={'mode': 'single'}),

        # Store for fullscreen state
        dcc.Store(id='chart-fullscreen-state', storage_type='memory', data={'fullscreen': False}),

        # Track which chart opened the overlay modal
        dcc.Store(id='overlay-modal-tab-id', storage_type='session', data=None),

        # ESC key listener for fullscreen
        dcc.Input(id='esc-key-listener', type='text', style={'display': 'none'}),

        # Everything that is shown in fullscreen mode
        html.Div([
            # Filled by price_charts.js when a price crosses a level
            html.Div(id="chart-alerts", role="status"),
            dbc.Card([
                html.Div([
                    html.Div(id='chart-tab-buttons', className='chart-tab-bar'),
                    dbc.Button(icon_text("plus", "New"), id="add-chart-tab-btn", color="success", size="sm",
                               outline=True, className="ms-2 chart-tab-add-btn"),
                    _view_tools(),
                ], className="chart-tabs-row d-flex align-items-center px-3"),
                _toolbar(),
            ], className="mb-2"),
            html.Div(id='chart-display-area', className="load-area"),
        ], id="chart-workspace", className="chart-container-normal"),

        # News and predictions of one company, opened from the header of its chart
        dbc.Offcanvas(html.Div(id="chart-news-body"), id="chart-news-panel", placement="end", is_open=False,
                      title="News", scrollable=True, backdrop=False),

        # Add New Tab Modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(icon_text("plus", "Add New Chart"))),
            dbc.ModalBody([
                dbc.Label("Stock Symbol", className="mb-1"),
                dcc.Dropdown(
                    id="new-tab-symbol-input",
                    placeholder="Type to search symbol or company name...",
                    options=[],
                    searchable=True,
                    clearable=True,
                    className="mb-3"
                ),

                dbc.Label("Timeframe", className="mb-1"),
                dcc.Dropdown(
                    id="new-tab-timeframe-selector",
                    options=CHART_TIMEFRAME_OPTIONS,
                    value='1mo',
                    clearable=False,
                    className="mb-3"
                ),

                dbc.Label("Chart Type", className="mb-1"),
                dcc.Dropdown(
                    id="new-tab-chart-type-selector",
                    options=CHART_TYPE_CHOICES,
                    value='candlestick',
                    clearable=False,
                    className="mb-3"
                )
            ]),
            dbc.ModalFooter([
                dbc.Button("Cancel", id="new-tab-cancel-btn", color="secondary", className="me-2"),
                dbc.Button("Add Chart", id="new-tab-add-btn", color="primary", disabled=True)
            ])
        ], id="new-tab-modal", size="md", is_open=False),

        # Panel Settings Modal (for individual chart settings)
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(icon_text("settings", "Panel Settings"))),
            dbc.ModalBody([
                dcc.Store(id="panel-settings-tab-id", data=None),

                dbc.Label("Timeframe", className="mb-1"),
                dcc.Dropdown(
                    id="panel-settings-timeframe",
                    options=CHART_TIMEFRAME_OPTIONS,
                    clearable=False,
                    className="mb-3"
                ),

                dbc.Label("Chart Type", className="mb-1"),
                dcc.Dropdown(
                    id="panel-settings-chart-type",
                    options=CHART_TYPE_CHOICES,
                    clearable=False,
                    className="mb-3"
                ),

                dbc.Label("Options", className="mb-1"),
                dbc.Checklist(
                    id="panel-settings-options",
                    options=[{"label": f" {label}", "value": name} for name, (label, _, _) in CHART_TOGGLES.items()],
                    value=[],
                    inline=False,
                    switch=True
                )
            ]),
            dbc.ModalFooter([
                dbc.Button("Cancel", id="panel-settings-cancel-btn", color="secondary", className="me-2"),
                dbc.Button("Apply", id="panel-settings-apply-btn", color="primary")
            ])
        ], id="panel-settings-modal", size="md", is_open=False, className="panel-settings-modal"),

        # Trading Overlay Modal (Brackets / Breaks)
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(icon_text("layers", "Levels"))),
            dbc.ModalBody([
                dbc.Tabs([
                    dbc.Tab(label="Brackets", tab_id="brackets", children=[
                        html.Div(id="overlay-brackets-container", className="overlay-group-container")
                    ]),
                    dbc.Tab(label="Breaks", tab_id="breaks", children=[
                        html.Div(id="overlay-breaks-container", className="overlay-group-container")
                    ])
                ], id="overlay-type-tabs", active_tab="brackets", className="overlay-tabs")
            ]),
            dbc.ModalFooter([
                dbc.Button("Close", id="overlay-modal-close-btn", color="secondary")
            ])
        ], id="trading-overlay-modal", size="lg", is_open=False, className="overlay-modal")

    ], fluid=True)
