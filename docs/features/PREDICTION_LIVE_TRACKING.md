# Prediction Live Performance Tracking

**Last updated:** 2027-01-01

## Overview

The system automatically validates every prediction against real market data and shows its performance live.

## Features

### 1. Live Return Tracking
- **Return since prediction**: Shows the actual price movement since the prediction was made
- **24h return**: Current 24-hour performance
- **Real-time price**: Current live price of the asset

### 2. Strategy Validation
The system automatically checks whether the recommended strategy would have worked:
- ✅ **BUY worked**: UP prediction with a positive return
- ❌ **BUY failed**: UP prediction with a negative return
- ✅ **SELL/SHORT worked**: DOWN prediction with a negative return
- ❌ **SELL/SHORT failed**: DOWN prediction with a positive return
- ⚪ **FLAT predicted**: FLAT prediction

### 3. Extended Metrics
- **Entry Price**: Price at the time of the prediction
- **Current Price**: Current live price
- **High/Low Since Entry**: Highest/lowest price since the prediction
- **Volatility**: Price volatility during the prediction period
- **Days Active**: Number of days since the prediction

### 4. Accuracy Tracking
- **Predicted Direction**: What was predicted (UP/DOWN/FLAT)
- **Actual Direction**: What actually happened
- **Accuracy Status**: ✅ Correct or ❌ Wrong

## Technical Details

### PredictionPerformanceService

The service ([prediction_performance_service.py](../../src/services/prediction_performance_service.py)) provides:

```python
from src.services import prediction_performance_service

# Performance of a single prediction
performance = prediction_performance_service.get_prediction_performance(
    prediction=pred,
    entity=entity
)

# Batch performance for several predictions
batch_results = prediction_performance_service.get_batch_performance(
    predictions=pred_list,
    db_session=db
)

# Overall accuracy statistics
stats = prediction_performance_service.get_prediction_accuracy_stats(
    predictions=pred_list,
    db_session=db
)
```

### Data Sources

- **Market data**: Yahoo Finance via the `yfinance` library
- **Historical prices**: OHLCV data since the time of the prediction
- **Live prices**: Real-time quote data

### Caching

The MarketDataProvider caches price data for 60 seconds (default) and falls back to data up to 1 hour old when the API fails.

## UI Integration

### Predictions Table

Columns in the predictions overview:
1. **📊 Live Return**: Return since the prediction (color-coded)
2. **✓/✗ Result**: Whether the buy/sell would have worked
   Once the horizon has ended, both columns show the final values; the details keep the live return
3. **📈 24h**: 24-hour performance

### Detail Modal

Extended prediction details with:
- Live performance card (Return, Strategy Result, 24h, Days Active)
- Price details (Entry, Current, Change, High/Low)
- Accuracy analysis (Predicted vs Actual Direction)

## Error Handling

- **No market data available**: Shows "N/A" instead of an error
- **API error**: Uses cached data when available
- **Ticker not found**: Logs a warning, does not block the UI
- **Market closed**: Uses the last available closing price

## Performance Considerations

- **API rate limits**: yfinance has no official rate limit documentation, so use it sparingly
- **Caching**: Reduces API calls considerably
- **Batch processing**: Process several predictions at once where possible
- **Async loading**: The UI shows "⏳ Loading..." while data is being loaded

## Future Enhancements

Possible future features:
- [ ] Chart overlay with prediction markers
- [ ] Historical performance tracking over time
- [ ] Correlation analysis of confidence vs actual return
- [ ] Automatic alerts on large deviations
- [ ] Portfolio simulation based on predictions
- [ ] Export of performance reports

## Example Output

```python
{
    'ticker': 'AAPL',
    'current_price': 182.45,
    'prediction_price': 180.00,
    'prediction_date': datetime(2026, 1, 20),
    'total_return_pct': 1.36,
    'return_24h_pct': 0.42,
    'predicted_direction': 'up',
    'actual_direction': 'up',
    'is_correct': True,
    'strategy_result': '✅ BUY worked',
    'days_since_prediction': 3,
    'high_since_prediction': 183.50,
    'low_since_prediction': 179.20,
    'volatility': 1.24,
    'timestamp': datetime(2026, 1, 23, 15, 30)
}
```

## Testing

To test the functionality:

1. **Start the dashboard**: `python scripts/runtime/run_dashboard.py`
2. **Open the Predictions tab**: Navigate to "Predictions"
3. **Check the live data**: The table shows live performance automatically
4. **Open the details**: Click "Details" for extended performance metrics

## Known Limitations

- **US markets only**: yfinance focuses on US exchanges (NYSE, NASDAQ)
- **Delayed data**: Some data can be delayed by 15-20 minutes
- **Weekends/holidays**: No real-time updates while markets are closed
- **API stability**: yfinance is an unofficial API wrapper

## Dependencies

This feature uses `yfinance`, `pandas` and `tenacity` (retry logic). The pinned versions are in [`requirements.txt`](../../requirements.txt).
