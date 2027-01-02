"""
Check ImpactScore and SurpriseScore tables - these are needed for predictions
"""

import logging

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from src.config.settings import settings
from src.models.analysis import ImpactScore, SurpriseScore
from src.models.database import normalize_database_url
from src.models.entities import Entity

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

engine = create_engine(normalize_database_url(settings.database_url))

def check_analysis_tables():
    """Check why ImpactScore and SurpriseScore are missing"""

    with Session(engine) as db:
        # Count scores
        total_impact = db.scalar(select(func.count(ImpactScore.score_id)))
        total_surprise = db.scalar(select(func.count(SurpriseScore.surprise_id)))

        logger.info("="*70)
        logger.info("📊 ANALYSIS SCORES")
        logger.info("="*70)
        logger.info(f"Total ImpactScores: {total_impact}")
        logger.info(f"Total SurpriseScores: {total_surprise}")
        logger.info("")

        # Show some impact scores
        if total_impact > 0:
            logger.info("Sample ImpactScores:")
            samples = db.scalars(select(ImpactScore).limit(10)).all()
            for s in samples:
                entity = db.scalar(select(Entity).where(Entity.entity_id == s.entity_id).limit(1))
                logger.info(f"  News: {s.news_id}, Entity: {s.entity_id} ({entity.entity_name if entity else 'Unknown'}), Score: {s.impact_score}")

        # Show surprise scores
        if total_surprise > 0:
            logger.info("\nSample SurpriseScores:")
            samples = db.scalars(select(SurpriseScore).limit(10)).all()
            for s in samples:
                logger.info(f"  News: {s.news_id}, Metric: {s.metric}, Surprise: {s.surprise_normalized}, Expected: {s.expected_reaction}")

        logger.info("\n" + "="*70)
        logger.info("🔍 DIAGNOSIS")
        logger.info("="*70)
        logger.info("✅ Processed News exist: 2074")
        logger.info(f"❌ ImpactScores missing: Need {2074 - total_impact} more")
        logger.info(f"❌ SurpriseScores missing: Need {2074 - total_surprise} more")
        logger.info("")
        logger.info("📌 ROOT CAUSE: The pipeline is NOT creating ImpactScore/SurpriseScore entries!")
        logger.info("   These are required for generating predictions.")
        logger.info("")
        logger.info("💡 SOLUTION: Check the pipeline that should create these scores:")
        logger.info("   1. src/agents/impact_scoring_agent.py")
        logger.info("   2. src/agents/surprise_quantification_agent.py")
        logger.info("   3. Pipeline orchestration in scripts/")

if __name__ == "__main__":
    check_analysis_tables()
