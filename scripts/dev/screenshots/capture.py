"""Take a picture of tabs of the dashboard with a headless Chromium.

capture.py URL DIRECTORY TAB[,TAB...] writes DIRECTORY/<version>-<tab>.png.
"""
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from websockets.sync.client import connect

from src.config.settings import VERSION

WIDTH, HEIGHT, SCALE = 1600, 1000, 1.25
QUIET_CHECKS, MAX_CHECKS, CHECK_SECONDS = 7, 80, 0.5
EXTRA_SECONDS = {"graph": 8}  # the 3D view keeps moving after the callbacks
CHARTS = {"active_tab": "tab-1", "tabs": [
    {"id": f"tab-{number}", "symbol": symbol, "timeframe": "6mo", "chart_type": "candlestick",
     "show_volume": True, "show_ma": True}
    for number, symbol in enumerate(["NWRB", "AURS", "HLXM"], 1)]}
# Headless pages count as hidden, which stops the refresh; the charts come from the browser's storage
PREPARE = f"""
Object.defineProperty(document, 'hidden', {{get: () => false}});
if (location.protocol === 'http:') {{
    localStorage.setItem('chart-tabs-store', {json.dumps(json.dumps(CHARTS))});
    localStorage.setItem('chart-tabs-store-timestamp', Date.now());
}}"""
IDLE = "!!document.querySelector('#tabs .active') && !document.title.includes('Updating')"


class Page:
    """A page of the browser, controlled through the DevTools protocol."""

    def __init__(self, socket):
        self.socket, self.number, self.errors = socket, 0, []

    def call(self, method: str, **params) -> dict:
        self.number += 1
        self.socket.send(json.dumps({"id": self.number, "method": method, "params": params}))
        while True:
            message = json.loads(self.socket.recv(timeout=60))
            if message.get("method") == "Runtime.exceptionThrown":
                self.errors.append(message["params"]["exceptionDetails"].get("exception", {}).get("description", "?"))
            if message.get("id") == self.number:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message["result"]

    def evaluate(self, expression: str):
        return self.call("Runtime.evaluate", expression=expression, returnByValue=True)["result"].get("value")


def capture(port: str, url: str, directory: Path, tab: str) -> bool:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
    with urllib.request.urlopen(request) as reply:
        address = json.load(reply)["webSocketDebuggerUrl"]
    with connect(address, max_size=None) as socket:
        return photograph(Page(socket), url, directory, tab)


def photograph(page: Page, url: str, directory: Path, tab: str) -> bool:
    page.call("Runtime.enable")
    page.call("Page.enable")
    page.call("Emulation.setDeviceMetricsOverride", width=WIDTH, height=HEIGHT, deviceScaleFactor=SCALE, mobile=False)
    page.call("Page.addScriptToEvaluateOnNewDocument", source=PREPARE)
    page.call("Page.navigate", url=f"{url}/#{tab}")
    quiet = 0
    for _ in range(MAX_CHECKS):
        time.sleep(CHECK_SECONDS)
        quiet = quiet + 1 if page.evaluate(IDLE) else 0
        if quiet >= QUIET_CHECKS:
            break
    time.sleep(EXTRA_SECONDS.get(tab, 0))
    picture = base64.b64decode(page.call("Page.captureScreenshot")["data"])
    (directory / f"{VERSION}-{tab}.png").write_bytes(picture)
    settled = quiet >= QUIET_CHECKS
    print(f"{tab}: {'done' if settled else 'still loading'}", *page.errors[:3], sep="\n  ")
    return settled and not page.errors


def main() -> None:
    url, directory, tabs = sys.argv[1], Path(sys.argv[2]), sys.argv[3].split(",")
    program = next(filter(None, map(shutil.which, ("chromium", "chromium-browser", "google-chrome"))), None)
    if not program:
        raise SystemExit("Chromium not found")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile, tempfile.TemporaryFile("w+") as log:
        browser = subprocess.Popen([
            program, "--headless=new", "--remote-debugging-port=0", "--hide-scrollbars", "--no-first-run",
            "--enable-unsafe-swiftshader", f"--user-data-dir={profile}",
            # A mouse, as headless browsers otherwise get the layout for touch screens
            "--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4",
            "about:blank"], stderr=log)
        try:
            port_file = Path(profile, "DevToolsActivePort")
            for _ in range(100):
                if port_file.exists() and (found := re.match(r"\d+\n", port_file.read_text())):
                    break
                time.sleep(0.1)
            else:
                log.seek(0)
                raise SystemExit(f"Chromium did not start\n{log.read()[-2000:]}")
            with ThreadPoolExecutor(5) as pool:
                good = list(pool.map(lambda tab: capture(found[0].strip(), url, directory, tab), tabs))
        finally:
            browser.terminate()
            browser.wait()
    if not all(good):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
