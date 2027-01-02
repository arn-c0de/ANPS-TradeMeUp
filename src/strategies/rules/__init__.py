"""Rules that can be tested with daily prices. A new module has to be imported here."""
from src.strategies.rules import (  # noqa: F401
    factors,
    indicators,
    patterns,
    reversion,
    seasonal,
    trend,
)
from src.strategies.rules.base import CALENDAR, OPEN, PRICE, RANK, RULES, Rule

__all__ = ["CALENDAR", "OPEN", "PRICE", "RANK", "RULES", "Rule"]
