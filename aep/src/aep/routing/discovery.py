"""Capability discovery (05 §4.1): from an accepted intent, or a named capability, to the candidates routing
chooses among.

1. The capabilities an intent lists, in order (the first is primary); for an `invoke`, the one named.
2. Those that are active, routable, of a pack the tenant has enabled and not switched off, and offered on the
   request's channel. An internal capability (`routable: false`) is never returned.
3. For each, the inputs still missing: the schema's `required` properties with no entity, no schema default,
   no `inputDefaults` entry and no `$ctx.message` (the user's own words fill a retrieval capability's
   `question` and any input whose default is `$ctx.message`; a request with no text has no `$ctx.message`).
4. A policy **check** of `capability.invoke` for each (02 §12.5): the same input and rules as a decision,
   nothing stored, nothing audited — a candidate the user never named is not an access attempt. A workflow's
   steps are checked too, for the approval a step would demand. The resource is built with
   `reaches_outside=False`: discovery has no tool to ask about its egress; the invoker and the gateway pass
   the real value (02 §20.8).
5. Scores: 1.0 for the first, 0.9, 0.8 ... for the rest.

This module is one of the few allowed to call `PolicyService.check` (`tests/unit/test_policy_check_guard.py`).
What a candidate's being authorised means is decided again, and recorded, by whoever runs it.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from jsonschema import Draft202012Validator
from pydantic import JsonValue

from aep.common.routing_types import CandidateCapability, EntityValue
from aep.common.types import RequestContext
from aep.policies.resources import capability_resource
from aep.policies.service import PolicyService
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import CapabilityView, IntentView

IN_FLIGHT: Final = 8  # policy checks asked at once
_CTX_MESSAGE: Final = "$ctx.message"
_RETRIEVAL_QUESTION: Final = "question"


@dataclass(frozen=True)
class Source:
    """What discovery starts from: an intent (its capabilities, and the entities that fill their inputs) or
    the one capability an `invoke` names, with the arguments it carries."""

    capability_ids: Sequence[str]
    intent: IntentView | None = None
    entities: Mapping[str, EntityValue] | None = None
    arguments: Mapping[str, JsonValue] | None = None
    message: str | None = (
        None  # the request's own cleaned text, for `$ctx.message`; None for a structured call
    )

    @classmethod
    def of_intent(
        cls, intent: IntentView, entities: Mapping[str, EntityValue], message: str | None
    ) -> "Source":
        return cls(intent.capabilities, intent=intent, entities=entities, message=message)

    @classmethod
    def of_invoke(cls, capability_id: str, arguments: Mapping[str, JsonValue] | None) -> "Source":
        return cls([capability_id], arguments=arguments or {})


def offered(snapshot: RegistrySnapshot, ctx: RequestContext, capability_id: str) -> CapabilityView | None:
    """The capability if the caller's tenant may be offered it on this channel, else None."""
    view = snapshot.capability(capability_id)
    if (
        view is None
        or not view.routable
        or not snapshot.is_enabled(ctx.tenant_id, capability_id)
        or not ("*" in view.channels or ctx.channel in view.channels)
    ):
        return None
    return view


def _required(view: CapabilityView) -> list[str]:
    """The inputs the capability cannot run without. A retrieval capability's schema is fixed by the platform:
    one required string, `question` (08 §4.1)."""
    if view.execution_type == "retrieval":
        return [_RETRIEVAL_QUESTION]
    schema = view.input_schema or {}
    required = schema.get("required")
    return [name for name in required if isinstance(name, str)] if isinstance(required, list) else []


def _schema_default(view: CapabilityView, name: str) -> bool:
    properties = (view.input_schema or {}).get("properties")
    prop = properties.get(name) if isinstance(properties, dict) else None
    return isinstance(prop, dict) and "default" in prop


def missing_inputs(view: CapabilityView, source: Source) -> list[str]:
    """Required inputs that nothing fills (05 §4.1 step 3)."""
    mapped: set[str] = set()
    if source.intent is not None:
        have = source.entities or {}
        for entity in source.intent.entities:
            if entity.name in have or entity.default is not None:
                mapped.add(entity.maps_to or entity.name)
    given = set(source.arguments or {})
    missing: list[str] = []
    for name in _required(view):
        if name in mapped or name in given or _schema_default(view, name):
            continue
        default = view.input_defaults.get(name)
        if name in view.input_defaults and default != _CTX_MESSAGE:
            continue  # a literal, or $ctx.locale / timezone / today / now
        message_fills = source.message is not None and (
            default == _CTX_MESSAGE or (view.execution_type == "retrieval" and name == _RETRIEVAL_QUESTION)
        )
        if message_fills:
            continue
        missing.append(name)
    return missing


