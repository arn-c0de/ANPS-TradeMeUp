"""OpenAPI documentation served with integrity-checked browser assets."""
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


def _with_integrity(page: HTMLResponse) -> HTMLResponse:
    html = page.body.decode("utf-8")
    for url, digest in _INTEGRITY.items():
        html = html.replace(f'"{url}"', f'"{url}" integrity="{digest}" crossorigin="anonymous"')
    return HTMLResponse(html)


@router.get("/docs", response_class=HTMLResponse)
def swagger_docs(request: Request) -> HTMLResponse:
    prefix = request.scope.get("root_path", "").rstrip("/")
    return _with_integrity(get_swagger_ui_html(
        openapi_url=f"{prefix}{request.app.openapi_url}",
        title=f"{request.app.title} - Swagger UI",
        swagger_js_url=_SWAGGER_JS,
        swagger_css_url=_SWAGGER_CSS,
        swagger_favicon_url="data:,",
        oauth2_redirect_url=f"{prefix}{_OAUTH_REDIRECT}",
        swagger_ui_parameters={"validatorUrl": None},
    ))


@router.get(_OAUTH_REDIRECT, response_class=HTMLResponse)
def swagger_oauth_redirect() -> HTMLResponse:
    return get_swagger_ui_oauth2_redirect_html()


@router.get("/redoc", response_class=HTMLResponse)
def redoc_docs(request: Request) -> HTMLResponse:
    prefix = request.scope.get("root_path", "").rstrip("/")
    return _with_integrity(get_redoc_html(
        openapi_url=f"{prefix}{request.app.openapi_url}",
        title=f"{request.app.title} - ReDoc",
        redoc_js_url=_REDOC_JS,
        redoc_favicon_url="data:,",
        with_google_fonts=False,
    ))
