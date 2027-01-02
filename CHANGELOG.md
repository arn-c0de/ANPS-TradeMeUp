# Changelog

**Last updated:** 2027-01-02

All notable changes to this project will be documented in this file.

## [1.0.6] - 2027-01-01

### Added (several computers)
- `./run.sh sync`: several computers use the same database, one at a time, through a private Git repository. A start
  loads the newest data, a stop saves it, and a start is refused while another computer is active. See
  `docs/setup/TWO_COMPUTERS.md`
- The pipeline continues on the next computer if it ran on the one before. The desktop icon and the top bar of the
  dashboard show the active computer and the last save
- `run.sh` makes `.env` readable for its owner only

### Changed (HTTPS only)
- Docker publishes the dashboard and the API over HTTPS only, and plain HTTP is redirected. `run.sh` creates a
  certificate authority for the installation; import `certs/ca/ca.crt` once in the browser. Filters and amounts that the
  browser remembered for the HTTP address have to be entered again
- `HTTPS_BIND=0.0.0.0` opens the dashboard to the local network. It does not start without `DASH_PASSWORD` then

### Added (calendar views, strategies and recommendations)
- The Calendar switches between day, week, month, year and list. Back and forward follow the view, a field goes to any
  date, and month and year in the title open their view. The day shows trading hours and day trading times as bars
- All strategies with known times or days are in it: 23 day trading strategies with their entry times, monthly, quarterly
  and yearly reviews, rolls of options, and what strategies do around the Fed and quarterly reports. The filter names
  the 20 strategies that have no dates
- Recommendations: what the predictions suggest to buy or sell at the next open, the last checked signals of the
  strategies and whether the predictions agree, and a verdict at reports and other events of a company. While the
  predictions are no better than their yardstick, or too few have ended to judge them, only the direction is shown, and
  the Calendar says that there is nothing to do. Dates of strategies are marked as no signal
- Rate decisions of the Bank of England, the Swiss National Bank and the Bank of Japan, US GDP with PCE inflation, and
  US retail sales for 2027
- The filters by strategy, recommendation and region are remembered, and a note says why a chosen strategy is missing
- On phones the filters are behind a button. The dashboard names the next rate decisions and economic data
- The Calendar says how often 1 and 5 day predictions were right when a quarterly report, a Fed decision, US inflation or
  the jobs report came before they ended, next to those without any of these and to buying everything
- Reminders in every tab 10, 30 or 60 minutes before rate decisions, economic data and reports of held companies
- The Calendar on phones: fewer rows of buttons above the month, swiping goes back and forward, a tapped day comes into view
- Keys in the Calendar: arrows for back and forward, T for today, D, W, M, Y and L for the views
- Zoom in the Calendar from the year to the month, week and day and back: with the mouse wheel over a month, week or day,
  a pinch on the touchpad, the keys + and -, two fingers on a touch screen, or two buttons. The new view grows out of its place in the old one
- New look of the dashboard: the dark steel blue of the logo instead of neutral black, the strongest signals as one large chart
  that leads the page, and the counters as the steps of the pipeline. Bars of signals without a proven hit rate are hatched
- Decisions (buy, sell, hold) have a shape of their own in all tables, the confidence of a prediction has a bar,
  and the initials of companies without a logo are no longer colored
- News Feed: the companies stand before the headline, the impact is a bar, and headlines with a high impact are bolder
- Strategies show how well studies support them in three steps; the mood in the Statistics is a bar per mood, not a ring
- The Strategies tab groups its list by category. The groups open on their own for a search or a short list, and name
  how many strategies run or have signals
- The menus of all dropdowns are twice as high, and with a mouse show up to twelve options instead of three
- The bar of the Calendar with its views stays at the top while scrolling on wide screens
- The Calendar fills the window on wide screens and the page no longer scrolls, so that the mouse wheel always zooms the
  year and month. Only the list of a day, a long day, the list and an overfull week scroll, each in its own area. The year
  has six months in a row, the week one line for each event, and low windows start without the filters
- The list of the Calendar opens at the selected day, and the events of a day are in the order of their times
- The next events above the Calendar stay in one low row, which scrolls sideways if it has to
- The filters of the Calendar can be hidden on wide screens as well, which is remembered; active ones stay visible
- The month in the Calendar has the numbers of the weeks, which open the week
- Shift and the arrow keys move the selected day in the Calendar by a day or a week; week and year mark it
- Many strategies on one day share a line, so that they do not hide the other events
- New filters by strategy and recommendation, ready-made choices, and the active filters as buttons that remove them

### Changed (System Health)
- The share of analyzed articles only counts those worth an analysis. Reprints, articles of low quality and old ones are
  listed below it with their number, so they no longer look like a backlog

### Changed (trained models, calibration, tuning)
- A trained model replaces the heuristic only if its probabilities beat the shares of the directions before, not only its
  hits: expected return and confidence come from the probabilities. Samples of one day count as one piece of evidence
- The probabilities of a trained model are tempered by what models of earlier periods got wrong about later ones.
  The temperature and the results of the training are in a `.json` file next to the model
- A higher confidence is never calibrated to a lower one than a smaller confidence
- The ranges of `backtest.py tune` widen with the number of combinations, as those of the strategies do. Every test also
  names the result at double costs, the average gain and loss, and how good a confidence without knowledge would be.
  Earlier tests are marked as outdated
- Stop loss and take profit from the average true range grow with the square root of the horizon. The multiples in
  `config/simulation_params.json` are those for 5 sessions: a trade for one session gets less than half the distance, one
  for 20 sessions twice. One distance for all stopped long trades on noise. `scale_with_horizon` switches it off
- In the training, all articles on one company and day count as one sample, so the busiest days no longer decide what a
  model learns
- The hit rate that decides whether predictions may lead to a suggestion counts price moves, not predictions: all of
  one day for one security, horizon and direction are one. Thirty articles about one report no longer look like thirty
  results, so it takes longer until the 100 are reached that it needs
- In an ensemble, a prediction counts less the older it is, with the half-life of news (14 hours)
- The Sharpe ratio of a model is that of following all its calls of a period as long as the horizon. Counted one by one,
  fifty calls of a single good day looked like a steady gain
- A comparison of models names a winner only if the difference holds for all comparisons of the run together
- Backtest and model monitor tell how often the return was inside the range a prediction gave for nine of ten. The
  flat band, the position sizes and the stops follow from the same volatility, so a share well below 90% says they are
  too narrow

### Added (trade tab)
- New tab Trade with everything the system suggests for the next session: what to sell and buy with amount and number
  of shares, day trades from the one-day predictions with a stop, the signals of the strategies by stock, and the times
  at which they trade. The money is given out once, and sources that do no better than their yardstick get no amounts.
  The same goes for predictions, here and in the Portfolio tab, until 100 of them have ended and can be judged.
  The tabs and the Calendar name the earliest day for that
- It says how long a purchase is meant to last, and points out day trades and strategy signals for a stock that is to
  be sold, which get no amount
- Trades recorded since the cash balance was entered count against it in the tabs Trade and Portfolio, so the same money is not suggested twice, what was bought today is not suggested again, and
  day trades that are expected to bring less than they cost get no amount
- Money needed within a year is not spent on purchases from the news either. Purchases recorded as a day trade
  are marked in their note and listed until they are sold, with a warning once their session is over,
  also on the dashboard

### Added (buying at low prices)
- The crisis warning and a new card in the Portfolio tab show how far a market is below its high and which steps
  (5, 10, 20 and 30%) were reached, with what buying in steps brought in the past. The card names an amount for the
  own cash, draws the steps in a chart and compares eight markets. `scripts/evaluate_entry_rule.py` repeats the check

### Added (screenshots)
- `scripts/dev/render_screenshots.sh` renders the screenshots of the README from made-up data, in a temporary
  database. New ones show the tabs Portfolio, Calendar, Strategies and Graph

### Fixed (database connection)
- An unreachable database no longer blocks for over two minutes per connection, but for 10 seconds
- The test suite no longer hangs when a test redirects host names, nor writes its log messages to `system_logs`

### Fixed (statistics)
- The card with the index trends shows its content again instead of an error

### Changed (crisis warning)
- The warning on the dashboard is a single line with the level and its figures. A click on it opens the reasons,
  articles and steps for buying

### Fixed (logic errors)
- Purchases from more than ten years ago got the exchange rate and the price of the comparison fund of the first day
  loaded, so their costs and gains were wrong. The whole history is loaded now
- The replay of the past left out companies by their size of today. It now takes the size at the price of the simulated
  day: what has fallen below the limit since can be bought, what was too small then cannot
- Predictions: older articles are no longer skipped once the newest ones have their predictions
- Companies: a server error of Yahoo no longer counts as an unknown ticker, only three failures in a row switch the
  check off, BF.B and BF-B are one company, and tickers of up to 20 characters get prices and results
- A model without results counts like an average one in the ensemble. Recurring reports are no longer taken for
  reprints in a batch of many days. Correlations of companies that are no longer compared expire after a week
- Strategies: Juneteenth is a holiday from 2022 and Martin Luther King Day from 1998 only, a CCI setup is used once,
  and a half without trades no longer proves an edge. Results of earlier tests can change
- Dashboard: "Resimulate Open" keeps amount, currency and filters, the button Prediction opens that of the company
  shown, the calendar picks the top news per local day, and pasted trades refuse numbers such as 1.000
- Simulations: a prediction simulated for the first time after its horizon has ended is entered at the close its
  return counts from, with the volatility, volume, exchange rate and market regime of that time, not at today's price
- Crisis level: labor strikes and headlines about the end of a war no longer count as alarming
- Charts: with several charts side by side, an old click no longer selects another chart, opens a dialog or jumps to
  the graph. Scrolled back charts have no hidden gaps, a failed download can be tried again, and saved levels return
  after a database error. The volume fact includes the last day once the exchange has closed, and the line in the
  other charts only marks the same bar if both exchanges have the same local time
