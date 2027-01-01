# Changelog

**Last updated:** 2027-01-01

All notable changes to this project will be documented in this file.

## [1.0.6] - 2027-01-01

### Changed (run.sh)
- `start` and `restart` update the images first, so new code and migrations are
  always applied. Without a network they continue with the existing images
- After every start, the prediction model is trained if it is missing or older than
  30 days, and finished predictions are scored. This runs in the background and
  logs to `logs/maintenance.log`; `./run.sh maintain` runs it in the foreground
- Automatic training only saves a model that has enough samples and beats always
  naming the most frequent direction

### Changed (accuracy per horizon)
- Calibration, model weights, performance monitoring, A/B tests and the accuracy
  chart score each prediction by the return over its own horizon. Before, 1-day,
  5-day and 20-day predictions shared one value that kept moving with the market.
  The live performance of a prediction is unchanged
- New migration `horizon_outcomes`. The pipeline fills the new columns step by
  step; `scripts/backfill_prediction_performance.py` fills them for all history
- Training labels for news during a session start at that day's close, no longer
  one session later, and ignore the unfinished bar of the current day. Models
  trained before should be retrained
- Trading simulations take the return over the horizon as their actual return.
  Before, they mostly kept the value from minutes after the prediction
- The realised return no longer enters the risk score of a simulation. It let
  the outcome influence decision, position size and exit levels. Its weight is
  spread over the other risk components
- Simulations whose horizon has ended keep their decision and exit levels. The
  pipeline recalculated them with the current price in every iteration
- Financing and borrow costs of 5 and 20-day simulations include weekends
- Simulated costs apply to the 250 USD position that is assumed, not to 100
  shares. Costs of normally priced stocks rise, mostly through the minimum
  commission, and small expected returns are held more often
- The prediction details show the result at the end of the horizon
- The dashboard shows the accuracy of the last 30 days for 1, 5 and 20 days, next
  to the score of always naming the most frequent direction
- Top performers rank by expected gain, so sells are no longer always last, and
  count 5 and 20 trading sessions as 7 and 28 days
- One simulation without cost data no longer hides the whole simulations table

### Changed (dashboard layout)
- Filters sit in the card of the table they belong to, and related cards share a
  row and a height
- The news feed is grouped by day with one line per article, the agent tests by
  tier with one line per agent
- Settings are one line per option; deleting data has its own danger zone
- Panels show a placeholder while they load. Charts no longer start as white areas
- The price chart uses the full height of the window and the colors of the theme
- Row actions are icon buttons, and chart tools appear when pointing at a chart
- New README screenshots with demo data

### Performance
- Refreshing tabs only send and redraw what changed (`live_callback`), so charts
  also keep their zoom between refreshes
- The statistics tab refreshes every 30 seconds instead of every 5; filters and
  opening the tab still apply at once
- The dashboard starts faster: hidden tabs load when they are opened, no longer
  together with the page
- The browser no longer works at full load while the dashboard is open. The
  prediction, simulation, news and log tables are only mounted while their tab is
  open, and the news and simulation tables are only sent again when they changed
- Hidden dashboard tabs no longer query the database. All tabs stay mounted, and
  every one refreshed on each 5-second interval; now only the visible tab does,
  plus once when it is opened
- Statistics, dashboard metrics, top performers, news feed and entity table
  aggregate in SQL instead of loading whole tables into Python. The entity table
  also no longer multiplies mentions by impact scores
- Index trends use the shared market data cache instead of downloading every
  index again on each refresh
- New migration `dashboard_query_idx` adds missing indexes, and creates
  `fact_verifications` and `chart_overlays` for databases that were only set up
  through `alembic upgrade head`
- Database log records are written in batches by a background thread; errors are
  still written immediately
- RSS hosts are fetched in parallel, and known articles are filtered out with one
  query instead of one failed insert each
- Correlation analysis loads all prices once per batch instead of twice per pair
- Content analysis, entity extraction and fact verification send their LLM
  requests in parallel (`LLM_CONCURRENCY`, by default 4 for OpenAI and Anthropic
  and 1 for Ollama), and no longer hold a transaction open while waiting
- Articles that name no tradeable entity are sent to entity extraction once
  instead of in every iteration; unusable replies are tried three times
- The entity prompt is a third shorter and no longer asks for people and places,
  which were discarded. All prompts put the article last, so that providers can
  reuse the cached instructions
- Embeddings are requested once per batch instead of once per article
- RSS feeds are not downloaded again while the pipeline works off a backlog
- LLM requests rejected for good, such as with a bad API key, are not retried
- Impact scoring, prediction generation and the processing of new predictions load
  their rows once per batch. A pipeline iteration needs less than half as many
  queries
- Quality assessment detects the language once per article instead of twice
- Market regime detection uses the shared market data cache
- Fact verification only checks articles whose impact score reaches
  `MIN_PREDICTION_IMPACT_THRESHOLD`, as no other article leads to a prediction. Its
  answers are shorter, and content analysis no longer asks for the unused
  sentiment aspects
