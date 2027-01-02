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
