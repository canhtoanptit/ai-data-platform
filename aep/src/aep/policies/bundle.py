"""The policy bundle: built from the platform's rules and each pack's policy file, checked, then served
(04 §4.2, §4.4). Build time only — `aep policies build`, `make aep-policies` and the pack validator (rule SF9)
call this module; no request does.

`build_bundle(platform_dir, pack_dirs, out_dir)`:

1. copies the platform's rules (`platform_dir/*.rego` but the `*_test.rego` files) to `platform/`, and each
   pack's `policies/policy.rego` to `packs/<pack_id>/policy.rego`, refusing the build when `check_pack_files`
   (rule SF9) finds anything in the pack's policy or its tests — the platform's own files are not held to the
   pack's rules;
2. writes `meta.rego` (`package aep.meta`): `revision` = `<UTC date>.<short hash of the served files>`, the
   full `content_hash`, the `sources` and `pack_policies` = `{pack_id: "sha256:<hash of its policy file>"}` —
   what the activation precondition compares a release with (04 §4.2);
3. runs `opa check --strict` on the bundle as it will be served, then `opa check --strict` and `opa test` on a
   copy of it beside the platform's test files. **No test file is served** (04 §4.5): the platform's tests and
   a pack's are run where the bundle is assembled and never copied into it — a test package in the engine
   would be one more thing evaluated, and one more thing reachable;
4. only then puts it in `out_dir`. Everything is built in a directory of its own first, so any failure leaves
   the previous bundle as it was. `out_dir` itself is never replaced — OPA has it bind-mounted and watches it
   — so each file is written beside its place under a name OPA does not load and renamed into it (atomic per
   file), `meta.rego` last, and what the new bundle no longer has is removed after.

`check_pack_files(texts, pack_id)` is rule SF9 (04 §4.4, 08 §12) over a pack's Rego files:

- the structure, by walking the policy file's AST (`opa parse --format json`, `check_policy_ast`): the
  package is `data.aep.packs.<pack_id>`; the only rules are `deny`, written `deny contains "<name>" if …`
  with the name a literal matching `DENY_NAME`, and `require_approval`, written `require_approval if …`
  (true) or `default require_approval := false` — no function, no ref head, no `else`, no other value;
  nothing imports or refers to `data.aep.authz`, nor to `data` or `data.aep` whole or by a computed key;
- the built-in functions, **by the engine**: the policy and its tests are compiled and tested with a
  capabilities file (`pack_capabilities`) that is the engine's own (`opa capabilities --current`) with its
  built-ins cut to `PACK_BUILTINS` — `opa check --strict --capabilities`, then `opa test --capabilities`. A
  function a later engine adds is refused until it is added to the list here.

Because the baseline reads only `packs[input.resource.pack_id].deny` and `.require_approval`, a pack that
passes cannot produce an allow, nor reach a decision about another pack's resources.

`OpaCli` runs the `opa` binary from `PATH` (the platform image carries it), or — on a host without it —
`docker run --rm` of the pinned OPA image with the directory mounted read-only; when neither works it says so.
Every run is cut off at `OPA_TIMEOUT_S`; the Docker form first makes sure the image is there, with
`OPA_PULL_TIMEOUT_S` for a pull, runs each command in a named container with no network and bounded memory,
processor and processes, kills that container when the run is cut off, and tries a run that timed out once
more (a stalled container runtime, far more often than a slow policy).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from aep.common.clock import Clock, SystemClock
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.issues import Issue, error
from aep.policies.models import BundleSource
from aep.sdk.pack_yaml import load_pack_yaml

# The image the stack runs (deploy/compose/aep.yml), by digest: the multi-architecture index, so the same pin
# serves an arm64 laptop and an amd64 runner.
OPA_IMAGE: Final = (
    "openpolicyagent/opa:1.23.0-static"
    "@sha256:5eda3af02ff7b2c5f12bbf893a5bdebfde3adb8d6338e7fcf1f37d90b819e88d"
)
# 08 §12, SF9: `opa test` passes within 30 seconds — and every other run during validation is held to it.
OPA_TIMEOUT_S: Final = 30
OPA_PULL_TIMEOUT_S: Final = 180
# What one containerised run may use: a policy check needs little, and a file written to exhaust the host gets
# no more than this.
OPA_DOCKER_LIMITS: Final = ("--memory", "512m", "--cpus", "1", "--pids-limit", "128")
POLICY_FILE: Final = "policies/policy.rego"
_PACK_RULES: Final = frozenset({"deny", "require_approval"})
DENY_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,62}")

# The built-in functions a pack's policy and its tests may call (04 §4.4), by the categories of that section.
# This is the one place the list is written; the engine enforces it through `pack_capabilities`. Out, and why:
# http.send, net.*, providers.* (the network); opa.runtime (the process); time.now_ns, rand.intn, uuid.rfc4122
# (a decision is reproducible from its input — the time is input.context.time); print, trace (they would write
# the input into the engine's log); crypto.*, io.jwt.*, graphql.*, rego.*, json.match_schema,
# json.verify_schema, walk and the rest (no decision needs them).
PACK_BUILTINS: Final[Mapping[str, tuple[str, ...]]] = {
    # What the language itself compiles to: `:=`, `=` and `in` (with and without a key).
    "language": ("assign", "eq", "internal.member_2", "internal.member_3"),
    "comparison": ("equal", "neq", "gt", "gte", "lt", "lte"),
    "arithmetic": (
        "plus",
        "minus",
        "mul",
        "div",
        "rem",
        "abs",
        "ceil",
        "floor",
        "round",
        "to_number",
        "count",
        "sum",
        "product",
        "max",
        "min",
    ),
    "strings": (
        "concat",
        "contains",
        "startswith",
        "endswith",
        "format_int",
        "indexof",
        "indexof_n",
        "lower",
        "upper",
        "replace",
        "split",
        "sprintf",
        "substring",
        "trim",
        "trim_left",
        "trim_prefix",
        "trim_right",
        "trim_space",
        "trim_suffix",
        "strings.any_prefix_match",
        "strings.any_suffix_match",
        "strings.count",
        "strings.replace_n",
        "strings.reverse",
    ),
    "regular expressions and globs": (
        "regex.match",
        "regex.is_valid",
        "regex.find_n",
        "regex.find_all_string_submatch_n",
        "regex.split",
        "regex.replace",
        "regex.globs_match",
        "regex.template_match",
        "glob.match",
        "glob.quote_meta",
    ),
    # `&` and `|`; the difference `-` is `minus`, above.
    "sets": ("and", "or", "intersection", "union"),
    "arrays": ("array.concat", "array.slice", "array.reverse", "array.flatten", "sort"),
    "objects": (
        "object.get",
        "object.keys",
        "object.filter",
        "object.remove",
        "object.subset",
        "object.union",
        "object.union_n",
    ),
    "type checks": (
        "is_array",
        "is_boolean",
        "is_null",
        "is_number",
        "is_object",
        "is_set",
        "is_string",
        "type_name",
    ),
    # A time given in the input (input.context.time, an argument): parsed, compared, moved, taken apart.
    "time given in the input": (
        "time.parse_rfc3339_ns",
        "time.parse_ns",
        "time.parse_duration_ns",
        "time.add_date",
        "time.diff",
        "time.date",
        "time.clock",
        "time.weekday",
    ),
}
PACK_BUILTIN_NAMES: Final = frozenset(name for names in PACK_BUILTINS.values() for name in names)


class OpaUnavailableError(RuntimeError):
    """Neither an `opa` binary nor Docker could run the engine's command line."""


