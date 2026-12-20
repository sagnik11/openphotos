import pytest

from openphotos.storage import InvalidKey, validate_key, validate_prefix


@pytest.mark.parametrize(
    "key",
    ["a", "o/ab/0190a1b2-c3d4", "keys/lib_1.json", "x" * 200, "a.b/c.d", "A/B", ".hidden", "a..b"],
)
def test_valid_keys(key: str) -> None:
    assert validate_key(key) == key


@pytest.mark.parametrize(
    "key",
    ["", "/a", "a/", "a//b", "..", ".", "a/..", "../a", "a/./b", "a.", "a./b", "a b", "a\\b", "é"],
)
def test_invalid_keys(key: str) -> None:
    with pytest.raises(InvalidKey):
        validate_key(key)


def test_key_length_limit() -> None:
    ok = "/".join(["k" * 100] * 9) + "/" + "k" * 115  # exactly 1024 bytes
    assert len(ok) == 1024
    assert validate_key(ok) == ok
    with pytest.raises(InvalidKey):
        validate_key(ok + "k")
    with pytest.raises(InvalidKey):
        validate_key("k" * 201)


def test_invalid_key_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="key"):
        validate_key("")


@pytest.mark.parametrize("prefix", ["", "o/", "o/ab", "o/ab/", "keys", "a."])
def test_valid_prefixes(prefix: str) -> None:
    assert validate_prefix(prefix) == prefix


@pytest.mark.parametrize("prefix", ["/", "/o", "o//", "../", "o/../x", "o/./", "a b"])
def test_invalid_prefixes(prefix: str) -> None:
    with pytest.raises(InvalidKey):
        validate_prefix(prefix)
