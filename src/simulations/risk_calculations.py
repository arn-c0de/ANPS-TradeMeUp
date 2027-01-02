"""Risk score calculations for trading simulation decisions."""
import json
import logging
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    """Clamp a numeric value to a range."""
    return max(low, min(high, value))


def normalize_divergence(divergence_pct: float, max_divergence_pct: float) -> float:
    """Normalize divergence magnitude to 0-1 scale."""
    if max_divergence_pct <= 0:
        return 0.0
    return clamp(abs(divergence_pct) / max_divergence_pct)


def normalize_bps(value_bps: float, max_bps: float) -> float:
    """Normalize basis points magnitude to 0-1 scale."""
    if max_bps <= 0:
        return 0.0
    return clamp(abs(value_bps) / max_bps)


# Share of the baseline position that is kept at the highest risk
MIN_POSITION_FACTOR = 0.2


def risk_position_factor(risk_score: float) -> float:
    """Part of the baseline position a simulation keeps at this risk."""
    return max(MIN_POSITION_FACTOR, 1.0 - risk_score)


def baseline_position_size_pct(
    position_size_pct: float | None, risk_score: float | None, position_info: dict | None = None
) -> float | None:
    """Position size of a simulation before its risk adjustment, in percent.

    The stored size is already reduced by the risk. Whoever applies a risk
    adjustment of their own has to start from this value, or the risk counts twice.
    """
    stored = (position_info or {}).get("baseline_position_size_pct")
    if stored is not None:
        return stored
    if position_size_pct is None or risk_score is None:
        return position_size_pct
    return position_size_pct / risk_position_factor(risk_score)


@dataclass(frozen=True)
class Investment:
    """Amount a simulation suggests for a capital, and how it came about."""

    base_pct: float
    base_amount: float
    risk_factor: float
    amount: float


def size_investment(
    position_size_pct: float | None, risk_score: float | None, position_info: dict | None,
    capital: float, risk_adjustment: float,
) -> Investment | None:
    """Invest the unreduced position size, lowered by the user's own risk adjustment.

    The stored size is already reduced by the risk; with it as the base, the risk
    would be deducted twice. None if the size is unknown.
    """
    base_pct = baseline_position_size_pct(position_size_pct, risk_score, position_info)
    if base_pct is None:
        return None
    base_amount = capital * (base_pct / 100)
    risk_factor = 1.0 if risk_score is None else 1.0 - risk_score * risk_adjustment
    return Investment(base_pct, base_amount, risk_factor, base_amount * risk_factor)


# A position is opened and closed, and the broker charges for both
TRADES_PER_POSITION = 2


@lru_cache(maxsize=1)
def commission_rates() -> tuple[float, float]:
    """Commission per share and least commission per trade in USD, as configured."""
    path = Path(__file__).parents[2] / "config" / "simulation_params.json"
    try:
        commission = json.loads(path.read_text(encoding="utf-8"))["cost_parameters"]["commission"]
    except (OSError, ValueError, KeyError) as error:
        logger.warning("No commission in %s (%s), using defaults", path.name, type(error).__name__)
        commission = {}
    return commission.get("per_share", 0.005), commission.get("min_commission", 1.0)


def commission_bps_for(breakdown: dict | None, price: float | None, amount_usd: float | None) -> float | None:
    """Commission of a stored simulation if ``amount_usd`` were invested, for both trades, in basis points.

    The stored one belongs to the small position the engine assumes, where the least
    commission weighs much more than in a large one. None if it cannot be converted:
    cheap stocks have cost models of their own.
    """
    if not breakdown or "cost_method" in breakdown or breakdown.get("commission_bps") is None:
        return None
    if not price or price <= 0 or not amount_usd or amount_usd <= 0:
        return None
    per_share, least = commission_rates()
    return TRADES_PER_POSITION * max(per_share * amount_usd / price, least) / amount_usd * 10_000


def costs_for_amount(
    cost_bps: float | None, breakdown: dict, price_usd: float | None, amount_usd: float | None,
) -> tuple[float | None, dict, bool]:
    """Stored costs and their breakdown with the commission for ``amount_usd``, and whether it could be converted."""
    commission_bps = commission_bps_for(breakdown, price_usd, amount_usd)
    if cost_bps is None or commission_bps is None:
        return cost_bps, breakdown, False
    return (cost_bps + commission_bps - breakdown["commission_bps"],
            {**breakdown, "commission_bps": commission_bps}, True)


VOLATILITY_RISK_MAP = {
    "low": 0.25,
    "medium": 0.50,
    "high": 0.80,
    "stressed": 0.85,
    "unknown": 0.50,
}


DEFAULT_WEIGHTS = {
    "model_uncertainty": 0.18,
    "divergence_magnitude": 0.18,
    "volatility_regime": 0.13,
    "liquidity_stress": 0.10,
    "regime_instability": 0.10,
    "transaction_cost": 0.09,
    "market_impact": 0.09,
    "correlation_breakdown": 0.05,
    "position_concentration": 0.05,
    "liquidity_constraint": 0.03,
}


