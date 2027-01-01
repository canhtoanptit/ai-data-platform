"""A repeated denial is folded (02 §12.5): the first of a key stored and audited in the request, repeats
within 60 seconds written nowhere in the request and closed by one event; an allow never folded. On the
injected clock, with no real sleep."""

from typing import Any

import pytest

from aep.common.settings import Settings
from aep.observability import counters
from aep.policies.denials import FOLDING_ACTOR, DenialFolder
from aep.policies.resources import owned_resource
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import GrantedPermissions, MemoryDecisionEventSink, static_policy

pytestmark = pytest.mark.unit


def world(
    settings: Settings, *, max_live_keys: int = 1000
) -> tuple[Any, Any, MemoryDecisionEventSink, Any, FixedClock]:
    clock = FixedClock()
    sink = MemoryDecisionEventSink()
    folder = DenialFolder(sink, clock, max_live_keys=max_live_keys)
    policy, _, recorder = static_policy(settings, clock, GrantedPermissions(), folder=folder)
    return policy, recorder, sink, folder, clock


def theirs(request_id: str = "req_1") -> Any:
    return owned_resource("request", request_id, "acme", "u-someone-else")


async def test_a_repeated_denial_is_folded(settings: Settings) -> None:
    policy, recorder, sink, folder, clock = world(settings)
    ctx = make_ctx("alice")
    repeats_before = counters.value("aep_policy_denied_repeats_total", action="request.read")
    decided_before = counters.value(
        "aep_policy_decisions_total", action="request.read", allow="false", reason="owner.mismatch"
    )
    answers = [await policy.authorize("request.read", theirs(), ctx) for _ in range(60)]
    # One row and one event at once, in the request; every answer carries the first decision's id.
    assert len(recorder.records) == 1 and len(recorder.events) == 1
    first = recorder.records[0].decision_id
    assert {a.decision_id for a in answers} == {first} and all(not a.allow for a in answers)
    assert counters.value("aep_policy_denied_repeats_total", action="request.read") == repeats_before + 59
    decided = counters.value(
        "aep_policy_decisions_total", action="request.read", allow="false", reason="owner.mismatch"
    )
    assert decided == decided_before + 60
    # Nothing more until the window closes; then one event, the first's id and the 59 repeats.
    folder.flush_due()
    await folder.drain()
    assert sink.events == []
    clock.advance(seconds=60)
    folder.flush_due()
    await folder.drain()
    [closing] = sink.events
    assert closing.event_type == "policy.evaluated" and closing.outcome == "denied"
    assert closing.details["decision_id"] == first and closing.details["repeats"] == 59
    assert closing.policy_decision_id == first and closing.tenant_id == "acme"
    assert closing.subject_id == ctx.principal.subject_id
    # The key is free again: the next denial is stored.
    await policy.authorize("request.read", theirs(), ctx)
    assert len(recorder.records) == 2


async def test_a_different_resource_or_reason_is_its_own_key(settings: Settings) -> None:
    policy, recorder, _, _, _ = world(settings)
    ctx = make_ctx("alice")
    await policy.authorize("request.read", theirs("req_1"), ctx)
    await policy.authorize("request.read", theirs("req_2"), ctx)  # another resource
    await policy.authorize("conversation.read", owned_resource("conversation", "req_1", "acme", "x"), ctx)
    await policy.authorize("request.read", owned_resource("request", "req_1", "globex", "x"), ctx)  # reasons
    await policy.authorize("request.read", theirs("req_1"), make_ctx("bob"))  # another subject
    assert len(recorder.records) == 5
    await policy.authorize("request.read", theirs("req_1"), ctx)  # a repeat of the first
    assert len(recorder.records) == 5


async def test_an_allow_is_never_folded(settings: Settings) -> None:
    policy, recorder, _, folder, _ = world(settings)
    ctx = make_ctx("alice")
    mine = owned_resource("request", "req_1", "acme", ctx.principal.subject_id)
    for _ in range(5):
        assert (await policy.authorize("request.read", mine, ctx)).allow
    assert len(recorder.records) == 5 and len({r.decision_id for r in recorder.records}) == 5
    assert folder.open_keys == 0


async def test_folded_denials_are_written_at_shutdown(settings: Settings) -> None:
    policy, _, sink, folder, _ = world(settings)
    ctx = make_ctx("alice")
    for _ in range(3):
        await policy.authorize("request.read", theirs(), ctx)
    await policy.authorize("request.read", theirs("req_9"), ctx)  # a key with no repeat: nothing to close
    await folder.close()
    [closing] = sink.events
    assert closing.details["repeats"] == 2 and folder.open_keys == 0


async def test_beyond_the_key_limit_denials_fold_by_tenant_action_and_reasons(settings: Settings) -> None:
    policy, recorder, sink, folder, _ = world(settings, max_live_keys=3)
    ctx = make_ctx("alice")
    for n in range(3):
        await policy.authorize("request.read", theirs(f"req_{n}"), ctx)
    assert len(recorder.records) == 3 and folder.open_keys == 3
    # The fourth key would be one too many: it folds into (acme, request.read, owner.mismatch), which is not
    # open yet — so it is stored, and opens it; every later one of that tenant, action and reasons folds in.
    await policy.authorize("request.read", theirs("req_3"), ctx)
    assert len(recorder.records) == 4
    for n in range(4, 20):
        await policy.authorize("request.read", theirs(f"req_{n}"), make_ctx("bob" if n % 2 else "alice"))
    assert len(recorder.records) == 4 and folder.open_keys == 4
    await folder.close()
    [closing] = sink.events
    assert closing.details["repeats"] == 16 and closing.details["reasons"] == ["owner.mismatch"]
    assert closing.subject_id is None and closing.actor == [FOLDING_ACTOR] and closing.target == {}


async def test_a_failed_closing_event_is_counted(settings: Settings) -> None:
    class Failing(MemoryDecisionEventSink):
        async def write(self, event: Any) -> None:
            raise OSError("the trail is down")

    clock = FixedClock()
    folder = DenialFolder(Failing(), clock)
    policy, _, _ = static_policy(settings, clock, GrantedPermissions(), folder=folder)
    ctx = make_ctx("alice")
    before = counters.value("aep_policy_denied_audit_failed_total")
    for _ in range(2):
        await policy.authorize("request.read", theirs(), ctx)
    await folder.close()
    assert counters.value("aep_policy_denied_audit_failed_total") == before + 1
