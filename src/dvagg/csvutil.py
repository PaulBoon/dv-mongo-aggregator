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


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def stream_csv(rows: Iterable[list[Any]]) -> Iterator[str]:
    """Yield CSV text chunk per row, neutralising spreadsheet formulas."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    for row in rows:
        buf.seek(0)
        buf.truncate()
        writer.writerow([safe_cell(c) for c in row])
        yield buf.getvalue()


def safe_filename(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
