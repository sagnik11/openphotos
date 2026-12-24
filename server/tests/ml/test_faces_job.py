"""The parts of the ``faces`` stage that need no database: which face is which, and the two made-up
models of ``library/peoplekit.py``."""

import uuid

import numpy as np
import peoplekit
import pytest

from openphotos.jobs.faces import Known, Spotted, again, match, once_each, overlap, settle
from openphotos.ml import faces_embed, manifest, people
from openphotos.ml.faces_embed import Face
from openphotos.ml.faces_people import Faces

RULES = people.rules_of(manifest.pinned()["people"])[1]


def face(who: int, x: float = 0.1, quality: float = 0.8) -> Face:
    vector = np.eye(128, dtype=np.float32)[who]
    picture = np.zeros((160, 160, 3), dtype=np.uint8)
    return Face((x, 0.1, 0.2, 0.2), 0.9, quality, vector, picture)


def known(x: float, *, decided: bool = False, forgotten: bool = False, frame: int = 0) -> Known:
    return Known(uuid.uuid4(), frame, (x, 0.1, 0.2, 0.2), decided, forgotten, None)


def test_overlap():
    a = (0.0, 0.0, 0.5, 0.5)
    assert overlap(a, a) == pytest.approx(1)
    assert overlap(a, (0.25, 0.0, 0.5, 0.5)) == pytest.approx(1 / 3)
    assert overlap(a, (0.5, 0.0, 0.5, 0.5)) == 0


def test_a_face_in_the_same_place_is_the_same_face():
    here, there = known(0.1), known(0.6)
    moved, new = Spotted(0, face(1, 0.12)), Spotted(0, face(2, 0.35))
    found = match([moved, new], [here, there])
    assert [(one.face, one.known) for one in found] == [(moved.face, here), (new.face, None)]
    # Not in another frame, and one face is not two.
    assert match([Spotted(1, face(1, 0.1))], [here])[0].known is None
    twice = match([Spotted(0, face(1, 0.13)), Spotted(0, face(1, 0.1))], [here])
    assert [one.known for one in twice] == [None, here]


def test_what_is_no_face_is_left_out():
    none = known(0.1, forgotten=True)
    assert settle([Spotted(0, face(1, 0.13))], [none], RULES) == []
    # The same thing in another frame of a video is none either, however well it is seen there.
    better, other = Spotted(1, face(1, 0.5, quality=0.9)), Spotted(1, face(2, 0.1))
    assert settle([Spotted(0, face(1, 0.1)), better, other], [none], RULES) == [other]


def test_somebody_in_several_frames_stays_where_they_were():
    here, seen = known(0.1, frame=1), Spotted(1, face(1, quality=0.5))
    better = Spotted(2, face(1, 0.5, quality=0.9))
    for old in (here, known(0.1, frame=1, decided=True)):
        (kept,) = settle([seen, better], [old], RULES)
        assert (kept.face, kept.known) == (seen.face, old)
    # Of two rows that were there, the one the user has said something about.
    said = known(0.5, frame=2, decided=True)
    (kept,) = settle([seen, better], [here, said], RULES)
    assert kept.known == said


def test_a_face_the_user_has_decided_about_may_be_a_little_further_off():
    moved = Spotted(0, face(1, 0.18))  # 0.43 in common
    assert match([moved], [known(0.1)])[0].known is None
    said = known(0.1, decided=True)
    assert match([moved], [said])[0].known == said


def test_somebody_in_several_frames_is_there_once():
    one, best = Spotted(0, face(1, quality=0.5)), Spotted(2, face(1, 0.5, quality=0.9))
    other, twin = Spotted(1, face(2)), Spotted(1, face(2, 0.6))
    # The same frame has two of them: they are two people who look alike.
    assert once_each([one, other, twin, best], RULES) == [other, twin, best]


def test_a_face_the_user_gave_to_somebody_is_not_lost(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(faces_embed, "embed", peoplekit.embed)
    picture = np.full((600, 800, 3), 128, dtype=np.uint8)
    picture[100:300, 100:300] = peoplekit.COLOURS["ben"]
    x, y, w, h = peoplekit.LEFT
    theirs = Known(uuid.uuid4(), 0, (x, y, w, h), True, False, None)
    (kept,) = again(None, [picture], [], [theirs, known(0.6)])
    assert (kept.known, kept.face.quality, kept.face.box) == (theirs, 0.0, theirs.box)
    assert kept.face.vector.argmax() == 1
    assert kept.face.picture.shape == (160, 160, 3)
    assert again(None, [picture], [kept], [theirs]) == []


def test_the_thresholds_of_the_manifest_are_the_ones_that_were_measured():
    detecting, grouping = people.rules_of(manifest.pinned()["people"])
    assert (detecting, grouping) == (type(detecting)(), type(grouping)())


def test_deciding_gives_faces_to_people_and_makes_new_ones():
    ann, library = uuid.uuid4(), uuid.uuid4()
    names = ["ann"] * 5 + ["ben"] * 3 + ["cleo"] * 2
    vectors = np.stack([face(["ann", "ben", "cleo"].index(who)).vector for who in names])
    faces = Faces(
        library_id=library,
        vectors=vectors,
        quality=np.full(len(names), 0.8, dtype=np.float32),
        pictures=range(len(names)),
        people=[ann] * 3 + [None] * 7,
        not_people={4: {ann}},
    )
    decision = people.decide(faces, RULES, lambda: None)
    assert decision.given == {3: ann}
    assert decision.groups == [[5, 6, 7]]


@pytest.mark.anyio
async def test_the_made_up_faces_are_found_and_said_to_be_good():
    from openphotos.media.sandbox import SandboxLimits, pixels, webps

    picture = await pixels(peoplekit.webp("ann", "ben"), SandboxLimits(), width=2048, height=2048)
    array = np.frombuffer(picture.rgb, dtype=np.uint8).reshape(picture.height, picture.width, 3)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(faces_embed, "detect", peoplekit.detect)
        patch.setattr(faces_embed, "embed", peoplekit.embed)
        found = faces_embed.look_at(None, None, array)  # type: ignore[arg-type]
    assert [int(one.vector.argmax()) for one in found] == [0, 1]
    assert found[0].box == pytest.approx(peoplekit.LEFT)
    assert all(one.quality > 0.5 for one in found)
    encoded = await webps(
        [one.picture.tobytes() for one in found], SandboxLimits(), width=160, height=160
    )
    small = await pixels(encoded[1], SandboxLimits(), width=2048, height=2048)
    assert (small.width, small.height) == (160, 160)
    assert np.frombuffer(small.rgb, dtype=np.uint8).reshape(-1, 3).mean(axis=0).argmax() == 1


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
