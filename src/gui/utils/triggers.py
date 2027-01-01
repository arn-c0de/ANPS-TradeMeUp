"""Reading Dash callback triggers.

Pattern-matching components carry a JSON object as their id, and Dash reports
the trigger as ``{"index":"AAPL","type":"btn"}.n_clicks``. The id has to be cut
off at the *last* dot: indices are often tickers, and ``BRK.B`` contains one.
"""
import json


def component_id_of(prop_id: str) -> str:
    """Strip the property name: ``my-btn.n_clicks`` -> ``my-btn``."""
    return prop_id.rsplit(".", 1)[0]


def parse_component_id(prop_id: str) -> dict:
    """Decode the pattern-matching id from a trigger's ``prop_id``.

    Raises:
        ValueError: If the trigger is a component with a plain string id.
    """
    return json.loads(component_id_of(prop_id))
