import csv
import io
import re
from collections.abc import Iterable, Iterator
from typing import Any

# Cells starting with these are interpreted as formulas by spreadsheet apps.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
# Plain signed numbers are not formulas and must stay untouched (e.g. -5, -0.25).
_NUMBER = re.compile(r"[+-]?(\d+([.,]\d+)?|[.,]\d+)([eE][+-]?\d+)?")


def safe_cell(value: Any) -> Any:
    if (
        isinstance(value, str)
        and value.startswith(_FORMULA_PREFIXES)
        and not _NUMBER.fullmatch(value)
    ):
        return "'" + value
    return value


CHUNK_ROWS = 1000


def stream_csv(rows: Iterable[list[Any]]) -> Iterator[str]:
    """Yield CSV text in chunks of ``CHUNK_ROWS`` rows, neutralising spreadsheet formulas.

    Chunking matters: every chunk is a hop through the server's thread pool, which
    dominates the time of exports with hundreds of thousands of rows.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    count = 0
    for row in rows:
        writer.writerow([safe_cell(c) for c in row])
        count += 1
        if count == CHUNK_ROWS:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
            count = 0
    if count:
        yield buf.getvalue()


def safe_filename(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
