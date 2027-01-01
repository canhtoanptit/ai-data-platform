"""What the validator does around its rules: injected ports, the report's `info`, secrets, closed schemas."""

from pathlib import Path
from typing import Any

import pytest

from aep.common.text import fold
from aep.registry.loader import PackBundle
from aep.registry.rules.schemautil import at_path, example, is_closed_schema
from tests.support.packs import pack_builder
from tests.unit.rules_support import KNOW_POL, edit, write

pytestmark = pytest.mark.unit


class Checker:
    def __init__(self, issues: list[str]) -> None:
        self.issues, self.seen = issues, []  # type: ignore[var-annotated]

    def check(
        self,
        tasks: Any,
        intent_spec: Any,
        entities: Any,
        request: str,
        bundle: PackBundle,
        *,
        existing: Any = None,
    ) -> list[str]:
        self.seen.append((len(tasks), request, entities))
        return self.issues


def validate_with(tmp_path: Path, checker: Checker | None) -> Any:
    b = pack_builder(tmp_path, "valid_plan")
    bundle = b.load()
    from aep import __version__
    from aep.registry.validator import validate_pack
    from tests.support.packs import HOSTS, TODAY_CLOCK

    return validate_pack(
        bundle,
        platform_version=__version__,
        granted_tier="isolated_remote",
        existing={},
        internal_hosts=HOSTS,
        plan_checker=checker,
        clock=TODAY_CLOCK,
    )


def test_c10_asks_the_injected_plan_checker_about_each_example(tmp_path: Path) -> None:
    checker = Checker([])
    assert validate_with(tmp_path, checker).issues == []
    assert checker.seen == [(3, "Compare sales for Q2 and Q3", {"periods": ["2026-Q2", "2026-Q3"]})]


def test_c10_reports_what_the_plan_checker_finds(tmp_path: Path) -> None:
    report = validate_with(tmp_path, Checker(["task `compare` binds an input the capability lacks"]))
    assert [(i.rule, i.severity) for i in report.issues] == [("C10", "error")]
    assert "binds an input" in report.issues[0].message and not report.valid


def test_without_a_plan_checker_c10_still_checks_that_examples_parse(tmp_path: Path) -> None:
    assert validate_with(tmp_path, None).valid


def test_sf27_is_checked_against_the_deployments_own_lists(tmp_path: Path) -> None:
    from aep.common.hosts import DeploymentHosts

    b = pack_builder(tmp_path, "valid_minimal")
    b.mutate(
        "tools/weather-provider-current.yaml",
        lambda d: d["spec"]["connector"]["egress"].update(allowedHosts=["api:8000", "wiki.corp.example"]),
    )
    assert "SF27" in {i.rule for i in b.validate().errors}  # the author's list does not know the host
    assert b.validate(internal_hosts=DeploymentHosts(["api"], ["localhost", "*.corp.example"])).valid


