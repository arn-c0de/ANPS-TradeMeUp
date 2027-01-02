"""Lets a page notice that the dashboard behind it was updated.

A tab that stays open over an update keeps sending requests for the old callbacks.
Most of them fail on the server, so a click on "Start Auto" did nothing at all.
assets/page_version.js compares both values and offers to reload the page.
"""
import hashlib
from pathlib import Path

META_NAME = "app-version"
HEADER = "X-App-Version"


def code_version(root: Path) -> str:
    """Fingerprint of the code below a directory; a mere restart does not change it."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.suffix in {".py", ".js", ".css"}):
        digest.update(f"{path.relative_to(root)}\0".encode() + path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def send_version(server, version: str) -> None:
    """Add the version to every response of the server."""
    @server.after_request
    def add_version(response):
        response.headers[HEADER] = version
        return response
