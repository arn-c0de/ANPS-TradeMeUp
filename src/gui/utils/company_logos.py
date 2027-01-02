"""Company logos for securities, drawn without asking any online service.

Sources, in this order: an image of your own in ``config/logos/`` (ignored by Git,
named like the symbol, e.g. ``MSFT.svg``), the icons in ``config/company_logos.json``
(simple-icons, CoreUI Brands), and a colored tile with initials. Images are embedded into the page:
a file per company would leave the names of the user's securities in the access log.
"""
import base64
import json
import re
import zlib
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from dash import html

from src.utils.company_names import plain_name
from src.utils.local_files import open_local_file

_CONFIG = Path(__file__).resolve().parents[3] / "config"
OWN_LOGOS = _CONFIG / "logos"
_MAX_BYTES = 100_000
_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg"}
# Dark enough for white initials
_TILE_COLORS = ("#3b6fc4", "#2b7f6b", "#8a55b5", "#a8553a", "#2c7a96", "#a0476f", "#6b7a2e", "#5a62b8")


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, dict], dict[str, dict]]:
    """Logos by symbol and by plain company name."""
    logos = json.loads((_CONFIG / "company_logos.json").read_text(encoding="utf-8"))["logos"].values()
    return ({symbol: logo for logo in logos for symbol in logo["symbols"]},
            {plain_name(name): logo for logo in logos for name in logo["names"]})


@lru_cache(maxsize=1)
def _own_logos() -> dict[str, str]:
    """The user's own images by symbol, read once per start."""
    if OWN_LOGOS.is_symlink():
        return {}
    try:
        paths = sorted(OWN_LOGOS.iterdir())
    except OSError:
        return {}
    logos = {}
    for path in paths:
        media_type = _TYPES.get(path.suffix.lower())
        if media_type is None:
            continue
        try:
            with open(path, "rb", opener=open_local_file) as file:
                body = file.read(_MAX_BYTES + 1)
        except OSError:
            continue
        if len(body) <= _MAX_BYTES:
            logos[path.stem.upper()] = f"data:{media_type};base64,{base64.b64encode(body).decode()}"
    return logos


def _svg(content: str) -> str:
    return "data:image/svg+xml," + quote(content, safe=" =:/'")


def _ink(color: str) -> str:
    """Black or white, whichever is easier to see on ``color``."""
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#111" if 0.299 * red + 0.587 * green + 0.114 * blue > 165 else "#fff"


def find_logo(symbol: str, name: str = "", *aliases: str) -> str | None:
    """Image address of the logo, by symbol, other symbols of the company, or its exact name."""
    symbols = [text.upper() for text in (symbol, *aliases) if text]
    own = _own_logos()
    if image := next((own[text] for text in symbols if text in own), None):
        return image
    by_symbol, by_name = _index()
    logo = next((by_symbol[text] for text in symbols if text in by_symbol), None) \
        or by_name.get(plain_name(name or ""))
    if logo is None:
        return None
    return _svg(
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 40 40'>"
        f"<rect width='40' height='40' fill='{logo['color']}'/>"
        f"<path transform='translate(8 8) scale({24 / logo.get('size', 24):g})' fill='{_ink(logo['color'])}' d='{logo['path']}'/></svg>")


def initials(symbol: str, name: str = "") -> str:
    """Two letters: of the first two words of the name, or the start of its only word."""
    words = re.findall(r"[^\W_]+", plain_name(name) if name else symbol)
    return ("".join(word[0] for word in words[:2]) if len(words) > 1 else "".join(words)[:2]).upper()


def company_logo(symbol: str, name: str = "", *aliases: str):
    """Square logo, or initials. The name stands next to it, so it is hidden from screen readers."""
    if image := find_logo(symbol, name, *aliases):
        return html.Img(src=image, alt="", className="company-logo")
    color = _TILE_COLORS[zlib.crc32(symbol.encode()) % len(_TILE_COLORS)]
    return html.Span(initials(symbol, name), className="company-logo", style={"backgroundColor": color},
                     **{"aria-hidden": "true"})


def company_label(symbol: str, name: str | None = None) -> html.Span:
    """A company name in a line of text or a table cell, with its logo in front."""
    return html.Span([company_logo(symbol, name or ""), html.Span(name or symbol)], className="company-label")
