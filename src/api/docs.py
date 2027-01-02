"""OpenAPI documentation served with integrity-checked browser assets."""
from base64 import b64encode
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.responses import HTMLResponse

router = APIRouter(include_in_schema=False)

_SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"
_SWAGGER_JS = f"{_SWAGGER}/swagger-ui-bundle.js"
_SWAGGER_CSS = f"{_SWAGGER}/swagger-ui.css"
_REDOC_JS = "https://cdn.jsdelivr.net/npm/redoc@3.5.0/bundles/redoc.standalone.js"
_INTEGRITY = {
    _SWAGGER_JS: "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+",
    _SWAGGER_CSS: "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc",
    _REDOC_JS: "sha384-TMQPFDjH2gQ6dm60e/+0G7pDvP0PcU4gm/CezzXOY2oUOn/JCugXuduWXQnMkYqJ",
}
_OAUTH_REDIRECT = "/docs/oauth2-redirect"


class _InlineScripts(HTMLParser):
    """Capture the source of the bare script elements in FastAPI's docs."""

    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []
        self._source: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and not attrs:
            self._source = []

    def handle_data(self, data: str) -> None:
        if self._source is not None:
            self._source.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._source is not None:
            self.scripts.append("".join(self._source))
            self._source = None


def _docs_path(request: Request, path: str) -> str:
    # FastAPI places these URLs in both HTML attributes and JavaScript strings.
    prefix = request.scope.get("root_path", "").strip("/")
    parts = (prefix, path.lstrip("/"))
    return quote("/" + "/".join(part for part in parts if part), safe="/%")


def _secure_docs(page: HTMLResponse, *, script_url: str | None = None) -> HTMLResponse:
    html = page.body.decode("utf-8")
    for url, digest in _INTEGRITY.items():
        html = html.replace(f'"{url}"', f'"{url}" integrity="{digest}" crossorigin="anonymous"')
    inline = _InlineScripts()
    # Browsers normalize line endings before computing CSP hashes.
    inline.feed(html.replace("\r\n", "\n").replace("\r", "\n"))
    inline.close()
    scripts = [script_url] if script_url else []
    for script in inline.scripts:
        digest = b64encode(sha256(script.encode("utf-8")).digest()).decode("ascii")
        scripts.append(f"'sha256-{digest}'")
    sources = " ".join(scripts) or "'none'"
    csp = f"base-uri 'none'; frame-ancestors 'none'; object-src 'none'; script-src-elem {sources}; script-src-attr 'none'"
    return HTMLResponse(html, headers={"Content-Security-Policy": csp})


@router.get("/docs", response_class=HTMLResponse)
def swagger_docs(request: Request) -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url=_docs_path(request, request.app.openapi_url),
        title=escape(f"{request.app.title} - Swagger UI"),
        swagger_js_url=_SWAGGER_JS,
        swagger_css_url=_SWAGGER_CSS,
        swagger_favicon_url="data:,",
        oauth2_redirect_url=_docs_path(request, _OAUTH_REDIRECT),
        swagger_ui_parameters={"validatorUrl": None},
    )
    return _secure_docs(page, script_url=_SWAGGER_JS)


@router.get(_OAUTH_REDIRECT, response_class=HTMLResponse)
def swagger_oauth_redirect() -> HTMLResponse:
    return _secure_docs(get_swagger_ui_oauth2_redirect_html())


@router.get("/redoc", response_class=HTMLResponse)
def redoc_docs(request: Request) -> HTMLResponse:
    page = get_redoc_html(
        openapi_url=_docs_path(request, request.app.openapi_url),
        title=escape(f"{request.app.title} - ReDoc"),
        redoc_js_url=_REDOC_JS,
        redoc_favicon_url="data:,",
        with_google_fonts=False,
    )
    return _secure_docs(page, script_url=_REDOC_JS)
