# Changelog

**Last updated:** 2027-01-01

All notable changes to this project will be documented in this file.

## [1.0.6] - 2027-01-01

### Added (portfolio)
- New tab "Portfolio" for the securities you own. Enter purchases and sales with
  date, broker, fee and currency; two of quantity, price and amount are enough, and
  fractions of a share are allowed. Symbols can be entered as ISIN
- Holdings, cost, open and realized gain (first in, first out per broker), value
  over time, and the allocation by broker, sector and currency. Filters for broker,
  sector and name; the same security at several brokers can be combined
- Suggestions from the predictions of the last 14 days: what to buy more of, reduce
  or add, with amounts for the money to invest. Limits per stock and sector apply,
  and the achieved hit rate is shown next to them
- Dividends and stock splits. A split that seems to be missing is pointed out
- Import and export of trades as CSV, with English or German headers, numbers and
  dates. Trades that are already stored are skipped
- Cash balances per broker
- Predictions and simulations: a price that has not moved is a gray 0.00% and no longer
  a wrong call, "hold" shows no amount to invest, and numbers are aligned to the right
- Databases: predictions and simulations show name and logo, and titles use the free width
- Dashboard: the agent activity shows time and message instead of raw log lines
- System health: lines of dashes are left out of the logs
- Statistics: the axis of the entity sentiment no longer shows numbers like -4.44e-17, and an
  average return of fewer than 30 predictions is marked as too few to judge
- News feed: a strong impact is no longer green, which looked like good news
- Statistics: "Revenue" is now called "Average return", which is what it shows
- Company logos in the portfolio, predictions, simulations, top performers and top entities, for about 180 large companies. Others
  show their initials, or your own image from `config/logos/` (e.g. `MSFT.svg`, not
  tracked by Git; rebuild the Docker image after adding one). Nothing is loaded from
  the internet to show them
- The value over time can be limited to one month, three months or a year
- On small screens the tables leave out less important columns
- Holdings can be sorted by value, gain, last session or name
- The holdings table shows the change since the last close and the share as a bar, and
  numbers are aligned to the right
- The value over time is compared with the same money in an MSCI World fund, and gains
  and dividends are listed by year
- Trades far from the market price of their day are pointed out. No amounts for
  purchases are shown if the hit rate is not better than chance
- `scripts/evaluate_portfolio_signals.py` checks whether past buy and reduce signals
  were worth following
- New migrations `portfolio`, `portfolio_events` and `portfolio_cash`
- Live quotes carry currency, sector and type, and several are loaded in parallel

### Changed (token use)
- Content analysis and entity extraction share one model call per article. Entity
  mapping asks the model itself only for failed analyses and for articles analyzed
  before this change
- Claude reads the repeated instructions of a batch from its prompt cache. The
  first call of a batch runs alone, so that the others find the cache filled
- Analyses list at most 6 facts and 2-3 sentences of summary. Mentions of an entity
  are counted in the article instead of being asked from the model
- The cached instructions are kept for an hour, because the default of five minutes
  ends before the next iteration
- Articles below 80 words, such as most feed teasers, serve as their own longer
  summary. Replies are requested without indentation, and fact verification explains
  only claims that it could not verify
- Cloud providers get 8 requests at once instead of 4 (`LLM_CONCURRENCY`), and a
  Claude request ends after 2 minutes instead of 10
- If the first 3 requests of a batch fail at the provider, the rest waits for the next
  iteration instead of running into the same timeouts
- Articles are verified later if the provider fails. They were stored as verified
  with a default credibility before
- `ENABLE_EMBEDDINGS=false` skips the embeddings, which nothing in the application
  reads yet
- The activity log names the tokens of every iteration
- The token log counts prompts including cached tokens and names the cached part

### Fixed (predictions and results)
- No prediction was ever scored at the end of its horizon, and no model could be
  trained: with pandas 3, the price histories of Yahoo Finance could not be
  matched with the time of a prediction. Accuracy, calibration, model weights and
  training labels work again. The maintenance after the next start catches up
- Expected return, interval and direction probabilities follow the volatility of
  the ticker. Before, a bond fund and a chip maker were both assumed to move 1.8% a
  day. For 26 stocks and ETFs over two years, the share of 5-day returns inside the
  90% interval was between 45% and 100% per ticker, and is now between 85% and 93%
- Ensembles average the probabilities of their inputs and widen their interval
  when these disagree. Before, a single 45% call became a 100% one
- Every company in an article gets its own sentiment. Before, both sides of a
  lawsuit were predicted to rise or fall together. New migration
  `entity_sentiment`; articles that are already mapped keep the shared sentiment
- Sectors no longer get predictions. Their codes were taken for tickers: TECH was
  scored with the price of Bio-Techne, most others could never be scored
