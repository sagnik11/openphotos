"""Recovery-kit confirmation: the owner types two randomly chosen groups of the kit.

Design 5.2 (which amends OP-019's "type back the last eight characters"): the wizard picks one
group from groups 1-5 and one from groups 6-10 of the 12 Base32 groups. The last eight
characters are mostly the checksum, so typing them back would prove only that the end of the
string was copied, not the key.

The challenge (the two group numbers) is stored in ``settings``; it is not secret. The answer is
compared with the kit read back from the key file, in constant time. Neither the kit nor the
typed groups are ever logged or put into an error message.
"""

import hmac
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from openphotos.crypto.master import KIT_PREFIX

GROUPS = 12
GROUP_LEN = 5
FIRST_RANGE = (1, 5)
SECOND_RANGE = (6, 10)
MAX_FAILURES = 5  # then new groups are chosen

Purpose = Literal["setup", "rotation", "reminder"]


def kit_groups(kit: str) -> list[str]:
    """The 12 Base32 groups of a (valid) kit string, upper case, without the ``OPK1`` prefix."""
    compact = "".join(kit.split()).upper().replace("-", "")
    if not compact.startswith(KIT_PREFIX):
        raise ValueError("not a kit string")
    body = compact[len(KIT_PREFIX) :]
    if len(body) != GROUPS * GROUP_LEN:
        raise ValueError("kit string has the wrong length")
    return [body[i : i + GROUP_LEN] for i in range(0, len(body), GROUP_LEN)]


def _pick(lo: int, hi: int) -> int:
    return lo + secrets.randbelow(hi - lo + 1)


@dataclass(frozen=True, slots=True)
class Challenge:
    """Which groups (1-based) the owner must type, for which purpose and which key."""

    purpose: Purpose
    groups: tuple[int, int]
    master_key_id: str
    failures: int = 0

    @classmethod
    def new(cls, purpose: Purpose, master_key_id: str) -> "Challenge":
        return cls(purpose, (_pick(*FIRST_RANGE), _pick(*SECOND_RANGE)), master_key_id)

    def failed(self) -> "Challenge":
        """The challenge after a wrong answer: new groups after ``MAX_FAILURES`` failures."""
        failures = self.failures + 1
        if failures >= MAX_FAILURES:
            return Challenge.new(self.purpose, self.master_key_id)
        return Challenge(self.purpose, self.groups, self.master_key_id, failures)

    def to_json(self) -> dict[str, Any]:
        return {
            "purpose": self.purpose,
            "groups": list(self.groups),
            "master_key_id": self.master_key_id,
            "failures": self.failures,
        }

    @classmethod
    def from_json(cls, value: Any) -> "Challenge | None":
        if not isinstance(value, dict):
            return None
        try:
            purpose = value["purpose"]
            first, second = (int(g) for g in value["groups"])
            mkid = str(value["master_key_id"])
            failures = int(value.get("failures", 0))
        except (KeyError, TypeError, ValueError):
            return None
        if purpose not in ("setup", "rotation", "reminder"):
            return None
        if not (
            FIRST_RANGE[0] <= first <= FIRST_RANGE[1]
            and SECOND_RANGE[0] <= second <= SECOND_RANGE[1]
        ):
            return None
        return cls(purpose, (first, second), mkid, failures)


def normalize_group(text: str) -> str:
    return "".join(text.split()).replace("-", "").upper()


def check_answers(kit: str, groups: tuple[int, int], answers: Sequence[str]) -> bool:
    """Whether ``answers`` are exactly the kit's groups ``groups`` (in that order)."""
    if len(answers) != len(groups):
        return False
    expected = kit_groups(kit)
    ok = True
    for number, answer in zip(groups, answers, strict=True):
        typed = normalize_group(answer)
        if not typed.isascii():
            ok = False
            continue
        # compare_digest on equal-length inputs; a wrong length is simply wrong
        ok &= hmac.compare_digest(typed.encode("ascii"), expected[number - 1].encode("ascii"))
    return ok
