"""Secrets: read through one port, by reference, never held in a manifest (04 §9.5, 08 §5).

A reference is `secret://<scope>/<name>`, and the scope says who may name it (04 §9.5):

- `pack.<pack id>` — a manifest of that pack and no other (rule SF32; the gateway checks again, `owned_by`);
- `tenant.<tenant id>` — that tenant's own settings;
- `platform` — the platform's configuration only.

`parse_secret_ref` is the only parser of that form: a scope of any other shape is a `ValueError`. The name is
one path segment of letters, digits, `.`, `_` and `-`, starting with a letter or a digit — never `.` or `..`,
so a reference can never climb out of the file backend's directory. `SecretResolver.resolve(ref)` returns the
value as a `SecretStr`, so a `repr` or a log line shows asterisks.

- `EnvSecretResolver` — the variable `AEP_SECRET_<SCOPE>__<NAME>` (`env_variable`): scope and name
  upper-cased, every character that is not a letter or a digit written `_`, and two underscores between them
  (local development: `.env`). Two references of different scopes never read the same variable: a reference
  whose folded form could be read two ways is refused as missing — upper-case letters (the fold would merge
  them with lower-case ones), a `-` in a tenant id (`tenant.a-b` would fold like `tenant.a_b`), a folded scope
  or name holding `__` (where the scope ends would be a guess), a scope ending in `_`.
- `FileSecretResolver(directory)` — the file `<directory>/<scope>/<name>`, as External Secrets Operator mounts
  them (production). The value is the file's text without its final line break.

A missing secret raises `SecretMissing`, which names the reference — a name may be logged — and never a value.
The `openbao` backend is WP-10's.
"""

import asyncio
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

import structlog
from pydantic import SecretStr

__all__ = [
    "EnvSecretResolver",
    "FileSecretResolver",
    "SecretMissing",
    "SecretRef",
    "SecretResolver",
    "env_variable",
    "pack_scope",
    "parse_secret_ref",
]

_log = structlog.get_logger(__name__)

_SCHEME: Final = "secret://"
_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# 02 §2: a pack id, a tenant id. The scope is one of three shapes and nothing else.
_SCOPE: Final = re.compile(r"pack\.[a-z][a-z0-9_]{2,40}|tenant\.[a-z0-9][a-z0-9_-]{1,62}|platform")
_NOT_ALNUM: Final = re.compile(r"[^A-Za-z0-9]")


class SecretMissing(LookupError):
    """No value for a reference. Its text is the reference, which is a name and may be logged."""


@dataclass(frozen=True)
class SecretRef:
    scope: str
    name: str

    def __str__(self) -> str:
        return f"{_SCHEME}{self.scope}/{self.name}"


def pack_scope(pack_id: str) -> str:
    """The scope of a pack's own secrets: `pack.<pack id>`."""
    return f"pack.{pack_id}"


def parse_secret_ref(ref: str) -> SecretRef:
    """`secret://<scope>/<name>` → `SecretRef`; `ValueError` for anything else."""
    if not ref.startswith(_SCHEME):
        raise ValueError("a secret reference starts with secret://")
    scope, sep, name = ref[len(_SCHEME) :].partition("/")
    if not sep or not _SCOPE.fullmatch(scope) or not _NAME.fullmatch(name):
        raise ValueError(
            "a secret reference is secret://<scope>/<name>: the scope pack.<pack id>, tenant.<tenant id> or"
            " platform, the name one segment"
        )
    return SecretRef(scope, name)


def _fold(text: str) -> str:
    return _NOT_ALNUM.sub("_", text).upper()


def env_variable(ref: SecretRef) -> str:
    """`AEP_SECRET_<SCOPE>__<NAME>`; `ValueError` when the fold could be read as another scope's reference."""
    if any(c.isupper() for c in f"{ref.scope}/{ref.name}"):
        raise ValueError("upper-case letters would fold together with lower-case ones")
    if ref.scope.startswith("tenant.") and "-" in ref.scope:
        raise ValueError("a '-' in a tenant id would fold like '_'")
    scope, name = _fold(ref.scope), _fold(ref.name)
    if "__" in scope or scope.endswith("_") or "__" in name:
        raise ValueError("the folded scope or name would not show where the scope ends")
    return f"AEP_SECRET_{scope}__{name}"


class SecretResolver(Protocol):
    async def resolve(self, ref: str) -> SecretStr:
        """The value of `ref`; `SecretMissing` when there is none, `ValueError` for a malformed reference."""
        ...


class EnvSecretResolver:
    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = os.environ if environ is None else environ

    async def resolve(self, ref: str) -> SecretStr:
        parsed = parse_secret_ref(ref)
        try:
            variable = env_variable(parsed)
        except ValueError:
            # Read it, and another scope's reference with the same fold could be answered with this value.
            _log.warning("secret.ambiguous", secret=str(parsed), backend="env")
            raise SecretMissing(str(parsed)) from None
        value = self._environ.get(variable)
        if not value:
            _log.warning("secret.missing", secret=str(parsed), backend="env")
            raise SecretMissing(str(parsed))
        return SecretStr(value)


class FileSecretResolver:
    def __init__(self, directory: Path) -> None:
        self._directory = directory.resolve()

    async def resolve(self, ref: str) -> SecretStr:
        parsed = parse_secret_ref(ref)
        path = self._directory / parsed.scope / parsed.name
        try:
            text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError, PermissionError):
            _log.warning("secret.missing", secret=str(parsed), backend="file")
            raise SecretMissing(str(parsed)) from None
        value = text[:-1] if text.endswith("\n") else text
        if not value:
            _log.warning("secret.missing", secret=str(parsed), backend="file")
            raise SecretMissing(str(parsed))
        return SecretStr(value)
