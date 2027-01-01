"""SVG icons of the dashboard.

The icons are CSS masks in ``src/gui/assets/icons.css`` (Lucide, ISC license).
They take the color and size of the surrounding text, so they work in
headings, buttons, badges and table cells alike. Use them instead of emojis.
"""
import re

from dash import html

DIRECTION_ICONS = {"up": "trending-up", "down": "trending-down", "flat": "arrow-right"}

_EMOJI_RE = re.compile(
    r"\x1b\[[\d;]*m|"  # terminal colors, equally unwanted in a log view
    "[\U0001F000-\U0001FAFF\u2139\u23E9-\u23FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]+ ?"
)


def icon(name: str, class_name: str = "", **props) -> html.I:
    """One icon; ``name`` is the part after ``icon-`` in icons.css."""
    return html.I(className=f"icon icon-{name} {class_name}".strip(), **props)


def icon_text(name: str, text, class_name: str = "") -> html.Span:
    """An icon followed by a text, kept together on one line."""
    return html.Span([icon(name), html.Span(text)], className=f"icon-text {class_name}".strip())


def direction_icon(direction: str) -> html.I:
    """Colored arrow for a predicted direction (up, down, flat)."""
    color = {"up": "text-success", "down": "text-danger"}.get(direction, "text-muted")
    return icon(DIRECTION_ICONS.get(direction, "circle-question-mark"), color)


def strip_emoji(text: str) -> str:
    """Remove emojis and terminal color codes, e.g. from log lines written by agents and scripts."""
    return _EMOJI_RE.sub("", text)
