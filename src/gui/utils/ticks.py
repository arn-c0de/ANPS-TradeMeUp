"""Refresh ticks for the dashboard tabs.

Every tab is mounted all the time, so a callback listening to the global
interval runs for each tab - visible or not. Callbacks listen to their tab's
tick instead, which only advances while that tab is on screen (and once more
right when it is opened, so its content is never stale).
"""
import hashlib
import json

import dash
from dash import Input, Output, State, dcc
from plotly.utils import PlotlyJSONEncoder

LIVE_TABS = (
    "dashboard", "news", "predictions", "simulations", "statistics", "control", "system",
)

_ADVANCE_ACTIVE_TICK = f"""
function(n_intervals, activeTab) {{
    const tabs = {list(LIVE_TABS)};
    return tabs.map(function(tab) {{
        return tab === activeTab && !document.hidden
            ? Date.now() : window.dash_clientside.no_update;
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


def _tick_id(tab_id: str) -> str:
    if tab_id not in LIVE_TABS:
        raise ValueError(f"Tab has no refresh tick: {tab_id!r}")
    return f"tick-{tab_id}"


def tick_stores() -> list:
    """Stores holding the ticks; part of the app layout."""
    return [
        *(dcc.Store(id=_tick_id(tab)) for tab in LIVE_TABS),
        *(dcc.Store(id=_digest_id(table)) for table in _TICKING_TABLES),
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


def digest_output(table_id: str) -> Output:
    return Output(_digest_id(table_id), "data")


def digest_state(table_id: str) -> State:
    return State(_digest_id(table_id), "data")


def send_if_changed(content, shown_digest: str | None) -> tuple:
    """Return ``(content, digest)``, or stop if the browser already shows this content."""
    encoded = json.dumps(content, cls=PlotlyJSONEncoder).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    if digest == shown_digest:
        raise dash.exceptions.PreventUpdate
    return content, digest


def register_tick_callback(app) -> None:
    """Advance the visible tab's tick in the browser, without a server round trip."""
    app.clientside_callback(
        _ADVANCE_ACTIVE_TICK,
        [Output(_tick_id(tab), "data") for tab in LIVE_TABS],
        Input("interval-component", "n_intervals"),
        Input("tabs", "active_tab"),
        # All tabs still load once with the page; only refreshes are gated
        prevent_initial_call=True,
    )
    app.clientside_callback(
        _UNMOUNT_HIDDEN_TABLES,
        [Output(table, "children", allow_duplicate=True) for table in LARGE_TABLES]
        + [Output(_digest_id(table), "data", allow_duplicate=True) for table in _TICKING_TABLES],
        Input("tabs", "active_tab"),
        prevent_initial_call=True,
    )
