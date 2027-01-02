"""Strategies: catalog, rules without look-ahead, statistics, comparison with news, and the pages."""
import json
from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from src.gui.tabs import strategies as tab
from src.gui.tabs import strategy_comparison as page
from src.services import backtest_jobs as jobs
from src.strategies import catalog, comparison, outlook, statistics
from src.strategies.rules import CALENDAR, RULES
from src.strategies.rules.base import PRICE, Rule


def _bars(seed: int, length: int = 700, start: str = "2023-01-02") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=length).as_unit("ns")
    night, day = rng.normal(0, 0.012, length), rng.normal(0, 0.016, length)
    close = 100 * np.exp(np.cumsum(night + day))
    open_ = close / np.exp(day)
    return pd.DataFrame({
        "Open": open_, "High": np.maximum(open_, close) * 1.005, "Low": np.minimum(open_, close) * 0.995,
        "Close": close, "Volume": rng.lognormal(10, 0.6, length)}, index=days)


@pytest.fixture(scope="module")
def stocks():
    return {f"S{number}": _bars(number) for number in range(12)}


def _shown(component) -> str:
    return json.dumps(component.to_plotly_json(), default=lambda part: part.to_plotly_json())


def test_catalog_is_complete():
    strategies = catalog.load_strategies()
    assert len(strategies) >= 110 and len(RULES) >= 54 and set(RULES) <= set(strategies)
    for strategy in strategies.values():
        assert strategy.style in catalog.STYLES and strategy.direction in catalog.DIRECTIONS
        assert strategy.evidence in catalog.EVIDENCE and strategy.difficulty in catalog.DIFFICULTIES
        assert len(strategy.steps) >= 3 and strategy.risks and strategy.evidence_note and strategy.test_note
        assert strategy.sources and all(source["url"].startswith("https://") for source in strategy.sources)


@pytest.mark.parametrize("name", [name for name, rule in RULES.items() if rule.kind != CALENDAR])
def test_rules_do_not_look_ahead(name, stocks):
    """What a rule says about a day must not change when later prices arrive."""
    rule, days = RULES[name], stocks["S0"].index
    full = rule.by_entry_day(stocks, days)
    for cut in (520, 611):
        known = rule.by_entry_day({symbol: bars.iloc[:cut] for symbol, bars in stocks.items()}, days[:cut])
        pd.testing.assert_frame_equal(full.iloc[:cut], known, check_freq=False)
    assert set(np.unique(full)) <= {-1.0, 0.0, 1.0}


@pytest.mark.parametrize("name", [name for name, rule in RULES.items() if rule.kind == CALENDAR])
def test_calendar_rules_ignore_prices(name, stocks):
    rule, days = RULES[name], stocks["S0"].index
    one, other = (rule.by_entry_day({"X": bars}, days) for bars in (stocks["S0"], stocks["S1"]))
    pd.testing.assert_frame_equal(one, other)
    assert one["X"].abs().sum() > 0


def test_witching_week_ends_on_the_expiry_day():
    from src.services.event_calendar import expiry_day

    bars = _bars(0)
    entries = RULES["triple_witching"].by_entry_day({"X": bars}, bars.index)["X"]
    sold = [bars.index[place + 5].date() for place in np.flatnonzero(entries)]
    assert sold and all(day == expiry_day(day.year, day.month) and day.month in (3, 6, 9, 12) for day in sold)


def test_a_position_lasts_as_long_as_the_rule_says():
    rule = Rule("x", PRICE, 3, lambda bars: bars["Close"], "x")
    entries = pd.DataFrame({"A": [0.0, 1, 0, 0, 0, -1, 0]})
    assert rule.positions(entries)["A"].to_list() == [0, 1, 1, 1, 0, -1, -1]


