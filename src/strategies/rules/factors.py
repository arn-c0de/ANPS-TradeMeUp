"""Factors: portfolios of the stocks at both ends of a ranking."""
from src.strategies.rules.base import SHORTEST_MONTH, rank_rule
from src.strategies.rules.trend import MONTH, YEAR, both_ends, month_end


@rank_rule("max_daily_return_lottery", hold=SHORTEST_MONTH)
def max_daily_return_lottery(closes):
    """Every month buys the tenth of the stocks with the smallest best day of the last month and shorts the other end."""
    best = closes.pct_change(fill_method=None).rolling(MONTH).max()
    return -both_ends(best.rank(axis=1, pct=True), 0.1, month_end(closes.index))


@rank_rule("long_term_reversal", hold=SHORTEST_MONTH)
def long_term_reversal(closes):
    """Every month buys the fifth of the stocks with the worst last three years and sells the best fifth short."""
    past = closes.pct_change(3 * YEAR, fill_method=None)
    return -both_ends(past.rank(axis=1, pct=True), 0.2, month_end(closes.index))


@rank_rule("betting_against_beta", hold=SHORTEST_MONTH)
def betting_against_beta(closes):
    """Every month buys the fifth of the stocks that move least with the others and sells the top fifth short.

    Both sides get the same amount, while the original borrows to level out the market risk.
    """
    returns = closes.pct_change(fill_method=None)
    beta = returns.rolling(YEAR).cov(returns.mean(axis=1))
    return -both_ends(beta.rank(axis=1, pct=True), 0.2, month_end(closes.index))
