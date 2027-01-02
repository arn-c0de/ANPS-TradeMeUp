"""An unknown value must not look like a measured zero or a loss."""

from types import SimpleNamespace

import pandas as pd
import pytest

from src.gui.helpers.prediction_details.popup import _sentiment_scores
from src.gui.tabs.statistics.stocks import _index_card, _index_monthly_trend


def _trend(closes):
    frame = None if closes is None else pd.DataFrame({"Close": closes})
    return _index_monthly_trend(SimpleNamespace(get_historical_data=lambda symbol, period: frame), "^GSPC")


def _badge(change):
    return _index_card("S&P 500", change, []).children[0].children[0].children[1]


@pytest.mark.parametrize("closes", [None, [], [100.0], [float("nan"), float("nan")], [0.0, 5.0]])
def test_index_without_prices_has_no_trend(closes):
    assert _trend(closes) is None


def test_failed_download_has_no_trend():
    def fail(symbol, period):
        raise ConnectionError
    assert _index_monthly_trend(SimpleNamespace(get_historical_data=fail), "^GSPC") is None


def test_trend_ignores_an_unfinished_last_bar():
    assert _trend([100.0, 110.0, float("nan")]) == pytest.approx(10.0)


@pytest.mark.parametrize("change, text, color", [
    (None, "No data (30d)", "secondary"), (0.0, "0.00% (30d)", "secondary"),
    (1.5, "+1.50% (30d)", "success"), (-1.5, "-1.50% (30d)", "danger"),
])
def test_index_badge(change, text, color):
    badge = _badge(change)
    assert (badge.children, badge.color) == (text, color)


@pytest.mark.parametrize("sentiment, text, tone", [
    ({}, "unknown", "text-muted"), ({"overall": "high"}, "unknown", "text-muted"),
    ({"overall": 0.0}, "Overall 0.00", "text-muted"), ({"overall": 0.3}, "Overall 0.30", "text-muted"),
    ({"overall": 0.6}, "Overall 0.60", "text-success"), ({"overall": -0.6}, "Overall -0.60", "text-danger"),
])
def test_sentiment_in_the_prediction_dialog(sentiment, text, tone):
    score = _sentiment_scores(sentiment)[1]
    assert (score.children, score.className) == (text, tone)
