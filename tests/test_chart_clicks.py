"""The charts tab reacts to real clicks only, and its bars have no hidden gaps."""
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.gui.tabs.charts import chart_data_manager, panel
from src.gui.tabs.charts.callbacks import core, scroll
from src.gui.tabs.charts.layout import PANEL_BUTTONS, create_layout
from src.gui.tabs.charts.price_figure import utc_offset

ASSETS = Path(__file__).resolve().parents[1] / "src/gui/assets"


def _node(script: str):
    code = """
    const anything = () => new Proxy(function () {}, {get: (_, key) => key === Symbol.toPrimitive ? () => '' : anything(),
        apply: () => anything(), construct: () => anything(), set: () => true});
    global.window = {dash_clientside: {no_update: 'same'}, addEventListener() {}, matchMedia: anything()};
    global.document = {addEventListener() {}, querySelectorAll: () => [], querySelector: () => null,
        getElementById: () => null, documentElement: {}, body: {}, readyState: 'loading', createElement: anything()};
    global.MutationObserver = global.ResizeObserver = class { observe() {} };
    global.localStorage = {getItem: () => null, setItem() {}, removeItem() {}};
    global.setInterval = () => 0;
    """
    result = subprocess.run(["node", "-e", code + script + "\nprocess.exit(0);"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_old_clicks_of_unchanged_charts_are_ignored():
    steps = [  # (clicks on A, clicks on B, the buttons that trigger) and the chart that should be selected
        (0, 1, "B", "B"), (1, 1, "A", "A"), (1, 2, "B", "B"),
        (1, None, "AB", "B"),  # B was drawn again: Dash sends the old click on A once more
        (2, None, "A", "A"), (2, 1, "B", "B"),  # B counts from the start
    ]
    answers = _node((ASSETS / "price_charts.js").read_text(encoding="utf-8") + f"""
    const id = name => JSON.stringify({{index: name, type: 'quad-panel'}}) + '.n_clicks';
    let store = {{active_tab: 'A', tabs: [{{id: 'A'}}, {{id: 'B'}}]}};
    const {{ charts }} = window.dash_clientside;
    charts.onTabsStored(store);
    console.log(JSON.stringify({json.dumps(steps)}.map(([a, b, triggers]) => {{
        const inputs = {{[id('A')]: a, [id('B')]: b}};
        window.dash_clientside.no_update = 'same';
        window.dash_clientside.callback_context = {{
            inputs, triggered: [...triggers].map(name => ({{prop_id: id(name), value: inputs[id(name)]}}))}};
        const next = charts.onTabClick([], store);
        if (next !== 'same') charts.onTabsStored(store = next);
        return store.active_tab;
    }})));""")
    assert answers == [step[3] for step in steps]


def test_every_panel_button_has_a_store():
    layout = str(create_layout())
    assert all(f"id='{store}'" in layout for store in PANEL_BUTTONS.values())
    shown = str(panel._header({"id": "t", "symbol": "X", "timeframe": "1mo"}, None, None, {}, {"stats"}))
    assert all(f"'type': '{button}'" in shown for button in PANEL_BUTTONS if button != "overlay-list-item")


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_only_dates_of_trades_end_today():
    script = """
    const listeners = [];
    document.addEventListener = (name, act) => name === 'click' && listeners.push(act);
    """ + (ASSETS / "date_fields.js").read_text(encoding="utf-8") + """
    console.log(JSON.stringify(['calendar-goto', 'portfolio-date', '{"index":"1","type":"portfolio-trade-date"}'].map(id => {
        const target = {id, matches: text => text.includes('type="date"'), showPicker() {}, closest: () => null};
        listeners.forEach(act => act({target}));
        return Boolean(target.max);
    })));"""
    assert _node(script) == [False, True, True]


# ----- Bars -----

def _minutes(day: str, start="09:30", count=390) -> pd.DataFrame:
    index = pd.date_range(f"{day} {start}", periods=count, freq="min", tz="America/New_York")
    return pd.DataFrame(1.0, index=index, columns=["Open", "High", "Low", "Close", "Volume"])


@pytest.fixture
def manager(monkeypatch):
    manager = chart_data_manager.ChartDataManager()
    monkeypatch.setattr(panel, "get_chart_data_manager", lambda: manager)
    monkeypatch.setattr(scroll, "get_chart_data_manager", lambda: manager)
    return manager


def test_bars_since_the_last_visit_are_loaded_as_well(monkeypatch, manager):
    monday, tuesday = _minutes("2026-12-28"), _minutes("2026-12-29", count=10)
    everything = pd.concat([monday, tuesday])
    monkeypatch.setattr(panel, "fetch_period", lambda *_: tuesday.copy())
    answer = {"bars": None}
    monkeypatch.setattr(chart_data_manager.market_data, "get_historical_data", lambda *_, **__: answer["bars"])
    manager.update_cached_data("X", "1d_1m", monday.iloc[:150])

    assert len(panel.load_bars("X", "1d_1m", True)[0]) == 10  # failed: no chart with a hole
    answer["bars"] = everything
    assert panel.load_bars("X", "1d_1m", True)[0].index.equals(everything.index)
    # Yahoo no longer has all of them: what is left, without a hole
    manager.update_cached_data("X", "1d_1m", monday.iloc[:150])
    answer["bars"] = everything.iloc[200:]
    assert panel.load_bars("X", "1d_1m", True)[0].index.equals(everything.index[200:])


def test_a_failed_download_is_not_the_end_of_the_history(monkeypatch, manager):
    import dash

    app = dash.Dash(__name__)
    found = {}
    monkeypatch.setattr(app, "callback", lambda *_, **__: lambda func: found.setdefault(func.__name__, func))
    monkeypatch.setattr(app, "clientside_callback", lambda *_, **__: None)
    scroll.register_scroll_callbacks(app)
    bars = _minutes("2026-12-29")
    monkeypatch.setattr(scroll, "fetch_period", lambda *_: bars.copy())
    answer, asked = {"bars": None}, []

    def history(*_, period, **__):
        asked.append(period)
        return answer["bars"]

    monkeypatch.setattr(chart_data_manager.market_data, "get_historical_data", history)
    tabs = {"tabs": [{"id": "t", "symbol": "X", "timeframe": "1d_1m"}]}
    assert found["load_older_bars"]({"tab": "t"}, None, tabs) is dash.no_update
    answer["bars"] = bars
    assert found["load_older_bars"]({"tab": "t"}, None, tabs)["tabs"]["t"]["complete"] is True
    assert set(asked) == {"7d"}  # Yahoo refuses more for bars of one minute


@pytest.mark.parametrize("day, now, running", [
    ("2026-12-23", "2026-12-23 15:00", True), ("2026-12-23", "2026-12-23 22:00", False),
    ("2026-12-24", "2026-12-24 17:00", True), ("2026-12-24", "2026-12-24 19:00", False),  # closes early
    ("2026-12-24", "2026-12-26 15:00", False), ("2026-12-24", "2026-12-28 13:00", False)])
def test_the_last_bar_grows_only_while_the_exchange_trades(day, now, running):
    index = pd.DatetimeIndex([day], tz="America/New_York")
    assert panel.is_running(index, "1mo", datetime.fromisoformat(now).replace(tzinfo=UTC)) is running


def test_a_finished_last_bar_counts():
    volumes = pd.DataFrame({"Volume": [100, 100, 100, 100, 400]})
    assert "2.5x" in str(panel.volume_fact(volumes, running=False)) and "1.0x" in str(panel.volume_fact(volumes))
    bars = _minutes("2026-12-28", count=2).index
    assert panel.is_running(bars, "1d_1m", bars[-1].to_pydatetime())
    assert not panel.is_running(bars, "1d_1m", (bars[-1] + pd.Timedelta("2min")).to_pydatetime())


def test_only_intraday_labels_depend_on_the_clock():
    new_york = _minutes("2026-12-28").index
    assert utc_offset(new_york, "1d_1m") == -5 * 3600
    assert utc_offset(new_york.tz_convert("Europe/Berlin"), "5d_5m") == 3600
    assert utc_offset(new_york, "1mo") is None


# ----- Saved levels -----

def test_levels_are_read_again_after_an_error(monkeypatch):
    found = {}
    app = SimpleNamespace(callback=lambda *_, **__: lambda func: found.setdefault(func.__name__, func),
                          clientside_callback=lambda *_, **__: None)
    core.register_charts_core(app)
    tabs, line = {"tabs": [{"id": "t", "symbol": "X"}]}, {"id": "1", "price": 5}
    answer = {"saved": None}
    monkeypatch.setattr(core, "load_overlays_from_db", lambda: answer["saved"])
    sync = found["sync_chart_overlays"]
    assert sync(tabs, None, {"tabs": {}}) is core.dash.no_update
    answer["saved"] = {"tabs": {"X": {"brackets": [line], "breaks": []}}}
    assert sync(tabs, None, {"tabs": {}})["tabs"]["t"]["brackets"] == [line]


# ----- Graph -----

def test_an_estimate_does_not_outlive_its_news(monkeypatch):
    from src.gui.tabs import graph

    found = {}
    app = SimpleNamespace(callback=lambda *_, **__: lambda func: found.setdefault(func.__name__, func),
                          clientside_callback=lambda *_, **__: None)
    graph.register_callbacks(app)
    links = [{"source": "A", "target": "B", "strength": 1.0, "kind": "relation", "type": "acquires"}]
    monkeypatch.setattr(graph, "load_graph", lambda *_: {"links": links, "nodes": []})
    monkeypatch.setattr(graph, "_shock_rows", lambda *_: "rows")
    bad, context = {"type": "graph-what-if", "sign": "bad"}, SimpleNamespace(outputs_list=[None, [1]])
    monkeypatch.setattr(graph, "ctx", context)

    def answer(trigger, clicks):
        context.triggered_id = trigger
        return found["simulate_shock"](clicks, {"id": "A"}, 7, [])

    assert answer(bad, [1])[0]["B"] < 0
    for trigger, clicks in (("graph-days", [1]), ("graph-events", [1]), ("graph-selected", [1]), (bad, [None])):
        assert answer(trigger, clicks) == (None, [None])
