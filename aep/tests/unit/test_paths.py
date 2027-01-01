"""`aep.common.paths` (WP-4.1): the path grammar of 02 §9.2, reading a value at a path, and where a path lands
in a JSON Schema (05 §5.2)."""

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aep.common.paths import (
    PathError,
    PathNotFound,
    definite_child,
    extract,
    parse_path,
    pointer,
    resolve_in_schema,
)

pytestmark = pytest.mark.unit

OUTPUT = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "total": {"type": "number"},
        "rows": {
            "type": "array",
            "maxItems": 50,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"team": {"type": "string"}, "amount": {"type": "number"}},
            },
        },
        "meta": {
            "type": "object",
            "additionalProperties": True,
            "properties": {"source": {"type": "string"}},
        },
        "counts": {"type": "object", "additionalProperties": {"type": "integer"}},
        "pair": {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}], "items": False},
        "either": {
            "anyOf": [
                {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string"}}},
                {"type": "null"},
            ]
        },
        "by_code": {"type": "object", "patternProperties": {"^[A-Z]{3}$": {"type": "number"}}},
    },
}


def test_parse_valid_paths() -> None:
    assert parse_path("$") == ()
    assert parse_path("$.total") == ("total",)
    assert parse_path("$.rows[0].team") == ("rows", 0, "team")
    assert parse_path("$[3]") == (3,)
    assert parse_path("$.a_b.C9[12][0]._x") == ("a_b", "C9", 12, 0, "_x")
    assert parse_path("$.rows[007]") == ("rows", 7)  # the invoker reads `[007]` as 7 too


@pytest.mark.parametrize(
    "text",
    [
        "",
        "total",
        ".total",
        "$.",
        "$..total",
        "$.*",
        "$[*]",
        "$.rows[*].team",
        "$.rows[?(@.amount > 5)]",
        "$.rows[-1]",
        "$.rows[0:2]",
        "$.rows['team']",
        '$["total"]',
        "$.total + 1",
        "$.a-b",
        "$.9lives",
        "$.rows[0",
        "$.rows[]",
        "$ .total",
        "$.tötal",
        "$.rows[0]team",
        "$$",
        "@.total",
        "$.rows[" + "9" * 40 + "]",
    ],
)
def test_reject_wildcards_filters_and_expressions(text: str) -> None:
    with pytest.raises(PathError) as raised:
        parse_path(text)
    # The message names a position, never the text (a path is model output).
    assert text not in str(raised.value) or text in ("", "$")


def test_a_path_error_never_repeats_the_path() -> None:
    hostile = "$.name]" + "secret-4111111111111111"
    with pytest.raises(PathError) as raised:
        parse_path(hostile)
    assert "4111" not in str(raised.value)


def test_extract_nested_and_indexed() -> None:
    value = {"total": 12.5, "rows": [{"team": "early", "amount": 3}, {"team": "late", "amount": 4}]}
    assert extract(value, "$") is value
    assert extract(value, "$.total") == 12.5
    assert extract(value, "$.rows[1].team") == "late"
    assert extract(value, ("rows", 0, "amount")) == 3
    for missing in ("$.nope", "$.rows[2]", "$.total.x", "$.rows.team", "$[0]"):
        with pytest.raises(PathNotFound):
            extract(value, missing)
    # No coercion: an index never reads an object, a name never reads a list.
    with pytest.raises(PathNotFound):
        extract({"0": "x"}, "$[0]")
    with pytest.raises(PathNotFound):
        extract([1, 2], ("0",))


