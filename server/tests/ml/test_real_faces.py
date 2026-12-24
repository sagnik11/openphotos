"""Real faces through the real models, beside OpenCV's own use of them. Only in the CI job "ML
models" (``OPENPHOTOS_TEST_REAL_FACES=1``, with ``opencv-python-headless``, which nothing else here
needs).

The pictures are NASA's portraits of astronauts, public domain, from images.nasa.gov. They are
fetched there, a few hundred kilobytes each, and never committed or kept. What is known of each is
whose portrait NASA says it is; the largest face in it is taken to be theirs.

Run with ``-s``, it prints the numbers that the thresholds in ``manifest.json`` were chosen from.
"""

import asyncio
import os
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from openphotos.ml import files, manifest
from openphotos.ml.faces_detect import detect
from openphotos.ml.faces_embed import Face, look_at
from openphotos.ml.faces_people import Faces, PeopleIndex, Rules, new_groups
from openphotos.ml.people import decide, rules_of
from openphotos.ml.sessions import _open_onnx  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.skipif(
    os.environ.get("OPENPHOTOS_TEST_REAL_FACES") != "1", reason="downloads pictures and models"
)

# From many years and in many places: what a library has of the people in it.
MANY = {
    "Whitson": "JSC2001-03044 jsc2007e045195 jsc2002e21249 S111E5106 S111E5122 iss005e07142 "
    "iss005e07209 iss005e12244",
    "Williams": "jsc2005e02663 jsc2012e096604 s116e05397 s116e05860 iss014e09859 iss014e13541 "
    "iss014e18306",
    "Glover": "jsc2018e067775_alt NHQ202009150002 iss064e013906 iss064e033239 iss064e044145 "
    "NHQ202204280014 NHQ202204280019",
    "Meir": "NHQ202009150005 jsc2018e083590_alt jsc2019e043009 iss062e116087 iss062e116102 "
    "iss061e147761 jsc2025e078605_alt jsc2025e078652_alt",
    "Koch": "jsc2018e095073_alt iss059e087869 iss059e013244 iss059e006478 iss059e021406 "
    "iss059e013359",
    "Kelly S": "S96-14778 S99-05705 s118e06126 s118e09128 jsc2010e038791 s118e05583",
    "Wakata": "s92-44960 jsc2007e19404 jsc2008e117660 s119e006201 iss018e043434 jsc2007e19403",
    "Jemison": "s87-45893 S92-40463 9502821 9502817 s92-45761",
    "Morgan": "jsc2007e13555 jsc2007e13556 jsc2007e13557 jsc2007e13558",
    "Johnson G H": "jsc2011e017044 jsc2011e017045 jsc2011e017046 jsc2011e017047",
    "Nespoli": "S99-08629 jsc2007e034562 jsc2007e034563 jsc2007e034564 jsc2007e034565",
    "Caldwell": "S98-18638 jsc2007e033311 jsc2007e033312 jsc2007e033314 jsc2007e033315",
    "Arnold": "jsc2008e053106 jsc2008e053107 jsc2008e053108 jsc2008e053109",
    "Fuglesang": "jsc2003e31747 jsc2003e31749 jsc2003e31751 jsc2003e31753",
    "Schlegel": "jsc2007e047686 jsc2007e047687 jsc2007e047688",
    "Kelly J": "JSC2005e05186 JSC2005e05187 JSC2005e05188",
}
# Twice, mostly years apart.
TWICE = {
    "Melroy": "KSC-00pp1274 JSC2003e34617",
    "Helms": "s90-45390 S94-38174",
    "Sullivan": "s84-37982 S84-44219",
    "Bolden": "S86-37233 S91-49083",
    "Kregel": "S92-45000 S96-09453",
    "Cockrell": "S90-45137 S97-06616",
    "Ferguson": "S98-17924 JSC2003e55802",
    "Johnson G C": "S98-16776 jsc2006e11466",
    "Gutierrez": "S91-35916 S90-52749",
    "Wetherbee": "S89-48930 JSC2003e48323",
    "Jett": "s92-47144 jsc2003e01649",
    "Chilton": "s87-45897 S94-28019",
    "Reilly": "S95-08801 S98-00122",
    "Grunsfeld": "S92-45921 JSC2000-06749",
    "Gerst": "jsc2013e069169 jsc2013e059969",
    "Adenot": "jsc2025e058846_alt jsc2025e073892_alt",
    "Brown": "s87-45891 S97-07601",
    "Zamka": "jsc2006e55043 jsc2006e55044",
    "Nyberg": "jsc2007e097869 jsc2007e097870",
    "Forrester": "jsc2005e45340 jsc2005e45341",
    "Kopra": "jsc2009e018970 jsc2009e018972",
    "Kutryk": "jsc2026e034992_alt jsc2025e081360_alt",
}
# Once each, for the likeness of people who are not the same.
ONCE = """
S99-07350 S79-36411 S79-36438 S80-42916 S79-36838 S79-36380 S79-36412 S79-36440 S79-37745
S79-36527 S79-36379 jsc2026e035015_alt jsc2026e034984_alt jsc2026e035005_alt jsc2010e008396
jsc2016e020430 jsc2010e177742 jsc2009e242709 jsc2013e079278 S88-45293 jsc2008e039695 S81-29029
S84-40242 s85-41895 S84-42271 jsc2008e001888 jsc2006e31443 s92-45153 S92-44961 s92-44959
S92-45227 S92-44932 S92-44927 s92-45226 JSC2001-02581 JSC2002E43073 jsc2008e010318 S92-45740
JSC2001-01342 jsc2008e005284 jsc2008e001967 S92-48766 jsc2002e20496 jsc2009e031387 jsc2006e43656
JSC2002-00859 jsc2007e093431 jsc2007e036047 jsc2007e098981 jsc2005e20604 jsc2005e16260
JSC2004e07440 jsc2006e05438 jsc2008e005281 jsc2002e11030 JSC2003e47248 jsc2001-01617
jsc2008e005285 jsc2007e054255 JSC2002E16084 jsc2008e043115 jsc2007e048354 jsc2008e039696
jsc2007e037486 jsc2006e44334 jsc2005e21973 jsc2003e41874 jsc2001-00033 JSC2003e47249
JSC2002E09639 JSC2001-00929 jsc2002e44140 jsc2002e43168 jsc2006e50531 jsc2006e00223
JSC2001-00928 jsc2005e29790 jsc2014e037863 S97-06159 S99-03805 s87-45896 S87-45890 s87-45892
S87-45887 s87-45889 s87-45885 S87-45883 s87-45895 S87-45884 S91-46689 S95-08571 S97-06558
s97-10246 S97-06573 S84-41700 S92-44930 S96-13321 S97-09921 S86-29527 S97-17579 s91-49490
s92-44931 s92-44926 jsc2003e52856 s93-40675 s93-27942 jsc2016e096719 jsc2025e068207_alt S89-29371
S90-41751 S91-32691 S91-32688 S90-38883 S91-48165 JSC2000-06748 S90-32808 S89-25243 S98-19775
s90-42988 s89-51923 s90-45388 S90-26968 S89-25242 S92-41511 JSC2000-03747 S89-29425 S89-29594
S92-31007 S96-14625 S90-34899 S90-45443 S99-07607 S99-03799 S97-12565
"""
SMALL = 60  # pixels: a face in a photo of several people
LIBRARY = uuid.UUID(int=1)


