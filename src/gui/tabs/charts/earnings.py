"""Quarterly reports, placed on the bars of a price chart."""
import pandas as pd

from src.gui.tabs.charts.predictions import bar_positions


def earnings_marks(reports: pd.DataFrame | None, index: pd.DatetimeIndex, inside_bars: bool) -> list[dict]:
    """One mark per report since the first bar: ``{position, beat, text}``."""
    if reports is None or reports.empty or not len(index):
        return []
    start = index[0].tz_localize("UTC") if index.tz is None else index[0]
    reports = reports[reports.index >= start]
    marks = []
    for position, (time, report) in zip(bar_positions(list(reports.index), index, inside_bars), reports.iterrows(), strict=True):
        estimate, reported = float(report["estimate"]), float(report["reported"])
        surprise = f" ({(reported - estimate) / abs(estimate):+.1%})" if estimate else ""
        marks.append({
            "position": position, "beat": reported >= estimate,
            "text": f"<b>Earnings {time:%d %b %Y}</b><br>EPS {reported:.2f}, expected {estimate:.2f}{surprise}",
        })
    return marks
