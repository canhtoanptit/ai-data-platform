"""Reading a pack from a directory (08 §2): safe YAML only, nothing executed, nothing outside the pack.

`load_pack` never raises for a problem in the pack: it records each as an issue on the bundle and goes on,
so one run of the validator reports every failure. It reads YAML with `aep.sdk.pack_yaml` (safe, and no
anchors, aliases or merge keys), refuses symlinks and any path that leaves the pack's directory, and bounds
every file it reads.
"""

import json
import os
import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from fnmatch import fnmatch
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from pydantic import ValidationError

from aep.common.hashing import canonical_json, sha256_hex
from aep.registry.dataset_lines import LINE_MODELS
from aep.registry.issues import Issue, error
from aep.registry.manifests import (
    KIND_MODELS,
    CapabilityManifest,
    EntityTypeManifest,
    Envelope,
    EvaluationSuiteManifest,
    EvaluatorManifest,
    IntentManifest,
    KnowledgeSourceManifest,
    SemanticModelManifest,
    VerifiedQuery,
)
from aep.sdk.pack_yaml import PackYamlError, line_of, load_pack_yaml

# Bounds on what a pack may make the loader read. Packs are reviewed text, not data stores: a file
# beyond these is an error, not something to stream.
MAX_MANIFEST_BYTES = 1 * 1024 * 1024
MAX_DATASET_BYTES = 8 * 1024 * 1024
MAX_FILES = 5000
MAX_TOTAL_BYTES = 64 * 1024 * 1024

# Package data: the fixed semantic schemas ship inside the wheel (found through the package).
SEMANTIC_SCHEMA_DIR = files("aep") / "schemas" / "semantic"

# Directories whose top-level YAML files are manifests (08 §2); the root holds pack.yaml.
MANIFEST_DIRS = (
    "intents",
    "entities",
    "capabilities",
    "tools",
    "agents",
    "workflows",
    "knowledge",
    "semantic",
    "mcp",
    "evaluations",
    "evaluations/evaluators",
)
_TEXT_SUFFIXES = {".yaml", ".yml", ".json", ".jsonl", ".md", ".j2", ".txt", ".rego", ".py", ".toml", ".cfg"}
_SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules"}
_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)

SEMANTIC_OPERATIONS = ("describe", "values", "query")


@dataclass
class LoadedManifest:
    file: str
    kind: str
    raw: dict[str, Any]
    model: Envelope | None  # None when it did not validate (a V1 issue says why)

    @property
    def id(self) -> str:
        meta = self.raw.get("metadata")
        return str(meta.get("id", "")) if isinstance(meta, dict) else ""


@dataclass
class PlanExample:
    file: str
    request: str = ""
    entities: dict[str, Any] = field(default_factory=dict)
    tasks: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


@dataclass
class KnowledgeDoc:
    path: str
    kind: str
    valid_until: date | None


@dataclass
class PackBundle:
    root: Path
    dir_name: str
    manifests: list[LoadedManifest] = field(default_factory=list)
    load_issues: list[Issue] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)  # relative path -> sha256 of its bytes
    dirs: set[str] = field(default_factory=set)
    symlinks: set[str] = field(default_factory=set)
    texts: dict[str, str] = field(default_factory=dict)  # every text file of the pack
    schemas: dict[str, dict[str, Any]] = field(default_factory=dict)  # resolved, self-contained
    raw_schemas: dict[str, dict[str, Any]] = field(default_factory=dict)  # as written, for the contract hash
    semantic_schemas: dict[str, dict[str, Any]] = field(default_factory=dict)  # "describe-input", ...
    datasets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    evaluator_datasets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    plan_examples: dict[str, list[PlanExample]] = field(default_factory=dict)
    verified_queries: dict[str, list[VerifiedQuery]] = field(default_factory=dict)
    knowledge_documents: dict[str, list[KnowledgeDoc]] = field(default_factory=dict)
    content_hash: str = ""

    def of_kind(self, kind: str) -> list[LoadedManifest]:
        return [m for m in self.manifests if m.kind == kind and m.model is not None]


# ----------------------------------------------------------------------------- paths


def unsafe_reason(rel: str) -> str | None:
    """Why a path written in a manifest may not be followed, or None. Pure text: nothing is touched."""
    if not isinstance(rel, str) or not rel.strip():
        return "the path is empty"
    if "\x00" in rel or "\\" in rel:
        return "the path has a NUL or a backslash"
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return "the path is absolute"
    if ".." in PurePosixPath(rel).parts:
        return "the path contains .."
    return None