class OpaTimeoutError(OpaUnavailableError):
    """A run was cut off at its time limit."""


class BundleError(RuntimeError):
    """The bundle was not built; the previous one is untouched. `issues` says why, one line each."""

    def __init__(self, message: str, issues: Sequence[str] = ()) -> None:
        super().__init__(message if not issues else f"{message}:\n" + "\n".join(issues))
        self.issues = list(issues)


@dataclass(frozen=True)
class OpaResult:
    returncode: int
    stdout: str
    stderr: str


class OpaCli:
    def __init__(
        self,
        *,
        binary: str | None = None,
        docker: str | None = None,
        image: str = OPA_IMAGE,
        timeout_s: int = OPA_TIMEOUT_S,
        pull_timeout_s: int = OPA_PULL_TIMEOUT_S,
    ) -> None:
        self._binary = binary if binary is not None else shutil.which("opa")
        self._docker = docker if docker is not None else shutil.which("docker")
        self._image = image
        self._timeout = timeout_s
        self._pull_timeout = pull_timeout_s
        self._image_ready = False
        self._capabilities: dict[str, Any] | None = None

    def run(self, args: Sequence[str], *, mount: Path) -> OpaResult:
        """`opa <args>`, cut off at `timeout_s`. Every path in `args` must lie under `mount`, the one
        directory a container may read."""
        if self._binary:
            return self._run([self._binary, *args], self._timeout)
        if not self._docker:
            raise OpaUnavailableError(
                "the OPA command line is not available: install `opa` 1.23.0 on PATH, or Docker to run "
                f"{self._image}"
            )
        root = mount.resolve()
        inside = [_inside(arg, root) for arg in args]
        self._ensure_image()
        # Killing the `docker run` client does not stop its container, so each run is named and a run that
        # times out has its container killed. A run that takes a fifth of a second and then times out has met
        # a stalled container runtime far more often than a slow policy: it is tried once more, and a policy
        # that really does not finish fails twice, within 2 x `timeout_s`.
        for attempt in (1, 2):
            name = f"aep-opa-{uuid.uuid4().hex[:12]}"
            command = [self._docker, "run", "--rm", "--name", name, "--network", "none", *OPA_DOCKER_LIMITS]
            command += ["-v", f"{root}:/w:ro", self._image, *inside]
            try:
                return self._run(command, self._timeout)
            except OpaTimeoutError:
                self._kill(name)
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")

    def _kill(self, name: str) -> None:
        """Stop a container whose client was cut off; it may already be gone, and that is fine."""
        if self._docker:
            try:
                subprocess.run(
                    [self._docker, "kill", name], capture_output=True, text=True, timeout=10, check=False
                )
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _run(self, command: Sequence[str], timeout: int) -> OpaResult:
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise OpaTimeoutError(f"the OPA command line did not finish within {timeout} s") from None
        except OSError as exc:
            raise OpaUnavailableError(f"the OPA command line did not run: {type(exc).__name__}") from None
        return OpaResult(done.returncode, done.stdout, done.stderr)

    def _ensure_image(self) -> None:
        """The pinned image is on this host before the first run, so a pull is not charged to a run's
        `timeout_s`."""
        if self._image_ready or not self._docker:
            return
        present = self._run(
            [self._docker, "image", "inspect", "--format", "{{.Id}}", self._image], self._timeout
        )
        if present.returncode != 0:
            pulled = self._run([self._docker, "pull", "--quiet", self._image], self._pull_timeout)
            if pulled.returncode != 0:
                raise OpaUnavailableError(f"the OPA image could not be pulled: {self._image}")
        self._image_ready = True

    def current_capabilities(self, mount: Path) -> dict[str, Any]:
        """`opa capabilities --current`: what this engine offers, read once per `OpaCli`."""
        if self._capabilities is None:
            result = self.run(["capabilities", "--current"], mount=mount)
            try:
                document = json.loads(result.stdout) if result.returncode == 0 else None
            except ValueError:
                document = None
            if not isinstance(document, dict) or not isinstance(document.get("builtins"), list):
                raise OpaUnavailableError("the OPA command line did not give its capabilities")
            self._capabilities = document
        return self._capabilities


