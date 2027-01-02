"""
Complete MVP Pipeline Script - All Agents

Runs the full TradeMeUp pipeline:
1. Agent 1: Data Ingestion
2. Agent 1.5: Data Quality
3. Agent 2: Content Understanding
4. Agent 3: Entity Mapping
5. Agent 4.5: Surprise Quantification
6. Agent 5: Market Regime Detection
7. Agent 4: Impact Scoring
8. Agent 6: Prediction Generation
"""
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import argparse
import logging
from datetime import datetime

from sqlalchemy.engine import Connection

from src.agents.content_understanding_agent import ContentUnderstandingAgent
from src.agents.data_quality_agent import DataQualityAgent
from src.agents.entity_mapping_agent import EntityMappingAgent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.ingestion_agent import IngestionAgent
from src.agents.prediction_agent import PredictionAgent
from src.agents.regime_detection_agent import RegimeDetectionAgent
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent
from src.agents.trading_simulation_agent import TradingSimulationAgent
from src.config.settings import settings
from src.models.database import SessionLocal
from src.utils.activity_logger import activity_logger
from src.utils.pipeline_lock import exclusive_pipeline_work, verify_pipeline_lock
from src.utils.redact import redact_url
from src.utils.script_logging import configure_script_logging

configure_script_logging()
logger = logging.getLogger(__name__)


def print_section(title: str):
    """Print formatted section header."""
    logger.info("\n" + "=" * 70)
    logger.info(f"  {title}")
    logger.info("=" * 70)


QUICK_TEST_LIMIT = 3


def main(limit: int | None = None):
    """Run the complete MVP pipeline.

    Args:
        limit: Articles per analysis phase. None keeps each phase's own default.
    """
    with exclusive_pipeline_work() as work:
        _run_pipeline(limit, work)


def _start_phase(number: int, title: str):
    activity_logger.log_phase(number, title)
    print_section(f"PHASE {number}: {title}")


def _run_batch(number: int, name: str, agent_class, result_label: str, stats_label: str,
               count: str = 'processed', **batch) -> dict:
    """Let an agent process one batch, and return its statistics."""
    activity_logger.log_agent_start(name, str(number))
    agent = agent_class()
    results = agent.process_batch(**batch)
    logger.info(f"{result_label}: {results}")
    stats = agent.get_statistics()
    logger.info(f"📊 {stats_label} Stats: {stats}")
    if stats.get('top_impactful'):
        logger.info(f"Top Impactful News: {stats['top_impactful'][:3]}")
    activity_logger.log_agent_success(name, results.get(count, 0))
    return stats


def _collect_news(db) -> dict:
    activity_logger.log_agent_start("Ingestion Agent", "1")
    ingestion = IngestionAgent(db)

    # Fetch from RSS feeds
    logger.info("Fetching from RSS feeds...")
    activity_logger.log_activity("Fetching articles from RSS feeds...", "PROCESSING")
    rss_results = ingestion.fetch_all_rss_feeds()
    logger.info(f"RSS Results: {rss_results}")
    activity_logger.log_activity(f"Fetched {sum(rss_results.values())} new articles", "SUCCESS")

    # Fetch from News API (if available)
    if settings.news_api_key:
        logger.info("Fetching from News API...")
        api_count = ingestion.fetch_news_api(settings.news_api_key)
        logger.info(f"News API: {api_count} new articles")
        activity_logger.log_activity(f"News API: {api_count} new articles", "SUCCESS")

    ing_stats = ingestion.get_statistics()
    logger.info(f"📊 Total articles in DB: {ing_stats['total_articles']}")
    activity_logger.log_agent_success("Ingestion Agent", ing_stats['total_articles'])
    return ing_stats


def _detect_regime(db):
    activity_logger.log_agent_start("Regime Detection Agent", "5")
    regime = RegimeDetectionAgent(db)
    logger.info("Updating market regime...")
    activity_logger.log_activity("Detecting current market regime...", "PROCESSING")
    current_regime = regime.update_regime()
    logger.info(f"Current Regime: {current_regime.regime}")
    logger.info(f"VIX Level: {current_regime.regime_metadata.get('vix_level', 'N/A')}")
    activity_logger.log_activity(f"Regime: {current_regime.regime}", "SUCCESS")
    return current_regime.regime


def _process_new_predictions(db):
    """Calculate performance, simulations and finished horizons of the new predictions."""
    print_section("AUTO-PROCESSING: Calculate Performance & Simulations")
    logger.info("🔄 Auto-processing new predictions (last 60 minutes)...")

    from src.services.auto_prediction_processor import auto_processor
    auto_stats = auto_processor.process_new_predictions(db, lookback_minutes=60)

    logger.info(f"✅ Auto-processed {auto_stats['total_found']} predictions:")
    logger.info(f"   - Outcomes created: {auto_stats['outcomes_created']}")
    logger.info(f"   - Simulations created: {auto_stats['simulations_created']}")
    if auto_stats['errors'] > 0:
        logger.warning(f"   - Errors: {auto_stats['errors']}")

    from src.services.horizon_outcomes import resolve_horizon_outcomes
    logger.info(f"Horizon outcomes: {resolve_horizon_outcomes(db)}")


