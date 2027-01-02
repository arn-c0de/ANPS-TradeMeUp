"""Chart overlay store helpers and DB persistence."""

import logging
import math
import re
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from src.gui.utils.options import CHART_TIMEFRAME_OPTIONS
from src.models.chart_overlays import ChartOverlay
from src.models.database import engine

logger = logging.getLogger(__name__)

OVERLAY_GROUPS = {"brackets": "#00ff88", "breaks": "#ff4444"}
_TIMEFRAMES = tuple(sorted((option["value"] for option in CHART_TIMEFRAME_OPTIONS), key=len, reverse=True))
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def normalize_overlay_store(overlays_data):
    """Ensure overlay store has the expected shape."""
    tabs = overlays_data.get("tabs") if isinstance(overlays_data, dict) else None
    return {"tabs": tabs if isinstance(tabs, dict) else {}}


def overlay_price(value) -> float:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        raise ValueError("Invalid overlay price")
    price = float(value)
    if not math.isfinite(price):
        raise ValueError("Invalid overlay price")
    return price


def round_price(price: float) -> float:
    """Cents, or hundredths of a cent for prices below one dollar."""
    return round(price, 2 if abs(price) >= 1 else 4)


def flatten_overlay_items(tab_overlays: dict):
    """Yield the lines that are drawn, in the same order used for shape indices."""
    if not isinstance(tab_overlays, dict):
        return
    for group in OVERLAY_GROUPS:
        items = tab_overlays.get(group)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                price = overlay_price(item.get("price"))
            except (ValueError, OverflowError):
                continue
            yield group, item, price


def resolve_overlay_chart(tab_id, tabs_data) -> tuple[str, str] | None:
    """Resolve an open tab ID or the symbol/timeframe address of a saved chart."""
    if not isinstance(tab_id, str):
        return None
    tabs = tabs_data.get("tabs", []) if isinstance(tabs_data, dict) else []
    for tab in tabs if isinstance(tabs, list) else []:
        if isinstance(tab, dict) and tab.get("id") == tab_id:
            symbol, timeframe = tab.get("symbol"), tab.get("timeframe")
            break
    else:
        for timeframe in _TIMEFRAMES:
            suffix = f"_{timeframe}"
            if tab_id.endswith(suffix):
                symbol = tab_id.removesuffix(suffix)
                break
        else:
            symbol, _, timeframe = tab_id.partition("_")

    if all(isinstance(part, str) and 0 < len(part) <= 20 for part in (symbol, timeframe)):
        return symbol, timeframe
    return None


def sync_overlay_chart(overlays_data, tab_id, tabs_data, chart, lines):
    """Refresh every open chart of the same symbol using the persisted records."""
    overlays = normalize_overlay_store(overlays_data)
    overlays["tabs"] = dict(overlays["tabs"])
    tabs = tabs_data.get("tabs", []) if isinstance(tabs_data, dict) else []
    overlays["tabs"][tab_id] = lines
    for tab in tabs if isinstance(tabs, list) else []:
        if isinstance(tab, dict) and isinstance(tab.get("id"), str) and tab.get("symbol") == chart[0]:
            overlays["tabs"][tab["id"]] = lines
    return overlays


def _ordered_overlays():
    return select(ChartOverlay).order_by(ChartOverlay.created_at, ChartOverlay.overlay_id)


def _chart_conditions(chart):
    """A price level applies to every timeframe; the stored one only tells where it was drawn."""
    symbol, _timeframe = chart
    return (ChartOverlay.symbol == symbol,)


def _add_stored_line(groups, overlay):
    if overlay.group in OVERLAY_GROUPS:
        groups[overlay.group].append(overlay.to_dict())


def _read_chart(db, chart):
    lines = {group: [] for group in OVERLAY_GROUPS}
    for overlay in db.scalars(_ordered_overlays().where(*_chart_conditions(chart))):
        _add_stored_line(lines, overlay)
    return lines


def load_overlays_from_db() -> dict | None:
    """Load persisted chart overlays per symbol, in creation order; None if they cannot be read."""
    result = {"tabs": {}}
    try:
        with Session(engine) as db:
            for overlay in db.scalars(_ordered_overlays()):
                groups = result["tabs"].setdefault(overlay.symbol, {group: [] for group in OVERLAY_GROUPS})
                _add_stored_line(groups, overlay)
    except Exception as exc:
        logger.error("Could not load chart overlays (%s)", type(exc).__name__)
        return None
    return result


def _validate_overlay_fields(fields: dict) -> dict:
    values = fields.copy()
    if "price" in values:
        values["price"] = overlay_price(values["price"])
    if "name" in values and (not isinstance(values["name"], str) or len(values["name"]) > 100):
        raise ValueError("Invalid overlay name")
    if "color" in values and (not isinstance(values["color"], str) or not _COLOR.fullmatch(values["color"])):
        raise ValueError("Invalid overlay color")
    if "visible" in values and not isinstance(values["visible"], bool):
        raise ValueError("Invalid overlay visibility")
    return values


def create_overlay(chart, group, *, price, name, color, visible):
    """Insert one new overlay, then return the stored chart lines."""
    if group not in OVERLAY_GROUPS:
        raise ValueError("Invalid overlay group")
    values = _validate_overlay_fields({
        "price": price, "name": name, "color": color, "visible": visible,
    })
    symbol, timeframe = chart
    with Session(engine) as db, db.begin():
        db.add(ChartOverlay(overlay_id=uuid4(), symbol=symbol, timeframe=timeframe, group=group, **values))
        db.flush()
        return _read_chart(db, chart)


def edit_overlays(chart, changes):
    """Edit only named fields of matching lines, or delete an explicitly selected line."""
    with Session(engine) as db, db.begin():
        for group, overlay_id, fields in changes:
            if group not in OVERLAY_GROUPS:
                raise ValueError("Invalid overlay group")
            conditions = (*_chart_conditions(chart), ChartOverlay.group == group, ChartOverlay.overlay_id == UUID(overlay_id))
            if fields is None:
                db.execute(delete(ChartOverlay).where(*conditions))
            else:
                db.execute(update(ChartOverlay).where(*conditions).values(**_validate_overlay_fields(fields)))
        return _read_chart(db, chart)
