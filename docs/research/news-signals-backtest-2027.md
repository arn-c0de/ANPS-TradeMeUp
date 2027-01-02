# Do the news signals beat the market?

*2 January 2027. 913 pairs of article and security, 4 January to 3 December 2026, before the holdout,
which was not touched. Prices of that day, costs of 10 basis points, rules of
[BACKTESTING.md](../technical/BACKTESTING.md).*

**No.** With the live parameters a trade over one session ends 39 basis points behind the market
(95% interval -67 to -11), over five sessions 34 behind (-93 to +24).

13 variants were fixed before looking and tested over 1 and 5 sessions. With 26 tests, a result
counts from |z| > 3.1. None reaches it.

| Variant, 1 session | Trades | Net, bp | 95% interval | z |
|---|---|---|---|---|
| Live parameters | 534 | -39 | -67 to -11 | -2.8 |
| Opposite of every call | 534 | +19 | -9 to +47 | +1.3 |
| Directly affected companies only | 408 | -43 | -78 to -10 | -2.5 |
| Impact from 0.5 | 395 | -43 | -81 to -5 | -2.2 |
| Impact from 0.6 | 238 | -21 | -55 to +16 | -1.2 |
| Confidence from 0.55 | 344 | -39 | -75 to -4 | -2.2 |
| Long only | 302 | -20 | -47 to +10 | -1.4 |
| Short only | 232 | -64 | -119 to -13 | -2.4 |
| Earnings and guidance only | 148 | -29 | -69 to +18 | -1.3 |
| Price did not move with the news on the day of entry | 260 | +7 | -21 to +39 | +0.5 |

Too few trades for a verdict: articles with an exact time (27), sentiment from 0.7 (35), price moved
with the news by more than one usual daily move (95).

## What this means

- No parameter is worth changing. Trading the opposite is not proven either.
- Much of the loss comes from short calls made after a fall of the chip makers, on 29 July and
  20 November. The sector recovered on the next day. The median trade loses 25 basis points as well.
- The effect that can be found with this much data is about 45 basis points. A smaller one may exist.
- **The test does not reproduce the live pipeline.** Only 56 of the 913 pairs have an exact time of
  publication. The others count from the end of their day, up to a day late, and a reaction to news
  is mostly over by then.

## Next step

An import of the live articles since 1 October added only 30 to the 457 that were already there. The
run from 2 October to 3 December (530 pairs, largely the ones above) shows no edge either: -24 basis
points over one session (-56 to +6), -1 over five (-57 to +57), too few days for twenty.

Let the live pipeline collect articles, which have an exact time, and repeat the test with the live
parameters once 100 trades on 20 days lie before the holdout of 30 days. Further variants on the present data
would only find chance.
