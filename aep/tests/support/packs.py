"""`pack_builder`: a valid pack in a temporary directory that a test breaks in exactly one way (08 §12)."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from aep import __version__
from aep.common.hosts import DeploymentHosts
from aep.registry.issues import ValidationReport
from aep.registry.loader import PackBundle, load_pack
from aep.registry.rules.context import Existing
from aep.registry.validator import validate_pack
from tests.support.determinism import FixedClock

PACKS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "packs"
# What the deployment of the fixtures says is inside the enterprise (02 §20.8).
HOSTS = DeploymentHosts(first_party_hosts=["api", "cube"], internal_hosts=["localhost"])
TODAY_CLOCK = FixedClock()  # 2026-12-06


class _PackDumper(yaml.SafeDumper):
    """A pack holds no anchor or alias (`aep.sdk.pack_yaml`): a value a test repeats is written out each time,
    where PyYAML would write `&id001` and `*id001`."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


def dump_pack_yaml(data: Any) -> str:
    """YAML a pack may hold, for a test that writes a pack file."""
    return yaml.dump(data, Dumper=_PackDumper, sort_keys=False, allow_unicode=True)


class PackBuilder:
    """A copy of a fixture pack, named as the pack is (its directory must equal its id)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, rel: str) -> Path:
        return self.root / rel

    def read_text(self, rel: str) -> str:
        return self.path(rel).read_text(encoding="utf-8")

    def write_text(self, rel: str, text: str) -> "PackBuilder":
        p = self.path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return self

    def write_yaml(self, rel: str, data: Any) -> "PackBuilder":
        return self.write_text(rel, dump_pack_yaml(data))

    def write_json(self, rel: str, data: Any) -> "PackBuilder":
        return self.write_text(rel, json.dumps(data, indent=2) + "\n")

    def delete(self, rel: str) -> "PackBuilder":
        self.path(rel).unlink()
        return self

    def mutate(self, rel: str, fn: Callable[[Any], Any]) -> "PackBuilder":
        """Load a YAML, JSON or JSONL file, let `fn` change it (or return a replacement), save it."""
        p = self.path(rel)
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".jsonl":
            doc: Any = [json.loads(line) for line in text.splitlines() if line.strip()]
        elif p.suffix == ".json":
            doc = json.loads(text)
        else:
            doc = yaml.safe_load(text)
        changed = fn(doc)
        doc = doc if changed is None else changed
        if p.suffix == ".jsonl":
            p.write_text("".join(json.dumps(r) + "\n" for r in doc), encoding="utf-8")
        elif p.suffix == ".json":
            p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        else:
            p.write_text(dump_pack_yaml(doc), encoding="utf-8")
        return self

    def load(self) -> PackBundle:
        return load_pack(self.root)

    def requested_tier(self) -> str:
        spec = yaml.safe_load(self.read_text("pack.yaml")).get("spec", {})
        return str(spec.get("trustTier", "isolated_remote"))

    def validate(
        self,
        *,
        existing: Existing | None = None,
        internal_hosts: DeploymentHosts = HOSTS,
        granted_tier: str | None = None,
        platform_version: str = __version__,
    ) -> ValidationReport:
        bundle = self.load()
        # Like the installer: a pack is validated under the tier it asks for, unless a test says another.
        tier = granted_tier or self.requested_tier()
        return validate_pack(
            bundle,
            platform_version=platform_version,
            granted_tier="trusted_in_process" if tier == "trusted_in_process" else "isolated_remote",
            existing=existing or {},
            internal_hosts=internal_hosts,
            clock=TODAY_CLOCK,
        )


def pack_builder(tmp_path: Path, base: str = "valid_minimal") -> PackBuilder:
    """A copy of the named fixture pack: `valid_minimal`, `valid_evaluator`, `valid_knowledge`,
    `valid_semantic`, `valid_action`, `valid_plan` or `valid_python` (a Python tool)."""
    src = PACKS_DIR / base
    if not src.is_dir():
        raise ValueError(f"no fixture pack {base!r}")
    dest = tmp_path / base
    shutil.copytree(src, dest)
    return PackBuilder(dest)
