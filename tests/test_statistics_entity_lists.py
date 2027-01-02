"""Lists of positive and negative entities in the statistics tab."""
from src.gui.tabs.statistics.entities import _rank_by_sentiment
from src.gui.tabs.statistics.stocks import _index_card


def _stats(avg, positive=2, negative=2):
    return {"positive": positive, "neutral": 0, "negative": negative, "total": positive + negative, "avg": avg}


def test_each_entity_is_only_in_the_list_of_its_average():
    stats = {name: {**row, "name": name} for name, row in {"Good": _stats(0.3), "Bad": _stats(-0.3), "Even": _stats(-0.002), "Better": _stats(0.6)}.items()}
    assert [name for name, _ in _rank_by_sentiment(stats, "positive")] == ["Better", "Good"]
    assert [name for name, _ in _rank_by_sentiment(stats, "negative")] == ["Bad"]


def test_initials_in_an_index_do_not_contain_the_number_of_predictions():
    card = str(_index_card("DOW", 1.0, [{"symbol": "ZZQX", "pred_count": 16}]))
    assert "ZZQX (16)" in card and "Z1" not in card
