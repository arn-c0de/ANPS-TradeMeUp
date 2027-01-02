"""A missing quote must not make the other holdings look too large."""

from dataclasses import replace
from datetime import date

import pytest

from src.gui.utils.key_figures import chance_of, share_figure
from src.services.market_hours import EXCHANGES, phases_of
from src.services.portfolio_advice import Limits, OrderRules, advise, sector_values
from src.services.portfolio_crisis import plan_sales
from tests.test_portfolio import holding


def _holdings(main_value):
    fund = replace(holding("MAIN", 80_000, "Funds", "ETF", cost=70_000), value=main_value)
    return [fund, *(holding(f"S{number}", 4_000, f"Sector {number}", cost=3_500) for number in range(5))]


@pytest.mark.parametrize("main_value", [80_000, None])
def test_no_sales_because_a_quote_is_missing(main_value):
    holdings = _holdings(main_value)
    result, _ = advise(holdings, {}, [], 0, Limits())
    assert {item.action for item in result} <= {"hold", "unknown"}
    assert plan_sales(holdings, {}, Limits(), OrderRules()).sales == []


def test_a_position_above_the_limit_is_still_found():
    holdings = [*_holdings(None), holding("BIG", 20_000, "Energy")]
    result, _ = advise(holdings, {}, [], 0, Limits())
    assert {item.holding.symbol: round(item.amount) for item in result if item.amount} == {"BIG": 9_000}


def test_the_plan_counts_holdings_without_a_price(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from src.services import portfolio_advice

    monkeypatch.setattr(portfolio_advice, "load_portfolio", lambda base: SimpleNamespace(
        holdings=_holdings(None), cash_value=lambda: 1_000.0, cash=[], transactions=[], fx=None))
    monkeypatch.setattr(portfolio_advice, "get_scoped_session", lambda: nullcontext())
    monkeypatch.setattr(portfolio_advice, "load_signals", lambda db: {})
    monkeypatch.setattr(portfolio_advice, "load_hit_rate", lambda db: (0, None))
    monkeypatch.setattr(portfolio_advice, "find_ideas", lambda *args: [])
    plan = portfolio_advice.make_plan("EUR", None, Limits(), OrderRules())
    assert plan.capital == 70_000 + 20_000 + 1_000
    assert not any(item.amount for item in plan.advice)


def test_estimates_stay_out_of_the_displayed_sectors():
    assert "Funds" not in sector_values(_holdings(None))
    assert sector_values(_holdings(None), estimate=True)["Funds"] == 70_000


def test_right_predictions_are_judged_against_chance():
    assert chance_of(100, 100) == 0.5 and chance_of(90, 0) == pytest.approx(1 / 3)
    assert share_figure(45, 100, chance_of(100, 40))[1] == "text-success"  # chance: 40%
    assert share_figure(45, 100, chance_of(100, 100))[1] == "text-danger"
    # 53% right, while 55% of the prices rose: always calling a rise was better
    assert share_figure(53, 100, chance_of(100, 100, 0.55))[1] == "text-danger"
    assert share_figure(53, 100, chance_of(100, 100, 0.40))[1] == "text-success"


def test_hong_kong_closes_at_noon_before_the_holidays():
    hong_kong = next(exchange for exchange in EXCHANGES if exchange.code == "HKG")
    assert phases_of(hong_kong, date(2026, 12, 24)) == [("open", "09:30", "12:00")]
    assert len(phases_of(hong_kong, date(2026, 12, 23))) == 3