def _who() -> dict[str, str]:
    who = {i: name for name, ids in (MANY | TWICE).items() for i in ids.split()}
    return who | {i: f"only {i}" for i in ONCE.split()}


@dataclass
class Looked:
    picture: str
    person: str
    faces: list[Face]
    small: Face | None  # the largest face again, with the picture made so small that it is SMALL
    theirs: Any  # OpenCV's vector of the largest face it finds
    same_place: float  # OpenCV's vector at our landmarks, compared with ours
    overlap: float  # of our largest box and theirs
    count: int  # faces OpenCV finds

    @property
    def face(self) -> Face:
        return self.faces[0]


async def _get(url: str, client: httpx.AsyncClient, turn: asyncio.Semaphore) -> bytes | None:
    async with turn:
        for attempt in range(3):
            try:
                answer = await client.get(url)
            except httpx.HTTPError:
                await asyncio.sleep(2 * (attempt + 1))
                continue
            if answer.status_code == 200:
                return answer.content
            if answer.status_code in (403, 404):
                return None
            await asyncio.sleep(2 * (attempt + 1))
    return None


async def _fetch(ids: list[str]) -> tuple[dict[str, bytes], dict[str, bytes]]:
    turn = asyncio.Semaphore(8)
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:

        async def picture(nasa_id: str) -> bytes | None:
            base = f"https://images-assets.nasa.gov/image/{nasa_id}/{nasa_id}"
            for size in ("large", "medium", "orig"):
                if (data := await _get(f"{base}~{size}.jpg", client, turn)) is not None:
                    return data
            return None

        found = await asyncio.gather(*(picture(i) for i in ids))
    pinned = manifest.pinned()["people"].files
    models = {name: await files.fetch(file) for name, file in pinned.items()}
    return {i: d for i, d in zip(ids, found, strict=True) if d is not None}, models


