"""Stand-ins for ``pg_dump`` and ``pg_restore`` (run as ``python fake_pg.py dump|restore ...``).

``dump`` writes ``dump_bytes()`` to stdout (or half of it and exit code 3 when
``FAKE_PG_MODE=fail``). ``restore`` copies stdin to ``$FAKE_PG_OUT`` and writes
``$FAKE_PG_OUT.committed`` only after a clean end of input, like a transaction that commits.
Both record their arguments and what they saw of the environment in ``$FAKE_PG_RECORD``.
"""

import json
import os
import sys

CANARY = b"CANARY-db-row-7f3a9c"
SIZE = 300_000


def dump_bytes() -> bytes:
    """Looks like a custom-format dump: PGDMP magic, a canary, runs of zeros, text."""
    head = b"PGDMP\x01\x0e\x00\x04\x08\x01\x01\x01"
    body = bytearray(head)
    i = 0
    while len(body) < SIZE:
        body += CANARY + b" users row %d alice@example.test " % i + b"\x00" * 64
        i += 1
    return bytes(body[:SIZE])


def _record(mode: str) -> None:
    path = os.environ.get("FAKE_PG_RECORD")
    if not path:
        return
    info = {
        "mode": mode,
        "argv": sys.argv[2:],
        "pg_env": sorted(k for k in os.environ if k.startswith("PG")),
        "pgpassword": os.environ.get("PGPASSWORD"),
        "pgdatabase": os.environ.get("PGDATABASE"),
        "openphotos_env": sorted(k for k in os.environ if k.upper().startswith("OPENPHOTOS_")),
    }
    with open(f"{path}.{mode}.json", "w", encoding="utf-8") as handle:
        json.dump(info, handle)


def main() -> int:
    mode = sys.argv[1]
    _record(mode)
    if mode == "dump":
        data = dump_bytes()
        out = sys.stdout.buffer
        if os.environ.get("FAKE_PG_MODE") == "fail":
            out.write(data[: len(data) // 2])
            out.flush()
            sys.stderr.write("pg_dump: error: connection to server lost\n")
            return 3
        for i in range(0, len(data), 8192):
            out.write(data[i : i + 8192])
        out.flush()
        return 0
    target = os.environ["FAKE_PG_OUT"]
    with open(target, "wb") as handle:
        while chunk := sys.stdin.buffer.read(65536):
            handle.write(chunk)
    with open(target + ".committed", "w", encoding="utf-8") as handle:
        handle.write("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
