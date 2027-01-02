# Trading Simulation System

**Last updated:** 2026-04-28

## Overview

Trading simulations are part of the current PostgreSQL-backed application flow. They operate on predictions and market data and are exposed through the GUI and pipeline code.

## Main code locations

- `src/simulations/trading_simulator.py`
- `src/simulations/risk_calculations.py`
- `src/agents/trading_simulation_agent.py`
- `src/models/trading_simulation.py`

## Setup

```bash
docker compose up -d postgres
alembic upgrade head
```

The `trading_simulations` table is managed by Alembic migrations. Do not use old one-off setup scripts.

## Generate simulations

```bash
python scripts/run_mvp_pipeline.py
python scripts/run_continuous_pipeline.py
python scripts/resimulate_all.py   # --open: only those whose horizon still runs
```

## View in the GUI

```bash
python scripts/runtime/run_dashboard.py
```

Check:

- `Predictions` tab
- `Simulations` tab

## Portfolio simulation

The card "Portfolio Simulation" of the `Simulations` tab answers another question than the table below it:
what would the whole portfolio be worth if its suggestions had been followed? See
`src/services/portfolio_simulation.py`.

- It starts with today's holdings and cash, scaled to a total amount if one is entered, or with money only.
- Each decision sees the predictions and closing prices from before that day, and trades at the next
  opening price. Fee, spread, tax, stop loss and take profit are settings.
- Two lines serve as comparison: the same start without any trade, and everything in an MSCI World fund.
- "Skill or luck?" repeats the simulation 20 to 40 times with the same signals dealt to random securities. Only a
  result better than 95% of these runs speaks for the signals.
- Monthly payments count as money paid in, not as gain. Without trades they stay cash, the fund line invests them.
- "Other settings" repeats the run with one setting changed each. Picking the best one is hindsight.
- Starting with "My portfolio back then" uses the recorded trades up to the start; later ones are ignored.
- Holding today's securities from the start is hindsight. It affects the simulated line and the one without
  trades alike, so compare these two with each other. Delisted securities have no prices and are never bought.

## Historical note

Older versions of this document referenced SQLite backups and one-off setup scripts such as `add_simulation_table.py`. Those paths are obsolete after the repository refactor and PostgreSQL migration.
