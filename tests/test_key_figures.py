"""Key figures above the tables of the tabs."""
import uuid
from datetime import date, timedelta

import pandas as pd
import pytest
from sqlalchemy import delete

from src.gui.tabs import dashboard_overview, graph
from src.gui.tabs.charts import panel
from src.gui.tabs.news import EVENT_TYPES
from src.gui.tabs.news_figures import load_news_figures, news_figures
from src.gui.tabs.portfolio.views import _highlights
from src.gui.tabs.predictions.figures import load_prediction_figures, prediction_figures
from src.gui.tabs.predictions.track_record import load_track_record, track_record
from src.gui.tabs.simulations.figures import load_simulation_figures, simulation_figures
from src.gui.tabs.system_status import (
    agent_status,
    analysis_view,
    funnel_view,
    load_agent_results,
    load_analysis_states,
    load_funnel,
)
from src.gui.utils.key_figures import NO_FIGURES, return_figure, share_figure
from src.models.database import SessionLocal, engine, utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.models.trading_simulation import TradingSimulation
from src.services.news_records import PROCESSING_STATES
from src.services.portfolio_valuation import Holding


def _text(component) -> str:
    if component is None:
        return ""
    if isinstance(component, (list, tuple)):
        return " ".join(map(_text, component))
    return _text(component.children) if hasattr(component, "children") else \
        str(component) if isinstance(component, (str, int, float)) else ""


def test_few_results_get_no_color():
    assert share_figure(0, 0)[0] == "\u2014"
    assert share_figure(9, 10) == ("90%", "text-muted", "9 of 10, too few to judge")
    assert share_figure(60, 100)[1] == "text-success" and share_figure(50, 100)[1] == "text-danger"
    assert return_figure(2.0, 5) == ("+2.00%", "text-muted") and return_figure(2.0, 50)[1] == "text-success"
    assert return_figure(None, 0)[0] == "\u2014"


@pytest.fixture
def calls():
    """Three calls of one company: a rise, a fall that came true, and a flat one."""
    run = uuid.uuid4().hex[:8].upper()
    with SessionLocal() as db:
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()
        for direction, decision, move, right in (
            ("up", "buy", 2.0, True), ("down", "sell", -4.0, True), ("flat", "hold", 9.0, False),
            ("up", "buy", None, None),
        ):
            prediction = Prediction(
                entity_id=run, timestamp=utc_now(), horizon="5d", model_version="test", confidence=0.8,
                direction_probabilities={"up": 0.1, "down": 0.1, "flat": 0.1, direction: 0.8},
                expected_return={"mean": 0})
            db.add(prediction)
            db.flush()
            if move is not None:
                db.add(PredictionOutcome(prediction_id=prediction.prediction_id, actual_return=0.5,
                                         horizon_return=move, horizon_correct=right, horizon_resolved_at=utc_now(),
                                         evaluation_timestamp=utc_now()))
            db.add(TradingSimulation(
                prediction_id=prediction.prediction_id, entity_id=run, horizon="5d", decision=decision,
                expected_return_pct={"buy": 1.0, "sell": -1.0}.get(decision, 0.0),
                actual_return_pct=move or 0.0, risk_score=0.8 if decision == "sell" else 0.2))
        db.commit()
    yield run
    with SessionLocal() as db:
        ids = [p.prediction_id for p in db.query(Prediction).filter_by(entity_id=run)]
        db.execute(delete(TradingSimulation).where(TradingSimulation.entity_id == run))
        db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id.in_(ids)))
        db.execute(delete(Prediction).where(Prediction.entity_id == run))
        db.execute(delete(Entity).where(Entity.entity_id == run))
        db.commit()


