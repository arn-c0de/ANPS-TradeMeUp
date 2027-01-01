# TradeMeUp - Local Setup Guide (without app containers)

**Last updated:** 2027-01-01  
**Project version:** 1.0.6

> This guide assumes PostgreSQL as the active database backend. Older SQLite instructions are obsolete unless you are working on archived migration tasks.

## Quick Start for Local Development

### 1. Prerequisites

- **Python 3.11+**
- **Ollama** (for a local LLM) OR an **OpenAI** / **Anthropic API key**
- Docker or native PostgreSQL 16+ with `pgvector`

### 2. Ollama Setup (optional, for a local LLM)

```bash
# Install Ollama (https://ollama.ai)
# Windows: download from https://ollama.ai/download

# After installation:
ollama serve  # Start the server

# In a new terminal: download a model
ollama pull llama2
# OR for better results:
ollama pull mistral
```

### 3. Project Setup

```bash
# 1. Clone the repository or change into the project folder
cd TradeMeUp

# 2. Create a virtual environment
python -m venv venv

# 3. Activate the virtual environment
# Windows:
venv\Scripts\activate
# Linux/Mac:
source venv/bin/activate

# 4. Install the dependencies
pip install -r requirements.txt
```

### 4. Configuration

Two files are involved:

- `.env` is read by Docker Compose. It must contain `POSTGRES_PASSWORD` and `SECRET_KEY`.
- `.env.local` is read by the application when it runs outside Docker.

Create both from `.env.example`, then adjust the most important settings in `.env.local`:

```bash
# For Ollama (local):
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=llama2

# For OpenAI (cloud):
LLM_PROVIDER=openai
OPENAI_API_KEY=your-api-key-here
OPENAI_MODEL=gpt-4o-mini

# For Anthropic Claude (cloud):
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=your-api-key-here

# Database (PostgreSQL required, same password as POSTGRES_PASSWORD in .env):
DATABASE_URL=postgresql://trademeup_user:your-password@localhost:5432/trademeup
```

### 5. Initialize the Database

```bash
docker compose up -d postgres

# Run the migrations
alembic upgrade head
```

### 6. Test the Pipeline

```bash
# Fetch news only
python scripts/run_ingestion.py

# Full pipeline
python scripts/run_full_pipeline.py
```

### 7. Start the API and Dashboard

```bash
# Start the FastAPI server
uvicorn src.api.main:app --reload

# Test the API:
# Browser: http://localhost:8000/docs
# Or: curl http://localhost:8000/health

# Start the dashboard (http://localhost:8050)
python scripts/runtime/run_dashboard.py
```

## Database Commands

```bash
# Create a new migration
alembic revision --autogenerate -m "Description"

# Run migrations
alembic upgrade head

# Roll back one version
alembic downgrade -1

# Show the current state
alembic current
```

## Troubleshooting

### Ollama does not connect

```bash
# Check whether Ollama is running:
curl http://localhost:11434/api/tags

# If not, start Ollama:
ollama serve
```

### Database reset

This deletes all data in the PostgreSQL volume:

```bash
docker compose down -v
docker compose up -d postgres
alembic upgrade head
```

### Import errors

```bash
# Recreate the virtual environment:
deactivate
rm -rf venv
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### LLM API errors

Check that the API key for the configured `LLM_PROVIDER` is set in `.env.local`.

## Performance Tips

1. **Smaller batches**: Reduce the `limit` parameters in `run_full_pipeline.py`
2. **Local LLM**: Ollama is slower but free
3. **Cloud LLM**: OpenAI and Anthropic are faster but cost money

## Support

If you run into problems:

1. Check the logs (console output and `logs/`)
2. Check the `.env.local` configuration
3. Reinstall the dependencies
4. Open an issue on GitHub
