"""Grouping faces and giving them to people, with made-up vectors."""

import uuid
import warnings
from collections.abc import Sequence
from dataclasses import replace

import numpy as np
import pytest

from openphotos.ml import faces_link
from openphotos.ml.faces_link import average_linkage
from openphotos.ml.faces_people import Faces, OtherLibrary, PeopleIndex, Rules, new_groups

LIBRARY = uuid.UUID(int=1)


def unit(vectors: np.ndarray) -> np.ndarray:
    vectors = np.atleast_2d(vectors)
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).astype(np.float32)


def crowd(
    rng: np.random.Generator, people: int, each: int, alike: float = 0.65
) -> tuple[np.ndarray, np.ndarray]:
    """Faces of ``people`` who look nothing like each other; two faces of one person have a
    similarity of about ``alike``. Mixed, with the person of each."""
    centres = unit(rng.normal(size=(people, 128)))
    who = rng.permutation(np.repeat(np.arange(people), each))
    noise = unit(rng.normal(size=(len(who), 128)))
    return unit(centres[who] * np.sqrt(alike) + noise * np.sqrt(1 - alike)), who


def faces(
    vectors: np.ndarray, people: Sequence | None = None, pictures: Sequence | None = None, **more
) -> Faces:
    count = len(vectors)
    return Faces(
        library_id=more.pop("library_id", LIBRARY),
        vectors=vectors,
        quality=more.pop("quality", np.full(count, 0.8, dtype=np.float32)),
        pictures=range(count) if pictures is None else pictures,
        people=[None] * count if people is None else people,
        **more,
    )


def as_sets(groups) -> set[frozenset[int]]:
    return {frozenset(int(i) for i in group) for group in groups}


# --- average linkage --------------------------------------------------------------------------


def one_by_one(vectors: np.ndarray, threshold: float) -> set[frozenset[int]]:
    """The definition: always join the two most alike groups, looking at every pair of faces."""
    alike = vectors.astype(float) @ vectors.T.astype(float)
    groups = [[i] for i in range(len(vectors))]
    while len(groups) > 1:
        value, a, b = max(
            (alike[np.ix_(x, y)].mean(), i, j)
            for i, x in enumerate(groups)
            for j, y in enumerate(groups)
            if i < j
        )
        if value < threshold:
            break
        groups[a] += groups.pop(b)
    return as_sets(group for group in groups if len(group) > 1)


@pytest.mark.parametrize("seed", range(12))
def test_linkage_is_what_the_definition_says(seed: int, monkeypatch: pytest.MonkeyPatch):
    # Short lists and small blocks, so that every path is taken; few dimensions, so that much of
    # it is a close call.
    monkeypatch.setattr(faces_link, "NEAR", 2 + seed % 3)
    monkeypatch.setattr(faces_link, "BLOCK", 200)
    rng = np.random.default_rng(seed)
    vectors = unit(rng.normal(size=(45, 3 + seed % 4)) + 0.4)
    for threshold in (0.5, 0.8, 0.95):
        assert as_sets(average_linkage(vectors, threshold)) == one_by_one(vectors, threshold)


@pytest.mark.parametrize("seed", range(5))
def test_the_order_of_the_faces_changes_nothing(seed: int):
    rng = np.random.default_rng(seed)
    vectors, _ = crowd(rng, 12, 15, alike=0.5)
    first = as_sets(average_linkage(vectors, 0.45))
    order = rng.permutation(len(vectors))
    second = average_linkage(vectors[order], 0.45)
    assert as_sets(order[group] for group in second) == first


def test_equal_vectors_and_equal_similarities_come_to_an_end():
    same = np.repeat(unit(np.ones(128)), 200, axis=0)
    assert [len(group) for group in average_linkage(same, 0.5)] == [200]
    corners = np.eye(40, 128, dtype=np.float32)
    assert average_linkage(corners, 0.5) == []
    # Everybody is equally like everybody.
    even = unit(corners + 0.1)
    assert [len(group) for group in average_linkage(even, 0.2)] == [40]


