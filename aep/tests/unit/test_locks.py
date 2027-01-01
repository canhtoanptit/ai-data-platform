"""`LockCheck` (04 §3.7, 02 §21.4): a lock holds when the database hiccups, the cache never empties on error,
and the durable path reads the table itself.

The request-path tests use an in-memory loader and move the clock; the two `…_now` tests read the real table
and are marked `integration`.
"""

import pytest

from aep.auth.locks import MAX_STALENESS_FACTOR, DatabaseLockLoader, LockCheck
from aep.common.errors import PlatformError
from aep.storage.engine import Engines
from aep.storage.session import platform_session, tenant_session
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeLockLoader

ALICE = "094a665b-68f5-4654-aec7-d3cffbb77d5e"
BOB = "ae966d70-57dd-4209-924a-589f443025a6"


def _check(locks: dict[str, set[str]] | None = None) -> tuple[LockCheck, FakeLockLoader, FixedClock]:
    clock = FixedClock()
    loader = FakeLockLoader(locks)
    return LockCheck(loader, clock, cache_seconds=30), loader, clock


@pytest.mark.unit
async def test_locked_subject() -> None:
    check, _, _ = _check({"acme": {ALICE}})
    assert await check.is_locked("acme", ALICE) is True
    assert await check.is_locked("acme", BOB) is False


@pytest.mark.unit
async def test_lifted_lock_is_not_a_lock() -> None:
    check, loader, clock = _check({"acme": {ALICE}})
    assert await check.is_locked("acme", ALICE) is True
    loader.locks["acme"].discard(ALICE)  # the lock was lifted (in another process)
    clock.advance(seconds=30)
    assert await check.is_locked("acme", ALICE) is False


@pytest.mark.unit
async def test_refresh_failure_keeps_last_set() -> None:
    check, loader, clock = _check({"acme": {ALICE}})
    assert await check.is_locked("acme", ALICE) is True
    loader.failing = True
    clock.advance(seconds=31)
    assert await check.is_locked("acme", ALICE) is True  # never emptied by an error
    assert await check.is_locked("acme", BOB) is False
    assert loader.loads == ["acme", "acme", "acme"]  # and every call tries the database again
    loader.failing = False
    loader.locks["acme"].add(BOB)
    assert await check.is_locked("acme", BOB) is True


@pytest.mark.unit
async def test_first_load_failure_refuses_with_503() -> None:
    check, loader, _ = _check({"acme": {ALICE}})
    loader.failing = True
    with pytest.raises(PlatformError) as refused:
        await check.is_locked("acme", BOB)
    assert (refused.value.code, refused.value.details) == ("auth.unavailable", {"dependency": "locks"})
    assert refused.value.spec.http_status == 503
    loader.failing = False
    assert await check.is_locked("acme", BOB) is False  # once it can load, it answers


@pytest.mark.unit
async def test_a_stale_lock_set_is_not_trusted_forever() -> None:
    check, loader, clock = _check({"acme": {ALICE}})
    assert await check.is_locked("acme", ALICE) is True  # loaded at t0
    loader.failing = True
    limit = 30 * MAX_STALENESS_FACTOR  # ten times the cache time: 300 s
    clock.advance(seconds=limit - 1)
    assert await check.is_locked("acme", ALICE) is True  # stale, still within the limit: kept
    assert await check.is_locked("acme", BOB) is False
    clock.advance(seconds=1)
    for subject in (ALICE, BOB):  # too old to trust, for the locked and the unlocked alike
        with pytest.raises(PlatformError) as refused:
            await check.is_locked("acme", subject)
        assert (refused.value.code, refused.value.details) == ("auth.unavailable", {"dependency": "locks"})
    clock.advance(seconds=3600)
    with pytest.raises(PlatformError):
        await check.is_locked("acme", BOB)  # and stays refused while the reloads fail
    loader.failing = False
    loader.locks["acme"] = {BOB}
    assert await check.is_locked("acme", BOB) is True  # one reload that succeeds restores the answer
    assert await check.is_locked("acme", ALICE) is False


@pytest.mark.unit
async def test_cache_expires_after_interval() -> None:
    check, loader, clock = _check({"acme": set()})
    assert await check.is_locked("acme", ALICE) is False
    loader.locks["acme"].add(ALICE)  # locked in another process
    clock.advance(seconds=29)
    assert await check.is_locked("acme", ALICE) is False  # within the cache time: not yet seen here
    assert loader.loads == ["acme"]
    clock.advance(seconds=1)
    assert await check.is_locked("acme", ALICE) is True
    assert loader.loads == ["acme", "acme"]


