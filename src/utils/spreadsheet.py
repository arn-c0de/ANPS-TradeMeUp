"""Export untrusted text without letting spreadsheet programs evaluate it."""
import unicodedata
from itertools import dropwhile

TEXT_PREFIX = "Text: "


def spreadsheet_text(value: str) -> str:
    """Keep the original text after a printable prefix when a cell needs escaping."""
    normalized = "".join(dropwhile(
        lambda char: char.isspace() or unicodedata.category(char) in {"Cc", "Cf"},
        unicodedata.normalize("NFKC", value),
    ))
    if normalized.startswith(("=", "+", "-", "@", TEXT_PREFIX)) or value.startswith(("\r", "\n", "\t")):
        return TEXT_PREFIX + value
    return value
