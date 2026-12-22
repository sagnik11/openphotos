"""What this process knows about the archives it is sending.

A browser does not tell a page whether a download it gave to the download manager arrived. The
server knows when it has sent the last byte, or that the connection broke, and which file it could
not read. Kept in memory: a restart forgets it, and the page then says that it does not know.
"""

import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

State = Literal["waiting", "sending", "sent", "stopped"]
MAX_ENTRIES = 500


@dataclass(frozen=True, slots=True)
class Problem:
    """The file the archive broke at."""

    asset_id: uuid.UUID
    file_name: str


@dataclass(slots=True)
class Transfer:
    total: int
    state: State = "waiting"
    sent: int = 0
    problem: Problem | None = None


class Transfers:
    def __init__(self) -> None:
        self._all: OrderedDict[tuple[uuid.UUID, str], Transfer] = OrderedDict()

    def open(self, user_id: uuid.UUID, token: str, total: int) -> Transfer:
        """A new transfer for the link. It replaces the last one: a browser that tries again."""
        transfer = Transfer(total)
        self._all.pop((user_id, token), None)
        self._all[(user_id, token)] = transfer
        while len(self._all) > MAX_ENTRIES:
            self._all.popitem(last=False)
        return transfer

    def get(self, user_id: uuid.UUID, token: str) -> Transfer | None:
        return self._all.get((user_id, token))
