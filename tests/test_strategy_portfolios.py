import json

import pandas as pd
import pytest

from scripts.backtest import main
from src.gui.tabs.strategy_comparison import create_layout, render_portfolio_comparison
from src.services import backtest_jobs, price_archive
from src.services.market_hours import last_session_day
from src.services.price_archive import load_bars
from src.strategies.catalog import load_strategies
from src.strategies.portfolio_comparison import ETF_PAIRS, compare_etfs, compare_years, year_bounds


def test_portfolio_command_compares_matching_closes(monkeypatch, capsys):
    start, end = year_bounds(2026)
    days = pd.DatetimeIndex([start - pd.Timedelta(days=1), start, "2026-03-02", end])
    bars = {
        "SPY": pd.DataFrame({"Close": [50, 100, 103, 105]}, index=days),
        "RSP": pd.DataFrame({"Close": [50, 100, 80, 110]}, index=days),
        "VONV": pd.DataFrame({"Close": [50, 100, 103, 110]}, index=days),
        "VFLO": pd.DataFrame({"Close": [50, 100, 110]}, index=days.delete(2)),
    }

    def archived_bars(symbols, period, *, until, required_close):
        assert symbols == {symbol for pair in ETF_PAIRS.values() for symbol in pair}
        assert period == "max" and until == required_close == end.date()
        return bars

    monkeypatch.setattr(f"{last_session_day.__module__}.last_session_day", lambda *_: end.date())
    monkeypatch.setattr(f"{load_bars.__module__}.load_bars", archived_bars)
    assert set(ETF_PAIRS) <= load_strategies().keys()
    assert main(["portfolios", "--year", "2026", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["from"] == "2025-12-31"
    assert result["to"] == "2026-12-31"
    rows = result["rows"]
    assert rows["sp500_equal_weight"]["excess_return"] == pytest.approx(0.05)
    assert rows["sp500_equal_weight"]["fund_max_drawdown"] == pytest.approx(-0.2)
    assert "VFLO" in rows["free_cash_flow_yield_growth"]["reason"]
    assert "reason" in rows["index_deletion_reversal"]


def test_portfolio_comparison_requires_both_year_end_closes():
    start, end = year_bounds(2026)
    days = pd.DatetimeIndex([start, end])
    bars = {"SPY": pd.DataFrame({"Close": [100]}, index=[end])}
    for symbol in ("RSP", "VFLO", "VONV"):
        bars[symbol] = pd.DataFrame({"Close": [100, 105]}, index=days)
    rows = compare_etfs(bars, 2026)["rows"]
    assert "SPY" in rows["sp500_equal_weight"]["reason"]
    assert rows["free_cash_flow_yield_growth"]["fund_return"] == pytest.approx(0.05)


def test_portfolio_range_keeps_individual_years_when_a_fund_started_late():
    start, boundary = year_bounds(2025)
    _, end = year_bounds(2026)
    days = pd.DatetimeIndex([start, boundary, end])
    bars = {
        "SPY": pd.DataFrame({"Close": [100, 100, 110]}, index=days),
        "RSP": pd.DataFrame({"Close": [100, 90, 121]}, index=days),
        "VONV": pd.DataFrame({"Close": [100, 105, 110]}, index=days),
        "VFLO": pd.DataFrame({"Close": [100, 120]}, index=days[1:]),
    }
    result = compare_years(bars, 2025, 2026)
    equal = result["rows"]["sp500_equal_weight"]
    assert equal["fund_annualized"] == pytest.approx(0.10)
    assert equal["fund_max_drawdown"] == pytest.approx(-0.10)
    assert equal["years_ahead"] == 1
    cash_flow = result["rows"]["free_cash_flow_yield_growth"]
    assert cash_flow["complete_years"] == [2026]
    assert "fund_annualized" not in cash_flow
    assert result["years"][1]["rows"]["free_cash_flow_yield_growth"]["fund_return"] == pytest.approx(0.20)

    def to_json(component):
        return json.dumps(component, default=lambda child: child.to_plotly_json())

    assert "portfolio-comparison-run" in to_json(create_layout())
    rendered = to_json(render_portfolio_comparison(result))
    assert "1 / 2" in rendered and "Incomplete adjusted close history for VFLO" in rendered


def test_background_portfolio_job_validates_years():
    assert backtest_jobs.build_arguments("portfolios", first_year=2025, last_year=2025) == [
        "portfolios", "--start-year=2025", "--year=2025",
    ]
    with pytest.raises(backtest_jobs.JobError):
        backtest_jobs.build_arguments("portfolios", first_year=True, last_year=2025)
    with pytest.raises(backtest_jobs.JobError):
        backtest_jobs.build_arguments("portfolios", first_year=2026, last_year=2025)


def test_required_year_end_close_refreshes_a_recent_cache(tmp_path, monkeypatch):
    days = pd.DatetimeIndex(["2026-12-30", "2026-12-31"])
    bars = pd.DataFrame(100.0, index=days, columns=price_archive.COLUMNS)
    path = tmp_path / "SPY.max.csv"
    bars.iloc[:1].to_csv(path, index_label="Date")

    class Market:
        result = None

        def warm_up(self, *_args, **_kwargs):
            pass

        def get_historical_data(self, *_args, **_kwargs):
            return self.result

    market = Market()
    monkeypatch.setattr(price_archive, "market_data", market)
    end = days[-1].date()
    earlier = price_archive.load_bars(["SPY"], "max", tmp_path, until=end, required_close=end)
    assert earlier["SPY"].index[-1] == days[0]
    market.result = bars
    refreshed = price_archive.load_bars(["SPY"], "max", tmp_path, until=end, required_close=end)
    assert refreshed["SPY"].index[-1] == days[-1]
