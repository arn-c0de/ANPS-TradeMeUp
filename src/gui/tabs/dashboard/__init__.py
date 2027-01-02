"""
Dashboard tab: overview of news, predictions, accuracy and logs.
"""

from .callbacks import (
    register_log_callbacks,
    register_overview_callbacks,
    register_performance_callbacks,
)
from .layout import create_layout

__all__ = ["create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_overview_callbacks(app)
    register_log_callbacks(app)
    register_performance_callbacks(app)
