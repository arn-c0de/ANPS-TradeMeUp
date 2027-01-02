"""Filters that can be reset, and a limit that is not replaced silently."""
import json

import dash
import pytest

from src.gui.tabs.predictions import create_layout as predictions_layout
from src.gui.tabs.predictions import table_callbacks as predictions
from src.gui.tabs.simulations import action_callbacks
from src.gui.tabs.simulations import create_layout as simulations_layout
from src.gui.tabs.simulations import table_callbacks as simulations


@pytest.mark.parametrize("module, layout, button", [
    (predictions, predictions_layout, "pred-reset-filters"), (simulations, simulations_layout, "sim-reset-filters")])
def test_reset_returns_to_what_the_layout_starts_with(module, layout, button):
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    module.register_table_callbacks(app)
    shown = {item.id: item for item in layout()._traverse() if isinstance(getattr(item, "id", None), str)}
    state = next(c for c in app._callback_list if c["output"] == f"{button}.disabled")
    script = next(s for s in app._inline_scripts if state["clientside_function"]["function_name"] in s)
    filters = [i["id"] for i in state["inputs"] if i["property"] == "value"]
    start = [getattr(shown[name], "value", None) for name in filters]
    assert f"const defaults = {json.dumps(start)}, days = 7;" in script
    # "My securities" puts the holdings into the filter of the predictions: they must not stay in the browser
    assert [name for name in filters if not getattr(shown[name], "persistence", None)] == (
        ["pred-entity-filter"] if module is predictions else [])


def test_a_limit_out_of_range_creates_nothing():
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    action_callbacks.register_create_callbacks(app)
    create = next(c["callback"].__wrapped__ for name, c in app.callback_map.items() if "create-sim-status" in name)
    message, sync = create(1, None, "last_n", None, None, "all", None)
    assert "1 to 500" in str(message) and sync is dash.no_update