- News: a failed analysis no longer counts as neutral mood. Very long lists of authors and broken characters in an
  answer of the model no longer stop an article or the log. Amazon is found in the news under its short name
- Graph: roundups with many companies connect nobody, a shock takes the strongest path, an estimate disappears with
  the news it was made from, and a topic counts all articles it lists
- Databases: export and import of a time window include the older companies, articles and predictions that its
  records need
- Operation: `./run.sh test` fails if the tests did not run, a failed backup stops what follows, clearing the logs
  keeps a stop request, and a skipped RSS fetch is no error
- Backtest: rejected articles are not counted as open, and training ignores surprises scored later. "Always buying
  instead" compares the same predictions
- The calendar can go to a future date, and names of exported images have the local date
- Short trading days in New York, such as the day after Thanksgiving: predictions made after the early close count
  from the next session, and the calendar shows entries, exits and ends of predictions at 13:00
- Strategies: monthly rules rank at the last close of a month and trade at the next open, as live signals do. The
  Monday effect skips closed Mondays, the windows of expiry weeks and of "sell in May" have the days the strategy
  names, and earnings strategies are only offered for US companies. Earlier backtests are marked as outdated
- Trade tab and portfolio: day trades are matched in the order of the ledger and survive a split, an idea for a stock
  that already has a suggestion gets no money twice, and days are local ones
- News: regular releases with the same headline, such as those of the Fed, are no longer dropped as copies of the
  last one (new migration). Earnings results that arrive later now reach the impact score, and a result exactly as
  expected is no signal
- Calibration counts many articles on one price move as one observation, so it starts later, and ensemble
  predictions are calibrated as well. Slow rounds no longer shrink the correlation analysis
- API: the time of a prediction is when it was made, also for filters and the count of the last 24 hours. It was the
  time of the impact score
- Crisis level: "Truce ends in Yemen war" and strikes of armies on a weekday count again, strikes of teachers do not
- Graph and prediction details show a failed analysis as unknown mood, not as neutral
- Statistics: companies and funds with the same name are no longer added up, and a click opens the right one. A quick
  filter moves on when the page stays open over midnight, and the dialog of a stock finds results behind newer
  predictions
- Live Charts: the tools wrap on phones when several charts are open; the page was wider than the screen
- Predictions: once the horizon has ended, the table shows the final return and result, not the live ones
- Strategies: monthly and weekly rules no longer skip the period after a short month or a holiday; most trades of
  March were missing. Old comparisons are marked as outdated on both pages
- Training takes its samples from the whole period. With much news, the newest 1000 covered only a few days
- Number fields read a pasted 0,125 as 0.125. Quotes do not stay current for an extra hour when the clocks go back, and
  parallel downloads no longer break the price cache
- Company reports: revenue given under an old and a new name is no longer lost

### Changed (modern code)
- The API uses annotated parameters with the same interface, durations come from a clock that cannot jump, and ruff
  also checks for common mistakes (bugbear, comprehensions, FastAPI)
- Removed code that nothing called: the unused portfolio risk calculation, the process utilities and about 20 methods
  of agents and services

### Added (control script)
- `./run.sh full` stops the stack, rebuilds the images from scratch and starts it again, like `./run.sh rebuild`

### Added (desktop icon)
- `scripts/desktop/install.sh` puts an icon on the Linux desktop and in the start menu that opens the dashboard
  and starts, restarts or stops the stack

### Added (calendar)
- New tab Calendar with rate decisions of the Fed and the ECB, US inflation and jobs data, quarterly reports,
  exchange holidays, options expiries, ending predictions and the most important news of each day, as a month or a
  list. Filters by kind, company, region, text and own holdings. The dates of central banks and US data for 2027
  are in `config/economic_calendar.json`
- Ended predictions show how many were right, the filters how many events of each kind the month has, and a row
  above the month the next event of each kind. Own holdings are marked and come first. The filters can be reset,
  and the next 12 months exported as a file for other calendars

### Added (strategies)
- New tab Strategies with 112 known trading strategies, from opening range breakout to triple witching: what to do,
  entry, exit, risks, what studies say and the sources. Filters by style, category, evidence, difficulty and text
- Check signals shows which large US stocks each testable rule would trade at the next open; calendar effects name
  their next days, which are also in the Calendar. Strategies can be sorted by signals or by the result of our test
- Simulations > Strategies and news compares 54 of them with the trades from past news: news alone, strategy alone,
  and both together. Also as `scripts/backtest.py strategies`. Strategies that need minute prices, prices of options
  or dates of events are listed, but not tested. In the first test on their own, none beat the average after costs

### Changed (phones)
- The quick choices in Statistics have a row of their own, number fields no longer cut off their contents, and small
  links and the X of a date react to a tap next to them. The button to reset filters appears only when one is set

### Fixed (continuous pipeline)
- New predictions get their outcome and simulation also after the worker was stopped, paused, held up by a manual job or
  waited after errors: the worker looks back to its last run, and a day after a start, instead of 15 minutes
- The worker counts waiting articles with the same queries as the Control tab
- The log names the batch sizes only when they change, and the search for ended horizons only when it runs
- A phase is one line in the activity log instead of three, which leaves a third of the rows in the log table and
  more of the latest activity on the dashboard

### Changed (developer tools)
- `scripts/dev/where.py` remembers what it found in each file until the file changes, and answers in under a tenth of
  a second instead of more than one. `--fresh` reads everything again. A path for `--in` that does not exist is an
  error, and spaces in `--only def, mod` are accepted

### Fixed (pipeline lock)
- A job that started right after another one could be told that the other one was still running

### Fixed (numbers in the portfolio)
- The dialog for trades and the cash balance read 12,5 as 12.5; an English browser dropped the comma and 125 was
  saved. A number with two meanings such as 1.000 and a negative fee are refused; the fee was saved as 0
- The dialog shows what the numbers add up to before they are saved, and a double click no longer saves twice
- A comma typed or pasted into any other number field is the decimal point, too

### Changed (filters)
- Predictions remembers its filters except for the companies, which can be the own holdings, and shows the chosen minimum confidence. Both tabs have
  a button that resets all filters; it is active only while one is set
- A limit outside of 1 to 500 is rejected when simulations are created; it was replaced by 50 without a word.
  Numbers outside of their limits get a red border
- The hours entered in Statistics disappear with another choice and can be entered again. Its quick choices no
  longer cover the next field on narrow screens

### Changed (speed)
- The database driver runs as compiled code (`psycopg[binary]`) instead of plain Python, which made reading rows
  the slowest part of several pages. The image has to be rebuilt once
- The relationship graph, the ended and ending predictions of the calendar, and the comparison of strategies
  need a fraction of the time. Their results are the same
- Tabs that only need to know which securities are held no longer combine all predictions for it. That happened
  several times whenever the Calendar or the dashboard was refreshed
- The news feed reads its articles with 3 queries instead of 103
- Predictions and Simulations show 50 rows per page instead of the newest 200, so the browser has less to do with every
  change. The older ones, which only filters could reach, are on the following pages
- Opening the dashboard no longer makes six requests for saved charts while the tab Live Charts is closed
- The HTTPS proxy compresses scripts and styles, so the first visit over the network loads far less
- A page that opens on another tab no longer asks for the cards of the dashboard: 18 requests instead of 42 when
  Statistics is reloaded. The first tick of a tab loads it
- The status of the pipeline in the top bar is sent only when it changed, not every five seconds, and the index levels
  there no longer wait for Yahoo
- The worker finds articles without an impact score with two subqueries instead of grouping the whole history, asks for
  the pause through an index, and searches for impacts without predictions once instead of twice when none wait

### Changed (date fields)
- All date ranges work the same: the week starts on Monday, a single day can be picked, days after today are
  locked, and an empty field shows the last and the current month. Except in the settings, an X empties the field
- Dates can be typed as 2026-12-24, 24.12.2026, 24.12.26 or 24.12.; 05.11.2026 was read as the 11th of May.
  Anything else brings back the date from before. A typed date also counts when the field is left with the
  mouse; it was shown, but the old one still applied
- The calendars in Predictions and Simulations offer today, 7, 30 and 90 days, 1 year and everything at one click.
  The choice is remembered and moves along with the days
- A click anywhere in a date of the portfolio opens its calendar, which ends today

### Changed (look of the dashboard)
- The dashboard takes its look from the ANPS logo: black and gunmetal with its cyan, the wide typeface
  Archivo (served locally), square edges and a slanted edge on the open page in the navigation.
  The header shows the lettering of the logo, key figures form one band instead of a row of boxes,
  and card titles do without icons
- The prediction dialog shows its figures like the tabs and the probabilities as one bar. In the News Feed
  only a clear mood and a strong impact are colored. Strongest Signals and News Mood have a bar per company
- The exit strategy in the prediction dialog is a price scale from stop loss to take profit that shows the
  entry and the current price, also for falling predictions. Costs, risks and position are plain lists
- Statistics lists an entity as positive or negative only if its average says so; the other ones were at the
  end of both lists. Companies without a logo have the same color everywhere, and no
  digits in their initials in the indices
- On phones, filters stand two in a row, and the tables of predictions, simulations, entities, holdings and
  trades show each row in two lines instead of running off the screen
- Event types have the same names in the news, the statistics and the backtest

### Changed (documentation)
- The docs now say how the two names relate: ANPS (AI News Prediction System) is the main
  program with the algorithms, TradeMeUp its edition for stocks. `docs/STRUCTURE.md` lists
  which folders belong to which

### Changed (code structure)
- The tabs Control, Dashboard, Databases, Portfolio, Predictions, Settings and Simulations and the
  prediction dialog are packages now, with separate modules for layout, data and callbacks; the
  data and callbacks of Statistics are split by topic.
  Import from the new modules: names with a leading underscore are not re-exported