@pytest.mark.requires_database
def test_prediction_figures_follow_the_call_and_the_filters(calls):
    data = load_prediction_figures(engine, entity_filter=[calls])
    assert (data["total"], data["up"], data["down"], data["judged"], data["right"]) == (4, 2, 1, 3, 2)
    # +2 from the rise and +4 from the fall; nobody trades a flat call
    assert data["results"] == 2 and data["result"] == pytest.approx(3.0)
    shown = _text(prediction_figures(data))
    assert "2 / 1" in shown and "+3.00%" in shown and "1 still open" in shown and "In 1 symbol" in shown
    assert load_prediction_figures(engine, entity_filter=[calls], min_confidence=90)["total"] == 0
    for surprise in ("high", "medium", "low"):
        load_prediction_figures(engine, entity_filter=[calls], surprise_filter=surprise)


@pytest.mark.requires_database
def test_simulation_figures_count_a_fall_as_gain_of_a_sell(calls):
    data = load_simulation_figures(engine, entity_filter=[calls])
    assert (data["total"], data["buy"], data["sell"]) == (4, 2, 1)
    # Zero means "no price yet", and the move of a hold is nobody's gain
    assert (data["results"], data["won"]) == (2, 2) and data["result"] == pytest.approx(3.0)
    assert data["expected"] == pytest.approx(1.0) and data["risky"] == 1
    assert "+3.00%" in _text(simulation_figures(data))
    assert load_simulation_figures(engine, entity_filter=[calls], decision_filter="sell")["total"] == 1
    card = _text(dashboard_overview.simulations_card(dashboard_overview._simulated_trades.__wrapped__(engine)))
    assert "5d" in card and "in profit" in card


def test_no_rows_leave_the_cards_out():
    assert prediction_figures({"total": 0, "up": 0, "down": 0}) is NO_FIGURES
    assert simulation_figures({"total": 0}) is NO_FIGURES


@pytest.mark.requires_database
def test_news_figures_run_and_name_the_event():
    assert len(news_figures(load_news_figures(engine), EVENT_TYPES)) == 5
    shown = _text(news_figures({
        "states": {"analyzed": 3, "waiting": 2, "failed": 1, "duplicate": 4}, "before": 7, "mood": -0.5,
        "positive": 1, "negative": 2, "event": ["m_and_a", 2], "strong": 1}, EVENT_TYPES))
    for text in ("10", "7 the day before", "2 waiting", "1 failed", "4 left out", "-0.50", "M&A", "2 articles"):
        assert text in shown


def test_portfolio_highlights_combine_brokers():
    def holding(symbol, broker, **values):
        return Holding(symbol, symbol, (broker,), "Technology", "EQUITY", symbol, 1.0, date(2026, 1, 1), **values)

    held = [holding("AAA", "A", cost=50.0, value=55.0, day_change=5.0), holding("AAA", "B", cost=50.0, value=55.0, day_change=5.0),
            holding("BBB", "A", cost=100.0, value=90.0, day_change=-10.0), holding("CCC", "A", cost=5.0)]
    shown = _text(_highlights(held))
    assert "55.0%" in shown and "+10.0%" in shown and "-10.0%" in shown and "CCC" not in shown
    assert _highlights(held[:2]) == []


def test_chart_facts_compare_finished_bars(monkeypatch):
    bars = pd.DataFrame({"Volume": [100, 100, 400, 1]})
    assert "2.0x" in _text(panel.volume_fact(bars))
    assert panel.volume_fact(pd.DataFrame({"Volume": [0, 0, 0]})) is None
    rows = [{"time": utc_now(), "direction": "up", "horizon": "5d", "confidence": 0.72}]
    monkeypatch.setattr(panel, "load_predictions", lambda *_: rows)
    assert "5d, 72% sure" in _text(panel.forecast_fact("X"))
    monkeypatch.setattr(panel, "load_predictions", lambda *_: [])
    assert panel.forecast_fact("X") is None


def _graph():
    def node(key, sentiment, mentions):
        return {"id": key, "name": key, "kind": "company", "sentiment": sentiment, "mentions": mentions,
                "prediction": {"move": -4.0}}

    return {"nodes": [node("AAA", 0.5, 3), node("BBB", -0.5, 3), node("CCC", 1.0, 1)], "links": [],
            "candidates": [{"id": "CCC", "via": "AAA", "score": 0.4}], "contradictions": ["AAA"],
            "broken": [], "fresh": [{"source": "AAA", "target": "BBB", "kind": "news", "count": 2}], "bridges": []}


