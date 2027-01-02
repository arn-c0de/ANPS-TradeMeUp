"""Simulations tab: key figures of everything that matches the filters."""
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from src.gui.components import metric_card
from src.gui.utils.key_figures import (
    NO_FIGURES,
    counted,
    figure_filter,
    return_figure,
    share_figure,
)
from src.gui.utils.price_format import percent_change
from src.models.trading_simulation import TradingSimulation

from .table import MAX_ROWS, filter_simulations

# As the table colors it
HIGH_RISK = 0.7


def simulation_totals():
    """Columns that sum up simulations.

    The stored returns are moves of the market. A sell earns what the price
    lost, and a hold earns nothing. A return of zero means "no price yet".
    """
    side = case((TradingSimulation.decision == "buy", 1), (TradingSimulation.decision == "sell", -1))
    actual = TradingSimulation.actual_return_pct
    result = case((func.abs(actual) > 0.001, actual * side))
    expected = TradingSimulation.expected_return_pct * side
    return (
        func.count().label("total"),
        func.count().filter(side == 1).label("buy"), func.count().filter(side == -1).label("sell"),
        func.count(result).label("results"), func.count().filter(result > 0).label("won"),
        func.avg(result).label("result"),
        # Of the same trades as the result next to it, or of all while none has one
        func.coalesce(func.avg(expected).filter(result.is_not(None)), func.avg(expected)).label("expected"),
        func.avg(TradingSimulation.risk_score).label("risk"),
        func.count().filter(TradingSimulation.risk_score > HIGH_RISK).label("risky"),
        func.avg(TradingSimulation.risk_reward_ratio).filter(side.is_not(None)).label("reward"),
    )


def load_simulation_figures(engine, **filters) -> dict:
    """Totals over all matching simulations, not only those the table shows."""
    with Session(engine) as db:
        return dict(db.execute(filter_simulations(
            select(*simulation_totals()).select_from(TradingSimulation), **filters)).one()._mapping)


def simulation_figures(data: dict) -> list:
    total = data["total"]
    if not total:
        return NO_FIGURES  # the table says why it is empty
    won, won_tone, won_note = share_figure(data["won"], data["results"])
    result, result_tone = return_figure(data["result"], data["results"])
    return [
        metric_card("flask-conical", "Simulations", f"{total:,}",
                    meta_left=f"Newest {MAX_ROWS} in the table" if total > MAX_ROWS else None),
        metric_card("trending-up", "Buy / sell", [
            figure_filter("simulations", "decision", "buy", f"{data['buy']:,}"), " / ",
            figure_filter("simulations", "decision", "sell", f"{data['sell']:,}"),
        ], meta_left=figure_filter("simulations", "decision", "hold", f"{total - data['buy'] - data['sell']:,} hold")),
        metric_card("trophy", "Trades in profit", won, won_tone, meta_left=won_note),
        metric_card("coins", "Average result", result, result_tone,
                    meta_left=f"{percent_change(data['expected'])[0]} expected",
                    meta_right=f"{counted(data['results'], 'trade')}, before costs"),
        metric_card("shield-check", "Average risk", "\u2014" if data["risk"] is None else f"{data['risk']:.2f}",
                    meta_left=f"{data['risky']:,} above {HIGH_RISK}",
                    meta_right=None if data["reward"] is None else f"Risk/reward 1:{data['reward']:.1f}"),
    ]