async def _check(
    policy: PolicyService, snapshot: RegistrySnapshot, ctx: RequestContext, view: CapabilityView
) -> tuple[bool, list[str], bool]:
    decision = await policy.check(
        "capability.invoke",
        capability_resource(
            view, enabled=snapshot.is_enabled(ctx.tenant_id, view.capability_id), reaches_outside=False
        ),
        ctx,
    )
    return (
        decision.allow,
        [] if decision.allow else list(decision.reasons),
        decision.obligations.require_approval.required,
    )


async def _workflow_approval(
    policy: PolicyService, snapshot: RegistrySnapshot, ctx: RequestContext, view: CapabilityView
) -> bool:
    """Whether any step of the workflow the capability runs would demand approval (05 §4.1 step 4)."""
    if view.execution_type != "workflow" or view.workflow_ref is None:
        return False
    workflow_id, _, major = view.workflow_ref.partition("@")
    workflow = snapshot.workflow(workflow_id, major)
    if workflow is None:
        return False
    steps = [v for step in workflow.steps if (v := snapshot.capability(step.capability)) is not None]
    results = await asyncio.gather(*(_check(policy, snapshot, ctx, step) for step in steps))
    return any(approval for _, _, approval in results)


async def discover(
    snapshot: RegistrySnapshot, policy: PolicyService, ctx: RequestContext, source: Source
) -> list[CandidateCapability]:
    """The candidates for `source`, in score order (the first is primary)."""
    views = [
        v for cid in dict.fromkeys(source.capability_ids) if (v := offered(snapshot, ctx, cid)) is not None
    ]
    gate = asyncio.Semaphore(IN_FLIGHT)

    async def asked(view: CapabilityView) -> tuple[tuple[bool, list[str], bool], bool]:
        async with gate:
            allowed = await _check(policy, snapshot, ctx, view)
            steps = await _workflow_approval(policy, snapshot, ctx, view)
        return allowed, steps

    try:
        async with asyncio.TaskGroup() as group:
            answers = [group.create_task(asked(v)) for v in views]
    except ExceptionGroup as failed:  # the first failure as itself: `policy.unavailable` stays a 503
        raise failed.exceptions[0] from None
    found: list[CandidateCapability] = []
    for index, (view, answer) in enumerate(zip(views, answers, strict=True)):
        (allowed, reasons, approval), step_approval = answer.result()
        found.append(
            CandidateCapability(
                capability_id=view.capability_id,
                version=view.version,
                execution_type=view.execution_type,
                score=round(max(1.0 - 0.1 * index, 0.0), 1),
                authorized=allowed,
                deny_reasons=reasons,
                side_effect=view.side_effect,
                risk_tier=view.risk_tier,
                approval_required=allowed and (approval or step_approval),
                missing_inputs=missing_inputs(view, source),
            )
        )
    return found


async def visible_titles(
    snapshot: RegistrySnapshot, policy: PolicyService, ctx: RequestContext, *, limit: int
) -> list[str]:
    """Up to `limit` titles of what the caller may use, in the snapshot's order: the "unsupported" text is a
    template over the caller's own catalogue, so it cannot describe a tool that is not installed or one they
    may not use (scenario T04). Checks, in batches, until enough were found."""
    candidates = [
        c for c in snapshot.capabilities_for(ctx.tenant_id) if offered(snapshot, ctx, c.capability_id)
    ]
    titles: list[str] = []
    for start in range(0, len(candidates), IN_FLIGHT):
        batch = candidates[start : start + IN_FLIGHT]
        answers = await asyncio.gather(*(_check(policy, snapshot, ctx, v) for v in batch))
        titles.extend(v.title for v, (allowed, _, _) in zip(batch, answers, strict=True) if allowed)
        if len(titles) >= limit:
            break
    return titles[:limit]


def invalid_fields(view: CapabilityView, arguments: Mapping[str, JsonValue]) -> list[str]:
    """Where an `invoke`'s arguments fail the capability's input schema: the paths, never the values. A
    property that is required but has a default, or that the request's context fills, is not an error — the
    schema is checked with `required` set aside, and what is really missing is `missing_inputs`."""
    if view.execution_type == "retrieval":
        question = arguments.get(_RETRIEVAL_QUESTION)
        extra = sorted(name for name in arguments if name != _RETRIEVAL_QUESTION)
        return [
            *extra,
            *([_RETRIEVAL_QUESTION] if question is not None and not isinstance(question, str) else []),
        ]
    if view.input_schema is None:
        return []
    validator = Draft202012Validator({**view.input_schema, "required": []})
    fields = {
        ".".join(str(part) for part in error.absolute_path) or "arguments"
        for error in validator.iter_errors(dict(arguments))
    }
    return sorted(fields)
