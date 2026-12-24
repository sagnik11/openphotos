"""Which person a face belongs to, inside one library. Nothing here ever looks at two libraries.

* ``PeopleIndex`` knows what the people of a library look like. A new face goes to the person it is
  like, if it is clearly less like everybody else; otherwise to nobody (the pool).
* ``new_groups`` groups the pool: each group of three or more becomes an unnamed person.
* ``suggest_faces`` and ``suggest_same`` find what is only probable, for the user to answer.

All of it only ever proposes a person for a face that has none. A face that has one, whoever gave
it, stays where it is; "not this person" is never proposed again. Everything prefers two groups for
one person, which a user joins in a moment, over one group of two people.

People are named by any hashable key (their id). No attribute of a person is derived, only
likeness between faces.
"""

import uuid
from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from openphotos.ml.faces_image import Floats
from openphotos.ml.faces_link import BLOCK, average_linkage

Person = Hashable

MAX_LOOKS = 5
MIN_LOOK = 3
# A person's looks are taken from their best faces: more would only take longer.
MAX_FACES_FOR_LOOKS = 2000


@dataclass(frozen=True)
class Rules:
    """Similarities are cosines. The numbers were chosen from ``tests/ml/test_real_faces.py``, and
    those that are used are in ``manifest.json``."""

    assign: float = 0.55  # to a person's look, for a face to be given to them
    assign_poor: float = 0.65  # the same for a face of poor quality
    margin: float = 0.05  # by which the next person must be less alike
    link: float = 0.50  # on average, inside a new group and inside one look of a person
    suggest: float = 0.42  # "Is this ...?"
    same: float = 0.50  # "The same person?"
    good: float = 0.30  # quality from which a face shapes people and groups
    min_group: int = 3


class OtherLibrary(ValueError):
    """Faces of one library were to be compared with people of another: a mistake in the caller."""

    def __init__(self) -> None:
        super().__init__("faces and people of different libraries are never compared")


@dataclass(frozen=True)
class Faces:
    """Faces of one library, a row for each."""

    library_id: uuid.UUID
    vectors: Floats = field(repr=False)  # n x 128, each of length 1
    quality: NDArray[np.float32]
    # What each was found in: a photo, or one frame of a video. One person is there once.
    pictures: Sequence[Hashable]
    people: Sequence[Person | None]  # None: in the pool
    # Row to the people a user said it is not.
    not_people: Mapping[int, Collection[Person]] = field(default_factory=dict)
    # Rows that belonged to a group the user has removed: never part of a new group.
    left_alone: Collection[int] = ()

    def __post_init__(self) -> None:
        count = len(self.vectors)
        if not (len(self.quality) == len(self.pictures) == len(self.people) == count):
            raise ValueError("a face needs a vector, a quality, a picture and a person or None")


def _means(vectors: Floats, groups: Sequence[NDArray[np.intp]]) -> Floats:
    return np.stack([vectors[rows].sum(axis=0, dtype=np.float64) for rows in groups]).astype(
        np.float32
    )


def _unit(vectors: Floats) -> Floats:
    lengths = np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
    return np.asarray(vectors / lengths, dtype=np.float32)


