"""Live charts: figures, saved position, settings and loading of older bars."""
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from src.gui.tabs.charts import panel
from src.gui.tabs.charts.callbacks.export import bars_csv
from src.gui.tabs.charts.callbacks.render import panel_key, view_mode, visible_tabs
from src.gui.tabs.charts.callbacks.tab_management import open_chart
from src.gui.tabs.charts.callbacks.toolbar import setting_button_state
from src.gui.tabs.charts.chart_options import (
    CHART_TOGGLES,
    apply_setting,
    shown_toggles,
    view_with_level,
)
from src.gui.tabs.charts.earnings import earnings_marks
from src.gui.tabs.charts.indicators import macd, moving_average, rsi, session_vwap
from src.gui.tabs.charts.overlay_utils import round_price
from src.gui.tabs.charts.predictions import prediction_markers
from src.gui.tabs.charts.price_figure import (
    bar_labels,
    build_compare_figure,
    build_price_figure,
    fit_range,
    home_range,
    resolve_view,
)
from src.services.market_data import MarketDataProvider


def _bars(count=60, freq="B", start="2026-09-01", tz="America/New_York"):
    index = pd.date_range(start, periods=count, freq=freq, tz=tz)
    close = 100 + np.sin(np.arange(count) / 5) * 10
    return pd.DataFrame(
        {"Open": close - 0.5, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1000.0}, index=index,
    )


def _figure(df, kind="candlestick", shown=frozenset(CHART_TOGGLES) - {"log"}, timeframe="3mo", **options):
    return build_price_figure(df, timeframe=timeframe, kind=kind, shown=set(shown), period_bars=len(df), **options)


@pytest.mark.parametrize("kind", ["candlestick", "line"])
@pytest.mark.parametrize("shown", [set(), {"volume"}, {"rsi"}, set(CHART_TOGGLES) - {"log"}, set(CHART_TOGGLES)])
@pytest.mark.parametrize("timeframe", ["3mo", "1d_1m"])
def test_every_combination_of_settings_can_be_drawn(kind, shown, timeframe):
    df = _bars(freq="min" if timeframe == "1d_1m" else "B")
    fig = _figure(df, kind, shown, timeframe)
    axes = {trace.yaxis or "y" for trace in fig.data}
    assert len(axes) == 1 + len(shown & {"volume", "rsi", "macd"})
    low, high = fig.layout.yaxis.range
    if "log" in shown:
        low, high = 10 ** low, 10 ** high
    assert low < df["Low"].min() and high > df["High"].max()


def test_saved_position_survives_older_and_newer_bars():
    labels = bar_labels(_bars(60).index, "3mo")
    view = {"timeframe": "3mo", "bar": labels[10], "offset": -0.25, "span": 20, "follow": False, "right_gap": -30}
    assert resolve_view(view, "3mo", labels, [0, 1]) == [9.75, 29.75]
    older = [f"older {number}" for number in range(43)]
    assert resolve_view(view, "3mo", older + labels, [0, 1]) == [52.75, 72.75]
    following = {**view, "follow": True, "right_gap": 0.5}
    assert resolve_view(following, "3mo", [*labels, "new"], [0, 1]) == [40.5, 60.5]


@pytest.mark.parametrize("view", [
    None, {}, {"xaxis_range": [1, 5]}, {"timeframe": "1y", "bar": "x", "offset": 0, "span": 5},
    {"timeframe": "3mo", "bar": "gone", "offset": 0, "span": 5}, {"timeframe": "3mo", "span": "nan"},
    {"timeframe": "3mo", "level": 120.0},
])
def test_unusable_position_falls_back_to_the_timeframe(view):
    assert resolve_view(view, "3mo", ["a", "b"], [-0.5, 2]) == [-0.5, 2]


def test_price_axis_includes_a_selected_level():
    df = _bars()
    fig = _figure(df, view={"timeframe": "3mo", "level": 150.0})
    assert fig.layout.yaxis.range[1] > 150
    assert _figure(df, view={"timeframe": "1y", "level": 150.0}).layout.yaxis.range[1] < 150


def test_home_range_shows_only_the_timeframe():
    assert home_range(100, 20)[0] == 79.5
    assert home_range(100, 20)[1] >= 100