def test_one_face_between_two_people_does_not_join_them():
    rng = np.random.default_rng(4)
    vectors, who = crowd(rng, 2, 20, alike=0.8)
    between = unit(vectors[who == 0].mean(axis=0) + vectors[who == 1].mean(axis=0))
    groups = average_linkage(np.vstack([vectors, between]), 0.5)
    for group in groups:
        assert len({int(who[i]) for i in group if i < 40}) == 1


def test_a_check_may_stop_it_and_bad_input_is_refused():
    vectors, _ = crowd(np.random.default_rng(5), 3, 5)

    def stop() -> None:
        raise InterruptedError

    with pytest.raises(InterruptedError):
        average_linkage(vectors, 0.5, stop)
    with pytest.raises(ValueError):
        average_linkage(vectors, 0.0)
    with pytest.raises(ValueError):
        average_linkage(np.full_like(vectors, np.nan), 0.5)
    assert average_linkage(vectors[:1], 0.5) == average_linkage(vectors[:0], 0.5) == []


def test_many_faces():
    vectors, who = crowd(np.random.default_rng(6), 150, 40)
    groups = average_linkage(vectors, 0.5)
    assert len(groups) == 150
    assert all(len(set(who[group])) == 1 for group in groups)


# --- new groups -------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(5))
def test_only_the_pool_is_grouped(seed: int):
    rng = np.random.default_rng(seed)
    vectors, _ = crowd(rng, 8, 12)
    count = len(vectors)
    people = [("p", i) if rng.random() < 0.3 else None for i in range(count)]
    quality = rng.uniform(0, 1, count).astype(np.float32)
    alone = {int(i) for i in rng.choice(count, 10)}
    table = faces(vectors, people, quality=quality, left_alone=alone)
    groups = new_groups(table)
    rows = [row for group in groups for row in group]
    assert groups and len(rows) == len(set(rows))
    assert all(people[row] is None for row in rows)  # whoever gave a person: it stays
    assert not alone & set(rows)
    assert all(quality[row] >= 0.3 for row in rows)
    assert all(len(group) >= 3 for group in groups)


def test_a_group_has_one_face_of_a_picture():
    vectors, _ = crowd(np.random.default_rng(16), 1, 8, alike=0.8)
    (group,) = new_groups(faces(vectors, pictures=[0, 0, 1, 1, 2, 3, 4, 5]))
    assert len(group) == 6 and len({[0, 0, 1, 1, 2, 3, 4, 5][row] for row in group}) == 6
    assert new_groups(faces(vectors, pictures=[0, 0, 0, 0, 1, 1, 1, 1])) == []


def test_two_faces_are_no_group():
    vectors, who = crowd(np.random.default_rng(7), 2, 3)
    few = np.concatenate([np.flatnonzero(who == 0), np.flatnonzero(who == 1)[:2]])
    assert as_sets(new_groups(faces(vectors[few]))) == {frozenset({0, 1, 2})}


# --- giving faces to people -------------------------------------------------------------------


def index_of(vectors: np.ndarray, who: np.ndarray, **more) -> PeopleIndex:
    index = PeopleIndex(LIBRARY, **more)
    for person in np.unique(who):
        rows = np.flatnonzero(who == person)
        index.set_person(int(person), vectors[rows], np.full(len(rows), 0.8, dtype=np.float32))
    return index


@pytest.mark.parametrize("seed", range(5))
def test_new_faces_go_to_their_person_and_strangers_to_nobody(seed: int):
    rng = np.random.default_rng(seed)
    vectors, who = crowd(rng, 20, 20)
    index = index_of(vectors[who < 15][:200], who[who < 15][:200])
    rest = np.concatenate([vectors[who < 15][200:], vectors[who >= 15]])
    truth = np.concatenate([who[who < 15][200:], who[who >= 15]])
    found = index.assign(faces(rest))
    assert all(found.get(row) == person for row, person in enumerate(truth) if person < 15)
    assert not any(row in found for row, person in enumerate(truth) if person >= 15)