- `src/simulations/transaction_costs.py` holds the cost model and `src/agents/entity_catalog.py`
  the tickers, sectors and themes, both taken out of larger modules
- Logic that existed twice has one place: recommended investment, commission, exit levels,
  prediction interval, missing analyses, entity filters and the color of gains
- `scripts/run_mvp_pipeline.py`, the trading simulation and the News Feed are split into smaller
  functions. Colors of decisions and risk, the sentiment limit and the sessions per horizon are defined once

### Fixed (calculations)
- Portfolio: prices in pence were imported from CSV files as pounds. Record filled the trade form with nothing for
  numbers from 1,000, and with slightly more shares than are held. Cheap coins got a purchase price of zero from a
  pasted list. A split that was entered is no longer blamed on another one, and currencies without an exchange rate
  are named instead of silently missing from the totals
- The replay bought one whole share less than it had decided, or none
- Simulated trades took prices in yen, pence or euros for dollars, in the costs, the traded volume and the limits for
  cheap stocks. Stored simulations are right once they are calculated again
- The backtest counted news of a weekend as up to four trades, and kept the running price of European and Asian
  shares as a close. Load the prices again with `prices --refresh`
- A company that always beats the estimate by the same amount no longer counts as a surprise
- Ensembles of opposite predictions claimed the confidence of each of them. The comparison of two models could name
  the worse one as winner. The confidence of a trained model left out small moves in the right direction
- Prediction dialog: the exit strategy starts at the price it was calculated from, the range leaves out the time before
  the entry, prices have the currency of the exchange, and unknown figures are a dash instead of zero
- A new relation in the graph stays new when a second article confirms it
- The money to invest pays the fees of the suggested purchases as well, and sales for money needed soon bring in
  enough after their fees
- A rise and a fall that are equally likely are no direction, in all tabs, the scoring and the API alike
- The backtest loads enough history of the benchmark for its trend. Simulations compare the average result with the
  expectation of the same trades. A capital of 0 is no longer 100,000 in the prediction dialog
- A pasted number with a space as thousands separator is pointed out, as it can be read in two ways
- A model is compared with its results before the recent days, which the baseline included, and per horizon. Model
  weights compare the same horizons, and one lucky hit no longer gives a new model the largest weight
- News Mood counts articles without a score as unknown, not as neutral
- No sale is suggested that brings in less than its fee
- The portfolio points out trades whose price looks like pence stored as pounds, as older CSV imports did
- The suggestions of the portfolio are stopped when the predictions do no better than buying the same securities
  without any news, not only when they are no better than a coin toss. A lead that can be luck is named as such.
  Hit rates in the Predictions tab turn green by the same measure
- `backtest import` no longer fails with an IntegrityError if an article is already stored under another id, such as
  after a fetch. Such articles are kept and counted as `known_under_another_id`. It reads one snapshot, so a running
  pipeline cannot disturb it, and copies any number of articles
- Hong Kong and Shanghai are closed on the lunar holidays of 2027, such as New Year from 5 February. The clock and the
  calendar showed them as open. The yearly lists are in `config/exchange_holidays.json`
- Simulating a running trade again keeps its entry price and date. It took those of today, while its result counts
  from the prediction
- Portfolio: after a split such as 1:3 all shares can be sold, and importing the same file twice no longer applies
  the split twice. Dividends are not mistaken for a missing split. If only whole shares can be bought, the strongest
  signal gets one before a weaker one, and a sale in a crisis grows only by the money that is missing
- Statistics rate a company by what an article means for it, not by the mood of the whole article: a loser among
  winners was listed as positive
- Hit rate and average result of the Predictions tab and the graph leave out ensembles, which repeat other predictions
- The prediction dialog shows the costs of the suggested investment, like the table of simulations
- Top Performers counts trading sessions: predictions of one day were gone at the weekend. The accuracy line of 7 days
  knows the days before the first one it shows
- The graph of the last 24 hours knows the news of the day before when it says that a company has none, and several
  links with the same company count once for a hidden candidate
- The backtest measures the market over the same days as the position, also around holidays of only one exchange, and
  takes articles in the order they became known. Run a backtest again before comparing it with older results
- Training leaves out articles from before the first known price; they got the return of a later time
- `./run.sh resimulate` backs up the database and calculates the simulations again whose horizon still runs
- The button in Simulations calculates only those again whose horizon still runs, and leaves finished ones alone
- A sell is green when the price fell, in the simulations, the prediction dialog and the best results
- The 7-day average of the news volume ends yesterday: the unfinished day pulled it down
- The prediction dialog shows the volatility used, and says when it was assumed for lack of prices. The log warns too
- Backtest results from an earlier version of the calculation are marked as outdated, and one click repeats one or all

### Fixed (missing simulations, cache)
- The worker makes up for simulations that failed, for example while no prices were available. It only
  looked at the 50 newest predictions, so older ones of the same week stayed without a simulation
- The dashboard tries Redis again after a minute if it was unreachable. It went on without a cache,
  and therefore slower, until the next restart

### Fixed (databases tab, log files)
- Pages of news, predictions and simulations show every record once. Records of one batch have the same
  time, and the order among them changed from page to page
- If the database cannot be read, the tables say so instead of "No predictions found", and a failed
  deletion is in the server log
- `logs/pipeline_activity.log` and `logs/dashboard.log` no longer grow without limit: at 10 MB a file is
  set aside as `.1`, which replaces the one before
- "Clear Entire Database" says what it keeps: the portfolio, chart drawings and backtest results

### Fixed (fact checks, monitoring, averages)
- Facts are only checked in articles up to MAX_NEWS_AGE_DAYS old, like all other model calls. The worker
  went on to ever older articles, and paid for results that nothing uses
- The warning about a model getting worse needs 30 recent predictions and a change beyond chance; five were enough
- The accuracy on the dashboard and the average return in the statistics leave out combined predictions, which
  counted the same call twice
- First and last article of a topic in the relationship graph no longer depend on the order of the database

### Fixed (comparison of models)
- The comparison of two models names a winner only if they differ over separate periods of the same horizon.
  It counted every prediction on its own, although those of one day share the market, so that equal models
  got a winner most of the time

### Fixed (verdicts of the backtest)
- The 95% range of the backtest allows for overlapping returns. Predictions over 5 or 20 sessions made on
  neighbouring days share most of their prices, but counted as independent, so that pure luck often looked
  like an edge. Over 20 sessions, a verdict now needs 80 days. Earlier verdicts and tuned parameters for 5
  and 20 sessions should be checked again

### Fixed (costs of simulated trades)
- The commission counts twice, as a position is opened and closed. With the position of 250 USD that the
  simulation assumes, costs were 0.4% too low. Stored simulations keep their costs until they are run again

### Fixed (holdings without a price)
- A holding whose price cannot be loaded counts with its cost when the limits are checked. It counted as
  nothing, so all other holdings looked too large, and sales were suggested for them
- The share of right predictions is green or red compared with chance, which is lower for undecided ones
- Hong Kong closes at noon on 24 and 31 December

### Fixed (hit rate of the signals)
- The hit rate that stops suggestions counts only predictions of a rise or fall. Undecided ones are right in
  about a third of the cases by chance, so many of them blocked purchases although the signals worked

### Fixed (suggested sales)
- The portfolio no longer suggests sales that are not worth their fee. What is slightly above the limit is
  kept, and on bad news at least the smallest sensible order is sold. The replay of the past already did so
- Bad news are no reason to sell while the predictions are no better than chance, as in the emergency mode

### Fixed (waiting articles)
- Predictions use the age of the article, the prices and the market regime at the time they are made. They
  used those from when the article was scored, so an article that waited in a backlog counted as fresh

### Fixed (quotes without a price, model failures)
- An answer of Yahoo without a price no longer counts as a price of zero. It replaced the last good quote,
  and recalculating a simulation at that moment emptied the stored trade
- A model that does not exist, or an Ollama address that redirects, counts as a failure of the provider.
  Articles stay open instead of getting a made-up analysis or credibility

### Fixed (age of articles, relationships)
- Articles of Atom feeds that only state when an entry was updated counted as published at the time of
  the download. Old reports looked brand new and had their full effect on the predictions
- Articles dated in the future count as published now, not as the newest ones until that day
- If the prices of a company cannot be loaded, its known correlations stay for up to seven days

### Fixed (export and model comparison)
- One number that is not finite no longer prevents the export of the database; it is exported as empty
- The model comparison and the performance reports start with the model in use. They took any five models
  in no fixed order, so that the current one could be missing
- A replacement that other tables do not allow says so

### Fixed (numbers in imported trades)
- 1.000 shares of a German CSV file or pasted list were stored as one share, and a price of 1.250 as 1.25.
  The other numbers of the file now show what the separator means; if they do not, the import names the
  line instead of guessing, and the preview of a pasted list asks to check the position

### Fixed (gaps in the price data)
- A day without a closing price no longer turns the return of a prediction into "not a number", which was
  stored as a wrong prediction. The last known close is used; a return that stays unknown is not stored
- One simulation that the database refuses no longer fails the whole batch
- A single day without prices no longer replaces the volatility-based stop loss with the simpler one

### Fixed (market regime)
- A failed download no longer counts as a calm market. The placeholder stored in that case replaced the
  measured regime in impact scores, prediction features, simulations and the dashboard. They now use the
  last measured one, for up to seven days. Without the VIX, no regime is made up either

### Fixed (unknown values)
- Index cards in Statistics say "No data" if the prices cannot be loaded. They showed +0.00%, and an
  unchanged index as a loss
- The prediction dialog shows neutral sentiment in gray, like the News Feed, not in red
- `GET /entities` sorts by id, so that `limit` always returns the same entities