def _inside(arg: str, root: Path) -> str:
    """A host path under `root` as the container sees it (`/w/...`); any other argument unchanged."""
    if not arg.startswith("/"):
        return arg
    resolved = Path(arg).resolve()
    if resolved == root:
        return "/w"
    if root in resolved.parents:
        return "/w/" + resolved.relative_to(root).as_posix()
    raise ValueError(f"{arg} is not under the mounted directory {root}")


# --- the pack's policy file (SF9) ---------------------------------------------------------------------------


def _ref_name(terms: Any) -> str | None:
    """`data.aep.authz.x` for a ref whose terms are a var followed by strings; None for anything else."""
    if not isinstance(terms, list) or not terms:
        return None
    head = terms[0]
    if not isinstance(head, dict) or head.get("type") != "var":
        return None
    parts = [str(head.get("value"))]
    for term in terms[1:]:
        if not isinstance(term, dict) or term.get("type") != "string":
            break
        parts.append(str(term.get("value")))
    return ".".join(parts)


_AUTHZ_PATH: Final = ("data", "aep", "authz")


def _could_reach_authz(terms: Any) -> bool:
    """A ref into `data` that names the baseline, or could: `data.aep.authz…`, but also `data` or `data.aep`
    read whole, or followed by a key computed at evaluation (`data.aep[k]`), from which the baseline is one
    step away. (A pack that read the baseline would also be a recursion the bundle's `opa check` refuses;
    this says so at validation, by name.)"""
    if not isinstance(terms, list) or not terms:
        return False
    head = terms[0]
    if not isinstance(head, dict) or head.get("type") != "var" or head.get("value") != "data":
        return False
    constant = ["data"]
    for term in terms[1:]:
        if not isinstance(term, dict) or term.get("type") != "string":
            break
        constant.append(str(term.get("value")))
    if tuple(constant[:3]) == _AUTHZ_PATH:
        return True
    return tuple(constant) == _AUTHZ_PATH[: len(constant)]  # `data`, `data.aep`: whole, or a computed key


