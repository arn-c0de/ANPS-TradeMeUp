"""Directional sanity of the prediction heuristic.

The heuristic used to add ``impact_score`` to the bullish side, which made
impact act as a bullish signal rather than a magnitude. The result was that no
combination of inputs could produce a negative expected return, and the higher
the impact the harder it became to call a fall - exactly backwards for the
articles that matter most. These tests pin the direction down.
"""
import numpy as np
import pytest

from src.agents.prediction_agent import PredictionAgent


@pytest.fixture(scope="module")
def agent():
    # No trained model on disk, so this exercises the heuristic path - which
    # is the path that actually runs in production until a model is trained.
    return PredictionAgent()


def features(impact=0.5, sentiment=0.0, surprise_direction=0, surprise_magnitude=0.0):
    return {
        'impact_score': impact,
        'sentiment_overall': sentiment,
        'surprise_direction': surprise_direction,
        'surprise_magnitude': surprise_magnitude,
    }


def test_negative_sentiment_predicts_a_fall(agent):
    result = agent._predict_with_heuristics(
        features(impact=0.9, sentiment=-0.8), '5d'
    )

    probabilities = result['direction_probabilities']
    assert probabilities['down'] > probabilities['up']
    assert result['expected_return']['mean'] < 0


def test_positive_sentiment_predicts_a_rise(agent):
    result = agent._predict_with_heuristics(
        features(impact=0.9, sentiment=0.8), '5d'
    )

    probabilities = result['direction_probabilities']
    assert probabilities['up'] > probabilities['down']
    assert result['expected_return']['mean'] > 0


def test_impact_sets_magnitude_not_direction(agent):
    """Raising impact must not move a bearish call towards bullish."""
    low = agent._predict_with_heuristics(features(impact=0.4, sentiment=-0.6), '5d')
    high = agent._predict_with_heuristics(features(impact=1.0, sentiment=-0.6), '5d')

    # Still bearish at both ends...
    assert low['expected_return']['mean'] < 0
    assert high['expected_return']['mean'] < 0
    # ...and more so where the news matters more.
    assert high['expected_return']['mean'] < low['expected_return']['mean']


def test_no_directional_signal_stays_balanced(agent):
    result = agent._predict_with_heuristics(features(impact=0.9, sentiment=0.0), '5d')

    probabilities = result['direction_probabilities']
    assert probabilities['up'] == pytest.approx(probabilities['down'], abs=1e-9)
    assert result['expected_return']['mean'] == pytest.approx(0.0, abs=1e-9)


def test_surprise_direction_breaks_a_sentiment_tie(agent):
    downside = agent._predict_with_heuristics(
        features(impact=0.8, sentiment=0.0, surprise_direction=-1, surprise_magnitude=1.0),
        '5d',
    )
    upside = agent._predict_with_heuristics(
        features(impact=0.8, sentiment=0.0, surprise_direction=1, surprise_magnitude=1.0),
        '5d',
    )

    assert downside['expected_return']['mean'] < 0
    assert upside['expected_return']['mean'] > 0


def test_sign_of_expected_return_tracks_sentiment_across_the_grid(agent):
    """The defect was global, so assert the property globally."""
    for impact in np.linspace(0.4, 1.0, 13):
        for sentiment in np.linspace(-1.0, 1.0, 21):
            result = agent._predict_with_heuristics(
                features(impact=impact, sentiment=sentiment), '5d'
            )
            mean = result['expected_return']['mean']

            if sentiment < -0.05:
                assert mean < 0, f"impact={impact:.2f} sentiment={sentiment:.2f}"
            elif sentiment > 0.05:
                assert mean > 0, f"impact={impact:.2f} sentiment={sentiment:.2f}"


def test_probabilities_stay_a_distribution(agent):
    for impact in (0.0, 0.4, 1.0):
        for sentiment in (-1.0, -0.3, 0.0, 0.3, 1.0):
            probabilities = agent._predict_with_heuristics(
                features(impact=impact, sentiment=sentiment), '5d'
            )['direction_probabilities']

            assert sum(probabilities.values()) == pytest.approx(1.0)
            assert all(0.0 <= p <= 1.0 for p in probabilities.values())


