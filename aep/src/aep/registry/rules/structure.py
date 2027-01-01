"""Structure rules V1-V5 (08 §12): the pack parses, its ids and paths are well formed, its schemas are
valid, and it was written for this platform."""

import re
from typing import Any

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from aep.common.schemas import check_pack_schema
from aep.registry.contract_hash import Contract, breaking_changes
from aep.registry.issues import Issue, error
from aep.registry.loader import PackBundle, normalise, referenced_files, stored_files, unsafe_reason
from aep.registry.rules.context import (
    ID_RE,
    PACK_ID_RE,
    PERMISSION_RE,
    Entry,
    Rule,
    RuleEnv,
)
from aep.registry.rules.schemautil import walk
from aep.sdk.pack_yaml import load_pack_yaml

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def rule_V1(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every manifest parses, has a known kind and fits that kind's model (the source of its JSON Schema)."""
    return [i for i in bundle.load_issues if i.rule == "V1"]


def _entry_contract(env: RuleEnv, kind: str, entry: Entry[Any]) -> Contract:
    ix = env.ix
    spec = entry.manifest.raw.get("spec", {})
    in_s = out_s = None
    if kind == "Capability":
        in_s, out_s = ix.cap_schemas(entry)
    elif kind == "Tool":
        in_s, out_s = ix.tool_schemas(entry)
    elif kind in ("Agent", "Workflow"):
        in_s, out_s = ix.schema(entry.spec.input_schema), ix.schema(entry.spec.output_schema)
    return Contract(spec, in_s, out_s)


def rule_V2(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Ids match the grammar and are unique per kind; versions are semver; no breaking change slips in
    under a version that is not a major bump (ADR-004)."""
    ix, out = env.ix, []
    if ix.pack is not None:
        if not PACK_ID_RE.match(ix.pack.id):
            out.append(
                error("V2", ix.pack.file, "/metadata/id", f"pack id {ix.pack.id!r} is not a valid pack id")
            )
        if ix.pack.id != bundle.dir_name:
            out.append(
                error(
                    "V2",
                    ix.pack.file,
                    "/metadata/id",
                    f"metadata.id {ix.pack.id!r} must equal the directory name {bundle.dir_name!r}",
                )
            )
        py = ix.pack.spec.python_package
        if py is not None and py != ix.pack.id:
            out.append(
                error("V2", ix.pack.file, "/spec/pythonPackage", "pythonPackage must equal metadata.id")
            )
        for i, p in enumerate(ix.pack.spec.permissions):
            if not PERMISSION_RE.match(p.id):
                out.append(
                    error(
                        "V2",
                        ix.pack.file,
                        f"/spec/permissions/{i}/id",
                        f"permission {p.id!r} breaks the grammar",
                    )
                )
    for entry in ix.all:
        kind = entry.manifest.kind
        if kind != "DomainPack" and not ID_RE.match(entry.id):
            out.append(
                error("V2", entry.file, "/metadata/id", f"{kind} id {entry.id!r} breaks the id grammar")
            )
        if not SEMVER_RE.match(entry.version):
            out.append(
                error("V2", entry.file, "/metadata/version", f"{entry.version!r} is not a semantic version")
            )
    for dup in ix.duplicates:
        out.append(
            error("V2", dup.file, "/metadata/id", f"{dup.manifest.kind} id {dup.id!r} is declared twice")
        )
    for entry in ix.all:
        kind = entry.manifest.kind
        old = env.existing.get((kind, entry.id))
        if (
            old is None
            or old.pack_id != ix.pack_id
            or old.contract is None
            or not SEMVER_RE.match(entry.version)
        ):
            continue
        if entry.version.split(".")[0] != old.version.split(".")[0]:
            continue
        changes = breaking_changes(old.contract, _entry_contract(env, kind, entry))
        if changes:
            out.append(
                error(
                    "V2",
                    entry.file,
                    "/metadata/version",
                    f"breaking change without a major bump over {old.version}: {'; '.join(changes[:3])}",
                )
            )
    return out


def rule_V3(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every referenced file exists inside the pack: no absolute path, no `..`, no symlink."""
    out = [i for i in bundle.load_issues if i.rule == "V3"]
    for ref in referenced_files(bundle.manifests):
        reason = unsafe_reason(ref.rel)
        if reason is not None:
            out.append(error("V3", ref.manifest, ref.json_path, f"{ref.rel!r}: {reason}"))
            continue
        rel = normalise(ref.rel)
        parts = rel.split("/")
        if any("/".join(parts[: i + 1]) in bundle.symlinks for i in range(len(parts))):
            out.append(error("V3", ref.manifest, ref.json_path, f"{ref.rel!r} goes through a symlink"))
        elif ref.expects == "dir" and rel not in bundle.dirs:
            out.append(
                error("V3", ref.manifest, ref.json_path, f"directory {ref.rel!r} does not exist in the pack")
            )
        elif ref.expects == "file" and rel not in bundle.files:
            out.append(
                error("V3", ref.manifest, ref.json_path, f"file {ref.rel!r} does not exist in the pack")
            )
    for cap in env.ix.caps.values():
        resp = cap.spec.response
        if resp.mode == "template" and not resp.template:
            out.append(
                error(
                    "V3",
                    cap.file,
                    "/spec/response/template",
                    "response.mode template needs a template file",
                )
            )
    for src in env.ix.sources.values():
        loader = src.spec.loader
        if loader.type == "local_files" and not loader.path:
            out.append(error("V3", src.file, "/spec/loader/path", "a local_files loader names its directory"))
    return out


# What a stored file may weigh (08 §2). The loader's own bound for any text file, 1 MiB (V1), is looser and
# stays: a knowledge document or a dataset is not stored with an item, a template or a prompt is.
MAX_STORED_FILE_BYTES = 256 * 1024
MAX_ITEM_FILES_BYTES = 1024 * 1024
MAX_GAZETTEER_VALUES = 5_000
MAX_GAZETTEER_ALIASES = 20_000


def rule_V6(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """What is stored with an item stays small: a template or prompt at most 256 KiB, the files of one item
    at most 1 MiB together, a gazetteer at most 5,000 values and 20,000 aliases."""
    out: list[Issue] = []
    for manifest in bundle.manifests:
        if manifest.model is None:
            continue
        sizes = {path: len(text.encode("utf-8")) for path, text in stored_files(bundle, manifest).items()}
        for path, size in sizes.items():
            if size > MAX_STORED_FILE_BYTES:
                out.append(
                    error(
                        "V6",
                        path,
                        "",
                        f"{size} bytes; a file stored with its item is at most {MAX_STORED_FILE_BYTES}",
                    )
                )
        if sum(sizes.values()) > MAX_ITEM_FILES_BYTES:
            biggest = max(sizes, key=lambda path: sizes[path])
            out.append(
                error(
                    "V6",
                    biggest,
                    "",
                    f"{manifest.file} names {len(sizes)} files of {sum(sizes.values())} bytes together; "
                    f"the files of one item are at most {MAX_ITEM_FILES_BYTES} (this is the largest)",
                )
            )
        if manifest.kind == "EntityType" and manifest.model.spec.gazetteer:
            out.extend(_gazetteer_size(bundle, manifest.model.spec.gazetteer))
    return out


def _gazetteer_size(bundle: PackBundle, rel: str) -> list[Issue]:
    text = bundle.texts.get(normalise(rel)) if unsafe_reason(rel) is None else None
    try:
        document = load_pack_yaml(text) if text is not None else None
    except yaml.YAMLError:
        return []  # V1 reports a file that does not parse
    if not isinstance(document, dict):
        return []
    aliases = sum(len(v) for v in document.values() if isinstance(v, list))
    out: list[Issue] = []
    if len(document) > MAX_GAZETTEER_VALUES:
        out.append(
            error("V6", rel, "", f"{len(document)} values; a gazetteer has at most {MAX_GAZETTEER_VALUES}")
        )
    if aliases > MAX_GAZETTEER_ALIASES:
        out.append(
            error("V6", rel, "", f"{aliases} aliases; a gazetteer has at most {MAX_GAZETTEER_ALIASES}")
        )
    return out


def _unclosed_objects(schema: Any) -> list[str]:
    bad: list[str] = []
    for path, node in walk(schema):
        t = node.get("type")
        is_obj = t == "object" or (isinstance(t, list) and "object" in t) or "properties" in node
        if is_obj and "additionalProperties" not in node:
            bad.append(path or "/")
    return bad


def rule_V4(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every referenced schema is valid draft 2020-12 and says explicitly what an object may hold."""
    out = [i for i in bundle.load_issues if i.rule == "V4"]
    for rel, schema in sorted(bundle.schemas.items()):
        problems = check_pack_schema(schema)
        for problem in problems:
            out.append(error("V4", rel, "", problem))
        if any(p.startswith("not a valid") for p in problems):
            continue
        for path in _unclosed_objects(schema):
            out.append(error("V4", rel, path, "an object schema sets additionalProperties explicitly"))
    return out


def rule_V5(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`platformCompat` includes the running platform version."""
    ix = env.ix
    if ix.pack is None:
        return []
    path = "/spec/platformCompat"
    try:
        spec = SpecifierSet(ix.pack.spec.platform_compat)
        version = Version(env.platform_version)
    except (InvalidSpecifier, InvalidVersion):
        return [error("V5", ix.pack.file, path, f"{ix.pack.spec.platform_compat!r} is not a version range")]
    if version not in spec:
        return [
            error(
                "V5",
                ix.pack.file,
                path,
                f"platformCompat {ix.pack.spec.platform_compat!r} excludes platform {env.platform_version}",
            )
        ]
    return []


RULES: list[Rule] = [
    ("V1", rule_V1),
    ("V2", rule_V2),
    ("V3", rule_V3),
    ("V4", rule_V4),
    ("V5", rule_V5),
    ("V6", rule_V6),
]
