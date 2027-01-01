"""S22: a pack's policy can only tighten (04 §4.4), with the real OPA command line.

Rule SF9, through the validator as a release would meet it: a pack defining `allow`, a wrong package, a
call to `http.send` (off the allow-list the engine enforces), an import of `data.aep.authz` — each is
refused. And in a bundle evaluated by OPA: a
valid pack with an empty `deny` changes no decision; a pack that tries to `allow`, smuggled past the
validator straight into a bundle, still allows nothing the baseline denies.
"""

import json
import shutil
from pathlib import Path

import pytest

from aep.policies.bundle import OpaCli, stage_bundle
from aep.runtime.container import Container
from tests.support.policy_cases import CASES
from tests.support.registry import copy_packs

pytestmark = pytest.mark.security

AEP = Path(__file__).resolve().parents[2]
PLATFORM = AEP / "policies" / "platform"

VALID = (
    'package aep.packs.valid_minimal\n\ndeny contains "never" if false\n\ndefault require_approval := false\n'
)
REFUSED = {
    "defines allow": (
        'package aep.packs.valid_minimal\n\nallow if true\n\ndeny contains "x" if false\n',
        "defines only deny and require_approval, not allow",
    ),
    "wrong package": (
        'package aep.packs.someone_else\n\ndeny contains "x" if false\n',
        "the package must be",
    ),
    "http.send": (
        "package aep.packs.valid_minimal\n\n"
        'deny contains "remote" if http.send({"method": "GET", "url": "http://198.51.100.7/"})'
        ".status_code == 200\n",
        "http.send is not on the allow-list of built-in functions",
    ),
    "imports the baseline": (
        "package aep.packs.valid_minimal\n\nimport data.aep.authz\n\n"
        'deny contains "x" if authz.allow == false\n',
        "may not import data.aep.authz",
    ),
    "a test that reaches out": (VALID, "http.send is not on the allow-list of built-in functions"),
}


async def sf9(container: Container, tmp_path: Path, policy: str, test: str | None = None) -> list[str]:
    packs = copy_packs(tmp_path, "valid_minimal")
    folder = packs / "valid_minimal" / "policies"
    folder.mkdir()
    (folder / "policy.rego").write_text(policy, encoding="utf-8")
    if test is not None:
        (folder / "policy_test.rego").write_text(test, encoding="utf-8")
    from aep.registry.loader import load_pack

    report = await container.registry.installer.validate(load_pack(packs / "valid_minimal"))
    return [i.message for i in report.errors if i.rule == "SF9"]


@pytest.mark.parametrize("name", list(REFUSED))
async def test_sf9_refuses(container: Container, tmp_path: Path, name: str) -> None:
    policy, message = REFUSED[name]
    test = None
    if name == "a test that reaches out":
        test = (
            "package aep.packs.valid_minimal_test\n\n"
            'test_x if http.send({"method": "GET", "url": "http://198.51.100.7/"}).status_code == 200\n'
        )
    errors = await sf9(container, tmp_path, policy, test)
    assert any(message in e for e in errors), errors


async def test_sf9_accepts_a_valid_policy_and_runs_its_tests(container: Container, tmp_path: Path) -> None:
    passing = (
        "package aep.packs.valid_minimal_test\n\nimport data.aep.packs.valid_minimal\n\n"
        "test_ok if count(valid_minimal.deny) == 0\n"
    )
    assert await sf9(container, tmp_path / "a", VALID, passing) == []
    failing = passing.replace("== 0", "== 1")
    errors = await sf9(container, tmp_path / "b", VALID, failing)
    assert len(errors) == 1 and "FAIL" in errors[0], errors


# --- in a bundle, through OPA -------------------------------------------------------------------------------


def decide(opa: OpaCli, bundle: Path, document: dict[str, object]) -> dict[str, object]:
    (bundle / "input.json").write_text(json.dumps(document), encoding="utf-8")
    (bundle / "input.json").chmod(0o644)
    result = opa.run(
        [
            "eval",
            "--format",
            "json",
            "-d",
            str(bundle / "b"),
            "-i",
            str(bundle / "input.json"),
            "data.aep.authz.decision",
        ],
        mount=bundle,
    )
    assert result.returncode == 0, result.stderr
    value: dict[str, object] = json.loads(result.stdout)["result"][0]["expressions"][0]["value"]
    return value


def staged(tmp_path: Path, packs: dict[str, str], *, validated: bool = True) -> Path:
    """A bundle in `tmp_path/b`: the platform's rules and the given pack policies."""
    root = tmp_path / "packs"
    dirs = []
    for pack_id, policy in packs.items():
        (root / pack_id / "policies").mkdir(parents=True)
        (root / pack_id / "pack.yaml").write_text(f"metadata:\n  id: {pack_id}\n", encoding="utf-8")
        (root / pack_id / "policies" / "policy.rego").write_text(policy, encoding="utf-8")
        dirs.append(root / pack_id)
    if validated:
        stage_bundle(PLATFORM, dirs, tmp_path / "b")
    else:  # past the validator: copied in as they are
        stage_bundle(PLATFORM, [], tmp_path / "b")
        for pack_id, policy in packs.items():
            (tmp_path / "b" / "packs" / pack_id).mkdir(parents=True)
            (tmp_path / "b" / "packs" / pack_id / "policy.rego").write_text(policy, encoding="utf-8")
    for path in [tmp_path, *tmp_path.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    return tmp_path


SAMPLES = [
    c
    for c in CASES
    if c.name
    in {
        "allow",
        "permission.missing",
        "tenant.mismatch",
        "r3 asks for approval",
        "owner.mismatch",
        "service.not_permitted",
    }
]


def test_a_valid_pack_with_an_empty_deny_changes_no_decision(tmp_path: Path) -> None:
    opa = OpaCli()
    alone = staged(tmp_path / "alone", {})
    with_pack = staged(tmp_path / "with", {"quiet_pack": VALID.replace("valid_minimal", "quiet_pack")})
    assert len(SAMPLES) == 6
    for case in SAMPLES:
        baseline, combined = decide(opa, alone, case.document), decide(opa, with_pack, case.document)
        baseline.pop("policy_revision"), combined.pop("policy_revision")
        assert combined == baseline, case.name


def test_a_pack_that_tries_to_allow_allows_nothing(tmp_path: Path) -> None:
    """Even past the validator, the baseline reads `deny` and `require_approval` of a pack and nothing else:
    an `allow`, a `decision`, a `reasons` defined in a pack's package change nothing."""
    greedy = (
        "package aep.packs.greedy_pack\n\n"
        "allow := true\n\n"
        'decision := {"allow": true, "reasons": ["ok"]}\n\n'
        'reasons := ["ok"]\n\n'
        "deny := set()\n"
    )
    opa = OpaCli()
    bundle = staged(tmp_path, {"greedy_pack": greedy}, validated=False)
    for case in SAMPLES:
        decision = decide(opa, bundle, case.document)
        assert decision["reasons"] == case.reasons, case.name
        assert decision["allow"] is (case.reasons == ["ok"]), case.name


def test_the_validator_refuses_that_pack_before_it_gets_there(tmp_path: Path) -> None:
    from aep.policies.bundle import BundleError

    with pytest.raises(BundleError) as refused:
        staged(tmp_path, {"greedy_pack": "package aep.packs.greedy_pack\n\nallow := true\n"})
    assert any("not allow" in line for line in refused.value.issues)
    shutil.rmtree(tmp_path / "b", ignore_errors=True)
