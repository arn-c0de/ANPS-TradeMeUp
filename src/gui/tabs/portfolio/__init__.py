"""
Portfolio tab: own trades, their value and suggestions. The data stays in the local database.
"""

from .advice import preload_prices
from .layout import create_layout
from .overview_callbacks import register_advice_callbacks, register_overview_callbacks
from .trade_callbacks import (
    register_date_callbacks,
    register_trade_callbacks,
    register_transfer_callbacks,
)

__all__ = ["create_layout", "register_callbacks", "preload_prices"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    register_overview_callbacks(app)
    register_advice_callbacks(app)
    register_trade_callbacks(app)
    register_transfer_callbacks(app)
    register_date_callbacks(app)
