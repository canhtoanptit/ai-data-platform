import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aep import __version__
from aep.cli import app

pytestmark = pytest.mark.unit


def test_version_command_prints_the_platform_version() -> None:
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__ == "1.0.0"


def test_the_commands_of_this_work_package_exist() -> None:
    for group, command in (("db", "upgrade"), ("audit", "verify"), ("dev", "seed")):
        result = CliRunner().invoke(app, [group, command, "--help"])
        assert result.exit_code == 0, result.output


def test_dev_seed_is_refused_outside_dev_and_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEP_ENV", "staging")
    result = CliRunner().invoke(app, ["dev", "seed"])
    assert result.exit_code == 2
    assert "refused" in result.output


@pytest.mark.parametrize("tenant", ["Acme", "acme;", ""])
def test_audit_verify_refuses_a_malformed_tenant(tenant: str) -> None:
    result = CliRunner().invoke(app, ["audit", "verify", "--tenant", tenant])
    assert result.exit_code == 2
    assert "not a tenant id" in result.output


def test_db_upgrade_needs_its_configuration(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["db", "upgrade", "--config", str(tmp_path / "missing.ini")])
    assert result.exit_code == 2
    assert "no Alembic configuration" in result.output


def test_version_needs_no_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AEP_ENV", raising=False)
    assert CliRunner().invoke(app, ["version"]).exit_code == 0


@pytest.mark.parametrize(
    "command",
    [["dev", "seed"], ["audit", "verify", "--tenant", "acme"], ["db", "upgrade", "--config", "alembic.ini"]],
)
def test_commands_refuse_without_an_environment(monkeypatch: pytest.MonkeyPatch, command: list[str]) -> None:
    monkeypatch.delenv("AEP_ENV", raising=False)
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 2
    assert result.output.strip() == "refused: AEP_ENV must be set: dev, test, staging or prod"


@pytest.mark.parametrize(
    "anchor",
    [["--anchor-seq", "3"], ["--anchor-hash", "0" * 64], ["--anchor-seq", "0", "--anchor-hash", "0" * 64]],
)
def test_audit_verify_refuses_half_or_malformed_anchor(anchor: list[str]) -> None:
    result = CliRunner().invoke(app, ["audit", "verify", "--tenant", "acme", *anchor])
    assert result.exit_code == 2
    assert "anchor" in result.output


def test_the_application_refuses_to_start_without_an_environment() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AEP_")}
    result = subprocess.run(
        [sys.executable, "-c", "import aep.api.main"], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert result.stderr.strip() == "aep: refusing to start: AEP_ENV must be set: dev, test, staging or prod"
