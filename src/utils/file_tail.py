"""Read the end of a log file without loading all of it."""
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

from src.utils.local_files import open_local_file

_BLOCK_SIZE = 64 * 1024
_MAX_LINE_BYTES = 16 * 1024
_MAX_TAIL_BYTES = 2 * 1024 * 1024


def iter_lines_reversed(path: str | Path) -> Iterator[str]:
    """Yield the lines of a UTF-8 text file from last to first, without newlines.

    A line exceeding the display limit is replaced with a notice. Memory use
    stays bounded even if the file contains a single very large line.
    """
    with open(path, "rb", opener=open_local_file) as handle:
        position = handle.seek(0, 2)
        boundary = max(0, position - _MAX_TAIL_BYTES)
        tail = b""
        first_block = True
        while position > boundary:
            size = min(_BLOCK_SIZE, position - boundary)
            position -= size
            handle.seek(position)
            lines = (handle.read(size) + tail).split(b"\n")
            if first_block:
                first_block = False
                if lines[-1] == b"":  # newline that ends the file
                    lines.pop()
            # The first piece may continue in the previous block
            tail = lines[0][:_MAX_LINE_BYTES + 1] if lines else b""
            for line in reversed(lines[1:]):
                yield _decode(line)
        if boundary:
            yield "[Earlier log content exceeds the display limit]"
        elif not first_block:
            yield _decode(tail)


def tail_lines(path: str | Path, count: int) -> list[str]:
    """Return the last ``count`` lines of a file, oldest first."""
    return list(islice(iter_lines_reversed(path), count))[::-1]


def _decode(line: bytes) -> str:
    if len(line) > _MAX_LINE_BYTES:
        return "[Log line exceeds the display limit]"
    return line.decode("utf-8", errors="ignore").removesuffix("\r")
