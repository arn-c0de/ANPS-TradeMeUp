# Agent Guide

ANPS (AI News Prediction System) is the main program with the algorithms; TradeMeUp, this repository, is its edition for stocks. [docs/STRUCTURE.md](docs/STRUCTURE.md) lists what belongs to which. TradeMeUp turns financial news into market predictions: agents ingest, understand, score and predict; a Dash GUI and a FastAPI backend show the results. Python 3.11+, PostgreSQL with pgvector.

## Find things first

Look things up instead of reading whole files; several modules exceed 1000 lines.

```bash
python3 scripts/dev/where.py overlay                        # ranked hits of every kind
python3 scripts/dev/where.py build_agent --only def --show 1  # print the source
python3 scripts/dev/where.py refresh --only id --in src/gui/tabs/predictions/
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
| Cheap stocks, signals from the price history, test of a new feature | `src/ml/price_signals.py` | Company reports: `src/ml/fundamental_signals.py`, `src/services/sec_edgar.py`. Run `scripts/evaluate_price_signals.py` (no database needed). Not used by the predictions; results, next data sources and the gate for new features: [docs/research/price-signals-and-data-sources-2027.md](docs/research/price-signals-and-data-sources-2027.md) |
| Accuracy at the end of the horizon | `src/services/horizon_outcomes.py` | Scoring reads it through `src/services/outcome_queries.py`; `actual_return` and `direction_correct` in the table are live values |
| Prediction performance, outcomes | `src/services/prediction_performance_service.py` | Entry price of a prediction: `entry_index()`. Batch processing: `src/services/auto_prediction_processor.py` |
| Backtest, tuning of weights and thresholds on past news | `scripts/backtest.py` | Core: `src/services/backtest.py`; own database; read [docs/technical/BACKTESTING.md](docs/technical/BACKTESTING.md) before you change a parameter |
| Backtest in the dashboard (Simulations > Backtest) | `src/gui/tabs/backtest.py` | Background processes, arguments and results: `src/services/backtest_jobs.py` |
| Trading strategies: list, instructions, sources | `config/strategies/` | One entry per strategy, read by `src/strategies/catalog.py`; tab: `src/gui/tabs/strategies.py`. A rule with the same id in `src/strategies/rules/` makes it testable; its docstring tells the user what is tested |
| Signals of the strategies for the next session, days of calendar effects | `src/strategies/outlook.py` | Command: `scripts/backtest.py signals` |
| Strategies alone and together with news | `src/strategies/comparison.py` | Command: `scripts/backtest.py strategies`; page Simulations > Strategies and news: `src/gui/tabs/strategy_comparison.py`; prices: `src/services/price_archive.py`. Not used by the predictions |
| Dashboard and backtest database permissions | `scripts/db/prepare_backtest_database.py` | Compose gives the dashboard row permissions in the live database and ownership of the separate backtest database. |
| Trading simulation, risk, position size | `src/simulations/trading_simulator.py` | Entry price, live or past: `src/simulations/entry_quotes.py`; parameters: `src/simulations/simulation_config.py`; costs: `src/simulations/transaction_costs.py`; stop loss and take profit: `src/simulations/exit_strategy.py`; table and actions of the tab: `src/gui/tabs/simulations/` |
| Prediction details dialog | `src/gui/helpers/prediction_details/` | `popup.py` puts it together; sections: `performance.py`, `simulation.py`; tile with one value: `value_tile()` in `tiles.py` |
| Databases tab: browse, export, import | `src/gui/tabs/databases/` | File format and import: `transfer.py`; exported tables: `tables.py` |
| Tickers, sectors, themes and their funds | `src/agents/entity_catalog.py` | Used by `src/agents/entity_mapping_agent.py`; finding and checking a ticker: `src/agents/ticker_lookup.py` |
| Own portfolio: trades, value, suggestions | `src/services/portfolio_ledger.py` | Holdings follow from the trades and are never stored. Prices and currencies: `src/services/portfolio_valuation.py`; suggestions and order sizes: `make_plan()` in `src/services/portfolio_advice.py`, also shown in the prediction dialog; CSV: `src/services/portfolio_csv.py`; check of the signals: `scripts/evaluate_portfolio_signals.py`; tab: `src/gui/tabs/portfolio/` |
| Trade tab: all suggestions for the next session | `src/gui/tabs/trade/` | `data.py` collects them and gives out the money once; day trades with stop and size: `src/services/day_trading.py`; reminder on the dashboard: `reminder.py`. Reads the money and limits from the fields of the Portfolio tab |
| Crisis level, emergency mode | `src/services/market_crisis.py` | News and markets only; the sales are planned in `src/services/portfolio_crisis.py`, shown by `src/gui/tabs/portfolio/crisis.py`; warning on the dashboard: `src/gui/tabs/dashboard_crisis.py`. Check of the shock rule: `scripts/evaluate_crisis_rule.py` |
| Buying at low prices, steps below the high | `src/services/market_entry.py` | Shown by `src/gui/tabs/market_entry.py` in the crisis warning; amounts for the own cash: `src/gui/tabs/portfolio/entry.py`. Markets and their past results: `MARKETS`, measured by `scripts/evaluate_entry_rule.py --all` |
| Replay of the past with the own portfolio or an amount | `src/services/portfolio_simulation.py` | Trades what `advise()` in `src/services/portfolio_advice.py` suggests, on real prices; results are never stored. Card of the Simulations tab: `src/gui/tabs/portfolio_simulation.py` |
| Database schema, migration | `src/models/` | Alembic revisions: `migrations/versions/` |
| API and worker database permissions | `scripts/db/configure_runtime_roles.py` | Compose runs it after migrations in `db-init`. Keep the table allowlists in sync with the REST routes and pipeline phases. |
| GUI tab, layout, callbacks | `src/gui/tabs/` | Each tab has `create_layout()` and `register_callbacks(app)`; wired up in `src/gui/app.py` |
| Dashboard tab, cards that sum up other tabs | `src/gui/tabs/dashboard/` | Cards: `src/gui/tabs/dashboard_overview.py`; portfolio card: `src/gui/tabs/dashboard_portfolio.py`, whose figures must not reach a log or `cached_query` (Redis); coming events: `src/gui/tabs/dashboard_calendar.py` |
| Calendar tab: events, filters, views | `src/gui/tabs/calendar/` | Events without a database: `src/services/event_calendar.py`; kinds and their icons: `kinds.py`; earnings, news, predictions, filters: `data.py`; file for other calendars: `export.py`; views and their navigation: `views.py`; zoom with wheel, keys and buttons: `src/gui/assets/calendar_zoom.js`; buy and sell signals of an event: `recommendations.py`; times and days of the strategies: `src/strategies/schedule.py`. Reminders in every tab: `reminders.py`, browser part: `src/gui/assets/calendar_reminders.js`. Hit rate around events: `src/services/event_hit_rate.py`, which needs the `past` dates in the file below. Dates of central banks and US data: `config/economic_calendar.json`, to be renewed every year from the sources named there |
| Live charts, overlays, panels | `src/gui/tabs/charts/` | Figure: `price_figure.py`; panel: `panel.py`; settings: `chart_options.py`; indicators: `indicators.py`; keys: `SHORTCUTS` in `layout.py`; list of the lines: `overlay_lists.py`; browser part: `src/gui/assets/price_charts.js`; callbacks by topic in `callbacks/` |
| Relationship graph, influence between companies, topics | `src/services/relationship_graph.py` | Tab: `src/gui/tabs/graph.py`; 3D view: `src/gui/assets/relationship_graph.js`; relation types and topics: `src/utils/news_relations.py`, also named in `config/prompts/content_understanding.txt`; older articles: `scripts/backfill_relations.py`; 3D library: rebuild with `scripts/dev/build_graph_vendor.sh` |
| REST endpoint | `src/api/routers/` | App setup: `src/api/main.py` |
| Trading hours and holidays of exchanges, clock in the top bar | `src/services/market_hours.py` | Lunar holidays, once a year: `config/exchange_holidays.json`. Index levels: `src/services/market_indices.py`; browser part: `src/gui/assets/market_clock.js`; markup: `create_navbar()` in `src/gui/components.py` |
| Settings, environment variables | `src/config/settings.py` | Document new variables in `.env.example` |
| Docker, start, stop, logs, smoke test | `run.sh` | Compose file: `docker-compose.yml` |
| Same data on several computers, one active at a time | `scripts/sync.py` | Guide: [docs/setup/TWO_COMPUTERS.md](docs/setup/TWO_COMPUTERS.md). `run.sh` (`sync_acquire`, `sync_release`) saves and restores; hourly dump: `scripts/docker/sync-dump.sh`; state for the top bar: `src/services/sync_status.py`, `src/gui/utils/sync_pill.py`. The dumps contain the portfolio: only a private repository, never GitHub |
| Screenshots of the README, demo data | `scripts/dev/render_screenshots.sh` | Renders the last commit with made-up data in a temporary database; data: `seed.py` and `prices.py` in `scripts/dev/screenshots/`. Never take them from the real database |
| HTTPS, certificates, access from the local network | `scripts/docker/nginx.conf` | Service `proxy` in `docker-compose.yml`; certificates: `scripts/docker/make-certificates.sh`; origins and password: `src/gui/access.py` |
| Desktop icon, start menu entry | `scripts/desktop/` | `install.sh` creates both, `launcher.sh` calls `run.sh` in a terminal |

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
| Click on a button inside a chart panel | a store in `PANEL_BUTTONS` of `src/gui/tabs/charts/layout.py`; never the button as an `Input`: after a partial redraw Dash sends old clicks again |
| Callback that follows the open charts | `Input("open-charts", "data")`, never `chart-tabs-store`: the browser restores that on every page load, also while the tab is closed |
| Parallel LLM calls in a batch | `map_llm_calls()` in `src/services/llm_service.py`; the call must not use a database session |
| Figure styling, "no data" and loading figures | `src/gui/utils/plot_theme.py`; give every `dcc.Graph` a `figure`, otherwise it starts white |
| Placeholder while a container loads | CSS class `load-area` on the empty container |
| Filters inside a card, actions in its header | CSS classes `filter-bar`, `card-tools` |
| Show a stored time, limits of a date filter | `local_time()`, `day_start()`, `day_end()`, per day: `sum_by_local_time()` in `src/gui/utils/time_format.py`; the database returns UTC |
| Color class of a gain or loss | `gain_class()`, or `percent_change()` with its text, or `followed_change()` for the result of a buy or sell, in `src/gui/utils/price_format.py` |
| Current market regime, or the one at a past time | `latest_regime()` in `src/services/market_regime.py`; the newest row can be a placeholder after a failed download |
| Company name without its legal form | `short_name()` to show it, `plain_name()` to compare, in `src/utils/company_names.py` |
| Color of a decision or a risk score | `decision_color()`, `risk_color()` in `src/gui/utils/decision_style.py`; a badge with a decision also gets the class `decision` |
| Limit for positive and negative news | `SENTIMENT_THRESHOLD` in `src/models/processed_news.py` |
| Costs of a simulation for another amount, exchange rate to USD | `costs_for_amount()` in `src/simulations/risk_calculations.py`, `usd_rate()` in `src/gui/utils/price_format.py` |
| Sentiment of an article for one company | `NewsEntityMapping.sentiment`, and only if that is empty `sentiment_overall_sql()` in `src/models/processed_news.py` |
| Suggested amount for a simulation | `size_investment()` in `src/simulations/risk_calculations.py`; the stored size is already reduced by the risk |
| Number of articles without a given analysis | `count_missing()` in `src/services/news_records.py` |
| Field for a range of dates | `date_range_picker()` in `src/gui/utils/date_filter.py`, never a bare `dcc.DatePickerRange`; quick choices in its calendar: `src/gui/assets/date_fields.js` |
| Number typed into a form with money | text field, `trade_numbers()` and `form_number()` in `src/services/portfolio_csv.py`; a number field of an English browser made 125 of 12,5. Comma in all other number fields: `src/gui/assets/number_fields.js` |
| Button that resets the filters of a tab | `reset_button()`, `register_filter_reset()` in `src/gui/utils/filter_reset.py` |
| Date filter of a tab as a condition | `in_date_range()` in `src/gui/utils/date_filter.py` |
| Height of the menu of a dropdown | `MENU_HEIGHT` in `src/gui/utils/dropdowns.py`, for every `dcc.Dropdown` |
| Dropdown options, prices, time spans | `options.py`, `price_format.py`, `time_format.py` in `src/gui/utils/` |
| Callback refreshing on a tab's tick | `live_callback` and `tab_tick` in `src/gui/utils/ticks.py`; sends only changed content and starts with the first tick of the tab, not with the page. Dashboard cards that seldom change: `calm_tick` |
| Callback that loads a tab when it is opened | `tab_opened` in `src/gui/utils/ticks.py`; never `Input("tabs", "active_tab")`, which runs for every tab. List big tables in `LARGE_TABLES` there. Set `prevent_initial_call=True` if the layout already shows the right state, and leave out `data=None` of a `dcc.Store`: both start callbacks on every page load |
| Prices for a display that refreshes itself | `serve_stale()` in `src/services/market_data.py`: shows slightly old data at once and renews it in the background; not for decisions |
| Price in hundredths of a currency (pence) | `MINOR_UNITS` in `src/services/market_data.py`; what stands before a price: `currency_of_quote()` in `src/gui/utils/price_format.py` |
| Bar behind a number in a table, bar for a rise or fall | CSS class `meter` with `--share`; evidence of a strategy: `evidence_mark()` in `src/gui/utils/strategy_style.py`; `direction_bar()` in `src/gui/tabs/dashboard_overview.py` |
| Error handling of a callback | `safe_callback` in `src/gui/utils/callbacks.py` |
| Icons (never emojis) | `icon()`, `icon_text()` in `src/gui/utils/icons.py`; SVGs in `src/gui/assets/icons.css` |
| Logo or initials of a company | `company_logo()`, `company_label()` in `src/gui/utils/company_logos.py`; icons in `config/company_logos.json`, refreshed by `scripts/dev/update_company_logos.py`; own images in `config/logos/` stay out of Git |
| Row of key figures above a table, gray for few results | `key_figure_row()`, `share_figure()`, `return_figure()` in `src/gui/utils/key_figures.py`; cards per tab: `figures.py` in its package, `src/gui/tabs/news_figures.py` |
| Predictions whose horizon still runs, in SQL | `still_running()` in `src/services/outcome_queries.py` |
| Whether predictions may lead to a suggestion to trade | `signals_unproven()` in `src/services/portfolio_advice.py`, also true while too few have ended; `signals_fail()` only says that they did badly |
| Entities with recent predictions, to link holdings with their news | `load_news_names()` in `src/services/portfolio_advice.py`; `load_signals()` combines thousands of predictions, only for their direction |
| Return of following a prediction, in SQL | `followed_position()` in `src/services/outcome_queries.py`; stored returns are moves of the market |
| Key figure that filters the list below when clicked | `figure_filter()`, `clicked_filter()` in `src/gui/utils/key_figures.py` |
| List of the latest articles about some companies | `articles_about()`, `article_row()` in `src/gui/utils/article_list.py` |
| Number of articles that wait for a phase | `COUNT_PENDING`, `count_backlog()` in `src/services/backlog.py` |
| Companies of an article as logos | `companies_of()`, `company_logos()` in `src/gui/utils/article_companies.py` |
| Key figure card, colors, spacing | `metric_card()` in `src/gui/components.py`; tokens in `src/gui/assets/theme_dark.css` |
| Control with its label in a form or filter, control that the browser remembers, dialog that asks before an action | `labeled_field()`, `SAVED_IN_BROWSER`, `confirm_modal()` in `src/gui/utils/form_fields.py` |
| Small table of results | `result_table()` in `src/gui/utils/tables.py`; basis points as percent: `percent()` in `src/gui/utils/strategy_style.py` |
| Leave out table columns on phones, or show each row in two lines there | `hide_on_phones()`, `stack_on_phones()` in `src/gui/utils/tables.py` |
| Pages of a long table | `page_buttons()`, `register_pages()`, `page_count()` in `src/gui/utils/tables.py`; Dash asks every mounted component on every change, so keep tables short |
| Name of an event type | `event_name()` in `src/gui/utils/event_names.py` |
| Paginated table with delete dialog | `src/gui/helpers/record_browser.py` |

## Rules

- Write code, comments, docs and commit messages in English.
- No AI attribution in commits, pull requests or branch names.
- Build queries with SQLAlchemy 2.0 `select()`, not `Session.query()`.
- Change the schema only through an Alembic revision.
- Never read, print or commit `.env` or `.env.local`; never log API keys (`src/utils/redact.py`).
- Portfolio data (trades, amounts, brokers, cash) stays in the local database. Never pass it to an LLM, the API, logs or any online service, and do not read it from the real database. Only symbols and ISINs go to Yahoo, for prices.
- Put operational scripts in `scripts/`, not in the repository root.
- On a release, keep `VERSION` in `src/config/settings.py`, `pyproject.toml` and the docs headers in sync.
- Several agents may share this checkout. Keep changes you did not make, stage only your own hunks, and do not use `git stash`, `git reset --hard`, `git restore` or `git clean`.

## Validate

```bash
ruff check src scripts tests
pytest tests -q
scripts/dev/test_with_database.sh   # the same with a temporary PostgreSQL: skips nothing, touches no real data
./run.sh smoke        # checks the running stack, including the test suite
```

Tests that need PostgreSQL are skipped when it is unreachable; report them as skipped, not as passed.
