"""Refresh ticks for the dashboard tabs.

Every tab is mounted all the time, so a callback listening to the global
interval runs for each tab - visible or not. Callbacks listen to their tab's
tick instead, which only advances while that tab is on screen (and once more
right when it is opened, so its content is never stale).

Opening a tab is also what first loads it: callbacks of tabs other than the
dashboard set ``prevent_initial_call=True``, or they delay the page load. The
dashboard is loaded by its first tick as well, so a page that opens on another
tab does not ask for its cards.
"""
import functools
import hashlib
import json

import dash
from dash import Input, Output, State, dcc
from plotly.utils import PlotlyJSONEncoder

from src.gui.utils.routing import VALID_MAIN_TAB_IDS

LIVE_TABS = (
    "dashboard", "news", "predictions", "simulations", "statistics", "control", "system",
    "portfolio", "trade", "graph", "calendar",
)

# Tabs with callbacks that run when the tab is opened, but not on every tick
_TABS_LOADED_ON_OPENING = ("predictions", "simulations", "strategies", "charts", "system", "databases", "settings")

# Seconds between refreshes for tabs that need it less often than every interval.
# Statistics runs a dozen aggregations over days of data on each refresh, and the
# quotes behind the portfolio are cached for a minute. The simulation table is
# built from 200 rows each time, and only a pipeline run adds to it; what the
# user changes refreshes it at once.
_SLOW_TABS = {"statistics": 30, "portfolio": 60, "trade": 30, "simulations": 15, "graph": 120, "calendar": 15}

# Opening a tab always refreshes it. Half an interval of tolerance keeps timer
# jitter from delaying a slow refresh by a whole interval. The page load is the
# first tick, unless the address names another tab: that one is opened a moment later.
_ADVANCE_ACTIVE_TICK = f"""
function(n_intervals, activeTab) {{
    const tabs = {list(LIVE_TABS)};
    const slow = {json.dumps(_SLOW_TABS)};
    const keep = tabs.map(function() {{ return window.dash_clientside.no_update; }});
    if (!window.tradeMeUpTick) {{
        const wanted = window.location.hash.replace(/^#+/, "").trim();
        if (wanted !== activeTab && {json.dumps(sorted(VALID_MAIN_TAB_IDS))}.includes(wanted)) {{ return keep; }}
    }}
    const shown = window.tradeMeUpTick || {{}};
    const now = Date.now();
    const due = !document.hidden && (shown.tab !== activeTab
        || now - shown.time >= (slow[activeTab] || 0) * 1000 - 2500);
    if (due) {{ window.tradeMeUpTick = {{tab: activeTab, time: now}}; }}
    return due ? tabs.map(function(tab) {{
        return tab === activeTab ? now : window.dash_clientside.no_update;
    }}) : keep;
}}
"""


# The dashboard has cards that follow the pipeline, and others whose data is reused
# for a minute. Asking for the latter every time made three requests per second.
CALM_TICK = "tick-dashboard-calm"
_CALM_SECONDS = 30

