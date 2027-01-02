"""Settings tab: validated values in .env.local."""

import logging
import os
import re
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import dash_bootstrap_components as dbc
from dash import html
from dotenv.parser import parse_stream

from src.config.settings import Settings
from src.config.settings import settings as _settings
from src.utils.redact import redact_text

from .layout import LLM_MODELS

logger = logging.getLogger(__name__)


def _env_local_path():
    return Path(__file__).resolve().parents[4] / ".env.local"


# Values written into .env.local come from Dash State, which a client controls
# freely. A newline would let a caller append arbitrary variables (DATABASE_URL,
# API keys) to the file the app reads on startup, so validate before writing.
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,100}$")


def _validate_provider(provider):
    """Return provider if it is one of the known LLM providers, else raise."""
    if not isinstance(provider, str) or provider not in LLM_MODELS:
        raise ValueError(f"Unknown LLM provider: {provider!r}")
    return provider


def _validate_model_name(model):
    """Return model if it is a plausible model identifier, else raise."""
    if not isinstance(model, str) or not _MODEL_NAME_RE.fullmatch(model):
        raise ValueError(f"Invalid model name: {model!r}")
    return model


def _env_bool(value) -> str:
    """Coerce any GUI value to the literal 'true'/'false' written into .env.local."""
    if isinstance(value, str):
        return "true" if value.strip().lower() in {"1", "true", "yes", "on"} else "false"
    return "true" if bool(value) else "false"


def _current_settings() -> Settings:
    """The values a program started now would get, including those just saved."""
    try:
        return Settings()
    except ValueError:  # an invalid value in the file must not empty the tab
        return _settings


def _save_settings(updates: dict[str, str], what: str) -> dbc.Alert:
    """Write settings to .env.local, or say what to change where that file has no effect."""
    # Environment variables win over the file. In Docker they all come from .env on
    # the host, and the worker is another container that never sees the file.
    fixed = {name.upper() for name in os.environ} & set(updates)
    if fixed:
        return dbc.Alert([
            html.Strong("Not saved: this installation takes its settings from .env."),
            html.P("Put these lines into the file .env of the project and run ./run.sh restart. "
                   "A pipeline started with \"Start Auto\" has to be started again after that.", className="small mb-2"),
            html.Pre("\n".join(f"{key}={value}" for key, value in updates.items()), className="mb-0 user-select-all"),
        ], color="warning", dismissable=True)
    try:
        _update_env_file(updates)
    except Exception as e:
        logger.error("Error saving the settings: %s", redact_text(str(e)))
        return dbc.Alert("The settings could not be saved. Details are in the server log.",
                         color="danger", dismissable=True)
    return dbc.Alert([html.Strong("Settings saved."), html.Br(),
                      html.Small(f"{what} Restart the pipeline to use them.")], color="success", dismissable=True)


_ENV_WRITE_LOCK = Lock()


def _update_env_file(updates: dict[str, str]) -> None:
    """Apply GUI settings atomically and protect credentials in the file."""
    path = _env_local_path()
    with _ENV_WRITE_LOCK:
        contents = path.read_text(encoding="utf-8") if path.exists() else ""
        remaining = updates.copy()
        lines = []
        for binding in parse_stream(StringIO(contents)):
            key = (binding.key or "").upper()
            if key in updates:
                lines.append(f"{key}={updates[key]}\n")
                remaining.pop(key, None)
            else:
                lines.append(binding.original.string)
        contents = "".join(lines)
        if remaining and contents and not contents.endswith("\n"):
            contents += "\n"
        contents += "".join(f"{key}={value}\n" for key, value in remaining.items())

        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(contents)
                file.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