- Docker Compose passes `PIPELINE_INTERVAL_MINUTES` on to the containers
- Calibration, model weights, performance monitoring and A/B tests read the few
  columns they score in one query. Before, they loaded whole rows and passed every
  id back, which fails beyond 65535 predictions
- Concurrent requests for the same quote or price history share one download, a
  symbol without data is not requested again for 60 seconds, and histories of
  similar length share a cache entry
- The API's prediction summary counts directions in SQL

### Fixed (news feed)
- The sentiment filter only searched the newest 500 articles

### Security
- `aiohttp` 3.14.3 -> 3.14.5 and `sentence-transformers` 5.4.1 -> 5.6.1, fixing
  the open Dependabot advisories for both, including the critical
  `trust_remote_code` bypass in local model loading
- Removed `lightgbm`. Nothing imported it, and its out-of-bounds write
  advisory has no patched release

### Fixed
- `GET /entities/` always returned 500 because the response model read
  SQLAlchemy's `metadata` object instead of the JSONB column
- Databases tab: the news list was always empty, deleting linked predictions
  always failed, the import/export history never rendered, and exporting
  `raw_news` or `entities` failed
- Settings delete actions: clearing news by date range always failed, deletes
  violated foreign keys, and a custom range ignored its end date
- Entity relationship updates in the correlation agent failed on every row
- The stock predictions modal always showed an error, and the predictions table
  ran its query after the session had closed
- The pipeline's pending-work count always came back empty
- Naive timestamps were written to or compared with timezone-aware columns in
  chart overlays and the Settings cutoffs
- A failed database log handler setup now logs a warning instead of passing
  silently

### Changed
- Redesigned dashboard: grouped sidebar navigation, compact cards and tables, one
  set of colors and spacings, and layouts for tablets and phones
- SVG icons (Lucide) replace all emojis, also in the exported prediction image
- All database access uses SQLAlchemy 2.0-style `select()`, and the models use
  `DeclarativeBase`
- The extended chart callbacks are split into one module per group
- CI lints with the full ruff rule set from `pyproject.toml`

### Documentation
- All documentation and the Docker helper scripts' output are in English, and
  every document states when it was last updated
- Setup guides cover `run.sh`, Redis and the required `.env` values
- `THIRD_PARTY_LICENSES.md` matches the versions in `requirements.txt`

## [1.0.5] - 2026-07-29

### Added
- `scripts/train_prediction_model.py` trains the direction classifier the
  prediction agent has always tried to load. Chronological train/test split,
  reports accuracy against a majority-class baseline, and warns when the model
  fails to beat it

### Added (setup and observability)
- `run.sh`, one entry point for install, start, stop, smoke checks, tests and
  logs
- Redis query cache for the dashboard counts; it stays optional and falls back
  to the database
- Billed LLM token usage is recorded and logged per pipeline iteration

### Fixed (sentiment, entities and containers)
- The analysis prompt's example values were copied into the results, giving
  almost every article the same positive sentiment
- Expected returns were biased upwards in both the model and heuristic paths
- Entities were discarded whenever the market data provider was unreachable
- Signal-decay and correlation phases only counted rows and never created any
- The GUI's pipeline buttons failed inside the container for lack of a venv

### Fixed (training labels and correlation)
- Training samples were labelled with `np.random.randn()`. Labels are now the
  realised forward return over the requested horizon, taken from the first
  session at or after the news so no future information leaks in. Samples whose
  horizon has not elapsed are dropped rather than fabricated
- `correlation_analysis_agent` filtered on `MarketData.entity_id`, a column
  that does not exist (it is `ticker`), so every correlation raised
  AttributeError. A zero close in the series could also raise ZeroDivisionError,
  and a flat series produced a silent NaN correlation

### Fixed (prediction pipeline and LLM cost)
- The three horizons produced byte-identical predictions: `horizon` was passed
  into the generator but never reached the features or the model, so 1d, 5d and
  20d differed only by their label. Expected return now scales with sqrt(time),
  the prediction interval widens with the horizon, and confidence decays for
  longer horizons
- Heuristic predictions were recorded as `model_version="xgboost_v1.0"` with
  `model_contributions={'xgboost': 1.0}` even though no trained model exists on
  disk, so performance monitoring and A/B testing were comparing a heuristic
  they believed was a model. They are now labelled `heuristic_v1`
- The model's class order was assumed to be `[down, flat, up]`; `classes_` is
  read instead, with a warning when it is unusable
- `expected_return` now states `is_percentage: False` explicitly, instead of
  leaving every consumer to infer the format from the magnitude
- `p25`/`p75`/`p95` were fixed offsets carrying no distributional information
  and were identical across horizons. They are derived from a scaled volatility
  now, and `p05` was added so the interval is symmetric
- Three pipeline phases called `get_statistics()` instead of `process_batch()`,
  so they reported on work they never did: no scenario was ever generated, no
  ensemble prediction was ever created, and `calibrated_confidence` was never
  written back onto any prediction