### Fixed (simulation settings)
- `risk_weights` and the slippage for stressed markets in `config/simulation_params.json` take effect.
  The code used its own values. With the shipped settings all results stay the same
- The file says which of its limits and presets are not implemented yet

### Security (start script)
- `scripts/runtime/start_pipeline_optimized.sh` no longer prints `DATABASE_URL`, which contains the password

### Fixed (scripts)
- "Full Pipeline" and "Continuous Mode" in `scripts/runtime/run_pipeline.sh` and `.bat` run all agents.
  They stopped after the entity mapping, so they never made a prediction
- "Regime Detection Agent" in the same menu starts again; it failed for lack of a database session
- `scripts/backfills/run_backfill_all.py` ends with an error if a phase fails. It reported success. It now
  runs the phases of `scripts/backfill_all_agents.py` and also updates the market regime
- Two check scripts named commands and files that do not exist

### Fixed (risk colors)
- Top Performers on the dashboard colors the risk like all other tabs: yellow above 0.4, red above 0.7.
  It used 0.3 and 0.6. A missing risk score is gray, not red there or green in the Simulations tab

### Added (research)
- `scripts/evaluate_price_signals.py` checks on ten years of prices whether stocks that are
  cheap compared with their own past do better later, and lists them with `--cheap 20`.
  So far they do not, so the predictions are unchanged
- `--fundamentals` adds value, profitability and profit growth from the reports at SEC EDGAR,
  each counted from the day after its filing. They do not prove useful either
- `--universe 2500` repeats the test with the stocks that were traded most at each time, not
  with today's large companies. Prices are kept in `logs/prices/` for three days

### Added (key figures)
- News Feed, Predictions and Simulations start with a row of key figures. Those of Predictions and
  Simulations follow the filters and count everything that matches, not only the 200 rows of the table:
  share of right calls, average result of following them, confidence and risk. A sell earns what the price
  lost, and results of fewer than 30 calls are gray
- News Feed: articles of the day compared with the day before, waiting and failed ones, mood, strong
  impact and the most frequent event. Each article shows the logos of its companies
- Portfolio: largest position and how spread out the holdings are, best and weakest of the last session
  and by gain
- Dashboard: two more cards, "Simulated Trades" with the results by horizon and "Connections" with the
  findings of the Graph tab
- Graph: number of companies, average mood, and the best and worst mood, while nothing is selected
- Live Charts: the header names the volume compared with the average, and the latest prediction
- Statistics: share of the predictions with a gain beside the average return
- Predictions: "Track record" shows for the predictions that ended in the last 90 days whether a higher
  confidence was right more often, which companies are predicted best and worst, and what buying
  everything would have earned
- News Feed and Simulations: underlined numbers of the key figures filter the list below
- News Feed: filter by company; the search waits until you stop typing, and the list says when it shows only the
  newest 100 articles
- Portfolio: "News about your holdings" lists the articles of the last 7 days, with the company and its mood
- Live Charts: a button in the header of each chart opens the latest news and predictions of the company
- Agent Control: the phases of the backfill show how many articles wait for them
- Simulations: limits, costs, tax and stop loss of the portfolio simulation are folded away, so the
  results are further up. Impact Scoring in the backfill no longer counts articles without a company
- System Health: how many articles of the last 24 hours got through each step

### Fixed (system health)
- "Agent Pipeline Status" showed every agent as operational, whatever happened. It now shows the time of the
  latest stored result, and says so for agents that store none

### Added (dashboard)
- Four cards sum up the other tabs, each with a link to its tab: value, gains and largest moves of
  your portfolio; the strongest signals of the predictions; mood, companies and topics of the news;
  and the latest result of each pipeline step with the errors and warnings of the last 24 hours
- Companies in these cards open their latest prediction or their live chart, and the counters at the top
  open their tab. The signals show how often past predictions were right, and the latest error is named
- Cards that seldom change are refreshed every 30 seconds instead of every five: about 40% fewer requests
- The portfolio card also shows the three latest articles about your holdings
- The sidebar and all other tabs can be reached with the Tab key and opened with Enter or Space, and the focused button has a visible frame
- Pipeline Health names the steps that articles are waiting for
- "Hide cards" leaves out cards you do not need, and their neighbours take the place. The choice stays in this browser. Hidden cards are not loaded, so the figures of a hidden portfolio card never leave the server
- Recent News shows the sentiment and the companies of each article, and the weekday if it is not from today
- "Coming Up" lists how many predictions end on the next days, and the next holidays and short days of
  the exchanges. The agent activity moved next to the server logs
- Long company names no longer cover the numbers of Top Performers, and the accuracy chart fills its card
- A failed query says "Could not be loaded" and is logged. The dashboard said that the database may be empty,
  or that there are no finished predictions
- Top Performers shows a longer period, and says so, when the chosen one has no results

### Added (emergency mode)
- The dashboard warns when clearly negative news on wars and crises pile up compared with usual days,
  or the markets fall sharply. The levels are Calm, Tense, Alert and Emergency; Emergency takes both.
  It uses analyses that exist already, so it costs no tokens
- Portfolio: "Emergency mode" (Automatic, On, Off) lists what to sell in a crisis, each with a reason:
  positions above your limit, bad news about the company, or money you need within a year. Purchases
  are paused meanwhile. It never suggests to sell everything: after 38 shocks since 1990 the S&P 500
  was higher 20 sessions later in 74% of the cases (`scripts/evaluate_crisis_rule.py`)
- "Why this level" shows each measured figure next to its limits, how news and markets add up and what
  is missing for an emergency. "Articles behind it" lists the counted articles, up to 50, with time,
  sentiment and the words that made them count; "Negative, but not counted" lists the others and why
- Streaming wars, labor strikes or "pre-pandemic" no longer count as a danger for the markets. Attacks
  described without the word war, closed sea routes, failing banks and market crashes now do
- "Why" at each sale and each suggestion of the Portfolio tab shows the rule, its figures, the news
  signal and the articles behind the predictions. On phones it has a line of its own below the figures

### Added (portfolio simulation)
- Simulations: "Portfolio Simulation" replays the past with your holdings and cash, or with an
  amount of money only. It follows the suggestions of the Portfolio tab, using the predictions
  stored at the time and real opening prices, and compares the result with not trading at all
  and with the MSCI World
- It can also start with what you held back then according to your trades, lists the gain by
  security, and tells skill from luck: the same signals dealt to random securities, up to 40 times
- "Other settings" shows what deciding less often, only buying, a stop loss or a smaller limit
  would have changed. The simulated trades can be saved as CSV
- Portfolio Settings: "Use my portfolio" calculates the amounts of the single simulations with
  the current value of your holdings and cash instead of an entered capital
- Trading Simulations: the costs belong to the amount under "Invest", no longer to an assumed
  position of 250 USD, for which the least commission made every trade look expensive
- The card shows how many prices are loaded, and keeps them for an hour, so that other settings
  are tried without waiting
- Settings: total amount, additional cash, monthly payments, currency, period, how often to decide, only buying,
  limits per stock and sector, risk per stock, fee, spread, tax on gains, stop loss, take profit
  and whole shares. The results stay in the browser and are not stored

### Added (portfolio)
- New tab "Portfolio" for the securities you own. Enter purchases and sales with
  date, broker, fee and currency; two of quantity, price and amount are enough, and
  fractions of a share are allowed. Symbols can be entered as ISIN
- Holdings, cost, open and realized gain (first in, first out per broker), value
  over time, and the allocation by broker, sector and currency. Filters for broker,
  sector and name; the same security at several brokers can be combined
- Suggestions from the predictions of the last 14 days: what to buy more of, reduce
  or add, with amounts for the money to invest. Limits per stock and sector apply,
  and the achieved hit rate is shown next to them
- Suggestions name the number of shares, the price and what the amount usually moves in a
  month. Stocks with wild prices get smaller amounts (risk per stock), orders are large
  enough for their fees, and can be limited to whole shares. Without an entered amount,
  the recorded cash is invested
- The details of a prediction say what it means for your portfolio: what you hold, and
  for how much to buy or sell, or why not. The exported image leaves this out. The
  investment of the simulation there is now labeled as simulated
- "Record" opens the trade form with the numbers of a suggestion, securities to watch say
  why no amount is suggested, and the limits count all cash, not only the money to invest
- The suggestions say how many securities got new predictions in the last 7 days, and warn
  when it is too few to ever judge the signals, e.g. because the worker is not running
- Predictions: "My securities" shows only the predictions for what you hold
- Dividends and stock splits. A split that seems to be missing is pointed out
- Import and export of trades as CSV, with English or German headers, numbers and
  dates. Trades that are already stored are skipped
- Cash balances per broker
- Predictions and simulations: a price that has not moved is a gray 0.00% and no longer
  a wrong call, "hold" shows no amount to invest, and numbers are aligned to the right
- Databases: predictions and simulations show name and logo, and titles use the free width
- Dashboard: the agent activity shows time and message instead of raw log lines
- System health: lines of dashes are left out of the logs
- Statistics: the axis of the entity sentiment no longer shows numbers like -4.44e-17, and an
  average return of fewer than 30 predictions is marked as too few to judge
- News feed: a strong impact is no longer green, which looked like good news
- Statistics: "Revenue" is now called "Average return", which is what it shows
- Company logos in the portfolio, predictions, simulations, top performers and top entities, for about 180 large companies. Others
  show their initials, or your own image from `config/logos/` (e.g. `MSFT.svg`, not
  tracked by Git; rebuild the Docker image after adding one). Nothing is loaded from
  the internet to show them
- The value over time can be limited to one month, three months or a year
- On small screens the tables leave out less important columns, headlines are shown in
  full, and the row of tabs scrolls to the active one
- Predictions: the column "24h" is gone, it never showed a value
- Settings: where the values come from `.env` (Docker), "Save" shows the lines to put there. It said
  "Settings saved!" but changed nothing. The tab shows saved values again when it is opened, and a model
  that is not in the list stays selected
