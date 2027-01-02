import json

import pandas as pd
import pytest

from scripts.backtest import main
from src.services.market_hours import last_session_day
from src.services.price_archive import load_bars
from src.strategies.catalog import load_strategies
from src.strategies.portfolio_comparison import ETF_PAIRS, compare_etfs, year_bounds


def test_portfolio_command_compares_matching_closes(monkeypatch, capsys):
    start, end = year_bounds(2026)
    days = pd.DatetimeIndex([start - pd.Timedelta(days=1), start, "2026-03-02", end])
    bars = {
        "SPY": pd.DataFrame({"Close": [50, 100, 103, 105]}, index=days),
        "RSP": pd.DataFrame({"Close": [50, 100, 80, 110]}, index=days),
        "VONV": pd.DataFrame({"Close": [50, 100, 103, 110]}, index=days),
        "VFLO": pd.DataFrame({"Close": [50, 100, 110]}, index=days.delete(2)),
    }

    def archived_bars(symbols, period, *, until):
        assert symbols == {symbol for pair in ETF_PAIRS.values() for symbol in pair}
        assert period == "max" and until == end.date()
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
