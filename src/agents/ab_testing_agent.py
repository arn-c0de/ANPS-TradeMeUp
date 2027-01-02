"""Agent 13: A/B Testing Framework - Test and compare model variants."""
import logging
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import Row
from sqlalchemy.orm import Session

from src.models.predictions import Prediction, PredictionOutcome
from src.services.horizon_outcomes import HORIZON_SESSIONS, holding_period
from src.services.outcome_queries import predictions_with_outcomes, recent_model_versions
from src.utils.prediction_math import direction_was_correct

logger = logging.getLogger(__name__)

# Separate periods each model needs before a difference can be told from luck
MIN_PERIODS = 8


class ABTestingAgent:
    """
    Agent 13: A/B Testing Framework

    Responsibilities:
    - Run A/B tests between model variants
    - Statistical significance testing
    - Traffic splitting and allocation
    - Test result analysis
    """

    # Chance of naming a winner between equal models; shared by all comparisons of a batch
    alpha = 0.05

    def __init__(self, db: Session):
        """Initialize A/B testing agent."""
        self.db = db

    def analyze_ab_test(
        self,
        model_a: str,
        model_b: str,
        lookback_days: int = 30
    ) -> dict:
        """
        Analyze A/B test results.

        Args:
            model_a: Control model
            model_b: Variant model
            lookback_days: Period to analyze

        Returns:
            Test results with statistical significance
        """
        cutoff = datetime.now(UTC) - timedelta(days=lookback_days)

        # Get predictions for both models
        predictions_a, predictions_b = (
            predictions_with_outcomes(
                self.db,
                Prediction.model_version == model,
                PredictionOutcome.horizon_resolved_at >= cutoff,
            )
            for model in (model_a, model_b)
        )

        if len(predictions_a) < 20 or len(predictions_b) < 20:
            return {
                'error': 'insufficient_data',
                'sample_a': len(predictions_a),
                'sample_b': len(predictions_b)
            }

        horizon = self._best_horizon(predictions_a, predictions_b)
        if horizon is None:
            return {
                'error': 'insufficient_data',
                'reason': f'each model needs results of one horizon from {MIN_PERIODS} separate periods',
                'sample_a': len(predictions_a),
                'sample_b': len(predictions_b)
            }
        predictions_a, predictions_b = (
            [p for p in predictions if p.horizon == horizon] for predictions in (predictions_a, predictions_b)
        )

        # Calculate metrics for both
        metrics_a = self._calculate_metrics(predictions_a)
        metrics_b = self._calculate_metrics(predictions_b)

        # Statistical significance test (t-test)
        periods_a = self._period_accuracies(predictions_a, horizon)
        periods_b = self._period_accuracies(predictions_b, horizon)
        significance = self._test_significance(periods_a, periods_b, self.alpha)

        # Compare what was tested. The accuracy over all predictions can differ the
        # other way round if one period has most of them, and named the worse model.
        average_a, average_b = sum(periods_a) / len(periods_a), sum(periods_b) / len(periods_b)
        improvement = average_b - average_a

        # Determine winner
        winner = None
        if significance['significant']:
            if improvement > 0:
                winner = model_b
            else:
                winner = model_a

        return {
            'model_a': model_a,
            'model_b': model_b,
            'lookback_days': lookback_days,
            'horizon': horizon,
            'metrics_a': {
                'accuracy': metrics_a['accuracy'],
                'period_accuracy': average_a,
                'sample_size': metrics_a['sample_size']
            },
            'metrics_b': {
                'accuracy': metrics_b['accuracy'],
                'period_accuracy': average_b,
                'sample_size': metrics_b['sample_size']
            },
            'improvement': improvement,
            'improvement_pct': improvement / average_a * 100 if average_a > 0 else 0,
            'statistical_significance': significance,
            'winner': winner,
            'confidence_level': significance.get('confidence_level', 0.0)
        }

    @staticmethod
    def _period_accuracies(predictions: list[Row], horizon: str) -> list[float]:
        """Share of right predictions per period as long as the horizon.

        Predictions of one day share the market, and those of neighbouring days most of
        their sessions. Counted one by one, equal models differed "significantly" most
        of the time.
        """
        periods = defaultdict(list)
        for pred in predictions:
            periods[holding_period(pred.created_at, horizon)].append(
                direction_was_correct(pred, pred.actual_return))
        return [sum(hits) / len(hits) for _, hits in sorted(periods.items())]

    @classmethod
    def _best_horizon(cls, predictions_a: list[Row], predictions_b: list[Row]) -> str | None:
        """The horizon with the most periods for both models; None if there are too few.

        Only one, as a model with more long horizons would otherwise look better or worse.
        """
        counts = {
            horizon: min(
                len(cls._period_accuracies([p for p in predictions if p.horizon == horizon], horizon))
                for predictions in (predictions_a, predictions_b))
            for horizon in HORIZON_SESSIONS
        }
        best = max(counts, key=counts.get)
        return best if counts[best] >= MIN_PERIODS else None

    def _calculate_metrics(self, predictions: list[Row]) -> dict:
        """Calculate metrics for a set of predictions."""
        correct = 0
        accuracies = []

        for pred in predictions:
            if pred.actual_return is None:
                continue

            is_correct = direction_was_correct(pred, pred.actual_return)
            if is_correct:
                correct += 1
            accuracies.append(1 if is_correct else 0)

        # Divide by the number actually scored. Using len(predictions) counted
        # every prediction lacking a usable outcome as a miss, biasing both
        # variants' accuracy downward by however much data was missing.
        return {
            'accuracy': correct / len(accuracies) if accuracies else 0.0,
            'sample_size': len(accuracies),
            'accuracies': accuracies
        }

    def _test_significance(
        self,
        sample_a: list[float],
        sample_b: list[float],
        alpha: float = 0.05
    ) -> dict:
        """
        Perform t-test for statistical significance.

        Args:
            sample_a: Control group results
            sample_b: Variant group results
            alpha: Significance level

        Returns:
            Significance test results
        """
        from scipy import stats

        try:
            # Welch's t-test: the models can have different numbers of periods
            t_stat, p_value = stats.ttest_ind(sample_a, sample_b, equal_var=False)
            if math.isnan(p_value):
                # Two constant samples have no variance to test against
                t_stat, p_value = 0.0, 1.0

            is_significant = bool(p_value < alpha)
            confidence_level = (1 - p_value) * 100

            return {
                'significant': is_significant,
                'p_value': float(p_value),
                't_statistic': float(t_stat),
                'confidence_level': float(confidence_level),
                'alpha': alpha
            }

        except Exception as e:
            logger.error(f"Error in significance testing: {e}")
            return {
                'significant': False,
                'error': str(e)
            }

    def process_batch(self, limit: int = 5) -> dict:
        """
        Analyze active A/B tests.

        Args:
            limit: Number of tests to analyze

        Returns:
            Statistics
        """
        models = recent_model_versions(self.db, limit)

        if len(models) < 2:
            logger.warning("Not enough models for A/B testing")
            return {'error': 'insufficient_models'}

        logger.info("Analyzing A/B test results")

        stats = {
            'tests_analyzed': 0,
            'results': []
        }

        # Compare the current model with the others
        base_model = models[0]
        # Four comparisons at 5% each name a winner by chance in one batch of five
        self.alpha = 0.05 / (len(models) - 1)

        for variant_model in models[1:]:
            try:
                result = self.analyze_ab_test(base_model, variant_model)
                stats['results'].append(result)
                stats['tests_analyzed'] += 1

            except Exception as e:
                logger.error(f"Error in A/B test {base_model} vs {variant_model}: {e}")

        logger.info(f"A/B testing complete. Stats: {stats}")
        return stats

    def get_statistics(self) -> dict:
        """Get A/B testing statistics."""
        return {
            'available_methods': ['t_test', 'chi_square']
        }
