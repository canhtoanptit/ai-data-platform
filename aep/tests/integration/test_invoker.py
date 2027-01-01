"""The capability invoker (05 §7, WP-3.3) over the composition root on `aep_test`: preflight's five steps, and
`invoke` through the tool gateway, against OPA and Valkey database 15. The tools are the testing pack's behind
a `ToolSpy`, so "the tool was not entered" is asserted."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from aep.common.budget import budget_scope
from aep.common.capabilities import (
    CapabilityCall,
    CapabilityResult,
    InputBinding,
    PreflightFailed,
    PreflightNeedsApproval,
    PreflightPassed,
)
from aep.common.errors import PlatformError
from aep.common.hashing import approval_payload_hash
from aep.common.ids import IdPrefix, new_id
from aep.common.types import ApprovalSettings, RequestContext, TenantSettings
from aep.models.fake import FakeModelGateway
from aep.orchestration.invoker import CapabilityInvoker, Executed
from aep.registry.installer import build_registry
from aep.registry.lifecycle import ActivationContext, TransitionActor
from aep.registry.views import CapabilityView
from aep.storage.repositories.outputs import OutputStore
from aep.storage.session import tenant_session
from aep.tools.idempotency import derive_idempotency_key
from tests.integration.test_requests_api import count, rows
from tests.support.context import make_ctx
from tests.support.registry import bump_versions, make_enable_pack
from tests.support.stack import FIXTURES, Stack
from tests.support.tokens import organization_entry

pytestmark = pytest.mark.integration


def call(capability: str, arguments: dict[str, Any] | None = None, **kw: Any) -> CapabilityCall:
    return CapabilityCall(
        capability_id=capability,
        arguments=arguments or {},
        scope_id=kw.pop("scope_id", make_ctx().request_id),
        task_id=kw.pop("task_id", "direct"),
        **kw,
    )


def ctx_of(stack: Stack, user: str = "alice", **kw: Any) -> RequestContext:
    return make_ctx(user, factory=stack.tokens, **kw)


async def preflight(stack: Stack, c: CapabilityCall, ctx: RequestContext | None = None) -> Any:
    return await stack.container.invoker.preflight(c, ctx or ctx_of(stack))


async def invoke(stack: Stack, c: CapabilityCall, ctx: RequestContext | None = None) -> CapabilityResult:
    context = ctx or ctx_of(stack)
    passed = await stack.container.invoker.preflight(c, context)
    assert isinstance(passed, PreflightPassed), passed
    async with budget_scope(context.budget):
        return await stack.container.invoker.invoke(
            c, context, idempotency_key=passed.idempotency_key, defaults_at=passed.defaults_at
        )


async def policy_inputs(action: str) -> list[dict[str, Any]]:
    found = await rows(
        "select input from runtime.policy_decisions where action = %s order by created_at", action
    )
    return [r["input"] for r in found]


# ----------------------------------------------------------------------------- step 1: the version


async def test_preflight_resolves_active_version(stack: Stack) -> None:
    result = await preflight(stack, call("testing.echo.run", {"text": "hi"}))
    assert isinstance(result, PreflightPassed)
    assert (result.capability_id, result.capability_version) == ("testing.echo.run", "1.0.0")
    assert result.arguments == {"text": "hi"}
    assert result.idempotency_key == derive_idempotency_key(
        tenant_id="acme",
        scope_id=make_ctx().request_id,
        task_id="direct",
        capability_id="testing.echo.run",
        capability_version="1.0.0",
        arguments={"text": "hi"},
    )
    assert stack.spy.entries == []  # preflight runs nothing


async def test_the_key_names_the_action(stack: Stack) -> None:
    one = await preflight(stack, call("testing.echo.run", {"text": "a"}))
    same = await preflight(stack, call("testing.echo.run", {"text": "a"}))
    other = await preflight(stack, call("testing.echo.run", {"text": "b"}))
    assert one.idempotency_key == same.idempotency_key != other.idempotency_key


async def test_pinned_deprecated_version_still_resolves(stack: Stack, tmp_path: Path) -> None:
    container = stack.container
    second = tmp_path / "testing_pack"
    shutil.copytree(FIXTURES / "testing_pack", second, ignore=shutil.ignore_patterns("__pycache__"))
    bump_versions(second, "1.5.0")  # above the fixture's own 1.4.0
    for source in second.rglob("*.py"):  # `@tool(version=...)` must say what the manifest says (rule C1)
        source.write_text(source.read_text().replace('version="1.0.0"', 'version="1.5.0"'))
    await container.registry.installer.autoload(tmp_path, ["testing_pack"])
    await container.registry.cache.refresh()
    snapshot = await container.registry.cache.current()
    assert snapshot.capability("testing.echo.run") is not None
    assert snapshot.capability("testing.echo.run").version == "1.5.0"  # type: ignore[union-attr]
    assert snapshot.capability("testing.echo.run", "1.0.0").status == "deprecated"  # type: ignore[union-attr]
    pinned = await preflight(stack, call("testing.echo.run", {"text": "hi"}, capability_version="1.0.0"))
    assert isinstance(pinned, PreflightPassed) and pinned.capability_version == "1.0.0"
    newest = await preflight(stack, call("testing.echo.run", {"text": "hi"}))
    assert isinstance(newest, PreflightPassed) and newest.capability_version == "1.5.0"


class AllMet:
    async def unmet(self, context: ActivationContext) -> list[str]:
        return []


async def suspend_testing_pack(stack: Stack) -> None:
    container = stack.container
    people = build_registry(
        container.engines, container.settings, container.clock, container.audit, checks=AllMet()
    )
    snapshot = await container.registry.cache.current()
    release_id = snapshot.capability("testing.echo.run").release_id  # type: ignore[union-attr]
    actor = TransitionActor("sub-operator", "acme", frozenset({"platform.killswitch"}))
    await people.lifecycle.transition(release_id, "suspended", actor, "stop the testing tools")
    await container.registry.cache.refresh()


async def test_revoked_version(stack: Stack) -> None:
    await suspend_testing_pack(stack)
    pinned = await preflight(stack, call("testing.echo.run", {"text": "hi"}, capability_version="1.0.0"))
    assert isinstance(pinned, PreflightFailed) and pinned.error.code == "capability.revoked"
    unpinned = await preflight(stack, call("testing.echo.run", {"text": "hi"}))
    assert isinstance(unpinned, PreflightFailed) and unpinned.error.code == "capability.revoked"
    assert stack.spy.entries == []


async def test_an_unknown_capability_is_not_found(stack: Stack) -> None:
    result = await preflight(stack, call("nothing.here"))
    assert isinstance(result, PreflightFailed) and result.error.code == "capability.not_found"


# -------------------------------------------------------------------- step 3: the arguments fit


async def test_arguments_invalid(stack: Stack) -> None:
    for arguments in ({"text": 5}, {"text": "x", "unexpected": 1}, {}):
        result = await preflight(stack, call("testing.echo.run", arguments))
        assert isinstance(result, PreflightFailed) and result.error.code == "tool.input_invalid"
        assert "violations" in result.error.details
    # Policy was not asked: nothing invalid is put to it, and nothing is stored about a call that cannot run.
    assert await count("runtime.policy_decisions") == 0
    assert stack.spy.entries == []


# --------------------------------------------------------------------- steps 4 and 5: the decision


async def test_policy_denied_at_invoker(stack: Stack) -> None:
    """S06 at the invoker: a caller without the permission is `policy.denied`, with a stored decision."""
    auditor = ctx_of(stack, organization={"acme": organization_entry("acme", ["auditor"])})
    result = await preflight(stack, call("testing.echo.run", {"text": "hi"}), auditor)
    assert isinstance(result, PreflightFailed) and result.error.code == "policy.denied"
    assert stack.spy.entries == [] and await count("runtime.tool_executions") == 0
    [decision] = await rows("select action, allow, resource_id from runtime.policy_decisions")
    assert (decision["action"], decision["allow"], decision["resource_id"]) == (
        "capability.invoke",
        False,
        "testing.echo.run",
    )
    assert result.error.details["decision_id"]


async def test_needs_approval_returns_spec_with_hash(stack: Stack) -> None:
    settings = TenantSettings(approvals=ApprovalSettings(r2_requires_approval=True))
    ctx = ctx_of(stack, tenant_settings=settings)
    result = await preflight(stack, call("testing.write.run", {"text": "x"}), ctx)
    assert isinstance(result, PreflightNeedsApproval)
    spec = result.spec
    assert spec.arguments == {"text": "x", "explode": False} or spec.arguments == {"text": "x"}
    assert spec.payload_hash == approval_payload_hash(
        tenant_id="acme",
        capability_id="testing.write.run",
        capability_version="1.0.0",
        arguments=spec.arguments,
        requested_by=ctx.principal.subject_id,
    )
    assert (spec.capability_id, spec.capability_version) == ("testing.write.run", "1.0.0")
    assert spec.min_approvals >= 1 and spec.approver_principals and spec.expires_in_seconds > 0
    assert stack.spy.entries == []
    # Another argument, another hash: an approval is for these values and no others.
    other = await preflight(stack, call("testing.write.run", {"text": "y"}), ctx)
    assert isinstance(other, PreflightNeedsApproval) and other.spec.payload_hash != spec.payload_hash


async def test_a_text_origin_write_asks_for_the_requesters_confirmation(stack: Stack) -> None:
    result = await preflight(
        stack, call("testing.write.run", {"text": "from a sentence"}), ctx_of(stack, origin="text")
    )
    assert isinstance(result, PreflightNeedsApproval) and result.spec.confirmation_required is True


# ------------------------------------------------------------------------- step 2: the arguments


async def put_output(
    stack: Stack, ctx: RequestContext, *, task_id: str, content: dict[str, Any], **kw: Any
) -> str:
    store = OutputStore(stack.container.engines, stack.container.settings.object_store_url)
    ref = new_id(IdPrefix.OUTPUT)
    async with tenant_session(stack.container.engines, ctx.tenant_id) as conn:
        await store.put(
            conn,
            output_ref=ref,
            tenant_id=ctx.tenant_id,
            content=content,
            classification="internal",
            tainted=kw.pop("tainted", False),
            expires_at=stack.clock.now().replace(year=2099),
            request_id=ctx.request_id,
            task_id=task_id,
            **kw,
        )
    return ref


async def test_bound_output_is_resolved_and_taint_carried(stack: Stack) -> None:
    ctx = ctx_of(stack)
    await put_output(stack, ctx, task_id="t1", content={"text": "from before"}, tainted=True)
    c = call("testing.echo.run", input_bindings={"text": InputBinding(task_id="t1", path="$.text")})
    result = await preflight(stack, c, ctx)
    assert isinstance(result, PreflightPassed)
    assert result.arguments == {"text": "from before"} and result.tainted is True
    # The taint reached policy: the decision's input says the run read something an outsider could write.
    [seen] = await policy_inputs("capability.invoke")
    assert seen["context"]["taint"]["untrusted_content"] is True


async def test_an_untainted_bound_output_leaves_the_context_clean(stack: Stack) -> None:
    ctx = ctx_of(stack)
    await put_output(stack, ctx, task_id="t1", content={"text": "clean"})
    result = await preflight(
        stack,
        call("testing.echo.run", input_bindings={"text": InputBinding(task_id="t1", path="$.text")}),
        ctx,
    )
    assert isinstance(result, PreflightPassed) and result.tainted is False


async def test_a_binding_to_nothing_is_an_invalid_input(stack: Stack) -> None:
    ctx = ctx_of(stack)
    await put_output(stack, ctx, task_id="t1", content={"other": "x"})
    for binding in (InputBinding(task_id="t1", path="$.text"), InputBinding(task_id="nobody", path="$")):
        result = await preflight(stack, call("testing.echo.run", input_bindings={"text": binding}), ctx)
        assert isinstance(result, PreflightFailed) and result.error.code == "tool.input_invalid"
    both = await preflight(
        stack,
        call("testing.echo.run", {"text": "x"}, input_bindings={"text": InputBinding(task_id="t1")}),
        ctx,
    )
    assert isinstance(both, PreflightFailed) and both.error.details["reason"] == "binding_and_literal"


async def test_ctx_message_fills_the_question_default(stack: Stack) -> None:
    result = await invoke(stack, call("testing.question.run", message="what is our policy?"))
    assert result.output == {"echo": "what is our policy?"}
    # The user's own text reached the tool — not any reworded goal.
    assert [e.arguments for e in stack.spy.entries] == [{"question": "what is our policy?"}]


async def test_no_message_no_default(stack: Stack) -> None:
    """A request without text has no `$ctx.message`: the default is not applied and a required question that
    is not among the arguments fails validation as any missing argument does."""
    result = await preflight(stack, call("testing.question.run", message=None))
    assert isinstance(result, PreflightFailed) and result.error.code == "tool.input_invalid"
    given = await preflight(stack, call("testing.question.run", {"question": "mine"}, message="theirs"))
    assert isinstance(given, PreflightPassed) and given.arguments == {"question": "mine"}  # a literal wins


# --------------------------------------------------------------------------- step 4 of invoke


async def test_result_validated_against_capability_schema(stack: Stack) -> None:
    fits = await invoke(stack, call("testing.echo.short", {"text": "hi"}))
    assert fits.output == {"text": "hi"}
    # The tool's own schema accepts this; the capability's, stricter, does not — and the answer is not said.
    with pytest.raises(PlatformError) as raised:
        await invoke(stack, call("testing.echo.short", {"text": "far too long"}))
    assert raised.value.code == "tool.output_invalid"
    assert "far too long" not in repr(raised.value.details) + raised.value.message


async def test_actor_chain_has_platform_and_tool(stack: Stack) -> None:
    await invoke(stack, call("testing.echo.run", {"text": "hi"}))
    [at_invoker] = await policy_inputs("capability.invoke")
    [at_gateway] = await policy_inputs("tool.execute")
    assert [a["type"] for a in at_invoker["actor_chain"]] == ["user", "platform"]
    assert [a["type"] for a in at_gateway["actor_chain"]] == ["user", "platform", "tool"]
    assert at_gateway["actor_chain"][-1]["id"] == "testing.echo"


async def test_the_result_carries_the_outputs_ref_and_usage(stack: Stack) -> None:
    result = await invoke(stack, call("testing.echo.run", {"text": "hi"}))
    assert result.output_ref.startswith("out_") and result.tainted is False
    assert result.usage.tool_calls == 1 and result.evidence is None
    [row] = await rows("select result_ref from runtime.tool_executions")
    assert row["result_ref"] == result.output_ref


async def test_unimplemented_execution_types_are_unavailable(stack: Stack) -> None:
    """`retrieval` and `workflow` capabilities (the routing pack has one of each) are not dispatched here
    (yet, or ever): `capability.unavailable`, and nothing ran. An `agent` one is, since WP-4.4
    (`test_agent_capability.py`)."""
    container = stack.container
    await container.registry.installer.autoload(FIXTURES, ["routing_pack"])
    await make_enable_pack(container.registry)("acme", "routing_pack")
    await container.registry.cache.refresh()
    for capability, arguments in (
        ("rt.kb.search", {"question": "what is our policy?"}),
        ("rt.order.create", {"sku": "SKU-1042"}),
    ):
        view: CapabilityView | None = (await container.registry.cache.current()).capability(capability)
        assert view is not None
        context = ctx_of(stack)
        passed = await container.invoker.preflight(call(capability, arguments), context)
        key = passed.idempotency_key if isinstance(passed, PreflightPassed) else "idem_unused"
        async with budget_scope(context.budget):
            with pytest.raises(PlatformError) as raised:
                await container.invoker.invoke(call(capability, arguments), context, idempotency_key=key)
        assert raised.value.code == "capability.unavailable", capability
    assert stack.spy.entries == [] and await count("runtime.tool_executions") == 0


# --------------------------------------------------------------- outputs: request id and evidence


async def test_output_carries_its_request_id(stack: Stack) -> None:
    ctx = ctx_of(stack)
    result = await invoke(stack, call("testing.echo.run", {"text": "hi"}), ctx)
    store = OutputStore(stack.container.engines, stack.container.settings.object_store_url)
    found = await store.for_task("acme", task_id="direct", request_id=ctx.request_id)
    assert found is not None and found.output_ref == result.output_ref
    assert found.request_id == ctx.request_id
    [row] = await rows("select request_id, workflow_id from runtime.task_outputs")
    assert row["request_id"] == ctx.request_id and row["workflow_id"] is None
    # Inside a run: the workflow's id as well, and the request's.
    run = await invoke(
        stack,
        call("testing.echo.run", {"text": "in a run"}, scope_id="wfl_01", workflow_id="wfl_01", task_id="t9"),
        ctx,
    )
    in_run = await store.for_task("acme", task_id="t9", workflow_id="wfl_01")
    assert in_run is not None and in_run.output_ref == run.output_ref and in_run.request_id == ctx.request_id
    assert await store.for_task("acme", task_id="t9", request_id="req_other") is None


class EvidenceExecutor:
    """Stands in for the knowledge answerer: an output and the trace of how it was found."""

    def __init__(self, evidence: dict[str, Any] | None) -> None:
        self.evidence = evidence

    async def run(self, capability: CapabilityView, arguments: Any, ctx: RequestContext) -> Executed:
        return Executed(output={"text": "an answer"}, evidence=self.evidence)


def invoker_with(stack: Stack, executor: EvidenceExecutor) -> CapabilityInvoker:
    """The container's invoker with an executor for `retrieval` capabilities — the knowledge answerer's place
    (WP-6.2) — so the part of the invoker that stores what an executor other than the gateway returns is what
    runs."""
    parts = stack.container.invoker
    return CapabilityInvoker(
        engines=parts._engines,
        registry=parts._registry,
        policy=parts._policy,
        gateway=parts._gateway,
        approvals=parts._approvals,
        outputs=parts._outputs,
        clock=parts._clock,
        settings=parts._settings,
        executors={"retrieval": executor},
    )


async def with_routing_pack(stack: Stack) -> None:
    container = stack.container
    await container.registry.installer.autoload(FIXTURES, ["routing_pack"])
    await make_enable_pack(container.registry)("acme", "routing_pack")
    await container.registry.cache.refresh()


SENTINEL = "EVIDENCE-SENTINEL-55"


def ask_kb(**kw: Any) -> CapabilityCall:
    return call("rt.kb.search", message="what is our policy?", **kw)


async def test_evidence_is_stored_with_the_output(stack: Stack) -> None:
    await with_routing_pack(stack)
    ctx = ctx_of(stack)
    with_evidence = invoker_with(stack, EvidenceExecutor({"passages": [], "note": SENTINEL}))
    without = invoker_with(stack, EvidenceExecutor(None))
    async with budget_scope(ctx.budget):
        first = await with_evidence.invoke(ask_kb(task_id="a"), ctx, idempotency_key="idem_a")
        second = await without.invoke(ask_kb(task_id="b"), ctx, idempotency_key="idem_b")
    stored = {
        r["output_ref"]: r
        for r in await rows("select output_ref, evidence, request_id, task_id from runtime.task_outputs")
    }
    assert stored[first.output_ref]["evidence"] == {"passages": [], "note": SENTINEL}
    assert stored[first.output_ref]["request_id"] == ctx.request_id  # found by the request, like any output
    assert stored[second.output_ref]["evidence"] is None  # no evidence: the column stays null
    assert await count("runtime.tool_executions") == 0  # no tool was involved


async def test_evidence_is_not_returned_or_bound(stack: Stack) -> None:
    await with_routing_pack(stack)
    ctx = ctx_of(stack)
    executing = invoker_with(stack, EvidenceExecutor({"note": SENTINEL}))
    async with budget_scope(ctx.budget):
        result = await executing.invoke(ask_kb(task_id="t1"), ctx, idempotency_key="idem_t1")
    assert result.evidence is None and SENTINEL not in result.model_dump_json()
    # A later task bound to that output gets the output only.
    later = await preflight(
        stack,
        call("testing.echo.run", input_bindings={"text": InputBinding(task_id="t1", path="$.text")}),
        ctx,
    )
    assert isinstance(later, PreflightPassed)
    assert later.arguments == {"text": "an answer"} and SENTINEL not in later.model_dump_json()
    # And nothing handed to a model: the stack's model gateway was never asked anything.
    models = stack.container.models
    assert isinstance(models, FakeModelGateway) and models.requests == []
    assert SENTINEL not in repr(await rows("select input from runtime.policy_decisions"))
