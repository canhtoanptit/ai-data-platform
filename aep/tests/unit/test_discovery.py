"""Capability discovery (05 §4.1): which capabilities an intent offers this caller, what each still lacks, and
what a policy *check* says about it — against the registry's views of the routing pack and the sample pack."""

import shutil
from pathlib import Path

import pytest
import yaml

from aep.common.routing_types import EntityValue
from aep.common.settings import Settings
from aep.common.types import RequestContext
from aep.policies.service import PolicyService
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import CapabilityView
from aep.routing.discovery import Source, discover, invalid_fields, missing_inputs, offered, visible_titles
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import GrantedPermissions, MemoryDecisionRecorder, static_policy
from tests.support.registry import registry_with
from tests.support.routing import ROUTING_PACK, SAMPLE_PACK

pytestmark = pytest.mark.unit

ALICE = ("employee", "procurement_requester")


def enabled(*packs: str) -> dict[str, list[str]]:
    return {"acme": list(packs)}


def policy_for(
    snapshot: RegistrySnapshot, settings: Settings, *, pack: str, roles: tuple[str, ...] = ALICE
) -> tuple[PolicyService, MemoryDecisionRecorder]:
    """The static engine, with what the pack's default bindings grant to `roles`."""
    permissions = GrantedPermissions()
    for binding in snapshot.catalogue.default_bindings(pack):
        if binding.principal.removeprefix("role:") in roles:
            held = permissions.grants.get(("acme", binding.principal), frozenset())
            permissions.grant("acme", binding.principal, {*held, binding.permission})
    service, _, recorder = static_policy(settings, FixedClock(), permissions)
    return service, recorder


def ctx_of(user: str = "alice", **overrides: object) -> RequestContext:
    return make_ctx(user, origin="text").model_copy(update=overrides)


def view(**fields: object) -> CapabilityView:
    base: dict[str, object] = {
        "capability_id": "t.read",
        "version": "1.0.0",
        "pack_id": "t",
        "release_id": "rel",
        "status": "active",
        "title": "T",
        "description": "",
        "domain": "t",
        "execution_type": "tool",
        "routable": True,
        "permission": "t.read",
        "risk_tier": "R0",
        "side_effect": False,
        "classification": "internal",
        "contract_hash": "0" * 64,
    }
    return CapabilityView.model_validate({**base, **fields})


def schema(required: list[str], **properties: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "required": required,
        "properties": properties or {n: {"type": "string"} for n in required},
    }


def entity(type_id: str, value: object) -> EntityValue:
    return EntityValue(type=type_id, value=value, raw=str(value))  # type: ignore[arg-type]


# --- the views carry what routing reads -----------------------------------------------------------


def test_the_views_carry_input_defaults_channels_lookup_and_workflow_steps() -> None:
    snapshot = registry_with(SAMPLE_PACK, ROUTING_PACK, enabled=enabled("sample_pack", "routing_pack"))
    weather = snapshot.capability("weather.current.read")
    assert weather is not None
    assert weather.input_defaults == {"units": "metric", "date": "$ctx.today"} and weather.channels == ["*"]
    [customer] = [t for t in snapshot.entity_types_for("acme") if t.entity_type_id == "rt.customer"]
    assert customer.lookup is not None
    assert (customer.lookup.capability, customer.lookup.query_argument, customer.lookup.results_path) == (
        "rt.customers.search",
        "q",
        "/items",
    )
    assert (customer.lookup.value_field, customer.lookup.label_field, customer.lookup.max_options) == (
        "customer_id",
        "name",
        5,
    )
    workflow = snapshot.workflow("rt.order_flow", 1)
    assert workflow is not None and [(s.step_id, s.capability) for s in workflow.steps] == [
        ("submit", "rt.order.submit")
    ]
    assert snapshot.workflow("rt.order_flow", 2) is None


# --- missing inputs -------------------------------------------------------------------------------