@pytest.mark.parametrize(("name", "last_days"), [
    ("bullish_engulfing", [(10, 10.2, 9.3, 9.5), (9.4, 10.3, 9.3, 10.2)]),
    ("hammer_reversal", [(9.5, 9.62, 8.5, 9.6), (9.6, 10, 9.5, 9.9)]),
    ("morning_star_reversal", [(10, 10.1, 8.9, 9), (8.8, 8.95, 8.6, 8.9), (9, 10, 8.9, 9.9)]),
    ("three_white_soldiers", [(8, 8.6, 7.9, 8.5), (8.3, 9, 8.2, 8.9), (8.7, 9.5, 8.6, 9.4)]),
    ("bullish_outside_day_reversal", [(9.5, 9.7, 9.3, 9.4), (9.4, 10, 9.2, 9.9)]),
])
def test_candlesticks_are_found_after_a_decline(name, last_days):
    days = [(20 - 0.8 * n, 20.1 - 0.8 * n, 19.1 - 0.8 * n, 19.2 - 0.8 * n) for n in range(12)]
    bars = pd.DataFrame(days + last_days, columns=["Open", "High", "Low", "Close"],
                        index=pd.bdate_range("2026-01-01", periods=12 + len(last_days)))
    found = RULES[name].signal(bars)
    assert found.iloc[-1] == 1 and found.iloc[:-1].sum() == 0
    rising = bars.assign(**{column: bars[column] + np.r_[np.arange(12.0), [12] * len(last_days)] * 2 for column in bars})
    assert RULES[name].signal(rising).iloc[-1] == 0  # the same candles without a decline


def test_double_bottom_is_found_at_the_breakout():
    parts = [(130, 100, 70), (100, 114, 15), (114, 101, 15), (101, 118, 15)]
    close = np.concatenate([np.linspace(*part, endpoint=False) for part in parts])
    bars = pd.DataFrame({"Open": close, "High": close + 0.2, "Low": close - 0.2, "Close": close,
                         "Volume": np.where(np.arange(len(close)) >= 110, 300.0, 100.0)},
                        index=pd.bdate_range("2026-01-01", periods=len(close)))
    found = RULES["double_bottom_reversal"].signal(bars)
    assert found.sum() == 1 and bars["Close"][found == 1].iloc[0] > 114


def test_trades_do_not_overlap_and_pay_costs():
    days = pd.bdate_range("2026-01-05", periods=6)
    signals = pd.DataFrame({"A": [1.0, 1, 0, -1, 0, 0]}, index=days)
    returns = pd.DataFrame({"A": [0.02, 9, 9, 0.01, 9, np.nan]}, index=days)
    trades = comparison._trades(signals, returns, np.full(6, 0.005), 2, 0.001)
    assert trades["day"].to_list() == [days[0], days[3]]
    assert trades["gross"].to_list() == pytest.approx([0.02, -0.01])
    assert trades["net"].to_list() == pytest.approx([0.014, -0.006])


def test_rules_cope_with_stocks_that_have_hardly_any_prices(stocks):
    days = stocks["S0"].index
    young = {"NONE": stocks["S0"].iloc[:0], "ONE": stocks["S1"].iloc[-1:], "FEW": stocks["S2"].iloc[-9:], "A": stocks["S3"]}
    for name, rule in RULES.items():
        assert list(rule.by_entry_day(young, days)) == list(young), name
    assert comparison.evaluate_alone(["parabolic_sar_flip"], young, _bars(99), 10, days[-1])["stocks"] == 2


def test_pure_chance_gets_no_verdict_and_more_tests_widen_the_range():
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2020-01-01", periods=600)
    trades = pd.DataFrame({"day": np.repeat(days, 3), "gross": 0.0, "net": rng.normal(0, 0.02, 1800)})
    one, many = (statistics.scorecard(trades, days, 5, tests) for tests in (1, 28))
    assert many["verdict"] == "no evidence of an edge"
    assert many["net_bps_high"] - many["net_bps_low"] > one["net_bps_high"] - one["net_bps_low"]
    better = trades.assign(net=trades["net"] + 0.01)
    assert statistics.scorecard(better, days, 5, 28)["verdict"] == "better than the market"
    assert statistics.scorecard(better.head(50), days, 5)["verdict"] == "too little data"


def _news(stocks, good) -> pd.DataFrame:
    """News trades that earn 2% where ``good`` agrees with them, and lose 1% elsewhere."""
    rng = np.random.default_rng(5)
    days = stocks["S0"].index[300:690]
    rows = []
    for day in days:
        for symbol in rng.choice(list(stocks), 4, replace=False):
            sign = rng.choice([-1, 1])
            net = (0.02 if good.at[day, symbol] == sign else -0.01) + rng.normal(0, 0.01)
            rows.append({"symbol": symbol, "day": day, "sign": sign, "gross": net, "net": net})
    return pd.DataFrame(rows)


