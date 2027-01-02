"""Runtime entrypoint for the TradeMeUp dashboard."""

import gc
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from src.gui.access import dashboard_bind_host
from src.gui.app import app
from src.gui.tabs.portfolio import preload_prices
from src.gui.utils.page_load import preload_on_page_load
from src.utils.activity_logger import activity_logger

if __name__ == "__main__":
    host = dashboard_bind_host()

    # Initialize activity logger with startup message
    activity_logger.log_activity("Dashboard starting...", "INFO")
    activity_logger.log_activity("System ready for pipeline execution", "SUCCESS")
    activity_logger.log_activity("Waiting for user action...", "INFO")

    # Only here: importing the app, as tests do, must not ask Yahoo for prices
    preload_on_page_load(app.server, preload_prices)

    print("=" * 80)
    print(">> TradeMeUp Dashboard - AI Trading Intelligence")
    print("=" * 80)
    print("\n[DASHBOARD] Starting dashboard server...")
    print("[URL] Dashboard URL: http://localhost:8050")
    print(f"[URL] Listening on: {host}:8050")
    print("\n[INFO] Press CTRL+C to stop the server\n")
    print("=" * 80)

    # The modules and callbacks stay until the end. Without them, the garbage collector
    # has far less to search each time a callback reads thousands of rows
    gc.collect()
    gc.freeze()

    app.run(
        debug=False,
        use_debugger=False,
        host=host,
        port=8050,
        dev_tools_props_check=False  # Disable to reduce console warnings
    )
