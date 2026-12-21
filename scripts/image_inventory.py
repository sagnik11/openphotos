"""Lists the Python distributions in the running interpreter's environment with their licence
metadata and the native libraries wheels bundle. Runs inside the server image (see
scripts/image-inventory.sh); standard library only, so it needs no pip in the image."""

import importlib.metadata as md
import json
import sys
from pathlib import Path


def licence(dist: md.Distribution) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression
    text = (meta.get("License") or "").strip()
    if text and len(text) < 80 and "\n" not in text:
        return text
    classifiers = [
        c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if "License ::" in c
    ]
    return "; ".join(classifiers) or "UNKNOWN"


def main() -> None:
    rows = sorted(
        ((d.metadata["Name"], d.version, licence(d)) for d in md.distributions()),
        key=lambda r: r[0].lower(),
    )
    print("| distribution | version | licence metadata |")
    print("|---|---|---|")
    for name, version, lic in rows:
        print(f"| {name} | {version} | {lic} |")
    print()
    print("## Native libraries bundled in wheels (*.libs directories)")
    for entry in sorted({Path(p) for p in sys.path if p}):
        if entry.is_dir() and entry.name == "site-packages":
            for libs in sorted(entry.glob("*.libs")):
                for lib in sorted(libs.iterdir()):
                    print(f"{libs.name}/{lib.name}")
    print()
    print("## rawpy")
    try:
        import rawpy

        print(json.dumps({"rawpy": rawpy.__version__, "libraw": rawpy.libraw_version}))
        flags = {k: bool(v) for k, v in dict(rawpy.flags).items()}
        print(json.dumps(flags, sort_keys=True))
    except Exception as exc:  # noqa: BLE001
        print(f"rawpy not importable: {exc!r}")


main()