class PeopleIndex:
    """What the people of one library look like: up to five looks each (with and without a beard,
    as a child), the sum of the faces that have it. It keeps no single face, so it stays small."""

    def __init__(self, library_id: uuid.UUID, rules: Rules | None = None) -> None:
        self.library_id = library_id
        self.rules = rules or Rules()
        self._sums: dict[Person, Floats] = {}  # looks x 128
        self._looks: tuple[list[Person], NDArray[np.intp], Floats] | None = None

    def __len__(self) -> int:
        return len(self._sums)

    def set_person(self, person: Person, vectors: Floats, quality: NDArray[np.float32]) -> None:
        """Learns a person from all their faces, in any order. Poor ones do not count; a person
        with no other face is never recognised by the system."""
        self.remove_person(person)
        # Equal qualities by their vectors, so that the order they came in changes nothing.
        best_first = np.lexsort(np.vstack([vectors.T, -quality]))[:MAX_FACES_FOR_LOOKS]
        good = best_first[quality[best_first] >= self.rules.good]
        if not len(good):
            return
        faces = np.asarray(vectors[good], dtype=np.float32)
        looks = average_linkage(faces, self.rules.link)
        solid = [rows for rows in looks if len(rows) >= MIN_LOOK]
        if not solid:  # a new person: every face they have is all that is known
            alone = np.setdiff1d(np.arange(len(faces)), np.concatenate([*looks, []]))
            solid = [*looks, *(np.array([row], dtype=np.intp) for row in alone)]
        # A face that is like none of the others is left out: probably a mistake.
        self._sums[person] = _means(faces, solid[:MAX_LOOKS])

    def add_face(self, person: Person, vector: Floats, quality: float) -> None:
        """A face was given to a person: the look it is most like moves a little."""
        if quality < self.rules.good:
            return
        self._looks = None
        sums = self._sums.get(person)
        if sums is None:
            self._sums[person] = np.array(vector, dtype=np.float32)[None]
            return
        alike = _unit(sums) @ vector
        nearest = int(np.argmax(alike))
        if alike[nearest] >= self.rules.link:
            sums[nearest] += vector

    def remove_person(self, person: Person) -> None:
        self._sums.pop(person, None)
        self._looks = None

    def _all_looks(self) -> tuple[list[Person], NDArray[np.intp], Floats]:
        """The people, the first look of each, and all looks (length 1)."""
        if self._looks is None:
            people = list(self._sums)
            counts = [len(self._sums[person]) for person in people]
            starts = np.cumsum([0, *counts[:-1]], dtype=np.intp)
            self._looks = (people, starts, _unit(np.concatenate([self._sums[p] for p in people])))
        return self._looks

    def _choices(
        self, faces: Faces, check: Callable[[], None]
    ) -> list[tuple[int, Person, float, float]]:
        """For each face of the pool: (row, most alike person, similarity, lead over the next)."""
        if faces.library_id != self.library_id:
            raise OtherLibrary
        pool = np.array([i for i, who in enumerate(faces.people) if who is None], dtype=np.intp)
        if not self._sums or not len(pool):
            return []
        people, starts, looks = self._all_looks()
        column = {person: i for i, person in enumerate(people)}
        present = {
            (picture, column[who])
            for picture, who in zip(faces.pictures, faces.people, strict=True)
            if who in column
        }
        choices: list[tuple[int, Person, float, float]] = []
        step = max(1, BLOCK // len(looks))
        for start in range(0, len(pool), step):
            check()
            rows = pool[start : start + step]
            alike = np.maximum.reduceat(faces.vectors[rows] @ looks.T, starts, axis=1)
            everybody = alike.copy()
            for i, row in enumerate(rows):
                refused = [column[p] for p in faces.not_people.get(int(row), ()) if p in column]
                alike[i, refused] = -np.inf
            each = np.arange(len(rows))
            best = alike.argmax(axis=1)
            value = alike[each, best]
            # A person it is not still counts here: that says nothing for the next one.
            everybody[each, best] = -np.inf
            with np.errstate(invalid="ignore"):  # it is none of them
                lead = value - everybody.max(axis=1)
            for i, row in enumerate(rows):
                # Most like somebody who is in the same picture already: a likeness, or a mirror.
                # It is not given to the next person either.
                if value[i] == -np.inf or (faces.pictures[row], int(best[i])) in present:
                    continue
                choices.append((int(row), people[best[i]], float(value[i]), float(lead[i])))
        return choices

    def assign(self, faces: Faces, check: Callable[[], None] = lambda: None) -> dict[int, Person]:
        """The person for each face of the pool that clearly belongs to one. It does not change
        the index: the answer for a face does not depend on which others are asked with it, unless
        they are in the same picture, where the one most like the person gets them."""
        rules = self.rules
        found: dict[int, Person] = {}
        taken: set[tuple[Hashable, Person]] = set()
        for row, person, alike, lead in sorted(
            self._choices(faces, check), key=lambda choice: -choice[2]
        ):
            enough = rules.assign if faces.quality[row] >= rules.good else rules.assign_poor
            place = (faces.pictures[row], person)
            if alike < enough or lead < rules.margin or place in taken:
                continue
            taken.add(place)
            found[row] = person
        return found

    def suggest_faces(
        self, faces: Faces, limit: int, check: Callable[[], None] = lambda: None
    ) -> list[tuple[int, Person]]:
        """Faces of the pool that may be a person, the most alike first."""
        likely = [c for c in self._choices(faces, check) if c[2] >= self.rules.suggest]
        likely.sort(key=lambda choice: -choice[2])
        return [(row, person) for row, person, _, _ in likely[:limit]]

    def suggest_same(
        self,
        limit: int,
        apart: Collection[frozenset[Person]] = frozenset(),
        check: Callable[[], None] = lambda: None,
    ) -> list[tuple[Person, Person]]:
        """Pairs that may be one person, the most alike first, without those in ``apart`` (the
        user said they are two)."""
        if len(self._sums) < 2:
            return []
        people, starts, looks = self._all_looks()
        ends = np.append(starts[1:], len(looks))
        pairs: list[tuple[float, int, int]] = []
        for a in range(len(people) - 1):
            check()
            others = looks[ends[a] :] @ looks[starts[a] : ends[a]].T
            alike = np.maximum.reduceat(others.max(axis=1), starts[a + 1 :] - ends[a])
            for b in np.flatnonzero(alike >= self.rules.same):
                if frozenset((people[a], people[a + 1 + b])) not in apart:
                    pairs.append((-float(alike[b]), a, int(a + 1 + b)))
        pairs.sort()
        return [(people[a], people[b]) for _, a, b in pairs[:limit]]


def new_groups(
    faces: Faces, rules: Rules | None = None, check: Callable[[], None] = lambda: None
) -> list[list[int]]:
    """Groups the pool: rows that are one new person each, the largest group first. Faces of poor
    quality, and those that are ``left_alone``, stay in the pool. So do all but one of a group's
    faces in the same picture, the one most like the group: they are somebody who looks alike."""
    rules = rules or Rules()
    alone = set(faces.left_alone)
    rows = np.array(
        [
            i
            for i, who in enumerate(faces.people)
            if who is None and faces.quality[i] >= rules.good and i not in alone
        ],
        dtype=np.intp,
    )
    if len(rows) < rules.min_group:
        return []
    groups = average_linkage(faces.vectors[rows], rules.link, check)
    found: list[list[int]] = []
    for group in groups:
        members = rows[group]
        alike = faces.vectors[members] @ faces.vectors[members].mean(axis=0)
        once: dict[Hashable, int] = {}
        for row in members[np.argsort(-alike, kind="stable")]:
            once.setdefault(faces.pictures[int(row)], int(row))
        if len(once) >= rules.min_group:
            found.append(sorted(once.values()))
    return sorted(found, key=lambda group: (-len(group), group[0]))