def test_graph_overview_judges_the_mood_by_several_articles():
    shown = _text(graph._overview(_graph()))
    assert "Companies in the news" in shown and "best mood" in shown and "+0.50" in shown and "+1.00" not in shown


def test_connections_card(monkeypatch):
    monkeypatch.setattr(dashboard_overview, "load_graph", lambda *_: _graph())
    shown = _text(dashboard_overview.connections_card(dashboard_overview._connections.__wrapped__()))
    assert "-4.00%" in shown and "via AAA" in shown and "AAA / BBB" in shown
    empty = {"companies": 0, "shared": 0, "stated": 0, "central": [], "against": [], "candidates": [], "fresh": []}
    assert "No company" in _text(dashboard_overview.connections_card(empty))
    assert "Nothing unusual" in _text(dashboard_overview.connections_card({**empty, "companies": 2}))


@pytest.mark.requires_database
def test_track_record_compares_with_buying_everything(calls):
    data = load_track_record(engine, "5d", [calls])
    assert data["total"] == [3, 2, pytest.approx(3.0), 2, 0.5]  # one of the two followed calls saw a rise
    assert data["market"] == pytest.approx((2 - 4) / 2)  # the same two calls
    assert [band[:3] for band in data["bands"]] == [["70% or more", 3, 2]]
    assert data["best"] == data["worst"] == []  # too few for a company
    assert "Always buying instead" in _text(track_record(data))
    assert "No prediction" in _text(track_record(load_track_record(engine, "1d", [calls])))


def test_agents_are_green_only_with_a_recent_result():
    now = utc_now()
    shown = agent_status({"1": [now.isoformat(), 3], "2": [(now - timedelta(days=3)).isoformat(), 0], "3": [None, 0]})
    chips = {chip.children[1].children: chip for chip in shown.children[0].children}
    dots = {name: chip.children[0].className for name, chip in chips.items()}
    assert dots["Data Ingestion"] == "status-dot" and dots["Content Understanding"] == "status-dot idle"
    assert "3d ago" in _text(chips["Content Understanding"]) and "no result" in _text(chips["Entity Mapping"])
    assert dots["Correlation Analysis"] == "status-dot idle" and "not recorded" in _text(chips["Correlation Analysis"])


@pytest.mark.requires_database
def test_system_status_queries_run(calls):
    results = load_agent_results(engine)
    assert results["6"][1] >= 4 and results["8.5"][0]
    assert load_funnel(engine)[0][0] == "Fetched"
    assert "50%" in _text(funnel_view([["Fetched", 10], ["Analyzed", 5]]))
    assert "No article" in _text(funnel_view([["Fetched", 0]]))
    assert set(load_analysis_states(engine)) <= set(PROCESSING_STATES)


def test_articles_left_out_on_purpose_are_no_backlog():
    done = _text(analysis_view({"analyzed": 709, "duplicate": 300, "skipped": 51, "outdated": 40}))
    assert "100%" in done and "709 of 709" in done and "none waiting" in done
    assert "Left out on purpose: 391" in done and "Too old" in done

    behind = _text(analysis_view({"analyzed": 1999, "waiting": 1}))
    assert "99.9%" in behind and "1 waiting" in behind and "Left out" not in behind
    assert "\u2014" in _text(analysis_view({}))


def test_redrawn_figures_do_not_change_the_filter(monkeypatch):
    from types import SimpleNamespace

    from dash.exceptions import PreventUpdate

    from src.gui.utils import key_figures

    clicked = SimpleNamespace(triggered_id={"field": "state", "value": "waiting"}, triggered=[{"value": 0}])
    monkeypatch.setattr(key_figures, "ctx", clicked)
    with pytest.raises(PreventUpdate):
        key_figures.clicked_filter()
    clicked.triggered = [{"value": 1}]
    assert key_figures.clicked_filter() == ("state", "waiting")
