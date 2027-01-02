"""Agent 8.5: Trading Simulation Agent - Evaluate predictions vs market."""
import logging

from src.simulations.trading_simulator import TradingSimulationEngine

logger = logging.getLogger(__name__)


class TradingSimulationAgent:
    """Run trading simulations after predictions to create trade decisions."""

    def __init__(self):
        self.engine = TradingSimulationEngine()

    def process_batch(self, limit: int = 50, lookback_days: int = 7) -> dict:
        """Process recent predictions into simulation decisions."""
        stats = self.engine.process_batch(limit=limit, lookback_days=lookback_days)
        logger.info(f"Trading simulation stats: {stats}")
        return stats

    def get_statistics(self) -> dict:
        """Get overall simulation statistics."""
        return self.engine.get_statistics()

    def delete_simulation(self, simulation_id: str) -> bool:
        """Delete a simulation by ID."""
        return self.engine.delete_simulation(simulation_id)

    def refresh_simulation(self, simulation_id: str) -> bool:
        """Refresh/recalculate a simulation by ID."""
        return self.engine.refresh_simulation(simulation_id)