@pytest.mark.parametrize("seed", range(8))
def test_what_a_user_decided_is_never_changed(seed: int):
    rng = np.random.default_rng(seed)
    vectors, who = crowd(rng, 6, 20)
    index = index_of(vectors[:60], who[:60])
    rest, truth = vectors[60:], who[60:]
    count = len(rest)
    # Some have a person already, right or wrong; of some it was said who they are not.
    people = [int(rng.integers(6)) if rng.random() < 0.3 else None for _ in range(count)]
    refused = {i: {int(truth[i])} for i in range(count) if rng.random() < 0.3}
    table = faces(rest, people, not_people=refused)
    answers = index.assign(table)
    asked = index.suggest_faces(table, 1000)
    assert answers and asked
    for row, person in [*answers.items(), *asked]:
        assert people[row] is None
        assert person not in refused.get(row, ())


def test_the_answer_does_not_depend_on_the_order_or_the_company():
    rng = np.random.default_rng(9)
    vectors, who = crowd(rng, 10, 20, alike=0.45)
    index = index_of(vectors[:100], who[:100])
    rest = vectors[100:]
    together = index.assign(faces(rest))
    assert 0 < len(together) < 100  # a close call for some
    order = rng.permutation(100)
    turned = index.assign(faces(rest[order]))
    assert {int(order[row]): person for row, person in turned.items()} == together
    alone = [index.assign(faces(rest[i : i + 1])).get(0) for i in range(100)]
    assert alone == [together.get(i) for i in range(100)]


@pytest.mark.parametrize("seed", range(4))
def test_people_found_one_photo_at_a_time_are_the_same_in_any_order(seed: int):
    """The whole of it, as the jobs do it: faces arrive, go to a person or the pool, and the pool
    is grouped now and then. When people look different enough, the order changes nothing."""
    rng = np.random.default_rng(seed)
    vectors, who = crowd(rng, 6, 15)

    def run(order: np.ndarray) -> set[frozenset[int]]:
        index = PeopleIndex(LIBRARY)
        people: list[int | None] = [None] * len(order)
        for n, row in enumerate(order, start=1):
            given = index.assign(faces(vectors[row : row + 1]))
            if given:
                people[row] = given[0]  # type: ignore[call-overload]
                index.add_face(given[0], vectors[row], 0.8)
            if n % 20 == 0 or n == len(order):
                seen = np.sort(order[:n])
                for group in new_groups(faces(vectors[seen], [people[i] for i in seen])):
                    rows = seen[group]
                    person = int(rows.min())
                    for i in rows:
                        people[i] = person
                    index.set_person(person, vectors[rows], np.ones(len(rows), dtype=np.float32))
        return as_sets(
            [i for i, p in enumerate(people) if p == person] for person in {*people} - {None}
        )

    expected = as_sets(np.flatnonzero(who == person) for person in range(6))
    assert run(np.arange(len(vectors))) == expected
    assert run(rng.permutation(len(vectors))) == expected


def test_libraries_are_never_compared():
    vectors, who = crowd(np.random.default_rng(10), 2, 10)
    index = index_of(vectors, who)
    stranger = faces(vectors, library_id=uuid.UUID(int=2))
    for ask in (index.assign, lambda table: index.suggest_faces(table, 10)):
        with pytest.raises(OtherLibrary):
            ask(stranger)
    with pytest.raises(OtherLibrary):
        PeopleIndex(LIBRARY).assign(stranger)  # also when there is nobody to compare with


def two_people(gap: float) -> tuple[np.ndarray, np.ndarray]:
    """Two looks and a face that is more like the first by ``gap``."""
    a, b, c = np.eye(3, 128, dtype=np.float32)
    similar = 0.65
    rest = np.sqrt(1 - similar**2 - (similar - gap) ** 2)
    return np.stack([a, b]), unit(a * similar + b * (similar - gap) + c * rest)


def test_a_face_like_two_people_goes_to_neither():
    for gap, expected in ((0.02, {}), (0.08, {0: "a"})):
        people, face = two_people(gap)
        index = PeopleIndex(LIBRARY)
        for name, vector in zip("ab", people, strict=True):
            index.set_person(name, vector[None], np.ones(1, dtype=np.float32))
        assert index.assign(faces(face)) == expected
        assert index.suggest_faces(faces(face), 5) == [(0, "a")]
        # Not the one: that makes it no more like the other, who is only suggested.
        refused = faces(face, not_people={0: ["a"]})
        assert index.assign(refused) == {} and index.suggest_faces(refused, 5) == [(0, "b")]
        with warnings.catch_warnings(action="error"):
            assert index.assign(faces(face, not_people={0: ["a", "b"]})) == {}


