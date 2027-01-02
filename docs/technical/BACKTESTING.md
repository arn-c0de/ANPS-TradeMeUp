# Backtesting and tuning

`scripts/backtest.py` replays past news with the code of the live agents and compares the
predictions with the prices that followed. It works in a database of its own,
`<live database>_backtest`. The live database is only read, and only by `import`.

Python runs it directly on the host; `./run.sh backtest ...` runs the same in the container.
`analyze` needs the container, because only there the key of the language model is set. The
container uses the code of the checkout, so no restart is needed after a change.

The dashboard offers the same under **Simulations > Backtest**: choose periods, fetch, analyse,
load prices, test, compare and check, with progress and the results of earlier tests. It starts
this script in the background (`src/services/backtest_jobs.py`) and keeps the last 100 jobs in
`logs/backtest/jobs`. A restart of the dashboard ends a running job; start it again to continue.

Results of an earlier version of the calculation are marked as outdated and can be repeated, one
or all of them. The old results stay. Raise `CALCULATION_VERSION` in `src/services/backtest.py`
with every change that alters the result of a test, also in the agents that are replayed. A final
check is never repeated: it would look at other days.

Only one of `import`, `fetch`, `analyze` and `prices` runs at a time, whoever started it. They
create and migrate the database when needed. `./run.sh` refuses to start, stop or restart
the stack meanwhile, unless `FORCE=1` is set.

## Workflow

Compose installations with a dedicated dashboard database login prepare the
backtest database at startup. The dashboard owns the backtest schema and can
apply backtest migrations there. Live database migrations run in the separate
database initialization service.

```bash
python scripts/backtest.py init
python scripts/backtest.py import --from 2026-07-01 --to 2026-08-01   # from the live database
python scripts/backtest.py fetch --from 2026-09-01 --to 2026-10-01    # or headlines of Reuters
./run.sh backtest analyze --max-tokens 300000                         # costs tokens
python scripts/backtest.py prices
python scripts/backtest.py run                                        # live parameters
python scripts/backtest.py tune --grid threshold=0.4,0.5 --grid exposure.indirect=0.6,0.8
python scripts/backtest.py verify --set threshold=0.5
```

`params` lists what can be tuned and where the value lives, `status` what the database holds.
`prices` only loads what is missing or older than four days. Use `--refresh` sparingly: Yahoo
blocks an address after a few hundred requests, and the live pipeline shares it.
After `prices`, the commands `run`, `tune` and `verify` need no network and repeat exactly.

Use `run --exact-time`, `tune --exact-time` or `verify --exact-time` to include only
articles with a recorded source publication time and time zone. The dashboard switch
**Source-stamped articles only** does the same. A result reports timing coverage per
article–ticker pair. Older articles without provenance remain unknown and are omitted
from this strict sample. New entries with an uncertain publication time are replayed
from their first observation when available. Date-only Google News results continue
to count from the end of their day in California. Keep the same timing selection
between tuning and final verification.

- `fetch` takes about 15 seconds per day of news. Google refuses faster requests. It delivers
  headlines, rarely the text of an article.
- `analyze` spreads the budget evenly over the days, because 20 days with 5 articles tell more
  than one day with 100. An article costs about 2,400 tokens. It works in batches of 20 and stops
  after the one that exceeds the budget. Call it again to continue; `--from` and `--to` limit it. Its answer names the tokens used and the
  articles still open, which tells the cost of the rest.
- `analyze --stored-only` maps the companies that finished analyses already name. Free, and also
  runs on the host.
- `analyze --themes-only` maps funds by the words of the headline and costs nothing. A later
  full `analyze` replaces these mappings.

## Rules for tuning, also for agents

1. **Tune on old news, decide on new news.** `run` and `tune` never see the newest 30 days
   (`--holdout-days`), nor trades that reach into them. Only `verify` does.
2. **Use `verify` once per idea.** Every look at the holdout uses it up. Its answer contains
   `earlier_holdout_checks`; do not try variants until one passes. It refuses while fewer than
   20 days have outcomes, and then does not count.
3. **Follow `recommended`.** `tune` names a combination only if it has enough trades and beats
   the live parameters in each third of the period. `null` means: change nothing.
   The ranges of `tune` widen with the number of combinations, as the best of many looks good by
   chance. They are therefore wider than those of `run` for the same parameters.
4. **Change a live value only if `verify` says `better`** for the tuned horizon. `params` shows
   the place. Name the numbers in the commit message and adjust the tests that state the value.
5. **`too little data` is no result.** It needs 100 trades on 20 days at least. Get more news
   instead of a finer grid.
6. Every run is kept in `logs/backtest/experiments.jsonl`. Look there before you repeat one.

Variants of the news signals that were tested without success:
[news-signals-backtest-2027.md](../research/news-signals-backtest-2027.md).

Add `--json` for one JSON document on stdout. Exit codes: 0 done, 1 failed, 2 wrong usage or
nothing to evaluate.

## Trading strategies

`python scripts/backtest.py strategies` answers two questions, as does **Simulations > Strategies and news**:

1. Does a strategy earn more on its own than the average of the same large US stocks on the same days? Ten years of
   daily prices; calendar effects trade the S&P 500 fund over its whole history. Needs no database.
