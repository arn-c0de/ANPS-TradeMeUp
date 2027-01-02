"""
Continuous Pipeline Runner
Runs the pipeline continuously in the background, checking for new articles periodically

Performance & Hardening Features:
- Graceful shutdown with signal handling
- Exponential backoff on errors
- Memory monitoring and limits
- Dynamic batch sizing
- Connection pooling
- Performance metrics
"""
import logging
import signal
import sys
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psutil
from sqlalchemy import func, select
from sqlalchemy.engine import Connection

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.agents import build_agent
from src.agents.ab_testing_agent import ABTestingAgent
from src.agents.confidence_calibration_agent import ConfidenceCalibrationAgent
from src.agents.content_understanding_agent import ContentUnderstandingAgent
from src.agents.correlation_analysis_agent import CorrelationAnalysisAgent
from src.agents.data_quality_agent import DataQualityAgent
from src.agents.entity_mapping_agent import EntityMappingAgent, entity_attempts_left

# NEW AGENTS from Phase 2
from src.agents.fact_verification_agent import FactVerificationAgent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.ingestion_agent import IngestionAgent
from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION, MetaStrategyAgent
from src.agents.model_performance_monitor import ModelPerformanceMonitor
from src.agents.prediction_agent import PredictionAgent
from src.agents.regime_detection_agent import RegimeDetectionAgent
from src.agents.scenario_generation_agent import ScenarioGenerationAgent
from src.agents.signal_decay_agent import SignalDecayAgent
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent, surprise_pending
from src.agents.trading_simulation_agent import TradingSimulationAgent
from src.config.settings import settings
from src.models.database import SessionLocal
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.system_logs import SystemLog
from src.services.entity_queries import predictable_entity_ids
from src.services.llm_service import llm_service
from src.services.news_records import is_recent
from src.utils.activity_logger import activity_logger
from src.utils.pipeline_control import is_pipeline_paused
from src.utils.pipeline_lock import (
    PipelineLock,
    PipelineLockLostError,
    try_pipeline_lock,
    verify_pipeline_lock,
)
from src.utils.script_logging import configure_script_logging

configure_script_logging()
logger = logging.getLogger(__name__)

# Starting batch size per phase, and the ceiling each may grow to when
# iterations are running comfortably. Both are keyed by a phase's `batch_key`.
INITIAL_BATCH_SIZES = {
    'quality': 50,
    'content': 30,
    'entity': 30,        # Same as content, so that no backlog builds up between them
    'surprise': 30,
    'impact': 30,
    'decay': 50,
    'prediction': 50,
    'simulation': 50,
    'fact_verification': 30,
    'correlation': 10,   # Lower because it's computation-heavy
    'calibration': 20,
    'meta_strategy': 10,  # Creates ensemble predictions
    'scenarios': 5,
}

MAX_BATCH_SIZES = {
    'quality': 100,
    'content': 50,
    'entity': 50,
    'surprise': 50,
    'impact': 50,
    'decay': 100,
    'prediction': 100,
    'simulation': 100,
    'fact_verification': 50,
    'correlation': 20,
    'calibration': 30,
    'meta_strategy': 20,
    # Bounded by the number of defined scenario types, so growing past it
    # would be a no-op.
    'scenarios': 5,
}

DEFAULT_MAX_BATCH_SIZE = 50
MIN_BATCH_SIZE = 5

# Selection criteria of the agents, mirrored by the pending-work count. Rows an
# agent never picks up must not count as a backlog.
MIN_QUALITY_FOR_CONTENT = 0.6
PREDICTION_LOOKBACK_DAYS = 7
PREDICTION_HORIZONS = ('1d', '5d', '20d')

FEED_FETCH_METHOD = 'fetch_all_rss_feeds'

RESOLVE_INTERVAL_SECONDS = 3600

# Correlations rest on daily closes, which change once a day.
CORRELATION_INTERVAL_SECONDS = 3600

