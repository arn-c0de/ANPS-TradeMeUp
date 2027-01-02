"""Refresh ticks for the dashboard tabs.

Every tab is mounted all the time, so a callback listening to the global
interval runs for each tab - visible or not. Callbacks listen to their tab's
tick instead, which only advances while that tab is on screen (and once more
right when it is opened, so its content is never stale).

Opening a tab is also what first loads it: callbacks of tabs other than the
dashboard set ``prevent_initial_call=True``, or they delay the page load.
"""
import functools
import hashlib
import json

import dash
from dash import Input, Output, State, dcc
from plotly.utils import PlotlyJSONEncoder

LIVE_TABS = (
    "dashboard", "news", "predictions", "simulations", "statistics", "control", "system",
    "portfolio",
)

# Seconds between refreshes for tabs that need it less often than every interval.
# Statistics runs a dozen aggregations over days of data on each refresh, and the
# quotes behind the portfolio are cached for a minute.
_SLOW_TABS = {"statistics": 30, "portfolio": 60}

# Opening a tab always refreshes it. Half an interval of tolerance keeps timer
# jitter from delaying a slow refresh by a whole interval.
_ADVANCE_ACTIVE_TICK = f"""
function(n_intervals, activeTab) {{
    const tabs = {list(LIVE_TABS)};
    const slow = {json.dumps(_SLOW_TABS)};
    const shown = window.tradeMeUpTick || {{}};
    const now = Date.now();
    const due = !document.hidden && (shown.tab !== activeTab
        || now - shown.time >= (slow[activeTab] || 0) * 1000 - 2500);
    if (due) {{ window.tradeMeUpTick = {{tab: activeTab, time: now}}; }}
    return tabs.map(function(tab) {{
        return due && tab === activeTab ? now : window.dash_clientside.no_update;
    }});
}}
"""


# Tables with thousands of components. Dash notifies every mounted component on
# every state change, visible or not, so these are only mounted while their tab
# is open. Their callbacks must fill them on opening and skip hidden tabs.
LARGE_TABLES = {
    "news-feed": "news",
    "predictions-table": "predictions",
    "simulation-table": "simulations",
    "logs-table-container": "system",
}
# Of these, the ones refreshed on every tick; resent only when they changed
_TICKING_TABLES = ("news-feed", "simulation-table")

_UNMOUNT_HIDDEN_TABLES = f"""
function(activeTab) {{
    const keep = window.dash_clientside.no_update;
    const tabs = {list(LARGE_TABLES.values()) + [LARGE_TABLES[table] for table in _TICKING_TABLES]};
    return tabs.map(function(tab) {{ return tab === activeTab ? keep : null; }});
}}
"""

# First output of every live_callback, filled while the tabs register
_live_components: set[str] = set()


def _tick_id(tab_id: str) -> str:
    if tab_id not in LIVE_TABS:
        raise ValueError(f"Tab has no refresh tick: {tab_id!r}")
    return f"tick-{tab_id}"


def tick_stores() -> list:
    """Stores holding the ticks; part of the app layout."""
    return [
        *(dcc.Store(id=_tick_id(tab)) for tab in LIVE_TABS),
        *(dcc.Store(id=_digest_id(component)) for component in sorted(_live_components)),
    ]


def tab_tick(tab_id: str) -> Input:
    """Callback input that fires every interval while ``tab_id`` is visible."""
    return Input(_tick_id(tab_id), "data")


def active_tab_state() -> State:
    """Callback state for :func:`require_active_tab`."""
    return State("tabs", "active_tab")


def require_active_tab(active_tab: str | None, tab_id: str) -> None:
    """Stop the callback of a large table while its tab is hidden."""
    if active_tab != tab_id:
        raise dash.exceptions.PreventUpdate


def _digest_id(table_id: str) -> str:
    return f"digest-{table_id}"


def send_if_changed(content, shown_digest: str | None) -> tuple:
    """Return ``(content, digest)``, or stop if the browser already shows this content."""
    encoded = json.dumps(content, cls=PlotlyJSONEncoder).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    if digest == shown_digest:
        raise dash.exceptions.PreventUpdate
    return content, digest


def live_callback(app, output, inputs, state=(), **kwargs):
    """``app.callback`` for content that refreshes on a tick.

    Content the browser already shows is not sent again. That saves the transfer
    and the redraw, and keeps what the user did to it, such as a zoomed chart.
    Nothing else may write these outputs, or the comparison goes wrong.
    """
    outputs = list(output) if isinstance(output, (list, tuple)) else [output]
    inputs = list(inputs) if isinstance(inputs, (list, tuple)) else [inputs]
    component = outputs[0].component_id
    _live_components.add(component)

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args):
            *args, shown_digest = args
            content, digest = send_if_changed(func(*args), shown_digest)
            return (*content, digest) if len(outputs) > 1 else (content, digest)

        app.callback(
            [*outputs, Output(_digest_id(component), "data")], inputs,
            [*state, State(_digest_id(component), "data")], **kwargs,
        )(wrapper)
        return func

    return decorator


def register_tick_callback(app) -> None:
    """Advance the visible tab's tick in the browser, without a server round trip."""
    app.clientside_callback(
        _ADVANCE_ACTIVE_TICK,
        [Output(_tick_id(tab), "data") for tab in LIVE_TABS],
        Input("interval-component", "n_intervals"),
        Input("tabs", "active_tab"),
        prevent_initial_call=True,
    )
    app.clientside_callback(
        _UNMOUNT_HIDDEN_TABLES,
        [Output(table, "children", allow_duplicate=True) for table in LARGE_TABLES]
        + [Output(_digest_id(table), "data", allow_duplicate=True) for table in _TICKING_TABLES],
        Input("tabs", "active_tab"),
        prevent_initial_call=True,
    )