2. Do the trades from past news get better if only those count on which the strategy agrees? Needs news, analyses
   and prices in the backtest database. `together` are the trades with agreement, and the difference is that to all
   other news trades.

`--only ID,ID` limits it, `--horizon` sets the holding time of the news trades. Prices are kept for three days in
`logs/prices/bars`. The newest 30 days stay out here as well.

`python scripts/backtest.py signals` shows what the rules would trade at the next open. It is no test and is not recorded.

- Signals use only what was known: a signal from a close is traded at the next open.
- Every position is sold after a fixed time, without stops and targets. This simplifies most strategies; the docstring
  of each rule in `src/strategies/rules/` says what is tested.
- The ranges get wider with the number of strategies in one run. Do not test one after the other until one passes.
- A strategy is only `better` if the whole range and both halves of the period are above zero.

### ETF portfolio comparisons

Use **Simulations > Strategies and news > ETF strategy comparison** or run
`venv/bin/python scripts/backtest.py portfolios --start-year 2020 --year 2026`. Omit `--start-year` for one calendar
year. Each year's USD total return uses the dividend-adjusted closing prices of the last session of that year and
the previous year. Full-period annualized returns require every year in the selected range. Earlier years without a
listed fund remain visible as missing. Use `--json` to include maximum drawdowns based on daily closes.

The pairs are RSP/SPY (equal weight), VFLO/VONV (cash flow and growth), NIXT/DFAT (index deletions against a
small- and mid-cap value peer), and AVUV/IWN (profitable small-cap value). The comparison needs no backtest
database. The ETF returns reflect each fund's complete selection and weighting process. Testing the stock selection
rules independently requires historical index membership or company data available at the time.

### Cost sensitivity of model scores

`venv/bin/python scripts/evaluate_price_signals.py --cash-flow --model --costs` adds a portfolio
comparison to the rank correlation report. At each scheduled rebalance, each model selects
the top fifth of the same available stocks. The first fill is at the next close, and holding
windows of 1, 5 or 20 trading sessions do not overlap. Positions are equal-weighted at each
rebalance, with cutoff ties sharing the available weight.

The test applies 10 and 25 basis points round trip, charging half that rate per dollar traded
at entry, rebalance and liquidation. Rebalance turnover accounts for price drift. If a
selected stock has no price at either scheduled close, the window is omitted for both models
and interrupts the return series. The output shows pricing coverage and arithmetic mean
net returns per window, with a paired block interval adjusted for the horizons and cost
levels tested. This is a fixed-cost sensitivity test at closing prices. It does not estimate
market impact or compound across missing windows.

The equal-weight reference rebalances across every stock eligible for both models, with
the same cost and fill rules. It uses only windows where all reference holdings can be
priced. Its coverage is shown separately so missing prices in unselected stocks do not
discard the original model-to-model comparison.

To isolate a single historical price feature, run
`venv/bin/python scripts/evaluate_price_signals.py --candidate momentum_12_1 --model --costs`.
The baseline uses the existing short-term price signals. Both models train and score on
the stock-days for which the candidate is available.

## What the numbers mean

| Field | Meaning |
|---|---|
| `net_bps` | Return per trade beyond the S&P 500 fund and after costs, in basis points (100 = 1%). Decides |
| `net_bps_low`, `net_bps_high` | 95% interval. Draws whole days, because trades of one day move together, and as many neighbouring ones as the horizon has sessions, because their returns overlap |
| `hit_rate`, `always_up` | Share of right directions, and that of a buyer of the same securities |
| `rank_ic` | Rank correlation of expected and realised returns. 0 is none, 0.05 is good |
| `net_bps_double_costs` | The same at twice the costs. An edge that only exists at the assumed costs is none |
| `mean_gain_bps`, `mean_loss_bps` | Average trade with a gain and with a loss, after costs. Many small gains and a few large losses show here, not in the hit rate |
| `interval_coverage` | Share of the returns inside the range the prediction gave for nine of ten. Well below 0.9, the assumed volatility is too low, and with it the flat band, position sizes and stops |
| `brier`, `brier_reference` | Error of the confidence, and that of stating the hit rate for every trade. 0.25 is a coin flip, lower is better; above the reference, the confidence tells nothing about single trades |

## Method and limits

- `fetch` only learns the day of an article, not the time. Such an article counts from the end of
  its day, so its trade starts up to a day later than that of the live pipeline. What happens in
  the first hours after a report can only be tested with articles that were collected live.
- A prediction is made 30 minutes after publication (`--delay`) and bought at the next close.
  Volatility and market regime come from sessions that were over by then.
- Several articles on one security that would be traded at the same close count as one trade, the first. News from
  Friday evening to Monday is one trade.
- A verdict needs 100 trades on 20 days, over 20 sessions on 80 days. Shorter periods, such as the
  default holdout of 30 days, can only judge the horizons of 1 and 5 sessions.
- Costs are 10 basis points per round trip (`--cost`).
- Trained models are left out: they may have learned from the same articles.
- **The language model may know the outcome of old news.** News from before the end of its
  training looks better than it will be live. Such results are good for a comparison of
  parameters and no proof of an edge.
- Prices are those of today's listings. Companies that were taken over or went bankrupt are
  missing, which flatters the result.