- Graph: the legend explains the color of topics and the red arrows
- Phones: the top bar takes one row less. Tablets: it fits the screen; the page was wider than it
- The pipeline state in the top bar follows in every tab, and shows "Starting" and "Stopping". It only
  changed while Agent Control was open
- An empty database: the tabs say how to fill it instead of blaming the filters or naming agents to run
- `scripts/dev/test_with_database.sh` runs the tests with a temporary PostgreSQL, so that none is skipped
- "Fetch RSS", "Start Auto" and "Stop Auto" say what happens, also when it fails; "Fetch RSS" reports
  the number of new articles
- Agent Control: "Run Selected Agent" works. Status, log and the list of runs show what really happens;
  the log stayed empty and the status stayed on "RUNNING". A second run is refused while one is running.
  The log follows the newest line. Runs no longer open a terminal window on Linux and macOS, their output is in the tab. The switch
  "Use OpenAI", which did nothing, is gone; the provider is chosen in the settings
- Calculating or deleting a simulation reports the result and loads the table again; failures were silent
- Deleting a simulation, all server logs or the import history asks first. One click next to
  "Refresh" used to be enough
- Labels of filters and forms belong to their field: a click on them selects it, and screen readers name it
- Server logs can show errors and warnings together, and similar messages in a row appear once with
  their number, with technical details folded. Articles without a company and a run without new articles are no longer warnings
- Server logs are readable on phones, where the message had no room
- Buttons are large enough to hit on phones, and placeholders and "No Impact" have more contrast
- Statistics: the predictions of a stock say whether they were right. They said "Unknown"
  and "No reasoning available" for every prediction
- The search in the news feed and the entity table takes % and _ literally
- Prediction details start with the prediction itself and fit on phones. A "hold" recommends no
  investment, a price that has not moved is not "wrong", missing prices are no longer $0.0000,
  and the limits that a simulation violates are named
- Statistics: an entity in several lists could not be opened from each of them
- Agents have the same number in Testing, Agent control and System health
- Predictions and simulations no longer show parts of the SQL error when loading fails
- Holdings can be sorted by value, gain, last session or name
- The holdings table shows the change since the last close and the share as a bar, and
  numbers are aligned to the right
- Holdings listed outside the US find their news by company name, e.g. SAP for SAP.DE
- Lists of positions copied from a broker can be pasted, as quantity and purchase price
  or as gain in percent and current value, and are checked before they are saved
- Trades, amounts, brokers and cash stay in the local database; only symbols, ISINs and
  currency pairs are sent to Yahoo for prices. CSV files are ignored by Git
- The value over time is compared with the same money in an MSCI World fund, and gains
  and dividends are listed by year
- Trades far from the market price of their day are pointed out. No amounts for
  purchases are shown if the hit rate is not better than chance
- `scripts/evaluate_portfolio_signals.py` checks whether past buy and reduce signals
  were worth following
- New migrations `portfolio`, `portfolio_events` and `portfolio_cash`
- Live quotes carry currency, sector and type, and several are loaded in parallel

### Added (relationship graph)
- New tab "Graph": companies, sectors, topics and articles as a 3D network. Connections
  come from shared articles, relations stated by the news, price correlation and sectors.
  Old news fade, a ring shows the predicted direction, and a timeline replays the period
- Filters for period, event, sector, kind and strength of a connection, and for the
  surroundings of one company. A click shows news, connections and the evidence
- Findings: companies without news that are closely connected with affected ones, prices
  moving against the news, pairs that no longer move together, new connections, and the
  companies that connect the most others
- The closest chain of connections between two companies, a flat 2D view, and filters that
  are kept for the next visit
- The graph refreshes every two minutes while it is open, without moving the nodes, and can
  be saved as an image. Charts and prediction details have a button that opens it
- `scripts/backfill_relations.py` finds relations and topics in older articles. It only
  counts them by default; `--preview 3` shows examples and `--apply` stores the result
- "What if" estimates whom good or bad news for a company would reach
- The content analysis also extracts relations between companies, with direction, effect
  and evidence, and the topics of an article, in the same model call. Applies to newly
  analyzed articles
- Correlations are calculated for the 100 most mentioned companies instead of 20, and
  also for the last 20 sessions
- New migration `news_relations`; both new tables are part of the database export
- The graph is only drawn while something moves or the pointer is over it, so an open tab
  no longer keeps the processor and graphics card busy. Connections are only curved where two
  nodes share several, and links of the same color are drawn together, which makes the
  graph several times faster with all layers on. A refresh redraws only the names that changed
- The rankings on the Statistics tab load more entities when scrolled to their end, which did
  nothing before. They start with 20 instead of 50 rows built from fewer components, so the
  tab opens faster
- The details of a prediction open at once with the saved figures. Live prices replace them
  a moment later instead of keeping the dialog empty for about two seconds

### Added (top bar)
- The top bar shows date, weekday and time, and the local time and status of the
  exchanges in New York, London, Frankfurt and Tokyo
- A click lists eight exchanges with their hours, whether they are open, closed, in
  pre-market, after-hours or lunch break, and when they open or close next. Public
  holidays and shortened days are considered. Lunar holidays in Hong Kong and
  Shanghai are noticed 45 minutes after the opening, when their index does not move
- The list also shows the leading index of each exchange with its change, how much of
  the session is over, the next opening or closing, and upcoming holidays. Closed
  exchanges cause no requests for quotes. A click on an index opens its live chart
- "Live" turns into "Offline" when the dashboard server stops answering

### Fixed (times)
- News, predictions, simulations and logs show the time of the system. They showed UTC,
  one or two hours behind in Germany. The date filters of predictions and simulations
  follow the local day, and the containers use the time zone of the host
- Accuracy per day, news volume, the date range of the statistics, and the ranges for
  exporting and deleting data follow the local day as well

### Changed (speed of the dashboard)
- Opening a tab asks the server only for the data of that tab. Before, a dozen
  callbacks of the other tabs ran first, and the opened tab waited for them
- The tables of Statistics and Databases are removed while their tab is hidden, as
  those of the other tabs already were. They slowed down every later tab change
- Portfolio and index trends appear at once with quotes of up to 10 minutes ago and
  daily prices of up to an hour ago, which are renewed in the background. Before, they
  waited for Yahoo every minute
- Index trends load their prices in parallel
- The page loads with 12 requests for data instead of 34. Charts, filters and dialogs of
  hidden tabs start when they are needed, and links such as `#charts` open without
  asking the server
- The browser keeps scripts and styles until they change
- Server logs are sent only when there are new entries, and the 500 lines of the
  fullscreen view only while it is open
- Opening the dashboard loads the prices of the portfolio in the background, at most
  every ten minutes, so that its tab does not wait for Yahoo after a restart

### Changed (token use)
- Content analysis and entity extraction share one model call per article. Entity
  mapping asks the model itself only for failed analyses and for articles analyzed
  before this change
- Claude reads the repeated instructions of a batch from its prompt cache. The
  first call of a batch runs alone, so that the others find the cache filled
- Analyses list at most 6 facts and 2-3 sentences of summary. Mentions of an entity
  are counted in the article instead of being asked from the model
- The cached instructions are kept for an hour, because the default of five minutes
  ends before the next iteration
- Articles below 80 words, such as most feed teasers, serve as their own longer
  summary. Replies are requested without indentation, and fact verification explains
  only claims that it could not verify
- Cloud providers get 8 requests at once instead of 4 (`LLM_CONCURRENCY`), and a
  Claude request ends after 2 minutes instead of 10
- If the first 3 requests of a batch fail at the provider, the rest waits for the next
  iteration instead of running into the same timeouts
- Articles are verified later if the provider fails. They were stored as verified
  with a default credibility before
- `ENABLE_EMBEDDINGS=false` skips the embeddings, which nothing in the application
  reads yet
- The activity log names the tokens of every iteration
- The token log counts prompts including cached tokens and names the cached part

### Fixed (predictions and results)
- No prediction was ever scored at the end of its horizon, and no model could be
  trained: with pandas 3, the price histories of Yahoo Finance could not be
  matched with the time of a prediction. Accuracy, calibration, model weights and
  training labels work again. The maintenance after the next start catches up
- Expected return, interval and direction probabilities follow the volatility of
  the ticker. Before, a bond fund and a chip maker were both assumed to move 1.8% a
  day. For 26 stocks and ETFs over two years, the share of 5-day returns inside the
  90% interval was between 45% and 100% per ticker, and is now between 85% and 93%
- Ensembles average the probabilities of their inputs and widen their interval
  when these disagree. Before, a single 45% call became a 100% one
- Every company in an article gets its own sentiment. Before, both sides of a
  lawsuit were predicted to rise or fall together. New migration
  `entity_sentiment`; articles that are already mapped keep the shared sentiment
- Sectors no longer get predictions. Their codes were taken for tickers: TECH was
  scored with the price of Bio-Techne, most others could never be scored
- Funds for bonds, currencies, commodities and volatility no longer get
  predictions. The sentiment of an article describes its effect on share prices
  (`NON_EQUITY_FUNDS` in `src/services/entity_queries.py`)
- Articles are linked to funds by whole words. "Goldman" counted as gold and
  "Chipotle" as chips
- New predictions are calibrated before they are simulated. Calibration weighs
  the achieved accuracy by the number of scored predictions

### Changed (how predictions are made and scored)
- The impact of an article now says how much it matters to the company: the article's
  weight times how directly it concerns the company. Before, a company named in passing
  scored like the one the article was about
- The age of an article no longer lowers its impact. It weakens the predicted move
  instead, and articles older than 48 hours get no new prediction
  (`MAX_PREDICTION_NEWS_AGE_HOURS`). A backlog in the pipeline used to push every
  score below the threshold for predictions
