"""More calculations that were wrong once, each checked against numbers worked out by hand."""
import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from src.gui.tabs.dashboard.accuracy import build_accuracy_figure
from src.models.database import SessionLocal, utc_now
from src.models.entities import Entity, EntityRelationship, NewsEntityMapping
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services import backtest, portfolio_csv
from src.services import portfolio_valuation as valuation
from src.services.event_calendar import horizon_end, running_since
from src.services.horizon_outcomes import forward_return
from src.services.portfolio_advice import Candidate, Limits, OrderRules, Signal, allocate
from src.services.portfolio_crisis import plan_sales
from src.services.portfolio_ledger import PortfolioInputError, replay, save_transaction

DAY = date(2026, 3, 2)
NEW_YORK = ZoneInfo("America/New_York")
THIRD = "0.3333333333"  # 1:3, as stored


def _trade(kind, quantity, price, day):
    return SimpleNamespace(
        transaction_id=uuid.uuid4(), symbol="ACME", broker="A", kind=kind, traded_on=day, quantity=Decimal(quantity),
        price=Decimal(price), fee=Decimal(0), currency="EUR", created_at=datetime(2026, 1, 1, tzinfo=UTC))


def _signal(symbol, score):
    return Signal(symbol, symbol, score, 3.0, 8.0, 3, None)


# ----- Portfolio -----

@pytest.mark.parametrize("ratio, sold, left", [
    (THIRD, 100, 0), ("0.6666666667", 200, 0), (THIRD, 40, Decimal("59.99999999")),
])
def test_all_shares_can_be_sold_after_an_uneven_split(ratio, sold, left):
    ledger = replay([_trade("buy", 300, 10, DAY), _trade("split", ratio, 0, DAY + timedelta(1)),
                     _trade("sell", sold, 30, DAY + timedelta(2))])
    assert sum(lot.quantity for lot in ledger.open_lots.get(("ACME", "A"), [])) == left
    assert ledger.sales[0].proceeds == sold * 30


@pytest.mark.parametrize("trades", [
    [("buy", 300, 10), ("split", THIRD, 0), ("sell", "100.001", 30)],
    [("buy", 300, 10), ("sell", "300.0000000001", 30)],
])
def test_more_than_is_held_still_cannot_be_sold(trades):
    with pytest.raises(PortfolioInputError, match="only"):
        replay([_trade(*trade, DAY + timedelta(n)) for n, trade in enumerate(trades)])


@pytest.mark.requires_database
def test_importing_a_split_twice_changes_nothing():
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    content = ("date,type,symbol,broker,quantity,price,amount\n"
               f"2026-03-02,buy,{symbol},{symbol},300,10,\n"
               f"2026-03-03,split,{symbol},{symbol},0.33333333333333,,\n"
               f"2026-03-04,dividend,{symbol},{symbol},,,1.234567890123\n").encode()
    with SessionLocal() as db:
        assert portfolio_csv.import_rows(db, portfolio_csv.read_rows(content), {}) == (3, 0)
        db.expire_all()
        assert portfolio_csv.import_rows(db, portfolio_csv.read_rows(content), {}) == (0, 3)
        with pytest.raises(PortfolioInputError):
            save_transaction(db, symbol=symbol, broker=symbol, kind="split", traded_on="2026-03-05",
                             quantity="0.00000000001")
        db.rollback()


@pytest.mark.parametrize("budget, orders", [(1000, {"STRONG": 700}), (1500, {"STRONG": 700, "WEAK": 700}), (600, {})])
def test_one_whole_share_goes_to_the_strongest_signal(budget, orders):
    candidates = [Candidate(name, name, False, _signal(name, score), price=700.0)
                  for name, score in (("WEAK", 0.3), ("STRONG", 0.5))]
    rules = OrderRules(0, whole_shares=True)
    assert allocate(budget, candidates, 100_000, {}, Limits(), rules) == orders


def test_a_sale_in_a_crisis_is_enlarged_only_by_what_is_missing():
    held = [valuation.Holding("B", "B", ("A",), "B", "EQUITY", "B", 1000.0, DAY, 1000.0, 1000.0, "EUR", 1000.0, 0.0)]
    plan = plan_sales(held, {"B": _signal("B", -0.9)}, Limits(position=1.0), OrderRules(fee=1), needed=505.0)
    assert [sale.amount for sale in plan.sales] == [pytest.approx(506)] and plan.missing == 0