def _data_refs(node: Any) -> Iterator[Any]:
    """The term lists of every ref in the AST."""
    if isinstance(node, dict):
        if node.get("type") == "ref":
            yield node.get("value")
        for value in node.values():
            yield from _data_refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _data_refs(value)


_DENY_FORM: Final = 'deny is written `deny contains "<name>" if …`, the name a literal'
_APPROVAL_FORM: Final = (
    "require_approval is written `require_approval if …` (true) or `default require_approval := false`"
)


def _form_problem(rule: dict[str, Any], head: dict[str, Any], name: str) -> str | None:
    """What is wrong with the form of a `deny` or `require_approval` rule (04 §4.4), or None."""
    if rule.get("else"):
        return f"{name} may not have an else branch"
    if name == "deny":
        key = head.get("key")
        if rule.get("default") or "value" in head or not isinstance(key, dict) or key.get("type") != "string":
            return _DENY_FORM
        literal = str(key.get("value"))
        if not DENY_NAME.fullmatch(literal):
            return f'the deny name "{literal}" must match ^[a-z][a-z0-9_]{{0,62}}$'
        return None
    value = head.get("value")
    expected = not rule.get("default")  # a rule says true; only the default says false
    if "key" in head or not isinstance(value, dict) or value.get("type") != "boolean":
        return _APPROVAL_FORM
    return None if value.get("value") is expected else _APPROVAL_FORM


def check_policy_ast(ast: Any, pack_id: str, file: str = POLICY_FILE) -> list[Issue]:
    """The checks of SF9 over an AST as `opa parse --format json` gives it. Pure: no command is run."""
    if not isinstance(ast, dict):
        return [error("SF9", file, "", "the policy file did not parse to a module")]
    issues: list[Issue] = []
    package = _ref_name((ast.get("package") or {}).get("path"))
    if package != f"data.aep.packs.{pack_id}":
        issues.append(error("SF9", file, "package", f"the package must be aep.packs.{pack_id}"))
    for item in ast.get("imports") or []:
        path = (item.get("path") or {}).get("value") if isinstance(item, dict) else None
        if _could_reach_authz(path):
            shown = _ref_name(path) or "data"
            issues.append(
                error(
                    "SF9", file, "import", f"a pack policy may not import {shown}: it reaches data.aep.authz"
                )
            )
    for index, rule in enumerate(ast.get("rules") or []):
        head = rule.get("head") if isinstance(rule, dict) else None
        if not isinstance(head, dict):
            issues.append(error("SF9", file, f"rules[{index}]", "a rule without a head"))
            continue
        ref = head.get("ref")
        name = _ref_name(ref)
        simple = isinstance(ref, list) and len(ref) == 1
        if not simple or name not in _PACK_RULES or head.get("args"):
            shown = f"a function {name}(…)" if head.get("args") else (name or "?")
            issues.append(
                error(
                    "SF9",
                    file,
                    f"rules[{index}]",
                    f"a pack policy defines only deny and require_approval, not {shown}",
                )
            )
            continue
        problem = _form_problem(rule, head, name)
        if problem is not None:
            issues.append(error("SF9", file, f"rules[{index}]", problem))
    if any(_could_reach_authz(terms) for terms in _data_refs(ast.get("rules") or [])):
        issues.append(error("SF9", file, "rules", "a pack policy may not refer to data.aep.authz"))
    return issues