def test_missing_inputs_computed_from_schema_entities_and_defaults() -> None:
    snapshot = registry_with(SAMPLE_PACK, ROUTING_PACK, enabled=enabled("sample_pack", "routing_pack"))
    intents = {i.intent_id: i for i in snapshot.intents_for("acme")}
    order = snapshot.capability("rt.order.create")
    assert order is not None
    asked = Source.of_intent(intents["rt.order_create"], {}, "please order")
    given = Source.of_intent(
        intents["rt.order_create"], {"sku": entity("rt.sku", "SKU-1042")}, "order SKU-1042"
    )
    assert missing_inputs(order, asked) == ["sku"]
    assert missing_inputs(order, given) == []
    weather = snapshot.capability("weather.current.read")
    assert weather is not None
    weather_intent = intents["weather.current_conditions"]
    # `location` is required and only an entity fills it; `units` has a schema default, `date` a default
    assert missing_inputs(weather, Source.of_intent(weather_intent, {}, "weather")) == ["location"]
    found = {"location": entity("sample.location", "hanoi")}
    assert missing_inputs(weather, Source.of_intent(weather_intent, found, "weather in Hanoi")) == []


def test_input_defaults_from_context() -> None:
    capability = view(
        input_schema=schema(["date", "units", "note"]),
        input_defaults={"date": "$ctx.today", "units": "metric"},
    )
    assert missing_inputs(capability, Source(["t.read"], message="hello")) == ["note"]
    # A literal and every `$ctx.<name>` but `$ctx.message` are filled whether or not the request has text.
    assert missing_inputs(capability, Source(["t.read"], message=None)) == ["note"]


def test_the_message_fills_only_what_says_so() -> None:
    by_default = view(input_schema=schema(["text"]), input_defaults={"text": "$ctx.message"})
    assert missing_inputs(by_default, Source(["t.read"], message="call the supplier")) == []
    # A structured call has no message: the default is not applied, the argument must be there.
    assert missing_inputs(by_default, Source(["t.read"], message=None)) == ["text"]
    assert missing_inputs(by_default, Source(["t.read"], arguments={"text": "x"}, message=None)) == []
    retrieval = view(execution_type="retrieval")
    assert missing_inputs(retrieval, Source(["t.read"], message="what is the policy?")) == []
    assert missing_inputs(retrieval, Source(["t.read"], message=None)) == ["question"]
    assert missing_inputs(retrieval, Source(["t.read"], arguments={"question": "q"}, message=None)) == []


def test_invoke_arguments_are_checked_against_the_schema_by_path_only() -> None:
    capability = view(
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["location"],
            "properties": {"location": {"type": "string"}, "count": {"type": "integer"}},
        }
    )
    assert invalid_fields(capability, {"location": "hanoi"}) == []
    assert invalid_fields(capability, {"count": "three"}) == [
        "count"
    ]  # `required` is missing_inputs' business
    assert invalid_fields(capability, {"location": "hanoi", "extra": 1}) == ["arguments"]
    assert invalid_fields(view(execution_type="retrieval"), {"question": 3}) == ["question"]


# --- what is offered ------------------------------------------------------------------------------


def test_internal_capability_never_discovered() -> None:
    snapshot = registry_with(ROUTING_PACK, enabled=enabled("routing_pack"))
    assert snapshot.capability("rt.customers.search") is not None  # it exists, and it is enabled ...
    assert offered(snapshot, ctx_of(), "rt.customers.search") is None  # ... and is never offered
    assert offered(snapshot, ctx_of(), "rt.order.submit") is None
    assert offered(snapshot, ctx_of(), "rt.kb.search") is not None


async def test_disabled_for_tenant_excluded(settings: Settings) -> None:
    snapshot = registry_with(
        ROUTING_PACK,
        enabled={"acme": ["routing_pack"], "globex": []},
        switched_off={"acme": ["rt.account.read"]},
    )
    service, _ = policy_for(snapshot, settings, pack="routing_pack")
    source = Source(["rt.kb.search", "rt.account.read"])
    assert [c.capability_id for c in await discover(snapshot, service, ctx_of(), source)] == ["rt.kb.search"]
    globex = make_ctx("dave", origin="text")
    assert globex.tenant_id == "globex"
    assert await discover(snapshot, service, globex, source) == []  # the pack is not enabled there


