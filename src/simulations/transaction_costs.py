"""Transaction costs of simulated trades, in basis points of the position."""
import logging

from src.simulations.penny_stocks import (
    is_penny_stock,
    is_ultra_penny_stock,
    min_valid_price,
    penny_config,
)
from src.simulations.risk_calculations import TRADES_PER_POSITION

logger = logging.getLogger(__name__)

# Calendar days a position is held. Horizons count trading sessions, while
# financing and borrow costs also accrue over the weekend.
HOLDING_DAYS = {"1d": 1, "5d": 7, "20d": 28}


class TransactionCostModel:
    """Cost estimates from the ``cost_parameters`` and ``penny_stock_handling`` settings."""

    DEFAULT_SHARES = 100

    config: dict

    def _is_penny_stock(self, price: float) -> bool:
        """Check if a stock qualifies as a penny stock based on configuration."""
        return is_penny_stock(self.config, price)

    def _is_ultra_penny_stock(self, price: float) -> bool:
        """Check if a stock qualifies as an ultra-penny stock (< $0.001)."""
        return is_ultra_penny_stock(self.config, price)

    def _calculate_dynamic_shares(self, price: float, base_shares: int | None = None) -> int:
        """
        Calculate appropriate number of shares based on price to achieve realistic position sizes.

        For ultra-penny stocks (< $0.001), use much higher share counts to ensure
        minimum position value is reasonable.

        Args:
            price: Current price per share
            base_shares: Base number of shares (default: DEFAULT_SHARES)

        Returns:
            Adjusted number of shares
        """
        if base_shares is None:
            base_shares = self.DEFAULT_SHARES

        if price <= 0:
            return base_shares

        penny_cfg = penny_config(self.config)

        # Ultra-penny stocks: scale up shares to achieve minimum position value
        if self._is_ultra_penny_stock(price):
            targets = penny_cfg.get("position_value_targets", {}).get("ultra_penny", {})
            target_position_value = targets.get("min_position_value_usd", 10.0)

            # Calculate shares needed to reach target position value
            shares_needed = int(target_position_value / price)

            # Cap at reasonable maximum (e.g., 10 million shares)
            max_shares = 10_000_000
            shares = min(shares_needed, max_shares)

            logger.info(f"Ultra-penny stock (${price:.6f}): using {shares:,} shares (target: ${shares * price:.2f} position)")
            return shares

        # Regular penny stocks: use moderate increase
        elif self._is_penny_stock(price):
            # For prices $0.001-$1.00, use modest multiplier
            multiplier = penny_cfg.get("penny_share_multiplier", 10)
            shares = base_shares * multiplier

            logger.info(f"Penny stock (${price:.4f}): using {shares:,} shares")
            return shares

        # Normal stocks: use base shares
        return base_shares

    def _commission_bps(self, price: float, shares: float) -> float:
        """Standard commission of opening and closing a position; each trade has a least amount."""
        commission = self.config.get("cost_parameters", {}).get("commission", {})
        amount = max(commission.get("per_share", 0.005) * shares, commission.get("min_commission", 1.0))
        return TRADES_PER_POSITION * amount / (price * shares) * 10000

    def _estimate_penny_stock_costs(
        self,
        price: float,
        shares: int,
        cost_method: str,
        predicted_direction: str,
        horizon: str,
    ) -> tuple[float, dict]:
        """
        Estimate costs for penny stocks using alternative methods.

        Args:
            price: Current price per share
            shares: Number of shares to trade
            cost_method: Cost calculation method (per_share_only, flat_dollar, capped_bps)
            predicted_direction: Trade direction (for overnight/borrow costs)
            horizon: Prediction horizon (for time-based costs)

        Returns:
            Tuple of (total_bps, breakdown_dict with 'cost_method' field)
        """
        penny_cfg = penny_config(self.config)
        methods_config = penny_cfg.get("methods", {})

        position_value = price * shares
        if position_value <= 0:
            return 0.0, {"cost_method": "skipped_zero_value"}

        breakdown = {"cost_method": cost_method}

        if cost_method == "per_share_only":
            # Only use per-share commission, skip spread/slippage/etc
            method_config = methods_config.get("per_share_only", {})
            commission_per_share = method_config.get("commission_per_share", 0.005)
            min_commission = method_config.get("min_commission", 1.0)

            # For ultra-penny stocks with very high share counts, use only minimum commission
            # to avoid absurd costs (e.g., 100k shares * $0.005 = $500 is unrealistic)
            if shares > 10000:  # Ultra-high share count
                total_commission = min_commission
                logger.info(f"Ultra-high share count ({shares:,}) - using min commission only: ${min_commission}")
            else:
                total_commission = max(commission_per_share * shares, min_commission)

            commission_bps = TRADES_PER_POSITION * total_commission / position_value * 10000

            # Add overnight and borrow costs (still relevant for penny stocks)
            overnight_bps = self._calculate_overnight_costs(predicted_direction, horizon)
            borrow_bps = self._calculate_borrow_costs(predicted_direction, horizon)

            total_bps = commission_bps + overnight_bps + borrow_bps

            breakdown.update({
                "commission_bps": round(commission_bps, 3),
                "spread_bps": 0.0,
                "slippage_bps": 0.0,
                "market_impact_bps": 0.0,
                "overnight_cost_bps": round(overnight_bps, 3),
                "borrow_cost_bps": round(borrow_bps, 3),
                "regulatory_bps": 0.0,
                "total_bps": round(total_bps, 3),
            })

        elif cost_method == "flat_dollar":
            # Use a flat dollar amount
            method_config = methods_config.get("flat_dollar", {})
            total_cost_usd = method_config.get("total_cost_usd", 5.0)

            total_bps = (total_cost_usd / position_value) * 10000

            breakdown.update({
                "commission_bps": 0.0,
                "spread_bps": 0.0,
                "slippage_bps": 0.0,
                "market_impact_bps": 0.0,
                "overnight_cost_bps": 0.0,
                "borrow_cost_bps": 0.0,
                "regulatory_bps": 0.0,
                "flat_cost_usd": total_cost_usd,
                "total_bps": round(total_bps, 3),
            })

        elif cost_method == "capped_bps":
            # Calculate normal BPS but cap at maximum
            method_config = methods_config.get("capped_bps", {})
            max_bps = method_config.get("max_bps", 1000)

            commission_bps = min(self._commission_bps(price, shares), max_bps / 2)

            # Simplified other costs for penny stocks
            spread_bps = min(20.0, max_bps / 10)
            slippage_bps = min(15.0, max_bps / 10)
            overnight_bps = self._calculate_overnight_costs(predicted_direction, horizon)
            borrow_bps = self._calculate_borrow_costs(predicted_direction, horizon)

            total_bps = min(
                commission_bps + spread_bps + slippage_bps + overnight_bps + borrow_bps,
                max_bps
            )

            breakdown.update({
                "commission_bps": round(commission_bps, 3),
                "spread_bps": round(spread_bps, 3),
                "slippage_bps": round(slippage_bps, 3),
                "market_impact_bps": 0.0,
                "overnight_cost_bps": round(overnight_bps, 3),
                "borrow_cost_bps": round(borrow_bps, 3),
                "regulatory_bps": 0.0,
                "max_bps_cap": max_bps,
                "total_bps": round(total_bps, 3),
            })
        else:
            # Fallback to per_share_only
            return self._estimate_penny_stock_costs(
                price, shares, "per_share_only", predicted_direction, horizon
            )

        # penny_stock_handling.max_cost_bps_cap is the config's declared ceiling
        # ("prevent unrealistic BPS calculations"), but only the capped_bps method
        # bounded its own total. per_share_only did not, so a $0.0001 share price
        # produced ~1,000,000 bps from the minimum commission alone. Apply the
        # ceiling to every method.
        max_cost_bps = penny_cfg.get("max_cost_bps_cap")
        if max_cost_bps is not None and total_bps > max_cost_bps:
            logger.warning(
                "Penny stock cost %.1f bps exceeds max_cost_bps_cap %s - capping",
                total_bps,
                max_cost_bps,
            )
            breakdown["uncapped_total_bps"] = round(total_bps, 3)
            breakdown["max_cost_bps_cap"] = max_cost_bps
            total_bps = float(max_cost_bps)
            breakdown["total_bps"] = total_bps

        return total_bps, breakdown

    def _estimate_costs_bps(
        self,
        price: float,
        volatility_regime: str,
        predicted_direction: str,
        horizon: str,
        shares: int = DEFAULT_SHARES,
        daily_volume: float | None = None,
    ) -> tuple[float, dict]:
        """
        Estimate comprehensive transaction costs in basis points.

        Args:
            price: Current price per share
            volatility_regime: Market volatility regime (low/medium/high/stressed)
            predicted_direction: Trade direction (up/down/flat) - affects overnight & borrow costs
            horizon: Prediction horizon (1d/5d/20d) - affects time-based costs
            shares: Number of shares to trade
            daily_volume: Average daily trading volume (for liquidity analysis)

        Returns:
            Tuple of (total_bps, breakdown_dict)
        """
        if price <= 0:
            return 0.0, {}

        # FIRST: Check for extremely small prices that are too cheap even for
        # penny stock handling - these are considered invalid/unreliable.
        # Same threshold the penny-stock classifiers use, so a price can never
        # be "too cheap to cost" and "a penny stock" at the same time.
        floor_price = min_valid_price(self.config)
        if price < floor_price:
            logger.warning(f"Price ${price:.6f} below min_valid_price_usd ${floor_price} - skipping cost estimation")
            return 0.0, {}

        # SECOND: Check if this is a penny stock (price between min_valid and threshold)
        # and use alternative cost calculation
        if self._is_penny_stock(price):
            cost_method = penny_config(self.config).get("cost_method", "per_share_only")
            logger.info(f"Penny stock detected (price: ${price:.4f}) - using '{cost_method}' cost method")
            return self._estimate_penny_stock_costs(
                price, shares, cost_method, predicted_direction, horizon
            )

        cost_params = self.config.get("cost_parameters", {})

        # 1. Commission costs
        commission_bps = self._commission_bps(price, shares)

        # 2. Spread costs (volatility-dependent)
        vol_key = (volatility_regime or "medium").lower()
        spread_config = cost_params.get("spread_bps", {})
        spread_bps = spread_config.get(f"{vol_key}_volatility", spread_config.get("medium_volatility", 8.0))

        # 3. Slippage costs
        slippage_config = cost_params.get("slippage_bps", {})
        if vol_key == "stressed":
            slippage_bps = slippage_config.get("stressed", 15.0)
        elif vol_key == "high":
            slippage_bps = slippage_config.get("high_volatility", 9.0)
        else:
            slippage_bps = slippage_config.get("normal", 5.0)

        # 4. Market impact (volume-aware if daily_volume provided)
        impact_bps = self._calculate_market_impact(price, shares, daily_volume, vol_key)

        # 5. Overnight financing costs (time-based, direction-dependent)
        overnight_bps = self._calculate_overnight_costs(predicted_direction, horizon)

        # 6. Short borrow costs (only for short positions)
        borrow_bps = self._calculate_borrow_costs(predicted_direction, horizon)

        # 7. Regulatory fees (SEC + FINRA)
        regulatory_config = cost_params.get("regulatory_fees", {})
        sec_fee_bps = regulatory_config.get("sec_fee_bps", 0.278)
        finra_fee_bps = regulatory_config.get("finra_taf_bps", 0.013)
        regulatory_bps = sec_fee_bps + finra_fee_bps

        # Total costs
        total_bps = (
            commission_bps +
            spread_bps +
            slippage_bps +
            impact_bps +
            overnight_bps +
            borrow_bps +
            regulatory_bps
        )

        breakdown = {
            "commission_bps": round(commission_bps, 3),
            "spread_bps": round(spread_bps, 3),
            "slippage_bps": round(slippage_bps, 3),
            "market_impact_bps": round(impact_bps, 3),
            "overnight_cost_bps": round(overnight_bps, 3),
            "borrow_cost_bps": round(borrow_bps, 3),
            "regulatory_bps": round(regulatory_bps, 3),
            "total_bps": round(total_bps, 3),
        }
        return total_bps, breakdown

    def _calculate_market_impact(
        self,
        price: float,
        shares: int,
        daily_volume: float | None,
        vol_regime: str
    ) -> float:
        """Calculate dynamic market impact based on order size vs daily volume."""
        impact_config = self.config.get("cost_parameters", {}).get("market_impact_bps", {})

        if daily_volume and daily_volume > 0:
            # Volume-aware calculation
            participation_pct = (shares / daily_volume) * 100
            volume_threshold = impact_config.get("volume_threshold_pct", 1.0)

            if participation_pct <= volume_threshold:
                return impact_config.get("small_order", 6.0)
            elif participation_pct <= volume_threshold * 3:
                return impact_config.get("medium_order", 12.0)
            else:
                # Large order - exponential penalty
                base_impact = impact_config.get("large_order", 25.0)
                # Add penalty for stressed vol
                stress_multiplier = 1.5 if vol_regime == "stressed" else 1.0
                return base_impact * stress_multiplier
        else:
            # Fallback to simple share-based calculation
            return impact_config.get("small_order", 6.0) if shares <= 100 else impact_config.get("medium_order", 12.0)

    def _calculate_overnight_costs(self, predicted_direction: str, horizon: str) -> float:
        """Calculate overnight financing fees based on holding period."""
        financing_config = self.config.get("cost_parameters", {}).get("overnight_financing", {})

        # Convert horizon to days
        horizon_days = HOLDING_DAYS.get(horizon, HOLDING_DAYS["5d"])

        # Direction determines if long or short position
        if predicted_direction == "down":
            # Short position - higher overnight costs
            cost_per_day = financing_config.get("short_position_bps_per_day", 1.4)
        else:
            # Long position (up or flat)
            cost_per_day = financing_config.get("long_position_bps_per_day", 1.1)

        return cost_per_day * horizon_days

    def _calculate_borrow_costs(self, predicted_direction: str, horizon: str) -> float:
        """Calculate short-selling borrow costs (only applies to short positions)."""
        if predicted_direction != "down":
            return 0.0  # No borrow costs for long positions

        borrow_config = self.config.get("cost_parameters", {}).get("short_borrow_costs", {})

        # Assume "easy to borrow" for most liquid stocks
        # In production, this should be determined by stock-specific data
        annual_pct = borrow_config.get("easy_to_borrow_annual_pct", 0.5)

        # Convert to bps for the holding period
        horizon_days = HOLDING_DAYS.get(horizon, HOLDING_DAYS["5d"])
        borrow_bps = (annual_pct / 100) * (horizon_days / 365) * 10000

        return borrow_bps
