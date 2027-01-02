import dash_bootstrap_components as dbc
import pytest
from dash import html

from src.gui.utils.tables import PAGE_SIZE, hide_on_phones, page_count, page_offset, stack_on_phones


def table():
    return dbc.Table([html.Thead(html.Tr([html.Th("Name"), html.Th("Note", className="wide")])),
                      html.Tbody([html.Tr([html.Td("a"), html.Td("b")])])])


def test_columns_are_hidden_in_head_and_body():
    head, body = hide_on_phones(table(), "Note").children
    assert [getattr(cell, "className", None) for cell in head.children.children] == [None, "wide cell-secondary"]
    assert [getattr(cell, "className", None) for cell in body.children[0].children] == [None, "cell-secondary"]


def test_name_and_buttons_stand_above_the_figures_that_are_left():
    wide = dbc.Table([html.Thead(html.Tr([html.Th(html.Button(["Name", None])), html.Th("Note"), html.Th("Value"),
                                          html.Th("Gain"), html.Th("")])),
                      html.Tbody([html.Tr([html.Td(text) for text in "abcde"])])], className="mb-0")
    stacked = stack_on_phones(hide_on_phones(wide, "Note"), "Name", "")
    assert stacked.className == "mb-0 stacked-table" and stacked.style == {"--figures": 2}
    for row in (stacked.children[0].children, stacked.children[1].children[0]):
        assert [getattr(cell, "className", None) for cell in row.children] == [
            "cell-title", "cell-secondary", None, None, "cell-actions"]


@pytest.mark.parametrize(("stored", "shown"), [
    ("m_and_a", "M&A"), ("M&A", "M&A"), ("ipo", "IPO"), ("product_launch", "Product launch"), (None, "Unknown")])
def test_event_names(stored, shown):
    from src.gui.utils.event_names import event_name

    assert event_name(stored) == shown


def test_a_misspelled_header_is_noticed():
    with pytest.raises(ValueError):
        hide_on_phones(table(), "Nota")


def test_agents_have_the_same_number_in_every_tab():
    from src.gui.tabs.control.layout import _AGENT_OPTIONS
    from src.gui.tabs.system_status import agent_status
    from src.gui.tabs.testing import AGENT_TESTS

    status = str(agent_status({}))
    for name in ("Fact Verification", "Signal Decay", "Correlation Analysis", "Scenario Generation", "Confidence Calibration"):
        number = next(test["id"] for test in AGENT_TESTS.values() if test["name"].startswith(name))
        # The tab offers only the agents that can run on their own
        offered = [option["label"] for option in _AGENT_OPTIONS if option["label"].endswith(name)]
        assert offered in ([], [f"Agent {number}: {name}"])
        assert f"'{number}'" in status


def test_a_failed_query_does_not_reach_the_page():
    from sqlalchemy import create_engine

    from src.gui.tabs.predictions.table import get_predictions_table
    from src.gui.tabs.simulations.table import get_simulation_table

    for load in (get_predictions_table, get_simulation_table):
        page = str(load(create_engine("sqlite://")))
        assert "server log" in page and "no such table" not in page


def test_an_entity_in_both_lists_has_two_ids():
    """Dash answers only one of two buttons with the same id."""
    from src.gui.tabs.statistics.entities import _rank_entity_row

    stats = {"name": "Rail", "avg": 0.1, "total": 2, "positive": 1, "neutral": 0, "negative": 1}
    rows = [str(_rank_entity_row(1, "Rail", stats, direction)) for direction in ("positive", "negative")]
    assert "'list': 'positive'" in rows[0] and "'list': 'negative'" in rows[1]


def test_the_card_of_a_prediction_says_whether_its_time_is_over():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from src.gui.tabs.statistics.stocks import _prediction_card

    pred = SimpleNamespace(horizon="5d", confidence=0.6, prediction_id="x", predicted_direction="down",
                           created_at=datetime.now(UTC))
    prices = {"total_return_pct": -0.001, "prediction_price": 10.0, "current_price": 0.5, "currency": "USD"}
    running = str(_prediction_card(pred, prices, SimpleNamespace(horizon_resolved_at=None)))
    assert "Running" in running and "DOWN" in running and "'0.00% since entry'" in running and "$0.5000" in running
    ended = SimpleNamespace(horizon_resolved_at=datetime.now(UTC), horizon_correct=False, horizon_return=12.22)
    assert "Wrong: +12.22% at the end" in str(_prediction_card(pred, prices, ended))


def test_prediction_details_do_not_judge_or_price_what_is_unknown():
    from types import SimpleNamespace

    from src.gui.helpers.prediction_details.performance import _build_performance_section

    pred = SimpleNamespace(horizon="5d", outcome=[], timestamp=None)
    performance = {"total_return_pct": 0.0, "return_24h_pct": -0.001, "is_correct": False, "strategy_result": "Wrong",
                   "days_since_prediction": 0, "prediction_price": 0.0, "current_price": 0.0}
    page = str(_build_performance_section(performance, pred, True))
    assert "Wrong" not in page and "$0.0000" not in page and "-0.00%" not in page

    performance |= {"total_return_pct": -5.0, "prediction_price": 100.0, "current_price": 95.0, "currency": "USD"}
    page = str(_build_performance_section(performance, pred, True))
    assert "Wrong" in page and "$95.00 (-5.00)" in page


