"""Trading simulation engine that converts predictions into trade decisions."""
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.analysis import MarketRegime
from src.models.database import get_scoped_session
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.trading_simulation import TradingSimulation
from src.services.entity_queries import priced_entity_ids
from src.services.horizon_outcomes import (
    HORIZON_SESSIONS,
    SESSION_CLOSE,
    entry_position,
    forward_return,
    naive_utc,
    normalize_daily_bars,
)
from src.services.market_data import MINOR_UNITS, MarketDataProvider, period_covering
from src.services.market_regime import latest_regime
from src.services.prediction_performance_service import PredictionPerformanceService
from src.simulations.exit_strategy import ATR_HISTORY_PERIOD, ExitStrategyCalculator
from src.simulations.penny_stocks import (
    DEFAULT_MIN_VALID_PRICE_USD,
    DEFAULT_PENNY_THRESHOLD_USD,
    DEFAULT_ULTRA_PENNY_THRESHOLD_USD,
)
from src.simulations.risk_calculations import (
    RiskCalculator,
    RiskInputs,
    configured_weights,
    risk_position_factor,
)
from src.simulations.transaction_costs import TransactionCostModel
from src.utils.json_helpers import clean_numpy_types, ensure_dict, ensure_list, to_python_type
from src.utils.prediction_math import (
    get_actual_direction,
    get_expected_return_pct,
    get_predicted_direction,
)

logger = logging.getLogger(__name__)


# Horizons a simulation trades on any news, and the kinds of report that also
# justify a longer one
ALWAYS_TRADED_HORIZONS = ("1d",)
LONGER_HORIZON_EVENT_TYPES = ("earnings", "guidance")

# Portfolio and position the simulation assumes before the risk adjustment
ASSUMED_PORTFOLIO_USD = 5000
BASELINE_POSITION_USD = 250

# Sessions of an average volume, as in the quotes of Yahoo, and calendar days that surely contain them
VOLUME_SESSIONS = 63
DAYS_BEFORE_ENTRY = 110


@dataclass(frozen=True)
class PastEntry:
    """What was known when a trade that has ended meanwhile was opened."""
    snapshot: dict  # like a live quote, with the exchange rate of that day as "usd_rate"
    bars: pd.DataFrame  # the sessions before the entry

    def get_historical_data(self, ticker: str, period: str = "", interval: str = "1d") -> pd.DataFrame:
        """Takes the place of the provider for the exit levels, which need the volatility before the entry."""
        return self.bars