def test_undecided_model_implies_no_move(agent):
    """A model with no edge must not imply a positive return."""
    agent_with_model = PredictionAgent()

    class _UndecidedModel:
        classes_ = ['down', 'flat', 'up']

        def predict_proba(self, X):
            return np.array([[1 / 3, 1 / 3, 1 / 3]])

    agent_with_model.models = {'5d': _UndecidedModel()}

    from src.ml.feature_engineering import FeatureEngineer

    result = agent_with_model._predict_with_model(
        features(impact=0.8, sentiment=0.0),
        FeatureEngineer(None),
        '5d',
    )

    assert result['source'] == 'model'
    assert result['expected_return']['mean'] == pytest.approx(0.0, abs=1e-9)


def test_distribution_follows_the_volatility_of_the_ticker(agent):
    """A bond fund and a chip maker got the same move from the same news."""
    signal = features(impact=0.8, sentiment=0.6)
    unknown, bond, chip = (
        agent._predict_with_heuristics({**signal, 'daily_volatility': volatility}, '5d')
        for volatility in (0.0, 0.003, 0.06)
    )
    assert unknown['expected_return']['sigma'] == pytest.approx(0.018 * 5 ** 0.5)
    assert bond['expected_return']['sigma'] == pytest.approx(0.003 * 5 ** 0.5)
    assert bond['expected_return']['mean'] < unknown['expected_return']['mean'] \
        < chip['expected_return']['mean']
    # "Flat" is measured in the ticker's own volatility: the same news gives
    # both the same chances, inside bands of very different width
    assert bond['direction_probabilities']['flat'] == pytest.approx(
        chip['direction_probabilities']['flat'])
    assert chip['expected_return']['flat_band'] == pytest.approx(
        20 * bond['expected_return']['flat_band'])


def test_price_features_ignore_bars_after_the_prediction(monkeypatch):
    from datetime import UTC, datetime

    import pandas as pd

    from src.ml.feature_engineering import FeatureEngineer

    # Seconds, as yfinance delivers them
    index = pd.date_range('2026-03-02', periods=60, freq='D', tz='America/New_York', unit='s')
    closes = [100.0 * 1.01 ** (i % 2) for i in range(60)]
    as_of = datetime(2026, 4, 20, 15, 30, 1, 123456, tzinfo=UTC)

    def price_features(values):
        monkeypatch.setattr('src.ml.feature_engineering.market_data.get_historical_data',
                            lambda *_, **__: pd.DataFrame({'Close': values}, index=index))
        return FeatureEngineer(None)._price_features('X', as_of)

    before = price_features(closes)
    assert before['daily_volatility'] == pytest.approx(0.01, rel=0.02)
    # April 20 is still trading at that time, so its bar counts as the future
    first_open = list(index.strftime('%m-%d')).index('04-20')
    assert price_features(closes[:first_open] + [500.0] * (60 - first_open)) == before
    assert price_features([None] * 50 + closes[50:])['daily_volatility'] == 0.0


def test_confidence_is_the_chance_of_the_call_being_right(agent):
    clear = agent._predict_with_heuristics(features(impact=0.8, sentiment=0.8), '5d')
    weak = agent._predict_with_heuristics(features(impact=0.3, sentiment=0.4), '5d')
    none = agent._predict_with_heuristics(features(impact=0.9, sentiment=0.0), '5d')

    # A clear signal has to be able to pass the 0.55 the simulator asks for
    assert clear['confidence'] > 0.6
    assert 0.5 < weak['confidence'] < 0.55
    # Without a signal the call is "flat", which is right about one time in three
    assert none['direction_probabilities']['flat'] == max(none['direction_probabilities'].values())
    assert none['confidence'] < 0.5
    # A longer horizon claims less, but an even call stays even
    assert agent._predict_with_heuristics(features(impact=0.8, sentiment=0.8), '20d')['confidence'] \
        < clear['confidence']
    assert agent._horizon_adjusted_confidence(0.5, '20d') == 0.5


def test_confidence_treats_both_directions_alike(agent):
    up = agent._predict_with_heuristics(features(impact=0.7, sentiment=0.6), '5d')
    down = agent._predict_with_heuristics(features(impact=0.7, sentiment=-0.6), '5d')
    assert up['confidence'] == pytest.approx(down['confidence'])