@pytest.mark.parametrize("paid, missing", [(100, []), (110, [1.1])])
def test_dividends_do_not_look_like_a_missing_split(monkeypatch, paid, missing):
    """A share always costs 100 and pays 2 a year; Yahoo lowers its past closes for that."""
    days = pd.date_range(date.today() - timedelta(days=1460), date.today())
    bars = pd.DataFrame({"Close": 100.0, "Dividends": 0.0, "Stock Splits": 0.0}, index=days)
    bars.iloc[730, 2] = 1.1
    for position in range(300, 1460, 365):
        bars.iloc[position, 1] = 2.0
        bars.iloc[:position, 0] *= 1 - 2 / 102  # from 102 before the payment to 100 after it
    monkeypatch.setattr(valuation.market_data, "get_historical_data", lambda *_, **__: bars.copy())
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda _: {"price": 100.0, "currency": "EUR"})
    trades = [_trade("buy", 11, paid, days[10].date())]
    portfolio = valuation.Portfolio("EUR", [], replay(trades), trades, {}, valuation.CurrencyConverter("EUR"))
    assert [ratio for *_, ratio in valuation.unrecorded_splits(portfolio)] == missing


# ----- Dashboard and statistics -----

@pytest.mark.parametrize("made, horizon, end", [
    ("2026-03-02 11:00", "1d", "2026-03-03"),  # Monday during the session
    ("2026-03-02 17:00", "1d", "2026-03-04"),  # after it, the next close is the start
    ("2026-03-06 11:00", "1d", "2026-03-09"),  # Friday
    ("2026-03-06 17:00", "1d", "2026-03-10"),
    ("2026-03-02 17:00", "5d", "2026-03-10"),
    ("2026-04-02 11:00", "1d", "2026-04-06"),  # Good Friday is no session
])
def test_predictions_end_with_a_session(made, horizon, end):
    made = datetime.fromisoformat(made).replace(tzinfo=NEW_YORK)
    ends = horizon_end(made.astimezone(UTC), horizon)
    assert ends == datetime.fromisoformat(f"{end} 16:00").replace(tzinfo=NEW_YORK)
    # The filter of the list agrees with the time shown in it
    minute = timedelta(minutes=1)
    assert made > running_since(horizon, ends - minute)
    assert made <= running_since(horizon, ends)


def test_the_first_days_of_the_week_line_know_the_days_before():
    first = date(2026, 3, 1)
    daily = [(first + timedelta(n), 10 if n == 7 else 4, 10) for n in range(37)]
    day, week = build_accuracy_figure(daily, first + timedelta(7)).data
    assert len(day.x) == len(week.x) == 30
    assert list(week.y[:8]) == pytest.approx([34 / 70] * 7 + [0.4])


def test_the_dialog_shows_the_costs_of_the_investment():
    from src.gui.helpers.prediction_details.simulation import _build_simulation_section
    simulation = SimpleNamespace(
        decision="buy", risk_score=0.1, expected_return_pct=2.0, actual_return_pct=None, transaction_cost_bps=90.0,
        cost_breakdown={"commission_bps": 80.0, "spread_bps": 10.0}, risk_breakdown={}, created_at=None, horizon="1d",
        simulation_metadata={"market_snapshot": {"price": 100.0, "price_usd": 100.0, "volume_usd": 1e9},
                             "position_info": {"position_size_pct": 4.5, "baseline_position_size_pct": 5.0}})
    # 5% of 100,000 are 50 shares; the least commission of 1 USD per trade is 4 bps of 5,000 USD
    text = str(_build_simulation_section(simulation, 100_000, "USD", 0.0))
    assert "Total 14.0 bps" in text and "4.00 bps" in text and "80.00" not in text


@pytest.mark.requires_database
def test_bad_news_for_one_company_is_not_good_because_the_article_is():
    from src.gui.tabs.statistics.entity_details import _query_entity_news, _summarize_entity_news
    from src.gui.tabs.statistics.sentiment import _query_entity_sentiment_stats
    run = uuid.uuid4().hex[:8].upper()
    with SessionLocal() as db:
        loser, other = (Entity(entity_id=f"{name}{run}", entity_type="company", entity_name=f"{name} {run}")
                        for name in ("L", "O"))
        db.add_all([loser, other])
        news_id = uuid.uuid4()
        db.add(RawNews(news_id=news_id, source="t", title="t", full_text="x", url=f"https://t/{run}",
                       content_hash=run, published_at=utc_now(), fetched_at=utc_now()))
        db.flush()
        db.add(ProcessedNews(news_id=news_id, sentiment={"overall": 0.6}, event_type="other", llm_metadata={}))
        db.add_all(NewsEntityMapping(news_id=news_id, entity_id=entity.entity_id, exposure_type="direct",
                                     confidence=1, sentiment=score) for entity, score in ((loser, -0.7), (other, None)))
        db.flush()
        stats = _query_entity_sentiment_stats(db, None, None)
        assert (stats[loser.entity_name]["avg"], stats[loser.entity_name]["negative"]) == (pytest.approx(-0.7), 1)
        assert stats[other.entity_name]["avg"] == pytest.approx(0.6)  # the mood of the article stands in
        dialog, *_ = _summarize_entity_news(_query_entity_news(db, loser))
        assert (dialog["avg"], dialog["negative"]) == (pytest.approx(-0.7), 1)
        db.rollback()


