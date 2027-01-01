"""
Test script to demonstrate live logging functionality
"""

import sys
import time
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from src.utils.activity_logger import ActivityLogger, activity_logger


def test_live_logging(tmp_path, monkeypatch):
    logger = ActivityLogger(str(tmp_path))
    monkeypatch.setattr(logger, "_write_to_db", lambda *args: None)
    _exercise_live_logging(logger, lambda _: None)

    for path in (logger.activity_log, logger.dashboard_log):
        content = path.read_text(encoding="utf-8")
        assert "Test Pipeline" in content
        assert "Connection timeout to external API" in content
        assert "COMPLETED" in content


def _exercise_live_logging(logger, pause):
    """Produce the sample events in the test or the interactive demo."""

    print("\n" + "=" * 70)
    print("🧪 TESTING LIVE LOGGING SYSTEM")
    print("=" * 70)
    print("\n📊 Open the dashboard at http://localhost:8050 to see live updates!\n")

    pause(2)

    # Simulate pipeline start
    logger.log_pipeline_start("Test Pipeline")
    pause(1)

    # Simulate Phase 1
    logger.log_phase(1, "Data Collection")
    pause(1)

    logger.log_agent_start("Ingestion Agent", "1")
    pause(1)

    # Simulate processing
    for i in range(1, 6):
        logger.log_agent_processing("Ingestion Agent", f"Article {i}", i, 5)
        pause(0.5)

    logger.log_agent_success("Ingestion Agent", 5, 2.5)
    pause(1)

    # Simulate Phase 2
    logger.log_phase(2, "Quality Assessment")
    pause(1)

    logger.log_agent_start("Quality Agent", "2")
    pause(1)

    for i in range(1, 4):
        logger.log_agent_processing("Quality Agent", f"Article {i}", i, 3)
        pause(0.5)

    logger.log_agent_success("Quality Agent", 3, 1.5)
    pause(1)

    # Simulate Phase 3 with LLM
    logger.log_phase(3, "Content Understanding (LLM)")
    pause(1)

    logger.log_activity("Using LLM Provider: ollama (mistral)", "INFO")
    pause(0.5)

    logger.log_agent_start("Content Agent", "3")
    pause(1)

    for i in range(1, 4):
        logger.log_agent_processing("Content Agent", f"Analyzing Article {i}", i, 3)
        pause(2)  # LLM is slower

    logger.log_agent_success("Content Agent", 3, 6.0)
    pause(1)

    # Simulate error in Phase 4
    logger.log_phase(4, "Entity Mapping")
    pause(1)

    logger.log_agent_start("Entity Agent", "4")
    pause(1)

    logger.log_agent_processing("Entity Agent", "Article 1", 1, 2)
    pause(0.5)

    logger.log_agent_error("Entity Agent", "Connection timeout to external API")
    pause(2)

    # Retry and succeed
    logger.log_activity("Retrying with local extraction...", "INFO")
    pause(1)

    logger.log_agent_success("Entity Agent", 2, 1.2)
    pause(1)

    # Pipeline complete
    logger.log_pipeline_complete("Test Pipeline", 25.0)

    print("\n" + "=" * 70)
    print("✅ TEST COMPLETED!")
    print("=" * 70)
    print("\n📁 Log files created:")
    print(f"   - {logger.activity_log}")
    print(f"   - {logger.dashboard_log}")
    print("\n💡 Check the dashboard to see live updates!")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    _exercise_live_logging(activity_logger, time.sleep)
