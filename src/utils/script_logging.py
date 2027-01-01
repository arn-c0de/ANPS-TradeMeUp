"""Console logging for the scripts in ``scripts/``."""
import logging


def configure_script_logging() -> None:
    """Log INFO and above to the console, with timestamp, logger name and level.

    Does nothing if the root logger already has handlers, e.g. when the GUI or
    another script imports the calling script.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
