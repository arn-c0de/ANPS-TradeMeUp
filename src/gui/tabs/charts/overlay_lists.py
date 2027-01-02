"""Lists of the lines (brackets and breaks) of all charts, shown in the dialog of the lines."""
import logging

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.gui.tabs.charts.overlay_utils import normalize_overlay_store
from src.gui.utils.icons import icon
from src.gui.utils.price_format import format_price
from src.models.chart_overlays import ChartOverlay
from src.models.database import engine as _engine

logger = logging.getLogger(__name__)


def charts_with_lines(tabs: list[dict], overlays_data, active_tab_id: str | None) -> dict[str, dict]:
    """Lines by symbol: of the open charts, then of symbols that only the database knows.

    Lines belong to a symbol, so several charts of one symbol share an entry.
    """
    overlays = normalize_overlay_store(overlays_data)
    charts: dict[str, dict] = {}
    for tab in tabs:
        tab_id = tab.get("id")
        symbol = tab.get("symbol", "Unknown")
        if symbol in charts and tab_id != active_tab_id:
            continue
        tab_overlays = overlays.get("tabs", {}).get(tab_id, {})
        charts[symbol] = {
            "symbol": symbol,
            "tab_id": tab_id,
            "brackets": tab_overlays.get("brackets", []) or [],
            "breaks": tab_overlays.get("breaks", []) or []
        }

    open_charts = set(charts)
    try:
        with Session(_engine) as db:
            stored = db.scalars(select(ChartOverlay)).all()
            logger.info(f"[Overlay List] Found {len(stored)} overlays in DB")
            for overlay in stored:
                if overlay.symbol in open_charts:
                    continue
                # No tab: address the chart where the first line was drawn
                charts.setdefault(overlay.symbol, {
                    "symbol": overlay.symbol,
                    "tab_id": f"{overlay.symbol}_{overlay.timeframe}",
                    "brackets": [],
                    "breaks": []
                })[overlay.group].append(overlay.to_dict())
                logger.info(f"[Overlay List] Added DB-only: {overlay.symbol} {overlay.timeframe} {overlay.group}")
    except Exception as e:
        logger.error(f"Error loading DB overlays for list: {e}", exc_info=True)
    return charts


def _overlay_item_row(group: str, tab_id: str, item: dict, default_color: str) -> dbc.Row:
    """Build one editable row (price, label, color, visibility, jump, delete) for an overlay item."""
    item_id = item.get("id")
    return dbc.Row([
        dbc.Col(
            dbc.Input(
                id={"type": "overlay-item-price", "group": group, "tab": tab_id, "index": item_id},
                type="number",
                step="any",
                value=item.get("price"),
                debounce=True,
                placeholder="Price",
                className="overlay-price-input"
            ),
            width=3
        ),
        dbc.Col(
            dbc.Input(
                id={"type": "overlay-item-name", "group": group, "tab": tab_id, "index": item_id},
                type="text",
                value=item.get("name", ""),
                debounce=True,
                placeholder="Label",
                className="overlay-name-input"
            ),
            width=3
        ),
        dbc.Col(
            dbc.Input(
                id={"type": "overlay-item-color", "group": group, "tab": tab_id, "index": item_id},
                type="color",
                value=item.get("color") or default_color,
                className="overlay-color-input"
            ),
            width="auto"
        ),
        dbc.Col(
            dbc.Checklist(
                id={"type": "overlay-item-visible", "group": group, "tab": tab_id, "index": item_id},
                options=[{"label": "Visible", "value": "visible"}],
                value=["visible"] if item.get("visible", True) else [],
                switch=True,
                className="overlay-visible-toggle"
            ),
            width="auto"
        ),
        dbc.Col(
            dbc.Button(
                icon("external-link"),
                id={"type": "overlay-jump-btn", "group": group, "tab": tab_id, "index": item_id},
                color="secondary",
                size="sm",
                outline=True,
                className="overlay-jump-btn",
                title="Open chart"
            ),
            width="auto"
        ),
        dbc.Col(
            dbc.Button(
                icon("x"),
                id={"type": "overlay-item-delete", "group": group, "tab": tab_id, "index": item_id},
                color="secondary",
                size="sm",
                outline=True,
                className="overlay-delete-btn"
            ),
            width="auto"
        )
    ], className="overlay-item-row g-2 align-items-center")


def _overlay_add_row(group: str, tab_id: str, default_color: str) -> dbc.Row:
    """Build the 'add new overlay item' input row for a chart."""
    return dbc.Row([
        dbc.Col(
            dbc.Input(
                id={"type": "overlay-add-price", "group": group, "tab": tab_id},
                type="number",
                step="any",
                placeholder="Price",
                debounce=True,
                className="overlay-price-input"
            ),
            width=3
        ),
        dbc.Col(
            dbc.Input(
                id={"type": "overlay-add-name", "group": group, "tab": tab_id},
                type="text",
                placeholder="Label (optional)",
                debounce=True,
                className="overlay-name-input"
            ),
            width=3
        ),
        dbc.Col(
            dbc.Input(
                id={"type": "overlay-add-color", "group": group, "tab": tab_id},
                type="color",
                value=default_color,
                className="overlay-color-input"
            ),
            width="auto"
        ),
        dbc.Col(
            dbc.Checklist(
                id={"type": "overlay-add-visible", "group": group, "tab": tab_id},
                options=[{"label": "Visible", "value": "visible"}],
                value=["visible"],
                switch=True,
                className="overlay-visible-toggle"
            ),
            width="auto"
        ),
        dbc.Col(
            dbc.Button(
                "Add",
                id={"type": "overlay-add-btn", "group": group, "tab": tab_id},
                color="primary",
                size="sm"
            ),
            width="auto"
        )
    ], className="g-2 align-items-center")


def overlay_accordion(all_charts: dict, active_item: list, group: str,
                      default_color: str, label: str, quotes: dict) -> dbc.Accordion:
    """Build the accordion listing all charts' overlay items for one group (brackets or breaks)."""
    accordion_items = []

    # Iterate over all charts (active tabs + DB-only)
    for key, chart_data in all_charts.items():
        symbol = chart_data["symbol"]
        tab_id = chart_data["tab_id"]  # Real tab_id or symbol_timeframe address
        items = chart_data.get(group, []) or []

        rows = []
        if items:
            for item in items:
                rows.append(_overlay_item_row(group, tab_id, item, default_color))
        else:
            rows.append(html.Div("No entries yet.", className="overlay-empty"))

        rows.append(html.Hr(className="overlay-divider"))
        rows.append(html.Div(f"Add {label}", className="overlay-section-title mb-2"))
        rows.append(_overlay_add_row(group, tab_id, default_color))

        # Build title with current price if available
        quote = quotes.get(symbol)
        price_str = f" {format_price(quote['price'], quote['prefix'])}" if quote else ""
        title_text = f"{symbol}{price_str} ({len(items)})"

        accordion_items.append(
            dbc.AccordionItem(
                rows,
                title=title_text,
                item_id=key
            )
        )

    return dbc.Accordion(
        accordion_items,
        active_item=active_item,
        always_open=True,
        className="overlay-accordion"
    )
