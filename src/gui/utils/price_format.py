"""Price formatting for the GUI."""


def format_price(price) -> str:
    """Format a price, with higher precision for sub-dollar values."""
    if price is None:
        return "N/A"
    try:
        price = float(price)
    except (TypeError, ValueError):
        return str(price)
    return f"${price:.4f}" if abs(price) < 1.0 else f"${price:,.2f}"


_CURRENCY_SYMBOLS = {"EUR": "\u20ac", "USD": "$", "GBP": "\u00a3"}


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


def format_money(amount: float | None, currency: str, *, signed: bool = False) -> str:
    """Format an amount in any currency: €1,234.50, -$3.00, CHF 12.00."""
    if amount is None:
        return "N/A"
    digits = 4 if 0 < abs(amount) < 0.1 else 2
    # Rounded as it is printed: at two digits -0.004 lost its sign
    shown = round(amount, digits)
    sign = "-" if shown < 0 else "+" if signed and shown > 0 else ""
    symbol = _CURRENCY_SYMBOLS.get(currency, f"{currency} ")
    return f"{sign}{symbol}{abs(amount):,.{digits}f}"
