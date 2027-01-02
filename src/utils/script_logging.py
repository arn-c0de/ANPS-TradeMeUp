"""Console logging for the scripts in ``scripts/``."""
import logging
import re
from copy import copy

from src.utils.redact import redact_text

_LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
_REQUEST_LINE_QUERY = re.compile(r'("[^\s"]+ [^?\s"]+)\?[^\r\n]*( HTTP/[\d.]+(?:\x1b\[[\d;]*m)*")')


class RedactingFormatter(logging.Formatter):
    """Apply redaction after formatting, including any exception traceback."""

    def __init__(self, formatter: logging.Formatter | None = None):
        super().__init__()
        self.formatter = formatter or logging.Formatter()

    def format(self, record):
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, version, status = record.args
            if isinstance(target, str) and "?" in target:
                record = copy(record)
                record.args = (client, method, target.partition("?")[0], version, status)
        message = self.formatter.format(record)
        if record.name == "werkzeug":
            message = _REQUEST_LINE_QUERY.sub(r"\1\2", message)
        return redact_text(message)


def configure_script_logging(level: int | str = logging.INFO) -> None:
    """Configure console logging and keep the formats of existing handlers."""
    logging.basicConfig(level=level, format=_LOG_FORMAT)
    for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not isinstance(handler.formatter, RedactingFormatter):
                handler.setFormatter(RedactingFormatter(handler.formatter))
