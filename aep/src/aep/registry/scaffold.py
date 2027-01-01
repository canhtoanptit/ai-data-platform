"""`aep pack new`: the directory of 08 §2, empty but for the manifest that names the pack."""

from pathlib import Path

from aep import __version__
from aep.registry.rules.context import PACK_ID_RE

_DIRS = (
    "intents",
    "entities",
    "capabilities",
    "tools",
    "agents",
    "workflows",
    "knowledge",
    "semantic",
    "mcp",
    "policies",
    "prompts",
    "templates",
    "schemas",
    "evaluations/datasets",
    "evaluations/evaluators",
    "evaluations/fixtures/llm",
    "tests",
)


def scaffold_pack(parent: Path, pack_id: str) -> Path:
    if not PACK_ID_RE.match(pack_id):
        raise ValueError(
            f"{pack_id!r} is not a pack id (lower-case letters, digits and underscores, 3 to 41)"
        )
    target = parent / pack_id
    if target.exists():
        raise ValueError(f"{target} already exists")
    major = __version__.split(".")[0]
    for d in _DIRS:
        (target / d).mkdir(parents=True)
        (target / d / ".gitkeep").touch()
    (target / "pack.yaml").write_text(
        "apiVersion: aep.platform/v1\n"
        "kind: DomainPack\n"
        "metadata:\n"
        f"  id: {pack_id}\n"
        "  version: 0.1.0\n"
        "  owner: TODO-team\n"
        f"  title: {pack_id}\n"
        "  description: TODO one or two sentences.\n"
        "spec:\n"
        f'  platformCompat: ">={major}.0,<{int(major) + 1}.0"\n'
        "  trustTier: isolated_remote\n"
        "  permissions: []\n"
        "  roleBindings: []\n",
        encoding="utf-8",
    )
    (target / "README.md").write_text(
        f"# {pack_id}\n\nWhat this pack is for, and who owns it.\n", encoding="utf-8"
    )
    return target
