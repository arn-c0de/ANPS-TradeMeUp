"""Colors and texts for the results of strategies."""
import dash_bootstrap_components as dbc
from dash import html

_VERDICTS = {
    "better than the market": ("success", "Better than average"), "better": ("success", "Better together"),
    "worse than the market": ("danger", "Worse than average"), "worse": ("danger", "Worse together"),
    "no evidence of an edge": ("secondary", "No edge shown"), "no clear difference": ("secondary", "No clear difference"),
    "too little data": ("warning", "Too little data"), "no data": ("warning", "No trades"),
}
EVIDENCE_COLORS = {"supported": "success", "mixed": "info", "weak": "warning", "none": "secondary"}


def verdict_badge(verdict: str) -> dbc.Badge:
    color, text = _VERDICTS[verdict]
    return dbc.Badge(text, color=color)


def percent(bps: float | None) -> str:
    """Basis points as a signed percentage."""
    return "\u2014" if bps is None else f"{bps / 100:+.2f}%".replace("-", "\u2212")


def result_range(card: dict) -> html.Small | None:
    """The range in which the true average lies."""
    if "net_bps_low" not in card:
        return None
    return html.Small(f"{percent(card['net_bps_low'])} to {percent(card['net_bps_high'])}", className="text-muted")
