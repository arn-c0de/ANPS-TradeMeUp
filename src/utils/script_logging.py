"""Console logging for the scripts in ``scripts/``."""
import logging

from src.utils.redact import redact_text

_LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"


class RedactingFormatter(logging.Formatter):
    """Apply redaction after formatting, including any exception traceback."""

    def __init__(self, formatter: logging.Formatter | None = None):
        super().__init__()
        self.formatter = formatter or logging.Formatter()

    def format(self, record):
        return redact_text(self.formatter.format(record))


def configure_script_logging(level: int | str = logging.INFO) -> None:
    """Configure console logging and keep the formats of existing handlers."""
    logging.basicConfig(level=level, format=_LOG_FORMAT)
    for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not isinstance(handler.formatter, RedactingFormatter):
                handler.setFormatter(RedactingFormatter(handler.formatter))
