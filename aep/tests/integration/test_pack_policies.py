"""A pack's policy files against the real OPA command line (WP-3.1; 04 §4.3, §4.4; 08 §12, SF9).

- The allow-list of built-in functions is enforced by the engine: each function 04 §4.4 keeps out is refused,
  in the policy file and in a test file, and every name on the list is one the pinned engine still has.
- The forms SF9 holds `deny` and `require_approval` to, through the real parser.
- A pack rule that passes SF9 yet errors when evaluated stops the decisions about its own pack's resources
  and no other: the baseline reads `packs[input.resource.pack_id]` only. The bundle is staged in a temporary
  directory and evaluated with `opa eval` — the served `build/` is never touched.

The command line is the `opa` binary or the pinned image through Docker; when neither runs, these tests fail
(plan rule 21), they do not skip.
"""

import json
from pathlib import Path

import pytest

from aep.policies.bundle import PACK_BUILTIN_NAMES, OpaCli, check_pack_files, stage_bundle
from tests.support.policy_cases import ALICE, WEATHER, doc, of_tenant, person

pytestmark = pytest.mark.integration

AEP = Path(__file__).resolve().parents[2]
PLATFORM = AEP / "policies" / "platform"
SAMPLE_PACK = AEP.parent / "domain_packs" / "sample_pack"


def test_allow_list_is_within_the_engine(tmp_path: Path) -> None:
    offered = {b["name"] for b in OpaCli().current_capabilities(tmp_path)["builtins"]}
    gone = sorted(PACK_BUILTIN_NAMES - offered)
    assert gone == [], f"on the allow-list but no longer offered by the engine: {gone}"


EXCLUDED = {
    "time.now_ns": "time.now_ns() > 0",
    "rand.intn": 'rand.intn("seed", 10) > 0',
    "uuid.rfc4122": 'uuid.rfc4122("seed") != ""',
    "opa.runtime": 'opa.runtime().env.HOME != ""',
    "http.send": 'http.send({"method": "GET", "url": "http://198.51.100.7/"}).status_code == 200',
    "print": 'print("x")',
    "trace": 'trace("x")',
    "net.lookup_ip_addr": 'count(net.lookup_ip_addr("example.com")) > 0',
    "crypto.sha256": 'crypto.sha256("a") == "b"',
    "io.jwt.decode": 'io.jwt.decode("a.b.c")[0].alg == "none"',
}

ALLOWED = 'package aep.packs.p1\n\ndeny contains "channel" if input.context.channel == "teams"\n'


def policy_using(expression: str) -> str:
    return f'package aep.packs.p1\n\ndeny contains "x" if {{\n\t{expression}\n}}\n'


@pytest.mark.parametrize("builtin", list(EXCLUDED))
def test_a_builtin_off_the_list_is_refused(builtin: str) -> None:
    issues = check_pack_files({"policies/policy.rego": policy_using(EXCLUDED[builtin])}, "p1")
    expected = f"{builtin} is not on the allow-list of built-in functions a pack may use (04 §4.4)"
    assert [(i.rule, i.file, i.message) for i in issues] == [("SF9", "policies/policy.rego", expected)], (
        issues
    )


def test_a_builtin_off_the_list_is_refused_in_a_tests_file() -> None:
    test = (
        "package aep.packs.p1_test\n\nimport data.aep.packs.p1\n\n"
        "test_teams if {\n\ttime.now_ns() > 0\n"
        '\t"channel" in p1.deny with input as {"context": {"channel": "teams"}}\n}\n'
    )
    issues = check_pack_files({"policies/policy.rego": ALLOWED, "policies/policy_test.rego": test}, "p1")
    assert [(i.file, i.message) for i in issues] == [
        (
            "policies/policy_test.rego",
            "time.now_ns is not on the allow-list of built-in functions a pack may use (04 §4.4)",
        )
    ]