@pytest.fixture
def two_companies():
    """Names of two stored companies, and the session, of which nothing is committed."""
    run = uuid.uuid4().hex[:6].upper()
    names = (f"A{run}", f"B{run}")
    with SessionLocal() as db:
        db.add_all(Entity(entity_id=name, entity_type="company", entity_name=name) for name in names)
        db.flush()
        yield db, *names
        db.rollback()


@pytest.mark.requires_database
def test_results_of_ensembles_do_not_count_twice(two_companies, monkeypatch):
    from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
    from src.gui.tabs.predictions import figures
    from src.services.relationship_graph import _hit_rates
    db, name, _ = two_companies
    calls = [("m", 4.0)] * 6 + [("m", -2.0)] * 6 + [(ENSEMBLE_MODEL_VERSION, 4.0)] * 6 + [("m", None)]
    for model, move in calls:
        prediction = Prediction(entity_id=name, timestamp=utc_now(), horizon="1d", model_version=model, confidence=0.6,
                                direction_probabilities={"up": 0.8}, expected_return={"mean": 0})
        db.add(prediction)
        db.flush()
        if move is not None:
            db.add(PredictionOutcome(prediction_id=prediction.prediction_id, actual_return=move, horizon_return=move,
                                     horizon_correct=move > 0, horizon_resolved_at=utc_now(),
                                     evaluation_timestamp=utc_now()))
    db.flush()
    monkeypatch.setattr(figures, "Session", lambda _: nullcontext(db))
    data = figures.load_prediction_figures(None, entity_filter=[name], horizon="1d")
    assert (data["total"], data["right"], data["judged"], data["open"]) == (19, 6, 12, 1)
    assert data["result"] == pytest.approx(1.0) and data["results"] == 12
    assert _hit_rates(db, [name], utc_now() - timedelta(days=1)) == {name: {"hits": 6, "scored": 12}}


@pytest.mark.requires_database
def test_news_of_yesterday_is_known_to_the_graph_of_one_day(two_companies):
    from src.services.relationship_graph import build_graph
    db, hit, recent = two_companies
    for name, mood, age in ((hit, -1.0, 0.01), (recent, 0.9, 1.3)):
        news_id = uuid.uuid4()
        db.add(RawNews(news_id=news_id, source="t", title=name, full_text="x", url=f"https://t/{news_id}",
                       content_hash=news_id.hex, published_at=utc_now() - timedelta(days=age)))
        db.flush()
        db.add(ProcessedNews(news_id=news_id, sentiment={"overall": mood}, event_type="other", llm_metadata={}))
        db.add(NewsEntityMapping(news_id=news_id, entity_id=name, exposure_type="direct", confidence=1, sentiment=mood))
    db.add_all(EntityRelationship(entity_from=a, entity_to=b, strength=0.9, relationship_type="correlation",
                                  metadata_={"direction": "positive", "recent_correlation": 0.9})
               for a, b in ((hit, recent), (recent, hit)))
    db.flush()
    assert recent not in [found["id"] for found in build_graph(db, 1)["candidates"]]


def test_a_relation_stated_from_both_sides_is_one_reason():
    from src.services.relationship_graph import _find_candidates
    link = {"source": "A", "target": "Q", "kind": "relation", "type": "competes_with", "strength": 0.8}
    both = [link, {**link, "source": "Q", "target": "A"}]
    for links in (both[:1], both):
        assert _find_candidates(links, {"A": 0.5}, {"Q"}) == [{"id": "Q", "score": -0.4, "via": "A", "count": 1}]


# ----- Backtest and training -----

def test_the_market_is_measured_over_the_days_of_the_position():
    """A share that moves like the market has no return of its own, whatever its holidays are."""
    days = pd.bdate_range("2026-03-02", "2026-05-29")
    market = pd.DataFrame({"Close": [100 * 1.01 ** n for n in range(len(days))]}, index=days)
    share = market.drop(pd.Timestamp("2026-04-06"))
    now = datetime(2026, 6, 30, tzinfo=UTC)
    result = forward_return(share, datetime(2026, 4, 2, 12, tzinfo=UTC), 5, now)
    exit_day = (result.resolved_at - timedelta(days=1)).date()
    closes = backtest.closes_by_day(market, now)
    assert backtest.market_return(closes, result.entry_day, exit_day) == pytest.approx(result.fraction)
    # A weekend has no close of its own, and a day after the last close none at all
    assert backtest.market_return(closes, date(2026, 3, 7), date(2026, 3, 9)) == pytest.approx(0.01)
    assert backtest.market_return(closes, date(2026, 5, 28), date(2026, 6, 1)) is None
    early = backtest.closes_by_day(market, datetime(2026, 4, 8, 12, tzinfo=UTC))
    assert early.index[-1] == pd.Timestamp("2026-04-07")  # the session of the 8th still runs


