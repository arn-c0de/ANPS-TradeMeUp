"""Request guards for the administrative dashboard."""
import os
from collections.abc import Sequence
from hmac import compare_digest
from urllib.parse import urlsplit

from flask import abort, request
from werkzeug.datastructures import WWWAuthenticate

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
MAX_IMPORT_BYTES = 200 * 1024 * 1024
MAX_DASHBOARD_REQUEST_BYTES = ((MAX_IMPORT_BYTES + 2) // 3) * 4 + 1024 * 1024
_EXPORT_SCRIPT = "https://cdnjs.cloudflare.com/ajax/libs/html2canvas/1.4.1/html2canvas.min.js"


def protect_dashboard(server, *, inline_script_hashes: Sequence[str] = ()):
    """Allow local access and require credentials for configured remote origins."""
    origins = frozenset(os.getenv("DASH_ALLOWED_ORIGINS", "").split())
    password = os.getenv("DASH_PASSWORD", "")
    if origins and not password:
        raise ValueError("DASH_ALLOWED_ORIGINS requires DASH_PASSWORD")

    # A client in the network can claim the host "localhost", so the host check is no protection there
    if os.getenv("DASH_PUBLISHED_ON", "127.0.0.1") not in (*LOOPBACK_HOSTS, "::1") and not password:
        raise ValueError("Publishing the dashboard in the network (HTTPS_BIND) requires DASH_PASSWORD")
    # Behind the proxy of docker-compose.yml, which accepts only HTTPS
    https_proxy = os.getenv("DASH_HTTPS_PROXY") == "1"

    trusted_hosts = list(LOOPBACK_HOSTS)
    for origin in origins:
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or origin != f"https://{parsed.netloc}"
        ):
            raise ValueError("DASH_ALLOWED_ORIGINS must contain HTTPS origins")
        host = parsed.hostname
        trusted_hosts.append(f"[{host}]" if ":" in host else host)

    server.config["TRUSTED_HOSTS"] = trusted_hosts
    server.config["MAX_CONTENT_LENGTH"] = MAX_DASHBOARD_REQUEST_BYTES
    csp = "base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'"
    # The plotting libraries compile functions at runtime. Restrict script elements and event attributes.
    script_sources = " ".join(("'self'", _EXPORT_SCRIPT, *inline_script_hashes))
    html_csp = f"{csp}; script-src-elem {script_sources}; script-src-attr 'none'"

    @server.after_request
    def set_security_headers(response):
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = html_csp if response.mimetype == "text/html" else csp
        static_asset = request.path.startswith(("/assets/", "/_dash-component-suites/"))
        if not static_asset or response.status_code not in (200, 206, 304):
            response.headers["Cache-Control"] = "no-store"
        else:
            response.cache_control.public = False
            response.cache_control.private = True
        return response

    @server.before_request
    def authorize_dashboard():
        if password:
            auth = request.authorization
            if (
                auth is None
                or auth.type != "basic"
                or auth.username != "admin"
                or not compare_digest((auth.password or "").encode(), password.encode())
            ):
                abort(401, www_authenticate=WWWAuthenticate("basic", {"realm": "TradeMeUp"}))

        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            host = urlsplit(request.host_url).hostname
            if host in {"localhost", "127.0.0.1", "::1"}:
                own = f"https://{request.host}" if https_proxy else request.host_url.rstrip("/")
                if origin == own:
                    return
            if origin not in origins or urlsplit(origin).netloc != request.host:
                abort(403)


def dashboard_bind_host() -> str:
    """Reject accidental public binding when running directly on the host."""
    host = os.getenv("DASH_HOST", "127.0.0.1")
    if (
        host not in (*LOOPBACK_HOSTS, "::1")
        and os.getenv("TRADEMEUP_CONTAINER") != "1"
        and not os.getenv("DASH_PASSWORD")
    ):
        raise ValueError("A non-loopback DASH_HOST requires DASH_PASSWORD")
    return host
