"""Signals from the price history must not look ahead, and their scoring must be honest."""
import numpy as np
import pandas as pd
import pytest

from src.ml import price_signals as ps
from src.ml.price_portfolio import net_window_returns, ranked_windows


def walk(seed, sessions=1000):
    steps = np.random.default_rng(seed).normal(0.0003, 0.02, sessions)
    return pd.Series(100 * np.exp(np.cumsum(steps)), index=pd.bdate_range("2020-01-01", periods=sessions))


def test_research_price_cache_reuses_csv_and_ignores_legacy_pickle(tmp_path, monkeypatch):
    from scripts import evaluate_price_signals as evaluation

    bars = pd.DataFrame(dict.fromkeys(evaluation.COLUMNS, 1.0), index=walk(1).index)
    (tmp_path / "ACME.pkl").write_bytes(b"legacy data that should never be loaded")
    monkeypatch.setattr(evaluation, "PRICE_CACHE", tmp_path)
    monkeypatch.setattr(evaluation.market_data, "warm_up", lambda *_, **_options: None)
    monkeypatch.setattr(evaluation.market_data, "get_historical_data", lambda *_, **_options: bars.copy())
    downloaded = evaluation.load_bars(["ACME"])["ACME"]

    def unexpected_download(*_, **_options):
        pytest.fail("The CSV price cache should be used")

    monkeypatch.setattr(evaluation.market_data, "warm_up", unexpected_download)
    cached = evaluation.load_bars(["ACME"])["ACME"]
    pd.testing.assert_frame_equal(cached, downloaded, check_names=False, check_freq=False)


def test_signals_do_not_change_when_later_prices_arrive():
    closes = walk(1)
    full, cut = ps.compute_signals(closes), ps.compute_signals(closes.iloc[:900])
    pd.testing.assert_frame_equal(full.iloc[:900], cut)


def test_a_fallen_stock_is_cheap_compared_with_its_past():
    closes = walk(2)
    closes.iloc[-20:] = closes.iloc[-3 * ps.YEAR:-20].max() / 2
    last = ps.compute_signals(closes).iloc[-1]
    assert last["high_3y"] == pytest.approx(0.5)
    assert last["zscore_3y"] < 0


def test_short_history_gives_no_signal_instead_of_a_wrong_one():
    last = ps.compute_signals(walk(3, 300)).iloc[-1]
    assert np.isnan(last["zscore_3y"]) and np.isnan(last["reversal_3y"])
    assert not np.isnan(last["high_1y"])


def test_return_starts_at_the_close_after_the_signal():
    closes = pd.Series([1.0, 2.0, 3.0, 6.0], index=pd.bdate_range("2026-01-01", periods=4))
    returns = ps.forward_returns(closes)["1d"]
    assert returns.iloc[0] == pytest.approx(0.5)
    assert returns.iloc[1] == pytest.approx(1.0)
    assert returns.iloc[2:].isna().all()


def test_noise_is_not_reported_as_skill_and_a_real_signal_is():
    panel = ps.build_panel({f"S{i}": walk(i) for i in range(30)})
    outcome = panel["return_5d"]
    noise = pd.Series(np.random.default_rng(0).normal(size=len(panel)), index=panel.index)
    assert abs(ps.quality(ps.rank_ic(noise, outcome), 5).t_value) < 3
    assert ps.quality(ps.rank_ic(outcome.fillna(0) + noise * 0.05, outcome), 5).t_value > 3


def test_rank_correlation_matches_spearman():
    days = pd.bdate_range("2026-01-01", periods=3)
    index = pd.MultiIndex.from_product([days, range(25)], names=["date", "symbol"])
    values = pd.DataFrame(np.random.default_rng(4).normal(size=(75, 2)), index=index).round(1)
    expected = [day[0].rank().corr(day[1].rank()) for _, day in values.groupby(level="date")]
    assert ps.rank_ic(values[0], values[1]).tolist() == pytest.approx(expected)


def test_winners_chosen_with_hindsight_give_no_skill_after_the_correction():
    """Stocks that differ only in their lasting trend: momentum finds the winners of the list."""
    closes = {f"S{i}": walk(i, 1500) * np.exp(np.linspace(0, i / 10, 1500)) for i in range(40)}
    panel = ps.build_panel(closes)
    momentum, outcome = panel["momentum_12_1"], panel["return_5d"]
    assert ps.quality(ps.rank_ic(momentum, outcome), 5).t_value > 3
    assert ps.quality(ps.rank_ic(momentum, ps.without_own_mean(outcome)), 5).t_value < 2


def test_the_stocks_of_a_day_are_those_traded_most_until_then():
    days = pd.bdate_range("2020-01-01", periods=600)
    fallen = pd.Series(np.where(np.arange(600) < 300, 10.0, 1.0), index=days)
    risen = pd.Series(np.where(np.arange(600) < 300, 1.0, 10.0), index=days)
    members = ps.most_traded({"FALLEN": fallen, "RISEN": risen}, 1)
    assert members["FALLEN"].iloc[300] and not members["RISEN"].iloc[300]
    assert members["RISEN"].iloc[-1] and not members["FALLEN"].iloc[-1]
    assert not members.iloc[0].any()