def normalise(rel: str) -> str:
    return posixpath.normpath(rel)


# ----------------------------------------------------------------------------- referenced files


@dataclass(frozen=True)
class FileRef:
    manifest: str  # the file that mentions it
    json_path: str
    rel: str
    expects: str  # "file" | "dir"


def _schema_refs(m: LoadedManifest, spec: Any) -> Iterator[FileRef]:
    for attr, key in (("input_schema", "inputSchema"), ("output_schema", "outputSchema")):
        value = getattr(spec, attr, None)
        if value:
            yield FileRef(m.file, f"/spec/{key}", value, "file")


def referenced_files(manifests: list[LoadedManifest]) -> list[FileRef]:
    """Every path a manifest names, with where it names it (V3 checks them, the loader reads them)."""
    refs: list[FileRef] = []
    for m in manifests:
        model = m.model
        if model is None:
            continue
        spec: Any = model.spec
        refs.extend(_schema_refs(m, spec))
        if m.kind == "DomainPack" and spec.tenant_config_schema:
            refs.append(FileRef(m.file, "/spec/tenantConfigSchema", spec.tenant_config_schema, "file"))
        elif m.kind == "Capability":
            cap: CapabilityManifest = model  # type: ignore[assignment]
            if cap.spec.response.template:
                refs.append(FileRef(m.file, "/spec/response/template", cap.spec.response.template, "file"))
            if cap.spec.approval.summary_template:
                refs.append(
                    FileRef(
                        m.file, "/spec/approval/summaryTemplate", cap.spec.approval.summary_template, "file"
                    )
                )
        elif m.kind == "Agent":
            refs.append(FileRef(m.file, "/spec/prompt", spec.prompt, "file"))
        elif m.kind == "Intent":
            for i, p in enumerate(spec.plan_examples):
                refs.append(FileRef(m.file, f"/spec/planExamples/{i}", p, "file"))
        elif m.kind == "EntityType" and spec.gazetteer:
            refs.append(FileRef(m.file, "/spec/gazetteer", spec.gazetteer, "file"))
        elif m.kind == "KnowledgeSource" and spec.loader.type == "local_files" and spec.loader.path:
            refs.append(FileRef(m.file, "/spec/loader/path", spec.loader.path, "dir"))
        elif m.kind == "SemanticModel" and spec.verified_queries:
            refs.append(FileRef(m.file, "/spec/verifiedQueries", spec.verified_queries, "file"))
        elif m.kind == "EvaluationSuite":
            refs.append(FileRef(m.file, "/spec/dataset", spec.dataset, "file"))
        elif m.kind == "Evaluator":
            if not spec.prompt.startswith("platform."):
                refs.append(FileRef(m.file, "/spec/prompt", spec.prompt, "file"))
            refs.append(FileRef(m.file, "/spec/validation/dataset", spec.validation.dataset, "file"))
    return refs


# ----------------------------------------------------------------------------- stored files

# What a request needs from the files a manifest names, besides the schemas (which become the item's
# `input_schema` and `output_schema`) and a gazetteer (which becomes `spec.values`): the text of a template or
# a prompt, and of a plan intent's plan examples, which the planner shows the model (WP-4.3). A request never
# opens a pack's files (08 §2), so the installer copies these into the item.
STORED_PREFIXES: tuple[str, ...] = ("templates/", "prompts/", "plans/")
_LOCALE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")


def locale_siblings(rel: str, texts: Mapping[str, str]) -> list[str]:
    """For `templates/name.md.j2`, the files `templates/name.<lang>.md.j2` the pack holds: one per locale."""
    directory, _, name = rel.rpartition("/")
    base, dot, rest = name.partition(".")
    if not dot:
        return []
    found = []
    for other in sorted(texts):
        other_dir, _, other_name = other.rpartition("/")
        if (
            other_dir != directory
            or not other_name.startswith(base + ".")
            or not other_name.endswith("." + rest)
        ):
            continue
        tag = other_name[len(base) + 1 : -len(rest) - 1]
        if tag and _LOCALE.fullmatch(tag):
            found.append(other)
    return found


def stored_file_refs(manifest: LoadedManifest) -> list[FileRef]:
    """The references of one manifest that are stored with its item: the ones `referenced_files` finds —
    the same list rule V3 checks — that name a file under `templates/`, `prompts/` or `plans/`."""
    return [
        ref
        for ref in referenced_files([manifest])
        if ref.expects == "file"
        and unsafe_reason(ref.rel) is None
        and normalise(ref.rel).startswith(STORED_PREFIXES)
    ]