def _complaint(result: OpaResult) -> str:
    """The parser's first complaint: with `--format json` its errors are JSON on stdout."""
    try:
        errors = json.loads(result.stdout).get("errors") or []
        first = errors[0]
        return f"{first.get('message')} (line {(first.get('location') or {}).get('row')})"
    except (ValueError, AttributeError, IndexError, TypeError):
        lines = (result.stderr or result.stdout).strip().splitlines()
        return lines[0] if lines else "opa parse failed"


def parse_policy(path: Path, *, opa: OpaCli | None = None) -> tuple[Any, str | None]:
    """The AST of a Rego file, or (None, the parser's first complaint)."""
    path = path.resolve()
    result = (opa or OpaCli()).run(["parse", "--format", "json", str(path)], mount=path.parent)
    if result.returncode != 0:
        return None, _complaint(result)
    try:
        return json.loads(result.stdout), None
    except ValueError:
        return None, "opa parse gave no JSON"


def validate_pack_policy(path: Path, pack_id: str, *, opa: OpaCli | None = None) -> list[Issue]:
    """Rule SF9 for one pack's `policies/policy.rego` (04 §4.4)."""
    ast, problem = parse_policy(path, opa=opa)
    if ast is None:
        return [error("SF9", POLICY_FILE, "", f"the policy file does not parse: {problem}")]
    return check_policy_ast(ast, pack_id)


def pack_capabilities(opa: OpaCli, directory: Path) -> Path:
    """Write `directory/capabilities.json`: the engine's own capabilities with its built-ins cut to
    `PACK_BUILTINS`. Never inside a directory OPA serves or tests — a JSON file there would be loaded as
    data."""
    current = opa.current_capabilities(directory)
    allowed = [b for b in current["builtins"] if isinstance(b, dict) and b.get("name") in PACK_BUILTIN_NAMES]
    path = directory / "capabilities.json"
    path.write_text(json.dumps({**current, "builtins": allowed}, sort_keys=True), encoding="utf-8")
    path.chmod(0o644)
    return path


_UNDEFINED: Final = re.compile(r"undefined function (\S+)")


def _engine_issues(result: OpaResult, what: str) -> list[Issue]:
    """`opa check --format json`'s errors, one issue each, a built-in outside the list named as such."""
    try:
        errors = json.loads(result.stderr or result.stdout).get("errors") or []
    except (ValueError, AttributeError):
        errors = []
    issues = []
    for found in errors[:20] if isinstance(errors, list) else []:
        if not isinstance(found, dict):
            continue
        location = found.get("location") or {}
        file = "policies/" + Path(str(location.get("file") or "")).name
        message = str(found.get("message"))
        undefined = _UNDEFINED.fullmatch(message)
        if undefined:
            builtin = undefined.group(1).removeprefix("internal.")  # `print` compiles to internal.print
            message = f"{builtin} is not on the allow-list of built-in functions a pack may use (04 §4.4)"
        issues.append(error("SF9", file, f"line {location.get('row')}", message))
    if not issues:
        lines = [line for line in (result.stdout + result.stderr).splitlines() if line.strip()][:5]
        issues.append(error("SF9", "policies/", what, "; ".join(lines) or f"{what} failed"))
    return issues