- The confidence of a prediction is the chance that its direction turns out right.
  Clear signals now reach the 0.55 a simulation needs; before, almost none did
- "Flat" follows the volatility of the stock and the horizon instead of a fixed 1%.
  Predictions made before keep the 1% they were made with
- Simulations trade 5 and 20 day predictions only on earnings and guidance; other news
  moves a price for a session or two (`config/simulation_params.json`)
- The sector of a company comes from its quote. It was missing for nearly all of them,
  so every company scored with the same sector sensitivity
- The performance monitor reports the Brier score, and the Sharpe ratio is annualised
  per horizon. Models trained earlier have to be trained again: the age of the article
  is a new feature
- The sources behind these changes are in `docs/research/news-prediction-best-practice-2026.md`

### Fixed (calculations)
- The market trend was always "sideways": too few days were loaded for the 200-day average
- A prediction counted as wrong while its horizon ran and as correct at the end, for the
  same move; the prediction popup could also take its entry price from the next session
- The recommended investment deducted the risk twice
- The average return counted a correct short call as a loss
- A failed price download replaced a stored simulation with an empty "hold"
- The sentiment bar of a company showed counts as percentages, and totals in the company
  and stock dialogs were the size of the list, not of the data
- Small negative amounts lost their sign, and a value of exactly zero showed as "N/A"
- A ticker suggestion that failed once blocked the company for the rest of the run
- Exporting a time span wrote all stored prices, and deleting the last row of a page
  showed an empty table

### Changed (model training)
- 1, 5 and 20 days get a model each. Older model files are no longer used
- New features: volatility and the momentum over 5 and 20 sessions
- The evaluation excludes samples that overlap the test period, and a model has to
  beat the most frequent direction by more than chance. The saved model is then
  trained on all samples

### Fixed (server logs)
- Requests of the dashboard to its own server are no longer stored as log entries.
  They buried the messages of the agents and filled the database

### Changed (dashboard and statistics charts)
- The accuracy chart shows the accuracy over the last 7 days and sizes each day by
  its number of predictions. Before, a day with one prediction looked like any other
- Entity sentiment shows the entities with the most articles around a zero line, not
  only the 15 highest averages, which hid negative ones
- News volume includes days without articles and a 7-day average, and uses hours for
  periods up to 48 hours
- Event types are ranked with readable names, and all bars carry their value
- The lists of positive and negative entities weigh the average by the number of
  articles, so a single strong article no longer leads them
- A failed query says so and is logged, instead of asking to run the pipeline or
  showing parts of the SQL error

### Changed (live charts)
- The toolbar sets timeframe, chart type and indicators of the active chart with one
  click. New: Bollinger bands, VWAP, RSI, a 200-bar average, predictions as markers
  on the bars, and a comparison of all open symbols in percent
- Price, levels and the values under the crosshair have their own rows and no longer
  cover the candles. The time axis is labeled, and rising candles are hollow
- The price axis follows the visible bars. Double-click returns to the timeframe, keys
  1 to 8 select it, F toggles fullscreen, and fullscreen keeps the toolbar
- The split views work. Panning no longer redraws the chart on the server
- A click on a prediction marker opens its details, Shift+click adds a level at that
  price, and the price at the cursor is shown on the axis
- The refresh button downloads current prices instead of redrawing cached ones
- "New" opens the symbol search right away, and a chart can only be added with a symbol
- The number of dates below a chart follows its width instead of overlapping
- Brackets and breaks belong to a symbol and show in all its timeframes. Stored lines
  are unchanged; those drawn in different timeframes now appear together
- 2Y and 5Y use weekly candles, averages and RSI there count weeks
- The Buy and Sell buttons without a function are gone
- The modules and scripts of the previous live charts are removed
- New indicators: EMA 9 and 21, MACD, a logarithmic price axis, and quarterly reports
  with the reported and expected earnings per share
- Measuring (key M) shows change, percent and number of bars between two points
- Pointing at a bar marks the same one in the other charts of a split view
- Price, change and price line follow the quote, which is at most 90 seconds old.
  Before, they stood still for up to 5 minutes
- A message appears above the charts when the price crosses one of your levels while
  the tab is open
- "New" finds every security on Yahoo Finance by name or ticker, not only companies
  from the articles. Typing, Enter and Enter again adds a chart
- With more charts than fit, the tab bar scrolls to the active one, follows the mouse
  wheel and fades where more tabs are hidden
- The change of prices below one dollar has four digits instead of "+0.00"
- The last candle follows the quotes between two updates, and the price line no longer
  leaves the visible range
- Compared lines carry their symbol at the end
- Enter adds a level in the levels dialog; high and low above a chart follow the quotes
- A closed chart can be brought back with its settings, by "Undo" or the key U
- Chart tabs can be dragged to another place; the first ones are shown in split views
- Split views only redraw the chart that changed. Selecting a chart redrew all of them
- Levels show their distance from the price, and "Latest" returns to the newest bar
- Keys move, zoom and switch charts; the question mark lists them. A middle click
  closes a chart, and the bars can be downloaded as CSV

### Fixed (live charts)
- Share classes such as BRK.B had no prices, because Yahoo writes them as BRK-B
- A failed download keeps the last known prices and says how old they are
- The symbol search of "New" had to be clicked a second time before typing
- The prediction details showed "nan%" as volatility of new predictions
- Zooming or panning could empty the chart, because loading older bars moved the
  visible range. The position is now saved by bar and survives reloads
- Line charts with volume failed, the Volume and MA switches had no effect on the
  first three charts, and averages were missing in short timeframes
- The change of a 1D chart refers to the previous close. It was counted from the first
  minute, which hid the gap at the opening
- "Open chart" in the list of levels did nothing for symbols without an open chart. It
  now opens one and brings the line into view
- The refresh button also loads the quote again. Panning a chart and changing its
  settings no longer send requests for the list of levels
- Markers of predictions at the edge of the price range were cut off
- A level that could not be saved disappeared or snapped back without a word; now a
  message says so
- Charts showed every price in dollars. They now use the currency of the exchange, and
  indices are shown as points
- An unknown symbol was listed with a price of zero; the chart now says that no prices
  were found
- Scrolling back ended after 5 years; it now reaches the first trading day in 2Y and 5Y,
  and the averages of 5Y start with its first bar. Older bars arrive in portions
- A chart could be moved so far that no bar was left in view
- Of two quick clicks or keys, such as changing the chart and then its timeframe, one
  could be lost or hit the wrong chart
- Moving and zooming with keys and buttons draws a chart fewer times, which shows most
  with several indicators
- In small charts with several indicators, the values above the plot covered its candles
- Lines below one dollar kept only two decimals when they were dragged
- Intraday charts refresh by themselves; 1-minute bars are at most 50 seconds old
- Changing the timeframe loads the levels saved for it

### Fixed (pipeline throughput)
- An overlong text from the language model no longer aborts the iteration and
  discards the analyses of the whole batch. It is shortened to the column, and an
  analysis that still cannot be stored only affects its own article
- Quotes and price histories for new predictions, and the tickers named in
  articles, are requested in parallel. Outcome and exit levels share one download
- Entity mapping takes as many articles per iteration as content analysis
- Claude answers with low effort by default (`ANTHROPIC_EFFORT`), content analysis
  lists at most 10 facts, and fact verification no longer repeats every claim
- Fact verification skips articles that cannot lead to a prediction
- Correlation analysis loads the prices it needs itself, once per hour. It read a
  table that nothing fills and so never found a correlation
- Wrong types in a model reply, such as `null` or "high" for a number, are replaced
  by defaults. They failed whole batches or kept an article from ever being scored
- Surprise scoring compares reported earnings with the estimates of analysts. There
  were no estimates before, so no surprise was ever measured. It uses only reports
  older than the article and applies to the reporting company alone
- Old predictions for sectors are not scored or simulated any more. They have no
  price and were tried again on every run
- A failing phase no longer keeps the phases after it from running
- Test runs no longer write to the activity log of the pipeline
- The activity log names the slowest phases of every iteration

### Changed (outdated news)
- News older than `MAX_NEWS_AGE_DAYS` (default 7) is no longer sent to the language
  model. After a longer break the pipeline worked through months of old articles and
  dated the predictions from them to the present. The News tab shows them as outdated

### Fixed (news sources)
- Bloomberg and MarketWatch had moved their feeds and delivered nothing. The new
  addresses are configured
- Disabled "Yahoo Finance" and "Yahoo Finance Earnings", which no longer exist, and
  "MarketWatch Real-Time Headlines", which is no longer updated. The only Yahoo feed left
  carries investment advice and retrospectives, which led to predictions without news
- Headlines on politics, crime or everyday life that name a country, AI or a bank no
  longer count as news on the matching ETF, and foreign news not on American sector funds
- Foreign companies get the ticker of their home exchange: Airbus was mapped to AAR Corp,
  Reckitt to Rocket Companies
- An ensemble needs at least two predictions. One made of a single prediction was a copy
  and counted twice in the simulation and the statistics
- Industries such as airlines, banks or chips are assigned to their sector. Countries,
  indices and cryptocurrencies no longer count as a sector; all of them used to end up in "OTHER"
- A page left open over an update of the dashboard says so and offers to reload. Until
  now its buttons, such as "Start Auto", silently did nothing
- The quality check counts an article as valid if it is analysed. It used to report every
  short feed item as low quality. Missing embeddings are no longer logged as an error
- Foreign tickers with digits, such as HEN3.DE or 1211.HK, are no longer rejected
- The trading simulation loads the prices of all entities in parallel
- Sector funds follow the sentiment for their sector instead of that of the article. Rising
  oil prices caused by a war led to a falling prediction for energy shares
- No prediction is made from an article that is neutral for the entity and no surprise; it
  could only say "no change"
