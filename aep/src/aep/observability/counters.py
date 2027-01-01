"""In-process counters, until the metrics module exists (WP-7.1 exports these under the same names).

A counter is a name and a set of labels: `inc("platform_audit_copy_failed", event_type="auth.denied")`. Tests
read them with `value` and start clean with `reset`. Labels carry identifiers and codes, never content.
"""

import threading

_Key = tuple[str, tuple[tuple[str, str], ...]]

_counts: dict[_Key, int] = {}
# A worker thread may count too; the lock keeps an increment whole.
_lock = threading.Lock()


def _key(name: str, labels: dict[str, str]) -> _Key:
    return name, tuple(sorted(labels.items()))


def inc(name: str, **labels: str) -> None:
    key = _key(name, labels)
    with _lock:
        _counts[key] = _counts.get(key, 0) + 1


def value(name: str, **labels: str) -> int:
    with _lock:
        return _counts.get(_key(name, labels), 0)


def reset() -> None:
    with _lock:
        _counts.clear()
