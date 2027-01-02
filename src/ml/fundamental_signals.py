"""Value and quality of a company as they were known on every past day.

Every figure counts from the day after it was filed, in the version filed then.
Later corrections must not reach back, or a backtest would know the future.
"""
import numpy as np
import pandas as pd

from src.ml.price_signals import YEAR

VALUE_WINDOW = 5 * YEAR
MIN_VALUE_HISTORY = 3 * YEAR
MAX_REPORT_AGE = pd.Timedelta(days=200)  # a quarterly report and its delay, twice over

# A yield beyond this is an error, such as shares counted in another class
MAX_EARNINGS_YIELD = 1.0
MAX_SALES_YIELD = 20.0
MIN_SHARES = 1e6  # no listed company here has fewer

REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
           "RevenueFromContractWithCustomerIncludingAssessedTax")
COSTS = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")
EARNINGS = ("NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")
CASH_FLOW = ("NetCashProvidedByUsedInOperatingActivities",)
GROSS_PROFIT = ("GrossProfit",)
ASSETS = ("Assets",)
SHARES = ("WeightedAverageNumberOfDilutedSharesOutstanding",
          "WeightedAverageNumberOfSharesOutstandingBasic")

FUNDAMENTAL_SIGNALS = ("earnings_yield", "sales_yield", "earnings_yield_z", "sales_yield_z",
                       "gross_profitability", "accruals", "profit_growth")


def _rows(facts: dict, name: str, unit: str) -> pd.DataFrame | None:
    """Reported values of one figure from quarterly and annual reports."""
    rows = facts.get("us-gaap", {}).get(name, {}).get("units", {}).get(unit)
    if not rows:
        return None
    frame = pd.DataFrame(rows)
    frame = frame[frame["form"].isin(["10-K", "10-Q", "10-K/A", "10-Q/A"])]
    for column in ("start", "end", "filed"):
        frame[column] = pd.to_datetime(frame[column]) if column in frame else pd.NaT
    frame["days"] = (frame["end"] - frame["start"]).dt.days + 1
    return frame.sort_values("filed", kind="stable") if len(frame) else None


def _value(known: pd.DataFrame, end: pd.Timestamp, days: float) -> float | None:
    """Value of the period with about this end and length; fiscal years shift by a week."""
    match = known[((known["end"] - end).abs() <= pd.Timedelta(days=10))
                  & ((known["days"] - days).abs() <= 10)]
    return float(match["val"].iloc[-1]) if len(match) else None


def _last_twelve_months(known: pd.DataFrame) -> float | None:
    """Sum of the last four quarters.

    Reports state the year so far, and no report states the fourth quarter alone:
    last year + this year so far - the same part of last year.
    """
    end = known["end"].max()
    latest = known[known["end"] == end]
    days = latest["days"].max()
    if 350 <= days <= 380:
        return float(latest[latest["days"] == days]["val"].iloc[-1])
    if days > 380:
        return None
    start = latest[latest["days"] == days]["start"].iloc[-1]
    last_year = _value(known, start - pd.Timedelta(days=1), 365)
    last_part = _value(known, end - pd.Timedelta(days=365), days)
    if last_year is None or last_part is None:
        return None
    return last_year + float(latest[latest["days"] == days]["val"].iloc[-1]) - last_part


def _as_filed(facts: dict, names: tuple[str, ...], kind: str) -> pd.Series:
    """A figure by filing day, as known on that day.

    ``kind`` is "flow" (last twelve months), "stock" (at the end of the quarter)
    or "shares". Companies change the name they report a figure under, so the one
    with the newest period counts.
    """
    unit = "shares" if kind == "shares" else "USD"
    tables = [table for name in names if (table := _rows(facts, name, unit)) is not None]
    if not tables:
        return pd.Series(dtype=float)

    values = {}
    for day in sorted(set().union(*(table["filed"] for table in tables))):
        newest = None
        for table in tables:
            known = table[table["filed"] <= day]
            if known.empty or (newest is not None and known["end"].max() <= newest):
                continue
            if kind == "flow":
                value = _last_twelve_months(known)
            else:
                latest = known[known["end"] == known["end"].max()]
                if kind == "shares":  # the quarter alone is more current than the year
                    latest = latest[latest["days"] == latest["days"].min()]
                value = float(latest["val"].iloc[-1])
            newest = known["end"].max()
            values[day] = np.nan if value is None else value
    return pd.Series(values, dtype=float)