def test_indicators():
    close = pd.Series(np.arange(1.0, 41.0))
    assert moving_average(close, 20).iloc[19] == 10.5
    assert rsi(close).iloc[-1] == 100
    assert rsi(pd.Series([5.0] * 30)).iloc[-1] == 50
    assert rsi(close).iloc[:14].isna().all()
    days = pd.concat([_bars(3, "min", "2026-09-01 10:00"), _bars(3, "min", "2026-09-02 10:00")])
    vwap = session_vwap(days)
    first = days.iloc[3]
    assert vwap.iloc[3] == pytest.approx((first["High"] + first["Low"] + first["Close"]) / 3)


def test_macd_is_the_distance_of_two_averages():
    close = pd.Series(np.arange(1.0, 101.0))
    distance, signal = macd(close)
    assert distance.iloc[:25].isna().all() and signal.iloc[:33].isna().all()
    assert distance.iloc[-1] == pytest.approx(7, abs=0.1)  # lags of 5.5 and 12.5 bars
    assert signal.iloc[-1] == pytest.approx(distance.iloc[-1], abs=0.1)


def test_logarithmic_axis_places_price_and_ignores_impossible_values():
    df = _bars()
    fig = _figure(df, shown={"log"})
    assert fig.layout.annotations[0].y == pytest.approx(np.log10(df["Close"].iloc[-1]))
    assert fit_range([pd.Series([-5.0, 10, 100])], [0, 2], log=True) == pytest.approx([0.94, 2.06])


def test_earnings_are_marked_on_their_day_and_keep_the_price_label_first():
    df = _bars(20)
    times = pd.DatetimeIndex(["2025-01-30 21:00", "2026-09-03 20:00", "2026-09-08 20:00"], tz="UTC")
    reports = pd.DataFrame({"estimate": [1.0, 2.0, 2.0], "reported": [1.0, 2.5, 1.0]}, index=times)
    marks = earnings_marks(reports, df.index, False)
    assert [(df.index[mark["position"]].day, mark["beat"]) for mark in marks] == [(3, True), (8, False)]
    assert "+25.0%" in marks[0]["text"]
    assert earnings_marks(None, df.index, False) == []
    annotations = _figure(df, earnings=marks).layout.annotations
    assert [note.text for note in annotations[1:]] == ["<b>E</b>"] * 2


def test_day_change_refers_to_the_previous_close(monkeypatch):
    bars = _bars(5)
    monkeypatch.setattr(panel.market_data, "get_live_price", lambda _: {"previous_close": 90.0})
    assert panel.change_base("X", "1d_1m", bars)[0] == 90
    assert panel.change_base("X", "1mo", bars)[0] == bars["Close"].iloc[0]
    monkeypatch.setattr(panel.market_data, "get_live_price", lambda _: None)
    assert panel.change_base("X", "1d_1m", bars)[0] == bars["Close"].iloc[0]


def test_csv_contains_the_bars_of_the_chart(monkeypatch):
    monkeypatch.setattr(panel, "fetch_period", lambda *_: _bars(5).assign(Dividends=0))
    content, name = bars_csv({"id": "a", "symbol": "X", "timeframe": "3mo"}, None)
    lines = content.splitlines()
    assert (name, lines[0], len(lines)) == ("X_3mo.csv", "Time,Open,High,Low,Close,Volume", 6)
    assert lines[1].startswith("2026-09-01 00:00:00-04:00,")


def test_lines_below_one_dollar_keep_their_precision():
    assert [round_price(value) for value in (0.12345, 12.345678)] == [0.1235, 12.35]


def test_predictions_are_grouped_on_the_bar_they_were_made():
    index = pd.date_range("2026-09-01", periods=10, freq="B", tz="America/New_York")
    saturday = pd.Timestamp("2026-09-05 12:00", tz="UTC")
    row = {"time": saturday, "direction": "up", "horizon": "5d", "confidence": 0.7, "correct": None, "id": "first"}
    markers = prediction_markers([row] * 8 + [{**row, "direction": "down", "correct": True}], index, inside_bars=False)
    assert {marker["direction"] for marker in markers} == {"up", "down"}
    assert {index[marker["position"]].day for marker in markers} == {7}
    assert "and 2 more" in markers[0]["text"]
    assert markers[0]["id"] == "first"


