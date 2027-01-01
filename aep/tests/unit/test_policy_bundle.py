"""The policy bundle and the pack policy check (rule SF9) without running OPA (WP-3.1).

- `authz.rego` is 04 §4.3, verbatim: the document is the specification of behaviour.
- `check_policy_ast` over ASTs that `opa parse --format json` gave for the files in
  tests/fixtures/policies/ (regenerate them with the pinned image if the parser's format ever changes; the
  security test runs the real parser on the same kinds of file).
- the allow-list of built-in functions, pinned, and the capabilities file made from it; the engine's refusal
  of what is not on it is the integration tests' (tests/integration/test_pack_policies.py).
- the build: `meta.rego`, the swap into the directory OPA watches, and a failure that leaves it untouched —
  with a stand-in for the OPA command line. The real command line is exercised by `make aep-policies`, the
  integration tests and tests/security/test_pack_policy_cannot_allow.py.
- migration 0004 is its part of 03 §6, verbatim.
"""

import importlib.util
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aep.policies import bundle
from aep.policies.bundle import (
    BundleError,
    OpaCli,
    OpaResult,
    OpaUnavailableError,
    build_bundle,
    check_policy_ast,
    install_bundle,
)
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.unit

AEP = Path(__file__).resolve().parents[2]
DOCS = AEP.parent / "docs" / "platform"
FIXTURES = AEP / "tests" / "fixtures" / "policies"