def _log_summary(stats: dict[str, dict], regime, duration: float, end_time: datetime):
    print_section("PIPELINE COMPLETE - FINAL SUMMARY")
    logger.info(f"Duration: {duration:.1f} seconds")
    logger.info("")
    logger.info("📈 DATA PIPELINE:")
    logger.info(f"  - Raw Articles: {stats['ingestion']['total_articles']}")
    logger.info(f"  - High Quality: {stats['quality'].get('high_quality', 0)}")
    logger.info(f"  - NLP Processed: {stats['content'].get('total_processed', 0)}")
    logger.info(f"  - Entities Mapped: {stats['entities'].get('total_entities', 0)}")
    logger.info("")
    logger.info("🔍 ANALYSIS:")
    logger.info(f"  - Surprises Found: {stats['surprise'].get('total_surprises', 0)}")
    logger.info(f"  - Impact Scores: {stats['impact'].get('total_scores', 0)}")
    logger.info(f"  - High Impact: {stats['impact'].get('high_impact_count', 0)}")
    logger.info("")
    logger.info("🎯 PREDICTIONS:")
    logger.info(f"  - Total Predictions: {stats['predictions'].get('total_predictions', 0)}")
    logger.info(f"  - High Confidence: {stats['predictions'].get('high_confidence_count', 0)}")
    for horizon, values in stats["predictions"].get('by_horizon', {}).items():
        logger.info(
            f"  - {horizon}: {values['count']} "
            f"(avg confidence {values['avg_confidence']:.2f})"
        )
    logger.info("")
    logger.info("🧪 SIMULATION:")
    logger.info(f"  - Total Simulations: {stats['simulations'].get('total_simulations', 0)}")
    logger.info(f"  - Buys: {stats['simulations'].get('buys', 0)}")
    logger.info(f"  - Sells: {stats['simulations'].get('sells', 0)}")
    logger.info(f"  - Holds: {stats['simulations'].get('holds', 0)}")
    logger.info("")
    logger.info("🌡️  CURRENT MARKET REGIME:")
    logger.info(f"  {regime}")
    logger.info("=" * 70)
    logger.info("\n✅ MVP PIPELINE COMPLETED SUCCESSFULLY!")
    logger.info(f"End Time: {end_time}")


def _run_pipeline(limit: int | None, work: Connection):
    start_time = datetime.now()

    activity_logger.log_pipeline_start("TradeMeUp MVP Pipeline")

    print_section("TradeMeUp MVP Pipeline - Complete Run")
    logger.info(f"Start Time: {start_time}")
    logger.info(f"LLM Provider: {settings.llm_provider}")
    logger.info(f"Database: {redact_url(settings.database_url)}")

    stats: dict[str, dict] = {}
    try:
        with SessionLocal() as db:
            _start_phase(1, "Data Collection (Agent 1)")
            stats["ingestion"] = _collect_news(db)

            verify_pipeline_lock(work)
            _start_phase(2, "Quality Assessment (Agent 1.5)")
            stats["quality"] = _run_batch(2, "Data Quality Agent", DataQualityAgent,
                                          "Quality Results", "Quality", limit=50)

            verify_pipeline_lock(work)
            _start_phase(3, "Content Understanding (Agent 2 - NLP)")
            logger.info(f"Using LLM: {settings.llm_provider}")
            activity_logger.log_activity(f"Using LLM Provider: {settings.llm_provider}", "INFO")
            stats["content"] = _run_batch(3, "Content Understanding Agent", ContentUnderstandingAgent,
                                          "Content Analysis", "NLP", limit=limit or 3)  # Small batch for LLM

            verify_pipeline_lock(work)
            _start_phase(4, "Entity Mapping (Agent 3)")
            stats["entities"] = _run_batch(4, "Entity Mapping Agent", EntityMappingAgent,
                                           "Entity Mapping", "Entity", limit=limit or 3)

            verify_pipeline_lock(work)
            _start_phase(5, "Market Regime Detection (Agent 5)")
            regime = _detect_regime(db)

            verify_pipeline_lock(work)
            _start_phase(6, "Surprise Quantification (Agent 4.5)")
            stats["surprise"] = _run_batch(6, "Surprise Quantification Agent", SurpriseQuantificationAgent,
                                           "Surprise Analysis", "Surprise", limit=limit or 10)

            verify_pipeline_lock(work)
            _start_phase(7, "Impact Scoring (Agent 4)")
            stats["impact"] = _run_batch(7, "Impact Scoring Agent", ImpactScoringAgent,
                                         "Impact Scoring", "Impact", limit=limit or 5)

            verify_pipeline_lock(work)
            _start_phase(8, "Prediction Generation (Agent 6)")
            stats["predictions"] = _run_batch(8, "Prediction Agent", PredictionAgent, "Prediction Generation",
                                              "Prediction", count='predictions_created', limit=limit or 5)
            _process_new_predictions(db)

            verify_pipeline_lock(work)
            _start_phase(9, "Trading Simulation (Agent 8.5)")
            stats["simulations"] = _run_batch(9, "Trading Simulation Agent", TradingSimulationAgent,
                                              "Trading Simulation", "Simulation", limit=20, lookback_days=7)

            end_time = datetime.now()
            duration = (end_time - start_time).total_seconds()
            _log_summary(stats, regime, duration, end_time)
            activity_logger.log_pipeline_complete("TradeMeUp MVP Pipeline", duration)

    except Exception as e:
        logger.error(f"❌ Pipeline failed: {e}", exc_info=True)
        activity_logger.log_agent_error("Pipeline", str(e))
        raise


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the complete MVP pipeline once")
    parser.add_argument('--limit', type=int, help='Articles per analysis phase')
    parser.add_argument('--quick', action='store_true',
                        help=f'Quick test with {QUICK_TEST_LIMIT} articles per phase')
    parser.add_argument('--verbose', action='store_true', help='Debug logging')
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be at least 1')
    if args.quick:
        args.limit = QUICK_TEST_LIMIT
    return args


if __name__ == "__main__":
    args = parse_args()
    if args.verbose:
        logging.getLogger('src').setLevel(logging.DEBUG)
    main(limit=args.limit)
