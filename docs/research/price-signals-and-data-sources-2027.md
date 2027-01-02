# More data for predictions: cheap stocks and new sources

*January 2027. Measured with `scripts/evaluate_price_signals.py`; literature and sources from a
web search, whose claims were not checked one by one. Check limits and terms before using a source.*

## Does "cheap compared with its own past" predict returns?

Measured on 129 US stocks, 290,600 stock-days, 2017-02 to 2026-12, entry at the next close.

- No. Distance to the one- and three-year high, the three-year z-score and the three-year
  reversal prove nothing over 5 or 20 sessions. What little there is points the other way:
  stocks near their high did slightly better than fallen ones.
- Only `momentum_12_1` over 1 session passes the test (IC +0.022). One of 24 combinations,
  before costs, and it is not proven over 5 or 20 sessions: not enough to trade on.
- A model with these signals does not reliably beat one without them on unseen years.
- The list holds today's large companies, chosen with hindsight. Without the correction for
  that, several signals look proven that are not.

The signals are therefore **not** features of the prediction model. About 86 independent
20-session periods are also too few to detect a small effect: "not proven" is not "disproven".

Published work agrees: nearness to the 52-week high was positive
([replication](https://www.sciencedirect.com/science/article/pii/S0261560610001099)), and
spreads of 97 known signals fell by 58% after publication
([McLean and Pontiff](https://www.onlinelibrary.wiley.com/doi/full/10.1111/jofi.12365)).

## Next sources, in this order

| Source | Adds | Cost | Trap |
|---|---|---|---|
| [SEC EDGAR](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | Profit, sales, debt; insider purchases (Form 4). US only | free, 10 requests/s | Join on the filing time, not the quarter end; `frames` contains later corrections |
| [Alpha Vantage](https://www.alphavantage.co/documentation/) | Earnings surprises | free, 25 requests/day | Usable only after the release; past estimates may have been revised |
| [GDELT](https://blog.gdeltproject.org/gdelt-2-0-our-global-world-in-realtime/) | News metadata since 2015, for more labelled events | free | Use the time first seen; many copies |
| [FRED/ALFRED](https://fred.stlouisfed.org/docs/api/fred/alfred.html) | Rates, spreads, inflation as first published | free | Revised values look ahead |
| [EODHD](https://eodhd.com/pricing) | Prices including delisted stocks, US and Germany | EUR 19.99/month | Coverage varies; removes most of the hindsight problem |

Fundamentals come first: only they separate a cheap stock from one whose profits fell. Candidates:
earnings yield and EBIT/EV against their own five years, gross profitability, and the F-score.

## Do company reports help?

Measured on 2027-01-02 with real SEC reports of 115 of the 129 companies
(`src/ml/fundamental_signals.py`, `python scripts/evaluate_price_signals.py --fundamentals --model`).

- Not proven. None of the seven value and quality signals passes the gate at any horizon.
- Together they add +0.001 (1 session), +0.002 (5) and +0.013 (20) to the IC of the model. Only
  the last is large enough, but its t-value is 1.5 and nearly all of it comes from the first half.
  The model with them still has a negative IC over 20 sessions.
- So no database table and no change to the predictions.

Limits: 14 companies report under IFRS or are not at the SEC, and some that file annual reports
as foreign companies are left out as well. The comparison with the own past exists for about half
of the days. Some reports state the number of shares in thousands or millions; that is repaired.

## The same test with many more stocks

`python scripts/evaluate_price_signals.py --universe 2500 --model` compares on every day the 500
stocks that were traded most **at that time**, so that fallen companies count as well. Yahoo refused
after 1281 of the 2500 histories; measured with those (1.19 million stock-days, 765 companies).

- "Near the high" and "cheap" both vanish over 20 sessions: the IC of the distance to the high falls
  from +0.015 to -0.001, that of `zscore_3y` from +0.013 to +0.001. The former came from hindsight.
- `momentum_12_1` over 1 session again is the only one that passes (+0.019).
- Models with the longer price history are worse over 5 and 20 sessions, -0.003 and -0.016.

Still missing: the smaller half of the list, where most fallen companies are, and delisted stocks.
The reports of the SEC were not measured on this list. Further signals from daily prices are not
worth the effort; what is left to try is information that prices do not hold, such as earnings
surprises and more labelled news.

## Gate for a new feature

Same stocks and days with and without it, trained on earlier years only. It goes into the
predictions when the gain in IC is at least 0.005, clear in both t-values, present in both
halves, and still there after 10 to 25 basis points per trade.

## What held up across calendar years?

On 2027-01-02, the ETF comparison used Yahoo Finance dividend-adjusted US dollar closes.
All four pairs have two full calendar years in common. Drawdowns use daily closing values.

| Pair | Annualized return, 2025–2026 | Years ahead | Maximum drawdown, fund / benchmark |
|---|---:|---:|---:|
| RSP / SPY | 12.16% / 12.37% | 1 of 2 | −15.96% / −18.76% |
| VFLO / VONV | 21.67% / 18.80% | 2 of 2 | −17.22% / −14.64% |
| NIXT / DFAT | 17.31% / 8.65% | 1 of 2 | −25.26% / −22.66% |
| AVUV / IWN | 8.48% / 10.69% | 1 of 2 | −25.08% / −21.92% |

Over 2020–2026, AVUV led IWN in six of seven years and returned 12.45% annualized versus 8.09%,
with a deeper maximum drawdown of −49.37% versus −44.56%. RSP led SPY in three of seven years
and returned 11.02% annualized versus 13.85%. VFLO had three full years of data, 2024–2026,
and led in each year. NIXT's cumulative advantage was concentrated in 2026.

Fund-level comparisons measure the combined effect of index membership, selection, weighting and fund
implementation. Applying the feature gate still requires point-in-time stock-level inputs and a test
of the predictions with and without each candidate. Run the same periods with
`venv/bin/python scripts/backtest.py portfolios --start-year 2020 --year 2026` or change the first
year to 2025 for the common window. [Backtest guide](../technical/BACKTESTING.md)

## Does trailing free cash flow yield improve stock predictions?

The January 2, 2027 run covered 129 US stocks from February 2017 through December 2026.
The signal was available on 98,177 of 290,600 stock-days, across 58 stocks. It divides trailing
operating cash flow less reported property, plant and equipment purchases by equity market
capitalization. Both cash-flow inputs must match the same filing and fiscal period. Figures
are available from the next day. This test uses trailing cash flow and equity market value.
The VFLO screen also uses forecasts, enterprise value and a growth filter.

| Holding period | Standalone rank IC | Change in walk-forward model rank IC |
|---|---:|---:|
| 1 session | +0.002 | −0.002 |
| 5 sessions | −0.006 | −0.002 |
| 20 sessions | −0.009 | +0.002 |

The model comparison uses the same covered stock-days for both models, with price signals
and the existing fundamental signals as the baseline. At each year boundary, training
uses only returns whose actual exit session has passed, including for stocks with gaps in
their prices. Share-count unit corrections use the history available on each filing day.
The model difference stays below the +0.005 minimum at all three horizons. At 20 sessions,
the difference was −0.001 in the first half and +0.004
in the second half.
The historical universe is drawn from today's listed companies.

The cost test compares long-only portfolios using the top fifth of stocks from the same
daily universe. It uses non-overlapping holding windows and charges for turnover.
Differences are changes in mean net return per holding window, in basis points.

| Holding period | Priced windows | Difference at 10 bp round trip | Difference at 25 bp round trip | Adjusted 95% interval at 25 bp |
|---|---:|---:|---:|---:|
| 1 session | 1,756 of 1,756 | −0.5 | −0.1 | [−4.0, +3.8] |
| 5 sessions | 351 of 351 | +2.5 | +2.5 | [−16.7, +21.7] |
| 20 sessions | 87 of 87 | −52.4 | −52.3 | [−128.2, +23.7] |

Every interval includes zero. The 20-session portfolio earned less with the signal despite
a small increase in rank IC. [Cost test methodology](../technical/BACKTESTING.md#cost-sensitivity-of-model-scores)

```bash
venv/bin/python scripts/evaluate_price_signals.py --cash-flow --model --costs
```

## Does 12–1 momentum improve the ranked portfolio?

The January 2, 2027 comparison adds just `momentum_12_1` to the baseline of volatility
and 5- and 20-session momentum. The candidate had values for 260,024 stock-days across
129 stocks. The walk-forward gain in rank IC was +0.011, +0.010 and +0.010 over the
1-, 5- and 20-session horizons. The t-values after the hindsight correction were
+0.8, +0.4 and −0.2, below the required +2.0 at each horizon.

All scheduled portfolio windows and their equal-weight references could be priced.
The table gives mean net basis points per window at 25 basis points round-trip cost.
The reference rebalances across every eligible stock at the same frequency.

| Holding period | Windows | Baseline | With momentum | Equal weight | With momentum vs equal weight, adjusted 95% interval |
|---|---:|---:|---:|---:|---:|
| 1 session | 1,503 | −9.2 | −3.0 | +5.6 | −8.6 [−14.4, −2.8] |
| 5 sessions | 300 | +8.9 | +14.0 | +28.6 | −14.7 [−45.7, +16.3] |
| 20 sessions | 75 | +2.8 | +69.4 | +110.8 | −41.4 [−156.8, +74.0] |

The one-session improvement over the baseline was +6.1 bp with a paired interval of
[+0.2, +12.1] at 25 bp cost. At 10 bp cost it was +3.5 bp with an interval of
[−2.5, +9.4]. The augmented model trailed equal weighting on average at both cost
levels and all three horizons. The candidate was selected from a previous screen of
this history, so this is a historical follow-up on the same universe.

```bash
venv/bin/python scripts/evaluate_price_signals.py --candidate momentum_12_1 --model --costs
```
