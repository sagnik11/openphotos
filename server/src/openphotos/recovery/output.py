"""The folder a recovery writes to.

* A file appears under its name only once all of it was authenticated and is on the disk; until
  then it is in ``.openphotos-recover/partial``.
* ``.openphotos-recover/done.jsonl`` gets a line for each finished file. A run that is started
  again skips those that are still there with their full size.
* Nothing that is in the folder already is overwritten, and names come from ``export.names``, so
  a name in the bucket or the backup cannot leave the folder.
"""

import contextlib
import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from openphotos.export.names import Names
from openphotos.recovery.catalogue import Catalogue

STATE = ".openphotos-recover"
REPORT = "RECOVERY-REPORT.txt"
_LITTER = {"desktop.ini", "thumbs.db"}  # what file managers leave behind; dot files likewise


class OutputError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class Output:
    def __init__(self, root: Path, catalogue: Catalogue) -> None:
        self.root = root
        self._catalogue = catalogue
        self._names = Names()
        self._folders: dict[str, str] = {}
        self._partial = root / STATE / "partial"
        self._log = root / STATE / "done.jsonl"

    def open(self) -> int:
        """Checks the folder and reads what an earlier run did. Returns its number of files."""
        if not self.root.is_dir():
            raise OutputError(
                "output_missing",
                f"The folder {self.root} does not exist. Create it first. With Docker, connect it "
                f"with -v, or the files would be lost with the container.",
            )
        try:
            known = (self.root / STATE).is_dir()
            found = [p.name for p in self.root.iterdir()]
            mine = [n for n in found if not n.startswith(".") and n.lower() not in _LITTER]
            if mine and not known:
                raise OutputError(
                    "output_not_empty",
                    f"The folder {self.root} is not empty and no recovery was started in it. "
                    f"Choose an empty folder.",
                )
            shutil.rmtree(self._partial, ignore_errors=True)
            self._partial.mkdir(parents=True, exist_ok=True)
            self._log.touch()
        except OSError as exc:
            raise OutputError(
                "output_not_writable",
                f"The folder {self.root} cannot be written to ({exc.strerror}). On Linux, add "
                f'--user "$(id -u):$(id -g)" to docker run.',
            ) from None
        self._names.take(".", REPORT)
        self._read_log()
        return self._catalogue.count("SELECT count(DISTINCT path) FROM done")

    def _read_log(self) -> None:
        whole = True
        with self._log.open("rb") as handle:
            for line in handle:
                whole = line.endswith(b"\n")
                try:
                    entry: Any = json.loads(line)
                    self._remember(entry)
                except (ValueError, KeyError, TypeError):
                    continue  # the line that was being written when the computer went off
        if not whole:
            with self._log.open("ab") as handle:
                handle.write(b"\n")

    def _remember(self, entry: dict[str, Any]) -> None:
        if "folder" in entry:
            library, folder = str(uuid.UUID(entry["library"])), str(entry["folder"])
            if self._names.take(".", folder, "") == f"./{folder}":
                self._folders[library] = folder
            return
        path = PurePosixPath(str(entry["path"]))
        if path.is_absolute() or ".." in path.parts or "\\" in str(path) or ":" in str(path):
            return
        try:
            if (self.root / path).stat().st_size != entry["bytes"]:
                return
        except OSError:
            return  # deleted since: recovered again
        self._names.take(str(path.parent), path.name)
        self._insert(entry)

    def _insert(self, entry: dict[str, Any]) -> None:
        self._catalogue.db.execute(
            "INSERT OR REPLACE INTO done VALUES (:object, :library, :sha256, :path, :bytes)", entry
        )

    def _append(self, entry: dict[str, Any]) -> None:
        with self._log.open("ab") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False).encode() + b"\n")

    def folder(self, library: str, name: str) -> str:
        """The folder of a library, the same one in every run."""
        if library not in self._folders:
            folder = self._names.take(".", name, "").removeprefix("./")
            self._append({"library": library, "folder": folder})
            self._folders[library] = folder
        return self._folders[library]

    def partial(self, object_id: uuid.UUID) -> Path:
        return self._partial / str(object_id)

    def finish(self, object_id: uuid.UUID, library: str, sha256: str, size: int, path: str) -> None:
        entry = {
            "object": str(object_id),
            "library": library,
            "sha256": sha256,
            "path": path,
            "bytes": size,
        }
        self._append(entry)
        self._insert(entry)

    def place(self, partial: Path, folder: str, name: str, sha256: str, when: datetime) -> str:
        """Moves a finished file to ``folder/name``, or to a name next to it when that is taken.
        One caller at a time."""
        size = partial.stat().st_size
        with contextlib.suppress(OSError, OverflowError, ValueError):
            os.utime(partial, (when.timestamp(), when.timestamp()))
        while True:
            path = self._names.take(folder, name)
            target = self.root / path
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                partial.rename(target)
                return path
            # From a run that ended between the move and the line in the log.
            if target.is_file() and target.stat().st_size == size and _sha256(target) == sha256:
                partial.unlink()
                return path

    def write(self, path: str, pieces: Iterable[bytes]) -> None:
        """A file recovery makes itself (a sidecar, a list, the report), replaced as a whole."""
        target, partial = self.root / path, self._partial / "text"
        with partial.open("wb") as handle:
            handle.writelines(pieces)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial.replace(target)

    def clear_albums(self, folder: str) -> None:
        """The album files of an earlier run: an album may have another name by now."""
        for old in (self.root / folder / "albums").glob("*.json"):
            old.unlink()

    def close(self) -> None:
        shutil.rmtree(self._partial, ignore_errors=True)