def test_overlapping_days_do_not_count_as_independent():
    days = pd.Series(np.random.default_rng(1).normal(0.02, 0.1, 400))
    assert ps.quality(days, 20).periods == 20
    assert ps.quality(days.iloc[:100], 20) is None


def test_model_is_scored_only_on_years_it_has_not_seen(monkeypatch):
    import xgboost

    panel = ps.build_panel({f"S{i}": walk(i) for i in range(25)})
    sizes = []

    class Model:
        def __init__(self, **_):
            pass

        def fit(self, X, y):
            self.last = X.index.get_level_values("date").max()

        def predict(self, X):
            first = X.index.get_level_values("date").min()
            days = panel.index.get_level_values("date").unique().sort_values()
            sizes.append(days.get_loc(first) - days.get_loc(self.last))
            return np.zeros(len(X))

    monkeypatch.setattr(xgboost, "XGBRegressor", Model)
    forecast = ps.walk_forward_scores(panel, list(ps.SIGNALS), "20d", min_train_years=1)
    # Entry one session later, exit 20 after that: known only before the test starts
    assert sizes and min(sizes) >= 22
    assert panel.loc[forecast.index, "return_20d"].isna().any()
    no_scores = ps.walk_forward_scores(panel, list(ps.SIGNALS), "20d", min_train_years=99)
    assert no_scores.empty and no_scores.index.names == ["date", "symbol"]


def test_walk_forward_excludes_labels_from_stocks_with_missing_bars(monkeypatch):
    import xgboost

    sparse = walk(1)
    sparse = sparse[~sparse.index.to_series().between("2020-12-01", "2021-01-08")]
    panel = ps.build_panel({"SPARSE": sparse, **{f"S{i}": walk(i + 2) for i in range(25)}})
    start = pd.Timestamp("2021-01-01")
    delayed = panel.xs("SPARSE", level="symbol").loc[:"2020-11-30", "exit_20d"]
    assert (delayed >= start).any()
    checked = []

    class Model:
        def __init__(self, **_):
            pass

        def fit(self, X, y):
            self.exits = panel.loc[X.index, "exit_20d"]
            expected = ps.daily_ranks(panel.loc[X.index, ["return_20d"]])["return_20d"]
            pd.testing.assert_series_equal(y, expected)

        def predict(self, X):
            first_year = X.index.get_level_values("date").min().year
            assert (self.exits < pd.Timestamp(first_year, 1, 1)).all()
            checked.append(first_year)
            return np.zeros(len(X))

    monkeypatch.setattr(xgboost, "XGBRegressor", Model)
    ps.walk_forward_scores(panel, list(ps.SIGNALS), "20d", min_train_years=1)
    assert 2021 in checked


def test_model_comparison_pairs_observations_and_reports_the_gain_gate(monkeypatch, capsys):
    from scripts import evaluate_price_signals as evaluation

    index = pd.MultiIndex.from_product(
        [pd.date_range("2020-01-01", periods=30), ["A", "B"]], names=["date", "symbol"],
    )
    panel = pd.DataFrame({"old": 1.0, "new": 2.0, "return_1d": 3.0}, index=index)
    panel.loc[index[0], "old"] = np.nan
    expected = panel.index[1:]
    paired = expected[1:]

    def scores(data, signals, horizon):
        assert data.index.equals(expected) and horizon == "1d"
        selected = expected if signals == ["old"] else paired
        return pd.Series(float(len(signals)), index=selected)

    def score_ic(values, _outcome):
        assert values.index.equals(paired)
        date_index = values.index.get_level_values("date").unique()
        return pd.Series(0.01 * values.iloc[0] + np.linspace(-0.02, 0.02, len(date_index)), index=date_index)

    monkeypatch.setattr(evaluation, "HORIZON_SESSIONS", {"1d": 1})
    monkeypatch.setattr(evaluation, "walk_forward_scores", scores)
    monkeypatch.setattr(evaluation, "rank_ic", score_ic)
    evaluation.show_models(panel, ("old",), ("new",))
    assert "passes IC checks before costs" in capsys.readouterr().out
    small_gain = pd.Series(np.linspace(0.001, 0.004, 30))
    assert "below +0.005 IC gate" in evaluation.describe(small_gain, small_gain, 1, model_gain=True)


