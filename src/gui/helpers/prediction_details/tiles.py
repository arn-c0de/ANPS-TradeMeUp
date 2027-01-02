"""Prediction dialog: tiles with one value each, at the top of a section."""
import dash_bootstrap_components as dbc
from dash import html


def value_tile(label: str, value, class_name: str = "", **card) -> dbc.Col:
    """A quarter of the row: value above, label below. ``card`` takes the color of the card."""
    return dbc.Col([
        dbc.Card([
            dbc.CardBody([
                html.H5(value, className=f"{class_name} text-center mb-0".strip()),
                html.Small(label, className="text-center text-muted d-block")
            ], className="py-1 px-2")
        ], **(card or {"color": "light"}))
    ], width=3)
