"""Figures of the statistics tab and the accuracy chart of the dashboard."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine

from src.gui.tabs.dashboard.accuracy import build_accuracy_figure, get_daily_accuracy
from src.gui.tabs.statistics import charts, entities
from src.gui.tabs.statistics.figures import (
    entity_sentiment_figure,
    event_figure,
    impact_figure,
    is_short_period,
    news_volume_figure,
    quality_figure,
    sentiment_figure,
)


def test_events_are_ranked_and_rare_types_are_combined():
    fig = event_figure([(None, 1), ("product_launch", 50)] + [(f"type_{number}", 2) for number in range(12)])
    bars = fig.data[0]
    assert (bars.y[0], bars.x[0]) == ("Product launch", 50)
    assert bars.y[-1] == "5 more types"
    assert sum(bars.x) == 75


def test_entity_sentiment_shows_frequent_entities_with_their_sign():
    rare = [{"entity": f"Rare {number}", "avg_sentiment": 1.0, "count": 1} for number in range(20)]
    frequent = [{"entity": "Bad", "avg_sentiment": -0.4, "count": 90}, {"entity": "Good", "avg_sentiment": 0.2, "count": 80}]
    bars = entity_sentiment_figure(rare + frequent, limit=2).data[0]
    assert list(bars.y) == ["Good", "Bad"]
    assert bars.marker.color[0] != bars.marker.color[1]


def test_news_volume_contains_days_without_articles():
    bars = news_volume_figure([(date(2026, 12, 1), 5), (date(2026, 12, 4), 7)], hourly=False).data[0]
    assert list(bars.y) == [5, 0, 0, 7]
    hours = news_volume_figure([(datetime(2026, 12, 1, 22), 5), (datetime(2026, 12, 2, 1), 7)], hourly=True).data[0]
    assert list(hours.y) == [5, 0, 0, 7]
    month = [(date(2026, 12, 1) + timedelta(days=day), 7) for day in range(20)]
    assert news_volume_figure(month, hourly=False).data[1].y[6] == 7


def test_short_periods_are_hourly():
    now = datetime(2026, 12, 1, 12)
    assert is_short_period(now - timedelta(hours=24), now)
    assert not is_short_period(now - timedelta(days=7), now)
    assert not is_short_period(None, now)


def test_weekly_accuracy_counts_predictions_not_days():
    daily = [(date(2026, 12, 1), 50, 100), (date(2026, 12, 2), 1, 1), (date(2026, 12, 20), 0, 1)]
    day, week = build_accuracy_figure(daily).data
    assert list(day.y) == [0.5, 1, 0]
    assert week.y[1] == 51 / 101
    assert week.y[2] == 0


def test_remaining_distributions():
    assert list(sentiment_figure(1, 2, 3).data[0].x) == [1, 2, 3]
    assert list(sentiment_figure(0, 0, 0).data[0].text) == ["<b>0%</b>  0"] * 3
    assert list(impact_figure(0, 0, 0).data[0].y) == [0, 0, 0]
    assert quality_figure([(19, 4)], 20).data[0].customdata[0] == "0.95 to 1.00"


@pytest.mark.parametrize("chart", [
    charts.get_event_distribution_chart, charts.get_quality_distribution_chart, charts.get_sentiment_distribution_chart,
    charts.get_impact_distribution_chart, charts.get_entity_sentiment_chart, charts.get_news_volume_chart,
])
def test_database_errors_are_logged_and_not_shown_as_missing_data(chart, caplog):
    without_tables = create_engine("sqlite://")
    assert chart(without_tables).layout.annotations[0].text == charts.LOAD_FAILED
    assert "Error" in caplog.text


def test_failed_accuracy_query_differs_from_no_predictions():
    assert get_daily_accuracy(create_engine("sqlite://")) is None


def test_one_strong_article_does_not_top_the_entity_ranking():
    def stats(avg, total):
        return {"avg": avg, "total": total, "positive": 1, "negative": 1}

    ranked = {"Single": stats(1.0, 1), "Many": stats(0.5, 90), "Bad": stats(-0.4, 60), "Worst once": stats(-1.0, 1)}
    ranked = {name: {**row, "name": name} for name, row in ranked.items()}
    assert [name for name, _ in entities._rank_by_sentiment(ranked, "positive")] == ["Many", "Single"]
    assert [name for name, _ in entities._rank_by_sentiment(ranked, "negative")][:2] == ["Bad", "Worst once"]


def test_sentiment_is_printed_by_python_and_zero_has_no_sign():
    """Plotly shows 0.09999999999999995 for a format like "+.1f"."""
    from src.gui.tabs.statistics.figures import entity_sentiment_figure

    fig = entity_sentiment_figure([
        {"entity": "A", "avg_sentiment": -0.002, "count": 3}, {"entity": "B", "avg_sentiment": 0.134, "count": 2}])
    assert list(fig.data[0].text) == ["+0.13", "0.00"]
    assert "+" not in fig.layout.xaxis.tickformat + fig.data[0].hovertemplate
