"""Predictions tab: table of the predictions and their details dialog."""

from .dialog_callbacks import register_dialog_callbacks
from .layout import create_layout
from .table_callbacks import register_table_callbacks

__all__ = ["create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_table_callbacks(app)
    register_dialog_callbacks(app)
