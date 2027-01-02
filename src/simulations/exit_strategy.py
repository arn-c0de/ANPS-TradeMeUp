"""Exit strategy calculations for stop loss and take profit levels."""
import logging
import math
from datetime import UTC, datetime

import pandas as pd

from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.simulations.penny_stocks import is_penny_stock, is_ultra_penny_stock

logger = logging.getLogger(__name__)


# Daily bars loaded for the average true range
ATR_HISTORY_PERIOD = "1mo"

# Lowest level a stop loss or take profit is placed at, in percent of the entry price
LOWEST_LEVEL_PCT = 1.0

# Sessions the multiples of the average true range in the settings are meant for
ATR_REFERENCE_SESSIONS = 5


def horizon_scale(horizon: str) -> float:
    """Factor from the usual move over 5 sessions to that over a horizon; 1 for an unknown one.

    A price wanders with the square root of time. Two daily ranges are far away
    for one session and reached by chance in most months, so one distance for all
    horizons stopped long trades on noise and never stopped short ones.
    """
    sessions = HORIZON_SESSIONS.get(horizon)
    return math.sqrt(sessions / ATR_REFERENCE_SESSIONS) if sessions else 1.0


def _risk_reward_ratio(entry_price: float, stop_loss_price: float, take_profit_price: float) -> float:
    """Potential gain per unit of potential loss; 0 when nothing is at risk."""
    risk = abs(entry_price - stop_loss_price)
    reward = abs(take_profit_price - entry_price)
    return reward / risk if risk > 0 else 0


def _price_levels(entry_price: float, direction: str, sl_distance: float, tp_distance: float) -> dict:
    """Place stop loss and take profit around the entry price.

    Only "down" is a short position; flat predictions are modelled as long.
    Both levels are kept at 1% of the entry price or above, so that a wide
    distance on a cheap stock cannot produce a negative price.
    """
    side = -1 if direction == "down" else 1
    floor = entry_price * LOWEST_LEVEL_PCT / 100
    stop_loss_price = max(entry_price - side * sl_distance, floor)
    take_profit_price = max(entry_price + side * tp_distance, floor)
    return {
        "stop_loss_price": stop_loss_price,
        "take_profit_price": take_profit_price,
        "risk_reward_ratio": _risk_reward_ratio(entry_price, stop_loss_price, take_profit_price),
    }


def _percent_levels(entry_price: float, direction: str, sl_pct: float, tp_pct: float) -> dict:
    """Like ``_price_levels``, with the distances in percent of the entry price."""
    return _price_levels(entry_price, direction, entry_price * (sl_pct / 100), entry_price * (tp_pct / 100))


