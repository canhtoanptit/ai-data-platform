"""Pack-supplied regular expressions: compiled and run by a linear-time engine, never by `re`.

A pattern in a pack runs against text any signed-in user types, on the event loop. Python's `re` backtracks,
so one pattern like `(a+)+$` can stall the service on a short input; RE2 runs in time linear in the text
whatever the pattern. The price is a smaller syntax: no lookahead, lookbehind, backreferences, possessive
quantifiers or atomic groups. Pack validation (rule SF11) compiles each pattern here, so a pattern that does
not compile fails validation, never a request.

This is the only module that imports `re2`; callers see the typed wrappers below.
"""

import importlib
import re
from collections.abc import Mapping
from typing import Any

# The package ships no type information, so this import is the one place that is untyped.
import re2  # type: ignore[import-untyped]

MAX_PATTERN_LENGTH = 500

_REASON = re.compile(r"b?['\"](.*?)['\"]?$")


class PatternError(ValueError):
    """A pattern that is not valid RE2 syntax, with the engine's reason in one line."""


class PatternMatch:
    def __init__(self, match: Any) -> None:
        self._m = match

    def group(self, name: str | int = 0) -> str | None:
        value = self._m.group(name)
        return None if value is None else str(value)

    def groupdict(self) -> dict[str, str | None]:
        return {k: (None if v is None else str(v)) for k, v in self._m.groupdict().items()}

    def span(self, group: str | int = 0) -> tuple[int, int]:
        """Where a group matched; (-1, -1) when it took no part in the match."""
        # The binding's `span` takes a number only, though its `group` takes a name.
        index = self._m.re.groupindex[group] if isinstance(group, str) else group
        start, end = self._m.span(index)
        return int(start), int(end)


class CompiledPattern:
    def __init__(self, source: str, compiled: Any) -> None:
        self.source = source
        self._c = compiled

    @property
    def group_names(self) -> frozenset[str]:
        names: Mapping[str, int] = self._c.groupindex
        return frozenset(names)

    def search(self, text: str) -> PatternMatch | None:
        m = self._c.search(text)
        return None if m is None else PatternMatch(m)

    def finditer(self, text: str, limit: int = 50) -> list[PatternMatch]:
        """Every non-overlapping match, left to right, at most `limit` of them: a caller that wants "all the
        values in this message" must not be made to loop for as long as a hostile text has matches."""
        found: list[PatternMatch] = []
        for m in self._c.finditer(text):
            found.append(PatternMatch(m))
            if len(found) >= limit:
                break
        return found

    def fullmatch(self, text: str) -> PatternMatch | None:
        m = self._c.fullmatch(text)
        return None if m is None else PatternMatch(m)


def _reason(raw: str) -> str:
    text = raw.strip()
    m = _REASON.match(text)
    text = (m.group(1) if m else text).replace("\\\\", "\\")
    return text.splitlines()[0] if text else "not valid RE2 syntax"


def _quiet_options() -> Any:
    # RE2 writes every parse error to stderr itself, with the pattern's source; the refusal is already
    # reported once, as a `PatternError`, and nothing of the platform writes outside its own log lines.
    options = re2.Options()
    options.log_errors = False
    return options


def compile_pattern(source: str) -> CompiledPattern:
    """Compile `source` as RE2; raises `PatternError` naming what the engine refused."""
    if len(source) > MAX_PATTERN_LENGTH:
        raise PatternError(f"longer than {MAX_PATTERN_LENGTH} characters")
    try:
        return CompiledPattern(source, re2.compile(source, _quiet_options()))
    except re2.error as exc:
        raise PatternError(f"not valid RE2 syntax: {_reason(str(exc))}") from None


def min_width(source: str) -> int | None:
    """The fewest characters the pattern can match, or None when that cannot be told.

    Read from the parse tree of a pattern RE2 has already accepted; the pattern is parsed, never compiled or
    run by `re`. RE2-only syntax the parser does not know gives None, which a caller treats as a refusal.
    """
    # Reads the parse tree of a pattern RE2 already accepted; nothing is compiled or run by `re`.
    parser: Any = importlib.import_module("re._parser")
    try:
        return int(parser.parse(source).getwidth()[0])
    except (re.error, RecursionError, OverflowError):
        return None
