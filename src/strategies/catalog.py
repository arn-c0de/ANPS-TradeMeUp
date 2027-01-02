"""Known trading strategies with instructions, from ``config/strategies/*.json``.

To add one, add an entry to a file there. To make it testable as well, write a rule with
the same id in ``src/strategies/rules/``.
"""
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.strategies.rules import RULES, Rule

FOLDER = Path(__file__).resolve().parents[2] / "config" / "strategies"

STYLES = {"scalping": "Scalping", "day": "Day trading", "swing": "Swing trading", "position": "Long term"}
DIRECTIONS = {"long": "Buy only", "short": "Short only", "both": "Buy or short", "neutral": "Buy and short at once"}
DIFFICULTIES = {"beginner": "Beginner", "intermediate": "Intermediate", "advanced": "Advanced"}
EVIDENCE = {"supported": "Supported", "mixed": "Mixed", "weak": "Weak", "none": "None"}
_MISSING = {"intraday": "minute prices", "options": "prices of options", "fundamentals": "company reports",
            "events": "past dates and figures of the events", "pairs": "the formation of pairs",
            "index_history": "historical index membership", "historical_estimates": "historical analyst estimates",
            "futures": "prices of futures", "short_interest": "past short interest", "order_book": "the order book",
            "portfolio": "a whole portfolio over years instead of single trades"}


@dataclass(frozen=True)
class Strategy:
    id: str
    name: str
    category: str
    style: str
    direction: str
    summary: str
    entry: str
    exit: str
    steps: tuple[str, ...]
    risks: tuple[str, ...]
    holding: str
    data_needed: str
    difficulty: str
    evidence: str
    evidence_note: str
    sources: tuple[dict[str, str], ...]
    aliases: tuple[str, ...] = ()

    @property
    def rule(self) -> Rule | None:
        return RULES.get(self.id)

    @property
    def test_note(self) -> str:
        """What the test does, or why there is none."""
        if self.rule:
            return self.rule.tested_as
        missing = _MISSING.get(self.data_needed)
        return f"Not tested: needs {missing}." if missing else "Not tested: no rule for it yet."


@lru_cache(maxsize=1)
def load_strategies() -> dict[str, Strategy]:
    """All strategies by id, grouped by category."""
    strategies = {}
    for path in sorted(FOLDER.glob("*.json")):
        content = json.loads(path.read_text(encoding="utf-8"))
        for entry in content["strategies"]:
            values = {key: tuple(value) if isinstance(value, list) else value for key, value in entry.items()}
            strategy = Strategy(category=content["category"], **values)
            if strategy.id in strategies:
                raise ValueError(f"{path.name}: {strategy.id} exists twice")
            strategies[strategy.id] = strategy
    return strategies


def testable() -> list[str]:
    return [name for name, strategy in load_strategies().items() if strategy.rule]
