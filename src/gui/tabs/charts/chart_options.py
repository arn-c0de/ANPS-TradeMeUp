"""Settings of one open chart, stored on its entry in ``chart-tabs-store``."""
import copy

TIMEFRAME_LABELS = {
    "1d_1m": "1D", "5d_5m": "5D", "1mo": "1M", "3mo": "3M",
    "6mo": "6M", "1y": "1Y", "2y": "2Y", "5y": "5Y",
}
INTRADAY_TIMEFRAMES = ("1d_1m", "5d_5m")
# Hundreds of daily candles would be too thin to read
WEEKLY_TIMEFRAMES = ("2y", "5y")
DEFAULT_TIMEFRAME = "1mo"

# value -> (label, icon, tooltip)
CHART_TYPES = {
    "candlestick": ("Candles", "chart-candlestick", "Open, high, low and close of every bar"),
    "line": ("Line", "chart-line", "Closing prices only"),
    "compare": ("Compare", "trending-up", "Percent change of all open symbols in one chart"),
}

# value -> (label, tooltip, on by default)
CHART_TOGGLES = {
    "volume": ("Volume", "Traded volume below the price", True),
    "ma": ("MA", "Moving averages over 20, 50 and 200 bars", False),
    "ema": ("EMA", "Exponential averages over 9 and 21 bars; they react faster than MA", False),
    "bb": ("Bollinger", "Bollinger bands: 20 bars, 2 standard deviations", False),
    "vwap": ("VWAP", "Volume-weighted average price per session (1D and 5D only)", False),
    "rsi": ("RSI", "Relative strength index over 14 bars", False),
    "macd": ("MACD", "Distance of the 12 and 26 bar averages, with its 9-bar signal line", False),
    "predictions": ("Predictions", "Predictions of the agents for this symbol; click one for details", True),
    "earnings": ("Earnings", "Quarterly reports: E marks the day, green if the estimate was met", False),
    "stats": ("Levels", "Your brackets and breaks: Shift+click adds a line, drag moves it", True),
    "log": ("Log", "Logarithmic price axis: equal distances are equal percent changes", False),
}


def chart_timeframe(tab: dict) -> str:
    timeframe = tab.get("timeframe")
    return timeframe if timeframe in TIMEFRAME_LABELS else DEFAULT_TIMEFRAME


def chart_type(tab: dict) -> str:
    kind = tab.get("chart_type")
    return kind if kind in CHART_TYPES else "candlestick"


def is_shown(tab: dict, toggle: str) -> bool:
    return bool(tab.get(f"show_{toggle}", CHART_TOGGLES[toggle][2]))


def is_available(tab: dict, toggle: str) -> bool:
    """Whether a toggle has an effect on this chart."""
    if chart_type(tab) == "compare":
        return False
    return toggle != "vwap" or chart_timeframe(tab) in INTRADAY_TIMEFRAMES


def shown_toggles(tab: dict) -> set[str]:
    return {name for name in CHART_TOGGLES if is_available(tab, name) and is_shown(tab, name)}


def apply_setting(tab: dict, key: str, value: str) -> dict:
    """Copy of the tab after one click in the toolbar."""
    if key == "timeframe" and value in TIMEFRAME_LABELS:
        return {**tab, "timeframe": value}
    if key == "chart_type" and value in CHART_TYPES:
        return {**tab, "chart_type": value}
    if key == "toggle" and value in CHART_TOGGLES:
        return {**tab, f"show_{value}": not is_shown(tab, value)}
    return tab


def view_with_level(view_data: dict | None, tab: dict, price: float) -> dict:
    """Saved positions in which the price axis of one chart also includes ``price``."""
    state = copy.deepcopy(view_data) if view_data else {}
    views, timeframe = state.setdefault("tabs", {}), chart_timeframe(tab)
    view = views.get(tab["id"]) or {}
    views[tab["id"]] = {**(view if view.get("timeframe") == timeframe else {"timeframe": timeframe}), "level": price}
    return state
