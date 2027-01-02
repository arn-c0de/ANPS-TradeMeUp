"""Parameters of the trading simulation: config/simulation_params.json, or defaults without it."""
import json
import logging
from pathlib import Path

from src.simulations.penny_stocks import (
    DEFAULT_MIN_VALID_PRICE_USD,
    DEFAULT_PENNY_THRESHOLD_USD,
    DEFAULT_ULTRA_PENNY_THRESHOLD_USD,
)

logger = logging.getLogger(__name__)


def load_simulation_config(config_path: str | None = None) -> dict:
    """Load simulation parameters from JSON config file."""
    if config_path is None:
        # Default path relative to project root
        config_path = Path(__file__).parent.parent.parent / "config" / "simulation_params.json"
    else:
        config_path = Path(config_path)

    try:
        with open(config_path) as f:
            config = json.load(f)
            logger.info(f"Loaded simulation config from {config_path}")
            return config
    except FileNotFoundError:
        logger.warning(f"Config file not found at {config_path}, using defaults")
        return default_config()
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in config file: {e}, using defaults")
        return default_config()


def default_config() -> dict:
    """Fallback default configuration if file not found."""
    return {
        "cost_parameters": {
            "commission": {"per_share": 0.005},
            "spread_bps": {"low_volatility": 4.0, "medium_volatility": 8.0, "high_volatility": 12.0},
            "slippage_bps": {"normal": 5.0, "high_volatility": 9.0},
            "market_impact_bps": {"small_order": 6.0, "medium_order": 12.0},
            "overnight_financing": {"long_position_bps_per_day": 1.1, "short_position_bps_per_day": 1.4},
            "short_borrow_costs": {"easy_to_borrow_annual_pct": 0.5},
            "regulatory_fees": {"sec_fee_bps": 0.278}
        },
        "position_constraints": {
            "max_position_size_pct": 10.0,
            "max_daily_volume_participation_pct": 5.0
        },
        "decision_thresholds": {
            "min_confidence": 0.55,
            "min_expected_return_pct": 0.75,
            "max_risk_score": 0.65,
            "max_cost_ratio": 0.70
        },
        # Penny-stock handling. This block used to be missing here while a
        # stray top-level "min_valid_price_usd" sat outside it - a key
        # nothing reads, since every lookup goes through
        # penny_stock_handling. Falling back to the shipped config's
        # values keeps the fallback path behaving like the real one.
        "penny_stock_handling": {
            "enabled": True,
            "price_threshold_usd": DEFAULT_PENNY_THRESHOLD_USD,
            "ultra_penny_threshold_usd": DEFAULT_ULTRA_PENNY_THRESHOLD_USD,
            "min_valid_price_usd": DEFAULT_MIN_VALID_PRICE_USD,
            "cost_method": "per_share_only",
            "max_cost_bps_cap": 1000,
        },
    }
