"""Decoding of Dash callback triggers."""
import pytest

from src.gui.utils.triggers import component_id_of, parse_component_id


def test_plain_component_id():
    assert component_id_of("refresh-btn.n_clicks") == "refresh-btn"


def test_pattern_matching_id():
    assert parse_component_id('{"index":"AAPL","type":"btn"}.n_clicks') == {"index": "AAPL", "type": "btn"}


def test_index_containing_a_dot():
    """Share-class tickers such as BRK.B used to be cut off at their own dot."""
    assert parse_component_id('{"index":"BRK.B","type":"btn"}.n_clicks')["index"] == "BRK.B"


def test_plain_id_is_not_a_pattern_matching_id():
    with pytest.raises(ValueError):
        parse_component_id("refresh-btn.n_clicks")
