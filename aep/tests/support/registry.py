"""The registry in a test (00-plan §4): a snapshot without a database, the autoload from a temporary packs
directory, and `enable_pack` — the installer called below the interface's two-person rule, for the tests that
are not about administration and want a pack with all its defaults active.

The fixture packs (`tests/fixtures/packs`) are what these install; `sample_pack` (WP-1.4) is installed
from `domain_packs/` the same way.
"""

import shutil
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import yaml

from aep.registry.installer import AutoloadReport, RegistryServices, build_items, to_json
from aep.registry.loader import load_pack
from aep.registry.repository import ItemRecord, ReleaseRecord
from aep.registry.rules.context import Index
from aep.registry.snapshot import RegistrySnapshot, TenantRegistry
from tests.support.packs import PACKS_DIR

_EPOCH = datetime(2026, 12, 1, tzinfo=UTC)
EnablePack = Callable[[str, str], Awaitable[None]]


def registry_with(
    *pack_dirs: Path | str,
    enabled: Mapping[str, Sequence[str]] | None = None,
    switched_off: Mapping[str, Sequence[str]] | None = None,
    revision: int = 1,
    status: str = "active",
    trust_tier: str = "isolated_remote",
) -> RegistrySnapshot:
    """An active snapshot of the packs in `pack_dirs` (paths, or names of fixture packs), as if each had
    been through the lifecycle. `enabled` maps a tenant to the pack ids it has enabled and `switched_off` to
    the capabilities it turned off; no database, no HTTP. `trust_tier`: the tier every release was granted."""
    items: list[ItemRecord] = []
    releases: list[ReleaseRecord] = []
    for index, entry in enumerate(pack_dirs):
        path = Path(entry)
        if not path.is_absolute() and not path.exists():
            path = PACKS_DIR / str(entry)
        bundle = load_pack(path)
        pack = bundle.of_kind("DomainPack")[0]
        assert pack.model is not None
        release_id = f"rel_{index + 1:026d}"
        releases.append(
            ReleaseRecord(
                release_id=release_id,
                pack_id=pack.model.metadata.id,
                version=pack.model.metadata.version,
                content_hash=bundle.content_hash,
                signature=None,
                signer=None,
                platform_compat=">=1.0,<2.0",
                trust_tier=trust_tier,  # type: ignore[arg-type]
                manifest=to_json(pack.raw),
                status="active",  # type: ignore[arg-type]
                validation={},
                submitted_by="system:test",
                submitted_at=_EPOCH,
                reviewed_by=None,
                reviewed_at=None,
                activated_at=_EPOCH,
                notes="",
            )
        )
        for new in build_items(bundle, Index(bundle, {})):
            items.append(
                ItemRecord(
                    **new.model_dump(),
                    release_id=release_id,
                    pack_id=pack.model.metadata.id,
                    status=status,  # type: ignore[arg-type]
                    status_changed_at=_EPOCH,
                    status_changed_by="system:test",
                )
            )
    tenants = {
        tenant: TenantRegistry(
            enabled_packs=frozenset(packs),
            overrides={capability: False for capability in (switched_off or {}).get(tenant, ())},
        )
        for tenant, packs in (enabled or {}).items()
    }
    return RegistrySnapshot(revision, items, releases, tenants)


def copy_packs(tmp_path: Path, *names: str) -> Path:
    """A packs directory holding copies of the named fixture packs, for `installer.autoload`."""
    target = tmp_path / "packs"
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copytree(PACKS_DIR / name, target / name)
    return target


async def install_packs(services: RegistryServices, tmp_path: Path, *names: str) -> AutoloadReport:
    """Install the named fixture packs and walk each to `active`, through the real installer and lifecycle."""
    return await services.installer.autoload(copy_packs(tmp_path, *names), list(names))


def make_enable_pack(services: RegistryServices) -> EnablePack:
    """`await enable_pack("acme", "valid_minimal")`: `installer.enable`, with every default active."""

    async def enable_pack(tenant_id: str, pack_id: str) -> None:
        await services.installer.enable(tenant_id, pack_id, "system:test")

    return enable_pack


def bump_versions(root: Path, version: str) -> None:
    """Give a copy of a fixture pack and every manifest in it `version`: an item version belongs to one
    release, so a second release of a pack carries new versions for all of its items (03 §4)."""
    for path in sorted(root.rglob("*.yaml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and isinstance(document.get("metadata"), dict):
            document["metadata"]["version"] = version
            path.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding="utf-8")
