"""`CapabilityEntityResolver` (02 §8.6, 05 §4.5, WP-3.3): a `lookup` entity is resolved by calling the entity
type's capability through the invoker — as the caller, through policy and the tool gateway — against the
composition root on `aep_test`."""

from typing import Any

import pytest

from aep.common.budget import BudgetTracker, budget_scope
from aep.common.capabilities import (
    PreflightFailed,
    PreflightNeedsApproval,
)
from aep.common.entities import LookupEntitySpec
from aep.common.errors import PlatformError
from aep.common.hashing import sha256_hex
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import Ambiguous, NotFound, Resolved
from aep.common.text import fold
from aep.common.types import ExecutionBudget, RequestContext
from aep.orchestration.entity_resolver import CapabilityEntityResolver
from tests.integration.test_requests_api import count, rows
from tests.support.callers import LOOKUP_SPEC, ScriptedCaller
from tests.support.context import make_ctx
from tests.support.stack import Stack
from tests.support.tokens import organization_entry

pytestmark = pytest.mark.integration


def fresh(stack: Stack, user: str = "alice", **kw: Any) -> RequestContext:
    """A caller's context with a request of its own (`make_ctx` numbers its requests from the start each time,
    and an action's key is the request's: two contexts made alike would be one request)."""
    return make_ctx(user, factory=stack.tokens, **kw).model_copy(
        update={"request_id": new_id(IdPrefix.REQUEST)}
    )


async def person_spec(stack: Stack) -> LookupEntitySpec:
    snapshot = await stack.container.registry.cache.current()
    [person] = [t for t in snapshot.entity_types_for("acme") if t.entity_type_id == "testing.person"]
    assert person.lookup is not None
    return person.lookup


def resolver_of(stack: Stack) -> CapabilityEntityResolver:
    return CapabilityEntityResolver(stack.container.invoker)


async def resolve(
    stack: Stack, raw: str, ctx: RequestContext | None = None, budget: BudgetTracker | None = None
) -> Resolved | Ambiguous | NotFound:
    context = ctx or fresh(stack)
    async with budget_scope(budget or context.budget):
        return await resolver_of(stack).resolve(await person_spec(stack), raw, context)


async def test_resolves_through_invoker_as_caller(stack: Stack) -> None:
    ctx = fresh(stack)
    found = await resolve(stack, "Bob Stone", ctx)
    assert found == Resolved(value="p-3", label="Bob Stone")
    [run] = await rows("select tool_id, status, capability_id, request_id from runtime.tool_executions")
    assert (run["tool_id"], run["status"], run["capability_id"], run["request_id"]) == (
        "testing.search",
        "succeeded",
        "testing.search.run",
        ctx.request_id,
    )
    [event] = await rows("select subject_id from audit.audit_events where event_type = 'tool.executed'")
    assert event["subject_id"] == ctx.principal.subject_id  # the caller, never a service identity
    decisions = await rows("select action, subject_id, allow from runtime.policy_decisions order by action")
    assert [(d["action"], d["subject_id"], d["allow"]) for d in decisions] == [
        ("capability.invoke", ctx.principal.subject_id, True),
        ("tool.execute", ctx.principal.subject_id, True),
    ]


async def test_several_matches_are_ambiguous(stack: Stack) -> None:
    found = await resolve(stack, "Ann")
    assert isinstance(found, Ambiguous)
    assert [(o.value, o.label) for o in found.options] == [("p-1", "Ann Lee"), ("p-2", "Ann Marie")]


async def test_an_exact_label_wins_among_several_rows(stack: Stack) -> None:
    assert await resolve(stack, "ann lee") == Resolved(value="p-1", label="Ann Lee")


async def test_nobody_by_that_name_is_not_found_and_not_failed(stack: Stack) -> None:
    assert await resolve(stack, "Zaphod") == NotFound(failed=False)


async def test_caller_without_permission_gets_not_found(stack: Stack) -> None:
    """S28: a caller who may not use the search learns only that nothing was found; the denial is stored."""
    auditor = make_ctx(
        "alice", factory=stack.tokens, organization={"acme": organization_entry("acme", ["auditor"])}
    )
    assert await resolve(stack, "Bob Stone", auditor) == NotFound(failed=True)
    assert stack.spy.entries == [] and await count("runtime.tool_executions") == 0
    [decision] = await rows("select action, allow, resource_id from runtime.policy_decisions")
    assert (decision["action"], decision["allow"], decision["resource_id"]) == (
        "capability.invoke",
        False,
        "testing.search.run",
    )


async def test_restricted_row_invisible_to_caller(stack: Stack) -> None:
    """S28: the record exists and the caller may not see it — the same answer as for one that does not exist;
    a caller who may (`erin`, `hr_staff`) finds it."""
    assert await resolve(stack, "Hidden Harriet") == NotFound()
    seen = await resolve(stack, "Hidden Harriet", fresh(stack, "erin"))
    assert seen == Resolved(value="p-5", label="Hidden Harriet")
    assert await resolve(stack, "Zaphod") == await resolve(stack, "Hidden Harriet")  # indistinguishable


