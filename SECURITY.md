# Security Policy

**Last updated:** 2027-01-01  
**Project version:** 1.0.6

ANPS-TradeMeUp is a self-hosted application for a single operator. It stores financial news, predictions and simulations in PostgreSQL, calls external LLM and market data providers, and includes a dashboard that can start processes and delete data. This policy explains how to report a vulnerability and how to run the application safely.

## Supported Versions

Security fixes go into the latest 1.0.x release. There are no backports, so please upgrade before reporting.

| Version | Supported          |
| ------- | ------------------ |
| 1.0.6   | :white_check_mark: |
| < 1.0.6 | :x:                |

Versions before 1.0.6 pin dependencies with known vulnerabilities, including a critical one in `sentence-transformers`.

## Reporting a Vulnerability

**Do not open a public issue.** Use one of these private channels:

1. **GitHub (preferred)**: [Report a vulnerability](https://github.com/arn-c0de/ANPS-TradeMeUp/security/advisories/new)
2. **Email**: `arn-c0de@protonmail.com`

Please include:

- The affected version or commit, and how you run it (Docker or local)
- Steps to reproduce, ideally with a minimal proof of concept
- The impact you expect, and what access an attacker needs
- A suggested fix, if you have one

Remove API keys, passwords and personal data from logs and screenshots before sending them.

### What to Expect

| Step | Target |
| ---- | ------ |
| Acknowledgment | Within 3 business days |
| Initial assessment | Within 7 business days |
| Fix | Depends on severity and complexity |

Please keep the details private until a fix is released. You will be credited in the advisory unless you prefer to stay anonymous.

### Scope

In scope, for example:

- Bypassing the dashboard login, host or origin checks
- Code or command execution through the dashboard, API, news content, model files or database imports
- SQL injection, or cross-site scripting through news or LLM output
- API keys, passwords or database URLs leaking into logs, responses or the repository
- Prompt injection in news content that goes beyond a wrong analysis, such as reaching data or running actions

Out of scope:

- Wrong or unprofitable predictions
- Vulnerabilities in third-party services such as LLM or market data providers
- Problems that require existing control of the host, `.env` files or the database
- Deployments that expose services against the guidance below
- Denial of service through sheer request volume

Test only against your own installation.

## Security Model

| Component | Default exposure | Authentication |
| --------- | ---------------- | -------------- |
| Dashboard (8050) | Loopback only | None locally unless `DASH_PASSWORD` is set; required for remote origins |
| API (8000) | Loopback only | None; the API is read-only and validates hostnames |
| PostgreSQL (5432) | Loopback only | Password from `.env` |
| Redis (6379) | Loopback only | None; holds only cached query results |

Anyone who can reach the dashboard can start pipelines, change settings and delete data. Treat access to it as administrator access.

Built-in safeguards:

- Compose does not start without `POSTGRES_PASSWORD` and `SECRET_KEY`. `./run.sh install` generates both when it creates `.env`.
- The application containers run as an unprivileged user without Linux capabilities.
- The Docker image installs only dependency versions whose hashes match `requirements-docker.lock`.
- The dashboard rejects unknown hosts and state-changing requests from other origins, and it cannot be embedded in frames.
- Database URLs are reduced to scheme and host before they are logged.

## Secure Deployment

### Secrets

- Keep secrets in `.env` (Docker) or `.env.local` (local run). Git ignores both; never commit them.
- Use `chmod 600` on these files and a separate API key for this application, with a spending limit where the provider offers one.
- Rotate a key immediately if it may have leaked. Deleting it from a commit is not enough.
- Console logs, database logs, and dashboard diagnostics mask credentials in
  newly generated messages. Historical logs require the same access controls
  and retention policy as other sensitive data.

### Dashboard

- The dashboard is published on loopback. For remote access, set `DASH_ALLOWED_ORIGINS` to the space-separated HTTPS origins and set a strong `DASH_PASSWORD`. Sign in as `admin`.
- The HTTPS reverse proxy must preserve the public `Host` header and forward authentication to the dashboard.
- Set the variables in Compose's `.env`, or export them before a local launch.

### API

- The API has no login. For external access, publish it through an authenticated HTTPS reverse proxy.
- Add the proxy's hostname to the JSON list in `API_TRUSTED_HOSTS`, and keep `CORS_ORIGINS` limited to origins you control.
- Compose publishes the API on loopback. Keep that mapping when setting up the proxy.
- Compose supplies market data and LLM API keys only to the dashboard and worker.

### Database and Backups

- Do not publish the PostgreSQL or Redis ports to the network.
- `./run.sh test` and the test stage of `./run.sh smoke` create and remove a
  temporary database. The suite uses its own working directory and log files.
- Backups and `.tmu` exports contain the stored data unencrypted. Store them accordingly, and import only files you trust.
- The PostgreSQL restore script imports into a staging database and switches
  the names after verification. Stop application connections before switching.
  The previous database remains available under the name printed by the script.
- Compose builds the PostgreSQL and Redis images with current distribution
  security updates. Rebuild them with `docker compose build --pull --no-cache
  postgres redis` to refresh those updates.

### RSS Feeds

- Feed URLs come from `config/rss_feeds.json`. Use HTTPS where available. If a
  provider changes hostnames, update the configured URL to the new address.

### Models

- Use only model files from sources you trust.
- The prediction agent loads XGBoost UBJSON models. Retrain existing Pickle models with `python scripts/train_prediction_model.py` to write the current format. The agent uses heuristic predictions until a native model is available.

### LLM Providers

- With `openai` or `anthropic`, article text is sent to that provider. Use `ollama` to keep the analysis local.
- News articles are untrusted input. Treat LLM output and predictions as unverified, and do not connect them to automated trading without your own checks.

## Dependencies and Updates

- CI fails when a dependency has a known vulnerability.
- Dependabot alerts, CodeQL and secret scanning run on the repository.
- Security fixes are listed under "Security" in [`CHANGELOG.md`](CHANGELOG.md). Critical issues also get a [security advisory](https://github.com/arn-c0de/ANPS-TradeMeUp/security/advisories).
- After updating, rebuild the images with `./run.sh rebuild`, or reinstall with `pip install -r requirements.txt`.

---

**Thank you for helping keep ANPS-TradeMeUp secure.**
