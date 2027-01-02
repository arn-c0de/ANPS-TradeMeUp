"""Menus of the dropdowns show more than two options."""
from dash import dcc

from src.gui.utils.dropdowns import MENU_HEIGHT, enlarge_dropdown_menus


def test_menus_are_high_unless_they_have_a_height(monkeypatch):
    monkeypatch.setattr(dcc.Dropdown, "__init__", dcc.Dropdown.__init__)  # restored after the test
    enlarge_dropdown_menus()
    enlarge_dropdown_menus()
    dropdown = dcc.Dropdown(["a", "b"], "a", id="x")
    assert (dropdown.maxHeight, dropdown.options, dropdown.value, dropdown.id) == (MENU_HEIGHT, ["a", "b"], "a", "x")
    assert dcc.Dropdown(id="x", maxHeight=90).maxHeight == 90


def test_dashboard_uses_them():
    import src.gui.app  # noqa: F401

    assert dcc.Dropdown(id="x").maxHeight == MENU_HEIGHT
