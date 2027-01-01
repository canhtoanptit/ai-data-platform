"""Inside and outside the enterprise (02 §20.8): the one implementation the validator, the invoker and
the gateway share.

A host list — `AEP_FIRST_PARTY_HOSTS`, `AEP_INTERNAL_HOSTS`, a tool's `egress.allowedHosts` — holds exact
hosts (a name or an IP literal) and `*.suffix` patterns with at least two labels after the star.
`host_matches` is the one matcher for all three: an exact entry matches that host, case aside; a pattern
matches a host *below* its suffix — never the suffix itself, never `badexample.org` for `*.example.org`,
never an IP literal. Any other form (a bare `*`, `*.com`, `a.*.org`, `*example.org`) matches nothing, so an
entry the validator would refuse reaches nothing at run time either.

An entry may end in `:<port>` (1-65535; an IPv6 literal is then written `[::1]:8080`). `entry_admits` is the
one reading of an egress entry — host and port: without a port an entry admits the scheme's own port and no
other (80 for `http`, 443 for `https`), so a listed host is not a way to its other services (05 §9). The
inside/outside questions (`is_internal`, `is_external`) are about hosts and ignore a port part.
"""

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final, Protocol

__all__ = [
    "DEFAULT_PORTS",
    "DeploymentHosts",
    "HostLists",
    "entry_admits",
    "entry_host",
    "host_matches",
    "is_external",
    "is_host_entry",
    "is_internal",
    "is_too_broad",
]

_LABEL: Final = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
_NAME: Final = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
_PATTERN: Final = re.compile(rf"\*\.{_LABEL}(?:\.{_LABEL})+")
_PORT: Final = re.compile(r"[1-9][0-9]{0,4}")
DEFAULT_PORTS: Final = {"http": 80, "https": 443}


class HostLists(Protocol):
    """What the question needs of a deployment: `Settings` satisfies it, and so does a test's stand-in."""

    @property
    def first_party_hosts(self) -> list[str]: ...

    @property
    def internal_hosts(self) -> list[str]: ...


@dataclass(frozen=True)
class DeploymentHosts:
    """The two host lists as plain values, for a caller that has no `Settings` (an author's validation)."""

    first_party_hosts: list[str] = field(default_factory=list)
    internal_hosts: list[str] = field(default_factory=list)


def is_too_broad(pattern: str) -> bool:
    """A bare `*`, or a wildcard with fewer than two labels after the star (`*.com`): it would make every
    host of a public suffix "inside the enterprise"."""
    return pattern == "*" or (pattern.startswith("*.") and pattern[2:].count(".") < 1)


def _bare(value: str) -> str:
    """Lower-cased, without surrounding space or the brackets of an IPv6 literal."""
    text = value.strip().lower()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return text


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _is_pattern(pattern: str) -> bool:
    return bool(_PATTERN.fullmatch(pattern)) and not is_too_broad(pattern)


def _split(entry: str) -> tuple[str, int | None] | None:
    """An entry's host part and its port (None when it names none); None when the port part is malformed.
    `[::1]:8080`, `[::1]`, `::1` (an IPv6 literal without brackets has no port), `api:8000`, `api`."""
    text = entry.strip()
    if text.startswith("["):
        close = text.find("]")
        if close < 0:
            return None
        host, rest = text[: close + 1], text[close + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None
        port_text = rest[1:]
    elif text.count(":") == 1:
        host, port_text = text.split(":")
    else:
        return text, None
    if not _PORT.fullmatch(port_text) or int(port_text) > 65535:
        return None
    return host, int(port_text)


def entry_host(entry: str) -> str:
    """The host part of an entry, its port part dropped (the whole text when the port is malformed)."""
    parts = _split(entry)
    return entry if parts is None else parts[0]


def entry_admits(entry: str, host: str, port: int | None, scheme: str) -> bool:
    """Whether an egress entry admits `scheme://host:port` — the host by `host_matches`, the port exactly:
    the entry's own, or the scheme's when the entry names none. `port=None` is the scheme's own."""
    parts = _split(entry)
    if parts is None:
        return False
    pattern, entry_port = parts
    default = DEFAULT_PORTS.get(scheme)
    wanted = entry_port if entry_port is not None else default
    actual = port if port is not None else default
    return wanted is not None and actual == wanted and host_matches(host, pattern)


def host_matches(host: str, pattern: str) -> bool:
    """Whether `pattern` — an entry of a host list — admits `host` (see the module docstring)."""
    host, pattern = _bare(host), _bare(pattern)
    if not host or not pattern or "*" in host:
        return False
    if "*" not in pattern:
        return host == pattern
    if not _is_pattern(pattern) or _is_ip(host):
        return False
    suffix = pattern[1:]  # ".example.org"
    head = host[: -len(suffix)] if host.endswith(suffix) else ""
    return bool(head) and not head.endswith(".")


def is_host_entry(entry: str) -> bool:
    """The forms a host list may hold (rule SF8): a host name, an IP literal (an IPv6 one with or without
    brackets), or a `*.suffix` pattern with at least two labels after the star — each optionally followed by
    `:<port>` (1-65535; `[::1]:8080`) — no scheme, path or other wildcard, nothing as broad as `*.com`."""
    if not entry or entry.strip() != entry:
        return False
    parts = _split(entry)
    if parts is None:
        return False
    text = parts[0]
    if not text:
        return False
    bare = _bare(text)
    if _is_ip(bare):
        return True
    if text.startswith("["):
        return False  # brackets around something that is not an IPv6 address
    lowered = text.lower()
    if lowered.startswith("*"):
        return _is_pattern(lowered)
    return len(lowered) <= 253 and bool(_NAME.fullmatch(lowered))


def _covers(pattern: str, entry: str) -> bool:
    """A pattern covers a wildcard entry when it is the same or a shorter suffix of it."""
    return _is_pattern(pattern) and _is_pattern(entry) and entry[1:].endswith(pattern[1:])


def is_internal(host: str, settings: HostLists) -> bool:
    """Whether a host — or an egress entry, whose port part is ignored — is inside the enterprise."""
    host = _bare(entry_host(host))
    patterns = [_bare(entry_host(p)) for p in (*settings.first_party_hosts, *settings.internal_hosts)]
    if host.startswith("*"):
        # An egress entry that is itself a wildcard is inside only when a pattern covers all of it.
        return any(_covers(p, host) for p in patterns)
    return any(host_matches(host, p) for p in patterns)


def is_external(hosts: Iterable[str], settings: HostLists) -> bool:
    """True when any host is not internal; an empty list reaches nothing, so it is not external."""
    return any(not is_internal(h, settings) for h in hosts)