def test_manual_refresh_downloads_again(monkeypatch):
    provider = MarketDataProvider()
    downloads = []
    monkeypatch.setattr(provider, "_fetch_history", lambda *key: downloads.append(key) or _bars(5))
    for _ in range(2):
        provider.get_historical_data("AAPL")
        provider.get_historical_data("MSFT")
    assert len(downloads) == 2
    provider.forget_symbol("AAPL")
    provider.get_historical_data("AAPL")
    provider.get_historical_data("MSFT")
    assert [key[0] for key in downloads] == ["AAPL", "MSFT", "AAPL"]


def test_compare_starts_at_zero_for_every_symbol():
    shorter = _bars(50, start="2026-09-08", tz="Europe/Berlin") * 3
    fig = build_compare_figure({"AAPL": _bars(60), "SAP.DE": shorter}, timeframe="3mo")
    assert [trace.name for trace in fig.data] == ["AAPL", "SAP.DE"]
    assert all(pd.Series(trace.y).dropna().iloc[0] == 0 for trace in fig.data)
    assert all("." not in trace.uid for trace in fig.data)


def test_settings_change_one_chart():
    tab = {"id": "a", "symbol": "AAPL", "timeframe": "1mo", "show_volume": True}
    assert "volume" not in shown_toggles(apply_setting(tab, "toggle", "volume"))
    assert apply_setting(tab, "timeframe", "unknown") == tab
    assert setting_button_state({**tab, "show_vwap": True}, {"key": "toggle", "value": "vwap"}) == (False, True)
    assert setting_button_state(tab, {"key": "timeframe", "value": "1mo"}) == (True, False)


def test_active_chart_is_always_visible():
    tabs = {"tabs": [{"id": str(number)} for number in range(6)], "active_tab": "5"}
    assert [tab["id"] for tab in visible_tabs(tabs, {"mode": "split-h"})] == ["0", "5"]
    assert [tab["id"] for tab in visible_tabs(tabs, {"mode": "quad"})] == ["0", "1", "2", "5"]
    assert visible_tabs({**tabs, "active_tab": "0"}, None) == [{"id": "0"}]
    assert view_mode({"enabled": True, "selected_tabs": []}) == "quad"


def test_chart_is_only_redrawn_when_its_content_changes():
    tab, line = {"id": "a", "symbol": "AAPL"}, {"id": "x", "price": 5}
    key = panel_key(tab, None, None, ["AAPL"])
    # Without lines, and with other symbols that only matter for a comparison
    assert key == panel_key(tab, {"brackets": [], "breaks": [], "chart": "AAPL"}, None, ["AAPL", "MSFT"])
    assert key != panel_key({**tab, "show_ma": True}, None, None, ["AAPL"])
    assert key != panel_key(tab, {"brackets": [line]}, None, ["AAPL"])
    assert key != panel_key(tab, None, {"data_points": 9}, ["AAPL"])
    compared = {**tab, "chart_type": "compare"}
    assert panel_key(compared, None, None, ["AAPL"]) != panel_key(compared, None, None, ["AAPL", "MSFT"])


def test_extended_chart_keeps_older_bars_and_gets_new_values(monkeypatch):
    bars = _bars(60)
    manager = panel.get_chart_data_manager()
    manager.update_cached_data("TESTX", "1mo", bars.iloc[:59])
    recent = bars.iloc[40:] + 1
    monkeypatch.setattr(panel, "fetch_period", lambda *_: recent)
    merged, period, _ = panel.load_bars("TESTX", "1mo", True)
    assert (len(merged), period) == (60, 20)
    assert merged["Close"].iloc[-1] == recent["Close"].iloc[-1]
    assert len(panel.load_bars("TESTX", "1mo", False)[0]) == 20


def test_failing_symbol_does_not_break_the_page(monkeypatch):
    monkeypatch.setattr(panel, "load_bars", lambda *_: 1 / 0)
    result = panel.chart_panel({"id": "a", "symbol": "X"}, overlays=None, view=None, loaded=None,
                               symbols=["X"], selectable=False, active=True)
    assert "could not be drawn" in str(result)


