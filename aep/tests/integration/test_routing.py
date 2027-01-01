"""Routing end to end (WP-2.4): a request classified, routed, stored and answered.

What each test runs against. The registry is a snapshot built in memory from the sample pack (the weather
cases) or the routing fixture pack (everything else) — never both at once, so their intents cannot collide.
The policy engine is `StaticPolicyDecisionPoint` (the rules of the Rego baseline, in Python) deciding on what
the packs' default bindings grant, and recording on `aep_test`; OPA is not involved (`test_routing_api.py`
runs the real engine through the API). The model is a scripted `FakeModelGateway`: a test that needs it to
answer says so, and every other one asserts it was never called. Decisions, audit events, requests and
conversations are read back from the database.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from aep.common.entities import LookupEntitySpec
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.ports import Ambiguous, NotFound, Resolved
from aep.common.request_models import RequestResult
from aep.common.routing_types import EntityOption, IntentResult
from aep.common.types import RoutingSettings, TenantSettings
from aep.memory.conversations import ConversationRepository
from aep.models.fake import NO_INTENT_REPLY, FakeModelGateway, is_intent_prompt
from aep.registry.views import EntityTypeView, IntentEntityView, IntentView
from aep.routing import entity_resolution
from aep.routing.entity_resolution import resolve_lookups
from aep.routing.thresholds import LOOKUP_TIMEOUT_SECONDS, MAX_LOOKUPS, PENDING_TTL
from aep.runtime.container import Container
from aep.storage.session import tenant_session
from tests.integration.test_requests_api import count, rows
from tests.support.audit_rows import audit_rows
from tests.support.context import make_ctx
from tests.support.db import admin_conn
from tests.support.entities import FakeEntityResolver
from tests.support.routing import ROUTING_PACK, SAMPLE_PACK, RoutingHarness

pytestmark = pytest.mark.integration


def script(**reply: Any) -> FakeModelGateway:
    """A gateway whose classifier says `reply` on top of "no intent, no entity, no parts"."""
    return FakeModelGateway([(is_intent_prompt, {**NO_INTENT_REPLY, **reply})])


def intents(*choices: tuple[str, float]) -> dict[str, Any]:
    return {"intents": [{"intent_id": i, "confidence": c} for i, c in choices]}


async def stored(result: RequestResult) -> dict[str, Any]:
    [row] = await rows("select * from runtime.requests where request_id = %s", result.request_id)
    return row


async def pending_of(result: RequestResult) -> dict[str, Any] | None:
    [row] = await rows(
        "select pending_clarification as p from runtime.conversations where conversation_id = %s",
        result.conversation_id,
    )
    return row["p"]  # type: ignore[no-any-return]


def asked(result: RequestResult) -> tuple[str, list[str], list[str]]:
    assert result.clarification is not None, result
    return result.clarification.question, result.clarification.missing, result.clarification.options


async def say(container: Container, conversation_id: str | None, text: str, **meta: Any) -> None:
    """An assistant message not written through a request: what a later turn reads as history."""
    assert conversation_id is not None
    async with tenant_session(container.engines, "acme") as conn:
        await ConversationRepository().append_message(
            conn,
            message_id=new_id(IdPrefix.MESSAGE),
            conversation_id=conversation_id,
            tenant_id="acme",
            request_id=None,
            role="assistant",
            content=text,
            content_meta=meta,
            created_at=container.clock.now(),
        )


def next_turn(container: Container) -> None:
    """The fixed test clock moves, so that one turn is plainly after the one before."""
    container.clock.advance(seconds=5)  # type: ignore[attr-defined]


def reasons(result: RequestResult) -> list[str]:
    assert result.routing is not None
    return result.routing.reason_codes


# --- the decision table, through the pipeline ---------------------------------------------------------------


async def test_route_weather_direct_tool(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    result = await h.ask("What is the weather in Hanoi today?")
    assert result.status == "completed" and result.output is None  # route_only: nothing ran
    routing = result.routing
    assert routing is not None
    assert (routing.execution_mode, routing.capability, routing.planner_required) == (
        "direct_tool",
        "weather.current.read",
        False,
    )
    assert routing.reason_codes == ["single_capability", "read_only"]
    assert routing.entities["location"].value == "hanoi"
    assert result.usage.model_calls == 0 and h.gateway.requests == [] and h.gateway.embeddings == []


async def test_route_knowledge_question(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("What is our refund policy?")
    assert result.routing is not None and result.routing.execution_mode == "retrieval"
    assert result.routing.reason_codes == ["single_capability", "knowledge"]
    assert result.routing.intent_title == "Company documents"


async def test_route_single_side_effecting_tool_is_governed(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("Add a note: call the supplier on Monday", user="bob")
    assert result.routing is not None
    assert (result.routing.execution_mode, result.routing.capability) == ("workflow", "rt.note.write")
    assert "governed_action" in reasons(result) and result.clarification is None  # the text fills `text`


async def test_route_agent_capability(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("Prepare a briefing on the sales team")
    assert result.routing is not None and result.routing.execution_mode == "single_agent"
    assert result.routing.capability == "rt.briefing.create"


async def test_route_comparison_needs_planning(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("Compare revenue between Q1 and Q3")
    routing = result.routing
    assert routing is not None
    assert (routing.execution_mode, routing.planner_required, routing.capability) == (
        "planned_multi_step",
        True,
        None,
    )
    assert routing.reason_codes == ["plan_intent"]
    assert routing.entities["periods"].value == ["Q1", "Q3"]


async def test_plan_intent_with_missing_required_entity_clarifies(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("Compare revenue")
    assert result.status == "waiting_input" and result.routing is not None
    assert result.routing.execution_mode == "clarify" and result.routing.planner_required is False
    assert asked(result) == ("Which periods?", ["periods"], [])


async def test_plan_values_completed_from_earlier_user_turns(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    first = await h.ask("Compare sales for Q2 and Q3")
    assert first.routing is not None and first.routing.entities["periods"].value == ["Q2", "Q3"]
    # The assistant said a quarter of its own: that is the assistant's, never a value the user gave.
    next_turn(container)
    await say(container, first.conversation_id, "In Q4 revenue was flat.")
    next_turn(container)
    second = await h.ask("and against Q1?", conversation_id=first.conversation_id)
    assert second.routing is not None and second.routing.execution_mode == "planned_multi_step"
    assert second.routing.entities["periods"].value == [
        "Q1",
        "Q2",
        "Q3",
    ]  # this message's first, then the turn's


async def test_two_values_for_single_entity_asks_which(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    first = await h.ask("What is the weather in Hanoi and Da Nang?")
    assert first.status == "waiting_input"
    assert asked(first)[1:] == (["location"], ["Hanoi", "Da Nang"])
    assert "Several locations match" in asked(first)[0]
    assert h.gateway.requests == []
    next_turn(container)
    second = await h.ask("Da Nang", conversation_id=first.conversation_id)
    assert second.routing is not None
    assert (second.routing.execution_mode, second.routing.capability) == (
        "direct_tool",
        "weather.current.read",
    )
    assert second.routing.entities["location"].value == "danang"
    assert await pending_of(second) is None  # the question was answered: nothing is waiting any more
    assert h.gateway.requests == []  # the reply was never classified


async def one_at_a_time(container: Container) -> TenantSettings:
    """`acme`'s settings with `routing.compound_requests: ask`: a message with parts is answered by the
    one-at-a-time clarification (02 §3.4). With `answer`, the default, its parts are answered (WP-4.5,
    `tests/integration/test_compound_requests.py`)."""
    settings = await container.tenants.get("acme")
    return settings.model_copy(
        update={"routing": settings.routing.model_copy(update={"compound_requests": "ask"})}
    )


async def test_message_with_parts_asks_one_at_a_time(container: Container) -> None:
    parts = [{"text": "What is the refund policy"}, {"text": "Compare revenue for Q1 and Q2"}]
    h = RoutingHarness(container, ROUTING_PACK, gateway=script(parts=parts))
    result = await h.ask(
        "What is the refund policy and compare revenue for Q1 and Q2",
        tenant_settings=await one_at_a_time(container),
    )
    assert result.status == "waiting_input" and result.routing is not None
    assert result.routing.execution_mode == "clarify" and reasons(result) == ["compound_request"]
    question, missing, options = asked(result)
    assert question == "That is more than one request. Send them one at a time:"
    assert (missing, options) == ([], ["What is the refund policy", "Compare revenue for Q1 and Q2"])
    assert await pending_of(result) is None  # each option is a complete request: nothing to match a reply to
    assert result.usage.tool_calls == 0
    [message] = await rows(
        "select content_meta from runtime.messages where conversation_id = %s and role = 'assistant'",
        result.conversation_id,
    )
    assert message["content_meta"]["offered"] == [
        "what is the refund policy",
        "compare revenue for q1 and q2",
    ]


async def offered_conversation(container: Container) -> tuple[RoutingHarness, RequestResult]:
    parts = [{"text": "What is the refund policy"}, {"text": "Compare revenue for Q1 and Q2"}]
    h = RoutingHarness(container, ROUTING_PACK, gateway=script(parts=parts))
    first = await h.ask(
        "What is the refund policy and compare revenue for Q1 and Q2",
        tenant_settings=await one_at_a_time(container),
    )
    next_turn(container)
    return h, first


async def test_option_sent_back_routes_as_a_normal_request(container: Container) -> None:
    h, first = await offered_conversation(container)
    result = await h.ask("What is the refund policy", conversation_id=first.conversation_id)
    assert result.routing is not None and result.routing.execution_mode == "retrieval"
    assert reasons(result) == ["single_capability", "knowledge", "offered_wording"]
    row = await stored(result)
    assert row["origin"] == "proposal" and row["initial_taint"]["untrusted_content"] is False


async def test_option_sent_back_inherits_the_taint_of_the_turn_that_offered_it(container: Container) -> None:
    h, first = await offered_conversation(container)
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.messages set content_meta = content_meta || %s::jsonb"
            " where conversation_id = %s and role = 'assistant'",
            [
                json.dumps({"taint": {"untrusted_content": True, "sources": ["knowledge:kb"]}}),
                first.conversation_id,
            ],
        )
    result = await h.ask("Compare revenue for Q1 and Q2", conversation_id=first.conversation_id)
    assert "offered_wording" in reasons(result)
    row = await stored(result)
    assert row["origin"] == "proposal"
    assert row["initial_taint"]["untrusted_content"] is True
    assert row["initial_taint"]["sources"] == [f"conversation:{first.conversation_id}"]


async def test_entity_option_reply_is_not_offered_wording(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    first = await h.ask("What is the weather in Hanoi and Da Nang?")
    next_turn(container)
    second = await h.ask("Da Nang", conversation_id=first.conversation_id)
    assert "offered_wording" not in reasons(second)
    assert (await stored(second))["origin"] == "text"


async def test_tainted_history_taints_a_request_only_when_a_model_wrote_its_wording(
    container: Container,
) -> None:
    window_taint = {"taint": {"untrusted_content": True, "sources": ["knowledge:kb"]}}
    model = script(**intents(("rt.kb_question", 0.9)), standalone="What is the refund policy")
    h = RoutingHarness(container, ROUTING_PACK, gateway=model)
    first = await h.ask("What is our leave policy?")
    await say(container, first.conversation_id, "Fifteen days.", **window_taint)
    next_turn(container)
    # Complete in the user's own words, routed on them: nothing a model wrote is being acted on.
    own_words = await h.ask("What is the policy on returns?", conversation_id=first.conversation_id)
    assert (await stored(own_words))["initial_taint"]["untrusted_content"] is False
    next_turn(container)
    # A follow-up the model had to reword: the request goes on in the model's text, read after a document.
    reworded = await h.ask("and what about that one?", conversation_id=first.conversation_id)
    assert reworded.routing is not None and reworded.routing.execution_mode == "retrieval"
    taint = (await stored(reworded))["initial_taint"]
    assert taint["untrusted_content"] is True and taint["sources"] == [
        f"conversation:{first.conversation_id}"
    ]


async def test_retrieval_question_is_filled_from_the_message(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("What is our refund policy?")
    assert result.status == "completed" and result.clarification is None
    row = await stored(result)
    [candidate] = row["routing"]["candidates"]
    assert candidate["capability_id"] == "rt.kb.search" and candidate["missing_inputs"] == []
    snapshot = await h.registry.current()
    capability = snapshot.capability("rt.kb.search")
    assert capability is not None and "question" not in capability.input_defaults  # the manifest says nothing


async def test_route_purchase_order_missing_sku_clarifies(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("Please create a purchase order")
    assert result.status == "waiting_input" and result.routing is not None
    assert (result.routing.execution_mode, result.routing.capability) == ("clarify", "rt.order.create")
    assert asked(result) == ("Which SKU do you want to order?", ["sku"], [])
    assert result.output is None and result.error is None
    pending = await pending_of(result)
    assert (
        pending is not None and pending["missing"] == ["sku"] and pending["capability"] == "rt.order.create"
    )
    [message] = await rows(
        "select content from runtime.messages where conversation_id = %s and role = 'assistant'",
        result.conversation_id,
    )
    assert message["content"] == "Which SKU do you want to order?"


async def test_clarification_follow_up_completes_routing(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    first = await h.ask("Please create a purchase order")
    next_turn(container)
    second = await h.ask("SKU-1042", conversation_id=first.conversation_id)
    routing = second.routing
    assert second.status == "completed" and routing is not None
    assert (routing.execution_mode, routing.capability, routing.approval_required) == (
        "workflow",
        "rt.order.create",
        True,
    )
    assert routing.entities["sku"].value == "SKU-1042" and routing.intent == "rt.order_create"
    assert h.gateway.requests == [] and await pending_of(second) is None


async def test_clarification_reply_that_is_not_an_answer_is_classified_and_clears_the_question(
    container: Container,
) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    first = await h.ask("Please create a purchase order")
    next_turn(container)
    other = await h.ask("What is our refund policy?", conversation_id=first.conversation_id)
    assert other.routing is not None and other.routing.execution_mode == "retrieval"
    assert await pending_of(other) is None


async def test_expired_clarification_is_ignored(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    first = await h.ask("Please create a purchase order")
    container.clock.advance(seconds=PENDING_TTL.total_seconds() + 1)  # type: ignore[attr-defined]
    second = await h.ask("SKU-1042", conversation_id=first.conversation_id)
    # Classified from scratch, "SKU-1042" alone is nothing anyone offers: not the order it would complete.
    assert second.status == "refused" and second.error is not None
    assert second.error.code == "capability.not_found" and second.routing is not None
    assert reasons(second) == ["unknown_intent"]
    assert await pending_of(second) is None  # the expired question is gone from the row, not only ignored


async def test_unresolved_location_clarifies_with_options(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    first = await h.ask("What is the weather in Atlantis today?")
    assert first.status == "waiting_input"
    assert asked(first) == (
        "I couldn't find «Atlantis». Which location do you mean?",
        ["location"],
        ["Da Nang", "Hanoi", "Ho Chi Minh City"],
    )
    next_turn(container)
    second = await h.ask("2", conversation_id=first.conversation_id)  # the second option, by its position
    assert second.routing is not None and second.routing.execution_mode == "direct_tool"
    assert second.routing.entities["location"].value == "hanoi"
    assert h.gateway.requests == []


async def test_unknown_domain_refused(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    result = await h.ask("What is the airspeed velocity of an unladen swallow?")
    assert result.status == "refused" and result.error is not None
    assert result.error.code == "capability.not_found" and reasons(result) == ["unknown_intent"]
    assert result.error.message == (
        "I can't help with that. Here is what I can do for you: Compare two periods; Sales revenue;"
        " Location briefing; Current weather."
    )
    # The caller's own catalogue, and nothing else: another caller's list is another list.
    h = RoutingHarness(container, ROUTING_PACK)
    heidi = await h.ask("What is the airspeed velocity of an unladen swallow?", user="heidi")
    assert heidi.error is not None
    listed = heidi.error.message.removeprefix(
        "I can't help with that. Here is what I can do for you: "
    ).rstrip(".")
    assert listed.split("; ") == [
        "Account summary",
        "Compare two figures",
        "Briefing",
        "Company documents",
        "Revenue for a period",
    ]
    assert "Place an order" not in heidi.error.message and "Write a note" not in heidi.error.message


async def test_unauthorised_capability_refused_without_naming_it(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    result = await h.ask("Please create a purchase order for SKU-2222", user="heidi")
    assert result.status == "refused" and result.error is not None and result.routing is not None
    assert result.error.code == "policy.denied" and reasons(result) == ["unauthorized"]
    dump = result.model_dump_json()
    assert "rt.order" not in dump and "Place an order" not in dump  # not the capability, not the intent
    assert result.routing.intent_title is None
    assert result.routing.intent is None and result.routing.entities == {}
    assert (await stored(result))["routing"]["intent"] == "rt.order_create"  # the record keeps what matched
    decisions = await rows("select * from runtime.policy_decisions where request_id = %s", result.request_id)
    [decision] = decisions  # the refusal is a decision: exactly one row, about the primary candidate
    assert (decision["action"], decision["allow"], decision["resource_id"]) == (
        "capability.invoke",
        False,
        "rt.order.create",
    )
    events = [e for e in await audit_rows("acme", "policy.evaluated") if e["request_id"] == result.request_id]
    assert len(events) == 1 and events[0]["policy_decision_id"] == decision["decision_id"]
    # The same refusal again within a minute is folded (02 §12.5): no second row, no second event.
    again = await h.ask("Please create a purchase order for SKU-2222", user="heidi")
    assert again.error is not None and again.error.code == "policy.denied"
    assert await count("runtime.policy_decisions", "action = 'capability.invoke'") == 1


async def test_routing_checks_store_no_decision(container: Container, tmp_path: Path) -> None:
    copy = tmp_path / "routing_pack"
    shutil.copytree(ROUTING_PACK, copy)
    path = copy / "intents" / "kb_question.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["spec"]["capabilities"] = ["rt.kb.search", "rt.account.read", "rt.order.create"]
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    h = RoutingHarness(container, copy)
    result = await h.ask("What is our refund policy?", user="heidi")  # heidi may use two of the three
    assert result.routing is not None and result.routing.execution_mode == "retrieval"
    assert await count("runtime.policy_decisions") == 0
    assert [
        e for e in await audit_rows("acme", "policy.evaluated") if e["request_id"] == result.request_id
    ] == []
    candidates = (await stored(result))["routing"]["candidates"]
    assert [(c["capability_id"], c["authorized"]) for c in candidates] == [
        ("rt.kb.search", True),
        ("rt.account.read", True),
        ("rt.order.create", False),
    ]
    assert candidates[2]["deny_reasons"] and candidates[0]["deny_reasons"] == []


async def test_ambiguous_intent_asks_which(container: Container) -> None:
    model = script(**intents(("rt.kb_question", 0.55), ("rt.order_create", 0.50)))
    h = RoutingHarness(container, ROUTING_PACK, gateway=model)
    result = await h.ask("I would like some help please")
    assert result.status == "waiting_input" and reasons(result) == ["ambiguous_intent"]
    question, missing, options = asked(result)
    assert (missing, options) == ([], ["Company documents", "Place an order"]) and "not sure" in question
    assert await pending_of(result) is None  # the reply is classified afresh


async def test_invoke_unknown_capability_404(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    for target in ("nothing.here", "rt.customers.search", "rt.order.submit"):  # unknown, and internal
        with pytest.raises(PlatformError) as unknown:
            await h.ask(invoke={"capability_id": target, "arguments": {}})
        assert unknown.value.code == "capability.not_found", target
    [row, *_] = await rows("select status, error from runtime.requests order by created_at, request_id")
    assert (
        row["status"] == "refused" and row["error"]["code"] == "capability.not_found"
    )  # stored, then answered


async def test_invoke_invalid_arguments_422(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    with pytest.raises(PlatformError) as wrong_type:
        await h.ask(invoke={"capability_id": "rt.account.read", "arguments": {"customer_id": 5}})
    assert wrong_type.value.code == "request.invalid"
    assert wrong_type.value.details == {"reason": "invalid_arguments", "fields": ["customer_id"]}
    with pytest.raises(PlatformError) as absent:
        await h.ask(invoke={"capability_id": "rt.account.read", "arguments": {}})
    assert absent.value.details["fields"] == ["customer_id"]
    ok = await h.ask(invoke={"capability_id": "rt.account.read", "arguments": {"customer_id": "c1"}})
    assert ok.routing is not None and ok.routing.execution_mode == "direct_tool" and h.gateway.requests == []
    assert ok.routing.intent is None and ok.routing.intent_confidence == 1.0
    assert await count("runtime.policy_decisions") == 0  # an accepted call stores no decision at routing


async def test_invoke_denied_is_a_recorded_decision_answered_as_not_found(container: Container) -> None:
    """S06 (02 §8.4): a structured call the caller may not make is decided, stored and audited — and answered
    `capability.not_found`, as an id that names nothing is."""
    h = RoutingHarness(container, ROUTING_PACK)
    with pytest.raises(PlatformError) as denied:
        await h.ask(invoke={"capability_id": "rt.note.write", "arguments": {"text": "x"}}, user="heidi")
    assert denied.value.code == "capability.not_found"
    [decision] = await rows("select * from runtime.policy_decisions")
    assert decision["resource_id"] == "rt.note.write" and decision["allow"] is False
    assert decision["action"] == "capability.invoke"
    # Invalid arguments do not say more than a denial does: decided first.
    with pytest.raises(PlatformError) as bad:
        await h.ask(invoke={"capability_id": "rt.note.write", "arguments": {"text": 5}}, user="heidi")
    assert bad.value.code == "capability.not_found"


async def test_routing_is_persisted_and_audited(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    result = await h.ask("What is the weather in Hanoi today?")
    row = await stored(result)
    assert row["routing"]["execution_mode"] == "direct_tool"
    assert row["routing"]["decision_table_version"] == "decision-table/1"
    assert row["routing"]["candidates"][0]["authorized"] is True
    [event] = [e for e in await audit_rows("acme", "routing.decided") if e["request_id"] == result.request_id]
    assert event["outcome"] == "success" and event["capability_id"] == "weather.current.read"
    assert event["details"]["execution_mode"] == "direct_tool"
    assert event["details"]["reason_codes"] == ["single_capability", "read_only"]
    assert (
        "hanoi" not in json.dumps(event).lower()
    )  # identifiers and codes, never the words or an entity value


async def test_intent_without_patterns_routes_by_example(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    snapshot = await h.registry.current()
    briefing = next(i for i in snapshot.intents_for("acme") if i.intent_id == "rt.briefing")
    assert briefing.patterns == []  # the manifest declares none
    result = await h.ask("Prepare a briefing on the sales team")
    assert result.routing is not None and result.routing.intent == "rt.briefing"
    assert result.routing.execution_mode == "single_agent"
    assert result.usage.model_calls == 0 and h.gateway.requests == [] and h.gateway.embeddings == []


async def test_fallback_intent_reason_code(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK)
    settings = (await container.tenants.get("acme")).model_copy(
        update={"routing": RoutingSettings(fallback_intent="rt.kb_question")}
    )
    result = await h.ask("tell me something interesting", tenant_settings=settings)
    assert result.routing is not None and result.routing.execution_mode == "retrieval"
    assert result.routing.reason_codes == ["single_capability", "knowledge", "fallback_intent"]
    # Without the setting the same sentence is refused.
    refused = await h.ask("tell me something interesting")
    assert refused.status == "refused"


async def test_the_routing_harness_routes_and_runs_nothing(container: Container) -> None:
    """The harness wires `NullExecutor` on purpose: these tests are about routing. The platform's own
    executor — the direct path and the renderer — is WP-3.3's, built by the container and tested in
    `test_direct_path.py`."""
    h = RoutingHarness(container, SAMPLE_PACK)
    result = await h.ask("What is the weather in Hanoi today?", route_only=False)
    assert result.status == "failed" and result.error is not None
    assert (result.error.code, result.error.message) == (
        "internal.error",
        "execution is not available in this build",
    )
    assert (
        result.routing is not None and result.routing.execution_mode == "direct_tool"
    )  # routing still happened


async def test_a_clarification_is_a_question_even_when_nothing_was_to_run(container: Container) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    result = await h.ask("What is the weather?", route_only=False)
    assert result.status == "waiting_input" and asked(result)[0] == "Which location?"
    assert result.usage.tool_calls == 0


# --- lookup entities -----------------------------------------------------------------------------------

ACME = ("rt.customer", "Acme")


async def test_lookup_entity_resolved(container: Container) -> None:
    resolver = FakeEntityResolver({ACME: Resolved(value="c-acme", label="Acme Corporation")})
    h = RoutingHarness(container, ROUTING_PACK, resolver=resolver)
    result = await h.ask("account summary for Acme")
    assert result.routing is not None and result.routing.execution_mode == "direct_tool"
    customer = result.routing.entities["customer"]
    assert (customer.value, customer.label, customer.raw) == ("c-acme", "Acme Corporation", "Acme")
    assert resolver.calls == [("rt.customer", "Acme")]


async def ambiguous_acme(container: Container) -> tuple[RoutingHarness, FakeEntityResolver, RequestResult]:
    options = [
        EntityOption(value="c-1", label="Acme Corporation"),
        EntityOption(value="c-2", label="Acme Holdings"),
    ]
    resolver = FakeEntityResolver({ACME: Ambiguous(options=options)})
    h = RoutingHarness(container, ROUTING_PACK, resolver=resolver)
    first = await h.ask("account summary for Acme")
    next_turn(container)
    return h, resolver, first


async def test_lookup_ambiguous_asks_with_options(container: Container) -> None:
    _, _, result = await ambiguous_acme(container)
    assert result.status == "waiting_input" and reasons(result) == ["missing_input"]
    question, missing, options = asked(result)
    assert question == "Several customers match «Acme». Which one?"
    assert (missing, options) == (["customer"], ["Acme Corporation", "Acme Holdings"])
    pending = await pending_of(result)
    assert pending is not None
    assert pending["options"]["customer"] == [
        {"value": "c-1", "label": "Acme Corporation"},
        {"value": "c-2", "label": "Acme Holdings"},
    ]


@pytest.mark.parametrize(
    ("reply", "value"), [("Acme Holdings", "c-2"), ("2", "c-2"), ("acme   corporation", "c-1")]
)
async def test_ambiguous_reply_by_label_or_position_completes_routing(
    container: Container, reply: str, value: str
) -> None:
    h, resolver, first = await ambiguous_acme(container)
    second = await h.ask(reply, conversation_id=first.conversation_id)
    assert second.routing is not None and second.routing.execution_mode == "direct_tool"
    customer = second.routing.entities["customer"]
    assert customer.value == value and customer.label is not None
    assert len(resolver.calls) == 1  # the stored options settled it: nothing was searched again
    assert h.gateway.requests == []


async def test_lookup_not_found_clarifies_quoting_the_mention(container: Container) -> None:
    h = RoutingHarness(container, ROUTING_PACK, resolver=FakeEntityResolver())
    result = await h.ask("account summary for Acme")
    assert result.status == "waiting_input" and reasons(result) == ["missing_input"]
    assert asked(result) == ("I couldn't find «Acme». Which customer do you mean?", ["customer"], [])
    # A reply that is the customer's name alone is a new mention, searched like the first.
    next_turn(container)
    h.resolver.when("rt.customer", "Globex", Resolved(value="c-gx", label="Globex"))  # type: ignore[attr-defined]
    second = await h.ask("Globex", conversation_id=result.conversation_id)
    assert second.routing is not None and second.routing.entities["customer"].value == "c-gx"


async def test_lookup_failure_is_not_found_with_reason_code(container: Container) -> None:
    resolver = FakeEntityResolver({ACME: NotFound(failed=True)})
    h = RoutingHarness(container, ROUTING_PACK, resolver=resolver)
    result = await h.ask("account summary for Acme")
    assert result.status == "waiting_input"
    assert reasons(result) == ["missing_input", "entity_lookup_failed"]
    assert "Acme" in asked(result)[0] and "denied" not in asked(result)[0]  # never why
    boom = FakeEntityResolver({ACME: RuntimeError("the search exploded")})
    failing = await RoutingHarness(container, ROUTING_PACK, resolver=boom).ask("account summary for Acme")
    assert "entity_lookup_failed" in reasons(failing)


async def test_lookup_timeout_is_not_found(container: Container, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (
        LOOKUP_TIMEOUT_SECONDS == 2.0
    )  # the contract; the test shortens it so that it does not wait two seconds
    monkeypatch.setattr(entity_resolution, "LOOKUP_TIMEOUT_SECONDS", 0.05)
    slow = FakeEntityResolver({ACME: Resolved(value="c", label="Acme")}, delay_seconds=3)
    result = await RoutingHarness(container, ROUTING_PACK, resolver=slow).ask("account summary for Acme")
    assert result.status == "waiting_input"
    assert reasons(result) == ["missing_input", "entity_lookup_failed"]


async def test_at_most_three_lookups_per_request(container: Container) -> None:
    def view(type_id: str) -> EntityTypeView:
        spec = LookupEntitySpec(
            entity_type_id=type_id,
            capability="t.search",
            query_argument="q",
            results_path="/items",
            value_field="id",
            label_field="name",
        )
        return EntityTypeView(
            entity_type_id=type_id,
            version="1",
            pack_id="t",
            release_id="r",
            status="active",
            extractor="lookup",
            lookup=spec,
        )

    names = ["a", "b", "c", "d"]
    types = {f"t.{n}": view(f"t.{n}") for n in names}
    spec = IntentView(
        intent_id="t.i",
        version="1",
        pack_id="t",
        release_id="r",
        status="active",
        title="T",
        description="",
        strategy="single",
        entities=[IntentEntityView(name=n, type=f"t.{n}") for n in names],
    )
    found = IntentResult(
        candidates=[],
        entities={},
        unresolved_mentions={n: f"mention {n}" for n in names},
        language="en",
        classifier="rules",
        classifier_version="t",
    )
    resolver = FakeEntityResolver(
        {(f"t.{n}", f"mention {n}"): Resolved(value=n, label=n.upper()) for n in names}
    )
    resolution = await resolve_lookups(found, spec, types, resolver, make_ctx("alice", origin="text"))
    assert MAX_LOOKUPS == 3 and len(resolver.calls) == 3 and resolution.searched == 3
    assert sorted(resolution.result.entities) == ["a", "b", "c"]
    assert resolution.result.unresolved_mentions == {"d": "mention d"}  # the fourth stays unresolved
    none_left = await resolve_lookups(found, spec, types, resolver, make_ctx("alice", origin="text"), limit=0)
    assert none_left.searched == 0 and len(resolver.calls) == 3


async def test_no_lookup_when_intent_not_accepted(container: Container) -> None:
    resolver = FakeEntityResolver({ACME: Resolved(value="c", label="Acme")})
    model = script(**intents(("rt.account_summary", 0.55)), entities={"customer": "Acme"})
    h = RoutingHarness(container, ROUTING_PACK, gateway=model, resolver=resolver)
    result = await h.ask("could you look at Acme maybe")
    assert result.status == "waiting_input" and reasons(result) == ["ambiguous_intent"]
    assert resolver.calls == []


async def test_no_lookup_when_no_candidate_is_authorised(container: Container) -> None:
    resolver = FakeEntityResolver({ACME: Resolved(value="c", label="Acme")})
    h = RoutingHarness(container, ROUTING_PACK, resolver=resolver)
    held = h.permissions.grants[("acme", "role:employee")]
    h.permissions.grant("acme", "role:employee", held - {"rt.accounts.read"})  # nobody may read accounts now
    result = await h.ask("account summary for Acme", user="heidi")
    assert result.status == "refused" and reasons(result) == ["unauthorized"]
    assert resolver.calls == []  # searching customers is not something to do for a caller who may not go on


async def test_intent_title_is_kept_with_the_stored_routing_and_null_without_an_intent(
    container: Container,
) -> None:
    h = RoutingHarness(container, SAMPLE_PACK)
    result = await h.ask("What is the weather in Hanoi today?")
    assert result.routing is not None and result.routing.intent_title == "Current weather"
    assert (await stored(result))["routing"]["intent_title"] == "Current weather"
    refused = await h.ask("What is the airspeed velocity of an unladen swallow?")
    assert (
        refused.routing is not None
        and refused.routing.intent is None
        and refused.routing.intent_title is None
    )
