"""Control tab: start, stop and watch the agents."""

from .callbacks import register_run_callbacks, register_worker_callbacks
from .layout import create_action_toast, create_layout

__all__ = ["create_action_toast", "create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_worker_callbacks(app)
    register_run_callbacks(app)