def configured_weights(config: dict) -> dict[str, float]:
    """Weights from ``risk_weights`` in the settings; DEFAULT_WEIGHTS for what is missing or no weight."""
    configured = config.get("risk_weights") or {}
    weights = dict(DEFAULT_WEIGHTS)
    for key in DEFAULT_WEIGHTS.keys() & configured.keys():
        value = configured[key]
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < math.inf:
            weights[key] = float(value)
        else:
            logger.warning("risk_weights.%s is not a weight, using %s", key, weights[key])
    return weights


@dataclass(frozen=True)
class RiskInputs:
    """Inputs required for risk score calculation."""

    model_uncertainty: float
    divergence_pct: float | None  # None before the outcome is known
    volatility_regime: str | None = None
    liquidity_stress: float | None = None
    regime_confidence: float | None = None
    transaction_cost_ratio: float | None = None
    market_impact_bps: float | None = None
    correlation_breakdown: float | None = None
    position_size_pct: float | None = None
    daily_volume_usd: float | None = None


class RiskCalculator:
    """Calculate composite risk scores based on framework components."""

    def __init__(
        self,
        weights: dict[str, float] | None = None,
        max_divergence_pct: float = 10.0,
        max_impact_bps: float = 50.0,
    ):
        self.weights = weights or DEFAULT_WEIGHTS
        self.max_divergence_pct = max_divergence_pct
        self.max_impact_bps = max_impact_bps

    def calculate(self, inputs: RiskInputs) -> dict:
        """Calculate risk score and component breakdown."""
        volatility_key = (inputs.volatility_regime or "unknown").lower()
        volatility_score = VOLATILITY_RISK_MAP.get(volatility_key, VOLATILITY_RISK_MAP["unknown"])
        regime_confidence = inputs.regime_confidence if inputs.regime_confidence is not None else 0.5

        # An unknown divergence shows as 0 and is left out of the score below
        divergence_pct = inputs.divergence_pct if inputs.divergence_pct is not None else 0.0

        # Calculate position concentration risk
        position_concentration = self._calculate_position_concentration(inputs.position_size_pct)

        # Calculate liquidity constraint risk
        liquidity_constraint = self._calculate_liquidity_constraint(inputs.daily_volume_usd)

        components = {
            "model_uncertainty": clamp(inputs.model_uncertainty),
            "divergence_magnitude": normalize_divergence(divergence_pct, self.max_divergence_pct),
            "volatility_regime": clamp(volatility_score),
            "liquidity_stress": clamp(inputs.liquidity_stress if inputs.liquidity_stress is not None else 0.5),
            "regime_instability": clamp(1.0 - clamp(regime_confidence)),
            "transaction_cost": clamp(inputs.transaction_cost_ratio if inputs.transaction_cost_ratio is not None else 0.5),
            "market_impact": normalize_bps(inputs.market_impact_bps or 0.0, self.max_impact_bps),
            "correlation_breakdown": clamp(inputs.correlation_breakdown or 0.0),
            "position_concentration": position_concentration,
            "liquidity_constraint": liquidity_constraint,
        }

        weighted_sum = 0.0
        weight_total = 0.0
        for key, weight in self.weights.items():
            # Counting it as zero risk would hold every score down and keep it
            # from reaching max_risk_score.
            if key == "divergence_magnitude" and inputs.divergence_pct is None:
                continue
            component_value = components.get(key, 0.0)
            weighted_sum += weight * component_value
            weight_total += weight

        risk_score = weighted_sum / weight_total if weight_total > 0 else 0.0
        return {
            "risk_score": float(clamp(risk_score)),
            "components": components,
            "weights": dict(self.weights),
        }

    def _calculate_position_concentration(self, position_size_pct: float | None) -> float:
        """
        Calculate risk from position size concentration.

        Risk increases exponentially as position size approaches max threshold.
        0-5%: Low risk (0.0-0.3)
        5-10%: Medium risk (0.3-0.7)
        10%+: High risk (0.7-1.0)
        """
        if position_size_pct is None or position_size_pct <= 0:
            return 0.0

        # Exponential scaling: risk = (position_pct / 10) ^ 1.5
        # This penalizes large positions more heavily
        risk = min((position_size_pct / 10.0) ** 1.5, 1.0)
        return clamp(risk)

    def _calculate_liquidity_constraint(self, daily_volume_usd: float | None) -> float:
        """
        Calculate risk from liquidity constraints.

        Higher risk for lower liquidity stocks:
        $10M+: Low risk (0.0-0.2)
        $1M-$10M: Medium risk (0.2-0.5)
        $100k-$1M: High risk (0.5-0.8)
        <$100k: Very high risk (0.8-1.0)
        """
        if daily_volume_usd is None or daily_volume_usd <= 0:
            # No volume data = assume moderate risk
            return 0.5

        # Logarithmic scaling for liquidity
        # High volume = low risk, low volume = high risk
        if daily_volume_usd >= 10_000_000:  # $10M+
            return 0.1
        elif daily_volume_usd >= 1_000_000:  # $1M-$10M
            # Scale from 0.2 to 0.5
            normalized = (10_000_000 - daily_volume_usd) / 9_000_000
            return clamp(0.2 + normalized * 0.3)
        elif daily_volume_usd >= 100_000:  # $100k-$1M
            # Scale from 0.5 to 0.8
            normalized = (1_000_000 - daily_volume_usd) / 900_000
            return clamp(0.5 + normalized * 0.3)
        else:  # <$100k
            # Very high risk
            return 0.9
