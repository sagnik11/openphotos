#!/usr/bin/env python3
"""Fetches the pictures of the search and people test (pictures.json) to ../.stack/pictures.

Each is checked: SHA-256, or, where that is not known yet, the size and the MD5 that the source
itself publishes (the ETag of NASA's bucket). Those print their SHA-256, to be put into
pictures.json; without --record they are an error. Standard library only.

    python3 e2e-stack/search/fetch_pictures.py [--record]
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TARGET = HERE.parent / ".stack" / "pictures"
TRIES = 4
LARGEST = 5_000_000


def fetch(url: str) -> bytes:
    for attempt in range(1, TRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "e2e-pictures/1"})
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read(LARGEST)
        except OSError as exc:  # URLError and timeouts too
            print(f"{url}: {exc} (attempt {attempt} of {TRIES})", flush=True)
            if attempt == TRIES:
                raise SystemExit(f"could not fetch {url}") from exc
            time.sleep(3 * attempt)
    raise AssertionError


def main() -> int:
    record = "--record" in sys.argv[1:]
    TARGET.mkdir(parents=True, exist_ok=True)
    unknown, wrong = [], []
    for picture in json.loads((HERE / "pictures.json").read_text(encoding="utf-8")):
        name = picture["name"]
        data = fetch(picture["url"])
        digest = hashlib.sha256(data).hexdigest()
        if picture["sha256"]:
            right = digest == picture["sha256"]
        else:
            md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
            right = md5 == picture["md5"]
            unknown.append(name)
            print(f"RECORD {name} {digest}", flush=True)
        if not right:
            wrong.append(f"{name}: {len(data)} bytes, SHA-256 {digest}")
            continue
        (TARGET / name).write_bytes(data)
    if wrong:
        print("not the pictures that were chosen:", *wrong, sep="\n  ")
        return 1
    if unknown and not record:
        print("without a SHA-256 in pictures.json:", ", ".join(unknown))
        return 1
    print(f"pictures are in {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