def check_pack_files(texts: Mapping[str, str], pack_id: str, *, opa: OpaCli | None = None) -> list[Issue]:
    """Rule SF9 over a pack's Rego files, `{"policies/<name>.rego": text}` — the policy file and its tests,
    the only files the command line sees. The structure first (`check_policy_ast`); then the engine compiles
    the files with `pack_capabilities` (`opa check --strict --capabilities`) and, when nothing was found, runs
    the tests the same way (`opa test --capabilities`) — each run within `OPA_TIMEOUT_S`. Raises
    `OpaUnavailableError` when the command line cannot run or does not finish."""
    opa = opa or OpaCli()
    if POLICY_FILE not in texts:
        return [error("SF9", "policies/", "", "Rego files under policies/ but no policies/policy.rego")]
    with tempfile.TemporaryDirectory(prefix="aep-sf9-") as tmp:
        root = Path(tmp).resolve()
        folder = root / "policies"
        folder.mkdir()
        for rel, text in sorted(texts.items()):
            (folder / rel.removeprefix("policies/")).write_text(text, encoding="utf-8")
        capabilities = pack_capabilities(opa, root)
        _readable(root)
        issues = validate_pack_policy(folder / "policy.rego", pack_id, opa=opa)
        if any("does not parse" in i.message for i in issues):
            return issues
        files = [str(path) for path in sorted(folder.glob("*.rego"))]
        checked = opa.run(
            ["check", "--strict", "--format", "json", "--capabilities", str(capabilities), *files], mount=root
        )
        if checked.returncode != 0:
            issues += _engine_issues(checked, "opa check")
        if issues:
            return issues
        tested = opa.run(["test", "--capabilities", str(capabilities), *files], mount=root)
        if tested.returncode != 0:
            lines = [line for line in (tested.stdout + tested.stderr).splitlines() if line.strip()][:5]
            issues.append(error("SF9", "policies/", "opa test", "; ".join(lines) or "opa test failed"))
        return issues


def pack_rego_texts(pack_dir: Path) -> dict[str, str]:
    """The Rego files directly under a pack's `policies/` — its policy and its tests, the files SF9 reads."""
    return {
        f"policies/{path.name}": path.read_text(encoding="utf-8")
        for path in sorted((pack_dir / "policies").glob("*.rego"))
    }


# --- the build ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BundleInfo:
    revision: str
    content_hash: str
    sources: list[BundleSource]
    pack_policies: dict[str, str]
    out_dir: Path


