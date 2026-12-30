import pytest

from ucp_mcp.canonical import canonical, dumps
from ucp_mcp.errors import InvalidParamsError
from ucp_mcp.tools import cursor

KEY = cursor.request_key({"query": "kurta", "pagination": {"limit": 5}})
INDEX = "ab" * 32


def test_cursor_round_trip_and_is_deterministic():
    c = cursor.encode(20, KEY, INDEX)
    assert c == cursor.encode(20, KEY, INDEX)
    assert cursor.decode(c, KEY, INDEX) == 20
    assert cursor.decode(None, KEY, INDEX) == 0


def test_request_key_ignores_pagination_only():
    assert (
        cursor.request_key({"query": "kurta", "pagination": {"limit": 50, "cursor": "x"}}) == KEY
    )
    assert cursor.request_key({"query": "kurtas"}) != KEY


@pytest.mark.parametrize(
    "bad", ["!!!", "e30", cursor.encode(5, "other", INDEX), cursor.encode(5, KEY, "cd" * 32)]
)
def test_bad_or_foreign_cursor_is_invalid_params(bad):
    with pytest.raises(InvalidParamsError):
        cursor.decode(bad, KEY, INDEX)


def test_canonical_sorts_keys_recursively_and_dumps_compactly():
    obj = {"b": [{"z": 1, "a": 2}], "a": 3.9, "c": "₹"}
    assert list(canonical(obj)) == ["a", "b", "c"]
    assert list(canonical(obj)["b"][0]) == ["a", "z"]
    assert dumps(obj) == '{"a":3.9,"b":[{"a":2,"z":1}],"c":"₹"}'
    with pytest.raises(ValueError):
        dumps({"x": float("nan")})