def _overlap(a: Any, b: Any) -> float:
    across = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    down = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    shared = max(across, 0) * max(down, 0)
    return float(shared / (a[2] * a[3] + b[2] * b[3] - shared))


@pytest.fixture(scope="module")
def looked(tmp_path_factory: pytest.TempPathFactory) -> list[Looked]:
    cv2: Any = pytest.importorskip("cv2")
    who = _who()
    pictures, models = asyncio.run(_fetch(list(who)))
    assert len(pictures) > 0.8 * len(who), "NASA's pictures could not be fetched"
    folder: Path = tmp_path_factory.mktemp("models")
    paths: dict[str, str] = {}
    for name, data in models.items():
        paths[name] = str(folder / f"{name}.onnx")
        Path(paths[name]).write_bytes(data)
    detector, recogniser = _open_onnx(models["detect"]).raw, _open_onnx(models["embed"]).raw
    their_detector = cv2.FaceDetectorYN.create(paths["detect"], "", (640, 640), 0.8, 0.3, 5000)
    their_recogniser = cv2.FaceRecognizerSF.create(paths["embed"], "")

    def theirs(aligned: Any) -> Any:
        vector = their_recogniser.feature(aligned).reshape(-1)
        return vector / np.linalg.norm(vector)

    result: list[Looked] = []
    print(f"\nfetched {len(pictures)} of {len(who)} pictures")
    for nasa_id, data in pictures.items():
        bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        height, width = bgr.shape[:2]
        scale = min(1.0, 2048 / max(height, width))
        if scale < 1:
            width, height = round(width * scale), round(height * scale)
            bgr = cv2.resize(bgr, (width, height), interpolation=cv2.INTER_AREA)
        rgb = np.ascontiguousarray(bgr[:, :, ::-1])
        faces = look_at(detector, recogniser, rgb)
        if not faces:
            print(f"no face in {nasa_id} ({who[nasa_id]})")
            continue
        box = np.array(faces[0].box) * [width, height, width, height]

        # OpenCV looks at the whole picture at 640 pixels.
        down = min(1.0, 640 / max(height, width))
        less = cv2.resize(bgr, (round(width * down), round(height * down)))
        their_detector.setInputSize((less.shape[1], less.shape[0]))
        _, found = their_detector.detect(less)
        rows: Any = [] if found is None else np.array(found, dtype=np.float32)
        vector, overlap = None, 0.0
        if len(rows):
            rows[:, :14] /= down
            row = max(rows, key=lambda r: r[2] * r[3])
            overlap = _overlap(box, row)
            vector = theirs(their_recogniser.alignCrop(bgr, row))

        ours = detect(detector, rgb)[0]
        points = (ours.landmarks * [width, height]).reshape(-1)
        row = np.concatenate([box, points, [ours.score]]).astype(np.float32)[None]
        same_place = float(theirs(their_recogniser.alignCrop(bgr, row)) @ faces[0].vector)

        shrink = SMALL / min(box[2:])
        small = None
        if shrink < 1:
            size = (round(width * shrink), round(height * shrink))
            tiny = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)
            again = look_at(detector, recogniser, np.ascontiguousarray(tiny[:, :, ::-1]))
            small = again[0] if again else None
        result.append(
            Looked(nasa_id, who[nasa_id], faces, small, vector, same_place, overlap, len(rows))
        )
    return result


def _pairs(vectors: list[Any], people: list[str]) -> tuple[Any, Any, list[Any]]:
    """Likeness of pairs of the same person and of others, and all pairs (likeness, a, b, same)."""
    every = [
        (float(vectors[a] @ vectors[b]), a, b, people[a] == people[b])
        for a, b in combinations(range(len(people)), 2)
    ]
    return (
        np.array([p[0] for p in every if p[3]]),
        np.array([p[0] for p in every if not p[3]]),
        every,
    )