def file_hash(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def pack_id_of(pack_dir: Path) -> str:
    """The id the pack gives itself in `pack.yaml` (rule V2 holds it equal to the directory's name)."""
    try:
        document = load_pack_yaml((pack_dir / "pack.yaml").read_text(encoding="utf-8"))
        candidate = document["metadata"]["id"]
    except (OSError, yaml.YAMLError, KeyError, TypeError):
        candidate = None
    return candidate if isinstance(candidate, str) and candidate else pack_dir.name


def packs_with_policies(packs_dir: Path) -> list[Path]:
    """The pack directories under `packs_dir` that ship a policy file, by name."""
    if not packs_dir.is_dir():
        return []
    return sorted(d for d in packs_dir.iterdir() if d.is_dir() and (d / POLICY_FILE).is_file())


def _meta_rego(revision: str, content_hash: str, sources: list[BundleSource], packs: dict[str, str]) -> str:
    def literal(value: object) -> str:
        return json.dumps(value, sort_keys=True)

    return (
        "# Generated by `aep policies build`. Do not edit: the next build replaces it.\n"
        "package aep.meta\n\n"
        f"revision := {literal(revision)}\n\n"
        f"content_hash := {literal(content_hash)}\n\n"
        f"sources := {literal([s.model_dump() for s in sources])}\n\n"
        f"pack_policies := {literal(packs)}\n"
    )


def _readable(directory: Path) -> None:
    """A container's user reads what we wrote: `mkdtemp` makes a directory only its owner may enter."""
    for path in [directory, *directory.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)


def stage_bundle(
    platform_dir: Path,
    pack_dirs: Sequence[Path],
    staging: Path,
    *,
    opa: OpaCli | None = None,
    clock: Clock | None = None,
) -> BundleInfo:
    """Assemble and check a bundle in `staging` (which must be empty). Raises `BundleError`; writes nowhere
    else."""
    opa = opa or OpaCli()
    staging = staging.resolve()
    platform_files = sorted(p for p in platform_dir.glob("*.rego") if not p.name.endswith("_test.rego"))
    platform_tests = sorted(platform_dir.glob("*_test.rego"))
    if not platform_files:
        raise BundleError(f"no platform policy in {platform_dir}")
    entries: list[tuple[str, str]] = []
    (staging / "platform").mkdir(parents=True)
    for source in platform_files:
        shutil.copyfile(source, staging / "platform" / source.name)
        entries.append((f"platform/{source.name}", file_hash(source)))
    problems: list[str] = []
    packs: dict[str, str] = {}
    for pack_dir in pack_dirs:
        policy = pack_dir / POLICY_FILE
        if not policy.is_file():
            continue
        pack_id = pack_id_of(pack_dir)
        if pack_id in packs:
            problems.append(f"{pack_dir.name}: a second pack named {pack_id}")
            continue
        found = check_pack_files(pack_rego_texts(pack_dir), pack_id, opa=opa)
        problems += [f"{pack_id} {i.file} {i.path}: {i.message}" for i in found]
        target = staging / "packs" / pack_id
        target.mkdir(parents=True)
        shutil.copyfile(policy, target / "policy.rego")
        packs[pack_id] = file_hash(policy)
        entries.append((f"packs/{pack_id}/policy.rego", packs[pack_id]))
    if problems:
        raise BundleError("a pack policy is refused (SF9)", problems)
    platform_hash = "sha256:" + sha256_hex(
        canonical_json([e for e in entries if e[0].startswith("platform/")])
    )
    content_hash = "sha256:" + sha256_hex(canonical_json(sorted(entries)))
    sources = [BundleSource(source="platform", hash=platform_hash)] + [
        BundleSource(source=pack_id, hash=digest) for pack_id, digest in sorted(packs.items())
    ]
    now = (clock or SystemClock()).now()
    revision = f"{now:%Y-%m-%d}.{content_hash.removeprefix('sha256:')[:12]}"
    (staging / "meta.rego").write_text(_meta_rego(revision, content_hash, sources, packs), encoding="utf-8")
    _readable(staging)
    _opa_or_refuse(opa, ["check", "--strict", str(staging)], staging, "opa check --strict")
    with tempfile.TemporaryDirectory(prefix="aep-policies-tests-") as tmp:
        tested = Path(tmp).resolve() / "bundle"
        shutil.copytree(staging, tested)
        for source in platform_tests:
            shutil.copyfile(source, tested / "platform" / source.name)
        _readable(tested.parent)
        _opa_or_refuse(opa, ["check", "--strict", str(tested)], tested, "opa check --strict (with the tests)")
        _opa_or_refuse(opa, ["test", str(tested)], tested, "opa test")
    return BundleInfo(revision, content_hash, sources, packs, staging)


def _opa_or_refuse(opa: OpaCli, args: list[str], mount: Path, what: str) -> None:
    result = opa.run(args, mount=mount)
    if result.returncode != 0:
        lines = [line for line in (result.stdout + result.stderr).splitlines() if line.strip()]
        raise BundleError(f"{what} failed", lines[:40])


def install_bundle(staged: Path, out_dir: Path) -> None:
    """Put a checked bundle in place of `out_dir`'s contents, file by file, `meta.rego` last."""
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = {p.relative_to(staged) for p in staged.rglob("*") if p.is_file()}
    for rel in sorted(wanted, key=lambda r: (r.as_posix() == "meta.rego", r.as_posix())):
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(target.parent, 0o755)
        upcoming = target.with_name(target.name + ".next")  # not *.rego: OPA does not load it
        shutil.copyfile(staged / rel, upcoming)
        upcoming.chmod(0o644)
        os.replace(upcoming, target)
    for path in sorted(out_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        rel = path.relative_to(out_dir)
        if path.is_file() and rel not in wanted:
            path.unlink()
        elif path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def build_bundle(
    platform_dir: Path,
    pack_dirs: Sequence[Path],
    out_dir: Path,
    *,
    opa: OpaCli | None = None,
    clock: Clock | None = None,
) -> BundleInfo:
    with tempfile.TemporaryDirectory(prefix="aep-policies-") as tmp:
        staging = Path(tmp) / "bundle"
        info = stage_bundle(platform_dir, pack_dirs, staging, opa=opa, clock=clock)
        install_bundle(staging, out_dir)
    return BundleInfo(info.revision, info.content_hash, info.sources, info.pack_policies, out_dir)
