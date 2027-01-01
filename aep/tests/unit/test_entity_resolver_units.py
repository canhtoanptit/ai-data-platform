"""`CapabilityEntityResolver` over a scripted invoker (WP-3.3): what it asks; no failure is raised."""

import pytest

from aep.common.approvals import ApprovalSpec
from aep.common.capabilities import PreflightFailed, PreflightNeedsApproval
from aep.common.errors import PlatformError
from aep.common.hashing import sha256_hex
from aep.common.ports import Ambiguous, NotFound, Resolved
from aep.common.text import fold
from aep.common.types import JsonValue
from aep.orchestration.entity_resolver import CapabilityEntityResolver, json_pointer
from tests.support.callers import LOOKUP_SPEC, ScriptedCaller
from tests.support.context import make_ctx

pytestmark = pytest.mark.unit

ROWS = {"items": [{"id": "1", "name": "Acme"}, {"id": "2", "name": "Acme Holdings"}]}


@pytest.mark.parametrize(
    "caller",
    [
        ScriptedCaller(error="tool.upstream_error"),
        ScriptedCaller(error="tool.timeout"),
        ScriptedCaller(error="tool.output_invalid"),
        ScriptedCaller(error="budget.exhausted"),
        ScriptedCaller(preflight=PreflightFailed(error=PlatformError("policy.unavailable").to_error_info())),
        ScriptedCaller(output={"items": "not a list"}),
        ScriptedCaller(output={"items": [1, 2]}),
        ScriptedCaller(output={"other": []}),
    ],
    ids=["upstream", "timeout", "malformed", "budget", "preflight_failed", "not_a_list", "rows", "no_array"],
)
async def test_every_failure_is_not_found_and_never_raised(caller: ScriptedCaller) -> None:
    assert await CapabilityEntityResolver(caller).resolve(LOOKUP_SPEC, "x", make_ctx()) == NotFound(
        failed=True
    )


async def test_an_approval_a_lookup_would_need_is_not_found_and_nothing_is_run() -> None:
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
    assert await CapabilityEntityResolver(caller).resolve(LOOKUP_SPEC, "x", make_ctx()) == NotFound(
        failed=True
    )
    assert caller.invoked == []


async def test_the_rows_are_matched_as_05_4_5_says() -> None:
    resolver = CapabilityEntityResolver(ScriptedCaller(output=ROWS))
    assert await resolver.resolve(LOOKUP_SPEC, "acme", make_ctx()) == Resolved(value="1", label="Acme")
    two = CapabilityEntityResolver(ScriptedCaller(output=ROWS))
    assert isinstance(await two.resolve(LOOKUP_SPEC, "ac", make_ctx()), Ambiguous)
    assert await CapabilityEntityResolver(ScriptedCaller(output={"items": []})).resolve(
        LOOKUP_SPEC, "ac", make_ctx()
    ) == NotFound(failed=False)


async def test_the_call_names_the_lookup_and_a_repeat_the_same_task() -> None:
    caller = ScriptedCaller(output=ROWS)
    ctx = make_ctx()
    resolver = CapabilityEntityResolver(caller)
    await resolver.resolve(LOOKUP_SPEC, "Acme  Corp", ctx)
    await resolver.resolve(LOOKUP_SPEC, "acme corp", ctx)  # the same words folded
    await resolver.resolve(LOOKUP_SPEC, "Other", ctx)
    first, again, other = caller.calls
    digest = sha256_hex(fold("Acme  Corp").encode())[:12]
    assert first.task_id == again.task_id == f"lookup:t.thing:{digest}" and other.task_id != first.task_id
    assert (first.scope_id, first.capability_id) == (ctx.request_id, "t.search")
    assert first.arguments == {"q": "Acme  Corp"} and first.message is None


async def test_the_mention_is_cut_to_80_characters() -> None:
    caller = ScriptedCaller(output=ROWS)
    await CapabilityEntityResolver(caller).resolve(LOOKUP_SPEC, "a" * 120, make_ctx())
    assert caller.calls[0].arguments == {"q": "a" * 80}


def test_json_pointer() -> None:
    document: dict[str, JsonValue] = {"a": {"b/c": [10, {"d~e": 1}]}}
    assert json_pointer(document, "") == document
    assert json_pointer(document, "/a/b~1c/1/d~0e") == 1
    assert json_pointer(document, "/a/b~1c/0") == 10
    for bad in ("a", "/x", "/a/b~1c/2", "/a/b~1c/-1", "/a/b~1c/x"):
        with pytest.raises(LookupError):
            json_pointer(document, bad)