# Brief pause between iterations while a backlog is still being worked off.
BACKLOG_PAUSE_SECONDS = 2

# How often a paused worker checks whether it was resumed.
PAUSE_CHECK_SECONDS = 5

# An iteration slower than this shrinks batches; faster than SPEEDUP_SECONDS
# (with no recent errors) grows them.
SLOWDOWN_SECONDS = 300
SPEEDUP_SECONDS = 120


@dataclass(frozen=True)
class PipelinePhase:
    """One step of a pipeline iteration.

    Every phase does the same thing - check for a stop request, announce
    itself, drive one agent method, log the result - so that shape lives once
    in :meth:`ContinuousPipeline._run_phase` and the phases are just data.
    """

    number: float
    name: str                                   # shown in the activity log
    agent_class: type | None = None
    method: str = 'process_batch'
    batch_key: str | None = None                # key into self.batch_sizes
    kwargs: Mapping[str, object] = field(default_factory=dict)
    setting: str | None = None                  # settings flag gating this phase
    handler: str | None = None                  # ContinuousPipeline method instead of an agent
    optional: bool = False                      # failure warns instead of aborting
    min_interval: int = 0                       # seconds between two successful runs


# Ordered pipeline. `process_batch` is what actually writes records; a phase
# that calls `get_statistics` only reports on work someone else did.
PHASES: tuple[PipelinePhase, ...] = (
    PipelinePhase(1, 'Data Ingestion', IngestionAgent, method=FEED_FETCH_METHOD),
    PipelinePhase(2, 'Quality Assessment', DataQualityAgent, batch_key='quality'),
    PipelinePhase(3, 'Content Analysis', ContentUnderstandingAgent, batch_key='content'),
    PipelinePhase(4, 'Entity Mapping', EntityMappingAgent, batch_key='entity'),
    PipelinePhase(5, 'Market Regime', RegimeDetectionAgent, method='update_regime'),
    PipelinePhase(6, 'Surprise Quantification', SurpriseQuantificationAgent,
                  batch_key='surprise'),
    PipelinePhase(7, 'Impact Scoring', ImpactScoringAgent, batch_key='impact'),
    # Phases 8 and 9 called get_statistics(), which only counts existing rows.
    # No decay model and no entity correlation was ever created by the
    # pipeline, so both counts stayed at zero forever.
    PipelinePhase(8, 'Signal Decay Modeling', SignalDecayAgent, batch_key='decay'),
    PipelinePhase(9, 'Correlation Analysis', CorrelationAnalysisAgent,
                  batch_key='correlation', min_interval=CORRELATION_INTERVAL_SECONDS),
    PipelinePhase(10, 'Predictions', PredictionAgent, batch_key='prediction'),
    PipelinePhase(10.5, 'Auto-Processing Predictions',
                  handler='_auto_process_predictions', optional=True),
    PipelinePhase(10.6, 'Horizon Outcomes',
                  handler='_resolve_horizon_outcomes', optional=True),
    PipelinePhase(11, 'Trading Simulation', TradingSimulationAgent,
                  batch_key='simulation', kwargs={'lookback_days': 7}),
    PipelinePhase(12, 'Scenario Generation', ScenarioGenerationAgent,
                  batch_key='scenarios', setting='enable_scenarios'),
    PipelinePhase(13, 'Fact Verification', FactVerificationAgent,
                  batch_key='fact_verification', setting='enable_fact_checking'),
    PipelinePhase(14, 'Confidence Calibration', ConfidenceCalibrationAgent,
                  batch_key='calibration', setting='enable_calibration'),
    PipelinePhase(15, 'Meta-Strategy Ensemble', MetaStrategyAgent,
                  batch_key='meta_strategy', setting='enable_meta_strategy'),
    # Reporting-only phases: these two genuinely just summarise past results.
    PipelinePhase(16, 'Performance Monitoring', ModelPerformanceMonitor,
                  method='get_statistics'),
    PipelinePhase(17, 'A/B Testing', ABTestingAgent, method='get_statistics'),
)