def test_sf28_notes_a_pushed_source_needs_the_tenants_agreement(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_knowledge")
    edit(
        "knowledge/collections-policy.yaml",
        **{"spec.trusted": True, "spec.trustBasis": "Published only by the policy team after review."},
    )(b)
    report = b.validate()
    assert report.valid and any(
        "kb.collections_policy" in line and "guards.trusted_sources" in line for line in report.info
    )


def test_sf28_has_nothing_to_note_for_a_source_of_the_packs_own_files(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_knowledge")
    edit(
        KNOW_POL,
        **{"spec.trusted": True, "spec.trustBasis": "Published only by the HR policy team after review."},
    )(b)
    assert b.validate().info == []


def test_sf31_lists_each_shared_credential_tool_with_its_capabilities(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    b.mutate(
        "tools/promise-find.yaml",
        lambda d: d["spec"]["connector"].update(
            auth={
                "mode": "oauth_client_credentials",
                "tokenUrl": "https://idp.example/token",
                "clientId": "c",
                "secret": "s",
                "sharedAccessBasis": "Reads open promises of all teams; every agent may see those.",
            }
        ),
    )
    report = b.validate()
    assert report.valid
    assert (
        len(report.info) == 1
        and "collections.promise.find" in report.info[0]
        and "Reads open promises" in report.info[0]
    )


@pytest.mark.parametrize(
    "secret",
    [
        "AKIAIOSFODNN7EXAMPLE",
        "-----BEGIN PRIVATE KEY-----",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "xoxb-1234567890-abcdefghij",
        "sk_live_abcdefghijklmnop1234",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij1234",
        'api_key: "k3J9sd8fh2Lq0pZx7Vb1Nm4Rt6"',
    ],
)
def test_sf12_recognises_each_kind_of_secret_and_names_the_line(tmp_path: Path, secret: str) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    write("README.md", f"# Notes\n\n{secret}\n")(b)
    report = b.validate()
    hits = [i for i in report.errors if i.rule == "SF12"]
    assert hits and hits[0].file == "README.md" and hits[0].path == "line 3"


def test_sf12_leaves_references_to_secrets_alone(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    b.mutate(
        "tools/weather-provider-current.yaml",
        lambda d: d["spec"].update(secrets={"api_key": "secret://pack.valid_minimal/weather-api-key"}),
    )
    assert b.validate().valid


def test_the_report_has_no_repeated_issue(tmp_path: Path) -> None:
    report = pack_builder(tmp_path, "valid_minimal").validate()
    keys = [(i.rule, i.file, i.path, i.message) for i in report.issues]
    assert len(keys) == len(set(keys))


def test_the_report_collects_every_issue_and_does_not_stop_at_the_first(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    edit(
        "capabilities/weather-current-read.yaml",
        **{"spec.authorization.permission": "platform.x", "metadata.version": "x"},
    )(b)
    edit("pack.yaml", **{"spec.platformCompat": ">=9.0"})(b)
    assert {"R2", "V2", "V5"} <= {i.rule for i in b.validate().errors}


# --- is_closed_schema (08 §12, SF29) ------------------------------------------------------------------------

CLOSED = {"type": "object", "additionalProperties": False, "properties": {"ok": {"type": "boolean"}}}


def obj(**props: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": props}


@pytest.mark.parametrize(
    "schema",
    [
        CLOSED,
        obj(level={"enum": list(range(50))}),
        obj(kind={"const": "fixed"}),
        obj(n={"type": "integer", "minimum": 0, "maximum": 100}),
        obj(n={"type": "integer", "minimum": -50, "maximum": 50}),
        obj(tags={"type": "array", "uniqueItems": True, "items": {"enum": ["a", "b"]}}),
        obj(inner=obj(ok={"type": "boolean"})),
        obj(ok={"type": "boolean"}, cited_calls={"type": "array", "items": {"type": "string"}}),
    ],
)
def test_closed_schemas(schema: dict[str, Any]) -> None:
    assert is_closed_schema(schema)


@pytest.mark.parametrize(
    "schema",
    [
        None,
        {},
        {"type": "boolean"},  # the root is an object
        {"type": "object", "properties": {"ok": {"type": "boolean"}}},  # additionalProperties not false
        {"type": "object", "additionalProperties": True, "properties": {}},
        {"type": "object", "additionalProperties": False},  # no properties
        obj(note={"type": "string"}),
        obj(day={"type": "string", "format": "date"}),
        obj(day={"enum": ["2026-01-01"], "format": "date"}),
        obj(score={"type": "number"}),
        obj(nothing={"type": "null"}),
        obj(n={"type": "integer", "minimum": 0, "maximum": 101}),
        obj(n={"type": "integer", "maximum": 5}),
        obj(n={"type": "integer", "minimum": 0}),
        obj(level={"enum": list(range(51))}),
        obj(level={"enum": []}),
        obj(level={"enum": [None, "a"]}),
        obj(level={"enum": [{"a": 1}]}),
        obj(tags={"type": "array", "items": {"enum": ["a"]}}),
        obj(tags={"type": "array", "uniqueItems": True, "items": {"type": "string"}}),
        obj(tags={"type": "array", "uniqueItems": True}),
        obj(r={"$ref": "#/$defs/x"}),
        obj(o={"oneOf": [{"type": "boolean"}]}),
        obj(o={"anyOf": [{"type": "boolean"}]}),
        obj(o={"allOf": [{"type": "boolean"}]}),
        obj(o={"not": {"type": "boolean"}}),
        obj(o={"if": {"type": "boolean"}}),
        obj(t={"type": ["boolean", "null"]}),
        obj(e={}),
        obj(inner={"type": "object", "properties": {"a": {"type": "boolean"}}}),
        obj(ok={"type": "boolean"}, extra={"type": "string"}),
        {**CLOSED, "patternProperties": {"^x": {"type": "string"}}},
        {**CLOSED, "$ref": "#/$defs/y"},
    ],
)
def test_schemas_that_are_not_closed(schema: Any) -> None:
    assert not is_closed_schema(schema)


def test_cited_calls_is_ignored_only_at_the_root_and_only_when_asked() -> None:
    with_calls = obj(ok={"type": "boolean"}, cited_calls={"type": "array", "items": {"type": "string"}})
    assert is_closed_schema(with_calls)
    assert not is_closed_schema(with_calls, ignore=())
    assert not is_closed_schema(obj(inner=with_calls))


def test_is_closed_never_says_true_by_default_for_an_unrecognised_keyword() -> None:
    assert not is_closed_schema(
        obj(x={"type": "boolean", "$dynamicRef": "#x"})
        | {"$anchor": "a"}
        | {"properties": {"x": {"minProperties": 1}}}
    )


# --- schema helpers ----------------------------------------------------------------------------------------


def test_at_path_follows_properties_items_and_local_refs() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/a"}},
        "$defs": {
            "a": {"type": "object", "properties": {"b": {"type": "array", "items": {"type": "string"}}}}
        },
    }
    assert at_path(schema, "a.b") == {"type": "array", "items": {"type": "string"}}
    assert at_path(schema, "a.b.0") == {"type": "string"}
    assert at_path(schema, "a.c") is None and at_path(None, "a") is None


def test_example_uses_examples_first_then_a_dummy_of_the_right_type() -> None:
    schema = {
        "type": "object",
        "properties": {
            "s": {"type": "string", "examples": ["hello"]},
            "n": {"type": "integer"},
            "l": {"type": "array", "items": {"type": "boolean"}},
            "e": {"enum": ["x", "y"]},
            "m": {"type": "string", "minLength": "oops"},
        },
    }
    assert example(schema, schema) == {"s": "hello", "n": 1, "l": [True], "e": "x", "m": "x"}


def test_fold_is_the_normalisation_of_05_3_1() -> None:
    assert fold("  HANOI \t today ") == "hanoi today"
    assert fold("Zürich") == "zurich"
    fullwidth = "".join(chr(0xFF00 + ord(c) - 0x20) for c in "Hanoi")
    assert fold(fullwidth) == "hanoi"  # NFKC: full-width letters
    assert fold("") == ""
    assert fold("Ha Noi") == "ha noi"
