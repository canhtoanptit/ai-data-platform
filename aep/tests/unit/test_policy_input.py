"""The policy input `PolicyService` builds (02 §12.1): every key, nothing more, and where each comes from.

No engine is needed to look at an input, but the decisions here go through the static one and an in-memory
recorder, so what is *stored* is checked as well as what is sent.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from aep.common.hashing import canonical_json, sha256_hex
from aep.common.settings import Settings
from aep.common.types import Actor
from aep.policies.resources import capability_resource, owned_resource, policy_arguments_summary
from aep.policies.service import input_hash
from tests.support.context import make_ctx
from tests.support.determinism import FixedClock
from tests.support.policy import GrantedPermissions, static_policy
from tests.support.tokens import TokenFactory

pytestmark = pytest.mark.unit

CONTRACTS = Path(__file__).resolve().parents[3] / "docs" / "platform" / "02-contracts.md"
SENTINEL = "sentinel-7f3a91c2-do-not-store"


def documented_input() -> dict[str, Any]:
    """The example of 02 §12.1, parsed: its keys are the contract."""
    text = CONTRACTS.read_text(encoding="utf-8")
    section = text[text.index("### 12.1 Decision input") :]
    block = re.search(r"```json\n(.*?)```", section, re.DOTALL)
    assert block is not None
    parsed: dict[str, Any] = json.loads(block.group(1))
    return parsed


class Weather:
    """A capability view as `capability_resource` reads one."""

    capability_id = "weather.current.read"
    version = "1.0.0"
    pack_id = "sample_pack"
    domain = "sample"
    permission = "weather.read"
    execution_type = "tool"
    risk_tier = "R1"
    side_effect = False
    external_communication = False
    approval_mode = "policy"
    confirmation_mode = "auto"
    classification = "internal"
    residency = "any"
    status = "active"


def service(settings: Settings, permissions: GrantedPermissions | None = None) -> Any:
    return static_policy(settings, FixedClock(), permissions or GrantedPermissions())


async def test_every_key_present_with_nulls(settings: Settings) -> None:
    policy, _, _ = service(settings)
    ctx = make_ctx("alice")
    document = (
        await policy.build_input("request.read", owned_resource("request", "req_1", "acme", None), ctx)
    ).document()
    example = documented_input()
    assert set(document) == set(example)
    for part in ("subject", "action", "resource", "context"):
        assert set(document[part]) == set(example[part]), part
    for nested in ("tenant_settings", "taint"):
        assert set(document["context"][nested]) == set(example["context"][nested]), nested
    assert set(document["actor_chain"][0]) <= {"type", "id", "version"}
    # What does not apply is null — never absent — and a resource that is neither a capability nor a tool
    # carries "policy" and "auto" (02 §12.1), and "any" for its residency (see `PolicyResource`).
    resource = document["resource"]
    for key in ("version", "owner_id", "pack_id", "domain", "permission", "execution_type", "risk_tier"):
        assert resource[key] is None, key
    assert (resource["approval_mode"], resource["confirmation_mode"], resource["residency"]) == (
        "policy",
        "auto",
        "any",
    )
    context = document["context"]
    for key in ("execution_mode", "acting_agent", "approval", "arguments_summary"):
        assert key in context and context[key] is None, key
    assert context["confirmation"] == "none" and context["compensation"] is False
    assert document["subject"]["client_id"] is None


async def test_arguments_summary_contains_only_declared_fields(settings: Settings) -> None:
    arguments = {"amount": 120, "currency": "USD", "note": SENTINEL, "nested": {"deep": SENTINEL}}
    summary = policy_arguments_summary(arguments, ["amount", "currency", "declared_but_absent"])
    assert summary == {"amount": 120, "currency": "USD"}  # an absent declared field is absent, not null
    policy, _, _ = service(settings)
    document = (
        await policy.build_input(
            "capability.invoke",
            capability_resource(Weather(), enabled=True, reaches_outside=False),
            make_ctx("alice"),
            arguments_summary=summary,
        )
    ).document()
    assert document["context"]["arguments_summary"] == {"amount": 120, "currency": "USD"}


async def test_input_hash_is_canonical_and_stable(settings: Settings) -> None:
    policy, _, recorder = service(settings)
    ctx = make_ctx("alice")
    document = (
        await policy.build_input(
            "capability.invoke", capability_resource(Weather(), enabled=True, reaches_outside=False), ctx
        )
    ).document()
    shuffled = json.loads(json.dumps(document, sort_keys=True))
    shuffled = {key: shuffled[key] for key in reversed(list(shuffled))}
    assert input_hash(document) == input_hash(shuffled) == sha256_hex(canonical_json(document))
    assert re.fullmatch(r"[0-9a-f]{64}", input_hash(document))
    # The stored row's hash is the hash of the stored input, and two identical decisions hash alike.
    for _ in range(2):
        await policy.authorize(
            "capability.invoke", capability_resource(Weather(), enabled=True, reaches_outside=False), ctx
        )
    first, second = recorder.records
    assert first.input is not None and first.input_hash == input_hash(first.input) == second.input_hash
    assert first.decision_id != second.decision_id


async def test_actor_chain_is_copied_not_shared(settings: Settings) -> None:
    policy, _, recorder = service(settings)
    ctx = make_ctx("alice")
    built = await policy.build_input(
        "capability.invoke", capability_resource(Weather(), enabled=True, reaches_outside=False), ctx
    )
    before = [actor.model_dump() for actor in built.actor_chain]
    ctx.actor_chain.append(Actor(type="agent", id="sample.briefing_agent", version="1.0.0"))
    assert [actor.model_dump() for actor in built.actor_chain] == before
    assert all(a is not b for a, b in zip(built.actor_chain, ctx.actor_chain, strict=False))
    ctx.actor_chain.pop()
    await policy.authorize(
        "capability.invoke", capability_resource(Weather(), enabled=True, reaches_outside=False), ctx
    )
    ctx.actor_chain.append(Actor(type="agent", id="later", version="1.0.0"))
    stored = recorder.records[0].input
    assert stored is not None and len(stored["actor_chain"]) == len(before)  # type: ignore[arg-type]


async def test_subject_operator_only_for_operator_tenant(settings: Settings) -> None:
    resource = owned_resource("request", "req_1", None, None)
    policy, _, _ = service(settings)  # AEP_OPERATOR_TENANT is acme in test
    assert (await policy.build_input("request.read", resource, make_ctx("alice"))).subject.operator is True
    assert (await policy.build_input("request.read", resource, make_ctx("dave"))).subject.operator is False
    elsewhere, _, _ = service(settings.model_copy(update={"operator_tenant": "globex"}))
    assert (
        await elsewhere.build_input("request.read", resource, make_ctx("alice"))
    ).subject.operator is False
    assert (await elsewhere.build_input("request.read", resource, make_ctx("dave"))).subject.operator is True


async def test_input_holds_no_message_text_or_arguments_beyond_summary(settings: Settings) -> None:
    """The text a person typed never reaches the policy service — no parameter carries it — and neither do the
    token's personal claims nor any argument the capability does not list; a sentinel placed in each appears
    nowhere in the input sent or stored."""
    policy, _, recorder = service(settings)
    ctx = make_ctx(
        "alice",
        factory=TokenFactory(FixedClock()),
        name=SENTINEL,
        email=f"{SENTINEL}@example.com",
        preferred_username=SENTINEL,
    )
    arguments = {"city": "Hanoi", "message_text": SENTINEL, "free_text": f"please {SENTINEL}"}
    await policy.authorize(
        "capability.invoke",
        capability_resource(Weather(), enabled=True, reaches_outside=False),
        ctx,
        arguments_summary=policy_arguments_summary(arguments, ["city"]),
    )
    (record,) = recorder.records
    assert record.input is not None
    assert SENTINEL not in json.dumps(record.input)
    assert record.input["context"]["arguments_summary"] == {"city": "Hanoi"}  # type: ignore[index]


async def test_subject_client_id_is_the_client_for_a_machine_and_null_for_a_person(
    settings: Settings,
) -> None:
    policy, _, _ = service(settings)
    resource = owned_resource("request", "req_1", None, None)
    person = make_ctx("alice")
    assert (await policy.build_input("request.read", resource, person)).subject.client_id is None
    machine = person.model_copy(
        update={
            "principal": person.principal.model_copy(
                update={"subject_type": "service", "authorized_party": "kb-sync-acme"}
            )
        }
    )
    built = await policy.build_input("request.read", resource, machine)
    assert (built.subject.type, built.subject.client_id) == ("service", "kb-sync-acme")


async def test_permissions_are_resolved_not_taken_from_the_context(settings: Settings) -> None:
    """`subject.permissions` is the resolver's answer for the subject's principals — a context that claims
    more is not believed."""
    granted = GrantedPermissions()
    ctx = make_ctx("alice")
    granted.grant("acme", ctx.principal.principals()[0], ["weather.read"])
    inflated = ctx.model_copy(
        update={"principal": ctx.principal.model_copy(update={"permissions": frozenset({"platform.*"})})}
    )
    policy, _, _ = service(settings, granted)
    built = await policy.build_input("request.read", owned_resource("request", "r", None, None), inflated)
    assert built.subject.permissions == ["weather.read"]


async def test_input_is_stored_as_null_when_retention_is_zero(settings: Settings) -> None:
    policy, _, recorder = service(settings.model_copy(update={"policy_input_retention_days": 0}))
    await policy.authorize(
        "capability.invoke",
        capability_resource(Weather(), enabled=True, reaches_outside=False),
        make_ctx("alice"),
    )
    (record,) = recorder.records
    assert record.input is None and re.fullmatch(r"[0-9a-f]{64}", record.input_hash)


async def test_a_check_asks_the_same_question_and_keeps_nothing(settings: Settings) -> None:
    """`check` (02 §12.5): the input `authorize` would send, the same engine's answer, no record, no audit
    event, no `decision_id` — and one count in `aep_policy_checks_total`."""
    from aep.observability import counters

    permissions = GrantedPermissions()
    policy, _, recorder = service(settings, permissions)
    ctx = make_ctx("dave")  # holds nothing: a denial, which a decision would record and audit
    resource = capability_resource(Weather(), enabled=True, reaches_outside=False)
    before = counters.value("aep_policy_checks_total", action="capability.invoke", allow="false")
    answer = await policy.check("capability.invoke", resource, ctx)
    assert (answer.allow, answer.reasons, answer.decision_id) == (False, ["permission.missing"], None)
    assert recorder.records == []
    assert counters.value("aep_policy_checks_total", action="capability.invoke", allow="false") == before + 1
    decided = await policy.authorize("capability.invoke", resource, ctx)
    assert (decided.allow, decided.reasons) == (answer.allow, answer.reasons)
    assert len(recorder.records) == 1 and decided.decision_id is not None