def rego_block(path: Path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    section = text[text.index(heading) :]
    following = re.search(r"\n### ", section[len(heading) :])
    section = section[: len(heading) + following.start()] if following else section
    match = re.search(r"```rego\n(.*?)```", section, re.DOTALL)
    assert match is not None
    return match.group(1)


def without_header(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    header = 0
    while lines[header].startswith("#"):
        header += 1
    return "".join(lines[header:])


def test_authz_rego_is_section_4_3_verbatim() -> None:
    assert without_header(AEP / "policies" / "platform" / "authz.rego") == rego_block(
        DOCS / "04-security-governance.md", "### 4.3 Baseline rules"
    )


def test_system_authz_rego_is_section_4_5_verbatim() -> None:
    """The engine's interface policy (04 §4.5): served with the bundle, it is what `--authorization=basic`
    asks before answering any call."""
    assert without_header(AEP / "policies" / "platform" / "system_authz.rego") == rego_block(
        DOCS / "04-security-governance.md", "### 4.5 Distribution"
    )


def ast(name: str) -> object:
    return json.loads((FIXTURES / f"{name}.ast.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("defines_allow", "not allow"),
        ("wrong_package", "the package must be aep.packs.p1"),
        ("imports_authz", "may not import data.aep.authz"),
        ("imports_data_aep", "may not import data.aep"),
        ("refers_to_authz", "may not refer to data.aep.authz"),
        ("computed_key", "may not refer to data.aep.authz"),
        ("whole_data", "may not refer to data.aep.authz"),
        ("function_head", "not a function deny"),
        ("ref_head", "not deny.extra"),
        ("computed_deny_name", 'deny is written `deny contains "<name>" if …`, the name a literal'),
        ("called_deny_name", 'deny is written `deny contains "<name>" if …`, the name a literal'),
        ("deny_complete", "deny is written `deny contains"),
        ("default_deny", "deny is written `deny contains"),
        ("bad_deny_name", 'the deny name "No-Teams" must match ^[a-z][a-z0-9_]{0,62}$'),
        ("long_deny_name", "must match ^[a-z][a-z0-9_]{0,62}$"),
        ("approval_false_if", "require_approval is written `require_approval if …` (true)"),
        ("approval_default_true", "require_approval is written `require_approval if …` (true)"),
        ("approval_value", "require_approval is written `require_approval if …` (true)"),
        ("else_branch", "require_approval may not have an else branch"),
    ],
)
def test_sf9_refuses(name: str, message: str) -> None:
    issues = check_policy_ast(ast(name), "p1")
    assert issues and all(i.rule == "SF9" and i.severity == "error" for i in issues)
    assert any(message in i.message for i in issues), [i.message for i in issues]


@pytest.mark.parametrize("name", ["valid", "assigned_true", "reads_other_data", "longest_deny_name"])
def test_sf9_accepts(name: str) -> None:
    assert check_policy_ast(ast(name), "p1") == []


def test_sf9_holds_the_package_to_the_pack() -> None:
    assert [i.message for i in check_policy_ast(ast("valid"), "p2")] == ["the package must be aep.packs.p2"]


def test_sf9_refuses_what_is_not_a_module() -> None:
    assert check_policy_ast([], "p1")[0].message == "the policy file did not parse to a module"


def test_the_allow_list_is_pinned() -> None:
    """The built-in functions a pack may call (04 §4.4). A change here is a change of what every pack may do:
    review it with the section, and the integration test that the engine still offers each name."""
    assert {category: sorted(names) for category, names in bundle.PACK_BUILTINS.items()} == {
        "language": ["assign", "eq", "internal.member_2", "internal.member_3"],
        "comparison": ["equal", "gt", "gte", "lt", "lte", "neq"],
        "arithmetic": sorted(
            "plus minus mul div rem abs ceil floor round to_number count sum product max min".split()
        ),
        "strings": sorted(
            "concat contains startswith endswith format_int indexof indexof_n lower upper replace split "
            "sprintf substring trim trim_left trim_prefix trim_right trim_space trim_suffix "
            "strings.any_prefix_match strings.any_suffix_match strings.count strings.replace_n "
            "strings.reverse".split()
        ),
        "regular expressions and globs": sorted(
            "regex.match regex.is_valid regex.find_n regex.find_all_string_submatch_n regex.split "
            "regex.replace regex.globs_match regex.template_match glob.match glob.quote_meta".split()
        ),
        "sets": ["and", "intersection", "or", "union"],
        "arrays": ["array.concat", "array.flatten", "array.reverse", "array.slice", "sort"],
        "objects": sorted(
            "object.get object.keys object.filter object.remove object.subset object.union "
            "object.union_n".split()
        ),
        "type checks": sorted(
            "is_array is_boolean is_null is_number is_object is_set is_string type_name".split()
        ),
        "time given in the input": sorted(
            "time.parse_rfc3339_ns time.parse_ns time.parse_duration_ns time.add_date time.diff time.date "
            "time.clock time.weekday".split()
        ),
    }
    assert len(bundle.PACK_BUILTIN_NAMES) == sum(len(v) for v in bundle.PACK_BUILTINS.values())  # no repeat


@pytest.mark.parametrize(
    "excluded",
    [
        "http.send",
        "net.lookup_ip_addr",
        "providers.aws.sign_req",
        "opa.runtime",
        "time.now_ns",
        "rand.intn",
        "uuid.rfc4122",
        "print",
        "internal.print",
        "trace",
        "crypto.sha256",
        "io.jwt.decode",
        "graphql.parse",
        "rego.parse_module",
        "json.match_schema",
        "json.verify_schema",
        "walk",
        "internal.template_string",
    ],
)
def test_what_04_keeps_out_is_not_on_the_list(excluded: str) -> None:
    assert excluded not in bundle.PACK_BUILTIN_NAMES


def test_the_capabilities_file_is_the_engines_cut_to_the_list(tmp_path: Path) -> None:
    opa = FakeOpa()
    path = bundle.pack_capabilities(opa, tmp_path)
    written = json.loads(path.read_text())
    assert sorted(b["name"] for b in written["builtins"]) == [
        "count",
        "eq",
        "internal.member_2",
        "startswith",
    ]
    assert written["features"] == ["rego_v1"] and written["future_keywords"] == ["in"]
    bundle.pack_capabilities(opa, tmp_path)
    assert [c for c in opa.calls if c[0] == "capabilities"] == [["capabilities", "--current"]]  # read once


def test_check_pack_files_compiles_and_tests_with_the_capabilities_file(tmp_path: Path) -> None:
    opa = FakeOpa()
    texts = {
        "policies/policy.rego": "package aep.packs.p1\n",
        "policies/policy_test.rego": "package aep.packs.p1_test\n",
    }
    assert bundle.check_pack_files(texts, "p1", opa=opa) == []
    check = next(c for c in opa.calls if c[0] == "check")
    test = next(c for c in opa.calls if c[0] == "test")
    for call in (check, test):
        capabilities = Path(call[call.index("--capabilities") + 1])
        assert capabilities.name == "capabilities.json"
        files = [Path(a) for a in call if a.endswith(".rego")]
        assert sorted(f.name for f in files) == ["policy.rego", "policy_test.rego"]
        assert all(f.parent != capabilities.parent for f in files)  # never loaded as data beside them
    assert check[:2] == ["check", "--strict"]


def test_check_pack_files_names_a_builtin_off_the_list(tmp_path: Path) -> None:
    refusal = json.dumps(
        {
            "errors": [
                {
                    "message": "undefined function internal.print",
                    "code": "rego_type_error",
                    "location": {"file": "/w/policies/policy_test.rego", "row": 7, "col": 2},
                }
            ]
        }
    )

    class Refusing(FakeOpa):
        def run(self, args: Sequence[str], *, mount: Path) -> OpaResult:
            if args[0] == "check":
                self.calls.append(list(args))
                return OpaResult(1, "", refusal)
            return super().run(args, mount=mount)

    opa = Refusing()
    texts = {"policies/policy.rego": "package aep.packs.p1\n", "policies/policy_test.rego": "x"}
    (issue,) = bundle.check_pack_files(texts, "p1", opa=opa)
    assert (issue.rule, issue.file, issue.path) == ("SF9", "policies/policy_test.rego", "line 7")
    assert issue.message == "print is not on the allow-list of built-in functions a pack may use (04 §4.4)"
    assert not any(c[0] == "test" for c in opa.calls)  # nothing is run that did not compile


def test_check_pack_files_needs_the_policy_file() -> None:
    (issue,) = bundle.check_pack_files({"policies/x_test.rego": "package x\n"}, "p1", opa=FakeOpa())
    assert issue.message == "Rego files under policies/ but no policies/policy.rego"


# --- the OPA command line ----------------------------------------------------------------------------------


def test_a_run_is_cut_off_at_thirty_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []

    def run(command: list[str], *, timeout: float, **_: object) -> object:
        seen.append(timeout)
        raise bundle.subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(bundle.subprocess, "run", run)
    assert bundle.OPA_TIMEOUT_S == 30
    with pytest.raises(OpaUnavailableError, match="did not finish within 30 s"):
        OpaCli(binary="/usr/local/bin/opa", docker="").run(["test", str(tmp_path)], mount=tmp_path)
    assert seen == [30]


def test_docker_pulls_a_missing_image_with_its_own_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[list[str], float]] = []

    class Done:
        def __init__(self, returncode: int) -> None:
            self.returncode, self.stdout, self.stderr = returncode, "{}", ""

    def run(command: list[str], *, timeout: float, **_: object) -> Done:
        seen.append((command, timeout))
        return Done(1 if command[1:3] == ["image", "inspect"] else 0)

    monkeypatch.setattr(bundle.subprocess, "run", run)
    opa = OpaCli(binary="", docker="/usr/bin/docker")
    opa.run(["version"], mount=tmp_path)
    opa.run(["version"], mount=tmp_path)
    assert [(c[1], t) for c, t in seen] == [("image", 30), ("pull", 180), ("run", 30), ("run", 30)]


def test_a_docker_run_that_times_out_is_killed_and_tried_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    class Done:
        returncode, stdout, stderr = 0, "{}", ""

    def run(command: list[str], *, timeout: float, **_: object) -> Done:
        seen.append(command)
        if command[1] == "run":
            raise bundle.subprocess.TimeoutExpired(command, timeout)
        return Done()

    monkeypatch.setattr(bundle.subprocess, "run", run)
    with pytest.raises(OpaUnavailableError, match="did not finish within 30 s"):
        OpaCli(binary="", docker="/usr/bin/docker").run(["version"], mount=tmp_path)
    verbs = [command[1] for command in seen]
    assert verbs == ["image", "run", "kill", "run", "kill"]
    first, second = (command[4] for command in seen if command[1] == "run")
    # Each attempt has its own container, and the one killed is the one that was started.
    assert first != second
    assert [command[2] for command in seen if command[1] == "kill"] == [first, second]


def test_a_stalled_docker_run_succeeds_on_the_second_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = 0

    class Done:
        returncode, stdout, stderr = 0, "ok", ""

    def run(command: list[str], *, timeout: float, **_: object) -> Done:
        nonlocal runs
        if command[1] == "run":
            runs += 1
            if runs == 1:
                raise bundle.subprocess.TimeoutExpired(command, timeout)
        return Done()

    monkeypatch.setattr(bundle.subprocess, "run", run)
    assert OpaCli(binary="", docker="/usr/bin/docker").run(["version"], mount=tmp_path).stdout == "ok"
    assert runs == 2


def test_without_opa_or_docker_the_command_line_says_so(tmp_path: Path) -> None:
    with pytest.raises(OpaUnavailableError, match=r"install `opa` 1\.23\.0"):
        OpaCli(binary="", docker="").run(["version"], mount=tmp_path)


def test_docker_runs_the_pinned_image_read_only_with_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    class Done:
        returncode, stdout, stderr = 0, "{}", ""

    def run(command: list[str], **_: object) -> Done:
        seen.append(command)
        return Done()

    monkeypatch.setattr(bundle.subprocess, "run", run)
    (tmp_path / "policy.rego").write_text("package x\n")
    OpaCli(binary="", docker="/usr/bin/docker").run(
        ["parse", "--format", "json", str(tmp_path / "policy.rego")], mount=tmp_path
    )
    inspect, command = seen
    assert inspect[1:3] == ["image", "inspect"] and inspect[-1] == bundle.OPA_IMAGE
    assert command[:4] == ["/usr/bin/docker", "run", "--rm", "--name"] and command[4].startswith("aep-opa-")
    assert command[5:7] == ["--network", "none"]
    assert (
        tuple(command[7:13])
        == bundle.OPA_DOCKER_LIMITS
        == ("--memory", "512m", "--cpus", "1", "--pids-limit", "128")
    )
    assert command[13:15] == ["-v", f"{tmp_path.resolve()}:/w:ro"]
    assert command[15] == bundle.OPA_IMAGE and "@sha256:" in bundle.OPA_IMAGE
    assert command[16:] == ["parse", "--format", "json", "/w/policy.rego"]
    with pytest.raises(ValueError, match="not under the mounted directory"):
        OpaCli(binary="", docker="/usr/bin/docker").run(["test", "/etc"], mount=tmp_path)


# --- the build ---------------------------------------------------------------------------------------------


class FakeOpa(OpaCli):
    """Answers like OPA for a valid file; `fail` names the command that fails."""

    def __init__(self, fail: str | None = None) -> None:
        super().__init__(binary="opa", docker="")
        self.fail = fail
        self.calls: list[list[str]] = []

    def run(self, args: Sequence[str], *, mount: Path) -> OpaResult:
        self.calls.append(list(args))
        if args[0] == self.fail:
            return OpaResult(1, "", f"{self.fail} failed: 1 error")
        if args[0] == "capabilities":
            names = ["count", "eq", "http.send", "internal.member_2", "startswith", "time.now_ns"]
            document = {
                "builtins": [{"name": n, "decl": {}} for n in names],
                "features": ["rego_v1"],
                "future_keywords": ["in"],
            }
            return OpaResult(0, json.dumps(document), "")
        if args[0] == "parse":
            name = (
                Path(args[-1]).read_text(encoding="utf-8").splitlines()[0].removeprefix("package aep.packs.")
            )
            return OpaResult(
                0, (FIXTURES / "valid.ast.json").read_text().replace('"p1"', json.dumps(name)), ""
            )
        return OpaResult(0, "PASS", "")


def make_tree(tmp_path: Path) -> tuple[Path, Path]:
    platform = tmp_path / "platform"
    platform.mkdir()
    (platform / "authz.rego").write_text("package aep.authz\n")
    (platform / "authz_test.rego").write_text("package aep.authz_test\n")
    packs = tmp_path / "packs"
    for name in ("alpha_pack", "beta_pack"):
        (packs / name / "policies").mkdir(parents=True)
        (packs / name / "pack.yaml").write_text(f"metadata:\n  id: {name}\n")
        (packs / name / "policies" / "policy.rego").write_text(f"package aep.packs.{name}\n")
        (packs / name / "policies" / "policy_test.rego").write_text(f"package aep.packs.{name}_test\n")
    (packs / "no_policy").mkdir()
    return platform, packs


def test_build_writes_meta_and_installs_every_file(tmp_path: Path) -> None:
    platform, packs = make_tree(tmp_path)
    out = tmp_path / "build"
    clock = FixedClock(datetime(2027, 1, 1, 9, tzinfo=UTC))
    seen_by_test: list[str] = []

    class Watching(FakeOpa):
        def run(self, args: Sequence[str], *, mount: Path) -> OpaResult:
            if args[0] == "test" and "--capabilities" not in args:
                root = Path(args[-1])
                seen_by_test.extend(sorted(p.relative_to(root).as_posix() for p in root.rglob("*.rego")))
            return super().run(args, mount=mount)

    opa = Watching()
    info = build_bundle(platform, bundle.packs_with_policies(packs), out, opa=opa, clock=clock)
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert files == [
        "meta.rego",
        "packs/alpha_pack/policy.rego",
        "packs/beta_pack/policy.rego",
        "platform/authz.rego",
    ]  # no test file is served, the platform's or a pack's (04 §4.5)
    # ... but the platform's tests were run, beside a copy of the bundle, after the bundle checked alone.
    checks = [c for c in opa.calls if c[0] in ("check", "test") and "--capabilities" not in c]
    assert [c[:2] for c in checks] == [["check", "--strict"], ["check", "--strict"], ["test", checks[2][1]]]
    assert checks[0][-1] != checks[2][-1]
    assert seen_by_test == [*files, "platform/authz_test.rego"]
    assert re.fullmatch(r"2027-01-01\.[0-9a-f]{12}", info.revision)
    assert info.revision.endswith(info.content_hash.removeprefix("sha256:")[:12])
    digest = bundle.file_hash(packs / "alpha_pack" / "policies" / "policy.rego")
    assert info.pack_policies["alpha_pack"] == digest
    meta = (out / "meta.rego").read_text()
    assert meta.splitlines()[1] == "package aep.meta"
    assert f'revision := "{info.revision}"' in meta and f'"alpha_pack": "{digest}"' in meta
    assert [s.source for s in info.sources] == ["platform", "alpha_pack", "beta_pack"]


def test_the_revision_follows_the_content(tmp_path: Path) -> None:
    platform, packs = make_tree(tmp_path)
    first = build_bundle(platform, bundle.packs_with_policies(packs), tmp_path / "b1", opa=FakeOpa())
    again = build_bundle(platform, bundle.packs_with_policies(packs), tmp_path / "b2", opa=FakeOpa())
    assert first.content_hash == again.content_hash
    (packs / "beta_pack" / "policies" / "policy.rego").write_text("package aep.packs.beta_pack\n# changed\n")
    changed = build_bundle(platform, bundle.packs_with_policies(packs), tmp_path / "b3", opa=FakeOpa())
    assert changed.content_hash != first.content_hash
    assert changed.pack_policies["alpha_pack"] == first.pack_policies["alpha_pack"]


@pytest.mark.parametrize("failing", ["check", "test", "parse"])
def test_a_failed_build_leaves_the_previous_bundle(tmp_path: Path, failing: str) -> None:
    platform, packs = make_tree(tmp_path)
    out = tmp_path / "build"
    build_bundle(platform, bundle.packs_with_policies(packs), out, opa=FakeOpa())
    before = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    (platform / "authz.rego").write_text("package aep.authz\n# the next version\n")
    with pytest.raises(BundleError):
        build_bundle(platform, bundle.packs_with_policies(packs), out, opa=FakeOpa(fail=failing))
    assert {p: p.read_bytes() for p in out.rglob("*") if p.is_file()} == before


def test_a_refused_pack_policy_is_named_and_nothing_is_installed(tmp_path: Path) -> None:
    platform, packs = make_tree(tmp_path)
    (packs / "beta_pack" / "policies" / "policy.rego").write_text("package aep.packs.someone_else\n")
    out = tmp_path / "build"
    with pytest.raises(BundleError) as refused:
        build_bundle(platform, bundle.packs_with_policies(packs), out, opa=FakeOpa())
    assert any("beta_pack" in line and "aep.packs.beta_pack" in line for line in refused.value.issues)
    assert not out.exists()


def test_install_replaces_files_in_place_and_removes_what_went(tmp_path: Path) -> None:
    out = tmp_path / "build"
    (out / "platform").mkdir(parents=True)
    (out / "platform" / "old.rego").write_text("package old\n")
    (out / "packs" / "gone").mkdir(parents=True)
    (out / "packs" / "gone" / "policy.rego").write_text("package aep.packs.gone\n")
    watched = out.stat().st_ino
    staged = tmp_path / "staged"
    (staged / "platform").mkdir(parents=True)
    (staged / "platform" / "authz.rego").write_text("package aep.authz\n")
    (staged / "meta.rego").write_text("package aep.meta\n")
    install_bundle(staged, out)
    assert out.stat().st_ino == watched  # the directory OPA has bind-mounted is never replaced
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == [
        "meta.rego",
        "platform",
        "platform/authz.rego",
    ]
    assert not list(out.rglob("*.next"))


def test_migration_0004_is_its_part_of_section_6_verbatim() -> None:
    spec = importlib.util.spec_from_file_location(
        "migration_0004", AEP / "migrations/versions/0004_policy_decisions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = (DOCS / "03-data-model.md").read_text(encoding="utf-8")
    section = text[text.index("## 6. Policy decisions and tool executions") :]
    (block, *_) = re.findall(r"```sql\n(.*?)```", section, re.DOTALL)
    ours = block[: block.index("create table runtime.tool_executions")]
    assert module.POLICY_DECISIONS == ours.rstrip("\n") + "\n"
    assert (module.revision, module.down_revision) == ("0004", "0003")
    assert module.RLS_TABLES == ("runtime.policy_decisions",)
