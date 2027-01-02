"""Statistics tab: key figures, charts, entities and stocks."""

from .entity_callbacks import register_dialog_callbacks, register_entity_callbacks
from .layout import create_layout
from .overview_callbacks import register_filter_callbacks, register_overview_callbacks

__all__ = ["create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_filter_callbacks(app)
    register_overview_callbacks(app)
    register_entity_callbacks(app)
    register_dialog_callbacks(app)