@pytest.mark.parametrize(("horizon", "hold"), [("1d", 1), ("5d", 5)])
def test_portfolio_costs_charge_position_changes_and_skip_unpriced_selections(horizon, hold):
    days = pd.bdate_range("2026-01-05", periods=4 * hold + 2)
    starts = days[:4 * hold:hold]
    symbols = [f"S{i:02d}" for i in range(20)]
    index = pd.MultiIndex.from_product([starts, symbols], names=["date", "symbol"])
    panel = pd.DataFrame({
        f"return_{horizon}": 0.1,
        "entry_date": days[1:4 * hold + 1:hold].repeat(len(symbols)),
        f"exit_{horizon}": days[hold + 1::hold].repeat(len(symbols)),
    }, index=index)
    scores = pd.DataFrame({
        "before": np.tile(np.arange(20), 4),
        "with new signals": np.concatenate([np.arange(20), np.arange(20)[::-1], np.arange(20), np.arange(20)]),
    }, index=index)
    panel.loc[(starts[0], "S00"), f"return_{horizon}"] = np.nan  # unselected
    panel.loc[(starts[2], "S19"), f"exit_{horizon}"] = days[-1]  # selected but late

    windows, planned = ranked_windows(scores, panel, days, horizon)
    assert planned == 4 and windows.index.tolist() == [starts[0], starts[1], starts[3]]
    np.testing.assert_allclose(windows["gross"], 0.1)
    np.testing.assert_allclose(windows["turnover"], [[1, 1], [0, 2], [1, 1]], atol=1e-12)
    assert windows["liquidation"]["close"].tolist() == [False, True, True]
    net = net_window_returns(windows, 20)
    assert net.loc[starts[0], "before"] == pytest.approx((1 - 0.001) * 1.1 - 1)
    assert net.loc[starts[1], "with new signals"] == pytest.approx((1 - 0.002) * 1.1 * (1 - 0.001) - 1)
    assert net.loc[starts[3], "before"] == pytest.approx((1 - 0.001)**2 * 1.1 - 1)


def test_tied_portfolio_scores_share_the_available_slots():
    days = pd.bdate_range("2026-01-05", periods=3)
    index = pd.MultiIndex.from_product([days[:1], range(20)], names=["date", "symbol"])
    panel = pd.DataFrame({"entry_date": days[1], "exit_1d": days[2],
                          "return_1d": [0.20, *([0.04] * 4), *([0.0] * 15)]}, index=index)
    scores = pd.DataFrame({"rank": [2, *([1] * 4), *([0] * 15)]}, index=index)
    windows, _ = ranked_windows(scores, panel, days, "1d")
    assert windows["gross"]["rank"].iloc[0] == pytest.approx((0.20 + 3 * 0.04) / 4)


def test_equal_weight_benchmark_prices_all_candidates_without_changing_model_comparison(capsys):
    from scripts import evaluate_price_signals as evaluation

    days = pd.bdate_range("2026-01-05", periods=3)
    index = pd.MultiIndex.from_product([days[:1], range(20)], names=["date", "symbol"])
    panel = pd.DataFrame({"entry_date": days[1], "exit_1d": days[2],
                          "return_1d": [0.20] * 4 + [0.0] * 16}, index=index)
    paired = pd.DataFrame({"before": np.arange(20)[::-1], "with new signals": np.arange(20)}, index=index)

    evaluation.show_portfolio_costs(paired, panel, days, "1d")
    output = capsys.readouterr().out
    assert "Equal-weight comparison  ·  1/1" in output
    assert "equal-weight  +389.6" in output
    assert "vs equal weight +1598.4" in output

    panel.loc[(days[0], 10), "return_1d"] = np.nan  # held only by the benchmark
    evaluation.show_portfolio_costs(paired, panel, days, "1d")
    output = capsys.readouterr().out
    assert "Portfolio costs  ·  1/1" in output
    assert "Equal-weight comparison  ·  0/1" in output


def test_download_stops_when_yahoo_refuses_and_keeps_what_it_has(monkeypatch, tmp_path):
    from scripts import evaluate_price_signals as script

    asked = []
    bars = pd.DataFrame(dict.fromkeys(script.COLUMNS, 1.0),
                        index=pd.bdate_range("2024-01-01", periods=300, tz="America/New_York"))

    def history(symbol, period):
        asked.append(symbol)
        return bars.copy() if len(asked) <= 120 else None

    monkeypatch.setattr(script, "PRICE_CACHE", tmp_path)
    monkeypatch.setattr(script.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(script.market_data, "get_historical_data", history)
    symbols = [f"S{i}" for i in range(500)]
    assert len(script.load_bars(symbols)) == 120
    assert len(asked) == 200

    asked.clear()
    monkeypatch.setattr(script, "DOWNLOAD_PAUSE", 0)
    script.load_bars(symbols[:130])
    assert asked == symbols[120:130]


def test_young_listings_are_left_out_but_not_requested_again(monkeypatch, tmp_path):
    from scripts import evaluate_price_signals as script

    asked = []
    bars = pd.DataFrame(dict.fromkeys(script.COLUMNS, 1.0),
                        index=pd.bdate_range("2026-10-01", periods=50, tz="America/New_York"))
    monkeypatch.setattr(script, "PRICE_CACHE", tmp_path)
    monkeypatch.setattr(script.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(script.market_data, "get_historical_data",
                        lambda symbol, period: asked.append(symbol) or bars.copy())
    assert script.load_bars(["NEW"]) == {} and script.load_bars(["NEW"]) == {}
    assert asked == ["NEW"]
