"""Strategies alone, news alone, and both together.

Two questions, answered separately:

* ``evaluate_alone``: does a strategy earn more than the average of the same stocks, over years?
* ``evaluate_with_news``: are the trades from the news better where the strategy agrees?

Nothing is tuned: the rules have their usual parameters.
"""
import logging
from collections.abc import Collection

import numpy as np
import pandas as pd

from src.strategies.rules import CALENDAR, RULES, Rule
from src.strategies.statistics import BASIS_POINTS, difference, enough, per_day, scorecard

logger = logging.getLogger("backtest")

MARKET = "SPY"
# A calendar effect happens a few times a year and always trades the same fund
MIN_MARKET_TRADES = 30
MIN_STOCKS = 10  # for an average to compare with
VOTE = "all_together"


def _frame(bars: dict[str, pd.DataFrame], column: str, days: pd.DatetimeIndex) -> pd.DataFrame:
    return pd.DataFrame({symbol: frame[column] for symbol, frame in bars.items()}).reindex(days)


def _returns(rule: Rule, opens: pd.DataFrame, closes: pd.DataFrame) -> pd.DataFrame:
    """Return of a purchase on each day, held as the rule says."""
    if rule.kind != CALENDAR:
        return closes.shift(-(rule.hold - 1)) / opens - 1
    return (opens if rule.overnight else closes).shift(-rule.hold) / closes - 1


def _trades(signals: pd.DataFrame, returns: pd.DataFrame, average, hold: int, cost: float) -> pd.DataFrame:
    """Trades one after the other per stock: a position ends before the next begins."""
    values, results = signals.to_numpy(), returns.to_numpy()
    rows = []
    for column in range(values.shape[1]):
        free = 0
        for day in np.flatnonzero(values[:, column]):
            if day < free or np.isnan(results[day, column]) or np.isnan(average[day]):
                continue
            free = day + hold
            sign = values[day, column]
            gross = sign * results[day, column]
            rows.append((day, gross, gross - sign * average[day] - cost))
    trades = pd.DataFrame(rows, columns=["day", "gross", "net"])
    trades["day"] = signals.index[trades["day"].to_numpy(int)]
    return trades


def evaluate_alone(strategies: Collection[str], stocks: dict[str, pd.DataFrame], market: pd.DataFrame,
               cost_bps: float, end: pd.Timestamp) -> dict:
    """Every strategy by its own rules, against the average of the same stocks on the same days.

    Calendar effects concern the whole market. They trade its fund and are compared with
    the average of all days: whoever just holds the fund gets that, too.
    """
    cost = cost_bps / BASIS_POINTS
    # A company that went public after the end has no bars left
    stocks = {symbol: before for symbol, bars in stocks.items() if len(before := bars[bars.index < end])}
    market = market[market.index < end]
    days = market.index[market.index >= min((bars.index[0] for bars in stocks.values()),
                                            default=market.index[0])]
    opens, closes = (_frame(stocks, column, days) for column in ("Open", "Close"))
    fund = {MARKET: market}
    rows = {}
    for number, name in enumerate(strategies):
        logger.info("Testing %s alone, %d of %d", name, number + 1, len(strategies))
        rule = RULES[name]
        if rule.kind == CALENDAR:
            over = market.index
            returns = _returns(rule, _frame(fund, "Open", over), _frame(fund, "Close", over))
            average = np.full(len(over), float(np.nanmean(returns.to_numpy())))
            trades = _trades(rule.by_entry_day(fund, over), returns, average, rule.hold, cost)
            minimum = MIN_MARKET_TRADES
        else:
            over, returns = days, _returns(rule, opens, closes)
            average = returns.mean(axis=1).where(returns.count(axis=1) >= MIN_STOCKS).to_numpy()
            trades = _trades(rule.by_entry_day(stocks, over), returns, average, rule.hold, cost)
            minimum = 100
        rows[name] = {"hold": rule.hold, "market": rule.kind == CALENDAR, "from": f"{over[0]:%Y-%m-%d}",
                      **scorecard(trades, over, rule.hold, len(strategies), minimum)}
    return {"stocks": len(stocks), "from": f"{days[0]:%Y-%m-%d}", "to": f"{days[-1]:%Y-%m-%d}", "rows": rows}


def evaluate_with_news(strategies: Collection[str], trades: pd.DataFrame, stocks: dict[str, pd.DataFrame],
                   market: pd.DataFrame, sessions: int, cost_bps: float) -> dict:
    """News trades split by what each strategy holds at the time of the purchase.

    ``trades`` has the columns symbol, day, sign, gross and net (beyond the market, after
    costs). The strategy alone buys the same companies over the same days and sessions.
    """
    cost = cost_bps / BASIS_POINTS
    trades = trades[trades["symbol"].isin(stocks)].reset_index(drop=True)
    if trades.empty:
        return {"reason": "no prices for the companies in the news"}
    days = market.index
    inside = days[(days >= trades["day"].min()) & (days <= trades["day"].max())]
    closes, fund = _frame(stocks, "Close", days), market["Close"]
    returns = closes.shift(-sessions) / closes - 1
    average = (fund.shift(-sessions) / fund - 1).to_numpy()
    # A foreign exchange can trade on a holiday of New York: what was held the day before counts
    place = np.clip(days.searchsorted(trades["day"], side="right") - 1, 0, len(days) - 1)
    column = closes.columns.get_indexer(trades["symbol"])

    held = {}
    for number, name in enumerate(strategies):
        logger.info("Comparing %s with the news, %d of %d", name, number + 1, len(strategies))
        rule = RULES[name]
        held[name] = rule.positions(rule.by_entry_day(stocks, days))
    if len(held) > 1:
        held[VOTE] = np.sign(sum(held.values()))

    timeline = inside.union(pd.DatetimeIndex(trades["day"]))
    tests = len(held)
    rows = {}
    for name, positions in held.items():
        opinion = positions.to_numpy()[place, column]
        agree = trades[opinion == trades["sign"]]
        others = trades[opinion != trades["sign"]]
        alone = _trades(positions.mul(positions.index.isin(inside), axis=0), returns, average, sessions, cost)
        row = {"alone": scorecard(alone, timeline, sessions, tests),
               "together": scorecard(agree, timeline, sessions, tests),
               "against": int((opinion == -trades["sign"]).sum())}
        if len(agree) and len(others):
            center, low, high = (value * BASIS_POINTS for value in difference(
                per_day(agree, timeline), per_day(others, timeline), sessions, tests))
            row |= {"difference_bps": round(center, 1), "difference_low": round(low, 1),
                    "difference_high": round(high, 1)}
        if not (enough(agree, sessions) and enough(others, sessions)):
            row["verdict"] = "too little data"
        else:
            row["verdict"] = "better" if low > 0 else "worse" if high < 0 else "no clear difference"
        rows[name] = row
    return {"from": f"{trades['day'].min():%Y-%m-%d}", "to": f"{trades['day'].max():%Y-%m-%d}",
            "companies": int(trades["symbol"].nunique()), "news": scorecard(trades, timeline, sessions),
            "rows": rows}
