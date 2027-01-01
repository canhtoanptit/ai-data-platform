"""`RequestBody` (02 §5.1) and the context built from it (05 §2.2 step 7)."""

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from aep.api.schemas import RequestBody
from aep.common.errors import PlatformError
from aep.common.request_models import InvokeBody
from aep.common.types import Channel, RequestContext, Taint
from aep.memory.context_window import ConversationContext
from aep.runtime.context import build_request_context, request_origin
from aep.runtime.ports import NullExecutor, NullRouter, TemplateResponder
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.unit


def body(**fields: Any) -> RequestBody:
    return RequestBody.model_validate(fields)


def test_text_or_invoke_and_not_both_nor_neither() -> None:
    assert body(input={"text": "hello"}).input is not None
    assert body(invoke={"capability_id": "weather.current.read", "arguments": {}}).invoke is not None
    for fields in (
        {},
        {"input": None, "invoke": None},
        {"input": {"text": "a"}, "invoke": {"proposal_id": "p"}},
    ):
        with pytest.raises(ValidationError):
            body(**fields)


def test_an_invoke_is_one_form_or_the_other() -> None:
    proposal = InvokeBody(proposal_id="pa_1")
    assert proposal.capability_id is None and proposal.arguments is None
    direct = InvokeBody(capability_id="weather.current.read")
    assert direct.arguments is None  # a capability that takes none may leave them out; the service stores {}
    for fields in (
        {"proposal_id": "pa_1", "capability_id": "x"},
        {"proposal_id": "pa_1", "arguments": {}},
        {},
        {"arguments": {"a": 1}},
    ):
        with pytest.raises(ValidationError):
            InvokeBody(**fields)


def test_text_is_trimmed_and_bounded() -> None:
    assert body(input={"text": "  hello  "}).input.text == "hello"  # type: ignore[union-attr]
    assert body(input={"text": "a" * 4000}).input is not None
    for text in ("", "   ", "a" * 4001):
        with pytest.raises(ValidationError):
            body(input={"text": text})


def test_nothing_is_coerced() -> None:
    for fields in (
        {"input": {"text": "a"}, "options": {"route_only": "yes"}},
        {"input": {"text": "a"}, "options": {"confirm": 1}},
        {"input": {"text": 5}},
        {"input": {"text": "a"}, "mode": "AUTO"},
        {"input": {"text": "a"}, "extra": 1},
    ):
        with pytest.raises(ValidationError):
            body(**fields)


def test_a_nul_character_is_refused_wherever_it_is() -> None:
    for fields in (
        {"input": {"text": "a\x00b"}},
        {"input": {"text": "ok"}, "locale": "e\x00n"},
        {"input": {"text": "ok"}, "client_context": {"k": ["v\x00"]}},
        {"input": {"text": "ok"}, "client_context": {"k\x00": 1}},
        {"invoke": {"capability_id": "x", "arguments": {"nested": {"deep": ["a\x00"]}}}},
    ):
        with pytest.raises(ValidationError):
            body(**fields)


def test_client_context_is_at_most_4_kib() -> None:
    assert body(input={"text": "a"}, client_context={"k": "x" * 4000}).client_context
    with pytest.raises(ValidationError):
        body(input={"text": "a"}, client_context={"k": "x" * 4100})


def test_channel_is_one_type_for_the_body_and_the_context() -> None:
    values = ("portal", "console", "api", "teams", "slack", "mcp", "a2a", "eval")
    assert set(get_args(Channel)) == set(values)
    assert RequestBody.model_fields["channel"].annotation == Channel
    assert RequestContext.model_fields["channel"].annotation == Channel
    assert body(input={"text": "a"}).channel == "api"
    for channel in values:
        assert body(input={"text": "a"}, channel=channel).channel == channel
    with pytest.raises(ValidationError):
        body(input={"text": "a"}, channel="sms")


def test_origin_follows_02_3_3() -> None:
    alice = make_ctx("alice").principal
    assert request_origin(alice, body(input={"text": "a"})) == "text"
    assert request_origin(alice, body(invoke={"capability_id": "x"})) == "invoke"
    assert request_origin(alice, body(invoke={"proposal_id": "pa_1"})) == "proposal"
    service = alice.model_copy(update={"subject_type": "service"})
    assert request_origin(service, body(invoke={"capability_id": "x"})) == "service"
    assert request_origin(service, body(input={"text": "a"})) == "service"


def test_the_context_takes_what_the_body_decides() -> None:
    principal = make_ctx("alice").principal
    ctx = build_request_context(
        principal,
        body(input={"text": "a"}, options={"confirm": True}, channel="console", timezone="Asia/Ho_Chi_Minh"),
        tenant_settings=make_ctx().tenant_settings,
        request_id="req_00000000000000000000000001",
        trace_id="0" * 32,
        received_at=FixedClock().now(),
        registry_revision=7,
        policy_revision="rev-1",
        accept_language="fr;q=0.8, en",
        taint=Taint(untrusted_content=True, sources=["conversation:x"]),
    )
    assert (ctx.origin, ctx.confirm_requested, ctx.channel) == ("text", True, "console")
    assert (ctx.locale, ctx.timezone) == ("en", "Asia/Ho_Chi_Minh")  # `en` outranks `fr;q=0.8`
    assert (ctx.registry_revision, ctx.policy_revision) == (7, "rev-1")
    assert ctx.taint.untrusted_content and ctx.actor_chain[0].id == principal.subject_id
    assert ctx.budget.max_runtime_seconds == 120


async def test_the_null_stages_are_truthful() -> None:
    ctx = make_ctx("alice", origin="text")
    routed = await NullRouter().route(
        ctx, body(input={"text": "a"}), message="a", window=ConversationContext.empty()
    )
    decision = routed.decision
    assert (routed.origin, routed.taint.untrusted_content, routed.pending) == ("text", False, None)
    assert decision.execution_mode == "refuse_or_escalate"
    assert decision.reason_codes == ["unknown_intent"]
    assert decision.refusal is not None and decision.refusal.code == "capability.not_found"
    assert TemplateResponder().refusal_text(ctx, decision) == decision.refusal.message
    with pytest.raises(PlatformError) as unavailable:
        await NullExecutor().execute(ctx, decision, message="a")
    assert unavailable.value.code == "internal.error"
    assert unavailable.value.message == "execution is not available in this build"
