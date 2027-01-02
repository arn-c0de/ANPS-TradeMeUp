"""Agent 12.5: Model Performance Monitor - Track and analyze model performance."""
import logging
from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.predictions import Prediction, PredictionOutcome
from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.services.outcome_queries import predictions_with_outcomes, recent_model_versions
from src.utils.json_helpers import ensure_dict
from src.utils.prediction_math import (
    direction_was_correct,
    get_actual_direction,
    get_expected_return_pct,
    get_predicted_direction,
)

logger = logging.getLogger(__name__)

# Position taken when following a predicted direction.
DIRECTION_SIGN = {'up': 1, 'down': -1, 'flat': 0}

# Ended predictions of the recent days it takes to speak of a change
MIN_RECENT_PREDICTIONS = 30


class ModelPerformanceMonitor:
    """
    Agent 12.5: Model Performance Monitor

    Responsibilities:
    - Track model accuracy over time
    - Calculate performance metrics (Sharpe, win rate, etc.)
    - Detect model degradation
    - Generate performance reports
    """

    def __init__(self, db: Session):
        """Initialize model performance monitor."""
        self.db = db

    def calculate_accuracy_metrics(
        self,
        model_version: str = 'xgboost_baseline',
        lookback_days: int = 30
    ) -> dict:
        """
        Calculate comprehensive accuracy metrics for a model.

        Args:
            model_version: Model to analyze
            lookback_days: Historical period

        Returns:
            Performance metrics
        """
        cutoff = datetime.now(UTC) - timedelta(days=lookback_days)

        # Fetch predictions with outcomes
        predictions = predictions_with_outcomes(
            self.db,
            Prediction.model_version == model_version,
            PredictionOutcome.horizon_resolved_at >= cutoff,
        )

        if len(predictions) < 5:
            return {
                'error': 'insufficient_data',
                'prediction_count': len(predictions)
            }

        # Calculate metrics
        correct_predictions = 0
        returns = []
        returns_by_horizon: dict[str, list[float]] = {}
        brier_scores = []
        squared_errors = []

        for pred in predictions:
            if pred.actual_return is None:
                continue

            actual_return = pred.actual_return

            if direction_was_correct(pred, actual_return):
                correct_predictions += 1

            # Return prediction error, both sides in percent
            predicted_return = get_expected_return_pct(pred)
            squared_errors.append((predicted_return - actual_return) ** 2)
            # Return of following the call: a correct "down" earns the decline,
            # and "flat" takes no position.
            returns.append(actual_return * DIRECTION_SIGN.get(get_predicted_direction(pred), 0))
            returns_by_horizon.setdefault(pred.horizon, []).append(returns[-1])
            brier_scores.append(self._brier_score(pred, actual_return))

        # Divide by the number actually scored. Using len(predictions) counted
        # every prediction still lacking an outcome as a miss, biasing accuracy
        # downward by however much data was outstanding.
        total_predictions = len(returns)
        accuracy = correct_predictions / total_predictions if total_predictions > 0 else 0.0
        rmse = np.sqrt(np.mean(squared_errors)) if squared_errors else 0.0
        mean_return = np.mean(returns) if returns else 0.0
        std_return = np.std(returns) if returns else 0.0

        # A year holds 252 one-day returns but only 12.6 twenty-day ones.
        # Annualising all of them with sqrt(252) overstated the ratio of a
        # 20-day prediction by a factor of 4.5.
        sharpe, weight = 0.0, 0
        for horizon, horizon_returns in returns_by_horizon.items():
            spread = np.std(horizon_returns)
            if spread > 0:
                periods = 252 / HORIZON_SESSIONS.get(horizon, 1)
                sharpe += np.mean(horizon_returns) / spread * np.sqrt(periods) * len(horizon_returns)
                weight += len(horizon_returns)
        sharpe = sharpe / weight if weight else 0.0

        return {
            'model_version': model_version,
            'lookback_days': lookback_days,
            'total_predictions': total_predictions,
            'correct_predictions': correct_predictions,
            'accuracy': float(accuracy),
            'rmse': float(rmse),
            'mean_return': float(mean_return),
            'std_return': float(std_return),
            'sharpe_ratio': float(sharpe),
            # 0 is perfect; stating a third for each direction scores 0.67
            'brier_score': float(np.mean(brier_scores)) if brier_scores else None,
            'win_rate': float(accuracy)
        }

    def detect_model_degradation(
        self,
        model_version: str = 'xgboost_baseline',
        short_window: int = 7,
        long_window: int = 30
    ) -> dict:
        """
        Detect if model performance is degrading.

        Args:
            model_version: Model to monitor
            short_window: Recent performance window
            long_window: Historical baseline window

        Returns:
            Degradation analysis
        """
        # Calculate recent vs historical performance
        recent_metrics = self.calculate_accuracy_metrics(model_version, short_window)
        historical_metrics = self.calculate_accuracy_metrics(model_version, long_window)

        if 'error' in recent_metrics or 'error' in historical_metrics:
            return {
                'degradation_detected': False,
                'reason': 'insufficient_data'
            }
        recent_count = recent_metrics['total_predictions']
        if recent_count < MIN_RECENT_PREDICTIONS:
            return {
                'degradation_detected': False,
                'reason': f'only {recent_count} recent predictions, {MIN_RECENT_PREDICTIONS} are needed'
            }

        # Compare metrics
        accuracy_drop = historical_metrics['accuracy'] - recent_metrics['accuracy']
        rmse_increase = recent_metrics['rmse'] - historical_metrics['rmse']
        # RMSE is in percentage points, so "5% worse" has to be relative.
        historical_rmse = historical_metrics['rmse']
        rmse_increase_ratio = rmse_increase / historical_rmse if historical_rmse > 0 else 0.0

        # Worse by 10 points or 5%, and by more than two standard errors of so few predictions
        expected = historical_metrics['accuracy']
        accuracy_noise = 2 * (expected * (1 - expected) / recent_count) ** 0.5
        rmse_noise = 2 / (2 * recent_count) ** 0.5
        degradation_detected = bool(
            accuracy_drop > max(0.1, accuracy_noise) or
            rmse_increase_ratio > max(0.05, rmse_noise)
        )

        return {
            'degradation_detected': degradation_detected,
            'recent_accuracy': recent_metrics['accuracy'],
            'historical_accuracy': historical_metrics['accuracy'],
            'accuracy_drop': float(accuracy_drop),
            'recent_rmse': recent_metrics['rmse'],
            'historical_rmse': historical_metrics['rmse'],
            'rmse_increase': float(rmse_increase),
            'severity': 'high' if accuracy_drop > 0.15 else 'medium' if accuracy_drop > 0.1 else 'low'
        }

    def generate_performance_report(
        self,
        model_version: str = 'xgboost_baseline'
    ) -> dict:
        """
        Generate comprehensive performance report.

        Args:
            model_version: Model to report on

        Returns:
            Performance report
        """
        # Different time windows
        metrics_7d = self.calculate_accuracy_metrics(model_version, 7)
        metrics_30d = self.calculate_accuracy_metrics(model_version, 30)
        metrics_90d = self.calculate_accuracy_metrics(model_version, 90)

        # Degradation check
        degradation = self.detect_model_degradation(model_version)

        # By horizon breakdown
        by_horizon = self._calculate_by_horizon(model_version)

        return {
            'model_version': model_version,
            'generated_at': datetime.now(UTC).isoformat(),
            'performance_7d': metrics_7d,
            'performance_30d': metrics_30d,
            'performance_90d': metrics_90d,
            'degradation_analysis': degradation,
            'by_horizon': by_horizon
        }

    @staticmethod
    def _brier_score(pred, actual_return: float) -> float:
        """Squared distance of the stated probabilities from what happened.

        Accuracy only looks at the most likely direction. This also tells
        whether a stated 70% deserved to be one.
        """
        stated = ensure_dict(pred.direction_probabilities, {})
        happened = get_actual_direction(actual_return, pred)
        return sum(
            ((stated.get(direction) or 0.0) - (direction == happened)) ** 2
            for direction in ('up', 'flat', 'down')
        )

    def _calculate_by_horizon(self, model_version: str) -> dict:
        """Calculate performance by prediction horizon."""
        horizons = ['1d', '5d', '20d']
        by_horizon = {}

        for horizon in horizons:
            predictions = predictions_with_outcomes(
                self.db,
                Prediction.model_version == model_version,
                Prediction.horizon == horizon,
                limit=100,
            )

            if len(predictions) < 5:
                by_horizon[horizon] = {'error': 'insufficient_data'}
                continue

            scored = 0
            correct = 0
            for pred in predictions:
                if pred.actual_return is None:
                    continue

                scored += 1
                if direction_was_correct(pred, pred.actual_return):
                    correct += 1

            by_horizon[horizon] = {
                # Divide by the number actually scored, not by every prediction
                # fetched: predictions without a usable outcome would otherwise
                # be counted as wrong.
                'accuracy': correct / scored if scored else 0.0,
                'sample_count': scored
            }

        return by_horizon

    def process_batch(self, limit: int = 5) -> dict:
        """
        Generate performance reports for all models.

        Args:
            limit: Max models to analyze

        Returns:
            Statistics
        """
        model_versions = recent_model_versions(self.db, limit)

        logger.info(f"Analyzing performance for {len(model_versions)} models")

        stats = {
            'models_analyzed': 0,
            'reports': []
        }

        for model_version in model_versions:
            try:
                report = self.generate_performance_report(model_version)
                stats['reports'].append(report)
                stats['models_analyzed'] += 1

            except Exception as e:
                logger.error(f"Error analyzing model {model_version}: {e}")

        logger.info(f"Performance monitoring complete. Stats: {stats}")
        return stats

    def get_statistics(self) -> dict:
        """Get performance monitoring statistics."""
        total_models = self.db.scalar(select(func.count()).select_from(select(Prediction.model_version).distinct().subquery()))

        return {
            'total_models': total_models,
            'available_metrics': [
                'accuracy', 'rmse', 'sharpe_ratio', 'win_rate'
            ]
        }