def stored_files(bundle: PackBundle, manifest: LoadedManifest) -> dict[str, str]:
    """`{path as the manifest writes it: text}` for the templates, prompts and plan examples one manifest
    names, and for a template each locale sibling the pack holds, under its own path. A file that is missing
    or was not read (rules V3 and V1 say so) is left out."""
    out: dict[str, str] = {}
    for ref in stored_file_refs(manifest):
        rel = normalise(ref.rel)
        if rel not in bundle.texts:
            continue
        out[ref.rel] = bundle.texts[rel]
        if rel.startswith("templates/"):
            for sibling in locale_siblings(rel, bundle.texts):
                out.setdefault(sibling, bundle.texts[sibling])
    return out


# ----------------------------------------------------------------------------- inventory


def _walk(root: Path, bundle: PackBundle) -> None:
    total = 0
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(current)
        rel_dir = here.relative_to(root).as_posix()
        for d in sorted(dirnames):
            full = here / d
            rel = posixpath.join("" if rel_dir == "." else rel_dir, d)
            if full.is_symlink():
                bundle.symlinks.add(rel)
                bundle.load_issues.append(
                    error("V3", rel, "", "a symlink in a pack is never followed; replace it with the file")
                )
            elif d not in _SKIP_DIRS:
                bundle.dirs.add(rel)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not (here / d).is_symlink())
        for name in sorted(filenames):
            full = here / name
            rel = posixpath.join("" if rel_dir == "." else rel_dir, name)
            if full.is_symlink():
                bundle.symlinks.add(rel)
                bundle.load_issues.append(
                    error("V3", rel, "", "a symlink in a pack is never followed; replace it with the file")
                )
                continue
            if not full.is_file():
                continue
            if len(bundle.files) >= MAX_FILES:
                bundle.load_issues.append(error("V1", rel, "", f"the pack has more than {MAX_FILES} files"))
                return
            size = full.stat().st_size
            suffix = full.suffix.lower()
            limit = MAX_DATASET_BYTES if suffix == ".jsonl" else MAX_MANIFEST_BYTES
            total += size
            if size > limit or total > MAX_TOTAL_BYTES:
                bundle.files[rel] = ""
                bundle.load_issues.append(
                    error(
                        "V1",
                        rel,
                        "",
                        f"the file is {size} bytes; the limit is {limit} (pack total {MAX_TOTAL_BYTES})",
                    )
                )
                continue
            data = full.read_bytes()
            bundle.files[rel] = sha256_hex(data)
            if suffix in _TEXT_SUFFIXES:
                try:
                    bundle.texts[rel] = data.decode("utf-8")
                except UnicodeDecodeError:
                    bundle.load_issues.append(error("V1", rel, "", "the file is not valid UTF-8"))


# ----------------------------------------------------------------------------- manifests


def _validation_issues(file: str, exc: ValidationError) -> list[Issue]:
    issues: list[Issue] = []
    for err in exc.errors():
        path = "/" + "/".join(str(p) for p in err["loc"])
        # A model validator that raises `rule_<id>` says which numbered rule the value broke.
        rule = err["type"].removeprefix("rule_") if err["type"].startswith("rule_") else "V1"
        issues.append(error(rule, file, path, err["msg"]))
    return issues


def _yaml_files(bundle: PackBundle) -> list[str]:
    found: list[str] = []
    if "pack.yaml" in bundle.texts:
        found.append("pack.yaml")
    for d in MANIFEST_DIRS:
        for rel in sorted(bundle.texts):
            if posixpath.dirname(rel) == d and rel.endswith((".yaml", ".yml")):
                found.append(rel)
    return found


def _yaml_problem(exc: yaml.YAMLError, what: str = "not valid YAML") -> str:
    """A load error's message: what is wrong and the line, never the text."""
    line = line_of(exc)
    where = f" at line {line}" if line is not None else ""
    if isinstance(exc, PackYamlError) and exc.problem:
        return f"{exc.problem}{where}"
    return f"{what}{where}"


def _load_yaml(bundle: PackBundle, rel: str) -> Any:
    try:
        return load_pack_yaml(bundle.texts[rel])
    except yaml.YAMLError as exc:
        bundle.load_issues.append(error("V1", rel, "", _yaml_problem(exc)))
        return _FAILED


_FAILED = object()