def paid_prices(bars: pd.DataFrame) -> pd.Series:
    """Closes as they were paid, in today's shares.

    Yahoo lowers past closes by later dividends, which would make every company
    look cheaper the further one looks back.
    """
    closes = bars["Close"].to_numpy(dtype=float)
    dividends = bars["Dividends"].to_numpy(dtype=float) if "Dividends" in bars else np.zeros(len(closes))
    prices = closes.copy()
    factor = 1.0
    for day in range(len(closes) - 1, 0, -1):
        prices[day] = closes[day] / factor
        if dividends[day] > 0:
            before = closes[day - 1] / factor + dividends[day]
            factor *= 1 - dividends[day] / before
    prices[0] = closes[0] / factor
    return pd.Series(prices, index=bars.index)


def _shares_of_today(shares: pd.Series, bars: pd.DataFrame) -> pd.Series:
    """Reported shares multiplied by the splits after their filing."""
    if "Stock Splits" not in bars:
        return shares
    splits = bars["Stock Splits"]
    splits = splits[splits > 0]
    return pd.Series({day: count * splits[splits.index > day].prod() for day, count in shares.items()},
                     dtype=float)


def _single_shares(shares: pd.Series) -> pd.Series:
    """Repair counts stated in thousands or millions.

    Coca-Cola and McDonald's, among others, do so in some reports and not in others.
    The mistake only makes a count smaller, so the largest one shows the right size.
    """
    shares = shares[shares > 0]
    if shares.empty or shares.max() < MIN_SHARES:
        return pd.Series(dtype=float)
    thousands = np.round(np.log10(shares.max() / shares) / 3).clip(0, 2)
    return shares * 1000.0 ** thousands


def _daily(filed: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    """Value known on each day: from the day after the filing until it is outdated."""
    filed = filed.sort_index()
    if filed.empty:
        return pd.Series(np.nan, index=days)
    position = filed.index.searchsorted(days, side="left") - 1
    values = np.where(position >= 0, filed.to_numpy()[position], np.nan)
    age = days - filed.index[np.maximum(position, 0)]
    return pd.Series(np.where(age <= MAX_REPORT_AGE, values, np.nan), index=days)


def _against_own_past(values: pd.Series) -> pd.Series:
    window = values.rolling(VALUE_WINDOW, min_periods=MIN_VALUE_HISTORY)
    deviation = window.std()
    return (values - window.mean()) / deviation.where(deviation > 0)


def compute_fundamental_signals(facts: dict, bars: pd.DataFrame) -> pd.DataFrame:
    """Signals of one company per day of ``bars``; NaN where nothing was reported.

    A high ``earnings_yield_z`` or ``sales_yield_z`` is cheap compared with the
    company's own last five years. ``gross_profitability`` and ``profit_growth``
    speak against a value trap, high ``accruals`` (profit without cash) for one.

    Args:
        facts: Reported figures from :class:`src.services.sec_edgar.EdgarClient`
        bars: Daily bars with naive dates, and Yahoo's dividend and split columns
    """
    days = bars.index
    revenue, earnings = _as_filed(facts, REVENUE, "flow"), _as_filed(facts, EARNINGS, "flow")
    gross = _as_filed(facts, GROSS_PROFIT, "flow")
    if gross.dropna().empty:
        gross = (revenue - _as_filed(facts, COSTS, "flow")).dropna()

    shares = _single_shares(_shares_of_today(_as_filed(facts, SHARES, "shares"), bars))
    value = paid_prices(bars) * _daily(shares, days)
    value = value.where(value > 0)
    assets = _daily(_as_filed(facts, ASSETS, "stock"), days)
    assets = assets.where(assets > 0)
    profit = _daily(earnings, days)

    earnings_yield = profit / value
    earnings_yield = earnings_yield.where(earnings_yield.abs() <= MAX_EARNINGS_YIELD)
    sales_yield = _daily(revenue, days) / value
    sales_yield = sales_yield.where(sales_yield.between(0, MAX_SALES_YIELD))
    return pd.DataFrame({
        "earnings_yield": earnings_yield,
        "sales_yield": sales_yield,
        "earnings_yield_z": _against_own_past(earnings_yield),
        "sales_yield_z": _against_own_past(sales_yield),
        "gross_profitability": _daily(gross, days) / assets,
        "accruals": (profit - _daily(_as_filed(facts, CASH_FLOW, "flow"), days)) / assets,
        "profit_growth": (profit - profit.shift(YEAR)) / assets,
    })
