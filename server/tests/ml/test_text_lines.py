"""Finding and reading lines of text, with made-up answers of the models."""

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from openphotos.ml import text_lines as t
from openphotos.ml.faces_detect import ModelMismatch
from openphotos.ml.words import words

RULES = t.Rules()


def painted(height: int, width: int, *lines: tuple[float, float, float, float, float]) -> Any:
    """Chances of 0.9 inside turned rectangles (x, y, along, across, turn), 0 elsewhere."""
    y, x = np.mgrid[:height, :width]
    out = np.zeros((height, width), np.float32)
    for mx, my, along, across, turn in lines:
        u = (x - mx) * math.cos(turn) + (y - my) * math.sin(turn)
        v = -(x - mx) * math.sin(turn) + (y - my) * math.cos(turn)
        out[(abs(u) <= along / 2) & (abs(v) <= across / 2)] = 0.9
    return out


@pytest.mark.parametrize("turn", [0.0, 0.1, -0.35, 0.7, -0.75])
def test_a_line_is_found_where_it_is(turn: float) -> None:
    (found,) = t.places(painted(300, 400, (200, 150, 160, 12, turn)), RULES)
    assert (found.x, found.y) == pytest.approx((200, 150), abs=1)
    assert found.turn == pytest.approx(turn, abs=0.03)
    more = 160 * 12 * 1.4 / 172  # as PaddleOCR widens it
    assert (found.along, found.across) == pytest.approx((160 + more, 12 + more), abs=3)


def test_lines_are_apart_in_order_and_not_too_many() -> None:
    chances = painted(
        200,
        300,
        (220, 41, 60, 8, 0),
        (60, 40, 60, 8, 0),
        (100, 100, 150, 10, 0),
        (20, 160, 2, 2, 0),
    )
    chances[150:170, 200:260] = 0.3  # above the threshold for a pixel, not for a line
    found = t.in_order(t.places(chances, RULES))
    assert [round(p.x, -1) for p in found] == [60, 220, 100]
    assert len(t.places(chances, t.Rules(most=2))) == 2
    assert t.places(np.zeros((32, 32), np.float32), RULES) == []


def test_touching_at_a_corner_is_one_patch() -> None:
    mask = np.array([[1, 1, 0, 0, 1], [0, 0, 1, 0, 1], [0, 0, 0, 0, 0], [1, 0, 0, 0, 1]], bool)
    runs = t._runs(mask)
    patch = t._patches(runs, mask.shape[1])
    assert len(runs.row) == 6 and len(set(patch.tolist())) == 4
    assert patch[0] == patch[2] and patch[1] == patch[3]


class Reads:
    """A second model that reads bright columns: a letter for each 8 pixels, by their colour."""

    def __init__(self) -> None:
        self.shapes: list[tuple[int, ...]] = []

    def get_inputs(self) -> Any:
        return [SimpleNamespace(name="x")]

    def get_outputs(self) -> Any:
        return []

    def run(self, names: Any, given: Any, /) -> Any:
        (x,) = given.values()
        self.shapes.append(x.shape)
        level = x[:, 2, 8:40].mean(axis=1).reshape(len(x), -1, 8).mean(axis=2)  # red is last
        letter = np.rint((level + 1) * 2).astype(int)  # 0, 127, 255 are 0, 2, 4
        return [np.eye(5, dtype=np.float32)[letter]]


def test_a_line_is_read_level_wherever_it_points() -> None:
    known = ["?", "a", "?"]  # and a space, which is the brightest here
    strip = np.zeros((48, 400, 3), np.uint8)
    for start, level in ((40, 127), (120, 255), (200, 127), (232, 0), (264, 127)):
        strip[:, start : start + 32, 0] = level
    down = np.rot90(strip, -1).copy()  # its text runs down the picture
    for picture, along, across in ((strip, 400, 48), (down, 48, 400)):
        place = t.Place(picture.shape[1] / 2 - 0.5, picture.shape[0] / 2 - 0.5, along, across, 0)
        (line,) = t.read(Reads(), picture, [place], known, RULES)
        assert line.text == "a aa" and line.sure == 1
        assert "a aa" not in repr(line)


def test_long_and_short_lines_are_not_read_together() -> None:
    session, picture = Reads(), np.full((100, 4000, 3), 127, np.uint8)
    lines = [t.Place(2000, 50, n * 100, 48, 0) for n in (30, 1, 2, 3, 1, 2, 3, 2)]
    assert len(t.read(session, picture, lines, ["?", "a", "?"], RULES)) == 8
    assert [s[0] for s in session.shapes] == [7, 1]
    assert max(s[0] * s[3] for s in session.shapes) <= 3000


def test_letters() -> None:
    settings = "PostProcess:\n  character_dict:\n  - '!'\n  - '\"'\n  - ''''\n  - \\\n  - ä\n"
    assert t.letters(settings.encode()) == ["!", '"', "'", "\\", "ä"]
    for wrong in ("", "\n  character_dict:\n", "\n  character_dict:\nother: 1\n"):
        with pytest.raises(ModelMismatch):
            t.letters(wrong.encode())


def test_an_answer_of_another_model_is_refused() -> None:
    with pytest.raises(ModelMismatch):
        t.decode(np.zeros((1, 4, 9)), ["a"])


def test_words() -> None:
    assert words("Größe: 1.234,50 €") == ["grosse", "1", "234", "50"]
    assert words("CAFÉ Łódź İzmir ılık snake_case") == [
        "cafe",
        "lodz",
        "izmir",
        "ilik",
        "snake",
        "case",
    ]
    assert words("  -- ") == []
