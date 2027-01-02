# Security Policy

**Last updated:** 2027-01-02  
**Project version:** 1.0.6

ANPS-TradeMeUp, the stock market edition of ANPS (AI News Prediction System), is a self-hosted application for a single operator. It stores financial news, predictions and simulations in PostgreSQL, calls external LLM and market data providers, and includes a dashboard that can start processes and delete data. This policy explains how to report a vulnerability and how to run the application safely.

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
| Dashboard (8050) | Loopback only, HTTPS | None locally unless `DASH_PASSWORD` is set; required for remote origins |
| API (8000) | Loopback only, HTTPS | None; the API is read-only and validates hostnames |
| PostgreSQL (5432) | Loopback only | Password from `.env` |
| Redis (6379) | Loopback only | `REDIS_PASSWORD` on new Compose installations |

Anyone who can reach the dashboard can start pipelines, change settings and delete data. Treat access to it as administrator access.

Built-in safeguards:

- Compose requires `POSTGRES_PASSWORD` and `SECRET_KEY`. When creating `.env`, `./run.sh install` also generates independent passwords for the API, worker, dashboard and Redis.
- The application containers run as an unprivileged user without Linux capabilities. Their root filesystem is read-only. Temporary files and runtime caches use `/tmp`. Logs and models are stored in the mounted data directories.
- The Docker image installs only dependency versions whose hashes match `requirements-docker.lock`.
- The dashboard rejects unknown hosts and state-changing requests from other origins, and it cannot be embedded in frames.
- The dashboard restricts script tags to same-origin scripts, the integrity-checked PNG export library, and hashed Dash callbacks. It blocks inline event handlers.
- Database URLs are reduced to scheme and host before they are logged.

## Secure Deployment

### Secrets

- Keep secrets in `.env` (Docker) or `.env.local` (local run). Git ignores both; never commit them.
- Use `chmod 600` on these files and a separate API key for this application, with a spending limit where the provider offers one.
- Rotate a key immediately if it may have leaked. Deleting it from a commit is not enough.
- Console logs, database logs, and dashboard diagnostics mask credentials in
  newly generated messages. Historical logs require the same access controls
  and retention policy as other sensitive data.
- The REST API and dashboard access logs omit URL query strings.
- Pipeline and backtest diagnostic files are written with owner-only permissions on Unix. The dashboard reads bounded log tails and rejects linked diagnostic files.

### Dashboard

- The dashboard is published on loopback. For remote access, set `DASH_ALLOWED_ORIGINS` to the space-separated HTTPS origins and set a strong `DASH_PASSWORD`. Sign in as `admin`.
- Compose publishes the dashboard and the API only through an HTTPS proxy, which redirects plain HTTP. Between the containers the traffic is unencrypted and stays on this computer.
- To open the dashboard to the local network, also set `HTTPS_BIND=0.0.0.0`. It does not start without `DASH_PASSWORD` then. Docker publishes ports past `ufw`, so a `ufw` rule does not limit who can connect. Do not forward the port to the internet.
- `scripts/docker/make-certificates.sh` creates the certificate authority and the certificate in `certs/`, which Git ignores. Devices that open the dashboard import `certs/ca/ca.crt`. Never pass on `certs/ca/ca.key`; the authority is limited to local names and private addresses. `./run.sh start` renews the certificate when the address of the computer changes or it expires soon.
- Compose uses separate networks for the dashboard, REST API and pipeline worker. They reach only their required shared services directly.
- An HTTPS reverse proxy of your own must preserve the public `Host` header and forward authentication to the dashboard.
- Set the variables in Compose's `.env`, or export them before a local launch.
- New Compose installations give the dashboard a datasource login that can read and write application rows, including the operator's portfolio, without administering the live database or its schema.
- Existing installations can enable the login with `DASHBOARD_POSTGRES_USER` and `DASHBOARD_POSTGRES_PASSWORD`. Stop any running backtest before the switch. Initialization prepares the separate backtest database and, for an existing TradeMeUp schema owned by the database initializer, transfers only the backtest database and its application tables to the dashboard role. An unrelated owner or unrecognized set of tables stops the change.

### API