async def test_channel_restriction(settings: Settings, tmp_path: Path) -> None:
    copy = tmp_path / "routing_pack"
    shutil.copytree(ROUTING_PACK, copy)
    path = copy / "capabilities" / "kb-search.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["spec"]["availability"] = {"channels": ["portal"]}
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    snapshot = registry_with(copy, enabled=enabled("routing_pack"))
    service, _ = policy_for(snapshot, settings, pack="routing_pack")
    source = Source(["rt.kb.search", "rt.account.read"])
    on_api = await discover(snapshot, service, ctx_of(), source)
    assert [c.capability_id for c in on_api] == ["rt.account.read"]
    on_portal = await discover(snapshot, service, ctx_of(channel="portal"), source)
    assert [c.capability_id for c in on_portal] == ["rt.kb.search", "rt.account.read"]
    assert [c.score for c in on_portal] == [1.0, 0.9]


async def test_candidates_are_scored_in_order_and_carry_the_policy_check(settings: Settings) -> None:
    snapshot = registry_with(ROUTING_PACK, enabled=enabled("routing_pack"))
    service, recorder = policy_for(snapshot, settings, pack="routing_pack", roles=("employee",))
    source = Source(["rt.kb.search", "rt.order.create", "rt.account.read"])
    found = await discover(snapshot, service, ctx_of(), source)
    assert [(c.capability_id, c.score, c.authorized) for c in found] == [
        ("rt.kb.search", 1.0, True),
        ("rt.order.create", 0.9, False),  # `employee` alone does not hold the ordering permission
        ("rt.account.read", 0.8, True),
    ]
    denied = found[1]
    assert denied.deny_reasons and denied.approval_required is False
    assert (denied.execution_type, denied.risk_tier, denied.side_effect) == ("workflow", "R3", False)
    assert recorder.records == []  # a check stores nothing, and a denial in a check is not a decision


async def test_workflow_capability_reports_step_approval(settings: Settings, tmp_path: Path) -> None:
    # The workflow capability is lowered to R1 so that only the step (R3) carries the obligation.
    copy = tmp_path / "routing_pack"
    shutil.copytree(ROUTING_PACK, copy)
    path = copy / "capabilities" / "order-flow.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["spec"]["risk"]["tier"] = "R1"
    document["spec"]["approval"] = {"mode": "none"}
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    snapshot = registry_with(copy, enabled=enabled("routing_pack"))
    service, recorder = policy_for(snapshot, settings, pack="routing_pack")
    [candidate] = await discover(snapshot, service, ctx_of(), Source(["rt.order.create"]))
    assert candidate.authorized and candidate.approval_required is True
    assert recorder.records == []
    # Without a step that asks for approval, the workflow does not either.
    step = copy / "capabilities" / "order.yaml"
    document = yaml.safe_load(step.read_text(encoding="utf-8"))
    document["spec"]["risk"].update({"tier": "R1", "sideEffect": False})
    document["spec"]["approval"] = {"mode": "none"}
    step.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    plain = registry_with(copy, enabled=enabled("routing_pack"))
    [candidate] = await discover(plain, service, ctx_of(), Source(["rt.order.create"]))
    assert candidate.authorized and candidate.approval_required is False


async def test_the_unsupported_text_lists_only_what_the_caller_may_use(settings: Settings) -> None:
    snapshot = registry_with(ROUTING_PACK, enabled=enabled("routing_pack"))
    service, recorder = policy_for(snapshot, settings, pack="routing_pack", roles=("employee",))
    titles = await visible_titles(snapshot, service, ctx_of(), limit=5)
    # Routable, enabled, allowed: no internal capability, and not the ones this caller may not use.
    assert titles == [  # the snapshot's order: by capability id
        "Account summary",
        "Compare two figures",
        "Briefing",
        "Company documents",
        "Revenue for a period",
    ]
    assert "Place an order" not in titles and "Write a note" not in titles and "Customer search" not in titles
    assert recorder.records == []
    assert len(await visible_titles(snapshot, service, ctx_of(), limit=2)) == 2
