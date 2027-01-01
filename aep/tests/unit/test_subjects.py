"""`SubjectRegistry.seen` without a database: when it writes, and that it never raises (02 §21.4)."""

import pytest
from structlog.testing import capture_logs

from aep.auth import subjects as module
from aep.auth.subjects import SubjectRegistry
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.fakes import FakeSubjectWriter
from tests.support.tokens import organization_entry

pytestmark = pytest.mark.unit


def _registry() -> tuple[SubjectRegistry, FakeSubjectWriter, FixedClock]:
    clock = FixedClock()
    writer = FakeSubjectWriter()
    return SubjectRegistry(writer, clock, interval_seconds=600), writer, clock


async def test_writes_on_change_and_once_per_interval() -> None:
    registry, writer, clock = _registry()
    alice = make_ctx("alice").principal
    await registry.seen(alice)
    await registry.seen(alice)
    assert len(writer.writes) == 1
    fewer = make_ctx("alice", organization={"acme": organization_entry("acme", ["employee"])}).principal
    await registry.seen(fewer)
    assert len(writer.writes) == 2  # roles changed: at once
    clock.advance(seconds=599)
    await registry.seen(fewer)
    assert len(writer.writes) == 2
    clock.advance(seconds=1)
    await registry.seen(fewer)
    assert len(writer.writes) == 3
    assert writer.writes[-1][1] == clock.now()


async def test_each_tenant_is_its_own_record() -> None:
    registry, writer, _ = _registry()
    await registry.seen(make_ctx("heidi", org="acme").principal)
    await registry.seen(make_ctx("heidi", org="globex").principal)
    await registry.seen(make_ctx("heidi", org="acme").principal)
    assert [p.tenant_id for p, _ in writer.writes] == ["acme", "globex"]


async def test_never_raises() -> None:
    registry, writer, _ = _registry()
    writer.failing = True
    with capture_logs() as logs:
        await registry.seen(make_ctx("alice").principal)
    assert [log["event"] for log in logs] == ["auth.subject_seen_failed"]
    writer.failing = False
    await registry.seen(make_ctx("alice").principal)
    assert len(writer.writes) == 1  # a failed write is retried at the next sighting


async def test_the_map_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "MAX_REMEMBERED_SUBJECTS", 1)
    registry, writer, _ = _registry()
    alice, bob = make_ctx("alice").principal, make_ctx("bob").principal
    for principal in (alice, bob, alice):
        await registry.seen(principal)
    assert len(writer.writes) == 3
