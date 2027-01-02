"""Button that puts the filters of a tab back to their defaults."""
import json

import dash_bootstrap_components as dbc
from dash import Input, Output

from src.gui.utils.icons import icon_text

# A date filter with "the last days" has no fixed default, so the browser works it out
_SETUP = """
    const defaults = DEFAULTS, days = DAYS;
    const day = back => {
        const now = new Date(), date = new Date(now.getFullYear(), now.getMonth(), now.getDate() - back);
        return [date.getFullYear(), date.getMonth() + 1, date.getDate()].map(n => String(n).padStart(2, '0')).join('-');
    };
    const wanted = [day(days), day(0), ...defaults];
"""
_RESET = "function(clicks) {" + _SETUP + """
    return clicks ? wanted : wanted.map(() => window.dash_clientside.no_update);
}"""
# An empty list of companies is the same as none
_UNCHANGED = "function(...values) {" + _SETUP + """
    const plain = value => Array.isArray(value) && !value.length ? null : value ?? null;
    return wanted.every((value, i) => (i < 2 ? (values[i] || '').slice(0, 10) : plain(values[i])) === value);
}"""


def reset_button(button_id: str) -> dbc.Button:
    """Button for the header of a card; it can be clicked only while a filter is set."""
    return dbc.Button(icon_text("x", "Reset filters"), id=button_id, color="secondary", size="sm",
                      outline=True, disabled=True, className="filter-reset", title="Put all filters back to their defaults")


def register_filter_reset(app, button_id: str, date_filter: str, days: int, defaults: dict) -> None:
    """Connect a ``reset_button()``.

    Args:
        date_filter: Id of the date range, which goes back to the last ``days`` days.
        defaults: Default value of every other filter by its id.
    """
    fields = [(date_filter, "start_date"), (date_filter, "end_date"), *((name, "value") for name in defaults)]

    def script(template: str) -> str:
        return template.replace("DEFAULTS", json.dumps(list(defaults.values()))).replace("DAYS", str(days))

    app.clientside_callback(
        script(_RESET),
        *(Output(name, prop, allow_duplicate=True) for name, prop in fields),
        Input(button_id, "n_clicks"),
        prevent_initial_call=True,
    )
    app.clientside_callback(
        script(_UNCHANGED),
        Output(button_id, "disabled"),
        *(Input(name, prop) for name, prop in fields),
    )
