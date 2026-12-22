"""Key lifecycle (OP-019): first-run setup, the recovery kit and its confirmation, startup checks,
library keys, master-key and library-key rotation, and the bucket ``keys/`` envelopes.

Design: docs/design/encryption.md section 5. The cryptography itself is ``openphotos.crypto``.

* ``keyring``: ``Keyring`` (startup checks, the unwrapped-key cache) and ``KeyStatus``
* ``lifecycle``: setup, kit confirmation, library keys, rotation
* ``repo`` / ``sql``: persistence (``KeyRepository``; in memory and on Postgres)
* ``keyfile``: the key file on the host
* ``kit``: the two-group confirmation challenge
* ``envelopes`` / ``publish``: the bucket copies of the wrapped keys and ``meta/instance.json``
* ``copies``: which keys this process has confirmed in the bucket (uploads ask it)
"""

from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import REFUSED, Keyring, KeyStatus
from openphotos.keys.repo import KeyRepository, MemoryKeyRepository
from openphotos.keys.sql import SqlKeyRepository

__all__ = [
    "REFUSED",
    "KeyLifecycleError",
    "KeyRepository",
    "KeyStatus",
    "Keyring",
    "MemoryKeyRepository",
    "SqlKeyRepository",
]