def _load_manifests(bundle: PackBundle) -> dict[str, Any]:
    """Parses each manifest; returns the YAML files that are data, not manifests, keyed by path."""
    data_files: dict[str, Any] = {}
    for rel in _yaml_files(bundle):
        doc = _load_yaml(bundle, rel)
        if doc is _FAILED:
            continue
        if not isinstance(doc, dict) or "kind" not in doc:
            data_files[rel] = doc  # a gazetteer, a verified-queries file: judged once referenced
            continue
        kind = doc.get("kind")
        model_cls = KIND_MODELS.get(kind) if isinstance(kind, str) else None
        if model_cls is None:
            bundle.load_issues.append(error("V1", rel, "/kind", f"unknown kind {kind!r}"))
            bundle.manifests.append(LoadedManifest(rel, str(kind), doc, None))
            continue
        try:
            model = model_cls.model_validate(doc)
        except ValidationError as exc:
            bundle.load_issues.extend(_validation_issues(rel, exc))
            model = None
        bundle.manifests.append(LoadedManifest(rel, str(kind), doc, model))
    return data_files


# ----------------------------------------------------------------------------- schemas


class _RefError(Exception):
    pass


def _pointer(doc: Any, pointer: str) -> Any:
    node = doc
    if pointer in ("", "#"):
        return node
    for part in pointer.lstrip("#").lstrip("/").split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise _RefError(f"pointer {pointer!r} does not resolve")
    return node


def _inline(bundle: PackBundle, node: Any, doc: Any, home: str, stack: tuple[str, ...], primary: bool) -> Any:
    if isinstance(node, list):
        return [_inline(bundle, n, doc, home, stack, primary) for n in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str):
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", ref):
            raise _RefError(f"remote $ref {ref!r} is not allowed")
        file_part, _, pointer = ref.partition("#")
        if not file_part:
            if primary:
                return dict(node)  # a reference inside the document stays as written
            key = f"{home}#{pointer}"
            if key in stack:
                raise _RefError(f"$ref cycle through {key}")
            return _inline(bundle, _pointer(doc, pointer), doc, home, (*stack, key), primary)
        base = posixpath.dirname(home)
        target = normalise(posixpath.join(base, file_part))
        reason = unsafe_reason(file_part)
        if reason is not None or unsafe_reason(target) is not None:
            raise _RefError(f"$ref {ref!r}: {reason or 'leaves the pack'}")
        if target not in bundle.texts:
            raise _RefError(f"$ref {ref!r} names a file that does not exist in the pack")
        key = f"{target}#{pointer}"
        if key in stack:
            raise _RefError(f"$ref cycle through {key}")
        try:
            other = json.loads(bundle.texts[target])
        except json.JSONDecodeError as exc:
            raise _RefError(f"{target} is not valid JSON") from exc
        inlined = _inline(bundle, _pointer(other, pointer), other, target, (*stack, key), False)
        if isinstance(inlined, dict):
            inlined.pop("$schema", None)  # only the document the manifest names declares its dialect
        return inlined
    out: dict[str, Any] = {}
    for k, v in node.items():
        out[k] = _inline(bundle, v, doc, home, stack, primary)
    return out


def _load_schemas(bundle: PackBundle, refs: list[FileRef]) -> None:
    for ref in refs:
        if ref.expects != "file" or not ref.rel.endswith(".json") or ref.rel in bundle.schemas:
            continue
        if unsafe_reason(ref.rel) is not None:
            continue  # rule V3 reports it; nothing is read
        rel = normalise(ref.rel)
        text = bundle.texts.get(rel)
        if text is None:
            continue
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            bundle.load_issues.append(
                error("V4", ref.manifest, ref.json_path, f"{rel} is not valid JSON: {exc.msg}")
            )
            continue
        if not isinstance(doc, dict):
            bundle.load_issues.append(error("V4", ref.manifest, ref.json_path, f"{rel} is not a JSON object"))
            continue
        try:
            resolved = _inline(bundle, doc, doc, rel, (), True)
        except _RefError as exc:
            bundle.load_issues.append(error("V4", ref.manifest, ref.json_path, f"{rel}: {exc}"))
            continue
        bundle.raw_schemas[ref.rel] = doc
        bundle.schemas[ref.rel] = resolved


