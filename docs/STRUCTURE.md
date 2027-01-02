# Repository Structure

**Last updated:** 2027-01-02  
**Project version:** 1.0.6

## ANPS and TradeMeUp

ANPS (AI News Prediction System) is the main program with the algorithms; TradeMeUp is its edition for stocks.

| Part | Where |
|---|---|
| ANPS: pipeline and algorithms | most of `src/agents/`, `src/services/llm_service.py`, `src/utils/`, news and log tables in `src/models/` |
| ANPS algorithms, adapted to stocks by TradeMeUp | entity mapping, impact scoring, surprise, regime, scenario and prediction agents in `src/agents/`, `src/ml/`, `config/prompts/` |
| TradeMeUp | `src/simulations/`, `src/agents/trading_simulation_agent.py`, `src/agents/meta_strategy_agent.py`, market data and portfolio services in `src/services/`, the charts, simulations, portfolio and trade tabs in `src/gui/tabs/`, `config/rss_feeds.json`, `config/index_constituents.json`, `config/simulation_params.json` |

This repository follows a simple separation of concerns:

## Top level

- `src/`: application code only
- `scripts/`: operational and developer scripts
- `tests/`: automated tests and data checks
- `docs/`: active documentation and historical reports
- `migrations/`: Alembic environment and SQL migration assets
- `run.sh`: control script for setup, lifecycle, smoke checks and logs
- `archive/`: retired or diagnostic files that should not be part of the default workflow

## `src/`

- `src/api/`: FastAPI application and routers
- `src/agents/`: domain agents for ingestion, scoring, prediction, and orchestration
- `src/config/`: runtime settings and config loading
- `src/gui/`: Dash GUI application, tabs, callbacks, and assets
- `src/ml/`: model-related feature engineering
- `src/models/`: SQLAlchemy models and database types
- `src/services/`: shared runtime services
- `src/simulations/`: trading simulation and risk logic
- `src/utils/`: shared utilities

## `scripts/`

- `scripts/runtime/`: human-facing startup scripts and runtime entrypoints
- `scripts/setup/`: local environment setup helpers
- `scripts/db/`: database utilities and bootstrap helpers
- `scripts/desktop/`: desktop icon that starts, restarts and stops the stack
- `scripts/docker/`: container entrypoint, HTTPS proxy with its certificates, and Compose helpers
- `scripts/lib/`: shared shell helpers
- `scripts/dev/`: developer tools, e.g. the `where.py` code lookup (see `AGENTS.md`) and the screenshots of the README
- `scripts/backfills/`: backfill orchestration scripts
- root `scripts/*.py` files: pipeline jobs and project utilities still intended for active use

## `docs/`

- `docs/setup/`: current setup and quickstart documentation
- `docs/architecture/`: architecture snapshots and plans
- `docs/features/`: feature-focused notes
- `docs/technical/`: implementation and refactor notes
- `docs/research/`: research on prediction methods and data sources
- `docs/reports/`: status reports and historical summaries
- `docs/fixes/`: targeted bug-fix writeups

## `archive/`

- `archive/legacy/sqlite/`: retired SQLite migration and cleanup utilities
- `archive/diagnostics/`: one-off diagnostic scripts kept for reference

## Root policy

The repository root should stay limited to:

- project metadata
- primary build/runtime configuration
- top-level docs that are expected by hosting platforms

New operational scripts should go into `scripts/`, not the root.
