"""Guards for values the Settings tab writes into .env.local.

The app reads .env.local on startup, so a newline smuggled through a Dash State
value would let a caller append arbitrary variables (DATABASE_URL, API keys).
"""

import pytest

from src.gui.tabs.settings import env_file as settings
from src.gui.tabs.settings.env_file import (
    LLM_MODELS,
    _env_bool,
    _validate_model_name,
    _validate_provider,
)

ENV_INJECTIONS = [
    "ollama\nDATABASE_URL=postgresql://attacker/db",
    "ollama\rANTHROPIC_API_KEY=stolen",
    "gpt-4o-mini\nOPENAI_BASE_URL=http://evil.test",
    "model\n\nSECRET_KEY=owned",
]


@pytest.mark.parametrize("provider", list(LLM_MODELS))
def test_known_providers_accepted(provider):
    assert _validate_provider(provider) == provider


@pytest.mark.parametrize("bad", ENV_INJECTIONS + ["", None, "bogus", "OLLAMA", []])
def test_unknown_providers_rejected(bad):
    with pytest.raises(ValueError):
        _validate_provider(bad)


@pytest.mark.parametrize(
    "model",
    [m["value"] for models in LLM_MODELS.values() for m in models],
)
def test_shipped_model_names_accepted(model):
    assert _validate_model_name(model) == model


@pytest.mark.parametrize("bad", ENV_INJECTIONS + ["", None, 42, "a" * 101, "has space", "model\n"])
def test_model_names_with_newlines_or_junk_rejected(bad):
    with pytest.raises(ValueError):
        _validate_model_name(bad)


@pytest.mark.parametrize(
    "raw,expected",
    [
        (True, "true"),
        (False, "false"),
        ("true", "true"),
        ("yes", "true"),
        ("False", "false"),
        (None, "false"),
        ([], "false"),
        (["x"], "true"),
        ("true\nDATABASE_URL=postgresql://attacker/db", "false"),
    ],
)
def test_env_bool_always_yields_a_bare_literal(raw, expected):
    result = _env_bool(raw)
    assert result == expected
    assert result in {"true", "false"}
    assert "\n" not in result and "\r" not in result


def test_settings_update_preserves_other_values(tmp_path, monkeypatch):
    path = tmp_path / ".env.local"
    path.write_text("# Existing settings\nOPENAI_MODEL='old\nvalue'\nSECRET_KEY=fixture only")
    monkeypatch.setattr(settings, "_env_local_path", lambda: path)

    settings._update_env_file({"OPENAI_MODEL": "gpt-4o-mini", "LLM_PROVIDER": "openai"})

    assert path.read_text() == (
        "# Existing settings\nOPENAI_MODEL=gpt-4o-mini\nSECRET_KEY=fixture only\nLLM_PROVIDER=openai\n"
    )


def test_saving_says_when_the_environment_wins(tmp_path, monkeypatch):
    path = tmp_path / ".env.local"
    monkeypatch.setattr(settings, "_env_local_path", lambda: path)

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    shown = str(settings._save_settings({"LLM_PROVIDER": "openai", "OPENAI_MODEL": "gpt-4o"}, ""))
    assert "Not saved" in shown and "LLM_PROVIDER=openai" in shown and "OPENAI_MODEL=gpt-4o" in shown
    assert not path.exists()

    for name in ("LLM_PROVIDER", "OPENAI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert "Settings saved" in str(settings._save_settings({"LLM_PROVIDER": "openai", "OPENAI_MODEL": "gpt-4o"}, ""))
    assert path.read_text() == "LLM_PROVIDER=openai\nOPENAI_MODEL=gpt-4o\n"