def _load_semantic_schemas(bundle: PackBundle) -> None:
    for op in SEMANTIC_OPERATIONS:
        for side in ("input", "output"):
            name = f"{op}-{side}"
            path = SEMANTIC_SCHEMA_DIR / f"{name}.json"
            if path.is_file():
                bundle.semantic_schemas[name] = json.loads(path.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- datasets and data files


def _read_lines(
    bundle: PackBundle, rel: str, *, strict_id: bool, suite_type: str | None = None
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, line in enumerate(bundle.texts.get(rel, "").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            bundle.load_issues.append(error("V1", rel, f"line {number}", f"line {number} is not valid JSON"))
            continue
        if not isinstance(item, dict):
            bundle.load_issues.append(
                error("V1", rel, f"line {number}", f"line {number} is not a JSON object")
            )
            continue
        if "critical" in item and not isinstance(item["critical"], bool):
            bundle.load_issues.append(
                error("V1", rel, f"line {number}", f"line {number}: critical is not a boolean")
            )
            continue
        if "id" in item and not isinstance(item["id"], str):
            bundle.load_issues.append(
                error("V1", rel, f"line {number}", f"line {number}: id is not a string")
            )
            continue
        if strict_id and "id" in item:
            if item["id"] in seen:
                bundle.load_issues.append(
                    error(
                        "V1",
                        rel,
                        f"line {number}",
                        f"line {number}: id {item['id']!r} repeats an earlier line",
                    )
                )
                continue
            seen.add(item["id"])
        model = LINE_MODELS.get(suite_type or "")
        if model is not None:
            try:
                model.model_validate(item)
            except ValidationError as exc:
                for err in exc.errors():
                    where = ".".join(str(p) for p in err["loc"])
                    msg = f"line {number}: does not fit a {suite_type} suite" + (
                        f" ({where})" if where else ""
                    )
                    bundle.load_issues.append(error("V1", rel, f"line {number}", f"{msg}: {err['msg']}"))
        out.append(item)
    return out


def _load_datasets(bundle: PackBundle) -> None:
    for m in bundle.manifests:
        if m.model is None:
            continue
        if m.kind == "EvaluationSuite":
            suite: EvaluationSuiteManifest = m.model  # type: ignore[assignment]
            rel = suite.spec.dataset
            if unsafe_reason(rel) is None and normalise(rel) in bundle.texts and rel not in bundle.datasets:
                bundle.datasets[rel] = _read_lines(
                    bundle, normalise(rel), strict_id=True, suite_type=suite.spec.type
                )
        elif m.kind == "Evaluator":
            ev: EvaluatorManifest = m.model  # type: ignore[assignment]
            rel = ev.spec.validation.dataset
            if unsafe_reason(rel) is None and normalise(rel) in bundle.texts:
                # Judge lines are not shape-checked here, and duplicate ids are rule C14's, not V1's.
                bundle.evaluator_datasets[ev.metadata.id] = _read_lines(
                    bundle, normalise(rel), strict_id=False
                )


def _load_plan_examples(bundle: PackBundle) -> None:
    for m in bundle.manifests:
        if m.kind != "Intent" or m.model is None:
            continue
        intent: IntentManifest = m.model  # type: ignore[assignment]
        examples: list[PlanExample] = []
        for rel in intent.spec.plan_examples:
            if unsafe_reason(rel) is not None or normalise(rel) not in bundle.texts:
                continue  # V3's
            example = PlanExample(file=rel)
            doc = _load_yaml(bundle, normalise(rel))
            if doc is _FAILED:
                example.error = "does not parse as YAML"
            elif not isinstance(doc, dict) or not isinstance(doc.get("request"), str):
                example.error = "must be a mapping with a string `request`"
            elif not isinstance(doc.get("tasks"), list) or not all(isinstance(t, dict) for t in doc["tasks"]):
                example.error = "`tasks` must be a list of mappings"
            elif not isinstance(doc.get("entities", {}), dict):
                example.error = "`entities` must be a mapping"
            else:
                example.request = doc["request"]
                example.entities = doc.get("entities") or {}
                example.tasks = doc["tasks"]
            examples.append(example)
        bundle.plan_examples[intent.metadata.id] = examples


def _load_verified(bundle: PackBundle, data_files: dict[str, Any]) -> None:
    for m in bundle.manifests:
        if m.kind != "SemanticModel" or m.model is None:
            continue
        sem: SemanticModelManifest = m.model  # type: ignore[assignment]
        rel = sem.spec.verified_queries
        if not rel or unsafe_reason(rel) is not None or normalise(rel) not in bundle.texts:
            continue
        rel = normalise(rel)
        doc = data_files.get(rel, _FAILED) if rel in data_files else _load_yaml(bundle, rel)
        if doc is _FAILED:
            continue
        if not isinstance(doc, list):
            bundle.load_issues.append(error("V1", rel, "", "a verified-queries file is a list"))
            continue
        queries: list[VerifiedQuery] = []
        for i, item in enumerate(doc):
            try:
                queries.append(VerifiedQuery.model_validate(item))
            except ValidationError as exc:
                for issue in _validation_issues(rel, exc):
                    bundle.load_issues.append(issue.model_copy(update={"path": f"/{i}{issue.path}"}))
        bundle.verified_queries[sem.metadata.id] = queries


def _load_knowledge(bundle: PackBundle) -> None:
    for m in bundle.manifests:
        if m.kind != "KnowledgeSource" or m.model is None:
            continue
        src: KnowledgeSourceManifest = m.model  # type: ignore[assignment]
        loader = src.spec.loader
        if loader.type != "local_files" or not loader.path or unsafe_reason(loader.path) is not None:
            continue
        base = normalise(loader.path)
        glob = loader.glob or "**/*.md"
        docs: list[KnowledgeDoc] = []
        for rel in sorted(bundle.texts):
            if not rel.startswith(base + "/"):
                continue
            inner = rel[len(base) + 1 :]
            if not (fnmatch(inner, glob) or fnmatch(inner, glob.removeprefix("**/"))):
                continue
            match = _FRONT_MATTER.match(bundle.texts[rel])
            kind, valid_until = "document", None
            if match:
                try:
                    meta = load_pack_yaml(match.group(1))
                except yaml.YAMLError as exc:
                    problem = _yaml_problem(exc, "the front matter is not valid YAML")
                    bundle.load_issues.append(error("V1", rel, "", problem))
                    continue
                if isinstance(meta, dict):
                    kind = str(meta.get("kind", "document"))
                    raw_until = meta.get("validUntil")
                    if isinstance(raw_until, datetime):
                        valid_until = raw_until.date()
                    elif isinstance(raw_until, date):
                        valid_until = raw_until
                    elif raw_until is not None:
                        bundle.load_issues.append(error("V1", rel, "/validUntil", "validUntil is not a date"))
            docs.append(KnowledgeDoc(rel, kind, valid_until))
        bundle.knowledge_documents[src.metadata.id] = docs


def _load_gazetteers(bundle: PackBundle, data_files: dict[str, Any]) -> None:
    for m in bundle.manifests:
        if m.kind != "EntityType" or m.model is None:
            continue
        et: EntityTypeManifest = m.model  # type: ignore[assignment]
        rel = et.spec.gazetteer
        if rel and unsafe_reason(rel) is None and normalise(rel) in data_files:
            doc = data_files[normalise(rel)]
            ok = isinstance(doc, dict) and all(
                isinstance(v, list) and all(isinstance(a, str) for a in v) for v in doc.values()
            )
            if not ok:
                bundle.load_issues.append(
                    error("V1", normalise(rel), "", "a gazetteer maps each value to a list of aliases")
                )


def _judge_unreferenced(bundle: PackBundle, data_files: dict[str, Any], refs: list[FileRef]) -> None:
    named = {normalise(r.rel) for r in refs if unsafe_reason(r.rel) is None}
    for rel in data_files:
        if rel not in named:
            bundle.load_issues.append(
                error("V1", rel, "", "a YAML file with no `kind` that no manifest names")
            )


# ----------------------------------------------------------------------------- entry point


def load_pack(path: str | Path) -> PackBundle:
    root = Path(path)
    bundle = PackBundle(root=root, dir_name=root.name or root.resolve().name)
    if not root.is_dir() or root.is_symlink():
        bundle.load_issues.append(error("V1", str(path), "", "the pack is not a directory"))
        return bundle
    root = root.resolve()
    bundle.root = root
    bundle.dir_name = root.name
    _walk(root, bundle)
    _load_semantic_schemas(bundle)
    data_files = _load_manifests(bundle)
    if "pack.yaml" not in bundle.texts:
        bundle.load_issues.append(error("V1", "pack.yaml", "", "the pack has no pack.yaml"))
    refs = referenced_files(bundle.manifests)
    _judge_unreferenced(bundle, data_files, refs)
    _load_schemas(bundle, refs)
    _load_datasets(bundle)
    _load_plan_examples(bundle)
    _load_verified(bundle, data_files)
    _load_knowledge(bundle)
    _load_gazetteers(bundle, data_files)
    bundle.content_hash = sha256_hex(canonical_json(sorted(bundle.files.items())))
    return bundle
