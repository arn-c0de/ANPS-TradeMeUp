"""
Automatic Prediction Processor Service

This service automatically processes new predictions by:
1. Calculating performance (PredictionOutcome)
2. Creating trading simulations

Can be called after new predictions are created to ensure they are fully processed.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation
from src.services.entity_queries import priced_entity_ids
from src.services.prediction_performance_service import PredictionPerformanceService
from src.simulations.trading_simulator import TradingSimulationEngine
from src.utils.activity_logger import activity_logger

logger = logging.getLogger(__name__)


class AutoPredictionProcessor:
    """Automatically process new predictions with performance and simulations"""

    def __init__(self):
        self.performance_service = PredictionPerformanceService()
        self.sim_engine = TradingSimulationEngine()

    def update_all_predictions_for_entity(
        self,
        db: Session,
        entity_id: str
    ) -> dict:
        """
        Update all predictions for a specific entity/ticker with fresh performance data.

        Args:
            db: Database session
            entity_id: Entity ID (ticker) to update

        Returns:
            dict: Statistics about updated predictions
        """
        logger.info(f"🔄 Updating all predictions for entity: {entity_id}")

        # Find all predictions for this entity
        predictions = db.scalars(select(Prediction).where(
            Prediction.entity_id == entity_id
        ).options(
            joinedload(Prediction.entity),
            joinedload(Prediction.outcome)
        )).unique().all()

        if not predictions:
            logger.warning(f"No predictions found for entity: {entity_id}")
            return {
                'entity_id': entity_id,
                'total_found': 0,
                'updated': 0,
                'errors': 0
            }

        logger.info(f"📊 Found {len(predictions)} predictions for {entity_id}")

        updated = 0
        errors = 0

        for pred in predictions:
            try:
                entity = pred.entity

                if not entity:
                    logger.warning(f"Prediction {pred.prediction_id} has no entity")
                    continue

                # Calculate fresh performance
                performance = self.performance_service.get_prediction_performance(pred, entity)

                if performance:
                    # Force current timestamp for batch updates. Must be
                    # timezone-aware: evaluation_timestamp is a tz-aware column
                    # and the GUI subtracts it from datetime.now(UTC), which
                    # raises on a naive value (and is off by the local offset
                    # wherever it does not).
                    performance['timestamp'] = datetime.now(UTC)

                    # Commits on success, rolls back and returns False on failure
                    if not self.performance_service.save_prediction_performance(
                        pred.prediction_id,
                        performance,
                        db
                    ):
                        errors += 1
                        continue

                    total_return = performance.get('total_return_pct', 0)
                    logger.debug(f"Updated {pred.prediction_id}: {total_return:+.2f}% (timestamp: now)")
                    updated += 1
                else:
                    logger.debug(f"Could not calculate performance for {pred.prediction_id}")

            except Exception as e:
                logger.error(f"Error updating prediction {pred.prediction_id}: {e}")
                db.rollback()
                errors += 1

        stats = {
            'entity_id': entity_id,
            'total_found': len(predictions),
            'updated': updated,
            'errors': errors
        }

        logger.info(f"✅ Updated {updated}/{len(predictions)} predictions for {entity_id}")

        return stats

    def _create_outcome(self, db: Session, pred: Prediction, entity: Entity, stats: dict) -> None:
        """Calculate and save the performance of one prediction, counting the result."""
        try:
            performance = self.performance_service.get_prediction_performance(pred, entity)
            if not performance:
                logger.debug(f"⚠️ Could not calculate performance for {entity.entity_name}")
                return

            # Commits on success, returns False on failure
            if not self.performance_service.save_prediction_performance(pred.prediction_id, performance, db):
                raise RuntimeError("outcome could not be saved")

            total_return = performance.get('total_return_pct', 0)
            is_correct = performance.get('is_correct', False)
            logger.info(f"✅ Performance: {total_return:+.2f}% ({'✓' if is_correct else '✗'})")
            stats['outcomes_created'] += 1
        except Exception as e:
            logger.warning(f"⚠️ Error calculating performance: {e}")
            db.rollback()
            stats['errors'] += 1

    def _create_simulation(self, db: Session, pred: Prediction, entity: Entity, stats: dict) -> None:
        """Simulate the trade for one prediction, counting the result."""
        try:
            simulation = self.sim_engine.simulate_prediction(db, pred, entity)
            if not simulation:
                logger.debug(f"⚠️ Simulation not created for {entity.entity_name}")
                return

            db.commit()

            expected_return = simulation.expected_return_pct or 0
            risk_score = simulation.risk_score or 0
            logger.info(f"✅ Simulation: {simulation.decision.upper()} (Return: {expected_return:+.2f}%, Risk: {risk_score:.2f})")
            stats['simulations_created'] += 1
        except Exception as e:
            logger.warning(f"⚠️ Error creating simulation: {e}")
            db.rollback()
            stats['errors'] += 1

    def process_new_predictions(
        self,
        db: Session,
        lookback_minutes: int = 60,
        force_recalculate: bool = False
    ) -> dict:
        """
        Process predictions created in the last N minutes.

        Args:
            db: Database session
            lookback_minutes: How far back to look for new predictions
            force_recalculate: If True, recalculate even if data exists

        Returns:
            dict: Statistics about processed predictions
        """
        cutoff_time = datetime.now(UTC) - timedelta(minutes=lookback_minutes)

        logger.info(f"🔍 Looking for predictions created after {cutoff_time.strftime('%Y-%m-%d %H:%M')}")

        # Find recent predictions
        stmt = select(Prediction).where(
            Prediction.created_at >= cutoff_time,
            Prediction.entity_id.in_(priced_entity_ids()),
        ).options(
            joinedload(Prediction.entity),
            joinedload(Prediction.outcome)
        ).order_by(Prediction.created_at.desc())

        predictions = db.scalars(stmt).unique().all()
        total_found = len(predictions)

        logger.info(f"📊 Found {total_found} recent predictions")

        stats = {
            'total_found': total_found,
            'outcomes_created': 0,
            'simulations_created': 0,
            'errors': 0
        }
        if total_found == 0:
            return stats

        simulated = set(db.scalars(select(TradingSimulation.prediction_id).where(
            TradingSimulation.prediction_id.in_([pred.prediction_id for pred in predictions])
        )))

        self.performance_service.market_data.warm_up(
            pred.entity.entity_id for pred in predictions
            if pred.entity and (
                force_recalculate or not pred.outcome or pred.prediction_id not in simulated
            )
        )

        # Every outcome and simulation is committed on its own. Expiring all
        # loaded rows each time reloaded them one by one.
        expire_on_commit, db.expire_on_commit = db.expire_on_commit, False
        try:
            self._process_all(db, predictions, simulated, force_recalculate, stats)
        finally:
            db.expire_on_commit = expire_on_commit

        if stats['outcomes_created'] or stats['simulations_created']:
            logger.info(f"✅ Auto-processed {total_found} predictions: {stats['outcomes_created']} outcomes, {stats['simulations_created']} simulations")
            activity_logger.log_activity(
                f"Auto-processed {total_found} predictions: {stats['outcomes_created']} outcomes, {stats['simulations_created']} simulations",
                "INFO"
            )

        return stats

    def _process_all(
        self,
        db: Session,
        predictions: list[Prediction],
        simulated: set,
        force_recalculate: bool,
        stats: dict
    ) -> None:
        """Create the missing outcome and simulation of every prediction, counting the results."""
        for pred in predictions:
            try:
                entity = pred.entity

                if not entity:
                    logger.warning(f"⚠️ Prediction {pred.prediction_id} has no entity, skipping")
                    continue

                # Check if outcome already exists
                has_outcome = pred.outcome and len(pred.outcome) > 0

                if not has_outcome or force_recalculate:
                    logger.info(f"📈 Calculating performance for {entity.entity_name} ({pred.horizon})...")
                    self._create_outcome(db, pred, entity, stats)

                # Check if simulation already exists
                if pred.prediction_id not in simulated or force_recalculate:
                    logger.info(f"🧪 Creating simulation for {entity.entity_name} ({pred.horizon})...")
                    self._create_simulation(db, pred, entity, stats)

            except Exception as e:
                logger.error(f"❌ Error processing prediction {pred.prediction_id}: {e}")
                db.rollback()
                stats['errors'] += 1

    def process_specific_predictions(
        self,
        db: Session,
        prediction_ids: list[str]
    ) -> dict:
        """
        Process specific predictions by ID.

        Args:
            db: Database session
            prediction_ids: List of prediction IDs to process

        Returns:
            dict: Statistics about processed predictions
        """
        logger.info(f"🔍 Processing {len(prediction_ids)} specific predictions")

        stats = {
            'total_found': len(prediction_ids),
            'outcomes_created': 0,
            'simulations_created': 0,
            'errors': 0
        }

        for pred_id in prediction_ids:
            try:
                pred = db.scalar(select(Prediction).where(
                    Prediction.prediction_id == pred_id
                ).options(
                    joinedload(Prediction.entity)
                ).limit(1))

                if not pred:
                    logger.warning(f"⚠️ Prediction {pred_id} not found")
                    continue

                entity = pred.entity

                if not entity:
                    logger.warning(f"⚠️ Prediction {pred_id} has no entity")
                    continue

                self._create_outcome(db, pred, entity, stats)
                self._create_simulation(db, pred, entity, stats)

            except Exception as e:
                logger.error(f"❌ Error processing prediction {pred_id}: {e}")
                db.rollback()
                stats['errors'] += 1

        logger.info(f"✅ Processed {len(prediction_ids)} predictions: {stats['outcomes_created']} outcomes, {stats['simulations_created']} simulations")

        return stats


# Global instance
auto_processor = AutoPredictionProcessor()