- The API has no login. For external access, publish it through an authenticated HTTPS reverse proxy.
- Add the proxy's hostname to the JSON list in `API_TRUSTED_HOSTS`. Cross-origin browser access is disabled by default. If needed, list the specific browser origins you control in `CORS_ORIGINS`.
- API requests use read-only PostgreSQL transactions and limit each SQL statement to 15 seconds. A shorter database limit still applies.
- The Compose API health check uses `/ready` to verify access to the database. `/health` reports that the process is running.
- New Compose installations use a dedicated login that can read only the tables needed by the REST endpoints. A one-shot database initialization service applies migrations and provisions that login. API logs go to container output in this mode.
- To enable the dedicated login on an existing installation, set `API_POSTGRES_USER` to an unused role name and set a separate strong `API_POSTGRES_PASSWORD` in `.env`, then recreate the stack. The initializer refuses to take over an unrelated role or enable an API role with extra permissions through `PUBLIC`. Installations without either setting continue to use their existing database login.
- Compose publishes the API on loopback, also with `HTTPS_BIND`. Keep that mapping when setting up a proxy of your own.
- Compose supplies market data and LLM API keys only to the dashboard and worker.

### Database and Backups

- Do not publish the PostgreSQL or Redis ports to the network.
- New Compose installations give the pipeline worker its own login, with read and write access to pipeline tables only. The worker cannot read portfolio or chart overlay tables or change the schema. Existing installations can enable the dedicated login by setting both `WORKER_POSTGRES_USER` and `WORKER_POSTGRES_PASSWORD`.
- The Compose Redis user can run only the commands required by the application's cache and health checks.
- Existing Compose installations can enable Redis authentication by setting `REDIS_PASSWORD` in `.env` and recreating Redis and the application containers together.
- `./run.sh test` and the test stage of `./run.sh smoke` create and remove a
  temporary database. The suite uses its own working directory and log files.
- Backups and `.tmu` exports contain the stored data unencrypted. Store them accordingly, and import only files you trust.
- `./run.sh backup` writes a private temporary file and publishes it only after verifying the complete archive.
- On Windows, `scripts/pg_backup.ps1` stages files with private permissions and verifies custom archives and ZIP contents before publishing. Retention runs only after publication and applies only to backup filenames for the selected database. Authenticate with PostgreSQL's password file or supply `PGPASSWORD` with `-UseEnvPassword`.
- The PostgreSQL restore script opens the staging database only after restricting access to the application role and database administrators. It checks for the core TradeMeUp tables and aborts the switch if the target database changed after confirmation. The previous database is retained with connections disabled. An administrator can re-enable them with `ALTER DATABASE <previous_name> ALLOW_CONNECTIONS true`. Set `PGHOST` and `PGPORT` to select the server. Use an archive created with `pg_dump -Fc`. Legacy trusted SQL requires an explicit `--allow-plain-sql` option. Stop application connections before switching.
  The previous database remains available under the name printed by the script.
- Compose builds the PostgreSQL and Redis images with current distribution
  security updates. Rebuild them with `docker compose build --pull --no-cache
  postgres redis` to refresh those updates.

### RSS Feeds

- Feed URLs come from `config/rss_feeds.json`. The fetcher connects directly to validated public addresses and ignores environment proxy settings. Use HTTPS where available. If a provider changes hostnames, update the configured URL to the new address.
- NewsAPI and SEC EDGAR responses are streamed with size limits before JSON parsing. Their clients reject redirects before reading the response body.

### Portfolio

- Pasted security names are matched locally. Yahoo receives only symbols and ISINs.
- CSV exports prefix formula-like cells with `Text: `. The portfolio importer recognizes exports with this encoding and restores the original text.

### Models

- Use only model files from sources you trust.
- The prediction agent loads XGBoost UBJSON models. Retrain existing Pickle models with `python scripts/train_prediction_model.py` to write the current format. The agent uses heuristic predictions until a native model is available.
- The price research script stores daily prices as CSV and rebuilds the cache on demand. Older Pickle cache files are ignored.

### LLM Providers

- With `openai` or `anthropic`, article text is sent to that provider. Use `ollama` to keep the analysis local.
- OpenAI and Anthropic requests do not follow redirects to other URLs.
- Configure the final Ollama endpoint directly. Model discovery and generation
  reject redirects and limit JSON replies to 8 MiB. Requests to `localhost`,
  `127.0.0.1`, `::1`, and `host.docker.internal` bypass environment-configured proxies.
- News articles are untrusted input. Treat LLM output and predictions as unverified, and do not connect them to automated trading without your own checks.

## Dependencies and Updates

- CI fails when a dependency has a known vulnerability.
- Dependabot alerts, CodeQL and secret scanning run on the repository.
- Security fixes are listed under "Security" in [`CHANGELOG.md`](CHANGELOG.md). Critical issues also get a [security advisory](https://github.com/arn-c0de/ANPS-TradeMeUp/security/advisories).
- After updating, rebuild the images with `./run.sh rebuild`, or reinstall with `pip install -r requirements.txt`.

---

**Thank you for helping keep ANPS-TradeMeUp secure.**
