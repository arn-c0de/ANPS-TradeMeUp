"""Price formatting for the GUI."""
from src.services.market_data import market_data, serve_stale


def format_price(price, prefix: str = "$") -> str:
    """Format a price, with higher precision for sub-dollar values."""
    if price is None:
        return "N/A"
    try:
        price = float(price)
    except (TypeError, ValueError):
        return str(price)
    return f"{prefix}{price:.4f}" if abs(price) < 1.0 else f"{prefix}{price:,.2f}"


def format_change(change: float, price: float) -> str:
    """Signed change of a price, with as many digits as the price itself has."""
    return f"{change:+,.{4 if abs(price) < 1.0 else 2}f}"


_CURRENCY_SYMBOLS = {"EUR": "\u20ac", "USD": "$", "GBP": "\u00a3"}


def currency_prefix(currency: str) -> str:
    return _CURRENCY_SYMBOLS.get(currency, f"{currency} ")


def usd_rate(currency: str) -> float | None:
    """Value of one unit of the currency in USD, or None if it is unknown."""
    if currency == "USD":
        return 1.0
    with serve_stale():
        quote = market_data.get_live_price(f"{currency}USD=X")
    return (quote or {}).get("price") or None


def currency_of_quote(currency: str | None) -> str:
    """What stands before a price of an exchange; an unknown currency is not guessed."""
    return currency_prefix(currency) if currency else ""


def percent_change(value: float | None, missing: str = "\u2014") -> tuple[str, str]:
    """Text and color class of a change in percent, e.g. ("+1.20%", "text-success").

    What is printed as zero is neither a gain nor a loss: -0.004 is a gray 0.00%.
    """
    if value is None:
        return missing, "text-muted"
    shown = round(value, 2)
    if not shown:
        return "0.00%", "text-muted"
    return f"{shown:+.2f}%", "text-success" if shown > 0 else "text-danger"


def followed_change(value: float | None, decision: str | None, missing: str = "\u2014") -> tuple[str, str]:
    """Like percent_change() for a move of the market, but a sell gains when the price falls."""
    text, color = percent_change(value, missing)
    if decision == "sell":
        color = {"text-success": "text-danger", "text-danger": "text-success"}.get(color, color)
    return text, color


def gain_class(amount: float | None, digits: int = 2) -> str:
    """Color class of a gain or loss; none for what is printed as zero."""
    if amount is None or not round(amount, digits):
        return ""
    return "text-success" if amount > 0 else "text-danger"


def format_money(amount: float | None, currency: str, *, signed: bool = False) -> str:
    """Format an amount in any currency: €1,234.50, -$3.00, CHF 12.00."""
    if amount is None:
        return "N/A"
    digits = 4 if 0 < abs(amount) < 0.1 else 2
    # Rounded as it is printed: at two digits -0.004 lost its sign
    shown = round(amount, digits)
    sign = "-" if shown < 0 else "+" if signed and shown > 0 else ""
    symbol = currency_prefix(currency)
    return f"{sign}{symbol}{abs(amount):,.{digits}f}"
