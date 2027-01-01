"""Error handling utilities for GUI components."""
import logging
from functools import wraps

import dash_bootstrap_components as dbc
from dash import html

from src.gui.utils.icons import icon_text

logger = logging.getLogger(__name__)


def handle_db_errors(default_message="Unable to load data", show_details=True):
    """
    Decorator to handle database errors in GUI functions.

    Args:
        default_message: Message to show when error occurs
        show_details: Whether to show error details in UI

    Returns:
        Decorated function that handles errors gracefully
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                logger.error(f"Error in {func.__name__}: {e}", exc_info=True)

                # Create user-friendly error message
                if show_details:
                    return dbc.Alert([
                        html.H5(icon_text("triangle-alert", default_message), className="alert-heading"),
                        html.Hr(),
                        html.P(str(e), className="mb-0 small")
                    ], color="warning")
                else:
                    return dbc.Alert(
                        icon_text("triangle-alert", default_message),
                        color="warning"
                    )
        return wrapper
    return decorator
