"""The date filters of a page that stays open over midnight."""
import json
import os
import shutil
import subprocess

import dash
import pytest

from src.gui.tabs.predictions import table_callbacks as predictions
from src.gui.tabs.simulations import table_callbacks as simulations
from src.gui.utils.date_filter import _FOLLOW_TODAY


def _ends(loaded: str, steps: list[tuple[str, str | None]]) -> list[str | None]:
    """New end of the filter at each (local time, current end), or None if it stays."""
    script = f"""
    const window = {{performance: {{timeOrigin: new Date({json.dumps(loaded)}).getTime()}},
                     dash_clientside: {{no_update: null}}}};
    const follow = ({_FOLLOW_TODAY});
    console.log(JSON.stringify({json.dumps(steps)}.map(([now, end]) => {{
        Date.now = () => new Date(now).getTime();
        return follow(1, end, 'filter');
    }})));
    """
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30,
                            env={**os.environ, "TZ": "Europe/Berlin"})
    return json.loads(result.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_only_an_end_of_today_moves_on():
    loaded = "2027-01-01T22:00:00"
    # In Berlin, 00:30 is still the day before in UTC
    assert _ends(loaded, [("2027-01-01T23:59:00", "2027-01-01"), ("2027-01-02T00:30:00", "2027-01-01"),
                          ("2027-01-02T00:31:00", "2027-01-02"), ("2027-01-05T09:00:00", "2027-01-02")]) == [
        None, "2027-01-02", None, "2027-01-05"]
    # Opened for the first time on the next day
    assert _ends(loaded, [("2027-01-02T08:00:00", "2027-01-01")]) == ["2027-01-02"]
    # Picked on purpose, or no end at all
    assert _ends(loaded, [("2027-01-02T08:00:00", "2026-12-24"), ("2027-01-03T08:00:00", None)]) == [None, None]


@pytest.mark.parametrize("module, filter_id, tick", [
    (predictions, "pred-date-filter", "tick-predictions"), (simulations, "sim-date-filter", "tick-simulations")])
def test_the_filters_of_both_tables_follow(module, filter_id, tick):
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    module.register_table_callbacks(app)
    found = [callback for callback in app._callback_list if callback["output"] == f"{filter_id}.end_date"]
    assert len(found) == 1 and [i["id"] for i in found[0]["inputs"]] == [tick]
