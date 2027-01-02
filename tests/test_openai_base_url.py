import pytest

from src.services.llm_service import DEFAULT_OPENAI_BASE_URL, normalize_openai_base_url


def test_normalize_openai_base_url_uses_default_for_empty_values():
    assert normalize_openai_base_url("") == DEFAULT_OPENAI_BASE_URL
    assert normalize_openai_base_url(None) == DEFAULT_OPENAI_BASE_URL
    assert normalize_openai_base_url("   ") == DEFAULT_OPENAI_BASE_URL


@pytest.mark.parametrize("endpoint", [
    "api.openai.com/v1", "https://user:password@example.test/v1",
    "https://example.test/v1?foo=bar", "https://example.test/v1#fragment",
    "http://example.test/v1", "https://example.test:invalid/v1",
])
def test_normalize_openai_base_url_rejects_invalid_endpoints(endpoint):
    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        normalize_openai_base_url(endpoint)


def test_normalize_openai_base_url_accepts_valid_https_endpoint():
    assert (
        normalize_openai_base_url("https://example-proxy.local/v1")
        == "https://example-proxy.local/v1"
    )


def test_normalize_openai_base_url_accepts_local_development_endpoint():
    assert normalize_openai_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"