def test_a_computed_deny_name_is_refused() -> None:
    computed = (
        'package aep.packs.p1\n\ndeny contains sprintf("channel_%s", [input.context.channel]) if '
        'input.context.channel == "teams"\n'
    )
    (issue,) = check_pack_files({"policies/policy.rego": computed}, "p1")
    assert issue.message == 'deny is written `deny contains "<name>" if …`, the name a literal'


def test_require_approval_false_under_a_condition_is_refused() -> None:
    policy = (
        "package aep.packs.p1\n\ndefault require_approval := false\n\n"
        'require_approval := false if input.resource.risk_tier == "R1"\n'
    )
    (issue,) = check_pack_files({"policies/policy.rego": policy}, "p1")
    assert issue.message.startswith("require_approval is written `require_approval if …` (true)")


def test_the_sample_pack_passes() -> None:
    texts = {
        f"policies/{path.name}": path.read_text(encoding="utf-8")
        for path in sorted((SAMPLE_PACK / "policies").glob("*.rego"))
    }
    assert set(texts) == {"policies/policy.rego", "policies/policy_test.rego"}
    assert check_pack_files(texts, "sample_pack") == []


# --- a pack rule in error -----------------------------------------------------------------------------------

# Passes SF9 — a literal name, allowed built-ins, an empty test suite — but an object comprehension that gives
# one key two values is a conflict the engine reports at evaluation, for any channel but "other".
IN_ERROR = (
    "package aep.packs.broken_pack\n\n"
    'deny contains "conflict" if {\n'
    '\tby_key := {"k": v | some v in [input.context.channel, "other"]}\n'
    '\tby_key.k == "teams"\n'
    "}\n"
)


def evaluate(opa: OpaCli, root: Path, document: dict[str, object]) -> tuple[int, dict[str, object]]:
    (root / "input.json").write_text(json.dumps(document), encoding="utf-8")
    (root / "input.json").chmod(0o644)
    result = opa.run(
        [
            "eval",
            "--format",
            "json",
            "-d",
            str(root / "b"),
            "-i",
            str(root / "input.json"),
            "data.aep.authz.decision",
        ],
        mount=root,
    )
    output: dict[str, object] = json.loads(result.stdout or result.stderr or "{}")
    return result.returncode, output


def test_a_pack_rule_in_error_stops_only_its_own_pack(tmp_path: Path) -> None:
    opa = OpaCli()
    packs = tmp_path / "packs"
    (packs / "broken_pack" / "policies").mkdir(parents=True)
    (packs / "broken_pack" / "pack.yaml").write_text("metadata:\n  id: broken_pack\n", encoding="utf-8")
    (packs / "broken_pack" / "policies" / "policy.rego").write_text(IN_ERROR, encoding="utf-8")
    assert check_pack_files({"policies/policy.rego": IN_ERROR}, "broken_pack", opa=opa) == []  # past SF9
    stage_bundle(PLATFORM, [packs / "broken_pack", SAMPLE_PACK], tmp_path / "b", opa=opa)
    for path in [tmp_path, *tmp_path.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)

    # Another pack's capability: answered, as if the broken pack were not there.
    code, answer = evaluate(opa, tmp_path, doc(ALICE, "capability.invoke", WEATHER, channel="teams"))
    assert code == 0, answer
    assert answer["result"][0]["expressions"][0]["value"]["reasons"] == ["ok"]  # type: ignore[index]

    # An administrative decision: answered.
    admin = doc(
        person("u-1", "acme", True, ["platform.tenant.admin"]),
        "tenant.admin",
        of_tenant("tenant", "acme", "acme", None),
        channel="teams",
    )
    code, answer = evaluate(opa, tmp_path, admin)
    assert code == 0, answer
    assert answer["result"][0]["expressions"][0]["value"]["allow"] is True  # type: ignore[index]

    # Its own capability: an engine error — which the platform's client turns into `policy.unavailable`.
    own = doc(ALICE, "capability.invoke", WEATHER | {"pack_id": "broken_pack"}, channel="teams")
    code, answer = evaluate(opa, tmp_path, own)
    assert code != 0
    assert any(e.get("code") == "eval_conflict_error" for e in answer.get("errors", [])), answer  # type: ignore[union-attr]
