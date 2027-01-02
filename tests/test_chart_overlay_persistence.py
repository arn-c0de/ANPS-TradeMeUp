import json
from types import SimpleNamespace
from uuid import uuid4

import dash
import pytest
from sqlalchemy import delete

from src.gui.tabs.charts.callbacks import overlay_modal
from src.gui.tabs.charts.overlay_utils import (
    create_overlay,
    edit_overlays,
    resolve_overlay_chart,
    sync_overlay_chart,
)
from src.gui.tabs.charts.utils import _build_overlay_shapes
from src.models.chart_overlays import ChartOverlay
from src.models.database import SessionLocal


def test_chart_address_and_drawn_shape_order():
    assert resolve_overlay_chart("BRK.B_1d_1m", {}) == ("BRK.B", "1d_1m")
    assert resolve_overlay_chart("invalid", {}) is None
    tabs = {"tabs": [{"id": "a", "symbol": "AAPL", "timeframe": "1mo"}, {"id": "b", "symbol": "AAPL", "timeframe": "5y"},
                     {"id": "c", "symbol": "MSFT", "timeframe": "1mo"}]}
    assert set(sync_overlay_chart({}, "a", tabs, ("AAPL", "1mo"), {"brackets": []})["tabs"]) == {"a", "b"}
    shapes = _build_overlay_shapes({
        "brackets": [{"price": None}, {"price": float("inf")}, {"price": 0}],
        "breaks": [{"price": "12.5", "visible": False}],
    })
    assert [(shape["y0"], shape["visible"]) for shape in shapes] == [(0, True), (12.5, False)]


@pytest.mark.requires_database
def test_stale_overlay_changes_preserve_other_lines_and_fields():
    symbol = "TEST" + uuid4().hex[:12]
    chart = (symbol, "1d_1m")
    try:
        first = create_overlay(chart, "brackets", price=10, name="First", color="#123456", visible=True)
        first_id = first["brackets"][0]["id"]
        added = create_overlay(chart, "breaks", price=20, name="Second", color="#abcdef", visible=True)
        second_id = added["breaks"][0]["id"]

        edit_overlays(chart, [("brackets", first_id, {"price": 15})])
        lines = edit_overlays(chart, [("brackets", first_id, {"name": "Renamed"})])
        assert lines["brackets"][0]["price"] == 15
        assert lines["brackets"][0]["name"] == "Renamed"
        assert lines["breaks"][0]["id"] == second_id

        with pytest.raises(ValueError):
            edit_overlays(chart, [
                ("brackets", first_id, {"price": 17}),
                ("breaks", second_id, {"price": float("nan")}),
            ])
        # Every timeframe of a symbol shares the lines, other symbols must not reach them
        assert edit_overlays((symbol, "1y"), [])["brackets"][0]["id"] == first_id
        edit_overlays(("OTHER", "1d_1m"), [("brackets", first_id, None)])
        lines = edit_overlays(chart, [("breaks", second_id, None)])
        assert lines["brackets"][0]["price"] == 15
        assert lines["breaks"] == []

        # A stale edit after deletion must never recreate the deleted line.
        assert edit_overlays(chart, [("breaks", second_id, {"price": 30})])["breaks"] == []
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(ChartOverlay).where(ChartOverlay.symbol == symbol))


@pytest.mark.requires_database
def test_overlay_callback_updates_the_clicked_line(monkeypatch):
    app = dash.Dash(__name__)
    overlay_modal.register_overlay_modal_callbacks(app)
    callbacks = {entry["callback"].__name__: entry["callback"].__wrapped__ for entry in app.callback_map.values()}
    update_brackets = next(
        entry["callback"].__wrapped__ for entry in app.callback_map.values()
        if "overlay-item-price" in str(entry["inputs"]) and "brackets" in str(entry["inputs"]))
    symbol = "TEST" + uuid4().hex[:12]
    tab = {"id": "test-tab", "symbol": symbol, "timeframe": "1d_1m"}
    tabs = {"tabs": [tab]}
    item_control = {"group": "brackets", "tab": tab["id"]}

    def trigger(control_type, prop, **item):
        state = SimpleNamespace(triggered=[{"prop_id": json.dumps({"type": control_type, **item}) + "." + prop}])
        monkeypatch.setattr(overlay_modal, "callback_context", state)

    try:
        trigger("overlay-add-btn", "n_clicks", **item_control)
        overlays = callbacks["add_overlay_item"](
            [1], [{"type": "overlay-add-btn", **item_control}],
            [item_control], [10], [item_control], ["First"],
            [item_control], ["#123456"], [item_control], [["visible"]],
            {"tabs": {}}, tabs,
        )
        item = overlays["tabs"][tab["id"]]["brackets"][0]
        item_control["index"] = item["id"]
        second = create_overlay((symbol, "1d_1m"), "brackets", price=20, name="Second", color="#abcdef", visible=True)
        second_id = second["brackets"][1]["id"]

        trigger("overlay-item-price", "value", **item_control)
        result = update_brackets(
            [15], ["First"], ["#123456"], [["visible"]], [None],
            [item_control], [item_control], [item_control], [item_control], [item_control],
            overlays, tabs,
        )
        lines = result["tabs"][tab["id"]]["brackets"]
        assert [(line["id"], line["price"]) for line in lines] == [(item["id"], 15), (second_id, 20)]
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(ChartOverlay).where(ChartOverlay.symbol == symbol))