def test_a_strategy_that_helps_the_news_is_found(stocks):
    names, days = ["time_series_momentum_12_month", "internal_bar_strength"], stocks["S0"].index
    rule = RULES[names[0]]
    trades = _news(stocks, rule.positions(rule.by_entry_day(stocks, days)))
    result = comparison.evaluate_with_news(names, trades, stocks, _bars(99), 1, 10)
    assert result["news"]["trades"] == len(trades) and result["companies"] == 12
    helpful = result["rows"][names[0]]
    assert helpful["verdict"] == "better" and helpful["together"]["net_bps"] > 150
    assert result["rows"][names[1]]["verdict"] != "better"
    assert comparison.VOTE in result["rows"]
    assert "12-Month" in page.conclusion(result)
    json.dumps(result)


def test_all_strategies_alone_on_random_prices(stocks):
    end = stocks["S0"].index[-20]
    result = comparison.evaluate_alone(list(RULES), stocks, _bars(99), 10, end)
    assert set(result["rows"]) == set(RULES) and result["to"] < f"{end:%Y-%m-%d}"
    assert not [name for name, card in result["rows"].items() if card["verdict"] == "better than the market"]
    shown = _shown(page.render_result({"horizon": "5d", "cost_bps": 10.0, "alone": result,
                                       "news": {"reason": "no news"}, "strategies": list(RULES)}))
    assert "no news" in shown and "Triple witching week" in shown


def test_filters_of_the_tab():
    styles = list(catalog.STYLES)
    everything = tab.filter_strategies(styles, None, None, None, "", False)
    assert len(everything) == len(catalog.load_strategies())
    assert [s.id for s in tab.filter_strategies(styles, None, None, None, "heiße hexen", False)] == ["triple_witching"]
    assert all(s.style == "day" for s in tab.filter_strategies(["day"], None, None, None, "", False))
    tested = tab.filter_strategies(styles, None, ["weak"], None, "", True)
    assert tested and all(s.rule and s.evidence == "weak" for s in tested)
    assert tab.filter_strategies([], None, None, None, "", False) == []


def test_card_shows_instructions_and_results():
    strategy = catalog.load_strategies()["triple_witching"]
    card = {"verdict": "too little data", "from": "1993-01-29", "net_bps": -10.3, "trades": 135}
    shown = _shown(tab.strategy_card(strategy, {"alone": card}))
    assert "What to do" in shown and "Too little data" in shown and "135 trades" in shown
    assert "minute prices" in _shown(tab.strategy_card(catalog.load_strategies()["vwap_band_reversion"], {}))


def test_arguments_of_the_job():
    assert jobs.build_arguments("strategies", horizon="5d", only=["triple_witching"]) == [
        "strategies", "--horizon=5d", "--only=triple_witching"]
    for wrong in ({"horizon": "9d"}, {"only": ["--set"]}):
        with pytest.raises(jobs.JobError):
            jobs.build_arguments("strategies", **wrong)


def test_signals_are_the_trades_of_the_next_session(stocks):
    """What is announced for a day is what the test over the years trades on it."""
    days = stocks["S0"].index
    cut = next(place for place in range(600, 690) if outlook.next_session(days[place].date()) == days[place + 1])
    signals = outlook.current_signals(stocks, days[cut].date())
    assert signals["trade_on"] == f"{days[cut + 1]:%Y-%m-%d}" and signals["stocks"] == 12
    for name, row in signals["rows"].items():
        traded = RULES[name].by_entry_day(stocks, days).loc[days[cut + 1]]
        assert row["buy"] == sorted(traded.index[traded > 0]) and row["short"] == sorted(traded.index[traded < 0]), name
    assert sum(len(row["buy"]) + len(row["short"]) for row in signals["rows"].values())
    assert outlook.current_signals({"OLD": stocks["S0"].iloc[:50]}, days[cut].date())["rows"] == {}


def test_windows_of_the_calendar_effects():
    found = outlook.windows(date(2027, 1, 1), date(2027, 12, 31))
    dates = {(w.strategy_id, w.buy.isoformat(), w.sell.isoformat()) for w in found}
    assert ("triple_witching", "2027-03-12", "2027-03-19") in dates
    assert ("turn_of_the_month", "2027-01-28", "2027-02-03") in dates
    # Six months are one position, and it began in the year before
    summer = [w for w in found if w.strategy_id == "sell_in_may"]
    assert len(summer) == 2 and summer[0].buy == date(2026, 10, 30) and summer[0].sell == date(2027, 4, 30)
    assert not outlook.TOO_FREQUENT & {w.strategy_id for w in found}
    assert outlook.next_windows(date(2027, 1, 2))["santa_claus_rally"].sell == date(2027, 1, 5)


