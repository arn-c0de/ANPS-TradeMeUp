# Quickstart

**Last updated:** 2027-01-01  
**Project version:** 1.0.6

## Prerequisites

- Python 3.11.5 or later
- Docker with Compose
- One LLM provider:
  - Ollama
  - OpenAI
  - Anthropic

## Fastest path: full Docker stack

```bash
./run.sh install   # venv, .env with generated secrets, images
./run.sh start     # update, start and migrate the stack, then train the model in the background
./run.sh smoke     # verify connectivity and run the test suite
```

`./run.sh help` lists all commands. To use Compose directly, create `.env` from `.env.example` first and set `POSTGRES_PASSWORD` and `SECRET_KEY`; Compose does not start without them:

```bash
docker compose up --build
```

Open:

- GUI: `https://localhost:8050`
- API docs: `https://localhost:8000/docs`

Default services:

- `postgres`
- `redis`
- `api`
- `gui`

## Optional worker

Modern Compose:

```bash
docker compose --profile worker up -d worker
```

Older `docker-compose` v1:

```bash
COMPOSE_PROFILES=worker docker-compose up -d --no-recreate worker
```

The worker restarts after a failure. A clean stop from the dashboard leaves it
stopped. Use the same Compose command to start it again. A manual pipeline run
or backfill needs an idle processing slot on the same database.

## One-shot pipeline with OpenAI in Docker

Set `OPENAI_API_KEY` in `.env`, then run:

```bash
docker compose exec -T \
  -e LLM_PROVIDER=openai \
  -e OPENAI_MODEL=gpt-4o-mini \
  api python scripts/run_mvp_pipeline.py
```

`OPENAI_BASE_URL` is optional. If it is blank or invalid, the app falls back to the official OpenAI API URL automatically.

## Local app with Dockerized PostgreSQL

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

## Useful commands

```bash
python scripts/run_continuous_pipeline.py
python scripts/run_mvp_pipeline.py
python scripts/run_ingestion.py
uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload
python scripts/db/test_db_connection.py
```

## Notes

- The Docker path uses an internal container database URL and runs Alembic plus schema bootstrap automatically.
- Docker reads `.env`, including API keys. `.env.local` is only needed for local non-container development.
- `OPENAI_MODEL` defaults to `gpt-4o-mini`.
- `ANTHROPIC_EFFORT` (`low`, `medium`, `high`) sets how much Claude thinks before it answers. The default is `low`, the fastest and cheapest.
- `LLM_CONCURRENCY` sets how many LLM requests run at once. The default `0` means 8 for OpenAI and Anthropic and 1 for Ollama. For Ollama, raise it together with `OLLAMA_NUM_PARALLEL` on the server.
- `ENABLE_EMBEDDINGS=false` skips the article embeddings and `ENABLE_FACT_CHECKING=false` the fact verification. Predictions use neither.

## Database management

```bash
docker compose up -d postgres
docker compose logs -f postgres
docker compose stop postgres
docker compose down
```

Or with the helper script:

```bash
scripts/docker/manage-containers.sh start
scripts/docker/manage-containers.sh stop
scripts/docker/manage-containers.sh status
scripts/docker/manage-containers.sh logs api
scripts/docker/manage-containers.sh start worker
```

## Legacy SQLite migration

SQLite migration helpers are archived and are no longer part of the normal setup flow.

If you still need them, see:

- `archive/legacy/sqlite/migrate_sqlite_to_postgres.py`
- `archive/legacy/sqlite/remigrate_boolean_tables.py`

Use them only for recovery or historical data migration work.
