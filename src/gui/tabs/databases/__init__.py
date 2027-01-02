"""
Databases tab: browse, export and import the records.
"""

from .browser_callbacks import register_browser_callbacks
from .layout import create_layout
from .transfer_callbacks import (
    register_export_callbacks,
    register_history_callbacks,
    register_import_callbacks,
)

__all__ = ["create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_browser_callbacks(app)
    register_export_callbacks(app)
    register_import_callbacks(app)
    register_history_callbacks(app)
