import json
import os
import re
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlparse

from src.config.settings import settings

_MASK = "[REDACTED]"
_URL_ESCAPE = re.compile(r"%[0-9A-F]{2}")
_URL_USERINFO = re.compile(r"""(\b[a-z][a-z0-9+.-]*://)[^/@\s<>"']+@""", re.IGNORECASE)
_AUTH_HEADER = re.compile(
    r"""(\b(?:proxy[-_]?)?authorization["']?\s*[:=]\s*)["']?"""
    r"""(?:bearer|basic|token|apikey|negotiate|ntlm)\s+[^\s"',;}\]]+""",
    re.IGNORECASE,
)
_COOKIE_HEADER = re.compile(r"""(\b(?:set[-_])?cookie["']?[ \t]*:[ \t]*)[^\r\n]+""", re.IGNORECASE)
_CREDENTIAL_NAME = (
    r"(?:[a-z][a-z0-9]*[-_])?(?:api[-_]?key|password|passwd|secret(?:[-_]?key)?|"
    r"(?:(?:access|refresh|reset|session|id)[-_]?)?token|client[-_]?secret|authorization|cookie|set[-_]cookie)"
)
_CREDENTIAL_KEY = re.compile(_CREDENTIAL_NAME, re.IGNORECASE)
_CREDENTIAL = re.compile(
    rf"""(\b{_CREDENTIAL_NAME}["']?\s*[:=]\s*)"""
    r"""(?:\[REDACTED\]|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;&}\]]+)""",
    re.IGNORECASE,
)
_ENCODED_QUERY_FIELD = re.compile(r"""([?&;])([a-z0-9_+%-]*%[a-z0-9_+%-]*)=[^&#;\s"'<>]*""", re.IGNORECASE)


def _redact_encoded_query_field(match: re.Match[str]) -> str:
    separator, name = match.groups()
    if _CREDENTIAL_KEY.fullmatch(unquote_plus(name)):
        return f"{separator}{name}={_MASK}"
    return match[0]


def _configured_secrets() -> set[str]:
    secrets = {
        settings.secret_key, settings.openai_api_key, settings.anthropic_api_key,
        settings.news_api_key, settings.alpha_vantage_key,
        settings.postgres_password.get_secret_value(),
        settings.api_postgres_password.get_secret_value(),
        settings.worker_postgres_password.get_secret_value(),
        settings.dashboard_postgres_password.get_secret_value(),
        settings.redis_password.get_secret_value(),
        os.environ.get("DASH_PASSWORD", ""),
    }
    urls = (
        settings.database_url, settings.redis_url, settings.openai_base_url, settings.ollama_base_url,
        *(os.environ.get(name, "") for name in (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
        )),
    )
    for url in urls:
        try:
            password = urlparse(url).password
        except ValueError:
            continue
        if password:
            secrets.add(unquote(password))
    return {secret for secret in secrets if secret}


def redact_text(value: str) -> str:
    """Mask credentials in formatted log messages and error details."""
    for secret in sorted(_configured_secrets(), key=len, reverse=True):
        variants = {secret, quote(secret, safe=""), quote_plus(secret), json.dumps(secret)[1:-1], repr(secret)[1:-1]}
        variants.update(_URL_ESCAPE.sub(lambda match: match[0].lower(), variant) for variant in tuple(variants))
        for variant in sorted(variants, key=len, reverse=True):
            if len(variant) >= 6:
                value = value.replace(variant, _MASK)
            else:
                value = re.sub(rf"(?<!\w){re.escape(variant)}(?!\w)", _MASK, value)
    value = _URL_USERINFO.sub(r"\1" + _MASK + "@", value)
    value = _AUTH_HEADER.sub(r"\1" + _MASK, value)
    value = _COOKIE_HEADER.sub(r"\1" + _MASK, value)
    value = _ENCODED_QUERY_FIELD.sub(_redact_encoded_query_field, value)
    return _CREDENTIAL.sub(r"\1" + _MASK, value).replace("\x00", "\\x00").encode(
        "utf-8", "replace").decode("utf-8")  # the database refuses half an emoji, and then the whole batch of logs


def redact_log_details(value, *, depth: int = 0):
    """Sanitize credentials nested inside structured log details."""
    if isinstance(value, str):
        return redact_text(value)
    if depth >= 12:
        return _MASK
    if isinstance(value, dict):
        details = {}
        for key, item in value.items():
            name = str(key)
            normalized = name.lower().replace("-", "_")
            sensitive = normalized in {"token", "authorization", "cookie", "set_cookie"} or normalized.endswith(
                ("_token", "_password", "_secret", "_key")
            ) or _CREDENTIAL_KEY.fullmatch(name)
            details[redact_text(name)] = _MASK if sensitive else redact_log_details(item, depth=depth + 1)
        return details
    if isinstance(value, (list, tuple)):
        return [redact_log_details(item, depth=depth + 1) for item in value]
    return value


def redact_url(url: str) -> str:
    """Return a redacted display for a URL: scheme://hostname if available, 'SET' if present but host not parsable, or 'NOT SET' if falsy."""
    if not url:
        return "NOT SET"
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        scheme = parsed.scheme or ""
        if host:
            return f"{scheme}://{host}" if scheme else host
        return "SET"
    except Exception:
        return "SET"


def set_status(value) -> str:
    """Return 'SET' if value is truthy, otherwise 'NOT SET'."""
    return "SET" if value else "NOT SET"
