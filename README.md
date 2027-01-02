# ANPS-TradeMeUp

**Last updated:** 2027-01-02  
**Project version:** 1.0.6

**ANPS** (AI News Prediction System) is the main program: a multi-agent system with the algorithms that turn news into predictions and check them against what really happened. **TradeMeUp** is its stock market edition and the one in this repository.

TradeMeUp ingests financial news, extracts companies and events with LLM-supported analysis, scores impact and surprise, and predicts how stocks will move. A Dash GUI and a FastAPI backend show the results.

## ANPS and TradeMeUp

| | ANPS | TradeMeUp |
|---|---|---|
| Role | Main program and algorithms | Edition of ANPS for stocks |
| Covers | Ingestion, duplicate and quality checks, LLM understanding, entity mapping, impact and surprise scoring, prediction, evaluation, calibration | Financial feeds and prompts, tickers, market data, live charts, trading simulation, portfolio |

The folders of each part are listed in [`docs/STRUCTURE.md`](docs/STRUCTURE.md#anps-and-trademeup).

## Screenshots

All companies, news, prices and holdings shown are made-up demo data. `scripts/dev/render_screenshots.sh` renders the pictures.

### Dashboard
![Dashboard](images/screenshots/1.0.6-dashboard.png)

### Live Charts
![Live Charts](images/screenshots/1.0.6-charts.png)

### News Feed
![News Feed](images/screenshots/1.0.6-news.png)

### Portfolio
![Portfolio](images/screenshots/1.0.6-portfolio.png)

### Calendar
![Calendar](images/screenshots/1.0.6-calendar.png)

### Predictions
![Predictions](images/screenshots/1.0.6-predictions.png)

### Strategies
![Strategies](images/screenshots/1.0.6-strategies.png)

### Trading Simulations
![Trading Simulations](images/screenshots/1.0.6-simulations.png)

### Statistics
![Statistics](images/screenshots/1.0.6-statistics.png)

### Relationship Graph
![Relationship Graph](images/screenshots/1.0.6-graph.png)

## Status

- Core application code is organized under `src/`
- Operational scripts are grouped under `scripts/`
- Legacy SQLite migration utilities are archived under `archive/legacy/sqlite/`
- The repository is now prepared for full-container workflows with `postgres`, `redis`, `api`, `gui`, and `worker` services in `docker-compose.yml`

## Quick Start

### Full Docker stack

```bash
./run.sh install   # venv, .env with generated secrets, images
./run.sh start     # update, start and migrate the stack, then train the model in the background
./run.sh smoke     # verify connectivity and run the test suite
```

On a Linux desktop, `scripts/desktop/install.sh` adds an icon that opens, starts, restarts and stops the stack.

To use the same data on a desktop and a laptop, see [docs/setup/TWO_COMPUTERS.md](docs/setup/TWO_COMPUTERS.md).

`./run.sh help` lists all commands. To use Compose directly, create `.env` from `.env.example` first and set `POSTGRES_PASSWORD` and `SECRET_KEY`; Compose does not start without them. The HTTPS certificates have to exist, too:

```bash
scripts/docker/make-certificates.sh
docker compose up --build
```

Rebuild only affected services after file changes:

```bash
./scripts/docker/rebuild-on-change.sh
./scripts/docker/rebuild-on-change.sh --watch
```

The script rebuilds only `gui` for pure GUI changes; for changes across multiple areas or shared build files, the full app stack (`api`, `gui`, `worker`) is rebuilt.

Services:

- GUI: `https://localhost:8050`
- API docs: `https://localhost:8000/docs`
- API health: `https://localhost:8000/health`
- PostgreSQL: `localhost:5432`
- Redis (query cache): `localhost:6379`

The GUI and the API answer over HTTPS only; plain HTTP is redirected. The certificate comes from a certificate authority that `run.sh` creates for this installation. Import `certs/ca/ca.crt` once as a trusted authority in your browser, otherwise it shows a warning.

To open the GUI from other devices in the local network, set these in `.env` and run `./run.sh restart`:

```bash
HTTPS_BIND=0.0.0.0
DASH_PASSWORD=<strong password>                       # sign in as admin
DASH_ALLOWED_ORIGINS=https://<address of this computer>:8050
```

Import `certs/ca/ca.crt` on those devices too. The API has no login and stays on this computer. Details: [SECURITY.md](SECURITY.md).

This default stack starts:

- `postgres`
- `redis`
- `api`
- `gui`

The optional continuous pipeline worker is not started by default.

Start it explicitly:

```bash
docker compose --profile worker up -d worker
```

For older `docker-compose` v1 environments, a compatible command is:

```bash
COMPOSE_PROFILES=worker docker-compose up -d --no-recreate worker
```

### One-shot pipeline in Docker with OpenAI

Set `OPENAI_API_KEY` in `.env`, then run:

```bash
docker compose exec -T \
  -e LLM_PROVIDER=openai \
  -e OPENAI_MODEL=gpt-4o-mini \
  api python scripts/run_mvp_pipeline.py
```

If you use a custom OpenAI-compatible proxy, set `OPENAI_BASE_URL` to its full `https://...` URL. An empty value selects the official endpoint. An invalid custom URL fails during provider setup.

### Local development with Dockerized PostgreSQL

```bash
cp .env.example .env         # read by Compose: set POSTGRES_PASSWORD and SECRET_KEY
cp .env.example .env.local   # read by the app: DATABASE_URL must use the same password
docker compose up -d postgres

python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

alembic upgrade head
python scripts/runtime/run_dashboard.py
```

Windows:

```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
alembic upgrade head
python scripts\runtime\run_dashboard.py
```

## Common Entrypoints

- Dashboard: `python scripts/runtime/run_dashboard.py`
- API: `uvicorn src.api.main:app --host 127.0.0.1 --port 8000 --reload`
- Continuous pipeline worker: `python scripts/run_continuous_pipeline.py`
- One-shot MVP pipeline: `python scripts/run_mvp_pipeline.py`
- Database connection check: `python scripts/db/test_db_connection.py`
- Database bootstrap helper: `python scripts/db/init_database.py`

Convenience wrappers remain available under `scripts/runtime/` and `scripts/setup/`.

## Repository Layout

```text
.
├── src/                  # Application code
├── scripts/              # Runtime, setup, db, and utility scripts
├── tests/                # Test suite and validation checks
├── docs/                 # Setup, architecture, features, and reports
├── migrations/           # Alembic environment and SQL migrations
├── archive/              # Legacy and diagnostic assets kept for reference
├── run.sh                # Setup, lifecycle, smoke checks and logs
├── docker-compose.yml    # Full local container stack
├── Dockerfile            # Shared application image
├── pyproject.toml        # Python project metadata and tooling
├── requirements.txt      # Pip-compatible dependency list
├── alembic.ini           # Alembic configuration
└── .env.example          # Environment template
```

Detailed folder notes: [`docs/STRUCTURE.md`](docs/STRUCTURE.md)

## Documentation

- Quickstart: [`docs/setup/QUICKSTART.md`](docs/setup/QUICKSTART.md)
- PostgreSQL setup: [`docs/setup/POSTGRESQL_SETUP.md`](docs/setup/POSTGRESQL_SETUP.md)
- Repository structure: [`docs/STRUCTURE.md`](docs/STRUCTURE.md)
- Backtesting and tuning: [`docs/technical/BACKTESTING.md`](docs/technical/BACKTESTING.md)
- Architecture snapshot (historical): [`docs/architecture/1.0.3-TradeMeUp_Complete_System_Architecture.md`](docs/architecture/1.0.3-TradeMeUp_Complete_System_Architecture.md)

## Notes

- Release history: [`CHANGELOG.md`](CHANGELOG.md)
- `src/config/settings.py` loads environment values from `.env.local`
- The Docker stack reads `.env` and requires `POSTGRES_PASSWORD` and `SECRET_KEY` in it; `.env.local` is only for running outside Docker
- `OPENAI_MODEL` defaults to `gpt-4o-mini`
- The archived SQLite migration scripts are intentionally no longer part of the default flow
- Historical reports under `docs/reports/` may still describe older paths or workflows
