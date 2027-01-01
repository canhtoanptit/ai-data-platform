"""Locale and time-zone resolution, and the text templates of `aep/src/aep/locales/` (05 §2.2 step 4).

Only English ships. `t()` reads `locales/<locale>.yaml` for the locale asked for — the full tag, then its
primary subtag — and falls back to `en` for a key the file lacks, so a locale added later may translate a
part of the catalogue and nothing breaks. The files are data: no code in the platform imports them but this
module.
"""

import re
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

LOCALES_DIR: Final = Path(__file__).resolve().parent.parent / "locales"
FALLBACK_LOCALE: Final = "en"
# A language tag as BCP 47 writes it, in the shape this platform accepts: a 2-3 letter language, then
# subtags of 2-8 letters or digits. Not a registry check: an unknown but well-formed tag is kept and falls
# back to English when its text is read.
_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}")
_MAX_HEADER = 512


def _valid_tag(value: str | None) -> str | None:
    if value is None:
        return None
    candidate = value.strip()
    return candidate if _TAG.fullmatch(candidate) else None


def parse_accept_language(header: str | None) -> list[str]:
    """The language tags of an `Accept-Language` header, best first; `*`, `q=0` and malformed entries are
    dropped. Ties keep the order written."""
    if not header or len(header) > _MAX_HEADER:
        return []
    ranked: list[tuple[float, int, str]] = []
    for position, entry in enumerate(header.split(",")):
        tag, _, params = entry.partition(";")
        weight = 1.0
        if params.strip().lower().startswith("q="):
            try:
                weight = float(params.strip()[2:])
            except ValueError:
                continue
        valid = _valid_tag(tag)
        if valid is not None and weight > 0:
            ranked.append((-weight, position, valid))
    return [tag for _, _, tag in sorted(ranked)]


def resolve_locale(
    body: str | None, accept_language: str | None, preference: str | None, tenant_default: str
) -> str:
    """Body, then `Accept-Language`, then the person's preference, then the tenant's default (02 §5.1): the
    first that is a well-formed tag."""
    for candidate in (body, *parse_accept_language(accept_language), preference):
        valid = _valid_tag(candidate)
        if valid is not None:
            return valid
    return _valid_tag(tenant_default) or FALLBACK_LOCALE


def valid_timezone(name: str | None) -> str | None:
    """`name` when it is an IANA zone this host knows, else None."""
    if not name or len(name) > 64:
        return None
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return name


def resolve_timezone(body: str | None, preference: str | None, tenant_default: str) -> str:
    """Body, then the person's preference, then the tenant's default; a name `zoneinfo` does not know is
    skipped, and a default that is itself invalid is `UTC` (05 §2.2 step 4)."""
    for candidate in (body, preference, tenant_default):
        valid = valid_timezone(candidate)
        if valid is not None:
            return valid
    return "UTC"


@cache
def _catalogue(locale: str) -> Mapping[str, Any]:
    path = LOCALES_DIR / f"{locale}.yaml"
    if not path.is_file():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _lookup(catalogue: Mapping[str, Any], key: str) -> str | None:
    node: Any = catalogue
    for part in key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def _candidates(locale: str) -> list[str]:
    valid = _valid_tag(locale)
    if valid is None:
        return [FALLBACK_LOCALE]
    primary = valid.split("-")[0].lower()
    # The locale is also a file name: only a well-formed tag, lower-cased, ever reaches the file system.
    ordered = [valid.lower(), primary, FALLBACK_LOCALE]
    return list(dict.fromkeys(ordered))


def t(key: str, locale: str = FALLBACK_LOCALE, **variables: object) -> str:
    """The text for `key` in `locale`, with `{name}` placeholders filled from `variables`.

    A key the locale's file lacks is read from English. A key English lacks too is a programming error
    (`LookupError`): every key a code path asks for is in `en.yaml`, which a unit test checks.
    """
    for candidate in _candidates(locale):
        template = _lookup(_catalogue(candidate), key)
        if template is not None:
            return template.format_map({name: str(value) for name, value in variables.items()})
    raise LookupError(f"locale key {key!r} is not in {FALLBACK_LOCALE}.yaml")


def reload_catalogues() -> None:
    """Forget what was read (a test that writes a locale file)."""
    _catalogue.cache_clear()