class TradingSimulationEngine(TransactionCostModel):
    """Simulate trades based on predictions and risk framework."""

    MIN_CONFIDENCE = 0.55
    MIN_EXPECTED_RETURN_PCT = 0.75
    MAX_RISK_SCORE = 0.65
    MAX_COST_RATIO = 0.70

    def __init__(
        self,
        market_data_provider: MarketDataProvider | None = None,
        performance_service: PredictionPerformanceService | None = None,
        risk_calculator: RiskCalculator | None = None,
        config_path: str | None = None,
    ):
        # Use shared market_data instance by default to centralize rate limiting
        from src.services.market_data import market_data as _global_market_data
        self.market_data_provider = market_data_provider or _global_market_data
        self.performance_service = performance_service or PredictionPerformanceService()
        self._market_cache: dict[str, dict] = {}
        self._market_cache_ttl = timedelta(minutes=10)

        # Load simulation parameters from config
        self.config = self._load_config(config_path)
        self._update_thresholds_from_config()
        self.risk_calculator = risk_calculator or RiskCalculator(weights=configured_weights(self.config))

        # Initialize exit strategy calculator
        self.exit_calculator = ExitStrategyCalculator(config=self.config)

    def _load_config(self, config_path: str | None = None) -> dict:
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
            return self._get_default_config()
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in config file: {e}, using defaults")
            return self._get_default_config()

    def _get_default_config(self) -> dict:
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

    def _update_thresholds_from_config(self):
        """Update decision thresholds from loaded config."""
        # Costs depend on the size of the position: the minimum commission is
        # 40 bps of 250 USD and 2 bps of 5,000 USD. Both values should match
        # the capital entered on the Simulations tab, which only the browser knows.
        constraints = self.config.get("position_constraints", {})
        self.portfolio_usd = constraints.get("assumed_portfolio_usd", ASSUMED_PORTFOLIO_USD)
        self.baseline_position_usd = constraints.get(
            "baseline_position_usd",
            self.portfolio_usd * BASELINE_POSITION_USD / ASSUMED_PORTFOLIO_USD,
        )

        thresholds = self.config.get("decision_thresholds", {})
        self.MIN_CONFIDENCE = thresholds.get("min_confidence", self.MIN_CONFIDENCE)
        self.MIN_EXPECTED_RETURN_PCT = thresholds.get("min_expected_return_pct", self.MIN_EXPECTED_RETURN_PCT)
        self.MAX_RISK_SCORE = thresholds.get("max_risk_score", self.MAX_RISK_SCORE)
        self.MAX_COST_RATIO = thresholds.get("max_cost_ratio", self.MAX_COST_RATIO)

    def _get_expected_return_pct(self, prediction: Prediction) -> float:
        """Expected return as a percentage (2.0 means +2%)."""
        return get_expected_return_pct(prediction)

    def _get_predicted_direction(self, prediction: Prediction) -> str:
        """Most likely direction for this prediction."""
        return get_predicted_direction(prediction)

    def _get_latest_regime(self, db: Session, as_of: datetime | None = None) -> MarketRegime | None:
        return latest_regime(db, as_of)

    def _regime_liquidity_stress(self, regime: MarketRegime | None) -> float:
        if not regime or not isinstance(regime.regime, dict):
            return 0.5
        liquidity = (regime.regime.get("liquidity") or "normal").lower()
        if liquidity == "stressed":
            return 0.8
        if liquidity == "abundant":
            return 0.2
        return 0.5

    def _get_market_snapshot(self, ticker: str) -> dict | None:
        now = datetime.now(UTC)
        cached = self._market_cache.get(ticker)
        if cached and now - cached["timestamp"] <= self._market_cache_ttl:
            return cached["data"]

        data = self.market_data_provider.get_live_price(ticker)
        if not data:
            return None

        self._market_cache[ticker] = {"timestamp": now, "data": data}
        return data

    def _daily_bars(self, symbol: str, since: datetime) -> pd.DataFrame | None:
        """Daily bars that begin long enough before ``since`` for averages."""
        days = (datetime.now(UTC) - since).days + DAYS_BEFORE_ENTRY
        return normalize_daily_bars(self.market_data_provider.get_historical_data(
            symbol, period=period_covering(days), interval="1d"))

    def _past_entry(self, prediction: Prediction, known_to_have_ended: bool) -> tuple[bool, PastEntry | None]:
        """Whether the horizon of a prediction is over, and then the entry its return counts from.

        The entry is None if prices are missing. Such a trade must not be opened at
        today's price, which has nothing to do with its result.
        """
        sessions, made_at = HORIZON_SESSIONS.get(prediction.horizon), getattr(prediction, "created_at", None)
        if sessions is None or made_at is None:
            return known_to_have_ended, None
        made_at = made_at if made_at.tzinfo else made_at.replace(tzinfo=UTC)
        # A session never takes less than a calendar day, so new predictions need no download
        if not known_to_have_ended and datetime.now(UTC) - made_at < timedelta(days=sessions):
            return False, None

        bars = self._daily_bars(prediction.entity_id, made_at)
        if bars is None:
            return True, None  # it may be over, so today's price could be the wrong one
        position = entry_position(bars, made_at)
        last = position + sessions
        if last >= len(bars) or bars.index[last] + SESSION_CLOSE > naive_utc(datetime.now(UTC)):
            return known_to_have_ended, None
        if forward_return(bars, made_at, sessions) is None:
            return True, None  # the last session has closed, but its price is not final yet
        quote = self._get_market_snapshot(prediction.entity_id)  # only it knows the currency
        if position == 0 or not quote:
            return True, None

        before, entered_at = bars.iloc[:position], bars.index[position] + SESSION_CLOSE
        price, previous = float(bars["Close"].iloc[position]), float(before["Close"].iloc[-1])
        volume = before["Volume"].tail(VOLUME_SESSIONS).mean() if "Volume" in before else None
        currency = quote.get("currency") or "USD"
        return True, PastEntry({
            "price": price,
            "currency": quote.get("currency"),
            "usd_rate": self._past_usd_rate(MINOR_UNITS.get(currency, currency), made_at),
            "change_percent": (price / previous - 1) * 100 if previous > 0 else None,
            "average_volume": None if volume is None or pd.isna(volume) else float(volume),
            "timestamp": entered_at.to_pydatetime().replace(tzinfo=UTC),
        }, before)

    def _past_usd_rate(self, currency: str, at: datetime) -> float | None:
        if currency == "USD":
            return 1.0
        rates = self._daily_bars(f"{currency}USD=X", at)
        position = 0 if rates is None else entry_position(rates, at)
        return float(rates["Close"].iloc[position - 1]) if position else None

    def _price_in_usd(self, snapshot: dict | None) -> float | None:
        """Price of a quote in USD, in which the costs and limits are; None without an exchange rate."""
        price, currency = (snapshot or {}).get("price") or 0.0, (snapshot or {}).get("currency") or "USD"
        if currency in MINOR_UNITS:
            price, currency = price / 100, MINOR_UNITS[currency]
        if currency == "USD":
            return price
        if "usd_rate" in snapshot:
            rate = snapshot["usd_rate"]
        else:
            rate = (self._get_market_snapshot(f"{currency}USD=X") or {}).get("price")
        return price * rate if rate else None

    def _calculate_decision(
        self,
        predicted_direction: str,
        expected_return_pct: float,
        confidence: float,
        risk_score: float,
        cost_ratio: float,
        position_constraints: dict | None = None,
    ) -> tuple[str, dict]:
        """
        Calculate trading decision with position sizing constraints.

        Returns:
            Tuple of (decision, constraint_info)
        """
        constraint_info = {
            "blocked_by": [],
            "position_size_ok": True,
            "liquidity_ok": True,
            "risk_ok": True
        }

        # Standard decision thresholds
        if confidence < self.MIN_CONFIDENCE:
            constraint_info["blocked_by"].append(f"confidence ({confidence:.2%} < {self.MIN_CONFIDENCE:.2%})")
            return "hold", constraint_info

        if abs(expected_return_pct) < self.MIN_EXPECTED_RETURN_PCT:
            constraint_info["blocked_by"].append(f"expected_return ({abs(expected_return_pct):.2f}% < {self.MIN_EXPECTED_RETURN_PCT:.2f}%)")
            return "hold", constraint_info

        if risk_score is not None and risk_score > self.MAX_RISK_SCORE:
            constraint_info["blocked_by"].append(f"risk_score ({risk_score:.2f} > {self.MAX_RISK_SCORE:.2f})")
            constraint_info["risk_ok"] = False
            return "hold", constraint_info
        elif risk_score is None:
            # Missing risk score - treat as conservative hold
            constraint_info["blocked_by"].append("risk_score (N/A)")
            constraint_info["risk_ok"] = False
            return "hold", constraint_info

        if cost_ratio > self.MAX_COST_RATIO:
            constraint_info["blocked_by"].append(f"cost_ratio ({cost_ratio:.2f} > {self.MAX_COST_RATIO:.2f})")
            return "hold", constraint_info

        # Position sizing constraints (if provided)
        if position_constraints:
            position_size_pct = position_constraints.get("position_size_pct", 0)
            max_position_size = self.config.get("position_constraints", {}).get("max_position_size_pct", 10.0)

            if position_size_pct > max_position_size:
                constraint_info["blocked_by"].append(f"position_size ({position_size_pct:.1f}% > {max_position_size:.1f}%)")
                constraint_info["position_size_ok"] = False
                return "hold", constraint_info

            # Liquidity constraints
            daily_volume_usd = position_constraints.get("daily_volume_usd", 0)
            min_liquidity = self.config.get("position_constraints", {}).get("min_liquidity_usd", 100000)

            if daily_volume_usd > 0 and daily_volume_usd < min_liquidity:
                constraint_info["blocked_by"].append(f"liquidity (${daily_volume_usd:,.0f} < ${min_liquidity:,.0f})")
                constraint_info["liquidity_ok"] = False
                return "hold", constraint_info

        # All constraints passed - make direction-based decision
        if predicted_direction == "up" and expected_return_pct > 0:
            return "buy", constraint_info
        if predicted_direction == "down" and expected_return_pct < 0:
            return "sell", constraint_info

        return "hold", constraint_info

    def _horizon_is_traded(self, db: Session, prediction: Prediction) -> bool:
        """Whether a call over this horizon is acted on, or only observed.

        News predicts returns for a session or two. Beyond that the evidence
        is limited to reports that prices keep drifting after, such as earnings.
        """
        thresholds = self.config.get("decision_thresholds", {})
        if prediction.horizon in thresholds.get("always_traded_horizons", ALWAYS_TRADED_HORIZONS):
            return True
        news_ids = ensure_list(getattr(prediction, "related_news_ids", None), [])
        if not news_ids:
            return False
        event_types = db.scalars(
            select(ProcessedNews.event_type).where(ProcessedNews.news_id.in_(news_ids))
        ).all()
        drifting = thresholds.get("longer_horizon_event_types", LONGER_HORIZON_EVENT_TYPES)
        return any(event_type in drifting for event_type in event_types)

    def _resolve_actual_return(
        self,
        db: Session,
        prediction: Prediction,
        entity: Entity,
    ) -> tuple[dict | None, float | None]:
        """
        Resolve the actual return for a prediction.

        The return over the prediction's horizon wins once it is known. Until
        then the return so far is used: live, or as last saved.

        Returns:
            Tuple of (performance dict or None, actual return pct or None)
        """
        outcome = db.scalar(select(PredictionOutcome).where(
            PredictionOutcome.prediction_id == prediction.prediction_id
        ).limit(1))
        if outcome and outcome.horizon_return is not None:
            return {
                "actual_direction": get_actual_direction(outcome.horizon_return, prediction),
                "horizon_ended": True,
            }, outcome.horizon_return

        performance = self.performance_service.get_prediction_performance(prediction, entity)
        actual_return_pct = performance.get("total_return_pct") if performance else None

        if actual_return_pct is None:
            if outcome and outcome.actual_return is not None:
                actual_return_pct = outcome.actual_return
                logger.info(f"Using saved PredictionOutcome for {entity.entity_id}: {actual_return_pct:.2f}%")
            else:
                logger.warning(f"No actual return data available for {entity.entity_id} (prediction {prediction.prediction_id})")

        return performance, actual_return_pct

    def _reset_simulation_for_invalid_price(
        self,
        existing: TradingSimulation,
        prediction: Prediction,
        entity: Entity,
        price: float,
    ) -> TradingSimulation:
        """Clear an existing simulation's values when the market price is invalid or too small."""
        logger.warning(f"Invalid/too-small price for {entity.entity_id} ({price}) - clearing existing simulation values")
        existing.decision = "hold"
        existing.expected_return_pct = to_python_type(self._get_expected_return_pct(prediction))
        existing.actual_return_pct = None
        existing.divergence_pct = None
        existing.risk_score = None
        existing.confidence = to_python_type(prediction.confidence)
        existing.calibrated_confidence = to_python_type(prediction.calibrated_confidence)
        existing.transaction_cost_bps = 0.0
        existing.overnight_cost_bps = None
        existing.borrow_cost_bps = None
        existing.position_size_pct = 0.0
        existing.position_value_usd = 0.0
        existing.cost_breakdown = {}
        existing.risk_breakdown = {}
        # Exit levels were derived from a price we just rejected. Leaving them
        # in place showed a stale stop loss / take profit next to a cleared row.
        existing.stop_loss_price = None
        existing.stop_loss_pct = None
        existing.stop_loss_type = None
        existing.trailing_stop_price = None
        existing.take_profit_price = None
        existing.take_profit_pct = None
        existing.risk_reward_ratio = None
        existing.exit_strategy = {}
        existing.simulation_metadata = {"note": "skipped - invalid/too-small market price", "market_price": price}
        existing.created_at = datetime.now(UTC)
        return existing

    def simulate_prediction(
        self,
        db: Session,
        prediction: Prediction,
        entity: Entity,
        existing: TradingSimulation | None = None,
    ) -> TradingSimulation | None:
        """Create or update the simulation for one prediction.

        Args:
            existing: The stored simulation, when the caller has already looked
                it up. Saves a redundant query in batch runs; looked up here
                when omitted.
        """
        if not prediction or not entity:
            return None

        if existing is None:
            existing = self._find_simulation(db, prediction.prediction_id)

        predicted_direction = self._get_predicted_direction(prediction)
        expected_return_pct = self._get_expected_return_pct(prediction)
        # A calibrated confidence of 0.0 is a verdict, not a missing value
        confidence = prediction.calibrated_confidence
        if confidence is None:
            confidence = prediction.confidence or 0.0

        performance, actual_return_pct = self._resolve_actual_return(db, prediction, entity)

        # Calculate divergence only when actual data exists.
        # Don't default to expected - leave as None to indicate missing data.
        divergence_pct = None
        if actual_return_pct is not None:
            divergence_pct = expected_return_pct - actual_return_pct

        if existing and existing.decision and performance and performance.get("horizon_ended"):
            return self._finish_simulation(existing, actual_return_pct, divergence_pct)

        ended, past = self._past_entry(prediction, bool(performance and performance.get("horizon_ended")))
        if ended:
            if self._opening_quote(existing):
                # Only its result is missing; the rest would be worked out from today's market
                return existing if actual_return_pct is None else self._finish_simulation(
                    existing, actual_return_pct, divergence_pct)
            if past is None:
                logger.warning(f"Skipping simulation for {entity.entity_id}: no prices from the time of its prediction")
                return existing

        # Convert numpy types to Python native types for PostgreSQL compatibility
        actual_return_pct = to_python_type(actual_return_pct)
        divergence_pct = to_python_type(divergence_pct)
        expected_return_pct = to_python_type(expected_return_pct)
        confidence = to_python_type(confidence)

        regime = self._get_latest_regime(db, prediction.created_at) if past else self._get_latest_regime(db)
        volatility_regime = None
        regime_confidence = None
        if regime:
            volatility_regime = (regime.regime or {}).get("volatility")
            regime_confidence = (regime.regime_probabilities or {}).get("current_regime_confidence")

        market_snapshot = past.snapshot if past else self._get_market_snapshot(entity.entity_id)
        if market_snapshot is None and existing and existing.decision:
            # A failed download says nothing about the price. Treating it as an
            # invalid price replaced a stored trade with an empty "hold".
            existing.actual_return_pct = actual_return_pct
            if actual_return_pct is not None and existing.expected_return_pct is not None:
                existing.divergence_pct = existing.expected_return_pct - actual_return_pct
            return existing
        opened = self._opening_quote(existing)
        if opened and market_snapshot:
            market_snapshot = {**market_snapshot, **opened}

        price = (market_snapshot.get("price") or 0.0) if market_snapshot else 0.0
        # Today's volume grows during the session. Minutes after the open it
        # made every stock look illiquid, so the average comes first.
        daily_volume = (
            market_snapshot.get("average_volume") or market_snapshot.get("volume")
        ) if market_snapshot else None

        # Share counts, costs and limits are in USD; taken as dollars, 3,000 yen a share
        # made the commission vanish and every stock look liquid. Without an exchange
        # rate the price counts as it is, and the volume in USD is unknown.
        converted = self._price_in_usd(market_snapshot)
        price_usd = price if converted is None else converted

        # Calculate dynamic share count based on price (higher shares for ultra-pennies)
        shares = self._calculate_dynamic_shares(price_usd)
        if price_usd > 0 and not self._is_penny_stock(price_usd):
            # Costs belong to the position that is taken. A fixed share count
            # spread the minimum commission over 50,000 USD at 500 USD a share.
            shares = self.baseline_position_usd / price_usd

        total_cost_bps, cost_breakdown = self._estimate_costs_bps(
            price=price_usd,
            volatility_regime=volatility_regime,
            predicted_direction=predicted_direction,
            horizon=prediction.horizon,
            shares=shares,
            daily_volume=daily_volume
        )

        # If cost_breakdown is empty it means price was invalid or unavailable
        if not cost_breakdown:
            # If we already have an existing simulation, clear its values to avoid showing stale/absurd numbers
            if existing:
                return self._reset_simulation_for_invalid_price(existing, prediction, entity, price)

            logger.warning(f"Skipping simulation for {entity.entity_id}: invalid or missing market price ({price})")
            return None
        expected_return_bps = abs(expected_return_pct) * 100.0
        cost_ratio = total_cost_bps / expected_return_bps if expected_return_bps > 0 else 1.0

        # Calculate daily volume and initial metrics for risk calculation
        daily_volume_usd = daily_volume * converted if daily_volume and converted else 0

        # Risk of the unreduced position: a FIXED DOLLAR AMOUNT baseline (not fixed shares!)
        baseline_position_size_pct = (self.baseline_position_usd / self.portfolio_usd) * 100
        risk_result = self.risk_calculator.calculate(RiskInputs(
            model_uncertainty=1.0 - min(max(confidence, 0.0), 1.0),
            # Known only afterwards. Feeding it in let the outcome decide
            # position size, exit levels and the trade itself.
            divergence_pct=None,
            volatility_regime=volatility_regime,
            liquidity_stress=self._regime_liquidity_stress(regime),
            regime_confidence=regime_confidence,
            transaction_cost_ratio=min(max(cost_ratio, 0.0), 1.0),
            market_impact_bps=cost_breakdown.get("market_impact_bps", 0.0),
            correlation_breakdown=None,
            position_size_pct=baseline_position_size_pct,
            daily_volume_usd=daily_volume_usd,
        ))
        position_size_pct = self._risk_adjusted_size_pct(baseline_position_size_pct, risk_result["risk_score"])
        position_value = (self.portfolio_usd * position_size_pct) / 100

        # Convert numeric values to Python native types for PostgreSQL
        risk_score = to_python_type(risk_result["risk_score"])
        position_size_pct = to_python_type(position_size_pct)
        position_value = to_python_type(position_value)
        total_cost_bps = to_python_type(total_cost_bps)

        position_constraints = {
            "position_size_pct": position_size_pct,
            "daily_volume_usd": daily_volume_usd,
        }

        decision, constraint_info = self._calculate_decision(
            predicted_direction=predicted_direction,
            expected_return_pct=expected_return_pct,
            confidence=confidence,
            risk_score=risk_score,
            cost_ratio=cost_ratio,
            position_constraints=position_constraints,
        )

        if decision != "hold" and not self._horizon_is_traded(db, prediction):
            decision = "hold"
            constraint_info["blocked_by"].append(f"horizon ({prediction.horizon} without a report)")

        # Calculate exit strategy (stop loss and take profit)
        exit_strategy = self.exit_calculator.calculate_exit_levels(
            entry_price=price,
            direction=predicted_direction,
            volatility_regime=volatility_regime,
            risk_score=risk_score,
            confidence=confidence,
            horizon=prediction.horizon,
            market_data_provider=past or self.market_data_provider,
            ticker=entity.entity_id,
            price_usd=price_usd,
        )

        simulation_payload = {
            "predicted_direction": predicted_direction,
            "actual_direction": performance.get("actual_direction") if performance else None,
            "strategy_result": performance.get("strategy_result") if performance else None,
            "market_snapshot": {
                "price": price,
                "price_usd": price_usd if converted is not None else None,
                "currency": market_snapshot.get("currency") if market_snapshot else None,
                "change_percent": market_snapshot.get("change_percent") if market_snapshot else None,
                "timestamp": market_snapshot.get("timestamp").isoformat() if market_snapshot else None,
                "volume": daily_volume,
                "volume_usd": daily_volume_usd,
            },
            "position_info": {
                "shares": shares,
                "shares_base": self.DEFAULT_SHARES,
                "position_value_usd": position_value,
                "position_size_pct": position_size_pct,
                "baseline_position_size_pct": baseline_position_size_pct,
                "assumed_portfolio_value": self.portfolio_usd,
            },
            "constraints": constraint_info,
            "cost_details": {
                **cost_breakdown,
                "cost_ratio": cost_ratio,
                "expected_return_bps": expected_return_bps,
            },
            "penny_stock_info": self._penny_stock_info(price_usd, shares, cost_breakdown),
            "exit_strategy": exit_strategy.get("exit_strategy_metadata", {})
        }

        return self._store(db, prediction, existing, {
            "decision": decision,
            "expected_return_pct": expected_return_pct,
            "actual_return_pct": actual_return_pct,
            "divergence_pct": divergence_pct,
            "risk_score": risk_score,
            "confidence": confidence,
            "calibrated_confidence": to_python_type(prediction.calibrated_confidence),
            "transaction_cost_bps": total_cost_bps,
            "overnight_cost_bps": to_python_type(cost_breakdown.get("overnight_cost_bps")),
            "borrow_cost_bps": to_python_type(cost_breakdown.get("borrow_cost_bps")),
            "position_size_pct": position_size_pct,
            "position_value_usd": position_value,
            "cost_breakdown": clean_numpy_types(cost_breakdown),
            "risk_breakdown": clean_numpy_types(risk_result["components"]),
            **self._exit_columns(exit_strategy),
            "simulation_metadata": clean_numpy_types(simulation_payload),
            "created_at": existing.created_at if opened else datetime.now(UTC),
        })

    @staticmethod
    def _opening_quote(existing: TradingSimulation | None) -> dict | None:
        """Price and time at which a stored trade was opened, or None if there is none.

        Its result counts from the prediction. Simulated again at today's price, a
        running trade got an entry and exit levels that do not belong to that result.
        """
        if existing is None or not existing.decision or not existing.created_at:
            return None
        stored = ensure_dict(existing.simulation_metadata, {}).get("market_snapshot") or {}
        if not stored.get("price") or not stored.get("timestamp"):
            return None
        return {"price": stored["price"], "change_percent": stored.get("change_percent"),
                "timestamp": datetime.fromisoformat(stored["timestamp"])}

    @staticmethod
    def _finish_simulation(existing: TradingSimulation, actual_return_pct, divergence_pct) -> TradingSimulation:
        """Add the result to a finished trade and change nothing else.

        It is history: simulating it again would replace its decision and exit
        levels with ones based on today's price and regime.
        """
        existing.actual_return_pct = to_python_type(actual_return_pct)
        existing.divergence_pct = to_python_type(existing.expected_return_pct - actual_return_pct
                                                 if existing.expected_return_pct is not None
                                                 else divergence_pct)
        return existing

    def _risk_adjusted_size_pct(self, baseline_pct: float, risk_score: float) -> float:
        """Position size in percent of the portfolio: the higher the risk, the smaller."""
        max_position_pct = self.config.get("position_constraints", {}).get("max_position_size_pct", 10.0)
        return min(baseline_pct * risk_position_factor(risk_score), max_position_pct)

    def _penny_stock_info(self, price: float, shares: float, cost_breakdown: dict) -> dict:
        return {
            "is_penny_stock": self._is_penny_stock(price),
            "is_ultra_penny_stock": self._is_ultra_penny_stock(price),
            "price": price,
            "cost_method": cost_breakdown.get("cost_method", "standard"),
            "shares_used": shares,
            "shares_multiplier": shares / self.DEFAULT_SHARES if self.DEFAULT_SHARES > 0 else 1.0,
        }

    @staticmethod
    def _store(db: Session, prediction: Prediction, existing: TradingSimulation | None,
               values: dict) -> TradingSimulation:
        """Write the values to the existing simulation, or to a new one."""
        if existing:
            for name, value in values.items():
                setattr(existing, name, value)
            return existing

        simulation = TradingSimulation(
            prediction_id=prediction.prediction_id,
            entity_id=prediction.entity_id,
            horizon=prediction.horizon,
            **values,
        )
        db.add(simulation)
        return simulation

    @staticmethod
    def _exit_columns(exit_strategy: dict) -> dict:
        """Columns of the simulation that hold the stop loss and take profit."""
        numbers = ("stop_loss_price", "stop_loss_pct", "trailing_stop_price", "take_profit_price",
                   "take_profit_pct", "risk_reward_ratio")
        return {
            **{name: to_python_type(exit_strategy.get(name)) for name in numbers},
            "stop_loss_type": exit_strategy.get("method"),
            "exit_strategy": clean_numpy_types(exit_strategy),
        }

    @staticmethod
    def _empty_stats() -> dict:
        return {"processed": 0, "created": 0, "updated": 0, "skipped": 0, "errors": 0}

    def _simulate_all(self, db: Session, predictions: list[Prediction]) -> dict:
        """Simulate every prediction in ``predictions``, tallying the outcome.

        One prediction failing never aborts the batch; it is counted as an
        error and processing continues.
        """
        stats = self._empty_stats()

        entities = {entity.entity_id: entity for entity in db.scalars(select(Entity).where(
            Entity.entity_id.in_({prediction.entity_id for prediction in predictions})
        ))}
        simulations = {sim.prediction_id: sim for sim in db.scalars(select(TradingSimulation).where(
            TradingSimulation.prediction_id.in_([p.prediction_id for p in predictions])
        ))}

        # Otherwise every entity waits for its own download of quote and daily bars
        self.market_data_provider.warm_up(entities, period=ATR_HISTORY_PERIOD)

        for prediction in predictions:
            try:
                entity = entities.get(prediction.entity_id)
                if not entity:
                    logger.debug(
                        "No entity %s for prediction %s",
                        prediction.entity_id,
                        prediction.prediction_id,
                    )
                    stats["skipped"] += 1
                    continue

                existing = simulations.get(prediction.prediction_id)
                # Otherwise one row that the database refuses fails the whole batch
                with db.begin_nested():
                    simulation = self.simulate_prediction(db, prediction, entity, existing=existing)
                if not simulation:
                    logger.debug("Simulation skipped for prediction %s", prediction.prediction_id)
                    stats["skipped"] += 1
                    continue

                stats["processed"] += 1
                stats["updated" if existing else "created"] += 1
            except Exception as e:
                logger.error(
                    f"Error simulating prediction {prediction.prediction_id}: {e}",
                    exc_info=True,
                )
                stats["errors"] += 1

        return stats

    @staticmethod
    def _find_simulation(db: Session, prediction_id) -> TradingSimulation | None:
        """Return the stored simulation for a prediction, if any."""
        return db.scalar(select(TradingSimulation).where(
            TradingSimulation.prediction_id == prediction_id
        ).limit(1))

    def process_batch(self, limit: int = 50, lookback_days: int = 7) -> dict:
        """Simulate trades for recent predictions, and update those of the newest ones.

        Up to half of the batch goes to predictions without a simulation, for example
        because prices were unavailable. Newest first, they would never get a turn
        again. They are picked at random, so those without any price block no others.
        """
        recent = select(Prediction).where(
            Prediction.created_at >= datetime.now(UTC) - timedelta(days=lookback_days),
            Prediction.entity_id.in_(priced_entity_ids()),
        )
        simulated = select(TradingSimulation.simulation_id).where(
            TradingSimulation.prediction_id == Prediction.prediction_id
        ).exists()

        with get_scoped_session() as db:
            predictions = list(db.scalars(recent.where(~simulated).order_by(func.random()).limit(limit // 2)))
            predictions += db.scalars(
                recent.where(Prediction.prediction_id.not_in([p.prediction_id for p in predictions]))
                .order_by(Prediction.created_at.desc()).limit(limit - len(predictions))
            )

            if not predictions:
                return self._empty_stats()

            return self._simulate_all(db, predictions)

    def get_statistics(self) -> dict:
        """Get simulation statistics."""
        with get_scoped_session() as db:
            # One grouped scan instead of four full-table COUNTs.
            counts = dict(
                db.execute(
                    select(TradingSimulation.decision, func.count())
                    .group_by(TradingSimulation.decision)
                ).all()
            )

            return {
                "total_simulations": sum(counts.values()),
                "buys": counts.get("buy", 0),
                "sells": counts.get("sell", 0),
                "holds": counts.get("hold", 0),
            }

    def delete_simulation(self, simulation_id: str) -> bool:
        """Delete a simulation by ID."""
        try:
            with get_scoped_session() as db:
                simulation = db.scalar(select(TradingSimulation).where(
                    TradingSimulation.simulation_id == simulation_id
                ).limit(1))
                if simulation:
                    db.delete(simulation)
                    db.commit()
                    logger.info(f"Deleted simulation {simulation_id}")
                    return True
                logger.warning(f"Simulation {simulation_id} not found")
                return False
        except Exception as e:
            logger.error(f"Error deleting simulation {simulation_id}: {e}")
            return False

    def refresh_simulation(self, simulation_id: str) -> bool:
        """Refresh/recalculate a simulation by ID."""
        try:
            with get_scoped_session() as db:
                simulation = db.scalar(select(TradingSimulation).where(
                    TradingSimulation.simulation_id == simulation_id
                ).limit(1))
                if not simulation:
                    logger.warning(f"Simulation {simulation_id} not found")
                    return False

                prediction = db.scalar(select(Prediction).where(
                    Prediction.prediction_id == simulation.prediction_id
                ).limit(1))
                if not prediction:
                    logger.warning(f"Prediction {simulation.prediction_id} not found")
                    return False

                entity = db.scalar(select(Entity).where(
                    Entity.entity_id == prediction.entity_id
                ).limit(1))
                if not entity:
                    logger.warning(f"Entity {prediction.entity_id} not found")
                    return False

                # Recalculate the simulation
                self.simulate_prediction(db, prediction, entity)
                db.commit()
                logger.info(f"Refreshed simulation {simulation_id}")
                return True
        except Exception as e:
            logger.error(f"Error refreshing simulation {simulation_id}: {e}")
            return False

    def create_simulations_from_predictions(
        self,
        prediction_ids: list[str] | None = None,
        entity_filter: list[str] | None = None,
        horizon_filter: str | None = None,
        date_range: tuple[datetime, datetime] | None = None,
        limit: int = 100,
    ) -> dict:
        """Create simulations from specific predictions or filters."""
        with get_scoped_session() as db:
            stmt = select(Prediction)

            if prediction_ids:
                stmt = stmt.where(Prediction.prediction_id.in_(prediction_ids))
            else:
                if entity_filter:
                    stmt = stmt.where(Prediction.entity_id.in_(entity_filter))
                    logger.info(f"Filtering by entities: {entity_filter}")
                if horizon_filter and horizon_filter != "all":
                    stmt = stmt.where(Prediction.horizon == horizon_filter)
                    logger.info(f"Filtering by horizon: {horizon_filter}")
                if date_range and len(date_range) == 2:
                    start, end = date_range
                    if start:
                        stmt = stmt.where(Prediction.created_at >= start)
                    if end:
                        stmt = stmt.where(Prediction.created_at <= end)
                    logger.info(f"Filtering by date range: {start} to {end}")

            predictions = db.scalars(stmt.order_by(Prediction.created_at.desc()).limit(limit)).all()

            logger.info(f"Found {len(predictions)} predictions matching filters (limit: {limit})")

            if not predictions:
                logger.warning("No predictions found matching the filters")
                return self._empty_stats()

            # get_scoped_session() commits on clean exit, so no commit here.
            return self._simulate_all(db, predictions)