def test_poor_faces_need_more_and_shape_nobody():
    people, face = two_people(0.1)
    index = PeopleIndex(LIBRARY)
    index.set_person("a", people[:1], np.array([0.1], dtype=np.float32))
    assert len(index) == 0
    index.add_face("a", people[0], 0.1)
    assert len(index) == 0
    index.add_face("a", people[0], 0.9)
    poor = faces(face, quality=np.array([0.1], dtype=np.float32))
    strict = PeopleIndex(LIBRARY, Rules(assign_poor=0.7))
    strict.add_face("a", people[0], 0.9)
    assert strict.assign(poor) == {} and strict.assign(faces(face)) == {0: "a"}


def test_one_person_is_in_a_picture_once():
    vectors, who = crowd(np.random.default_rng(11), 1, 30, alike=0.8)
    index = index_of(vectors[:20], who[:20])
    rest = vectors[20:]
    assert len(index.assign(faces(rest))) == 10
    assert len(index.assign(faces(rest, pictures=["one"] * 10))) == 1
    known = [0] + [None] * 9
    assert index.assign(faces(rest, known, pictures=["one"] * 10)) == {}


def test_a_mistake_among_a_persons_faces_does_not_become_a_look():
    vectors, who = crowd(np.random.default_rng(12), 2, 20, alike=0.8)
    first, second = vectors[who == 0], vectors[who == 1]
    index = PeopleIndex(LIBRARY)
    mixed = np.vstack([first, second[:1]])
    index.set_person("a", mixed, np.ones(21, dtype=np.float32))
    found = index.assign(faces(np.vstack([first[:5], second[1:]])))
    assert set(found) == set(range(5))


def test_a_person_has_several_looks_and_can_be_forgotten():
    vectors, who = crowd(np.random.default_rng(13), 2, 20, alike=0.8)
    index = PeopleIndex(LIBRARY)
    index.set_person("a", vectors[:30], np.ones(30, dtype=np.float32))  # both, as a user may say
    assert index.assign(faces(vectors[30:])) == dict.fromkeys(range(10), "a")
    index.remove_person("a")
    index.remove_person("a")
    assert index.assign(faces(vectors[30:])) == {}


def test_a_person_is_learned_the_same_from_any_order():
    # Six faces that are like none of the others: more than there are looks.
    corners = np.eye(6, 128, dtype=np.float32)
    answers = []
    for order in (np.arange(6), np.arange(6)[::-1]):
        index = PeopleIndex(LIBRARY)
        index.set_person("a", corners[order], np.ones(6, dtype=np.float32))
        answers.append(index.assign(faces(corners)))
    assert answers[0] == answers[1] and len(answers[0]) == 5


def test_two_groups_of_one_person_are_suggested_once_asked():
    vectors, who = crowd(np.random.default_rng(14), 5, 20, alike=0.7)
    index = PeopleIndex(LIBRARY)
    for person in range(5):
        rows = np.flatnonzero(who == person)
        for part, some in enumerate((rows[:10], rows[10:])):
            index.set_person((person, part), vectors[some], np.ones(10, dtype=np.float32))
    pairs = index.suggest_same(50)
    expected = {frozenset({(p, 0), (p, 1)}) for p in range(5)}
    assert {frozenset(pair) for pair in pairs} == expected and len(pairs) == 5
    assert len(index.suggest_same(2)) == 2
    refused = {frozenset(pairs[0])}
    assert {frozenset(pair) for pair in index.suggest_same(50, refused)} == expected - refused
    assert PeopleIndex(LIBRARY).suggest_same(5) == []


def test_a_table_that_does_not_fit_is_refused_and_shows_no_vector():
    vectors, _ = crowd(np.random.default_rng(15), 1, 3)
    table = faces(vectors)
    assert "vectors" not in repr(table)
    with pytest.raises(ValueError):
        replace(table, people=[None])
