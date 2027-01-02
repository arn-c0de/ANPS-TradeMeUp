"""Validation for externally supplied links shown in the dashboard."""
from urllib.parse import urlsplit


def public_web_link(value: str | None) -> str | None:
    """Return a navigable HTTP(S) URL, or None for invalid article links."""
    if not isinstance(value, str) or not value or "\\" in value or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
    ):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None and parsed.port != 0:
            return value
    except ValueError:
        pass
    return None
