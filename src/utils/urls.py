"""Validation for externally supplied links shown in the dashboard."""
from urllib.parse import urlsplit


def public_web_link(value: str | None) -> str | None:
    """Return a navigable HTTP(S) URL, or None for invalid article links."""
    if not value or "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None:
            return value
    except ValueError:
        pass
    return None
