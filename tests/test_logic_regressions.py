"""Regression tests for logic errors in the agents, services and simulations."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from src.agents.confidence_calibration_agent import ConfidenceCalibrationAgent
from src.agents.correlation_analysis_agent import CorrelationAnalysisAgent
from src.agents.entity_mapping_agent import EntityMappingAgent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.ingestion_agent import IngestionAgent, NewsArticle
from src.agents.meta_strategy_agent import MetaStrategyAgent
from src.agents.model_performance_monitor import ModelPerformanceMonitor
from src.agents.prediction_agent import PredictionAgent
from src.agents.scenario_generation_agent import ScenarioGenerationAgent
from src.agents.signal_decay_agent import SignalDecayAgent
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent
from src.services.prediction_performance_service import PredictionPerformanceService
from src.simulations.exit_strategy import ExitStrategyCalculator
from src.utils.prediction_math import is_within_return_interval


def _map_entities(entities, stored_entity):
    agent = EntityMappingAgent()
    agent._extract_entities = lambda *_: {'entities': entities}
    agent._normalize_ticker = lambda _name, ticker: ticker
    db = MagicMock()
    db.scalar.return_value = stored_entity
    article = SimpleNamespace(news_id='n1', title='x', full_text='y')
    return agent._process_article_no_commit(db, article)


APPLE = {'text': 'Apple', 'type': 'company', 'ticker': 'AAPL', 'sector': 'TECH'}


def test_article_is_mapped_to_an_already_stored_entity():
    new, mappings = _map_entities([APPLE], stored_entity=object())
    assert new == []
    assert [m.entity_id for m in mappings] == ['AAPL']


def test_two_names_for_one_ticker_give_one_mapping():
    _, mappings = _map_entities([APPLE, {**APPLE, 'text': 'Apple Inc.'}], None)
    assert len(mappings) == 1


def test_entity_metadata_reaches_the_column():
    new, _ = _map_entities([APPLE], None)
    assert new[0].metadata_['sector'] == 'TECH'


@pytest.mark.parametrize('name, code', [
    ('Technology Sector', 'TECH'), ('technology', 'TECH'), ('Basket weaving', 'OTHER'),
])
def test_sector_code(name, code):
    assert EntityMappingAgent._sector_code(name) == code


def test_ingestion_batch_saves_articles(monkeypatch):
    agent = IngestionAgent(MagicMock(), rate_limit_delay=0)
    agent.RSS_FEEDS = [{'name': 'f', 'url': 'u'}]
    articles = [NewsArticle('f', t, t, f'http://{t}', datetime.now(UTC)) for t in 'ab']
    monkeypatch.setattr(agent, '_parse_rss_feed', lambda *_: articles)
    monkeypatch.setattr(agent, '_save_article', lambda article: article.title == 'a')
    assert agent.process_batch() == {
        'success': True, 'articles_saved': 1, 'feeds_processed': 1
    }


def test_news_api_null_fields_do_not_lose_the_batch():
    agent = IngestionAgent(MagicMock())
    agent.session = MagicMock()
    agent.session.get.return_value.json.return_value = {'articles': [
        {'title': 'A', 'url': 'http://a', 'description': None, 'content': None,
         'source': None, 'publishedAt': None},
        {'title': 'B', 'url': 'http://b', 'description': 'd', 'content': 'c',
         'source': {'name': 'S'}, 'publishedAt': '2026-01-01T10:00:00Z'},
    ]}
    saved = []
    agent._save_article = lambda article: saved.append(article) or 'id'
    assert agent.fetch_news_api('real-key') == 2
    assert [a.full_text for a in saved] == ['A', 'd\n\nc']


def _call(expected, up=0.6, model='m'):
    return SimpleNamespace(model_version=model, predicted_return=expected, confidence=0.8,
                           direction_probabilities={'up': up, 'flat': 0.1, 'down': 0.9 - up},
                           expected_return={'p05': expected - 3.29, 'p95': expected + 3.29,
                                            'is_percentage': True})


def test_ensemble_is_an_average():
    result, confidence, _ = MetaStrategyAgent._aggregate([_call(2.0)] * 3, {'m': 1.0})
    assert (result['mean'], confidence) == pytest.approx((2.0, 0.8))
    assert result['sigma'] == pytest.approx(2.0)


def test_ensemble_keeps_the_uncertainty_of_its_inputs():
    _, _, probabilities = MetaStrategyAgent._aggregate([_call(1.0, up=0.5)], {'m': 1.0})
    assert probabilities == pytest.approx({'up': 0.5, 'flat': 0.1, 'down': 0.4})
    # Calls that contradict each other are less certain than either of them
    result, _, probabilities = MetaStrategyAgent._aggregate(
        [_call(3.0, up=0.7), _call(-3.0, up=0.2)], {'m': 1.0})
    assert result['mean'] == pytest.approx(0.0)
    assert result['sigma'] == pytest.approx((2.0 ** 2 + 3.0 ** 2) ** 0.5)
    assert probabilities == pytest.approx({'up': 0.45, 'flat': 0.1, 'down': 0.45})


@pytest.mark.parametrize(('inputs', 'created'), [(0, False), (1, False), (2, True)])
def test_a_single_prediction_is_not_copied_into_an_ensemble(monkeypatch, inputs, created):
    calls = [_call(2.0) for _ in range(inputs)]
    for call in calls:
        call.created_at = datetime.now(UTC)
    db = MagicMock()
    db.scalars.return_value.all.return_value = calls
    db.scalar.return_value = None  # no earlier ensemble
    session = MagicMock()
    session.return_value.__enter__.return_value = db
    monkeypatch.setattr('src.agents.meta_strategy_agent.SessionLocal', session)
    result = MetaStrategyAgent().create_ensemble_prediction('AMD', weights={'m': 1.0})
    assert (result is not None) is created
    assert db.add.called is created


def test_ensemble_survives_all_zero_weights():
    result, _, _ = MetaStrategyAgent._aggregate([_call(1.0), _call(3.0)], {'m': 0.0})
    assert result['mean'] == pytest.approx(2.0)


def test_market_crash_scenario_lowers_the_prediction():
    result = ScenarioGenerationAgent(None).stress_test_prediction(0.0, 'market_crash')
    assert result['impact'] <= -0.20


def test_signal_decay_event_types_and_future_timestamps():
    agent = SignalDecayAgent()
    assert agent.calculate_decay(1.0, 14 * 24, 'm_and_a') == pytest.approx(0.5)
    assert agent.calculate_decay(1.0, -5) == 1.0


def test_correlation_pairs_bars_by_timestamp():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = 100 * np.cumprod(1 + np.random.default_rng(1).normal(0, 0.02, 60))
    bars = [SimpleNamespace(timestamp=start + timedelta(days=i), close=float(c))
            for i, c in enumerate(closes)]
    # Same prices, but ten sessions missing at the start and one bad tick
    other = [SimpleNamespace(timestamp=b.timestamp, close=b.close) for b in bars[10:]]
    other[20].close = 0.0
    first, second = CorrelationAnalysisAgent._aligned_returns(bars, other)
    assert len(first) == len(second) == 48
    assert np.corrcoef(first, second)[0, 1] == pytest.approx(1.0)


def test_strong_bear_is_at_least_as_sensitive_as_bear():
    agent = ImpactScoringAgent()
    assert agent._calculate_regime_sensitivity({'trend': 'strong_bear'}) == \
        agent._calculate_regime_sensitivity({'trend': 'bear'}) > 1.0


def test_surprise_without_consensus_is_neutral():
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(surprise_normalized=None)
    assert ImpactScoringAgent()._get_surprise_factor(db, 'n') == 1.0


def test_break_even_consensus():
    agent = SurpriseQuantificationAgent()
    result = agent.calculate_surprise(0.5, 0.0)
    assert result['surprise_raw'] == 0.5
    assert result['surprise_pct'] is None


def test_sparse_calibration_bucket_keeps_raw_confidence():
    def bucket(count):
        return {'by_bin': [{'bin_min': 0.6, 'bin_max': 0.7, 'avg_accuracy': 0.0,
                            'sample_count': count}]}
    agent = ConfidenceCalibrationAgent()
    assert agent.calibrate_confidence(0.65, calibration=bucket(1)) == 0.65
    some, many = (agent.calibrate_confidence(0.65, calibration=bucket(n)) for n in (20, 2000))
    assert some == pytest.approx(0.325)  # as much history as prior
    assert many < 0.01


def test_correct_short_calls_count_as_gains(monkeypatch):
    predictions = [
        SimpleNamespace(direction_probabilities={'down': 1.0}, expected_return={},
                        actual_return=-2.0 - i, horizon='1d')
        for i in range(6)
    ]
    monkeypatch.setattr(
        'src.agents.model_performance_monitor.predictions_with_outcomes',
        lambda *_, **__: predictions,
    )
    metrics = ModelPerformanceMonitor(MagicMock()).calculate_accuracy_metrics('m')
    assert metrics['accuracy'] == 1.0
    assert metrics['mean_return'] > 0


@pytest.mark.parametrize('classes', [[-1, 0, 1], [0, 1, 2]])
def test_class_labels_map_to_directions(classes):
    agent = PredictionAgent.__new__(PredictionAgent)
    model = SimpleNamespace(classes_=np.array(classes))
    assert agent._map_class_probabilities(model, [0.2, 0.3, 0.5]) == {
        'down': 0.2, 'flat': 0.3, 'up': 0.5
    }


def test_reference_price_is_not_taken_from_the_next_session():
    index = pd.DatetimeIndex(['2026-01-05', '2026-01-06', '2026-01-07'], tz='America/New_York')
    closes = [100.0, 110.0, 121.0]
    history = pd.DataFrame({'Close': closes, 'High': closes, 'Low': closes}, index=index)
    service = PredictionPerformanceService()
    service.market_data = SimpleNamespace(
        get_live_price=lambda _: {'price': 121.0},
        get_historical_data=lambda *_, **__: history,
    )
    prediction = SimpleNamespace(
        # 13h into the session day: nearer to the next bar's timestamp
        created_at=datetime(2026, 1, 5, 18, tzinfo=UTC),
        direction_probabilities={'up': 1.0},
        expected_return={'mean': 0.2, 'p05': 0.1, 'p95': 0.3, 'is_percentage': False},
    )
    result = service.get_prediction_performance(prediction, SimpleNamespace(entity_id='X'))
    assert result['prediction_price'] == 100.0
    assert result['within_confidence_interval'] is True


def test_return_interval():
    stored = {'p05': -0.02, 'p95': 0.04, 'is_percentage': False}
    assert is_within_return_interval(SimpleNamespace(expected_return=stored), 3.0) is True
    assert is_within_return_interval(SimpleNamespace(expected_return=stored), 5.0) is False
    assert is_within_return_interval(SimpleNamespace(expected_return={'mean': 1}), 5.0) is None


def test_penny_stock_short_target_stays_positive():
    calculator = ExitStrategyCalculator({'penny_stock_handling': {'enabled': True}})
    result = calculator._apply_penny_stock_adjustments(
        {'stop_loss_price': 0.9, 'stop_loss_pct': 60, 'take_profit_pct': 80}, 0.5
    )
    assert result['take_profit_price'] > 0


def test_backlog_loop_stops_once_nothing_shrinks():
    from scripts.run_continuous_pipeline import ContinuousPipeline

    pipeline = ContinuousPipeline(check_interval=10)
    assert pipeline._backlog_is_shrinking({'mapped': 5, 'scored': 0})
    assert pipeline._backlog_is_shrinking({'mapped': 3, 'scored': 0})
    # The remaining three articles name no tradeable entity
    assert not pipeline._backlog_is_shrinking({'mapped': 3, 'scored': 0})
    assert not pipeline._backlog_is_shrinking({'mapped': 0, 'scored': 0})


def test_signal_stops_pipeline_at_the_next_check():
    from scripts.run_continuous_pipeline import ContinuousPipeline

    pipeline = ContinuousPipeline(check_interval=10)
    pipeline.running, pipeline.db = True, MagicMock()
    pipeline._signal_handler(15, None)
    pipeline.db.close.assert_not_called()
    with pytest.raises(KeyboardInterrupt):
        pipeline._check_for_external_stop()


def test_ollama_temperature_is_sent_as_an_option(monkeypatch):
    from src.services import llm_service as module

    sent = {}
    response = MagicMock()
    response.json.return_value = {'response': '{}'}
    monkeypatch.setattr(
        module.requests, 'post', lambda _url, json, **_: sent.update(json) or response
    )
    service = module.LLMService.__new__(module.LLMService)
    service.ollama_base_url, service.model = 'http://x', 'm'
    service._record_usage = lambda *_: None
    service._generate_ollama('p', None, 0.1, 10)
    assert sent['options']['temperature'] == 0.1


@pytest.mark.parametrize('reply', [None, '[1, 2]'])
def test_unusable_llm_reply_raises_value_error(reply):
    from src.services.llm_service import LLMService

    service = LLMService.__new__(LLMService)
    service.provider = 'openai'
    service.generate = lambda *_, **__: reply
    with pytest.raises(ValueError):
        service.generate_json('p')


def test_training_uses_the_newest_labelled_impacts(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from src.ml.feature_engineering import FeatureEngineer

    now = datetime.now(UTC)
    # Newest first, as the query returns them. The newest two have no outcome yet.
    impacts = [
        SimpleNamespace(entity_id='AAPL', news_id=day, created_at=now - timedelta(days=day))
        for day in range(6)
    ]
    db = MagicMock()
    db.scalars.return_value.all.return_value = impacts
    engineer = FeatureEngineer(db)
    monkeypatch.setattr(engineer, 'MAX_TRAINING_SAMPLES', 2)
    monkeypatch.setattr(engineer, 'extract_features_for_prediction', lambda **_: {})
    monkeypatch.setattr(
        engineer, '_forward_return',
        lambda as_of_date, **_: None if as_of_date > now - timedelta(days=2) else 0.02,
    )
    frame = engineer.create_training_dataset(now - timedelta(days=9), now)
    assert list(frame['news_id']) == ['2', '3']
    assert 'DESC' in str(db.scalars.call_args.args[0])


def test_api_end_date_includes_the_whole_day():
    from datetime import UTC, date, datetime

    from src.api.date_range import range_end, range_start

    day = date(2026, 1, 31)
    evening = datetime(2026, 1, 31, 20, tzinfo=UTC)
    assert range_start(day) <= evening <= range_end(day)
    # An explicit time is used as given
    assert range_end(datetime(2026, 1, 31, 10)) == datetime(2026, 1, 31, 10, tzinfo=UTC)


def test_mvp_pipeline_honours_its_options():
    from scripts.run_mvp_pipeline import parse_args

    assert parse_args(['--limit', '10']).limit == 10
    assert parse_args(['--quick']).limit == 3
    with pytest.raises(SystemExit):
        parse_args(['--limit', '0'])


@pytest.mark.parametrize('labels', [('down', 'up'), ('flat', 'up'), ('down', 'flat', 'up')])
def test_training_survives_a_missing_direction(labels):
    pd = pytest.importorskip('pandas')
    pytest.importorskip('xgboost')
    from scripts.train_prediction_model import train

    frame = pd.DataFrame({
        'timestamp': pd.date_range('2026-01-01', periods=60, freq='D'),
        'x': [i % len(labels) for i in range(60)],
        'target_direction': [labels[i % len(labels)] for i in range(60)],
    })
    model, _metrics = train(frame, ['x'], min_samples=10)
    probabilities = model.predict_proba(frame[['x']].astype(float))
    assert probabilities.shape == (60, 3)
    names = ['down', 'flat', 'up']
    assert [names[i] for i in probabilities.argmax(axis=1)] == list(frame['target_direction'])


def test_sample_cap_allows_a_reliable_model():
    from scripts.train_prediction_model import DEFAULT_MIN_SAMPLES
    from src.ml.feature_engineering import FeatureEngineer

    assert FeatureEngineer.MAX_TRAINING_SAMPLES > DEFAULT_MIN_SAMPLES


def _anthropic_service(stop_reason, *blocks):
    from src.services.llm_service import LLMService

    service = LLMService.__new__(LLMService)
    service.provider, service.model = 'anthropic', 'claude-haiku-5-5'
    service.temperature, service.max_tokens = 0.1, 4096
    service._record_usage = lambda *_: None
    service.anthropic_client = MagicMock()
    service.anthropic_client.messages.create.return_value = SimpleNamespace(
        content=list(blocks), stop_reason=stop_reason, usage=None
    )
    return service


def test_claude_reply_may_start_with_thinking():
    service = _anthropic_service(
        'end_turn',
        SimpleNamespace(type='thinking', thinking=''),
        SimpleNamespace(type='text', text='{"a": 1}'),
    )
    assert service.generate('p') == '{"a": 1}'
    request = service.anthropic_client.messages.create.call_args.kwargs
    assert 'temperature' not in request  # rejected by current models
    assert request['max_tokens'] > 4096


@pytest.mark.parametrize('stop_reason', ['refusal', 'max_tokens'])
def test_claude_reply_without_text_is_an_error(stop_reason):
    service = _anthropic_service(stop_reason, SimpleNamespace(type='thinking', thinking=''))
    with pytest.raises(ValueError, match=stop_reason):
        service.generate('p')
    assert service.anthropic_client.messages.create.call_count == 1  # no paid retries


def test_evaluation_excludes_samples_resolved_during_the_test_period(caplog):
    from scripts.train_prediction_model import train

    frame = pd.DataFrame({
        'timestamp': pd.date_range('2026-01-01', periods=100, freq='D'),
        'x': [i % 2 for i in range(100)],
        'target_direction': ['up' if i % 2 else 'down' for i in range(100)],
    })
    _, short = train(frame, ['x'], min_samples=10, horizon=1)
    _, long = train(frame, ['x'], min_samples=10, horizon=20)
    assert short['test_samples'] == long['test_samples'] == 20
    assert (short['train_samples'], long['train_samples']) == (76, 50)
    with pytest.raises(SystemExit):
        train(frame.head(20), ['x'], min_samples=10, horizon=20)


@pytest.mark.parametrize(('title', 'tickers'), [
    ('Goldman Sachs raises its Chipotle target', set()),
    ('Vagabond files for an offering', set()),
    ('Chipmakers fall while banks gain', {'SMH', 'XLF', 'KBE'}),
    ('Commodities and gold rally', {'DBC', 'GLD'}),
    # Countries, AI and banks are in the news for other reasons than the markets
    ('China urges Mongolia to heed its views on Dalai Lama', set()),
    ('China factory slump persists as demand sags', {'FXI', 'MCHI'}),
    ('Could rogue AI agents empty my bank account?', set()),
    ('Investors fear an AI bubble', {'BOTZ', 'XLK'}),
    ('Tariffs Create Multibillion Dollar Problem for Carney', set()),
    ('Dollar posts best year in a decade', {'UUP'}),
    ('Bank of Japan to signal more rate hikes', {'EWJ'}),
    # American funds do not follow foreign news
    ('Banks lead losses in Indian shares; oil prices dent sentiment', {'XLE', 'USO'}),
    ('US bonds rally as European shares fall', {'AGG', 'TLT', 'VGK'}),
])
def test_themes_match_whole_words(title, tickers):
    agent = EntityMappingAgent.__new__(EntityMappingAgent)
    found = agent._extract_theme_mappings(SimpleNamespace(title=title, full_text=''))
    assert {entity['ticker'] for entity in found} == tickers


@pytest.mark.parametrize(('entity_id', 'entity_type', 'expected'), [
    ('AAPL', 'company', True), ('XLK', 'etf', True),
    ('TLT', 'etf', False), ('VXX', 'etf', False),
    ('TECH', 'sector', False), ('TECH', 'company', True),  # Bio-Techne itself
])
def test_only_share_prices_are_predicted_from_sentiment(entity_id, entity_type, expected):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from src.models.entities import Entity
    from src.services.entity_queries import is_predictable, predictable_entity_ids

    entity = Entity(entity_id=entity_id, entity_type=entity_type, entity_name=entity_id)
    assert is_predictable(entity) is expected

    engine = create_engine('sqlite://', poolclass=StaticPool)
    with engine.begin() as connection:
        connection.exec_driver_sql('CREATE TABLE entities (entity_id TEXT, entity_type TEXT)')
        connection.exec_driver_sql('INSERT INTO entities VALUES (?, ?)', (entity_id, entity_type))
    with Session(engine) as db:
        assert list(db.scalars(predictable_entity_ids())) == ([entity_id] if expected else [])


@pytest.mark.parametrize(('reply', 'stored'), [
    (0.4, 0.4), (-3, -1.0), (0, 0.0), (None, None), ('good', None), (True, None),
    (float('nan'), None),
])
def test_entity_sentiment_from_the_model_is_validated(reply, stored):
    assert EntityMappingAgent._valid_sentiment(reply) == stored


def test_both_sides_of_a_lawsuit_get_their_own_direction(monkeypatch):
    from datetime import UTC, datetime

    from src.ml.feature_engineering import FeatureEngineer
    from src.models.entities import NewsEntityMapping

    monkeypatch.setattr('src.ml.feature_engineering.market_data.get_historical_data',
                        lambda *_, **__: None)
    processed = SimpleNamespace(sentiment={'overall': 0.5, 'confidence': 0.9}, event_type='legal')
    agent = ImpactScoringAgent()
    monkeypatch.setattr(agent, '_get_surprise_factor', lambda *_: 1.0)
    monkeypatch.setattr(agent, '_calculate_impact', lambda *_: {
        'impact_score': 0.7, 'impact_breakdown': {}, 'confidence': 0.9,
        'time_horizon': 'long_term', 'expected_volatility_impact': 0.1})
    db = MagicMock()
    db.scalars.return_value.all.return_value = [
        NewsEntityMapping(entity_id='WIN', sentiment=0.8),
        NewsEntityMapping(entity_id='LOSE', sentiment=-0.8),
        NewsEntityMapping(entity_id='XLK'),
    ]
    db.scalar.return_value = None
    db.get.return_value = processed
    means = {}
    for impact in agent._process_article_no_commit(db, 'n', {}):
        features = FeatureEngineer(db).extract_features_for_prediction(
            impact.entity_id, 'n', datetime.now(UTC), impact=impact)
        result = PredictionAgent()._predict_with_heuristics(features, '5d')
        means[impact.entity_id] = result['expected_return']['mean']
    assert means['WIN'] == pytest.approx(-means['LOSE'])
    assert means['WIN'] > means['XLK'] > 0  # the fund keeps the sentiment of the article


def test_migrations_form_a_single_chain():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    assert len(ScriptDirectory.from_config(Config('alembic.ini')).get_heads()) == 1


def test_entity_prompt_asks_for_a_sentiment_per_entity():
    prompt = EntityMappingAgent().prompt_template.format(title='T', content='C')
    assert '"sentiment"' in prompt and '{{' not in prompt


def test_a_theme_mentioned_in_passing_is_not_mapped():
    agent = EntityMappingAgent.__new__(EntityMappingAgent)
    text = 'Dogecoin (DOGE) fell. An AI model and a bank were mentioned, as was NASDAQ: AAPL.'
    assert agent._extract_theme_mappings(SimpleNamespace(title='Dogecoin slides', full_text=text)) == []
    found = agent._extract_theme_mappings(SimpleNamespace(title='Bank stocks slide', full_text=text))
    assert [(entity['ticker'], entity['mention_count']) for entity in found] == [('XLF', 2), ('KBE', 2)]


@pytest.mark.parametrize(('name', 'ticker', 'owner', 'expected'), [
    ('BYD', 'BYD', ('Boyd Gaming Corporation', 'EQUITY'), None),
    ('IMF', 'IMF', ('Invesco Managed Futures Strategy ETF', 'ETF'), None),
    ('Ram', 'RAM', ('Roundhill T-REX 2x Long DRAM Daily Target ETF', 'ETF'), None),
    ('DOJ', 'DOJ', ('', 'ECNQUOTE'), None),
    ('Ford Motor', None, ('Forward Industries', 'EQUITY'), None),
    ('Zzq', None, ('Other Industries', 'EQUITY'), None),
    ('UBS', 'UBS', ('UBS Group AG', 'EQUITY'), 'UBS'),
    ('BBVA', 'BBVA', ('Banco Bilbao Vizcaya Argentaria, S.A.', 'EQUITY'), 'BBVA'),
    ('Brookfield', 'BAM', ('Brookfield Asset Management Ltd.', 'EQUITY'), 'BAM'),
    ('Google', 'GOOGL', ('', ''), 'GOOGL'),
])
def test_a_ticker_has_to_belong_to_the_company(monkeypatch, name, ticker, owner, expected):
    agent = EntityMappingAgent.__new__(EntityMappingAgent)
    agent._ticker_cache = {}
    symbol = ticker or name.upper()
    monkeypatch.setattr(EntityMappingAgent, '_symbol_owners', {symbol: owner})
    monkeypatch.setattr(agent, '_verify_ticker_online', lambda symbol: True)
    assert agent._normalize_ticker(name, ticker) == expected
    agent._ticker_cache = {}
    if expected is None:
        assert agent._find_ticker_by_company_name(name) is None


@pytest.mark.parametrize(('name', 'ticker', 'expected'), [
    ('Airbus', 'AIR', 'AIR.PA'), ('AAR', 'AIR', 'AIR'), ('Google', 'GOOG', 'GOOG'),
])
def test_a_foreign_company_gets_its_home_listing(monkeypatch, name, ticker, expected):
    agent = EntityMappingAgent.__new__(EntityMappingAgent)
    agent._ticker_cache = {}
    owners = {'AIR': ('AAR Corp.', 'EQUITY'), 'AIR.PA': ('Airbus SE', 'EQUITY'),
              'GOOG': ('Alphabet Inc.', 'EQUITY')}
    monkeypatch.setattr(EntityMappingAgent, 'KNOWN_TICKERS', frozenset())
    monkeypatch.setattr(EntityMappingAgent, '_symbol_owners', owners)
    monkeypatch.setattr(agent, '_verify_ticker_online', lambda symbol: symbol in owners)
    assert agent._normalize_ticker(name, ticker) == expected


@pytest.mark.parametrize(('name', 'ticker', 'expected'), [
    ('BYD', 'BYD', None), ('Brookfield', 'BAM', 'BAM'),
])
def test_an_outage_does_not_let_a_repeated_name_pass_as_ticker(monkeypatch, name, ticker, expected):
    agent = EntityMappingAgent.__new__(EntityMappingAgent)
    agent._ticker_cache = {}
    monkeypatch.setattr(EntityMappingAgent, '_symbol_owners', {})
    monkeypatch.setattr(agent, '_verify_ticker_online', lambda symbol: None)
    assert agent._normalize_ticker(name, ticker) == expected


def test_sharpe_ratio_is_annualised_by_horizon(monkeypatch):
    def sharpe(horizon):
        predictions = [
            SimpleNamespace(direction_probabilities={'up': 1.0}, expected_return={},
                            actual_return=1.0 + i, horizon=horizon)
            for i in range(6)
        ]
        monkeypatch.setattr(
            'src.agents.model_performance_monitor.predictions_with_outcomes',
            lambda *_, **__: predictions,
        )
        return ModelPerformanceMonitor(MagicMock()).calculate_accuracy_metrics('m')['sharpe_ratio']

    assert sharpe('1d') == pytest.approx(sharpe('20d') * np.sqrt(20))


def test_power_law_decay_halves_at_the_half_life():
    agent = SignalDecayAgent()
    half_life_hours = agent.EVENT_HALF_LIVES['default'] * 24
    assert agent.calculate_decay(1.0, half_life_hours, 'default', 'power_law') == pytest.approx(0.5)


def test_live_score_follows_the_rule_of_the_final_score(monkeypatch):
    bars = pd.DataFrame(
        {'Close': [100.0, 100.0], 'High': [100.0, 100.0], 'Low': [100.0, 100.0]},
        index=pd.DatetimeIndex(['2026-01-05', '2026-01-06'], tz='UTC'),
    )
    service = PredictionPerformanceService()
    service.market_data = MagicMock()
    service.market_data.get_live_price.return_value = {'price': 100.5}
    service.market_data.get_historical_data.return_value = bars
    prediction = SimpleNamespace(
        created_at=datetime(2026, 1, 6, 12, tzinfo=UTC),
        direction_probabilities={'up': 0.7, 'down': 0.3}, expected_return={},
    )
    result = service.get_prediction_performance(prediction, SimpleNamespace(entity_id='AAPL'))
    assert result['total_return_pct'] == pytest.approx(0.5)
    assert result['is_correct'] is True


def test_regime_trend_uses_a_real_200_day_average(monkeypatch):
    from src.agents import regime_detection_agent as regime

    days = pd.bdate_range(end='2026-01-09', periods=400)
    falling = pd.DataFrame({'Close': np.linspace(600.0, 400.0, len(days))}, index=days)
    requested = []

    def history(symbol, period='1mo', interval='1d'):
        requested.append(period)
        return falling

    monkeypatch.setattr(regime.market_data_provider, 'get_historical_data', history)
    indicators = regime.RegimeDetectionAgent(MagicMock())._fetch_market_data()
    assert requested[0] == '2y'
    assert indicators['spy_ma200'] > indicators['spy_price'] * 1.05
    assert indicators['breadth'] == -1.0
