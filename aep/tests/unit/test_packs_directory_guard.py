"""A request never opens a pack's files (08 §2): only the modules below may read the packs directory.

What a request needs from a pack's files is copied into the stored item when the pack is installed
(`build_items`: schemas, a gazetteer's entries as `spec.values`, templates and prompts as `files`).
A module that wants the packs directory (`packs_dir`, `AEP_PACKS_DIR`, the autoload setting, or a path
into `domain_packs/`) and is not on this list fails this test, so a later work package that reads a
template from disk while serving a request is caught here and not in production. To add a module, say
in one line why it is not the request path.
"""

import re
from collections.abc import Mapping
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "aep"

ALLOWED: Mapping[str, str] = {
    "common/settings.py": "declares the setting (`packs_dir`, `packs_autoload`); reads nothing",
    "devtools/seed.py": "the development seed installs the packs named in AEP_PACKS_AUTOLOAD",
    "registry/installer.py": "`autoload`: installation reads the pack directory it is given",
    "registry/loader.py": "the loader reads a pack directory handed to it by a command or the installer",
    "registry/scaffold.py": "`aep registry new` writes a new pack directory",
    "cli.py": "the command line: validate, install and scaffold take a pack directory",
    "policies/bundle.py": "`aep policies build` copies each pack's policy file into the bundle OPA serves",
    "runtime/container.py": "hands the Python adapter the directory its code is imported from; opens no file",
    "tools/adapters/python.py": "the Python tool adapter's import check; code is the image's (08 §10.1)",
    "devtools/mock_llm.py": "the mock model server reads the packs' fixture files at start-up",
}

_READS = re.compile(
    r"""\bpacks_dir\b|\bpacks_autoload\b|AEP_PACKS_DIR|AEP_PACKS_AUTOLOAD|/domain_packs\b|\bdomain_packs/""",
)


def offenders(root: Path, allowed: Mapping[str, str]) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative in allowed:
            continue
        if _READS.search(path.read_text(encoding="utf-8")):
            found.append(relative)
    return found


def test_only_the_listed_modules_read_the_packs_directory() -> None:
    assert offenders(SRC, ALLOWED) == [], (
        "these modules name the packs directory but are not on the list: a request never opens a "
        "pack's files (08 §2); read what the registry stored (`files`, `spec.values`, the schemas) or, "
        "if this is a command or a job, add the module to ALLOWED with the reason"
    )


def test_every_listed_module_exists_and_has_a_reason() -> None:
    for relative, reason in ALLOWED.items():
        assert (SRC / relative).is_file(), relative
        assert len(reason) > 20, relative


def test_the_guard_catches_a_planted_offender(tmp_path: Path) -> None:
    (tmp_path / "serving").mkdir()
    (tmp_path / "serving" / "render.py").write_text(
        "from pathlib import Path\n\ndef template(settings, name):\n"
        "    return (Path(settings.packs_dir) / name / 'templates' / 'x.j2').read_text()\n",
        encoding="utf-8",
    )
    (tmp_path / "serving" / "by_env.py").write_text("import os\nroot = os.environ['AEP_PACKS_DIR']\n")
    (tmp_path / "serving" / "by_path.py").write_text("ROOT = '../domain_packs/sample_pack'\n")
    (tmp_path / "serving" / "fine.py").write_text("table = 'control.domain_packs'\n")
    assert offenders(tmp_path, {}) == ["serving/by_env.py", "serving/by_path.py", "serving/render.py"]
    assert offenders(tmp_path, {"serving/render.py": "a command"}) == [
        "serving/by_env.py",
        "serving/by_path.py",
    ]
