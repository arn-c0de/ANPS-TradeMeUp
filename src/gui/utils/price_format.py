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
