"""Shapes of the brackets and breaks."""
from src.gui.tabs.charts.overlay_utils import OVERLAY_GROUPS, flatten_overlay_items


def _build_overlay_shapes(overlays: dict):
    """Build plotly shapes for brackets/breaks overlays."""
    shapes = []
    if not overlays:
        return shapes

    for group, item, price in flatten_overlay_items(overlays):
        color = item.get("color") or OVERLAY_GROUPS[group]
        shapes.append({
            "type": "line",
            "xref": "paper",
            "x0": 0,
            "x1": 1,
            "yref": "y",
            "y0": price,
            "y1": price,
            "line": {"color": color, "width": 1.6, "dash": "solid" if group == "brackets" else "dot"},
            "opacity": 0.9,
            "layer": "above",
            "visible": bool(item.get("visible", True)),
        })
    return shapes