@pytest.mark.unit
async def test_invalidate_is_seen_at_once() -> None:
    check, loader, _ = _check({"acme": set(), "globex": set()})
    assert await check.is_locked("acme", ALICE) is False
    assert await check.is_locked("globex", ALICE) is False
    loader.locks["acme"].add(ALICE)  # locked in this process
    check.invalidate("acme")
    assert await check.is_locked("acme", ALICE) is True
    assert loader.loads == ["acme", "globex", "acme"]  # globex was not reloaded


@pytest.mark.unit
async def test_locks_are_per_tenant() -> None:
    check, _, _ = _check({"acme": {ALICE}, "globex": set()})
    assert await check.is_locked("acme", ALICE) is True
    assert await check.is_locked("globex", ALICE) is False
    # A first load that fails for one tenant refuses that tenant only.
    failing, loader, _ = _check({"acme": {ALICE}})
    assert await failing.is_locked("acme", BOB) is False
    loader.failing = True
    with pytest.raises(PlatformError):
        await failing.is_locked("globex", BOB)
    assert await failing.is_locked("acme", ALICE) is True


@pytest.mark.integration
async def test_is_locked_now_reads_the_table_not_the_cache(engines: Engines) -> None:
    check = LockCheck(DatabaseLockLoader(engines), FixedClock(), cache_seconds=300)
    assert await check.is_locked("acme", ALICE) is False  # the cache now says "not locked" for 300 s
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.subject_locks (lock_id, tenant_id, subject_id, reason, source, locked_by)"
            " values ('slk_test_1', 'acme', %s, 'test', 'admin', 'sub:carol')",
            [ALICE],
        )
    assert await check.is_locked("acme", ALICE) is False  # the request path's cache is still trusted
    async with tenant_session(engines, "acme") as conn:
        assert await check.is_locked_now(conn, "acme", ALICE) is True
        assert await check.is_locked_now(conn, "acme", BOB) is False
    # Another tenant's session sees no lock of acme's, and a lock of acme does not lock the subject in globex.
    async with tenant_session(engines, "globex") as conn:
        assert await check.is_locked_now(conn, "acme", ALICE) is False
        assert await check.is_locked_now(conn, "globex", ALICE) is False
    async with admin_conn() as conn:
        await conn.execute(
            "update control.subject_locks set lifted_at = now(), lifted_by = 'sub:frank'"
            " where lock_id = 'slk_test_1'"
        )
    async with tenant_session(engines, "acme") as conn:
        assert await check.is_locked_now(conn, "acme", ALICE) is False
    # The database loader of the request path reads the same rows, per tenant.
    assert await DatabaseLockLoader(engines).active_subjects("acme") == frozenset()


@pytest.mark.integration
async def test_is_service_disabled_now_reads_the_table_not_the_cache(engines: Engines) -> None:
    check = LockCheck(DatabaseLockLoader(engines), FixedClock(), cache_seconds=300)
    async with platform_session(engines) as conn:
        assert await check.is_service_disabled_now(conn, "kb-sync-acme") is False
        assert await check.is_service_disabled_now(conn, "kb-sync-unregistered") is True
    async with admin_conn() as conn:
        await conn.execute(
            "update control.service_clients set status = 'disabled' where client_id = 'kb-sync-acme'"
        )
    try:
        async with tenant_session(engines, "acme") as conn:
            assert await check.is_service_disabled_now(conn, "kb-sync-acme") is True
    finally:
        async with admin_conn() as conn:
            await conn.execute(
                "update control.service_clients set status = 'active' where client_id = 'kb-sync-acme'"
            )


@pytest.mark.integration
async def test_database_loader_reads_active_locks_of_one_tenant(engines: Engines) -> None:
    async with admin_conn() as conn:
        await conn.execute(
            "insert into control.subject_locks (lock_id, tenant_id, subject_id, reason, source, locked_by)"
            " values ('slk_a', 'acme', %s, 'test', 'admin', 'sub:carol'),"
            " ('slk_g', 'globex', %s, 'test', 'admin', 'sub:grace'),"
            " ('slk_l', 'acme', %s, 'test', 'admin', 'sub:carol')",
            [ALICE, BOB, BOB],
        )
        await conn.execute(
            "update control.subject_locks set lifted_at = now(), lifted_by = 'sub:frank'"
            " where lock_id = 'slk_l'"
        )
    loader = DatabaseLockLoader(engines)
    assert await loader.active_subjects("acme") == {ALICE}
    assert await loader.active_subjects("globex") == {BOB}
