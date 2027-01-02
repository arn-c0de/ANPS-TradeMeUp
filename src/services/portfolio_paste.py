"""Reading a list of positions copied from a broker, without sending it anywhere."""
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from src.services.portfolio_csv import decimal_mark, is_ambiguous, parse_number
from src.services.portfolio_ledger import SMALLEST_UNIT, PortfolioInputError
from src.utils.company_names import plain_name

MAX_LINES = 200
# A name followed by two numbers; the name may contain numbers itself
_LINE = re.compile(
    r"(?P<name>.*?\S)[\s,;:]+(?P<first>[+\-\u2212]?\d[\d.,]*)\s*(?:x|stk\.?|st\u00fcck|%)?[\s;]+"
    r"(?P<second>\d[\d.,]*)\s*(?:\u20ac|\$|eur|usd)?", re.IGNORECASE)

# "Acme 2 1 234,56": two at 1,234.56, or one "Acme 2" at 234.56
_SPACED = re.compile(r"\s\d[\d.,]*\s+\d{1,3}[ \u00a0\u202f]\d{3}[.,]\d{2}\b(?![.,\d])")


@dataclass(frozen=True)
class PastedPosition:
    """First is the quantity or the gain in percent, second the purchase price or the value."""
    name: str
    first: Decimal
    second: Decimal
    unclear: bool = False  # 1.000 or 1 000 may mean one or a thousand, and the list does not show which


def read_positions(text: str) -> tuple[list[PastedPosition], list[str]]:
    """Positions of a pasted list, and the lines that are none, such as headings."""
    positions, ignored = [], []
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if len(lines) > MAX_LINES:
        raise PortfolioInputError(f"The list has more than {MAX_LINES} lines.")
    matches = [_LINE.fullmatch(line) for line in lines]

    def number(match: re.Match, part: str) -> str:
        return match[part].replace("\u2212", "-").rstrip(".,")

    mark = decimal_mark(number(match, part) for match in matches if match for part in ("first", "second"))
    for line, match in zip(lines, matches, strict=True):
        try:
            first, second = (Decimal(parse_number(number(match, part), mark))
                             for part in ("first", "second"))
        except (TypeError, InvalidOperation):
            ignored.append(line)
            continue
        unclear = mark is None and any(is_ambiguous(number(match, part)) for part in ("first", "second"))
        positions.append(PastedPosition(match["name"].strip(" ,;:"), first, second,
                                        unclear or _SPACED.search(line) is not None))
    return positions, ignored


def from_gain_and_value(gain_pct: Decimal, value: Decimal, price: float) -> tuple[Decimal, Decimal]:
    """Estimated quantity and purchase price from the gain in percent, the value and today's price."""
    factor = 1 + gain_pct / 100
    if factor <= 0 or price <= 0:
        raise PortfolioInputError("A gain has to be above -100%.")
    now = Decimal(str(price))
    return _rounded(value / now, Decimal("1e-6")), _rounded(now / factor, Decimal("1e-4"))


def _rounded(number: Decimal, unit: Decimal) -> Decimal:
    """Rounded for display; numbers below 1, such as coins, keep all digits that are stored."""
    return number.quantize(unit if number >= 1 else SMALLEST_UNIT)


def same_name(name: str, found: list[tuple[str, str]]) -> str | None:
    """Symbol of the security that has exactly this name or symbol."""
    wanted = plain_name(name)
    return next((symbol for symbol, full_name in found
                 if wanted == plain_name(full_name) or name.strip().lower() == symbol.lower()), None)


def choose_security(name: str, found: list[tuple[str, str]]) -> tuple[str | None, list[tuple[str, str]]]:
    """Symbol for a name, and the other companies it could mean if none has exactly this name."""
    if not found:
        return None, []
    if symbol := same_name(name, found):
        return symbol, []
    others = {plain_name(full_name): (symbol, full_name) for symbol, full_name in reversed(found[1:])}
    others.pop(plain_name(found[0][1]), None)
    return found[0][0], list(reversed(others.values()))[:3]