- A company without prices, such as one that was taken over, no longer logs an error at every
  start of the pipeline
- The pipeline counts exactly the articles that still get a prediction as pending; old ones
  counted for a week and could hide a real backlog
- Too few finished predictions for a calibration are no warning; the log tells how many there are
- Aramco, CATL, BT, Deutsche Post and other companies known by another name than their listing are found
- Deutsche Bank, S&P Global and "China's BYD" in a headline are no news on American banks,
  the S&P 500 and the Chinese market
- The Simulations tab has a Backtest page: fetch and analyse past news for any period, test the algorithms, compare
  parameter values and run the final check, all in the background with progress, a stop button and earlier results.
- `scripts/backtest.py` and `./run.sh backtest` replay past news with the live algorithms in a
  database of their own, tune weights and thresholds and check the result on a holdout
- The log names the reason when a feed fails, for example the HTTP status

### Fixed (wrong companies)
- A ticker that merely repeats the name of a company has to belong to it. News on the
  carmaker BYD was mapped to Boyd Gaming, and the IMF, the DOJ and the Ram brand to
  unrelated listings
- Foreign tickers with more than six characters or a share class before the exchange
  are accepted: RELIANCE.NS, YESBANK.NS, NOVO-B.CO. Their companies were dropped without
  a lookup, and the longest could not be entered in the charts or the portfolio
- Berkshire Hathaway is found as BRK and BRK-B, too, and stays one company (BRK.B)
- Statistics, graph and API no longer list the remainder of unsorted articles. It led the
  top entities as "Rail Sector", a name it got from the first article in it

### Fixed (theme funds)
- An article is only mapped to the fund of a theme that its headline names. Before, one
  word anywhere in the text was enough, so reports on Dogecoin led to predictions for
  a robotics fund

### Changed (known articles)
- An article is recognised by its title and text. Before, two articles with the same
  teaser counted as one, and the second was lost
- Deleted articles are not fetched and analyzed again while their feed still lists
  them. "Clear Entire Database" resets this
- A changed article under a known URL replaces the stored version, and is analyzed
  again if more than the wording changed, up to three times. An article that already
  has a prediction stays as it is
- Reprints with nearly the same wording are marked as duplicates before the language
  model sees them. Different names or figures make two stories
- The News tab shows and filters what happened to an article: analyzed, failed,
  duplicate (with the title of the first report), skipped, outdated or waiting. The database
  browser shows the same status
- The event filter of the News tab offers all event types. "M&A" and "Regulatory"
  never found anything
- An article that changes or is deleted while the language model reads it no longer
  keeps the result for its old text, and no longer discards the rest of the batch
- A reprint is assessed again once its original is deleted or its content changes
- Duplicates get a quality score of 0. Before, they could pass the threshold
- New migration `news_fingerprints`, which also recalculates the stored hashes

### Changed (run.sh)
- `./run.sh start` and `restart` tell whether the pipeline runs and how to start it
- `./run.sh backup` saves the database to `backups/` and reads the file back to check it
- `start` and `restart` update the images first, so new code and migrations are
  always applied. Without a network they continue with the existing images
- After every start, the prediction model is trained if it is missing or older than
  30 days, and finished predictions are scored. This runs in the background and
  logs to `logs/maintenance.log`; `./run.sh maintain` runs it in the foreground
- Automatic training only saves a model that has enough samples and beats always
  naming the most frequent direction

### Changed (build)
- The Docker image installs its dependencies with uv in a separate stage, in
  parallel with the system packages. Downloads are cached between builds, also for
  `./run.sh rebuild`. Builds need BuildKit, the default of Docker Compose v2
- The image no longer contains `nvidia-nccl-cu12` (400 MB, only for training on
  several GPUs), pip, or a second copy of the code
- Local bytecode files no longer reach the build and invalidate its cache
- `./run.sh install` and CI use uv and the CPU build of torch

### Changed (accuracy per horizon)
- Calibration, model weights, performance monitoring, A/B tests and the accuracy
  chart score each prediction by the return over its own horizon. Before, 1-day,
  5-day and 20-day predictions shared one value that kept moving with the market.
  The live performance of a prediction is unchanged
- New migration `horizon_outcomes`. The pipeline fills the new columns step by
  step; `scripts/backfill_prediction_performance.py` fills them for all history
- Training labels for news during a session start at that day's close, no longer
  one session later, and ignore the unfinished bar of the current day. Models
  trained before should be retrained
- Trading simulations take the return over the horizon as their actual return.
  Before, they mostly kept the value from minutes after the prediction
- The realised return no longer enters the risk score of a simulation. It let
  the outcome influence decision, position size and exit levels. Its weight is
  spread over the other risk components
- Simulations whose horizon has ended keep their decision and exit levels. The
  pipeline recalculated them with the current price in every iteration
- Financing and borrow costs of 5 and 20-day simulations include weekends
- Simulated costs apply to the 250 USD position that is assumed, not to 100
  shares. Costs of normally priced stocks rise, mostly through the minimum
  commission, and small expected returns are held more often
- The prediction details show the result at the end of the horizon
- The dashboard shows the accuracy of the last 30 days for 1, 5 and 20 days, next
  to the score of always naming the most frequent direction
- Top performers rank by expected gain, so sells are no longer always last, and
  count 5 and 20 trading sessions as 7 and 28 days
- One simulation without cost data no longer hides the whole simulations table

### Changed (dashboard layout)
- Filters sit in the card of the table they belong to, and related cards share a
  row and a height
- The news feed is grouped by day with one line per article, the agent tests by
  tier with one line per agent
- Settings are one line per option; deleting data has its own danger zone
- Panels show a placeholder while they load. Charts no longer start as white areas
- The price chart uses the full height of the window and the colors of the theme
- Row actions are icon buttons, and chart tools appear when pointing at a chart
- New README screenshots with demo data

### Performance
- Refreshing tabs only send and redraw what changed (`live_callback`), so charts
  also keep their zoom between refreshes
- The statistics tab refreshes every 30 seconds instead of every 5; filters and
  opening the tab still apply at once
- The dashboard starts faster: hidden tabs load when they are opened, no longer
  together with the page
- The browser no longer works at full load while the dashboard is open. The
  prediction, simulation, news and log tables are only mounted while their tab is
  open, and the news and simulation tables are only sent again when they changed
- Hidden dashboard tabs no longer query the database. All tabs stay mounted, and
  every one refreshed on each 5-second interval; now only the visible tab does,
  plus once when it is opened
- Statistics, dashboard metrics, top performers, news feed and entity table
  aggregate in SQL instead of loading whole tables into Python. The entity table
  also no longer multiplies mentions by impact scores
- Index trends use the shared market data cache instead of downloading every
  index again on each refresh
- New migration `dashboard_query_idx` adds missing indexes, and creates
  `fact_verifications` and `chart_overlays` for databases that were only set up
  through `alembic upgrade head`
- Database log records are written in batches by a background thread; errors are
  still written immediately
- RSS hosts are fetched in parallel, and known articles are filtered out with one
  query instead of one failed insert each
- Correlation analysis loads all prices once per batch instead of twice per pair
- Content analysis, entity extraction and fact verification send their LLM
  requests in parallel (`LLM_CONCURRENCY`, by default 4 for OpenAI and Anthropic
  and 1 for Ollama), and no longer hold a transaction open while waiting
- Articles that name no tradeable entity are sent to entity extraction once
  instead of in every iteration; unusable replies are tried three times
- The entity prompt is a third shorter and no longer asks for people and places,
  which were discarded. All prompts put the article last, so that providers can
  reuse the cached instructions
- Embeddings are requested once per batch instead of once per article
- RSS feeds are not downloaded again while the pipeline works off a backlog
- LLM requests rejected for good, such as with a bad API key, are not retried
- Impact scoring, prediction generation and the processing of new predictions load
  their rows once per batch. A pipeline iteration needs less than half as many
  queries
- Quality assessment detects the language once per article instead of twice
- Market regime detection uses the shared market data cache
- Fact verification only checks articles whose impact score reaches
  `MIN_PREDICTION_IMPACT_THRESHOLD`, as no other article leads to a prediction. Its
  answers are shorter, and content analysis no longer asks for the unused
  sentiment aspects
- Docker Compose passes `PIPELINE_INTERVAL_MINUTES` on to the containers
- Calibration, model weights, performance monitoring and A/B tests read the few
  columns they score in one query. Before, they loaded whole rows and passed every
  id back, which fails beyond 65535 predictions
- Concurrent requests for the same quote or price history share one download, a
  symbol without data is not requested again for 60 seconds, and histories of
  similar length share a cache entry
- The API's prediction summary counts directions in SQL

### Fixed (news feed)
- The sentiment filter only searched the newest 500 articles

### Security
- RSS requests connect only to validated public addresses. The dashboard and
  interactive API documentation verify the integrity of their CDN assets.
- REST API sessions use read-only transactions and browser CORS is opt-in.
  Compose restricts Redis commands and keeps application code owned by root.
- New Compose installations separate migrations from REST API startup and give the
  REST API a dedicated PostgreSQL login with a table allowlist.
- The pipeline worker uses a dedicated PostgreSQL login on new installations.
  Compose separates the dashboard, API and worker networks, and waits for the
  API's database readiness check before starting dependent services.
- New Compose installations also give the dashboard a dedicated login. It can
  manage live application rows and owns the separate backtest database.
- REST API statements time out after at most 15 seconds. NewsAPI and SEC EDGAR
  responses have size limits, and SEC EDGAR cache writes are atomic.
- Application containers use a read-only root filesystem. Pipeline and backtest
  logs use private file permissions and bounded reads.
- New Compose installations get a dedicated Redis password. Backup files are
  published only after verification, and restores check for core application
  tables before switching databases. Restores reject a target changed since
  confirmation and disable connections to the retained previous database.
