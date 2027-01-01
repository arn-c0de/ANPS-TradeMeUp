"""Refresh ticks for the dashboard tabs.

Every tab is mounted all the time, so a callback listening to the global
interval runs for each tab - visible or not. Callbacks listen to their tab's
tick instead, which only advances while that tab is on screen (and once more
right when it is opened, so its content is never stale).
"""
from dash import Input, Output, dcc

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


def _tick_id(tab_id: str) -> str:
    if tab_id not in LIVE_TABS:
        raise ValueError(f"Tab has no refresh tick: {tab_id!r}")
    return f"tick-{tab_id}"


def tick_stores() -> list:
    """Stores holding the ticks; part of the app layout."""
    return [dcc.Store(id=_tick_id(tab)) for tab in LIVE_TABS]


def tab_tick(tab_id: str) -> Input:
    """Callback input that fires every interval while ``tab_id`` is visible."""
    return Input(_tick_id(tab_id), "data")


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
