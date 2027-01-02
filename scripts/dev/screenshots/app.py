"""Run the dashboard with invented prices, for scripts/dev/render_screenshots.sh."""
import logging
import sys

import prices

from src.services.market_data import market_data

market_data.get_historical_data = prices.history
market_data.get_intraday_data = lambda symbol, days=1: prices.history(symbol)
market_data.get_live_price = prices.quote
market_data.get_earnings = lambda symbol: None if (e := prices.earnings(symbol)) is None else e.dropna()
market_data.known_earnings = lambda symbol: (prices.earnings(symbol), True)
market_data.find_symbols = lambda query: []
market_data.find_symbol = lambda text: None
market_data.warm_up = lambda *args, **kwargs: None

from src.gui.tabs.statistics import stocks

stocks._load_index_constituents = lambda: {
    "Demo 100": {"index_symbol": "^DEMO100", "top_stocks": list(prices.COMPANIES)},
    "Demo Tech": {"index_symbol": "^DEMOTECH", "top_stocks": list(prices.COMPANIES)[:6]},
}

from src.gui.app import app

logging.getLogger("werkzeug").setLevel(logging.ERROR)
app.run(debug=False, host="127.0.0.1", port=int(sys.argv[1]))