- Portfolio CSV exports escape formula-like text and restore it on import.
  Pasted names stay local, and oversized CSV imports are rejected.
- Research price caches use CSV instead of Pickle. The JUnit reader rejects
  document type declarations and oversized reports.
- All dependencies moved to the latest release of their current major version
- Removed `aiohttp`, `celery` and `python-multipart`. Nothing imported them
- The Docker image installs `requirements-docker.lock`, which pins every
  transitive dependency with its hash, and no longer contains a compiler
- The application containers run without Linux capabilities, and PostgreSQL and
  Redis cannot gain new privileges
- The dashboard sends `X-Content-Type-Options` and `Referrer-Policy`
- CI audits the dependencies and checks that the lockfile is up to date
- `sentence-transformers` 5.4.1 -> 5.7.0, fixing the open Dependabot advisories,
  including the critical `trust_remote_code` bypass in local model loading
- Removed `lightgbm`. Nothing imported it, and its out-of-bounds write
  advisory has no patched release

### Fixed
- `GET /entities/` always returned 500 because the response model read
  SQLAlchemy's `metadata` object instead of the JSONB column
- Databases tab: the news list was always empty, deleting linked predictions
  always failed, the import/export history never rendered, and exporting
  `raw_news` or `entities` failed
- Settings delete actions: clearing news by date range always failed, deletes
  violated foreign keys, and a custom range ignored its end date
- Entity relationship updates in the correlation agent failed on every row
- The stock predictions modal always showed an error, and the predictions table
  ran its query after the session had closed
- The pipeline's pending-work count always came back empty
- Naive timestamps were written to or compared with timezone-aware columns in
  chart overlays and the Settings cutoffs
- A failed database log handler setup now logs a warning instead of passing
  silently

### Changed
- Redesigned dashboard: grouped sidebar navigation, compact cards and tables, one
  set of colors and spacings, and layouts for tablets and phones
- SVG icons (Lucide) replace all emojis, also in the exported prediction image
- All database access uses SQLAlchemy 2.0-style `select()`, and the models use
  `DeclarativeBase`
- The extended chart callbacks are split into one module per group
- CI lints with the full ruff rule set from `pyproject.toml`

### Documentation
- All documentation and the Docker helper scripts' output are in English, and
  every document states when it was last updated
- Setup guides cover `run.sh`, Redis and the required `.env` values
- `THIRD_PARTY_LICENSES.md` matches the versions in `requirements.txt`

## [1.0.5] - 2026-07-29

### Added
- `scripts/train_prediction_model.py` trains the direction classifier the
  prediction agent has always tried to load. Chronological train/test split,
  reports accuracy against a majority-class baseline, and warns when the model
  fails to beat it

### Added (setup and observability)
- `run.sh`, one entry point for install, start, stop, smoke checks, tests and
  logs
- Redis query cache for the dashboard counts; it stays optional and falls back
  to the database
- Billed LLM token usage is recorded and logged per pipeline iteration

### Fixed (sentiment, entities and containers)
- The analysis prompt's example values were copied into the results, giving
  almost every article the same positive sentiment
- Expected returns were biased upwards in both the model and heuristic paths
- Entities were discarded whenever the market data provider was unreachable
- Signal-decay and correlation phases only counted rows and never created any
- The GUI's pipeline buttons failed inside the container for lack of a venv

### Fixed (training labels and correlation)
- Training samples were labelled with `np.random.randn()`. Labels are now the
  realised forward return over the requested horizon, taken from the first
  session at or after the news so no future information leaks in. Samples whose
  horizon has not elapsed are dropped rather than fabricated
- `correlation_analysis_agent` filtered on `MarketData.entity_id`, a column
  that does not exist (it is `ticker`), so every correlation raised
  AttributeError. A zero close in the series could also raise ZeroDivisionError,
  and a flat series produced a silent NaN correlation

### Fixed (prediction pipeline and LLM cost)
- The three horizons produced byte-identical predictions: `horizon` was passed
  into the generator but never reached the features or the model, so 1d, 5d and
  20d differed only by their label. Expected return now scales with sqrt(time),
  the prediction interval widens with the horizon, and confidence decays for
  longer horizons
- Heuristic predictions were recorded as `model_version="xgboost_v1.0"` with
  `model_contributions={'xgboost': 1.0}` even though no trained model exists on
  disk, so performance monitoring and A/B testing were comparing a heuristic
  they believed was a model. They are now labelled `heuristic_v1`
- The model's class order was assumed to be `[down, flat, up]`; `classes_` is
  read instead, with a warning when it is unusable
- `expected_return` now states `is_percentage: False` explicitly, instead of
  leaving every consumer to infer the format from the magnitude
- `p25`/`p75`/`p95` were fixed offsets carrying no distributional information
  and were identical across horizons. They are derived from a scaled volatility
  now, and `p05` was added so the interval is symmetric
- Three pipeline phases called `get_statistics()` instead of `process_batch()`,
  so they reported on work they never did: no scenario was ever generated, no
  ensemble prediction was ever created, and `calibrated_confidence` was never
  written back onto any prediction
- Embeddings silently fell back from OpenAI (1536-dim) to a local model
  (768-dim) into the same column. The producing model is now recorded in
  `llm_metadata.embedding_model` and the fallback warns explicitly

### Performance (prediction pipeline and LLM cost)
- Prediction batch selection ran a query per candidate per horizon, each
  loading every prediction the entity ever had, and then repeated the whole
  check inside the batch loop - roughly 320 round trips per batch, now two
- JSON responses are requested through OpenAI's `response_format` and Ollama's
  `format: "json"`, so a malformed reply no longer wastes an entire call
- `generate_json` no longer appends a JSON-only instruction that the prompt
  templates already carry
- Prompt content is budgeted in tokens and cut on a sentence boundary rather
  than sliced at a hard-coded character count

### Fixed (agents, ML and API)
- Four agents read `prediction.predicted_direction` / `.predicted_return` /
  `.model_id` as if they were columns. They are not, so model performance
  monitoring, A/B testing, confidence calibration, and the ensemble strategy
  all raised `AttributeError` on their first row. The two derived values are
  now properties on the model; `model_id` call sites use `model_version`
- `Prediction.model_id` was also used inside SQLAlchemy query filters, where
  it compared a Python object instead of emitting SQL
- A "flat" prediction was scored correct only within 0.01%, not 1%, because
  `actual_return` is stored as a percentage - flat was effectively never right
- `actual_return` of NULL was compared against zero without a guard
- Accuracy divided by all fetched predictions, counting those without a usable
  outcome as wrong
- Impact score could exceed its documented 0-1 range: `regime_sensitivity`
  reaches 2.73 but was divided by 2.0, and `sector_sensitivity` was fed in
  unnormalized. Components are now scaled by their true maxima and the result
  is clamped
- Training datasets label rows with random noise (documented TODO); this is now
  logged as a warning and marked with an `is_synthetic_target` column instead of
  passing silently
- Latest market regime was selected by `created_at` in two places and by the
  indexed `timestamp` column in four others, so consumers could disagree about
  the current regime
- `_get_source_authority` crashed on a null source and could match its own
  'default' sentinel

### Performance
- `calibrate_confidence` re-scanned 90 days of history for every prediction in
  a batch; the calibration is now computed once per batch
- Removed N+1 queries in the calibration, A/B testing, and performance-monitor
  agents, and in the news and predictions API list endpoints
- `/predictions/statistics/summary` loaded every prediction row into memory to
  read one JSONB field

### Fixed
- Prediction performance calculation localized the timezone of a shared cached
  DataFrame in place, so every repeat calculation for the same ticker failed and
  silently reported "no market data"
- `MarketDataProvider` was instantiated five more times across the GUI, giving
  each copy its own rate limiter and cache and defeating the throttling meant to
  prevent yfinance "Too Many Requests"
- Live quotes were served from cache for up to an hour; the 60-second freshness
  window was defined but never applied
- Cache age was measured with `timedelta.seconds`, which discards whole days
- Historical data was cached forever via `lru_cache` and handed out by reference
- A `null` price field from yfinance propagated as `None` into numeric comparisons
- Prediction outcomes stored `|actual return|` in the `error` column instead of
  `|predicted - actual|`
- Batch performance updates wrote naive local timestamps into a timezone-aware
  column
- Remaining-time display showed e.g. "23h left" for already-expired horizons
- Simulations reset for an invalid price kept their stale stop loss / take profit
- Trailing stop ignored the configured activation threshold and could sit inside
  the stop loss, making the stop loss unreachable
- Task queue accepted a `priority` argument it never applied, and never enforced
  `max_concurrent_tasks`; queue dict was mutated during iteration
- Local embedding model was reloaded from disk on every single embedding call
- `min_valid_price_usd` had three different fallback values across the codebase

### Changed
- Shared `market_data`, `prediction_math`, `penny_stocks`, and `time_format`
  helpers replace logic that was duplicated across modules
- Redis cache connects lazily instead of blocking every import
- Simulation statistics use one grouped query instead of four table scans

## [1.0.4] - 2026-04-28

### Added
- **Databases tab**: new dashboard tab for full PostgreSQL database management
  - Live stats overview for all 17 tables including DB size
  - Paginated browsers for News, Predictions, and Simulations with per-row delete
  - Cascading news delete (removes processed data, entity mappings, impact/surprise scores, and optionally all linked predictions and simulations)
  - Export database to `.tmu` file (JSON format) with selectable tables and time window (all / last 24h / 7d / 30d / 90d / custom range)
  - Import from `.tmu` file with file preview, embedded history display, time filter, and merge or replace mode
  - Local import/export history log (`data/db_history.json`) embedded in every export so the full chain of custody travels with the file

### Fixed
- Duplicate `refresh-toast` component ID between Predictions and Simulations tabs causing dashboard startup crash

## [1.0.3] - 2026-01-26

### Added
- Published private development version