def test_similar_log_messages_in_a_row_are_shown_once():
    from src.gui.tabs.system import _group_repeats, _render_log_table

    def row(message, level="WARNING", details=None):
        return {"timestamp": "", "level": level, "source": "pipeline", "component": "x", "message": message, "details": details}

    rows = [row("No prices for AAPL (3 tries)"), row("No prices for BRK (12 tries)"), row("Something else"),
            row("No prices for MSFT (1 tries)"), row("No prices for KO (1 tries)", details={"a": 1}), row("No prices for KO (1 tries)", "ERROR")]
    assert [(found["message"][:20], count) for found, count in _group_repeats(rows)] == [
        ("No prices for AAPL (", 2), ("Something else", 1), ("No prices for MSFT (", 1),
        ("No prices for KO (1 ", 1), ("No prices for KO (1 ", 1)]
    assert "2 similar" in str(_render_log_table(rows))


def test_a_traceback_is_shown_once_and_folded():
    from src.gui.tabs.system import _split_traceback

    trace = "Traceback (most recent call last):\n  File x\nTypeError: y"
    message = f"Error in callback: y\n{trace}"
    assert _split_traceback({"message": message, "details": {"exception": trace}}) == ("Error in callback: y", trace)
    assert _split_traceback({"message": message, "details": None}) == ("Error in callback: y", trace)
    assert _split_traceback({"message": "fine", "details": None}) == ("fine", "")


def test_a_database_error_is_not_shown(monkeypatch):
    from src.gui.tabs.databases import records

    def fail():
        raise RuntimeError("connection to host secret-host failed")

    monkeypatch.setattr(records, "_query_db_stats", fail)
    assert "secret-host" not in str(records._get_db_stats())


def test_deleting_for_good_asks_first():
    from dash import dcc

    from src.gui.tabs import databases, system

    def find(component, wanted):
        return [found for found in component._traverse() if getattr(found, "id", None) == wanted]

    for tab, wanted in ((system, "logs-clear-btn"), (databases, "db-history-clear-btn")):
        (button,) = find(tab.create_layout(), wanted)
        assert isinstance(button, dcc.ConfirmDialogProvider) and "cannot be undone" in button.message


def test_a_ranking_grows_when_scrolled_to_its_end_and_starts_over_with_a_new_filter():
    from src.gui.tabs.statistics.entity_callbacks import ENTITY_PAGE_SIZE, _next_entity_limit

    grown = _next_entity_limit("positive-entities-scroll-trigger.value", "1", ENTITY_PAGE_SIZE)
    assert grown == 2 * ENTITY_PAGE_SIZE
    assert _next_entity_limit("tick-statistics.data", "1", grown) == grown
    assert _next_entity_limit("positive-entity-search-input.value", "1", grown) == ENTITY_PAGE_SIZE


def test_saved_figures_do_not_pass_as_live_ones():
    """The dialog opens with the saved return; the last day is only known with live prices."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from src.gui.helpers.prediction_details.performance import _build_performance_section

    pred = SimpleNamespace(horizon="5d", timestamp=datetime.now(UTC), outcome=[])
    saved = {"total_return_pct": 1.11, "return_24h_pct": 0, "is_correct": True, "strategy_result": "Correct",
             "days_since_prediction": 3, "prediction_price": 0, "current_price": 0}
    waiting = str(_build_performance_section(saved, pred, False, live_pending=True))
    assert "+1.11%" in waiting and "Loading current prices" in waiting and "0.00%" not in waiting
    assert "Loading live performance" in str(_build_performance_section(None, pred, False, live_pending=True))


def test_pages_cover_all_rows():
    assert [page_count(total) for total in (0, 1, PAGE_SIZE, PAGE_SIZE + 1, 10 * PAGE_SIZE)] == [
        (1, True), (1, True), (1, True), (2, False), (10, False)]
    assert [page_offset(page) for page in (None, 0, 1, 2)] == [0, 0, 0, PAGE_SIZE]


@pytest.mark.requires_database
def test_each_row_is_on_one_page_even_if_all_have_the_same_time():
    import re
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from src.gui.tabs.predictions.table import get_predictions_table
    from src.gui.tabs.simulations.table import get_simulation_table
    from src.models.database import SessionLocal, engine
    from src.models.entities import Entity
    from src.models.predictions import Prediction
    from src.models.trading_simulation import TradingSimulation

    run, now = uuid.uuid4().hex[:12].upper(), datetime.now(UTC)
    ids = [uuid.uuid4() for _ in range(PAGE_SIZE + 7)]
    with SessionLocal() as db:
        try:
            db.add(Entity(entity_id=run, entity_name=run, entity_type="company"))
            db.flush()
            for number in ids:
                db.add(Prediction(prediction_id=number, entity_id=run, timestamp=now, created_at=now, horizon="5d",
                                  confidence=0.5, expected_return={"mean": 1}, model_version="test",
                                  direction_probabilities={"up": 0.6, "flat": 0.2, "down": 0.2}))
            db.flush()
            for number in ids:
                db.add(TradingSimulation(prediction_id=number, entity_id=run, horizon="5d", created_at=now, decision="buy"))
            db.commit()
            for load, button in ((get_predictions_table, "pred-detail-btn"), (get_simulation_table, "sim-detail-btn")):
                pages = [re.findall(rf"'type': '{button}', 'index': '([^']+)'", str(load(engine, entity_filter=[run], page=page)))
                         for page in (1, 2)]
                assert [len(page) for page in pages] == [PAGE_SIZE, 7]
                assert {*pages[0], *pages[1]} == set(map(str, ids))
        finally:
            db.rollback()
            for model in (TradingSimulation, Prediction, Entity):
                db.execute(delete(model).where(model.entity_id == run))
            db.commit()