- Funds for bonds, currencies, commodities and volatility no longer get
  predictions. The sentiment of an article describes its effect on share prices
  (`NON_EQUITY_FUNDS` in `src/services/entity_queries.py`)
- Articles are linked to funds by whole words. "Goldman" counted as gold and
  "Chipotle" as chips
- New predictions are calibrated before they are simulated. Calibration weighs
  the achieved accuracy by the number of scored predictions

### Changed (model training)
- 1, 5 and 20 days get a model each. Older model files are no longer used
- New features: volatility and the momentum over 5 and 20 sessions
- The evaluation excludes samples that overlap the test period, and a model has to
  beat the most frequent direction by more than chance. The saved model is then
  trained on all samples

### Changed (dashboard and statistics charts)
- The accuracy chart shows the accuracy over the last 7 days and sizes each day by
  its number of predictions. Before, a day with one prediction looked like any other
- Entity sentiment shows the entities with the most articles around a zero line, not
  only the 15 highest averages, which hid negative ones
- News volume includes days without articles and a 7-day average, and uses hours for
  periods up to 48 hours
- Event types are ranked with readable names, and all bars carry their value

### Changed (live charts)
- The toolbar sets timeframe, chart type and indicators of the active chart with one
  click. New: Bollinger bands, VWAP, RSI, a 200-bar average, predictions as markers
  on the bars, and a comparison of all open symbols in percent
- Price, levels and the values under the crosshair have their own rows and no longer
  cover the candles. The time axis is labeled, and rising candles are hollow
- The price axis follows the visible bars. Double-click returns to the timeframe, keys
  1 to 8 select it, F toggles fullscreen, and fullscreen keeps the toolbar
- The split views work. Panning no longer redraws the chart on the server
- A click on a prediction marker opens its details, Shift+click adds a level at that
  price, and the price at the cursor is shown on the axis
- The refresh button downloads current prices instead of redrawing cached ones
- "New" opens the symbol search right away, and a chart can only be added with a symbol
- The number of dates below a chart follows its width instead of overlapping
- Brackets and breaks belong to a symbol and show in all its timeframes. Stored lines
  are unchanged; those drawn in different timeframes now appear together
- 2Y and 5Y use weekly candles, averages and RSI there count weeks
- The Buy and Sell buttons without a function are gone
- The modules and scripts of the previous live charts are removed
- New indicators: EMA 9 and 21, MACD, a logarithmic price axis, and quarterly reports
  with the reported and expected earnings per share
- Measuring (key M) shows change, percent and number of bars between two points
- Pointing at a bar marks the same one in the other charts of a split view
- Price, change and price line follow the quote, which is at most 90 seconds old.
  Before, they stood still for up to 5 minutes
- A message appears above the charts when the price crosses one of your levels while
  the tab is open
- Chart tabs can be dragged to another place; the first ones are shown in split views
- Split views only redraw the chart that changed. Selecting a chart redrew all of them
- Levels show their distance from the price, and "Latest" returns to the newest bar
- Keys move, zoom and switch charts; the question mark lists them. A middle click
  closes a chart, and the bars can be downloaded as CSV

### Fixed (live charts)
- Share classes such as BRK.B had no prices, because Yahoo writes them as BRK-B
- A failed download keeps the last known prices and says how old they are
- The symbol search of "New" had to be clicked a second time before typing
- The prediction details showed "nan%" as volatility of new predictions
- Zooming or panning could empty the chart, because loading older bars moved the
  visible range. The position is now saved by bar and survives reloads
- Line charts with volume failed, the Volume and MA switches had no effect on the
  first three charts, and averages were missing in short timeframes
- The change of a 1D chart refers to the previous close. It was counted from the first
  minute, which hid the gap at the opening
- "Open chart" in the list of levels did nothing for symbols without an open chart. It
  now opens one and brings the line into view
- The refresh button also loads the quote again. Panning a chart and changing its
  settings no longer send requests for the list of levels
- Markers of predictions at the edge of the price range were cut off
- Lines below one dollar kept only two decimals when they were dragged
- Intraday charts refresh by themselves; 1-minute bars are at most 50 seconds old
- Changing the timeframe loads the levels saved for it

### Fixed (pipeline throughput)
- An overlong text from the language model no longer aborts the iteration and
  discards the analyses of the whole batch. It is shortened to the column, and an
  analysis that still cannot be stored only affects its own article
- Quotes and price histories for new predictions, and the tickers named in
  articles, are requested in parallel. Outcome and exit levels share one download
- Entity mapping takes as many articles per iteration as content analysis
- Claude answers with low effort by default (`ANTHROPIC_EFFORT`), content analysis
  lists at most 10 facts, and fact verification no longer repeats every claim
- Fact verification skips articles that cannot lead to a prediction
- Correlation analysis loads the prices it needs itself, once per hour. It read a
  table that nothing fills and so never found a correlation
