"""Dropdown options used by more than one GUI component."""

CHART_TIMEFRAME_OPTIONS = [
    {"label": "1 Day (1min)", "value": "1d_1m"},
    {"label": "5 Days (5min)", "value": "5d_5m"},
    {"label": "1 Month", "value": "1mo"},
    {"label": "3 Months", "value": "3mo"},
    {"label": "6 Months", "value": "6mo"},
    {"label": "1 Year", "value": "1y"},
    {"label": "2 Years", "value": "2y"},
    {"label": "5 Years", "value": "5y"},
]

CHART_TYPE_OPTIONS = [
    {"label": "📊 Candlestick", "value": "candlestick"},
    {"label": "📈 Line Chart", "value": "line"},
]

HORIZON_FILTER_OPTIONS = [
    {"label": "All", "value": "all"},
    {"label": "1 Day", "value": "1d"},
    {"label": "5 Days", "value": "5d"},
    {"label": "20 Days", "value": "20d"},
]

EXPORT_TIMERANGE_OPTIONS = [
    {"label": "All data (default)", "value": "all"},
    {"label": "Last 24 hours", "value": "1d"},
    {"label": "Last 7 days", "value": "7d"},
    {"label": "Last 30 days", "value": "30d"},
    {"label": "Last 90 days", "value": "90d"},
    {"label": "Custom range", "value": "custom"},
]
