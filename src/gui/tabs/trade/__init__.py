"""
Trade tab: everything the system suggests for the next session, in one place.
"""

from .callbacks import register_callbacks
from .layout import create_layout

__all__ = ["create_layout", "register_callbacks"]
