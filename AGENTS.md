# Agent Guide

ANPS-TradeMeUp turns financial news into market predictions: agents ingest, understand, score and predict; a Dash GUI and a FastAPI backend show the results. Python 3.11+, PostgreSQL with pgvector.

## Find things first

Look things up instead of reading whole files; several modules exceed 1000 lines.

```bash
python3 scripts/dev/where.py overlay                        # ranked hits of every kind
python3 scripts/dev/where.py build_agent --only def --show 1  # print the source
python3 scripts/dev/where.py refresh --only id --in src/gui/tabs/predictions.py
```

Kinds: `route`, `table`, `api`, `env`, `def`, `mod`, `id` (Dash component ids), `doc`. All terms must match and may be regexes. Without `--only` you get the best three hits per kind. Further flags: `--help`. It needs no virtualenv and no database. The directory layout is described in [docs/STRUCTURE.md](docs/STRUCTURE.md).

## Task routes

`where.py` searches this table. Add a row when a new area appears.

| Task | Start here | Notes |
|---|---|---|
| Add or change an agent | `src/agents/` | Build with `src.agents.build_agent`; expose `process_batch()` and `get_statistics()` |
| Known, changed and duplicate articles | `src/utils/news_identity.py` | Ingestion checks `news_fingerprints`, which outlives deleted articles; reprints are marked by `src/agents/data_quality_agent.py` |
| Pipeline order, scheduling, continuous worker | `scripts/run_continuous_pipeline.py` | One-shot run: `scripts/run_mvp_pipeline.py` |
| LLM provider, prompts, token use | `src/services/llm_service.py` | Prompt files: `config/prompts/` |
| Market data, prices, rate limit | `src/services/market_data.py` | Use the shared `market_data` instance; a private one bypasses the rate limit |
| Prediction model, features, training | `src/agents/prediction_agent.py` | Also `src/ml/feature_engineering.py`, `scripts/train_prediction_model.py` |
| Accuracy at the end of the horizon | `src/services/horizon_outcomes.py` | Scoring reads it through `src/services/outcome_queries.py`; `actual_return` and `direction_correct` in the table are live values |
| Prediction performance, outcomes | `src/services/prediction_performance_service.py` | Batch processing: `src/services/auto_prediction_processor.py` |
| Trading simulation, risk, position size | `src/simulations/trading_simulator.py` | Stop loss and take profit: `src/simulations/exit_strategy.py` |
| Own portfolio: trades, value, suggestions | `src/services/portfolio_ledger.py` | Holdings follow from the trades and are never stored. Prices and currencies: `src/services/portfolio_valuation.py`; suggestions: `src/services/portfolio_advice.py`; CSV: `src/services/portfolio_csv.py`; check of the signals: `scripts/evaluate_portfolio_signals.py`; tab: `src/gui/tabs/portfolio.py` |
| Database schema, migration | `src/models/` | Alembic revisions: `migrations/versions/` |
| GUI tab, layout, callbacks | `src/gui/tabs/` | Each tab has `create_layout()` and `register_callbacks(app)`; wired up in `src/gui/app.py` |
| Live charts, overlays, panels | `src/gui/tabs/charts/` | Figure: `price_figure.py`; panel: `panel.py`; settings: `chart_options.py`; indicators: `indicators.py`; keys: `SHORTCUTS` in `layout.py`; browser part: `src/gui/assets/price_charts.js`; callbacks by topic in `callbacks/` |
| REST endpoint | `src/api/routers/` | App setup: `src/api/main.py` |
| Settings, environment variables | `src/config/settings.py` | Document new variables in `.env.example` |
| Docker, start, stop, logs, smoke test | `run.sh` | Compose file: `docker-compose.yml` |

## Reuse before writing

| Need | Use |
|---|---|
| Database session | `get_scoped_session()` in `src/models/database.py` (commits, rolls back, closes) |
| Delete what was derived from an article | `delete_news_analysis()` in `src/services/news_records.py` |
| Current time | `utc_now()` in `src/models/database.py`; timestamp columns are timezone-aware |
| JSONB values, numpy conversion | `src/utils/json_helpers.py` |
| Numbers and text from an LLM reply | `bounded_number()`, `plain_text()` in `src/utils/json_helpers.py`; `ClippedString` in `src/models/types.py` for the column |
| Direction and expected return of a prediction | `src/utils/prediction_math.py` |
| Id of a clicked Dash component | `parse_component_id()` in `src/gui/utils/triggers.py`; never `split(".")`, tickers such as `BRK.B` contain dots |
| Parallel LLM calls in a batch | `map_llm_calls()` in `src/services/llm_service.py`; the call must not use a database session |
| Figure styling, "no data" and loading figures | `src/gui/utils/plot_theme.py`; give every `dcc.Graph` a `figure`, otherwise it starts white |
| Placeholder while a container loads | CSS class `load-area` on the empty container |
| Filters inside a card, actions in its header | CSS classes `filter-bar`, `card-tools` |
| Dropdown options, prices, time spans | `options.py`, `price_format.py`, `time_format.py` in `src/gui/utils/` |
| Callback refreshing on a tab's tick | `live_callback` and `tab_tick` in `src/gui/utils/ticks.py`; sends only changed content |
| Error handling of a callback | `safe_callback` in `src/gui/utils/callbacks.py` |
| Icons (never emojis) | `icon()`, `icon_text()` in `src/gui/utils/icons.py`; SVGs in `src/gui/assets/icons.css` |
| Logo or initials of a company | `company_logo()`, `company_label()` in `src/gui/utils/company_logos.py`; icons in `config/company_logos.json`, refreshed by `scripts/dev/update_company_logos.py`; own images in `config/logos/` stay out of Git |
| Key figure card, colors, spacing | `metric_card()` in `src/gui/components.py`; tokens in `src/gui/assets/theme_dark.css` |
| Paginated table with delete dialog | `src/gui/helpers/record_browser.py` |

## Rules

- Write code, comments, docs and commit messages in English.
- No AI attribution in commits, pull requests or branch names.
- Build queries with SQLAlchemy 2.0 `select()`, not `Session.query()`.
- Change the schema only through an Alembic revision.
- Never read, print or commit `.env` or `.env.local`; never log API keys (`src/utils/redact.py`).
- Put operational scripts in `scripts/`, not in the repository root.
- On a release, keep `VERSION` in `src/config/settings.py`, `pyproject.toml` and the docs headers in sync.
- Several agents may share this checkout. Keep changes you did not make, stage only your own hunks, and do not use `git stash`, `git reset --hard`, `git restore` or `git clean`.

## Validate

```bash
ruff check src scripts tests
pytest tests -q
./run.sh smoke        # checks the running stack, including the test suite
```

Tests that need PostgreSQL are skipped when it is unreachable; report them as skipped, not as passed.
