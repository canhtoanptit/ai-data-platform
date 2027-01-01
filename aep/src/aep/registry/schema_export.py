"""Writes the JSON Schema of every manifest kind (ADR-004): generated from the models, committed, stable."""

import json
import os
from importlib.resources import files
from pathlib import Path

from aep.registry.manifests import KIND_MODELS

# Package data (aep/src/aep/schemas), so an installed wheel carries them: found through the package, never
# by a path relative to this file.
SCHEMA_DIR = Path(str(files("aep") / "schemas" / "manifests"))


def schema_text(kind: str) -> str:
    """Sorted keys, two-space indent, one trailing newline, no timestamp: a second run changes nothing."""
    schema = KIND_MODELS[kind].model_json_schema(by_alias=True, mode="validation")
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


class ReadOnlyPackageError(RuntimeError):
    """Raised when the schemas cannot be written: they are regenerated in a source checkout only."""


def export_schemas(directory: Path | None = None) -> list[Path]:
    directory = SCHEMA_DIR if directory is None else directory
    if not directory.is_dir() and directory == SCHEMA_DIR:
        raise ReadOnlyPackageError(f"{directory} does not exist: run this from a source checkout of aep")
    if not os.access(directory if directory.exists() else directory.parent, os.W_OK):
        raise ReadOnlyPackageError(
            f"{directory} is read-only: the package is installed; run this from a source checkout"
        )
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for kind in sorted(KIND_MODELS):
        path = directory / f"{kind}.json"
        path.write_text(schema_text(kind), encoding="utf-8")
        written.append(path)
    return written
