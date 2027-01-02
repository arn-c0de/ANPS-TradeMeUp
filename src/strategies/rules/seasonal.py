"""Calendar effects. The days are known in advance, so the signal names the day of the purchase itself."""
import numpy as np
import pandas as pd

from src.services.event_calendar import expiry_day
from src.services.market_hours import EXCHANGES
from src.strategies.rules.base import SHORTEST_MONTH, calendar_rule

_NEW_YORK = next(exchange for exchange in EXCHANGES if exchange.code == "NYC")
QUARTER_ENDS = (3, 6, 9, 12)


def _holidays(days: pd.DatetimeIndex) -> np.ndarray:
    """Holidays of New York in the years of ``days`` and the one after."""
    return np.array([day for year in range(days[0].year, days[-1].year + 2) for day in _NEW_YORK.holidays(year)],
                    dtype="datetime64[D]")


def _days_left(days: pd.DatetimeIndex) -> pd.Series:
    """Sessions of the month that follow after the day: 0 on the last one.

    The sessions of the current month are not all in the data, so they are counted
    from the calendar of the exchange.
    """
    dates = days.to_numpy().astype("datetime64[D]")
    next_month = (dates.astype("datetime64[M]") + 1).astype("datetime64[D]")
    return pd.Series(np.busday_count(dates + 1, next_month, holidays=_holidays(days)), index=days)


def _expiry(days: pd.DatetimeIndex, months=range(1, 13)) -> pd.DatetimeIndex:
    """Days on which options expire, in the given months."""
    return pd.DatetimeIndex([pd.Timestamp(expiry_day(year, month))
                             for year in sorted(set(days.year)) for month in months])


def _before(days: pd.DatetimeIndex, targets: pd.DatetimeIndex, sessions: int) -> pd.Series:
    """1 on the day that lies ``sessions`` before each target."""
    signal = pd.Series(0.0, index=days)
    for target in targets:
        place = days.searchsorted(target) - sessions
        # Beyond the last day, the distance is not known
        if target <= days[-1] and 0 <= place < len(days):
            signal.iloc[place] = 1.0
    return signal


@calendar_rule("options_expiration_week", hold=5)
def options_expiration_week(bars):
    """Holds the S&P 500 fund for the five sessions up to the monthly expiry of options."""
    return _before(bars.index, _expiry(bars.index), 5)


@calendar_rule("triple_witching", hold=5)
def triple_witching(bars):
    """Holds the S&P 500 fund for the five sessions up to the quarterly triple witching."""
    return _before(bars.index, _expiry(bars.index, QUARTER_ENDS), 5)


@calendar_rule("turn_of_the_month", hold=4)
def turn_of_the_month(bars):
    """Holds the S&P 500 fund on the last session of a month and the first three of the next."""
    return (_days_left(bars.index) == 1).astype(float)


@calendar_rule("pre_holiday_effect", hold=1)
def pre_holiday_effect(bars):
    """Holds the S&P 500 fund on the last session before a holiday."""
    holidays = _holidays(bars.index)

    def next_weekday(dates: np.ndarray) -> np.ndarray:
        return np.busday_offset(dates, 1, roll="backward")

    sessions = np.busday_offset(next_weekday(bars.index.to_numpy().astype("datetime64[D]")), 0,
                                roll="forward", holidays=holidays)
    return pd.Series(np.isin(next_weekday(sessions), holidays).astype(float), index=bars.index)


@calendar_rule("santa_claus_rally", hold=7)
def santa_claus_rally(bars):
    """Holds the S&P 500 fund on the last five sessions of a year and the first two of the next."""
    return ((_days_left(bars.index) == 5) & (bars.index.month == 12)).astype(float)


@calendar_rule("sell_in_may", hold=SHORTEST_MONTH)
def sell_in_may(bars):
    """Holds the S&P 500 fund from November to April; every month counts as one trade."""
    days = bars.index
    last = _days_left(days) == 0
    return (last & days.month.isin([10, 11, 12, 1, 2, 3])).astype(float)


@calendar_rule("monday_weekend_effect", hold=1)
def monday_weekend_effect(bars):
    """Sells the S&P 500 fund short from Friday's to Monday's close, unless Monday is a holiday."""
    monday = bars.index.to_numpy().astype("datetime64[D]") + 3
    return -pd.Series(((bars.index.day_of_week == 4) & ~np.isin(monday, _holidays(bars.index))).astype(float), index=bars.index)


@calendar_rule("overnight_effect", hold=1, overnight=True)
def overnight_effect(bars):
    """Holds the S&P 500 fund every night, from the close to the next open."""
    return pd.Series(1.0, index=bars.index)
