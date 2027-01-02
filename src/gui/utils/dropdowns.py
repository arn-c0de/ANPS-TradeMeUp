"""Height of the menus of all dropdowns."""
import functools

from dash import dcc

# Dash stops at 200 pixels, of which the search and "Select all" take half: two options remained
MENU_HEIGHT = 420


def enlarge_dropdown_menus() -> None:
    """Gives every ``dcc.Dropdown`` without a height of its own a higher menu.

    CSS alone cannot do that: from this number Dash works out which rows of a long list it draws.
    The stylesheet keeps the menu inside the window.
    """
    original = dcc.Dropdown.__init__
    if hasattr(original, "menu_height"):
        return

    @functools.wraps(original)
    def init(self, *args, **props):
        props.setdefault("maxHeight", MENU_HEIGHT)
        original(self, *args, **props)

    init.menu_height = MENU_HEIGHT
    dcc.Dropdown.__init__ = init