class ExitStrategyCalculator:
    """Calculate stop loss and take profit levels using various methods."""

    def __init__(self, config: dict):
        """
        Initialize exit strategy calculator with configuration.

        Args:
            config: Simulation configuration dictionary
        """
        self.config = config
        self.sl_tp_config = config.get("stop_loss_take_profit", {})
        self.enabled = self.sl_tp_config.get("enabled", True)
        self.default_method = self.sl_tp_config.get("default_method", "atr_based")

    def calculate_exit_levels(
        self,
        entry_price: float,
        direction: str,
        volatility_regime: str | None,
        risk_score: float,
        confidence: float,
        horizon: str,
        market_data_provider,
        ticker: str,
        price_usd: float | None = None,
    ) -> dict:
        """
        Calculate comprehensive exit strategy (stop loss and take profit).

        Args:
            entry_price: Entry price for the position
            direction: Predicted direction (up/down/flat)
            volatility_regime: Market volatility regime (low/medium/high/stressed)
            risk_score: Risk score from risk calculator (0-1)
            confidence: Model confidence (0-1)
            horizon: Prediction horizon (1d/5d/20d)
            market_data_provider: Provider for market data
            ticker: Stock ticker symbol
            price_usd: Entry price in USD, which tells penny stocks; by default the entry price

        Returns:
            Dictionary with stop loss and take profit levels
        """
        if not self.enabled or entry_price <= 0:
            return self._get_empty_exit_strategy()

        price_usd = entry_price if price_usd is None else price_usd

        # Determine which method to use
        method = self.default_method

        # Try ATR-based first (most realistic)
        if method == "atr_based":
            result = self._calculate_atr_based_exits(
                entry_price, direction, volatility_regime, horizon,
                market_data_provider, ticker
            )
            # Fallback to risk-adjusted if ATR calculation fails
            if result["stop_loss_price"] is None:
                logger.info(f"ATR calculation failed for {ticker}, falling back to risk-adjusted")
                result = self._calculate_risk_adjusted_exits(
                    entry_price, direction, risk_score, confidence, horizon
                )
        elif method == "risk_adjusted":
            result = self._calculate_risk_adjusted_exits(
                entry_price, direction, risk_score, confidence, horizon
            )
        else:
            # Percentage-based fallback
            result = self._calculate_percentage_based_exits(
                entry_price, direction, horizon
            )

        # Apply penny stock adjustments if needed
        if self._is_penny_stock(price_usd):
            result = self._apply_penny_stock_adjustments(result, entry_price, price_usd)

        # The level below the entry price is kept above zero, so its distance has
        # to end there too: a target of 120% below the entry does not exist
        below_entry = "take_profit_pct" if direction == "down" else "stop_loss_pct"
        result[below_entry] = min(result[below_entry], 100.0 - LOWEST_LEVEL_PCT)

        # Calculate trailing stop if enabled
        if self.sl_tp_config.get("trailing_stop", {}).get("enabled", True):
            result["trailing_stop_price"] = self._calculate_trailing_stop(
                entry_price, direction, result["stop_loss_pct"]
            )

        # Add metadata
        result["exit_strategy_metadata"] = {
            "method_used": result.get("method", "unknown"),
            "volatility_regime": volatility_regime,
            "risk_score": risk_score,
            "confidence": confidence,
            "horizon": horizon,
            "is_penny_stock": self._is_penny_stock(price_usd),
            "calculation_timestamp": datetime.now(UTC).isoformat()
        }

        return result

    def _calculate_atr_based_exits(
        self,
        entry_price: float,
        direction: str,
        volatility_regime: str | None,
        horizon: str,
        market_data_provider,
        ticker: str,
    ) -> dict:
        """
        Calculate ATR-based stop loss and take profit.

        Uses Average True Range to adapt stops to each stock's volatility.
        """
        atr_config = self.sl_tp_config.get("atr_based", {})
        atr_period = atr_config.get("atr_period_days", 14)

        # Get historical data for ATR calculation
        try:
            # Fetch historical data (need enough for ATR calculation)
            hist_data = market_data_provider.get_historical_data(
                ticker,
                period=ATR_HISTORY_PERIOD,
                interval="1d"
            )

            if hist_data is None or len(hist_data) < atr_period:
                logger.warning(f"Insufficient historical data for ATR calculation: {ticker}")
                return {"stop_loss_price": None, "take_profit_price": None}

            # Calculate ATR (Average True Range)
            atr = self._calculate_atr(hist_data, period=atr_period)

            if atr is None or atr <= 0:
                logger.warning(f"Invalid ATR calculated for {ticker}: {atr}")
                return {"stop_loss_price": None, "take_profit_price": None}

            # Get volatility regime multipliers
            vol_key = (volatility_regime or "unknown").lower()
            sl_multipliers = atr_config.get("atr_multiplier_stop_loss", {})
            tp_multipliers = atr_config.get("atr_multiplier_take_profit", {})

            scale = horizon_scale(horizon) if atr_config.get("scale_with_horizon", True) else 1.0
            sl_multiplier = sl_multipliers.get(vol_key, sl_multipliers.get("unknown", 2.0)) * scale
            tp_multiplier = tp_multipliers.get(vol_key, tp_multipliers.get("unknown", 3.0)) * scale

            # Calculate stop loss and take profit distances
            sl_distance = atr * sl_multiplier
            tp_distance = atr * tp_multiplier

            # Convert to percentages
            sl_pct = (sl_distance / entry_price) * 100
            tp_pct = (tp_distance / entry_price) * 100

            levels = _price_levels(entry_price, direction, sl_distance, tp_distance)

            logger.info(
                f"ATR-based exits for {ticker}: ATR={atr:.4f}, "
                f"SL={levels['stop_loss_price']:.4f} (-{sl_pct:.2f}%), "
                f"TP={levels['take_profit_price']:.4f} (+{tp_pct:.2f}%), "
                f"R:R={levels['risk_reward_ratio']:.2f}"
            )

            return {
                **levels,
                "stop_loss_pct": sl_pct,
                "take_profit_pct": tp_pct,
                "method": "atr_based",
                "atr_value": atr,
                "atr_multiplier_sl": sl_multiplier,
                "atr_multiplier_tp": tp_multiplier,
            }

        except Exception as e:
            logger.error(f"Error calculating ATR-based exits for {ticker}: {e}")
            return {"stop_loss_price": None, "take_profit_price": None}

    def _calculate_atr(self, hist_data, period: int = 14) -> float | None:
        """
        Calculate Average True Range (ATR).

        Args:
            hist_data: DataFrame with High, Low, Close columns
            period: ATR period (default 14 days)

        Returns:
            ATR value or None if calculation fails
        """
        try:
            # Ensure we have required columns
            if not all(col in hist_data.columns for col in ['High', 'Low', 'Close']):
                logger.warning("Missing required columns for ATR calculation")
                return None

            # One day without prices would leave the last average undefined
            hist_data = hist_data.dropna(subset=['High', 'Low', 'Close'])
            if len(hist_data) < period:
                return None

            # Calculate True Range components
            high_low = hist_data['High'] - hist_data['Low']
            high_close = abs(hist_data['High'] - hist_data['Close'].shift())
            low_close = abs(hist_data['Low'] - hist_data['Close'].shift())

            # True Range is the maximum of the three
            true_range = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)

            # ATR is the moving average of True Range
            atr = true_range.rolling(window=period).mean().iloc[-1]

            return float(atr) if not pd.isna(atr) else None

        except Exception as e:
            logger.error(f"Error in ATR calculation: {e}")
            return None

    def _calculate_risk_adjusted_exits(
        self,
        entry_price: float,
        direction: str,
        risk_score: float,
        confidence: float,
        horizon: str,
    ) -> dict:
        """
        Calculate risk-adjusted stop loss and take profit.

        Higher risk = tighter stops, lower risk = wider stops.
        """
        risk_config = self.sl_tp_config.get("risk_adjusted", {})

        base_sl_pct = risk_config.get("base_stop_loss_pct", 2.0)
        base_tp_pct = risk_config.get("base_take_profit_pct", 4.0)

        # Risk adjustment: High risk = tighter stops (0.5x), Low risk = wider stops (2.0x)
        min_multiplier = risk_config.get("risk_multiplier_min", 0.5)
        max_multiplier = risk_config.get("risk_multiplier_max", 2.0)

        # Invert risk score: high risk_score (0.8) -> tight stops (0.7x)
        # Low risk_score (0.2) -> wide stops (1.8x)
        risk_multiplier = max_multiplier - (risk_score * (max_multiplier - min_multiplier))

        # Confidence adjustment (optional)
        confidence_adj_enabled = risk_config.get("confidence_adjustment_enabled", True)
        if confidence_adj_enabled:
            confidence_factor = risk_config.get("confidence_adjustment_factor", 0.2)
            # High confidence = slightly wider stops
            confidence_adjustment = 1.0 + (confidence - 0.5) * confidence_factor
            risk_multiplier *= confidence_adjustment

        # Calculate adjusted percentages
        sl_pct = base_sl_pct * risk_multiplier
        tp_pct = base_tp_pct * risk_multiplier

        # Horizon adjustment - longer horizon = wider stops
        horizon_multipliers = {"1d": 0.7, "5d": 1.0, "20d": 1.5}
        horizon_mult = horizon_multipliers.get(horizon, 1.0)
        sl_pct *= horizon_mult
        tp_pct *= horizon_mult

        levels = _percent_levels(entry_price, direction, sl_pct, tp_pct)

        logger.info(
            f"Risk-adjusted exits: Entry=${entry_price:.4f}, "
            f"Risk={risk_score:.2f}, Conf={confidence:.2f}, "
            f"SL={levels['stop_loss_price']:.4f} (-{sl_pct:.2f}%), "
            f"TP={levels['take_profit_price']:.4f} (+{tp_pct:.2f}%), "
            f"R:R={levels['risk_reward_ratio']:.2f}"
        )

        return {
            **levels,
            "stop_loss_pct": sl_pct,
            "take_profit_pct": tp_pct,
            "method": "risk_adjusted",
            "risk_multiplier": risk_multiplier,
            "confidence_adjustment": confidence_adjustment if confidence_adj_enabled else 1.0,
        }

    def _calculate_percentage_based_exits(
        self,
        entry_price: float,
        direction: str,
        horizon: str,
    ) -> dict:
        """
        Calculate simple percentage-based stop loss and take profit.

        Fallback method when other methods are unavailable.
        """
        pct_config = self.sl_tp_config.get("percentage_based", {})

        # Check for horizon-specific settings
        by_horizon = pct_config.get("by_horizon", {})
        horizon_settings = by_horizon.get(horizon, {})

        if horizon_settings:
            sl_pct = horizon_settings.get("stop_loss_pct", 2.0)
            tp_pct = horizon_settings.get("take_profit_pct", 4.0)
        else:
            sl_pct = pct_config.get("default_stop_loss_pct", 2.0)
            tp_pct = pct_config.get("default_take_profit_pct", 4.0)

        levels = _percent_levels(entry_price, direction, sl_pct, tp_pct)

        return {
            **levels,
            "stop_loss_pct": sl_pct,
            "take_profit_pct": tp_pct,
            "method": "percentage_based",
        }

    def _apply_penny_stock_adjustments(
        self, result: dict, entry_price: float, price_usd: float | None = None
    ) -> dict:
        """
        Apply special adjustments for penny stocks.

        Penny stocks need wider stops due to higher volatility and wider spreads.
        """
        penny_config = self.sl_tp_config.get("penny_stock_adjustments", {})

        if not penny_config.get("enabled", True):
            return result

        is_ultra_penny = self._is_ultra_penny_stock(entry_price if price_usd is None else price_usd)

        # Get multiplier
        if is_ultra_penny:
            multiplier = penny_config.get("ultra_penny_multiplier", 2.0)
        else:
            multiplier = penny_config.get("penny_stock_multiplier", 1.5)

        # Apply multiplier to percentages
        result["stop_loss_pct"] = result.get("stop_loss_pct", 2.0) * multiplier
        result["take_profit_pct"] = result.get("take_profit_pct", 4.0) * multiplier

        # Enforce min/max limits
        min_sl = penny_config.get("min_stop_loss_pct", 5.0)
        max_sl = penny_config.get("max_stop_loss_pct", 15.0)

        result["stop_loss_pct"] = max(min_sl, min(max_sl, result["stop_loss_pct"]))

        # Recalculate prices
        sl_distance = entry_price * (result["stop_loss_pct"] / 100)
        tp_distance = entry_price * (result["take_profit_pct"] / 100)

        # Direction is encoded in the sign of the existing calculation
        if result.get("stop_loss_price", 0) < entry_price:
            # Long position
            result["stop_loss_price"] = entry_price - sl_distance
            result["take_profit_price"] = entry_price + tp_distance
        else:
            # Short position
            result["stop_loss_price"] = entry_price + sl_distance
            result["take_profit_price"] = entry_price - tp_distance

        # Wide targets on a short can pass zero; keep both levels tradeable
        floor = entry_price * LOWEST_LEVEL_PCT / 100
        result["stop_loss_price"] = max(result["stop_loss_price"], floor)
        result["take_profit_price"] = max(result["take_profit_price"], floor)

        # Recalculate risk/reward
        result["risk_reward_ratio"] = _risk_reward_ratio(
            entry_price, result["stop_loss_price"], result["take_profit_price"]
        )

        result["penny_stock_adjusted"] = True
        result["penny_stock_multiplier"] = multiplier

        logger.info(
            f"Applied penny stock adjustment: multiplier={multiplier:.1f}x, "
            f"SL={result['stop_loss_pct']:.2f}%, TP={result['take_profit_pct']:.2f}%"
        )

        return result

    def _calculate_trailing_stop(
        self,
        entry_price: float,
        direction: str,
        stop_loss_pct: float | None,
    ) -> float | None:
        """
        Calculate the initial trailing stop price.

        The trailing stop only starts trailing once the position reaches
        ``activation_profit_pct``; until then the hard stop loss governs. The
        initial level is therefore anchored at the activation price minus the
        trail distance, never tighter than the stop loss itself - a trailing
        stop placed inside the stop loss would always trigger first and make
        the configured stop loss unreachable.
        """
        trailing_config = self.sl_tp_config.get("trailing_stop", {})

        if not trailing_config.get("enabled", True):
            return None

        trail_distance_pct = trailing_config.get("trail_distance_pct", 1.5)
        activation_profit_pct = trailing_config.get("activation_profit_pct", 0.0)

        # Distance from entry at which the trail first sits, expressed as a
        # signed percentage move against the position.
        offset_pct = trail_distance_pct - activation_profit_pct

        # Never place the trail beyond the hard stop: that would widen risk.
        if stop_loss_pct is not None:
            offset_pct = min(offset_pct, stop_loss_pct)

        offset = entry_price * (offset_pct / 100)

        if direction == "down":
            trailing_stop = entry_price + offset
        else:  # up or flat - both are modelled as long positions
            trailing_stop = entry_price - offset

        return max(trailing_stop, entry_price * 0.01)

    def _is_penny_stock(self, price: float) -> bool:
        """Check if stock is a penny stock (< $1.00)."""
        return is_penny_stock(self.config, price)

    def _is_ultra_penny_stock(self, price: float) -> bool:
        """Check if stock is ultra-penny (< $0.001)."""
        return is_ultra_penny_stock(self.config, price)

    def _get_empty_exit_strategy(self) -> dict:
        """Return empty exit strategy when calculation is not possible."""
        return {
            "stop_loss_price": None,
            "stop_loss_pct": None,
            "take_profit_price": None,
            "take_profit_pct": None,
            "risk_reward_ratio": None,
            "trailing_stop_price": None,
            "method": "none",
            "exit_strategy_metadata": {}
        }
