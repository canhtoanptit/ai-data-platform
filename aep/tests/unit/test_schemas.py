"""Pack schemas are checked with RE2 for `pattern` and `patternProperties`, so no pack can stall the loop."""

import time

import pytest

from aep.common.schemas import PackSchemaValidator, check_pack_schema, validate_instance, walk_schema

pytestmark = pytest.mark.unit


def obj(**props: object) -> dict[str, object]:
    return {"type": "object", "additionalProperties": False, "properties": props}


def test_schema_pattern_is_linear() -> None:
    schema = obj(name={"type": "string", "pattern": "^(a+)+$"})
    started = time.perf_counter()
    violations = validate_instance(schema, {"name": "a" * 5000 + "b"})
    assert time.perf_counter() - started < 1.0
    assert [v.path for v in violations] == ["/name"]
    assert validate_instance(schema, {"name": "aaaa"}) == []


def test_pattern_is_a_search_not_a_full_match() -> None:
    schema = {"type": "string", "pattern": "ab"}
    assert validate_instance(schema, "xxabxx") == [] and validate_instance(schema, "xx")


def test_pattern_properties_use_the_same_engine() -> None:
    schema = {
        "type": "object",
        "patternProperties": {"^(x+)+$": {"type": "integer"}},
        "additionalProperties": True,
    }
    started = time.perf_counter()
    assert (
        validate_instance(schema, {"x" * 5000 + "y": "not an integer", "xx": 1}) == []
    )  # first key does not match
    assert [v.path for v in validate_instance(schema, {"xxx": "text"})] == ["/xxx"]
    assert time.perf_counter() - started < 1.0
    assert PackSchemaValidator.VALIDATORS["patternProperties"].__module__ == "aep.common.schemas"


def test_violations_do_not_repeat_the_value() -> None:
    secret = "SECRET-VALUE-4242"
    schema = obj(
        a={"type": "integer"}, b={"enum": ["x"]}, c={"type": "string", "pattern": "^ok$"}, d={"const": 1}
    )
    violations = validate_instance(schema, {"a": secret, "b": secret, "c": secret, "d": secret})
    assert len(violations) == 4
    assert all(secret not in v.message and secret not in v.path for v in violations)


def test_other_keywords_still_work() -> None:
    schema = {
        "type": "object",
        "required": ["a"],
        "additionalProperties": False,
        "properties": {"a": {"type": "integer", "maximum": 3}},
    }
    assert validate_instance(schema, {"a": 2}) == []
    assert {v.path for v in validate_instance(schema, {"a": 9, "z": 1})} == {"/a", "/"}
    assert validate_instance(schema, {}) != []


def test_check_pack_schema_accepts_a_nested_quantifier_and_refuses_what_re2_refuses() -> None:
    assert check_pack_schema(obj(a={"type": "string", "pattern": "^(a+)+$"})) == []
    bad = check_pack_schema(obj(a={"type": "string", "pattern": "(?<=x)y"}))
    assert len(bad) == 1 and "/properties/a/pattern" in bad[0] and "RE2" in bad[0]
    keys = check_pack_schema(
        {"type": "object", "additionalProperties": True, "patternProperties": {"(?=x)": {"type": "string"}}}
    )
    assert len(keys) == 1 and "patternProperties" in keys[0]


def test_check_pack_schema_finds_patterns_anywhere_in_the_document() -> None:
    schema = {
        "$defs": {"id": {"type": "string", "pattern": r"(a)\1"}},
        "type": "array",
        "items": {"anyOf": [{"propertyNames": {"pattern": "(?<!x)y"}}, {"$ref": "#/$defs/id"}]},
    }
    assert len(check_pack_schema(schema)) == 2
    assert len(walk_schema(schema)) == 6


def test_check_pack_schema_still_checks_the_schema_itself() -> None:
    assert check_pack_schema({"type": "bogus"})[0].startswith("not a valid draft 2020-12 schema")


def test_format_is_an_annotation_only() -> None:
    assert validate_instance({"type": "string", "format": "date"}, "not a date") == []
    assert validate_instance({"type": "string", "format": "regex"}, "(") == []


def test_additional_properties_does_not_run_the_backtracking_engine() -> None:
    # The stock keyword matches every key against `patternProperties` with `re`; this one must stay linear.
    schema = {
        "type": "object",
        "patternProperties": {"^(x+)+$": {"type": "string"}},
        "additionalProperties": False,
    }
    started = time.perf_counter()
    assert [v.path for v in validate_instance(schema, {"x" * 5000 + "y": "v"})] == ["/"]
    assert validate_instance(schema, {"xxx": "v"}) == []
    assert time.perf_counter() - started < 1.0
    loose = {**schema, "additionalProperties": {"type": "integer"}}
    assert [v.path for v in validate_instance(loose, {"xxx": "v", "other": "s"})] == ["/other"]


def test_unevaluated_properties_is_refused_in_a_pack_schema() -> None:
    schema = {"type": "object", "unevaluatedProperties": False}
    assert "unevaluatedProperties" in check_pack_schema(schema)[0]
    assert validate_instance(schema, {})