def test_last_finished_session():
    from src.services.market_hours import EXCHANGES, last_session_day

    new_york = next(exchange for exchange in EXCHANGES if exchange.code == "NYC")
    for now, day in (("2027-01-02T12:00", "2026-12-31"), ("2027-01-05T16:00", "2027-01-04"),
                     ("2027-01-05T22:00", "2027-01-05"), ("2027-01-05T08:00", "2027-01-04")):
        assert last_session_day(new_york, datetime.fromisoformat(now).replace(tzinfo=UTC)).isoformat() == day


def test_archive_keeps_the_finished_session_and_asks_again_for_a_missing_one(tmp_path, monkeypatch):
    import os
    import time

    from src.services import price_archive

    bars, asked = _bars(1, 10), []
    days = bars.index

    class Market:
        def warm_up(self, *_args, **_options): ...

        def get_historical_data(self, symbol, period):
            asked.append(symbol)
            return bars

    monkeypatch.setattr(price_archive, "market_data", Market())

    def load(until):
        return price_archive.load_bars(["A"], "2y", tmp_path, until=until)["A"].index[-1]

    assert load(days[-2].date()) == days[-2] and load(days[-2].date()) == days[-2] and len(asked) == 1
    os.utime(tmp_path / "A.2y.csv", (time.time() - 7200,) * 2)
    assert load(days[-1].date()) == days[-1] and len(asked) == 2
    assert price_archive.load_bars(["B"], "2y", tmp_path)["B"].index[-1] == days[-2]


def test_cards_show_what_comes_next_and_can_be_sorted():
    strategies = catalog.load_strategies()
    signals = {"as_of": "2026-12-31", "trade_on": "2027-01-04", "stocks": 9, "rows": {
        "rsi_2_pullback": {"buy": ["AAPL"] * 20, "short": [], "held": 1}}}
    today = date(2027, 1, 2)
    rsi, witching = strategies["rsi_2_pullback"], strategies["triple_witching"]
    shown = _shown(tab.now_part(rsi, signals["rows"][rsi.id], None, signals, today))
    assert "Buy (20)" in shown and "and 5 more" in shown and "1 position from" in shown and "Mon, 04 Jan" in shown
    window = outlook.next_windows(today)["triple_witching"]
    assert "Next: the rule buys" in _shown(tab.now_part(witching, None, window, None, today))
    assert "Running since" in _shown(tab.now_part(witching, None, window, None, date(2027, 3, 16)))
    assert "out of date" in _shown(tab.signals_note(signals, date(2027, 1, 5)))
    both = [witching, rsi]
    assert tab.order_strategies(both, "signals", {}, signals["rows"])[0] is rsi
    assert tab.order_strategies(both, "test", {rsi.id: {"alone": {"net_bps_low": -3}}}, {})[0] is rsi


@pytest.mark.parametrize("length, block", [(1, 1), (7, 3), (20, 5), (130, 20), (131, 1)])
def test_block_sums_match_days_drawn_one_by_one(length, block):
    from src.strategies.statistics import ROUNDS, _resampled, _starts

    values = np.random.default_rng(1).normal(size=length)
    days = ((_starts(length, block)[:, :, None] + np.arange(block)) % length).reshape(ROUNDS, -1)[:, :length]
    assert _resampled(values, block) == pytest.approx(values[days].sum(axis=1))


def test_strategies_are_grouped_by_category():
    strategies = list(catalog.load_strategies().values())
    first = strategies[0]
    groups = tab.by_category(strategies, [s.id for s in strategies], {first.id: "running"}, False)
    assert len(groups) == len({s.category for s in strategies}) and not any(group.open for group in groups)
    assert sorted(card for group in groups for card in group.children[1:]) == sorted(s.id for s in strategies)
    assert _shown(groups[0]).count("1 running") == 1 and "running" not in _shown(groups[1])
    assert tab.by_category([first], ["card"], {}, True)[0].open and tab.number_of(1) == "1 strategy"
