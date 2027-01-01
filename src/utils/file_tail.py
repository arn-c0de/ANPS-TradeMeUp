"""Read the end of a log file without loading all of it."""
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

_BLOCK_SIZE = 64 * 1024


def iter_lines_reversed(path: str | Path) -> Iterator[str]:
    """Yield the lines of a UTF-8 text file from last to first, without newlines.

    Only as much of the file is read as the caller consumes, so looking at the
    newest entries costs the same however large the log has grown.
    """
    with open(path, "rb") as handle:
        position = handle.seek(0, 2)
        tail = b""
        first_block = True
        while position > 0:
            size = min(_BLOCK_SIZE, position)
            position -= size
            handle.seek(position)
            lines = (handle.read(size) + tail).split(b"\n")
            if first_block:
                first_block = False
                if lines[-1] == b"":  # newline that ends the file
                    lines.pop()
            # The first piece may continue in the previous block
            tail = lines[0] if lines else b""
            for line in reversed(lines[1:]):
                yield _decode(line)
        if not first_block:
            yield _decode(tail)


def tail_lines(path: str | Path, count: int) -> list[str]:
    """Return the last ``count`` lines of a file, oldest first."""
    return list(islice(iter_lines_reversed(path), count))[::-1]


def _decode(line: bytes) -> str:
    return line.decode("utf-8", errors="ignore").removesuffix("\r")