def test_no_label_from_prices_that_start_after_the_article():
    from src.ml.feature_engineering import FeatureEngineer
    days = pd.bdate_range("2026-01-02", "2026-03-31")
    bars = pd.DataFrame({"Close": [100 * 1.01 ** n for n in range(len(days))]}, index=days)
    engineer = FeatureEngineer.__new__(FeatureEngineer)
    engineer._get_price_history = lambda *_: bars
    assert engineer._forward_return("X", datetime(2025, 11, 15, tzinfo=UTC), 5, {}) is None
    assert engineer._forward_return("X", datetime(2026, 1, 5, 12, tzinfo=UTC), 5, {}) == pytest.approx(1.01 ** 5 - 1)


@pytest.mark.requires_database
def test_only_simulations_that_still_run_are_open(two_companies):
    from scripts.resimulate_all import select_simulations
    from src.models.trading_simulation import TradingSimulation
    db, name, _ = two_companies
    for horizon, days_ago, resolved in (("20d", 10, False), ("1d", 30, False), ("20d", 1, True)):
        made = utc_now() - timedelta(days=days_ago)
        prediction = Prediction(entity_id=name, timestamp=made, created_at=made, horizon=horizon, model_version="m",
                                confidence=0.6, direction_probabilities={"up": 0.8}, expected_return={"mean": 0})
        db.add(prediction)
        db.flush()
        if resolved:
            db.add(PredictionOutcome(prediction_id=prediction.prediction_id, actual_return=1.0, horizon_return=1.0,
                                     horizon_correct=True, horizon_resolved_at=utc_now(),
                                     evaluation_timestamp=utc_now()))
        db.add(TradingSimulation(prediction_id=prediction.prediction_id, entity_id=name, horizon=horizon,
                                 decision="hold", expected_return_pct=0.0))
    db.flush()

    def ages(**options):
        found = db.scalars(select_simulations(**options)).unique()
        return sorted((utc_now() - sim.prediction.created_at).days for sim in found if sim.entity_id == name)

    assert ages() == [1, 10, 30] and ages(open_only=True) == [10]


@pytest.mark.parametrize("value, decision, color", [
    (-2.0, "sell", "text-success"), (2.0, "sell", "text-danger"), (2.0, "buy", "text-success"),
    (-2.0, "buy", "text-danger"), (0.001, "sell", "text-muted"), (None, "sell", "text-muted"),
])
def test_a_sell_gains_when_the_price_falls(value, decision, color):
    from src.gui.utils.price_format import followed_change, percent_change
    assert followed_change(value, decision) == (percent_change(value)[0], color)


def test_the_average_of_articles_ends_before_today():
    from src.gui.tabs.statistics.figures import news_volume_figure
    month = [(DAY + timedelta(days=day), 70 if day < 19 else 1) for day in range(20)]
    average = news_volume_figure(month, hourly=False, today=month[-1][0]).data[1].y
    assert average[18] == 70 and average[19] is None
    assert news_volume_figure(month, hourly=False, today=DAY + timedelta(days=60)).data[1].y[19] == pytest.approx(421 / 7)


@pytest.mark.parametrize("volatility, horizon, percent, assumed", [
    (None, "1d", 1.8, True), (None, "20d", 1.8, True), (0.0114, "5d", 1.14, False),
])
def test_an_assumed_volatility_is_shown(volatility, horizon, percent, assumed):
    from src.agents.prediction_agent import PredictionAgent
    from src.gui.helpers.prediction_details.popup import _build_model_info_section
    agent = PredictionAgent.__new__(PredictionAgent)
    stated = agent._build_return_distribution(0.0, horizon, agent._daily_volatility({"daily_volatility": volatility}))
    text = str(_build_model_info_section(SimpleNamespace(
        expected_return=stated, horizon=horizon, model_version="m", created_at=None, prediction_id="x")))
    assert f"{percent:.2f}% a day" in text and ("assumed" in text) == assumed
    older = SimpleNamespace(expected_return={"mean": 0.01}, horizon="1d", model_version="m", created_at=None,
                            prediction_id="x")
    assert "Volatility" not in str(_build_model_info_section(older))