def _table(title: str, same: Any, other: Any) -> None:
    print(f"\n{title}: {len(same)} pairs of one person, {len(other)} of two")
    points = [0, 1, 5, 10, 25, 50, 75, 90, 99, 99.9, 100]
    print("  percentile " + " ".join(f"{p:>6}" for p in points))
    for name, values in (("same", same), ("different", other)):
        print(f"  {name:<10} " + " ".join(f"{v:6.3f}" for v in np.percentile(values, points)))
    print("  threshold: of one person missed, of two accepted")
    for at in (0.30, 0.363, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65):
        print(f"  {at:.3f}: {(same < at).mean():7.1%} {int((other >= at).sum()):6d}")


def test_our_numbers_are_opencvs(looked: list[Looked]) -> None:
    same_place = np.array([p.same_place for p in looked])
    overlap = np.array([p.overlap for p in looked if p.theirs is not None])
    whole = np.array([float(p.theirs @ p.face.vector) for p in looked if p.theirs is not None])
    print(f"\n{len(looked)} pictures with a face; OpenCV finds none in ", end="")
    print([p.picture for p in looked if p.theirs is None])
    for name, values in (
        ("vector at the same landmarks", same_place),
        ("box, intersection over union", overlap),
        ("vector, each with its own landmarks", whole),
    ):
        low, tenth, middle = np.percentile(values, [0, 10, 50])
        print(f"{name}: lowest {low:.3f}, tenth {tenth:.3f}, middle {middle:.3f}")
    print("another count of faces (ours, OpenCV's):", end=" ")
    print({p.picture: (len(p.faces), p.count) for p in looked if len(p.faces) != p.count})
    assert np.median(same_place) > 0.95
    assert np.median(overlap) > 0.8
    assert np.median(whole) > 0.9


def test_the_likeness_of_real_faces(looked: list[Looked]) -> None:
    people = [p.person for p in looked]
    same, other, every = _pairs([p.face.vector for p in looked], people)
    _table("Ours", same, other)
    seen = [p for p in looked if p.theirs is not None]
    _table("OpenCV", *_pairs([p.theirs for p in seen], [p.person for p in seen])[:2])
    small = [(p.person, p.small) for p in looked if p.small is not None]
    small_same, small_other, _ = _pairs([f.vector for _, f in small], [n for n, _ in small])
    _table(f"Ours, faces of {SMALL} pixels", small_same, small_other)
    for name, faces in (("quality", [p.face for p in looked]), ("small", [f for _, f in small])):
        values = np.percentile([f.quality for f in faces], [0, 5, 25, 50, 75, 95])
        print(f"{name}: {values.round(2)}")

    def named(pair: Any) -> str:
        parts = [
            f"{looked[i].person} {looked[i].picture} q{looked[i].face.quality:.2f}"
            for i in pair[1:3]
        ]
        return f"  {pair[0]:.3f} " + " / ".join(parts)

    print("most alike of two people")
    print("\n".join(named(p) for p in sorted((p for p in every if not p[3]), reverse=True)[:25]))
    print("least alike of one person")
    print("\n".join(named(p) for p in sorted(p for p in every if p[3])[:40]))
    assert np.median(same) > np.percentile(other, 99.9)


Row = tuple[str, str, Face]  # person, picture, face


def _rows(looked: list[Looked], *, small: bool) -> list[Row]:
    faces = [(p, p.small if small else p.face) for p in looked]
    return [(p.person, p.picture, face) for p, face in faces if face is not None]


def _faces(rows: list[Row]) -> Faces:
    return Faces(
        library_id=LIBRARY,
        vectors=np.stack([face.vector for _, _, face in rows]),
        quality=np.array([face.quality for _, _, face in rows], dtype=np.float32),
        pictures=[picture for _, picture, _ in rows],
        people=[None] * len(rows),
    )


def _group(looked: list[Looked], rules: Rules, *, small: bool) -> list[Counter[str]]:
    rows = _rows(looked, small=small)
    groups = new_groups(_faces(rows), rules)
    return [Counter(rows[row][0] for row in group) for group in groups]


