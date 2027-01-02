"""Colors and texts for the results of strategies."""
import dash_bootstrap_components as dbc
from dash import html

from src.strategies.catalog import EVIDENCE

_VERDICTS = {
    "better than the market": ("success", "Better than average"), "better": ("success", "Better together"),
    "worse than the market": ("danger", "Worse than average"), "worse": ("danger", "Worse together"),
    "no evidence of an edge": ("secondary", "No edge shown"), "no clear difference": ("secondary", "No clear difference"),
    "too little data": ("warning", "Too little data"), "no data": ("warning", "No trades"),
}
_EVIDENCE_LEVELS = {"none": 0, "weak": 1, "mixed": 2, "supported": 3}


def evidence_mark(evidence: str, label: str = "") -> html.Span:
    """How well studies support a strategy, as a word and as up to three filled steps."""
    level = _EVIDENCE_LEVELS[evidence]
    return html.Span([
        html.Span([html.I(className="on" if step < level else "") for step in range(3)],
                  className="evidence-steps", **{"aria-hidden": "true"}),
        f"{label}: {EVIDENCE[evidence].lower()}" if label else EVIDENCE[evidence],
    ], className=f"evidence evidence-{evidence}", title="What studies found, not our own test")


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
