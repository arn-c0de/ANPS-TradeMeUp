"""Settings tab: language model, pipeline phases and deletion of data."""

from .callbacks import register_deletion_callbacks, register_environment_callbacks
from .layout import create_layout

__all__ = ["create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_environment_callbacks(app)
    register_deletion_callbacks(app)