def _assign(looked: list[Looked], rules: Rules, *, small: bool) -> Counter[str]:
    """Each person learned from three good faces; then everybody's other faces, and strangers'."""
    index = PeopleIndex(LIBRARY, rules)
    known: dict[str, list[Row]] = {}
    for row in _rows(looked, small=False):
        if row[0] in MANY and row[2].quality >= rules.good:
            known.setdefault(row[0], []).append(row)
    taught = {name: rows[:3] for name, rows in known.items() if len(rows) >= 3}
    for name, rows in taught.items():
        faces = _faces(rows)
        index.set_person(name, faces.vectors, faces.quality)
    used = {picture for rows in taught.values() for _, picture, _ in rows}
    rest = [row for row in _rows(looked, small=small) if row[1] not in used]
    given = index.assign(_faces(rest))
    outcome: Counter[str] = Counter()
    for number, (person, _, _) in enumerate(rest):
        to = given.get(number)
        if person in taught:
            outcome["right" if to == person else "missed" if to is None else "wrong"] += 1
        else:
            outcome["stranger left" if to is None else "stranger taken in"] += 1
    return outcome


def test_people_are_not_mixed(looked: list[Looked]) -> None:
    pictures = Counter(p.person for p in looked)
    print(f"\n{sum(n >= 3 for n in pictures.values())} people with three pictures or more")
    for small in (False, True):
        for link in (0.36, 0.40, 0.45, 0.50, 0.55, 0.60):
            groups = _group(looked, Rules(link=link), small=small)
            mixed = [dict(g) for g in groups if len(g) > 1]
            whole = {next(iter(g)) for g in groups if len(g) == 1}
            print(
                f"  small={small} link {link:.2f}: {len(groups)} groups, {len(whole)} people, "
                f"{sum(g.total() for g in groups)} faces, mixed {mixed}"
            )
        for assign in (0.45, 0.50, 0.55, 0.60):
            rules = Rules(assign=assign, assign_poor=assign + 0.1)
            outcome = dict(_assign(looked, rules, small=small))
            print(f"  small={small} assign {assign:.2f}: {outcome}")

    _, used = rules_of(manifest.model("people"))
    for small in (False, True):
        assert all(len(g) == 1 for g in _group(looked, used, small=small))
        outcome = _assign(looked, used, small=small)
        assert outcome["wrong"] == outcome["stranger taken in"] == 0


# Two people of whom there are portraits, and two pictures that show one or both with somebody.
ALONE = {
    "NHQ202009150005": "Meir",
    "jsc2018e083590_alt": "Meir",
    "iss062e116102": "Meir",
    "jsc2025e078605_alt": "Meir",
    "iss074e0365172": "Meir",
    "NHQ202009160004": "Koch",
    "jsc2018e095073_alt": "Koch",
}
TOGETHER = ("iss061e006798", "iss059e021250")


def test_pictures_of_two_people() -> None:
    """Why a face in a picture of two people is given to somebody, or left alone."""
    cv2: Any = pytest.importorskip("cv2")
    pictures, models = asyncio.run(_fetch([*ALONE, *TOGETHER]))
    detector, recogniser = _open_onnx(models["detect"]).raw, _open_onnx(models["embed"]).raw
    detecting, rules = rules_of(manifest.model("people"))
    rows: list[Row] = []
    for nasa_id, data in pictures.items():
        rgb = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)[:, :, ::-1]
        found = look_at(detector, recogniser, np.ascontiguousarray(rgb), detecting)
        some = found if nasa_id in TOGETHER else found[:1]
        rows += [(ALONE.get(nasa_id, f"? {i}"), nasa_id, f) for i, f in enumerate(some)]
    names = [f"{who} {picture} q{face.quality:.2f}" for who, picture, face in rows]
    faces = _faces(rows)
    alike = faces.vectors @ faces.vectors.T
    print()
    for i, (_, picture, _) in enumerate(rows):
        if picture in TOGETHER:
            others = " ".join(f"{names[j]}: {alike[i, j]:.3f};" for j in range(len(rows)) if j != i)
            print(f"{names[i]} | {others}")

    first = decide(faces, rules, lambda: None)
    people: list[Any] = [None] * len(rows)
    for number, group in enumerate(first.groups):
        print(f"group {number}: {[names[row] for row in group]}")
        assert len({rows[row][0] for row in group if rows[row][1] in ALONE}) <= 1
        for row in group:
            people[row] = number
    index = PeopleIndex(LIBRARY, rules)
    for number, group in enumerate(first.groups):
        index.set_person(number, faces.vectors[group], faces.quality[group])
    now = replace(faces, people=people)
    for row, person, value, lead in index._choices(now, lambda: None):  # pyright: ignore[reportPrivateUsage]
        print(f"left: {names[row]}: most like group {person}, {value:.3f}, ahead by {lead:.3f}")
    given = decide(now, rules, lambda: None).given
    print(f"the next grouping gives {[(names[row], person) for row, person in given.items()]}")