def test_volatility_of_a_new_prediction_is_not_nan():
    from src.gui.helpers.prediction_details_popup import format_volatility

    assert [format_volatility(value) for value in (None, float("nan"), 0, 1.26)] == ["-", "-", "0.0%", "1.3%"]


def test_weekly_bars_combine_days_and_keep_predictions_in_their_week():
    from src.gui.tabs.charts.price_figure import weekly_bars

    days = pd.DataFrame({
        "Open": range(1, 9), "High": range(11, 19), "Low": range(8), "Close": range(2, 10), "Volume": [1] * 8,
    }, index=pd.bdate_range("2026-12-02", periods=8, tz="America/New_York"))  # a Wednesday
    weeks = weekly_bars(days)
    assert list(weeks.index.strftime("%d %b")) == ["30 Nov", "07 Dec"]
    assert list(weeks.iloc[0]) == [1, 13, 0, 4, 3]
    assert list(weeks.iloc[1]) == [4, 18, 3, 9, 5]
    friday = {"time": pd.Timestamp("2026-12-04 20:00", tz="UTC"), "horizon": "5d", "direction": "up",
              "confidence": 0.7, "correct": None, "id": "x"}
    assert prediction_markers([friday], weeks.index, True)[0]["position"] == 0


def test_failed_refresh_keeps_the_last_bars_and_marks_them(monkeypatch):
    from src.gui.tabs.charts import panel

    monkeypatch.setattr(panel, "_last_bars", {})
    answers = [_bars(5), None, _bars(6)]
    monkeypatch.setattr(panel, "_download_period", lambda *_: answers.pop(0))
    results = [panel.load_bars("AAPL", "1mo", False) for _ in range(3)]
    assert [len(bars) for bars, _, _ in results] == [5, 5, 6]
    assert [bool(outdated) for _, _, outdated in results] == [False, True, False]


def test_share_classes_use_the_spelling_of_yahoo():
    from src.services.market_data import yahoo_symbol

    assert [yahoo_symbol(symbol) for symbol in ("BRK.B", "SAP.DE", "VOD.L", "AAPL")] == ["BRK-B", "SAP.DE", "VOD.L", "AAPL"]


def test_line_from_the_list_opens_its_chart():
    tabs = {"tabs": [{"id": "a", "symbol": "AAPL"}, {"id": "b", "symbol": "AAPL"}], "active_tab": "a"}
    assert open_chart(tabs, "b", "AAPL", "1mo")[0]["active_tab"] == "b"
    updated, tab = open_chart(tabs, "MSFT_1y", "MSFT", "1y")
    assert (tab["symbol"], tab["timeframe"], updated["active_tab"]) == ("MSFT", "1y", tab["id"])
    assert len(tabs["tabs"]) == 2


def test_level_keeps_the_position_of_the_same_timeframe():
    views = {"tabs": {"a": {"timeframe": "1y", "bar": "x", "span": 5}}}
    assert view_with_level(views, {"id": "a", "timeframe": "1y"}, 9.0)["tabs"]["a"] == {**views["tabs"]["a"], "level": 9.0}
    assert view_with_level(views, {"id": "a", "timeframe": "5y"}, 9.0)["tabs"]["a"] == {"timeframe": "5y", "level": 9.0}


def test_price_axis_includes_prediction_markers():
    df = _bars()
    marker = {"position": int(df["Low"].argmin()), "direction": "up", "id": "x", "text": ""}
    fig = _figure(df, shown={"predictions"}, predictions=[marker])
    y = next(trace.y[0] for trace in fig.data if trace.name == "Predicted up")
    assert fig.layout.yaxis.range[0] < y < df["Low"].min()


def test_forgotten_quote_is_loaded_again_and_stays_as_fallback(monkeypatch):
    provider = MarketDataProvider()
    answers = [{"price": 1.0, "timestamp": datetime.now()}, None]
    monkeypatch.setattr(provider, "_fetch_live_price", lambda _: answers.pop(0))
    assert provider.get_live_price("X")["price"] == provider.get_live_price("X")["price"] == 1
    provider.forget_quote("X")
    assert provider.get_live_price("X")["price"] == 1
    assert not answers