- Embeddings silently fell back from OpenAI (1536-dim) to a local model
  (768-dim) into the same column. The producing model is now recorded in
  `llm_metadata.embedding_model` and the fallback warns explicitly

### Performance (prediction pipeline and LLM cost)
- Prediction batch selection ran a query per candidate per horizon, each
  loading every prediction the entity ever had, and then repeated the whole
  check inside the batch loop - roughly 320 round trips per batch, now two
- JSON responses are requested through OpenAI's `response_format` and Ollama's
  `format: "json"`, so a malformed reply no longer wastes an entire call
- `generate_json` no longer appends a JSON-only instruction that the prompt
  templates already carry
- Prompt content is budgeted in tokens and cut on a sentence boundary rather
  than sliced at a hard-coded character count

### Fixed (agents, ML and API)
- Four agents read `prediction.predicted_direction` / `.predicted_return` /
  `.model_id` as if they were columns. They are not, so model performance
  monitoring, A/B testing, confidence calibration, and the ensemble strategy
  all raised `AttributeError` on their first row. The two derived values are
  now properties on the model; `model_id` call sites use `model_version`
- `Prediction.model_id` was also used inside SQLAlchemy query filters, where
  it compared a Python object instead of emitting SQL
- A "flat" prediction was scored correct only within 0.01%, not 1%, because
  `actual_return` is stored as a percentage - flat was effectively never right
- `actual_return` of NULL was compared against zero without a guard
- Accuracy divided by all fetched predictions, counting those without a usable
  outcome as wrong
- Impact score could exceed its documented 0-1 range: `regime_sensitivity`
  reaches 2.73 but was divided by 2.0, and `sector_sensitivity` was fed in
  unnormalized. Components are now scaled by their true maxima and the result
  is clamped
- Training datasets label rows with random noise (documented TODO); this is now
  logged as a warning and marked with an `is_synthetic_target` column instead of
  passing silently
- Latest market regime was selected by `created_at` in two places and by the
  indexed `timestamp` column in four others, so consumers could disagree about
  the current regime
- `_get_source_authority` crashed on a null source and could match its own
  'default' sentinel

### Performance
- `calibrate_confidence` re-scanned 90 days of history for every prediction in
  a batch; the calibration is now computed once per batch
- Removed N+1 queries in the calibration, A/B testing, and performance-monitor
  agents, and in the news and predictions API list endpoints
- `/predictions/statistics/summary` loaded every prediction row into memory to
  read one JSONB field

### Fixed
- Prediction performance calculation localized the timezone of a shared cached
  DataFrame in place, so every repeat calculation for the same ticker failed and
  silently reported "no market data"
- `MarketDataProvider` was instantiated five more times across the GUI, giving
  each copy its own rate limiter and cache and defeating the throttling meant to
  prevent yfinance "Too Many Requests"
- Live quotes were served from cache for up to an hour; the 60-second freshness
  window was defined but never applied
- Cache age was measured with `timedelta.seconds`, which discards whole days
- Historical data was cached forever via `lru_cache` and handed out by reference
- A `null` price field from yfinance propagated as `None` into numeric comparisons
- Prediction outcomes stored `|actual return|` in the `error` column instead of
  `|predicted - actual|`
- Batch performance updates wrote naive local timestamps into a timezone-aware
  column
- Remaining-time display showed e.g. "23h left" for already-expired horizons
- Simulations reset for an invalid price kept their stale stop loss / take profit
- Trailing stop ignored the configured activation threshold and could sit inside
  the stop loss, making the stop loss unreachable
- Task queue accepted a `priority` argument it never applied, and never enforced
  `max_concurrent_tasks`; queue dict was mutated during iteration
- Local embedding model was reloaded from disk on every single embedding call
- `min_valid_price_usd` had three different fallback values across the codebase

### Changed
- Shared `market_data`, `prediction_math`, `penny_stocks`, and `time_format`
  helpers replace logic that was duplicated across modules
- Redis cache connects lazily instead of blocking every import
- Simulation statistics use one grouped query instead of four table scans

## [1.0.4] - 2026-04-28

### Added
- **Databases tab**: new dashboard tab for full PostgreSQL database management
  - Live stats overview for all 17 tables including DB size
  - Paginated browsers for News, Predictions, and Simulations with per-row delete
  - Cascading news delete (removes processed data, entity mappings, impact/surprise scores, and optionally all linked predictions and simulations)
  - Export database to `.tmu` file (JSON format) with selectable tables and time window (all / last 24h / 7d / 30d / 90d / custom range)
  - Import from `.tmu` file with file preview, embedded history display, time filter, and merge or replace mode
  - Local import/export history log (`data/db_history.json`) embedded in every export so the full chain of custody travels with the file

### Fixed
- Duplicate `refresh-toast` component ID between Predictions and Simulations tabs causing dashboard startup crash

## [1.0.3] - 2026-01-26

### Added
- Published private development version
