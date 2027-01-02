"""Run a single agent by hand; without --agent the ingestion agent.

The numbers match the "Single Agent" menu in scripts/runtime/run_pipeline.sh.
"""
import argparse
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import logging

from src.agents import build_agent
from src.agents.content_understanding_agent import ContentUnderstandingAgent
from src.agents.data_quality_agent import DataQualityAgent
from src.agents.entity_mapping_agent import EntityMappingAgent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.ingestion_agent import IngestionAgent
from src.agents.prediction_agent import PredictionAgent
from src.agents.regime_detection_agent import RegimeDetectionAgent
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent
from src.config.settings import settings
from src.models.database import SessionLocal
from src.utils.pipeline_lock import exclusive_pipeline_work, verify_pipeline_lock
from src.utils.script_logging import configure_script_logging

configure_script_logging()
logger = logging.getLogger(__name__)


INGESTION = 1
BATCH_AGENTS = {
    2: DataQualityAgent,
    3: ContentUnderstandingAgent,
    4: EntityMappingAgent,
    5: ImpactScoringAgent,
    6: SurpriseQuantificationAgent,
    7: RegimeDetectionAgent,
    8: PredictionAgent,
}


def run_agent(number: int):
    """Run one batch of the chosen agent."""
    if number == INGESTION:
        run_ingestion()
        return
    agent_class = BATCH_AGENTS[number]
    with exclusive_pipeline_work(), SessionLocal() as db:
        logger.info(f"Running {agent_class.__name__}...")
        logger.info(f"Result: {build_agent(agent_class, db).process_batch()}")


def run_ingestion():
    """Run the ingestion agent."""
    logger.info("Starting ingestion agent...")

    try:
        with exclusive_pipeline_work() as work, SessionLocal() as db:
            agent = IngestionAgent(db)

            # Fetch from RSS feeds
            logger.info("Fetching from RSS feeds...")
            rss_results = agent.fetch_all_rss_feeds()
            logger.info(f"RSS results: {rss_results}")

            # Fetch from News API (if key is available)
            if settings.news_api_key:
                verify_pipeline_lock(work)
                logger.info("Fetching from News API...")
                api_count = agent.fetch_news_api(settings.news_api_key)
                logger.info(f"News API: {api_count} new articles")

            # Print statistics
            stats = agent.get_statistics()
            logger.info("=== Ingestion Statistics ===")
            logger.info(f"Total articles in database: {stats['total_articles']}")
            logger.info(f"Articles by source: {stats['by_source']}")
            logger.info(f"Articles in last 24h: {stats['last_24_hours']}")

    except Exception as e:
        logger.error(f"Error running ingestion agent: {e}")
        raise

    logger.info("Ingestion complete!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run a single agent once")
    parser.add_argument('--agent', type=int, default=INGESTION, choices=[INGESTION, *BATCH_AGENTS],
                        help='Agent number from the "Single Agent" menu (default: 1, ingestion)')
    run_agent(parser.parse_args().agent)
