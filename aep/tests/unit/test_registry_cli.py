"""`aep registry validate`, `aep registry export-schemas` and `aep pack new`."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aep.cli import app
from aep.registry.loader import load_pack
from tests.support.packs import PACKS_DIR, pack_builder
from tests.unit.rules_support import MIN_CAP, edit

pytestmark = pytest.mark.unit

runner = CliRunner()


def test_validate_a_clean_pack_prints_the_counts_and_exits_zero() -> None:
    result = runner.invoke(app, ["registry", "validate", str(PACKS_DIR / "valid_action")])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == "valid: 0 errors, 0 warnings"


def test_validate_a_minimal_pack_has_warnings_and_still_exits_zero() -> None:
    result = runner.invoke(app, ["registry", "validate", str(PACKS_DIR / "valid_minimal")])
    assert result.exit_code == 0
    assert result.output.splitlines()[0].startswith("valid: 0 errors, ")
    assert "warning K3" in result.output


def test_validate_an_evaluator_pack_has_no_k16_or_k17_line() -> None:
    result = runner.invoke(app, ["registry", "validate", str(PACKS_DIR / "valid_evaluator")])
    assert result.exit_code == 0 and "K16" not in result.output and "K17" not in result.output


def test_validate_exits_non_zero_only_on_errors(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    edit(MIN_CAP, **{"spec.authorization.permission": "platform.tenant.admin"})(b)
    result = runner.invoke(app, ["registry", "validate", str(b.root)])
    assert result.exit_code == 1
    assert "error   R2" in result.output and result.output.startswith("invalid: 1 errors")


def test_validate_as_json(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_minimal")
    edit(MIN_CAP, **{"spec.authorization.permission": "platform.tenant.admin"})(b)
    result = runner.invoke(app, ["registry", "validate", str(b.root), "--json"])
    report = json.loads(result.output)
    assert report["valid"] is False
    assert {"rule", "severity", "file", "path", "message"} <= set(report["issues"][0])


def test_validate_prints_the_reviewers_reading_list_for_a_shared_credential(tmp_path: Path) -> None:
    b = pack_builder(tmp_path, "valid_action")
    b.mutate(
        "tools/promise-find.yaml",
        lambda d: d["spec"]["connector"].update(
            auth={
                "mode": "api_key",
                "header": "X",
                "secret": "k",
                "sharedAccessBasis": "Read-only key for case lookups; every agent may see cases.",
            }
        ),
    )
    result = runner.invoke(app, ["registry", "validate", str(b.root)])
    assert result.exit_code == 0
    assert "info    collections_api.promise_find: Read-only key" in result.output
    assert "collections.promise.find" in result.output


def test_validate_refuses_without_an_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AEP_ENV")
    result = runner.invoke(app, ["registry", "validate", str(PACKS_DIR / "valid_minimal")])
    assert result.exit_code == 2


def test_export_schemas_writes_twelve_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aep.registry import schema_export

    monkeypatch.setattr(schema_export, "SCHEMA_DIR", tmp_path)
    result = runner.invoke(app, ["registry", "export-schemas"])
    assert result.exit_code == 0 and "wrote 12 schemas" in result.output
    assert len(list(tmp_path.glob("*.json"))) == 12


def test_pack_new_scaffolds_the_layout_of_08(tmp_path: Path) -> None:
    result = runner.invoke(app, ["pack", "new", "billing_pack", "--directory", str(tmp_path)])
    assert result.exit_code == 0, result.output
    root = tmp_path / "billing_pack"
    for d in ("intents", "capabilities", "tools", "schemas", "templates", "evaluations/datasets", "policies"):
        assert (root / d).is_dir()
    bundle = load_pack(root)
    assert not bundle.load_issues
    pack = bundle.of_kind("DomainPack")[0]
    assert pack.model is not None and pack.model.metadata.id == "billing_pack"
    # an empty pack is not a finished one, but it validates as what it is
    assert runner.invoke(app, ["registry", "validate", str(root)]).exit_code == 0


@pytest.mark.parametrize("bad", ["Billing", "x", "has-hyphen", "1pack"])
def test_pack_new_refuses_a_bad_id(tmp_path: Path, bad: str) -> None:
    result = runner.invoke(app, ["pack", "new", bad, "--directory", str(tmp_path)])
    assert result.exit_code == 2 and not list(tmp_path.iterdir())


def test_pack_new_refuses_an_existing_directory(tmp_path: Path) -> None:
    (tmp_path / "billing_pack").mkdir()
    assert runner.invoke(app, ["pack", "new", "billing_pack", "--directory", str(tmp_path)]).exit_code == 2


def test_export_schemas_refuses_a_read_only_package_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aep.registry import schema_export

    target = tmp_path / "manifests"
    target.mkdir()
    monkeypatch.setattr(schema_export, "SCHEMA_DIR", target)
    monkeypatch.setattr(schema_export.os, "access", lambda *_a, **_k: False)
    result = runner.invoke(app, ["registry", "export-schemas"])
    assert (
        result.exit_code == 2
        and "read-only" in result.output
        and len(result.output.strip().splitlines()) == 1
    )