# Attach DB log handler so pipeline logs appear in the dashboard log viewer
try:
    from src.utils.db_log_handler import attach_db_handler as _attach
    _attach(source="pipeline")
except Exception:
    pass


class PhasesFailedError(RuntimeError):
    """Some phases of an iteration failed; the others were completed."""


class ContinuousPipeline:
    """Continuously running pipeline for production mode with performance optimization"""

    def __init__(self, check_interval: int = 300, max_memory_mb: int = 2048):
        """
        Initialize continuous pipeline

        Args:
            check_interval: Seconds between pipeline runs (default: 300 = 5 minutes)
            max_memory_mb: Maximum memory usage in MB before forcing garbage collection
        """
        self.check_interval = check_interval
        self.max_memory_mb = max_memory_mb
        self.running = False
        self._stop_requested = False
        self._paused = False
        self._last_pending: dict[str, int] = {}
        self._last_fetch: float | None = None  # monotonic time of the last feed fetch
        self._last_resolve: float | None = None  # the same for horizon outcomes
        self.db: object | None = None
        self.started_at_utc: datetime | None = None

        # Performance metrics
        self._last_run: dict[str, float] = {}  # monotonic time, for phases with a min_interval
        self._phase_seconds: dict[str, float] = {}  # of the current iteration
        self.iteration_times = deque(maxlen=20)  # Last 20 iteration times
        self.error_count = 0
        self.consecutive_errors = 0
        self.backoff_time = 5  # Initial backoff time in seconds

        # Dynamic batch sizes (will be adjusted based on performance)
        self.batch_sizes = dict(INITIAL_BATCH_SIZES)

        # Setup signal handlers for graceful shutdown
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        # Display pipeline phase configuration
        self._display_phase_configuration()

        logger.info(f"Pipeline initialized with max_memory={max_memory_mb}MB, check_interval={check_interval}s")

    def _display_phase_configuration(self):
        """Display which pipeline phases are enabled/disabled"""
        logger.info("=" * 80)
        logger.info("Pipeline Phase Configuration")
        logger.info("=" * 80)

        enabled_phases = []
        disabled_phases = []

        # Derived from PHASES so a newly gated phase shows up here on its own.
        for phase in PHASES:
            if phase.setting is None:
                continue
            label = f"Phase {phase.number:g}: {phase.name}"
            if self._phase_is_enabled(phase):
                enabled_phases.append(label)
            else:
                disabled_phases.append(label)

        if enabled_phases:
            logger.info("✅ ENABLED Phases:")
            for phase in enabled_phases:
                logger.info(f"   • {phase}")

        if disabled_phases:
            logger.info("❌ DISABLED Phases (skipped to save tokens/resources):")
            for phase in disabled_phases:
                logger.info(f"   • {phase}")

        if not enabled_phases and not disabled_phases:
            logger.info("⚠️  No phase configuration found")

        logger.info("=" * 80)

    def _signal_handler(self, signum, frame):
        """Handle shutdown signals gracefully"""
        # The signal can interrupt an active database call or a log write.
        self._stop_requested = True
        self.running = False

    def _check_memory(self) -> float:
        """Check current memory usage and trigger GC if needed"""
        process = psutil.Process()
        memory_mb = process.memory_info().rss / 1024 / 1024

        if memory_mb > self.max_memory_mb:
            logger.warning(f"Memory usage {memory_mb:.1f}MB exceeds limit {self.max_memory_mb}MB, forcing GC")
            import gc
            gc.collect()
            memory_mb = process.memory_info().rss / 1024 / 1024
            logger.info(f"Post-GC memory: {memory_mb:.1f}MB")

        return memory_mb

    def _adjust_batch_sizes(self, duration: float):
        """Dynamically adjust batch sizes based on iteration performance"""
        if duration > SLOWDOWN_SECONDS:
            for key, size in self.batch_sizes.items():
                self.batch_sizes[key] = max(MIN_BATCH_SIZE, int(size * 0.8))
            logger.info(f"Reduced batch sizes due to slow iteration: {self.batch_sizes}")

        elif duration < SPEEDUP_SECONDS and self.consecutive_errors == 0:
            for key, size in self.batch_sizes.items():
                ceiling = MAX_BATCH_SIZES.get(key, DEFAULT_MAX_BATCH_SIZE)
                self.batch_sizes[key] = min(ceiling, int(size * 1.2))
            logger.info(f"Increased batch sizes due to good performance: {self.batch_sizes}")

    def _get_avg_iteration_time(self) -> float:
        """Calculate average iteration time from recent history"""
        if not self.iteration_times:
            return 0.0
        return sum(self.iteration_times) / len(self.iteration_times)

    def _stop_requested_via_db(self) -> bool:
        """Check whether the GUI requested a stop through the shared DB log table."""
        if self.started_at_utc is None:
            return False

        try:
            with SessionLocal() as db:
                request = (
                    db.scalar(select(SystemLog)
                    .where(
                        SystemLog.source == "control",
                        SystemLog.component == "continuous_pipeline",
                        SystemLog.message == "STOP_REQUEST",
                        SystemLog.timestamp >= self.started_at_utc,
                    )
                    .order_by(SystemLog.timestamp.desc())
                    .limit(1))
                )
        except Exception as exc:
            logger.debug(f"Failed to read external stop request: {exc}")
            return False

        return request is not None

    def _check_for_external_stop(self):
        """Stop the worker when the GUI sends a shared stop request."""
        if self._stop_requested:
            raise KeyboardInterrupt
        if self._stop_requested_via_db():
            logger.info("External stop request detected from GUI control.")
            activity_logger.log_activity("Continuous Pipeline stop request acknowledged", "INFO")
            raise KeyboardInterrupt

    def _is_paused(self) -> bool:
        """Whether the GUI paused the pipeline. Keeps the last known state if the check fails."""
        try:
            paused = is_pipeline_paused()
        except Exception as exc:
            logger.warning("Could not read the pause state (%s)", type(exc).__name__)
            return self._paused
        if paused != self._paused:
            self._paused = paused
            activity_logger.log_activity(
                f"Continuous Pipeline {'PAUSED' if paused else 'RESUMED'}", "INFO"
            )
        return paused

    def _sleep_with_stop_check(self, seconds: int):
        """Sleep in short chunks so stop requests are handled quickly."""
        remaining = max(0, int(seconds))
        while self.running and remaining > 0:
            self._check_for_external_stop()
            chunk = min(2, remaining)
            time.sleep(chunk)
            remaining -= chunk
        self._check_for_external_stop()

    def run(self):
        """Run the pipeline continuously with performance monitoring"""
        with try_pipeline_lock(PipelineLock.CONTINUOUS) as singleton:
            if singleton is None:
                logger.info("A continuous worker is already running on this database.")
                return
            try:
                self._run_loop(singleton)
            except KeyboardInterrupt:
                logger.info("Stop requested. Shutting down the continuous pipeline.")
            finally:
                self.stop()

    def _run_loop(self, singleton: Connection):
        self.running = True
        self.started_at_utc = datetime.now(UTC)
        activity_logger.log_activity("Continuous Pipeline Mode STARTED", "SUCCESS")
        logger.info(f"Starting continuous pipeline (check every {self.check_interval}s)")

        iteration = 0

        while self.running:
            try:
                self._check_for_external_stop()
                verify_pipeline_lock(singleton)
                if self._is_paused():
                    self._sleep_with_stop_check(PAUSE_CHECK_SECONDS)
                    continue
                with try_pipeline_lock(PipelineLock.WORK) as work:
                    if work is not None:
                        iteration += 1
                        pending = self._run_locked_iteration(iteration, singleton, work)

                if work is None:
                    logger.info("A manual pipeline job is active. Waiting to run the next iteration.")
                    self._sleep_with_stop_check(min(self.check_interval, 10))
                elif self._backlog_is_shrinking(pending):
                    breakdown = ", ".join(f"{stage}:{count}" for stage, count in pending.items())
                    logger.info(f"Found {sum(pending.values())} items pending ({breakdown})")
                    self._sleep_with_stop_check(BACKLOG_PAUSE_SECONDS)
                else:
                    logger.info(f"Waiting {self.check_interval}s before the next iteration.")
                    self._sleep_with_stop_check(self.check_interval)
            except PipelineLockLostError:
                raise
            except Exception as e:
                self.error_count += 1
                self.consecutive_errors += 1
                logger.error(f"Error in pipeline iteration #{iteration} (consecutive: {self.consecutive_errors}): {e}", exc_info=True)
                activity_logger.log_activity(f"Pipeline error: {e!s}", "ERROR")

                if self.consecutive_errors >= 5:
                    backoff_time = 600
                else:
                    backoff_time = self.backoff_time * (2 ** (self.consecutive_errors - 1))
                logger.warning(f"Backing off for {backoff_time}s before retry (consecutive errors: {self.consecutive_errors})")
                self._sleep_with_stop_check(backoff_time)

    def _run_locked_iteration(self, iteration: int, singleton: Connection, work: Connection) -> dict[str, int]:
        with SessionLocal() as self.db:
            try:
                start_time = datetime.now()

                # Check memory before iteration
                memory_before = self._check_memory()

                logger.info("=" * 60)
                logger.info(f"Pipeline Iteration #{iteration} - {start_time}")
                logger.info(f"Memory: {memory_before:.1f}MB | Avg Time: {self._get_avg_iteration_time():.1f}s | Batch Sizes: {self.batch_sizes}")
                logger.info("=" * 60)

                activity_logger.log_activity(f"Starting Pipeline Iteration #{iteration}", "INFO")

                # Token spend is measured per iteration, so the cost of a
                # configuration change can be read off consecutive iterations
                # rather than inferred from the provider's monthly bill.
                tokens_before = llm_service.get_usage()

                self._phase_seconds = {}
                self._run_pipeline_iteration(singleton, work)
                self._check_for_external_stop()

                # Track performance metrics
                duration = (datetime.now() - start_time).total_seconds()
                self.iteration_times.append(duration)
                self.consecutive_errors = 0  # Reset error counter on success
                self.backoff_time = 5  # Reset backoff time

                # Check memory after iteration
                memory_after = self._check_memory()
                memory_delta = memory_after - memory_before

                tokens_after = llm_service.get_usage()
                iteration_tokens = {
                    key: tokens_after[key] - tokens_before[key]
                    for key in ('prompt_tokens', 'cached_tokens', 'completion_tokens', 'total_tokens', 'calls')
                }

                logger.info(f"Iteration #{iteration} completed in {duration:.1f}s (avg: {self._get_avg_iteration_time():.1f}s)")
                logger.info(f"Memory delta: {memory_delta:+.1f}MB (now: {memory_after:.1f}MB)")
                logger.info(
                    "LLM tokens this iteration: %d prompt (%d from cache) + %d completion = %d over %d calls "
                    "(process total: %d)",
                    iteration_tokens['prompt_tokens'],
                    iteration_tokens['cached_tokens'],
                    iteration_tokens['completion_tokens'],
                    iteration_tokens['total_tokens'],
                    iteration_tokens['calls'],
                    tokens_after['total_tokens'],
                )
                activity_logger.log_activity(f"Iteration #{iteration} completed in {duration:.1f}s{self._slowest_phases()}{self._token_summary(iteration_tokens)}", "SUCCESS")

                # Adjust batch sizes based on performance
                self._adjust_batch_sizes(duration)

                return self._count_pending_work()
            finally:
                self.db = None

    def _slowest_phases(self) -> str:
        """The phases worth optimizing, e.g. ' (Content Analysis 26s, Entity Mapping 14s)'."""
        slowest = sorted(self._phase_seconds.items(), key=lambda item: -item[1])[:4]
        named = ", ".join(f"{name} {seconds:.0f}s" for name, seconds in slowest if seconds >= 1)
        return f" ({named})" if named else ""

    @staticmethod
    def _token_summary(tokens: dict[str, int]) -> str:
        """Token use for the activity log, e.g. ', 9,000 tokens in 10 calls (5,000 cached)'."""
        if not tokens['calls']:
            return ""
        return (f", {tokens['total_tokens']:,} tokens in {tokens['calls']} calls "
                f"({tokens['cached_tokens']:,} cached)")

    def _backlog_is_shrinking(self, pending: dict[str, int]) -> bool:
        """Whether another iteration right away is likely to get work done.

        Some rows stay pending for good, e.g. an article that names no tradeable
        entity. Looping on "anything pending" refetched every feed and sent
        those articles to the LLM again every two seconds.
        """
        previous, self._last_pending = self._last_pending, pending
        return any(
            0 < count and count < previous.get(stage, count + 1)
            for stage, count in pending.items()
        )

    @staticmethod
    def _count_pending_work() -> dict[str, int]:
        """Count rows still waiting at each pipeline stage.

        Drives the decision between looping straight into another iteration and
        sleeping until new articles arrive. Returns zeros if the check itself
        fails - a counting problem must not stall the pipeline.
        """
        from src.models.analysis import ImpactScore, SurpriseScore
        from src.models.data_quality import DataQualityScore
        from src.models.entities import NewsEntityMapping
        from src.models.predictions import Prediction

        def missing_for(db, related_model, *criteria):
            """ProcessedNews rows with no matching row in ``related_model``."""
            return db.scalar(select(func.count()).select_from(select(ProcessedNews).outerjoin(
                related_model, ProcessedNews.news_id == related_model.news_id
            ).where(related_model.news_id.is_(None), *criteria).subquery()))

        try:
            with SessionLocal() as db:
                unassessed = db.scalar(select(func.count()).select_from(RawNews).where(
                    ~RawNews.quality_score.any()
                ))

                # Quality-checked RawNews that has not been through NLP yet.
                unanalyzed = db.scalar(select(func.count()).select_from(select(RawNews).where(
                    RawNews.quality_score.any(
                        DataQualityScore.quality_score >= MIN_QUALITY_FOR_CONTENT
                    ),
                    is_recent(),
                ).outerjoin(
                    ProcessedNews, RawNews.news_id == ProcessedNews.news_id
                ).where(ProcessedNews.news_id.is_(None)).subquery()))

                # Predictions reference articles through a JSON array, so there
                # is no join to count them directly. Estimate instead: each
                # high-impact score should yield one prediction per horizon.
                cutoff = datetime.now(UTC) - timedelta(days=PREDICTION_LOOKBACK_DAYS)
                high_impact = db.scalar(select(func.count()).select_from(ImpactScore).where(
                    ImpactScore.impact_score >= settings.min_prediction_impact_threshold,
                    ImpactScore.created_at >= cutoff,
                    ImpactScore.entity_id.in_(predictable_entity_ids()),
                ))
                # Predictions carry the impact score's time as `timestamp`;
                # ensembles are derived and answer no impact score.
                existing_predictions = db.scalar(select(func.count()).select_from(Prediction).where(
                    Prediction.timestamp >= cutoff,
                    Prediction.model_version != ENSEMBLE_MODEL_VERSION,
                    Prediction.entity_id.in_(predictable_entity_ids()),
                ))
                unpredicted = max(
                    0, high_impact * len(PREDICTION_HORIZONS) - existing_predictions
                )

                return {
                    'assessed': unassessed,
                    'analyzed': unanalyzed,
                    'mapped': missing_for(db, NewsEntityMapping, entity_attempts_left()),
                    'surprised': missing_for(
                        db, SurpriseScore, surprise_pending()
                    ),
                    'scored': missing_for(
                        db, ImpactScore, ProcessedNews.news_id.in_(select(NewsEntityMapping.news_id))
                    ),
                    'predicted': unpredicted,
                }
        except Exception as e:
            logger.error(f"Error checking pending work: {e}", exc_info=True)
            return {}

    def _phase_is_enabled(self, phase: PipelinePhase) -> bool:
        """Whether a settings-gated phase should run this iteration."""
        return phase.setting is None or bool(getattr(settings, phase.setting, False))

    def _feeds_are_due(self) -> bool:
        """Whether ``check_interval`` has passed since the last feed fetch.

        Iterations that only work off a backlog follow each other within
        seconds and must not download every feed again.
        """
        return (
            self._last_fetch is None
            or time.monotonic() - self._last_fetch >= self.check_interval
        )

    def _auto_process_predictions(self):
        """Phase 10.5: turn fresh predictions into outcomes and simulations."""
        from src.services.auto_prediction_processor import auto_processor

        # Cover the predictions made since the previous iteration, plus slack.
        lookback_minutes = int(self.check_interval / 60) + 10
        stats = auto_processor.process_new_predictions(
            self.db, lookback_minutes=lookback_minutes
        )

        if stats['total_found'] > 0:
            logger.info(
                f"Auto-processed {stats['total_found']} predictions: "
                f"{stats['outcomes_created']} outcomes, "
                f"{stats['simulations_created']} simulations"
            )
        return stats

    def _resolve_horizon_outcomes(self):
        """Phase 10.6: store the returns of predictions whose horizon has ended.

        Daily bars finish once a day, so checking hourly is enough.
        """
        started = time.monotonic()
        if self._last_resolve is not None and started - self._last_resolve < RESOLVE_INTERVAL_SECONDS:
            return None

        from src.services.horizon_outcomes import resolve_horizon_outcomes

        stats = resolve_horizon_outcomes(self.db)
        # Only a run that finished counts; a failed one is tried again next time
        self._last_resolve = started
        if stats['resolved'] or stats['errors']:
            logger.info(f"Horizon outcomes: {stats}")
        return stats

    def _run_phase(self, phase: PipelinePhase):
        """Run one phase and return its result (None if skipped or it failed softly)."""
        if not self._phase_is_enabled(phase):
            logger.debug(
                f"Phase {phase.number}: {phase.name} skipped "
                f"(disabled via {phase.setting})"
            )
            return None

        is_fetch = phase.method == FEED_FETCH_METHOD
        if is_fetch and not self._feeds_are_due():
            logger.debug("Feeds were fetched less than %ss ago, skipping", self.check_interval)
            return None

        last_run = self._last_run.get(phase.name)
        if last_run is not None and time.monotonic() - last_run < phase.min_interval:
            return None

        self._check_for_external_stop()
        started = time.monotonic()
        activity_logger.log_phase(phase.number, phase.name)

        try:
            if phase.handler:
                result = getattr(self, phase.handler)()
            else:
                # build_agent passes self.db only to agents that still take one.
                agent = build_agent(phase.agent_class, self.db)
                kwargs = dict(phase.kwargs)
                if phase.batch_key:
                    kwargs['limit'] = self.batch_sizes[phase.batch_key]
                result = getattr(agent, phase.method)(**kwargs)
        except Exception as e:
            if not phase.optional:
                raise
            # An optional phase must not take the whole iteration down.
            logger.warning(f"Phase {phase.number} ({phase.name}) failed: {e}")
            return None
        finally:
            self._phase_seconds[phase.name] = time.monotonic() - started

        self._last_run[phase.name] = started
        if is_fetch:
            self._last_fetch = started

        # Handlers phrase their own result line; agent phases get the generic one.
        if not phase.handler:
            logger.info(f"{phase.name}: {result}")
        return result

    def _run_pipeline_iteration(self, singleton: Connection, work: Connection):
        """Run one complete pipeline iteration with dynamic batch sizes

        Returns:
            Number of new articles ingested

        Raises:
            PhasesFailedError: After the last phase, if any of them failed

        NOTE: Agents now create their own scoped sessions for isolation.
        No shared session is passed to agents.
        """
        try:
            new_articles = 0
            failed = []

            for phase in PHASES:
                verify_pipeline_lock(singleton)
                verify_pipeline_lock(work)
                # Ending the iteration releases the work lock, so manual runs are
                # possible during a pause. Unprocessed articles stay pending.
                if self._is_paused():
                    break
                # Every phase has a backlog of its own, so a failure in one must
                # not keep the others from working theirs off. A lost database
                # still ends the iteration, in the lock check above.
                try:
                    result = self._run_phase(phase)
                except Exception as e:
                    logger.error(f"Phase {phase.number:g} ({phase.name}) failed: {e}", exc_info=True)
                    failed.append(f"{phase.name}: {str(e).partition(chr(10))[0]}")
                    if self.db is not None:
                        self.db.rollback()
                    continue

                # Ingestion reports {feed: count}; the caller wants the total.
                if phase.method == FEED_FETCH_METHOD and result:
                    new_articles = sum(result.values())

            # Reported at the end, so that the caller still backs off
            if failed:
                raise PhasesFailedError("; ".join(failed))
            return new_articles

        except Exception as e:
            logger.error(f"Error in pipeline iteration: {e}", exc_info=True)
            raise

    def stop(self):
        """Stop the continuous pipeline gracefully"""
        logger.info("Stopping continuous pipeline...")
        activity_logger.log_activity("Continuous Pipeline STOPPED", "INFO")
        self.running = False

        # Close DB connection if still open
        if self.db:
            try:
                logger.info("Closing database connection...")
                self.db.close()
            except Exception as e:
                logger.error(f"Error closing DB on shutdown: {e}")
            finally:
                self.db = None

        # Log final statistics
        logger.info("Pipeline Statistics:")
        logger.info(f"  - Total Errors: {self.error_count}")
        logger.info(f"  - Avg Iteration Time: {self._get_avg_iteration_time():.1f}s")
        if self.iteration_times:
            logger.info(f"  - Min/Max Iteration: {min(self.iteration_times):.1f}s / {max(self.iteration_times):.1f}s")

        total_usage = llm_service.get_usage()
        logger.info(
            "  - LLM Tokens: %d prompt (%d from cache) + %d completion = %d over %d calls",
            total_usage['prompt_tokens'],
            total_usage['cached_tokens'],
            total_usage['completion_tokens'],
            total_usage['total_tokens'],
            total_usage['calls'],
        )
        logger.info("Shutdown complete.")


def main():
    """Main entry point"""
    import argparse

    parser = argparse.ArgumentParser(
        description='Run TradeMeUp pipeline continuously with performance optimization',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run with defaults (5min interval, 2GB memory limit)
  python run_continuous_pipeline.py

  # Check every 2 minutes with 4GB memory limit
  python run_continuous_pipeline.py --interval 120 --max-memory 4096

  # Aggressive mode (1min checks, 8GB memory)
  python run_continuous_pipeline.py --interval 60 --max-memory 8192
        """
    )
    parser.add_argument(
        '--interval',
        type=int,
        default=settings.pipeline_interval_minutes * 60,
        help='Seconds between pipeline runs (default: PIPELINE_INTERVAL_MINUTES)'
    )
    parser.add_argument(
        '--max-memory',
        type=int,
        default=2048,
        help='Maximum memory usage in MB before forcing GC (default: 2048)'
    )

    args = parser.parse_args()
    if args.interval < 1:
        parser.error("--interval must be at least 1")
    if args.max_memory < 1:
        parser.error("--max-memory must be at least 1")

    pipeline = ContinuousPipeline(
        check_interval=args.interval,
        max_memory_mb=args.max_memory
    )

    pipeline.run()


if __name__ == "__main__":
    main()