async def test_an_output_without_the_array_is_not_found(stack: Stack) -> None:
    spec = (await person_spec(stack)).model_copy(
        update={"capability": "testing.echo.run", "query_argument": "text", "results_path": "/items"}
    )
    ctx = fresh(stack)
    async with budget_scope(ctx.budget):
        outcome = await resolver_of(stack).resolve(spec, "anything", ctx)
    assert outcome == NotFound(failed=True)
    assert stack.spy.called("testing.echo") == 1  # it ran; what it said was not rows


@pytest.mark.parametrize(
    "caller",
    [
        ScriptedCaller(error="tool.upstream_error"),
        ScriptedCaller(error="tool.timeout"),
        ScriptedCaller(error="tool.output_invalid"),
        ScriptedCaller(preflight=PreflightFailed(error=PlatformError("policy.unavailable").to_error_info())),
        ScriptedCaller(output={"items": "not a list"}),
        ScriptedCaller(output={"items": [1, 2]}),
        ScriptedCaller(output={"other": []}),
    ],
    ids=[
        "upstream",
        "timeout",
        "malformed",
        "preflight_failed",
        "not_a_list",
        "rows_not_objects",
        "no_array",
    ],
)
async def test_tool_error_and_malformed_output_are_not_found(caller: ScriptedCaller) -> None:
    outcome = await CapabilityEntityResolver(caller).resolve(LOOKUP_SPEC, "x", make_ctx("alice"))
    assert outcome == NotFound(failed=True)  # never raised, never described


async def test_an_approval_a_lookup_would_need_is_not_found_and_nothing_is_run() -> None:
    from aep.common.approvals import ApprovalSpec

    spec = ApprovalSpec(
        capability_id="t.search",
        capability_version="1.0.0",
        arguments={},
        payload_hash="h",
        approver_principals=["role:approver"],
        min_approvals=1,
        expires_in_seconds=60,
        confirmation_required=False,
        policy_rule="r",
    )
    caller = ScriptedCaller(preflight=PreflightNeedsApproval(spec=spec), output={"items": []})
    assert await CapabilityEntityResolver(caller).resolve(LOOKUP_SPEC, "x", make_ctx("alice")) == NotFound(
        failed=True
    )


async def test_the_call_names_the_lookup_and_a_repeat_the_same_task() -> None:
    caller = ScriptedCaller(output={"items": [{"id": "1", "name": "A"}]})
    ctx = make_ctx("alice")
    resolver = CapabilityEntityResolver(caller)
    await resolver.resolve(LOOKUP_SPEC, "Acme  Corp", ctx)
    await resolver.resolve(LOOKUP_SPEC, "acme corp", ctx)  # the same words folded
    await resolver.resolve(LOOKUP_SPEC, "Other", ctx)
    first, again, other = caller.calls
    digest = sha256_hex(fold("Acme  Corp").encode())[:12]
    assert first.task_id == again.task_id == f"lookup:t.thing:{digest}" and other.task_id != first.task_id
    assert (first.scope_id, first.capability_id, first.arguments) == (
        ctx.request_id,
        "t.search",
        {"q": "Acme  Corp"},
    )
    assert first.message is None  # a lookup is asked with the mention, not the request's text


async def test_mention_truncated_to_80_characters(stack: Stack) -> None:
    await resolve(stack, "a" * 120)
    [entry] = stack.spy.entries
    assert entry.arguments == {"q": "a" * 80}


async def test_lookup_counts_against_tool_call_budget(stack: Stack) -> None:
    ctx = fresh(stack)
    tracker = BudgetTracker(ctx.budget)
    await resolve(stack, "Bob Stone", ctx, tracker)
    assert tracker.tool_calls == 1
    # A request whose tool-call budget is spent gets no lookup: the answer is "nothing found", the tool is
    # not entered, and the refusal is a row like any other.
    spent = BudgetTracker(ExecutionBudget(max_tool_calls=0))
    stack.spy.reset()
    assert await resolve(stack, "Carla Reyes", fresh(stack), spent) == NotFound(failed=True)
    assert stack.spy.entries == []


async def test_a_repeated_identical_lookup_is_answered_from_the_first(stack: Stack) -> None:
    ctx = fresh(stack)
    assert await resolve(stack, "Bob Stone", ctx) == await resolve(stack, "Bob Stone", ctx)
    assert stack.spy.called("testing.search") == 1  # the second is a duplicate of the first action
    assert [
        r["status"] for r in await rows("select status from runtime.tool_executions order by started_at")
    ] == [
        "succeeded",
        "deduplicated",
    ]