_ADVANCE_CALM_TICK = f"""
function(tick) {{
    // The first tick of the dashboard fills the cards
    const last = window.tradeMeUpCalmTick;
    if (!tick || (last && tick - last < {_CALM_SECONDS * 1000 - 2500})) {{ return window.dash_clientside.no_update; }}
    window.tradeMeUpCalmTick = tick;
    return tick;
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
    "top-positive-entities": "statistics",
    "top-negative-entities": "statistics",
    "entity-details-table": "statistics",
    "strategy-list": "strategies",
    "db-news-table-container": "databases",
    "db-pred-table-container": "databases",
    "db-sim-table-container": "databases",
}
# Of these, the ones refreshed on every tick; resent only when they changed
_TICKING_TABLES = ("news-feed", "simulation-table", "top-positive-entities", "top-negative-entities",
                   "entity-details-table")

# Removing thousands of components takes a while, so the opened tab loads first.
# Going back within that time finds the tables still in place.
_UNMOUNT_DELAY_MS = 1500

# Without its digest, a table counts as not shown and is sent again
_UNMOUNT_HIDDEN_TABLES = f"""
function(activeTab) {{
    const tables = {json.dumps(LARGE_TABLES)};
    const ticking = {json.dumps(_TICKING_TABLES)};
    clearTimeout(window.tradeMeUpUnmount);
    window.tradeMeUpUnmount = setTimeout(function() {{
        Object.keys(tables).forEach(function(table) {{
            const shown = document.getElementById(table);
            if (tables[table] === activeTab || !shown || !shown.childElementCount) {{ return; }}
            window.dash_clientside.set_props(table, {{children: null}});
            if (ticking.includes(table)) {{
                window.dash_clientside.set_props("digest-" + table, {{data: null}});
            }}
        }});
    }}, {_UNMOUNT_DELAY_MS});
}}
"""

_MARK_OPENED_TAB = f"""
function(activeTab) {{
    const keep = window.dash_clientside.no_update;
    return {list(_TABS_LOADED_ON_OPENING)}.map(function(tab) {{
        return tab === activeTab ? Date.now() : keep;
    }});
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
        dcc.Store(id=CALM_TICK),
        *(dcc.Store(id=_opened_id(tab)) for tab in _TABS_LOADED_ON_OPENING),
        *(dcc.Store(id=_digest_id(component)) for component in sorted(_live_components)),
    ]


def tab_tick(tab_id: str) -> Input:
    """Callback input that fires every interval while ``tab_id`` is visible."""
    return Input(_tick_id(tab_id), "data")


def calm_tick() -> Input:
    """Like ``tab_tick("dashboard")``, for cards that seldom change: every 30 seconds."""
    return Input(CALM_TICK, "data")


def _opened_id(tab_id: str) -> str:
    if tab_id not in _TABS_LOADED_ON_OPENING:
        raise ValueError(f"Tab does not announce its opening: {tab_id!r}")
    return f"opened-{tab_id}"


def tab_opened(tab_id: str) -> Input:
    """Callback input that fires when the user opens ``tab_id``.

    Never listen to ``tabs.active_tab`` on the server: such a callback is sent for
    every tab the user opens, and the browser sends the requests one after the
    other, so the data of the opened tab waits for the answers of all others.
    """
    return Input(_opened_id(tab_id), "data")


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


# Checklist of the dashboard with the ids of the cards the user does not want to see
HIDDEN_CARDS = "overview-hidden"


def live_callback(app, output, inputs, state=(), card=None, **kwargs):
    """``app.callback`` for content that refreshes on a tick.

    Content the browser already shows is not sent again. That saves the transfer
    and the redraw, and keeps what the user did to it, such as a zoomed chart.
    Nothing else may write these outputs, or the comparison goes wrong.

    ``card`` is the id of the dashboard card around the content: while it is hidden,
    the function does not run and the browser is sent nothing but an empty card.

    The page load starts no live callback, the first tick of the tab does. Pass
    ``prevent_initial_call=False`` for content that no tick of a tab refreshes.
    """
    kwargs.setdefault("prevent_initial_call", True)
    outputs = list(output) if isinstance(output, (list, tuple)) else [output]
    inputs = list(inputs) if isinstance(inputs, (list, tuple)) else [inputs]
    component = outputs[0].component_id
    _live_components.add(component)
    if card:
        inputs.insert(0, Input(HIDDEN_CARDS, "value"))  # first, so that showing it again loads it

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args):
            *args, shown_digest = args
            if card:
                hidden, *args = args
                if card in (hidden or ()):
                    if any(o.component_property != "children" for o in outputs):
                        raise dash.exceptions.PreventUpdate  # a chart without a figure turns white
                    empty = None if len(outputs) == 1 else [None] * len(outputs)
                    content, digest = send_if_changed(empty, shown_digest)
                    return (*content, digest) if len(outputs) > 1 else (content, digest)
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
    )
    app.clientside_callback(
        _ADVANCE_CALM_TICK, Output(CALM_TICK, "data"), tab_tick("dashboard"), prevent_initial_call=True,
    )
    app.clientside_callback(
        _MARK_OPENED_TAB,
        [Output(_opened_id(tab), "data") for tab in _TABS_LOADED_ON_OPENING],
        Input("tabs", "active_tab"),
        prevent_initial_call=True,
    )
    app.clientside_callback(
        _UNMOUNT_HIDDEN_TABLES,
        Input("tabs", "active_tab"),
        prevent_initial_call=True,
    )
