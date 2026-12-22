"""Reading a database backup without a database.

``pg_restore`` can turn a dump into SQL text instead of sending it to a server. With
``--data-only`` that is one ``COPY`` block per table: a line with the column names, then a line of
tab-separated text per row. This module reads those blocks from the byte stream, so the dump itself
is never written to disk, and one of an older or newer schema is read by its own column names.
"""

import re
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass

_COPY = re.compile(rb'COPY (?:"(?:[^"]|"")*"|[\w$]+)\.("?)([\w$]+)\1 \((.*)\) FROM stdin;')
_ESCAPE = re.compile(rb"\\(x[0-9A-Fa-f]{1,2}|[0-7]{1,3}|.)", re.DOTALL)
_LETTERS = {b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}


@dataclass(frozen=True, slots=True)
class Table:
    """The start of a table. The rows that follow are its."""

    name: str
    columns: tuple[str, ...]


Row = tuple[str | None, ...]


def _unescape(match: re.Match[bytes]) -> bytes:
    code = match.group(1)
    if code in _LETTERS:
        return _LETTERS[code]
    if code[:1] == b"x" and len(code) > 1:
        return bytes([int(code[1:], 16)])
    if code[:1] in (b"0", b"1", b"2", b"3", b"4", b"5", b"6", b"7"):
        return bytes([int(code, 8) & 0xFF])
    return code


def field(raw: bytes) -> str | None:
    """One value in ``COPY``'s text format."""
    if raw == rb"\N":
        return None
    if b"\\" in raw:
        raw = _ESCAPE.sub(_unescape, raw)
    return raw.decode("utf-8")


async def _lines(source: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    """Whole lines, however long: ``StreamReader.readline`` has a limit that metadata exceeds."""
    parts: list[bytes] = []
    async for piece in source:
        *ends, rest = piece.split(b"\n")
        for end in ends:
            parts.append(end)
            yield b"".join(parts)
            parts.clear()
        parts.append(rest)
    if any(parts):
        yield b"".join(parts)


async def tables(source: AsyncIterable[bytes]) -> AsyncIterator[Table | Row]:
    """The tables in the output of ``pg_restore --data-only``, each followed by its rows. Raises
    ``ValueError`` when the text ends inside a table or a row does not fit its header."""
    table: Table | None = None
    async for line in _lines(source):
        if table is None:
            if found := _COPY.fullmatch(line.rstrip(b"\r")):
                columns = tuple(c.strip().strip('"') for c in found[3].decode().split(","))
                table = Table(found[2].decode(), columns)
                yield table
            continue
        if line == rb"\.":
            table = None
            continue
        row = tuple(field(value) for value in line.split(b"\t"))
        if len(row) != len(table.columns):
            raise ValueError(f"a row of {table.name} has {len(row)} values")
        yield row
    if table is not None:
        raise ValueError(f"the text ends inside {table.name}")
