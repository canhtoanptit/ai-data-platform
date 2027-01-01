"""The tool gateway's stores (WP-3.2): the rate limiter on Valkey database 15, the output store on `aep_test`
and its object store, and the execution repository's unique-index translations — each against the real
service. A service that cannot be reached fails the test."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest

from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.runtime.container import Container
from aep.storage.repositories.outputs import OutputStore
from aep.storage.repositories.tool_executions import NewExecution, ToolExecutionRepository
from aep.storage.session import tenant_session
from aep.tools.ratelimit import ToolRateLimiter, subject_part
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------------------- rate limits


@pytest.fixture
async def limiter(container: Container, clock: FixedClock) -> ToolRateLimiter:
    assert await container.valkey.ping()  # database 15, emptied by the container fixture
    return ToolRateLimiter(container.valkey, clock)


async def test_tenant_bucket_refills_with_time(limiter: ToolRateLimiter, clock: FixedClock) -> None:
    for _ in range(3):
        assert (
            await limiter.check(
                "acme", "testing.echo", "s1", per_tenant_per_minute=3, per_subject_per_hour=None
            )
            is None
        )
    refused = await limiter.check(
        "acme", "testing.echo", "s2", per_tenant_per_minute=3, per_subject_per_hour=None
    )
    assert refused is not None and refused.scope == "tenant" and refused.retry_after_seconds == 20
    # Another tenant, another tool: their own buckets.
    assert (
        await limiter.check(
            "globex", "testing.echo", "s1", per_tenant_per_minute=3, per_subject_per_hour=None
        )
        is None
    )
    assert (
        await limiter.check("acme", "testing.slow", "s1", per_tenant_per_minute=3, per_subject_per_hour=None)
        is None
    )
    clock.advance(seconds=20)
    assert (
        await limiter.check("acme", "testing.echo", "s1", per_tenant_per_minute=3, per_subject_per_hour=None)
        is None
    )
    assert (
        await limiter.check("acme", "testing.echo", "s1", per_tenant_per_minute=3, per_subject_per_hour=None)
        is not None
    )


async def test_subject_window_is_a_sliding_hour(limiter: ToolRateLimiter, clock: FixedClock) -> None:
    for _ in range(2):
        assert (
            await limiter.check(
                "acme", "testing.write", "alice", per_tenant_per_minute=100, per_subject_per_hour=2
            )
            is None
        )
        clock.advance(minutes=10)
    refused = await limiter.check(
        "acme", "testing.write", "alice", per_tenant_per_minute=100, per_subject_per_hour=2
    )
    assert refused is not None and refused.scope == "subject" and refused.retry_after_seconds == 40 * 60
    # Another subject has its own hour; a refused call paid nothing, so the tenant bucket is still near full.
    assert (
        await limiter.check("acme", "testing.write", "bob", per_tenant_per_minute=100, per_subject_per_hour=2)
        is None
    )
    clock.advance(minutes=41)
    assert (
        await limiter.check(
            "acme", "testing.write", "alice", per_tenant_per_minute=100, per_subject_per_hour=2
        )
        is None
    )


async def test_a_call_refused_by_one_limit_is_not_charged_to_the_other(limiter: ToolRateLimiter) -> None:
    assert (
        await limiter.check("acme", "testing.write", "alice", per_tenant_per_minute=1, per_subject_per_hour=5)
        is None
    )
    # The tenant bucket is empty: this call is refused and must not take a place in alice's hour.
    for _ in range(3):
        refused = await limiter.check(
            "acme", "testing.write", "alice", per_tenant_per_minute=1, per_subject_per_hour=5
        )
        assert refused is not None and refused.scope == "tenant"
    window = f"aep:acme:toolrate:testing.write:subject:{subject_part('alice')}"  # a hash, never the id
    count = await limiter._script.registered_client.zcard(window)  # type: ignore[attr-defined]
    assert count == 1


async def test_no_limit_declared_is_no_limit(limiter: ToolRateLimiter) -> None:
    for _ in range(5):
        assert (
            await limiter.check(
                "acme", "testing.x", "s", per_tenant_per_minute=None, per_subject_per_hour=None
            )
            is None
        )


# --------------------------------------------------------------------------------------------- outputs


@pytest.fixture
def store(container: Container, tmp_path: Path) -> OutputStore:
    return OutputStore(container.engines, (tmp_path / "objects").as_uri(), inline_limit=1024)


async def put(
    container: Container, store: OutputStore, content: dict[str, object], tenant: str = "acme"
) -> str:
    ref = new_id(IdPrefix.OUTPUT)
    async with tenant_session(container.engines, tenant) as conn:
        await store.put(
            conn,
            output_ref=ref,
            tenant_id=tenant,
            content=content,  # type: ignore[arg-type]
            classification="internal",
            tainted=True,
            expires_at=container.clock.now() + timedelta(days=30),
            request_id="req_1",
            evidence={"sources": ["a"]},
        )
    return ref


async def test_small_outputs_stay_in_the_row_and_large_ones_go_to_the_object_store(
    container: Container, store: OutputStore, tmp_path: Path
) -> None:
    small = await put(container, store, {"n": 1})
    large_content = {"blob": "x" * 5000}
    large = await put(container, store, large_content)
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select output_ref, content is not null, content_uri, size_bytes, evidence, request_id"
            " from runtime.task_outputs order by size_bytes"
        )
        rows = await cursor.fetchall()
    assert rows[0][:2] == (small, True) and rows[0][2] is None
    assert rows[1][:2] == (large, False) and str(rows[1][2]).startswith("file://")
    assert rows[1][4] == {"sources": ["a"]} and rows[1][5] == "req_1"
    assert (tmp_path / "objects" / "acme" / "task_outputs" / f"{large}.json").is_file()
    got = await store.get(large, "acme")
    assert got is not None and got.content == large_content and got.tainted is True
    assert (await store.get(small, "acme")).content == {"n": 1}  # type: ignore[union-attr]
    # Another tenant's session sees neither.
    assert await store.get(large, "globex") is None and await store.get(small, "globex") is None


async def test_an_object_changed_behind_the_platform_is_refused(
    container: Container, store: OutputStore, tmp_path: Path
) -> None:
    ref = await put(container, store, {"blob": "y" * 5000})
    path = tmp_path / "objects" / "acme" / "task_outputs" / f"{ref}.json"
    path.write_bytes(json.dumps({"blob": "tampered" + "y" * 4992}).encode())
    with pytest.raises(PlatformError) as caught:
        await store.get(ref, "acme")
    assert caught.value.details == {"reason": "output_object_changed"}
    path.unlink()
    with pytest.raises(PlatformError) as caught:
        await store.get(ref, "acme")
    assert caught.value.details == {"reason": "output_object_missing"}
    # A row whose URI names another file is refused before anything is read.
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.task_outputs set content_uri = 'file:///etc/passwd' where output_ref = %s", [ref]
        )
    with pytest.raises(PlatformError) as caught:
        await store.get(ref, "acme")
    assert caught.value.details == {"reason": "output_object_mismatch"}


def test_only_a_file_object_store_and_plain_names(container: Container) -> None:
    with pytest.raises(ValueError, match="file://"):
        OutputStore(container.engines, "s3://bucket/objects")
    store = OutputStore(container.engines, "file:///tmp/aep-objects")
    for tenant, ref in (("../acme", "out_01JAAAAAAAAAAAAAAAAAAAAAAA"), ("acme", "../../etc/passwd")):
        with pytest.raises(ValueError):
            store._object_path(tenant, ref)


# --------------------------------------------------------------------------- the repository's indexes


def new(key: str, started_ago: float = 0.0, *, clock: FixedClock) -> NewExecution:
    return NewExecution(
        tool_execution_id=new_id(IdPrefix.TOOL_EXECUTION),
        tenant_id="acme",
        request_id="req_1",
        workflow_id=None,
        task_id=None,
        agent_run_id=None,
        tool_id="testing.write",
        tool_version="1.0.0",
        capability_id="testing.write.run",
        capability_version="1.0.0",
        idempotency_key=key,
        args_hash="h",
        args_redacted={},
        policy_decision_id=None,
        approval_id=None,
        started_at=clock.now() - timedelta(seconds=started_ago),
    )


async def test_one_running_row_per_key_and_the_stale_one_is_taken_over(
    container: Container, clock: FixedClock
) -> None:
    repo, engines, now = ToolExecutionRepository(), container.engines, clock.now()
    first = new("idem_k1", started_ago=100, clock=clock)
    async with tenant_session(engines, "acme") as conn:
        assert (
            await repo.insert_running(
                conn, first, stale_before=now - timedelta(seconds=200), stale_status="unknown", now=now
            )
        ).attempt == 1
    with pytest.raises(PlatformError) as caught:
        async with tenant_session(engines, "acme") as conn:
            await repo.insert_running(
                conn,
                new("idem_k1", clock=clock),
                stale_before=now - timedelta(seconds=200),
                stale_status="unknown",
                now=now,
            )
    assert caught.value.code == "conflict.state" and caught.value.details["reason"] == "attempt_running"
    async with tenant_session(engines, "acme") as conn:
        second = new("idem_k1", clock=clock)
        inserted = await repo.insert_running(
            conn, second, stale_before=now - timedelta(seconds=50), stale_status="unknown", now=now
        )
    assert inserted.attempt == 2 and [r.tool_execution_id for r in inserted.taken_over] == [
        first.tool_execution_id
    ]
    assert inserted.taken_over[0].status == "unknown"
    assert (
        inserted.taken_over[0].error is not None
        and inserted.taken_over[0].error.code == "tool.outcome_unknown"
    )
    async with tenant_session(engines, "acme") as conn:
        assert await repo.count_attempts(conn, "acme", "idem_k1") == 2
        latest = await repo.latest(conn, "acme", "idem_k1")
        assert latest is not None and latest.tool_execution_id == second.tool_execution_id


async def test_a_second_success_is_translated_never_raised(container: Container, clock: FixedClock) -> None:
    repo, engines, now = ToolExecutionRepository(), container.engines, clock.now()
    a, b = new("idem_k2", clock=clock), new("idem_k2", clock=clock)
    async with tenant_session(engines, "acme") as conn:
        await repo.insert_running(
            conn, a, stale_before=now - timedelta(hours=1), stale_status="unknown", now=now
        )
        await repo.finish(
            conn, "acme", a.tool_execution_id, status="unknown", error=None, duration_ms=1, finished_at=now
        )
        await repo.insert_running(
            conn, b, stale_before=now - timedelta(hours=1), stale_status="unknown", now=now
        )
    async with tenant_session(engines, "acme") as conn:
        assert (
            await repo.finish_success(
                conn, "acme", a.tool_execution_id, result_ref="out_a", duration_ms=5, finished_at=now
            )
            == "succeeded"
        )
    async with tenant_session(engines, "acme") as conn:
        # b's success meets `tool_executions_succeeded_once`; the transaction survives it.
        assert (
            await repo.finish_success(
                conn, "acme", b.tool_execution_id, result_ref="out_b", duration_ms=5, finished_at=now
            )
            == "replayed"
        )
        assert (await repo.get(conn, "acme", b.tool_execution_id)).resolution == "replayed"  # type: ignore[union-attr]
        assert (
            await repo.finish_success(
                conn, "acme", b.tool_execution_id, result_ref=None, duration_ms=1, finished_at=now
            )
            == "gone"
        )
        assert (
            await repo.finish(
                conn, "acme", b.tool_execution_id, status="failed", error=None, duration_ms=1, finished_at=now
            )
            is False
        )
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select status, resolution, result_ref from runtime.tool_executions"
            " where idempotency_key = 'idem_k2' order by attempt"
        )
        assert await cursor.fetchall() == [("succeeded", None, "out_a"), ("timeout", "replayed", None)]


async def test_settling_unknown_rows(container: Container, clock: FixedClock) -> None:
    repo, engines, now = ToolExecutionRepository(), container.engines, clock.now()
    rows = [new("idem_k3", clock=clock) for _ in range(3)]
    async with tenant_session(engines, "acme") as conn:
        for row in rows:
            await repo.insert_running(
                conn, row, stale_before=now - timedelta(hours=1), stale_status="unknown", now=now
            )
            await repo.finish(
                conn,
                "acme",
                row.tool_execution_id,
                status="unknown",
                error=None,
                duration_ms=1,
                finished_at=now,
            )
        settled = await repo.settle_unknown(
            conn, "acme", "idem_k3", answered_by=rows[2].tool_execution_id, now=now
        )
    assert sorted(settled) == sorted(r.tool_execution_id for r in rows[:2])


async def test_concurrent_inserts_of_one_key_number_their_attempts(
    container: Container, clock: FixedClock
) -> None:
    repo, engines, now = ToolExecutionRepository(), container.engines, clock.now()

    async def refusal() -> int:
        async with tenant_session(engines, "acme") as conn:
            return await repo.insert_terminal(
                conn,
                new("idem_k4", clock=clock),
                status="denied",
                error=None,
                result_ref=None,
                finished_at=now,
            )

    attempts = await asyncio.gather(*(refusal() for _ in range(4)), return_exceptions=True)
    numbered = sorted(a for a in attempts if isinstance(a, int))
    assert numbered == list(range(1, len(numbered) + 1)) and len(numbered) >= 1
