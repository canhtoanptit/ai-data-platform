"""Valkey keys and the tenant cache (04 §5, 05 §1)."""

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
from redis.exceptions import ConnectionError as ValkeyConnectionError

from aep.common import cache
from aep.common.cache import KEY_PREFIX, MISS, TenantCache, key
from aep.observability import counters
from aep.runtime.container import tenant_cache
from aep.storage.session import TENANT_ID_PATTERN

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "aep"


class FakeValkey:
    """The two calls the cache makes, over a dictionary; `down=True` is a Valkey nobody can reach."""

    def __init__(self, *, down: bool = False) -> None:
        self.store: dict[str, bytes] = {}
        self.down = down
        self.ttls: dict[str, int] = {}

    async def get(self, name: str) -> bytes | None:
        if self.down:
            raise ValkeyConnectionError("refused")
        return self.store.get(name)

    async def set(self, name: str, value: str, ex: int | None = None) -> None:
        if self.down:
            raise ValkeyConnectionError("refused")
        self.store[name] = value.encode()
        if ex is not None:
            self.ttls[name] = ex


def make(fake: FakeValkey) -> TenantCache:
    return tenant_cache(fake)  # type: ignore[arg-type]


async def test_roundtrip() -> None:
    fake = FakeValkey()
    tenant = make(fake)
    assert await tenant.get("acme", "intent", "q1") is MISS
    await tenant.set("acme", "intent", "q1", value={"intent": "weather", "scores": [0.9, 1]}, ttl=60)
    assert await tenant.get("acme", "intent", "q1") == {"intent": "weather", "scores": [0.9, 1]}
    assert fake.ttls[key("acme", "intent", "q1")] == 60
    # What is stored carries the tenant it was stored for.
    assert json.loads(fake.store[key("acme", "intent", "q1")])["t"] == "acme"
    # A stored JSON null is a value, not a miss.
    await tenant.set("acme", "intent", "none", value=None, ttl=60)
    assert await tenant.get("acme", "intent", "none") is None


async def test_value_with_another_tenant_is_a_miss_and_counted() -> None:
    """S74: a value planted under an `acme` key that was stored for `globex`."""
    fake = FakeValkey()
    fake.store[key("acme", "intent", "q1")] = json.dumps(
        {"t": "globex", "v": {"secret": "globex data"}}
    ).encode()
    before = counters.value("aep_cache_tenant_mismatch_total", namespace="intent")
    assert await make(fake).get("acme", "intent", "q1") is MISS
    assert counters.value("aep_cache_tenant_mismatch_total", namespace="intent") == before + 1


async def test_unreadable_value_is_a_miss() -> None:
    fake = FakeValkey()
    tenant = make(fake)
    name = key("acme", "intent", "q1")
    for stored in (b"not json", b"\xff\xfe", b"[1, 2]", b'"text"', b'{"t": "acme"}', b""):
        fake.store[name] = stored
        assert await tenant.get("acme", "intent", "q1") is MISS, stored


async def test_an_unreachable_valkey_is_a_miss_and_a_dropped_write() -> None:
    tenant = make(FakeValkey(down=True))
    assert await tenant.get("acme", "intent", "q1") is MISS
    await tenant.set("acme", "intent", "q1", value=1, ttl=60)  # no error


def test_the_key_begins_with_the_tenant_and_encodes_its_parts() -> None:
    assert key("acme", "ratelimit", "user", "abc") == f"{KEY_PREFIX}:acme:ratelimit:user:abc"
    # A separator inside a part cannot be read as one: two part lists never give one key.
    assert key("acme", "ns", "a:b") != key("acme", "ns", "a", "b")
    assert key("acme", "ns", "service:kb-sync") == "aep:acme:ns:service%3Akb-sync"
    assert key("acme", "ns", "../x y") == "aep:acme:ns:..%2Fx%20y"
    assert key("acme", "ns", "a") != key("globex", "ns", "a")


@pytest.mark.parametrize("tenant", ["", "_platform", "Acme", "a", "acme:x", "a b", "x" * 64])
def test_a_key_needs_a_tenant_id(tenant: str) -> None:
    with pytest.raises(ValueError, match="tenant"):
        key(tenant, "ns", "a")


def test_a_key_needs_a_namespace_and_stays_short() -> None:
    for namespace in ("", "a:b", "a b", "*"):
        with pytest.raises(ValueError, match="namespace"):
            key("acme", namespace, "a")
    with pytest.raises(ValueError, match="512"):
        key("acme", "ns", "x" * 600)


def test_the_tenant_pattern_is_the_one_of_storage() -> None:
    # `common` is below `storage` and cannot import it: the two patterns are held equal here.
    assert cache.TENANT_ID.pattern == TENANT_ID_PATTERN.pattern


# "aep:acme:..." or "aep:{tenant}:...": a key written by hand. Not "aep: refusing to start".
_HAND_BUILT = re.compile(rf"{KEY_PREFIX}:[a-z0-9_{{-]")
_CLIENT_CALLS = {"get", "set", "getex", "setex", "setnx", "getdel", "getset", "mget", "mset", "append"}


def _violations(path: Path, source: str) -> list[str]:
    """Where `source` reads or writes a Valkey key without `TenantCache`: a `get`/`set`-like call on
    something called `valkey`, `redis` or `client`, or a key written by hand."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in _CLIENT_CALLS:
                receiver = node.func.value
                names = {n.attr for n in ast.walk(receiver) if isinstance(n, ast.Attribute)} | {
                    n.id for n in ast.walk(receiver) if isinstance(n, ast.Name)
                }
                if any("valkey" in n or "redis" in n or n.lstrip("_") == "client" for n in names):
                    found.append(f"{path.name}:{node.lineno}: .{node.func.attr}() on the client")
        # An f-string holds its literal parts as constants, so one test covers both spellings.
        if isinstance(node, ast.Constant) and _HAND_BUILT.match(str(node.value)):
            found.append(f"{path.name}:{node.lineno}: a key written by hand")
    return found


def test_no_other_module_calls_the_client_get_or_set() -> None:
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path == SRC / "common" / "cache.py":
            continue
        offenders += _violations(path, path.read_text(encoding="utf-8"))
    assert offenders == []


def test_the_check_finds_what_it_looks_for() -> None:
    bad: Any = (
        "import redis.asyncio as redis\n"
        "async def f(client):\n"
        "    await client.get('x')\n"
        "    await client.set('x', 1)\n"
        "async def g(container):\n"
        "    await container.valkey.mget(['a'])\n"
        "KEY = 'aep:acme:x'\n"
        "OTHER = f'aep:acme:{1}'\n"
    )
    assert len(_violations(Path("bad.py"), bad)) == 5
    clean = "import redis\nasync def f(client, k):\n    return await client.eval('return 1', 1, k)\n"
    assert _violations(Path("ok.py"), clean) == []
