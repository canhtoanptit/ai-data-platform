"""Inside and outside the enterprise (02 §20.8): the one implementation the validator, the invoker and
the gateway share."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol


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


def _matches(host: str, pattern: str) -> bool:
    if pattern.startswith("*."):
        return host.endswith(pattern[1:]) and host != pattern[2:]
    return host == pattern


def _covers(pattern: str, entry: str) -> bool:
    """A pattern covers a wildcard entry when it is the same or a shorter suffix of it."""
    return pattern.startswith("*.") and entry.startswith("*.") and entry[1:].endswith(pattern[1:])


def is_internal(host: str, settings: HostLists) -> bool:
    host = host.strip().lower()
    patterns = [p.lower() for p in (*settings.first_party_hosts, *settings.internal_hosts)]
    if host.startswith("*"):
        # An egress entry that is itself a wildcard is inside only when a pattern covers all of it.
        return any(_covers(p, host) for p in patterns)
    return any(_matches(host, p) for p in patterns)


def is_external(hosts: Iterable[str], settings: HostLists) -> bool:
    """True when any host is not internal; an empty list reaches nothing, so it is not external."""
    return any(not is_internal(h, settings) for h in hosts)