- Wrong types in a model reply, such as `null` or "high" for a number, are replaced
  by defaults. They failed whole batches or kept an article from ever being scored
- Surprise scoring compares reported earnings with the estimates of analysts. There
  were no estimates before, so no surprise was ever measured. It uses only reports
  older than the article and applies to the reporting company alone
- Old predictions for sectors are not scored or simulated any more. They have no
  price and were tried again on every run
- A failing phase no longer keeps the phases after it from running
- Test runs no longer write to the activity log of the pipeline
- The activity log names the slowest phases of every iteration

### Changed (outdated news)
- News older than `MAX_NEWS_AGE_DAYS` (default 7) is no longer sent to the language
  model. After a longer break the pipeline worked through months of old articles and
  dated the predictions from them to the present. The News tab shows them as outdated

### Fixed (news sources)
- Bloomberg and MarketWatch had moved their feeds and delivered nothing. The new
  addresses are configured
- Disabled "Yahoo Finance" and "Yahoo Finance Earnings", which no longer exist, and
  "MarketWatch Real-Time Headlines", which is no longer updated. The only Yahoo feed left
  carries investment advice and retrospectives, which led to predictions without news
- Headlines on politics, crime or everyday life that name a country, AI or a bank no
  longer count as news on the matching ETF, and foreign news not on American sector funds
- Foreign companies get the ticker of their home exchange: Airbus was mapped to AAR Corp,
  Reckitt to Rocket Companies
- An ensemble needs at least two predictions. One made of a single prediction was a copy
  and counted twice in the simulation and the statistics
- The log names the reason when a feed fails, for example the HTTP status

### Fixed (wrong companies)
- A ticker that merely repeats the name of a company has to belong to it. News on the
  carmaker BYD was mapped to Boyd Gaming, and the IMF, the DOJ and the Ram brand to
  unrelated listings

### Fixed (theme funds)
- An article is only mapped to the fund of a theme that its headline names. Before, one
  word anywhere in the text was enough, so reports on Dogecoin led to predictions for
  a robotics fund

### Changed (known articles)
- An article is recognised by its title and text. Before, two articles with the same
  teaser counted as one, and the second was lost
- Deleted articles are not fetched and analyzed again while their feed still lists
  them. "Clear Entire Database" resets this
- A changed article under a known URL replaces the stored version, and is analyzed
  again if more than the wording changed, up to three times. An article that already
  has a prediction stays as it is
- Reprints with nearly the same wording are marked as duplicates before the language
  model sees them. Different names or figures make two stories
- The News tab shows and filters what happened to an article: analyzed, failed,
  duplicate (with the title of the first report), skipped, outdated or waiting. The database
  browser shows the same status
- The event filter of the News tab offers all event types. "M&A" and "Regulatory"
  never found anything
- An article that changes or is deleted while the language model reads it no longer
  keeps the result for its old text, and no longer discards the rest of the batch
- A reprint is assessed again once its original is deleted or its content changes
- Duplicates get a quality score of 0. Before, they could pass the threshold
- New migration `news_fingerprints`, which also recalculates the stored hashes

### Changed (run.sh)
- `./run.sh backup` saves the database to `backups/` and reads the file back to check it
- `start` and `restart` update the images first, so new code and migrations are
  always applied. Without a network they continue with the existing images
- After every start, the prediction model is trained if it is missing or older than
  30 days, and finished predictions are scored. This runs in the background and
  logs to `logs/maintenance.log`; `./run.sh maintain` runs it in the foreground
- Automatic training only saves a model that has enough samples and beats always
  naming the most frequent direction

### Changed (build)
- The Docker image installs its dependencies with uv in a separate stage, in
  parallel with the system packages. Downloads are cached between builds, also for
  `./run.sh rebuild`. Builds need BuildKit, the default of Docker Compose v2
- The image no longer contains `nvidia-nccl-cu12` (400 MB, only for training on
  several GPUs), pip, or a second copy of the code
- Local bytecode files no longer reach the build and invalidate its cache
- `./run.sh install` and CI use uv and the CPU build of torch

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
- All dependencies moved to the latest release of their current major version
- Removed `aiohttp`, `celery` and `python-multipart`. Nothing imported them
- The Docker image installs `requirements-docker.lock`, which pins every
  transitive dependency with its hash, and no longer contains a compiler
- The application containers run without Linux capabilities, and PostgreSQL and
  Redis cannot gain new privileges
- The dashboard sends `X-Content-Type-Options` and `Referrer-Policy`
- CI audits the dependencies and checks that the lockfile is up to date
- `sentence-transformers` 5.4.1 -> 5.7.0, fixing the open Dependabot advisories,
  including the critical `trust_remote_code` bypass in local model loading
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
