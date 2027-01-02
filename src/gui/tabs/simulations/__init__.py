"""
Simulations tab: trading simulations, portfolio replay and backtest.
"""

from src.gui.tabs import backtest, portfolio_simulation, strategy_comparison

from .action_callbacks import (
    register_create_callbacks,
    register_delete_callbacks,
    register_resimulate_callbacks,
)
from .layout import create_layout
from .table_callbacks import register_table_callbacks

__all__ = ["create_layout", "register_callbacks"]


def register_callbacks(app) -> None:
    """Register all callbacks of the tab."""
    portfolio_simulation.register_callbacks(app)
    backtest.register_callbacks(app)
    strategy_comparison.register_callbacks(app)
    register_table_callbacks(app)
    register_create_callbacks(app)
    register_delete_callbacks(app)
    register_resimulate_callbacks(app)