def test_resolve_found_unknown_allowed_invalid() -> None:
    found = resolve_in_schema(OUTPUT, "$.rows[0].team")
    assert found.outcome == "found" and found.node == {"type": "string"}
    assert resolve_in_schema(OUTPUT, "$").outcome == "found"
    assert resolve_in_schema(OUTPUT, "$.total").node == {"type": "number"}
    # Into an object that takes keys it does not declare: allowed, but nothing more is known.
    assert resolve_in_schema(OUTPUT, "$.meta.anything.deeper").outcome == "unknown_allowed"
    assert resolve_in_schema(OUTPUT, "$.meta.source").outcome == "found"
    # A map whose values have one schema: the key resolves to it.
    assert resolve_in_schema(OUTPUT, "$.counts.early").node == {"type": "integer"}
    assert resolve_in_schema(OUTPUT, "$.by_code.USD").node == {"type": "number"}
    assert resolve_in_schema(OUTPUT, "$.pair[1]").node == {"type": "integer"}
    # A name no pattern matches, where `additionalProperties` is not said: JSON Schema allows it.
    assert resolve_in_schema(OUTPUT, "$.by_code.usd").outcome == "unknown_allowed"
    # Contradictions.
    for path in (
        "$.nope",
        "$.total.x",
        "$.total[0]",
        "$.rows.team",
        "$.rows[50]",
        "$.rows[0].nope",
        "$.pair[2]",
        "$.counts.early.x",
        "$.rows[*]",
    ):
        assert resolve_in_schema(OUTPUT, path).outcome == "invalid", path
    # Branches: the best of `anyOf`.
    assert resolve_in_schema(OUTPUT, "$.either.a").outcome == "found"
    assert resolve_in_schema(OUTPUT, "$.either.b").outcome == "invalid"


def test_resolve_through_all_of_and_schemas_that_say_nothing() -> None:
    schema = {
        "allOf": [
            {"type": "object", "properties": {"a": {"type": "string"}}},
            {"type": "object", "properties": {"b": {"type": "number"}}},
        ]
    }
    assert resolve_in_schema(schema, "$.a").outcome == "found"
    assert resolve_in_schema({}, "$.anything[3]").outcome == "unknown_allowed"
    assert resolve_in_schema(True, "$.x").outcome == "unknown_allowed"
    assert resolve_in_schema(False, "$.x").outcome == "invalid"
    closed_all = {"allOf": [{"type": "object", "additionalProperties": False, "properties": {}}]}
    assert resolve_in_schema(closed_all, "$.a").outcome == "invalid"


def test_definite_child_is_none_where_branches_decide() -> None:
    assert definite_child(OUTPUT, "total") == {"type": "number"}
    assert definite_child(OUTPUT["properties"]["rows"], 7) == OUTPUT["properties"]["rows"]["items"]
    assert definite_child(OUTPUT["properties"]["either"], "a") is None
    assert definite_child(OUTPUT["properties"]["meta"], "other") is None
    assert definite_child(None, "x") is None


def test_a_long_path_is_walked_without_recursion() -> None:
    nested: dict[str, object] = {"type": "string"}
    for _ in range(3000):
        nested = {"type": "object", "properties": {"a": nested}}
    text = "$" + ".a" * 3000
    started = time.perf_counter()
    assert len(parse_path(text)) == 3000
    assert resolve_in_schema(nested, text).outcome == "found"
    assert resolve_in_schema(OUTPUT, "$" + ".meta" + ".a" * 100_000).outcome == "unknown_allowed"
    assert time.perf_counter() - started < 2


def test_deeply_nested_branches_stop_at_a_bound() -> None:
    schema: dict[str, object] = {"type": "string"}
    for _ in range(100):
        schema = {"anyOf": [{"type": "object", "properties": {"a": schema}}]}
    assert resolve_in_schema(schema, "$" + ".a" * 100).outcome == "invalid"


def test_pointer_spells_segments() -> None:
    assert pointer(()) == "/" and pointer(("rows", 0, "team")) == "/rows/0/team"


_names = st.from_regex(r"[A-Za-z_][A-Za-z0-9_]{0,8}", fullmatch=True)
_segments = st.lists(st.one_of(_names, st.integers(min_value=0, max_value=10**6)), max_size=8)


@given(_segments)
def test_parse_reads_back_what_the_grammar_writes(segments: list[str | int]) -> None:
    text = "$" + "".join(f"[{s}]" if isinstance(s, int) else f".{s}" for s in segments)
    assert parse_path(text) == tuple(segments)


@given(st.text(max_size=60))
def test_parse_answers_any_text_with_segments_or_a_path_error(text: str) -> None:
    try:
        parse_path(text)
    except PathError:
        pass
