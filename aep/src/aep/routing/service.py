"""`RoutingService.route` (05 §4.4): from a request to the execution mode it will run in.

Text: classify (or continue the clarification the conversation is waiting on), then, for an intent that is
sure enough, discover the capabilities, resolve `lookup` entities, and let the decision table choose. A
message that holds several requests is answered with the one-at-a-time clarification (02 §8.7) — WP-4.5 adds
routing the parts. Structured (`invoke`): no classification; an unknown capability is `404`, arguments that
fail the schema `422`, and the table applies from row 5.

What this module stores, and what it leaves to its caller. It stores **one** thing itself: when no
candidate is authorised, the refusal is a decision (02 §12.5), so `PolicyService.authorize` is called once, on
the primary candidate, and the refusal has a stored, audited decision behind it. Nothing else here stores a
policy decision — the checks discovery asks are questions. Everything else routing decided is returned in
`Routed`: the request's origin and taint (05 §2.3), the clarification to keep or to drop, and the wording the
answer offered. `RequestService` writes them, in the transaction that stores the routing decision.

Nothing here logs or audits message text: the log line carries identifiers, codes, counts and entity names.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

import structlog

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ports import EntityResolver
from aep.common.request_models import RequestBody
from aep.common.routing_types import (
    AskHints,
    CandidateCapability,
    EntityOption,
    EntityValue,
    IntentCandidate,
    IntentResult,
    PendingClarification,
    Routed,
    RoutingDecision,
    RoutingSignals,
)
from aep.common.text import fold
from aep.common.types import RequestContext, Taint
from aep.intent.entities import EntityTypes, Slot, When, extract
from aep.intent.thresholds import CLASSIFIER_VERSION, HISTORY_TURNS
from aep.memory.context_window import ConversationContext
from aep.observability import counters
from aep.policies.resources import capability_resource
from aep.policies.service import PolicyService
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from aep.registry.views import EntityTypeView, IntentView
from aep.routing import clarification as ask
from aep.routing.decision_table import (
    has_blocking_flag,
    is_accepted,
    is_unknown,
    select_execution_mode,
    select_structured,
)
from aep.routing.discovery import (
    Source,
    discover,
    invalid_fields,
    missing_inputs,
    offered,
    visible_titles,
)
from aep.routing.entity_resolution import resolve_lookups
from aep.routing.plan_values import collect_plan_values
from aep.routing.thresholds import DECISION_TABLE_VERSION, MAX_LOOKUPS, MAX_TITLES

_log = structlog.get_logger(__name__)

CLARIFICATIONS_COUNTER = "aep_clarifications_total"
Selector = Callable[[RoutingSignals], RoutingDecision]


class Understanding(Protocol):
    """What routing needs of classification (`aep.runtime.understanding.ClassifierUnderstanding`), declared
    here because `routing` may not import `runtime`."""

    async def understand(
        self, ctx: RequestContext, text: str, window: ConversationContext
    ) -> IntentResult: ...


def _union(a: Taint, b: Taint) -> Taint:
    return Taint(
        untrusted_content=a.untrusted_content or b.untrusted_content,
        sources=list(dict.fromkeys([*a.sources, *b.sources])),
        contained=list(dict.fromkeys([*a.contained, *b.contained])),
    )


@dataclass
class _Run:
    """What routing has decided about the request besides its decision, while it is being decided."""

    ctx: RequestContext
    reasons: list[str] = field(default_factory=list)

    @property
    def taint(self) -> Taint:
        return self.ctx.taint


class RoutingService:
    def __init__(
        self,
        registry: RegistryCache,
        policy: PolicyService,
        understanding: Understanding,
        entities: EntityResolver,
        clock: Clock,
    ) -> None:
        self._registry = registry
        self._policy = policy
        self._understanding = understanding
        self._entities = entities
        self._clock = clock
        self._compiled: dict[tuple[str, int], EntityTypes] = {}

    # --- the entry point ---------------------------------------------------------------------------------

    async def route(
        self, ctx: RequestContext, body: RequestBody, *, message: str | None, window: ConversationContext
    ) -> Routed:
        snapshot = await self._registry.current()
        if body.invoke is not None:
            routed = await self._structured(snapshot, ctx, body)
        else:
            assert message is not None  # a body is text or a structured call, never neither (02 §5.1)
            routed = await self._text(snapshot, ctx, message, window)
        self._record(ctx, routed)
        return routed

    # --- a structured call -------------------------------------------------------------------------------

    async def _structured(self, snapshot: RegistrySnapshot, ctx: RequestContext, body: RequestBody) -> Routed:
        invoke = body.invoke
        assert invoke is not None
        # A proposal's stored capability reaches here with WP-5.8; until then no proposal can be spent.
        view = None if invoke.capability_id is None else offered(snapshot, ctx, invoke.capability_id)
        if view is None:
            raise PlatformError("capability.not_found")
        arguments = invoke.arguments or {}
        source = Source.of_invoke(view.capability_id, arguments)
        found = await discover(snapshot, self._policy, ctx, source)
        candidate = found[0]
        if not candidate.authorized:
            # The caller named it, so refusing would confirm it exists (04 §12 S06, 02 §8.4): the denial is a
            # decision all the same — asked, stored, audited — and the answer is the one for an id that names
            # nothing. Decided before the arguments are looked at: a `422` would say the capability is there.
            asked = await self._policy.authorize(
                "capability.invoke",
                capability_resource(
                    view,
                    enabled=snapshot.is_enabled(ctx.tenant_id, view.capability_id),
                    reaches_outside=False,
                ),
                ctx,
            )
            if not asked.allow:
                raise PlatformError("capability.not_found")
            # The engine's answer changed between the check and the decision: authorised after all.
            candidate = candidate.model_copy(
                update={
                    "authorized": True,
                    "deny_reasons": [],
                    "approval_required": asked.obligations.require_approval.required,
                }
            )
            found = [candidate, *found[1:]]
        fields = sorted({*invalid_fields(view, arguments), *candidate.missing_inputs})
        if fields:
            raise PlatformError(
                "request.invalid", details={"reason": "invalid_arguments", "fields": list(fields)}
            )
        signals = RoutingSignals(
            intent=IntentResult(
                candidates=[],
                entities={},
                language=ctx.locale.split("-")[0],
                classifier="invoke",
                classifier_version=CLASSIFIER_VERSION,
            ),
            candidates=found,
            strategy="single",
            planning_enabled=ctx.tenant_settings.planning.enabled,
            hints=AskHints(locale=ctx.locale),
        )
        decision = select_structured(signals)
        decision = await self._decided(snapshot, ctx, signals, decision, select_structured)
        decision = decision.model_copy(update={"intent_confidence": 1.0})
        return Routed(decision=decision, origin=ctx.origin, taint=ctx.taint)

    # --- a message ---------------------------------------------------------------------------------------

    async def _text(
        self, snapshot: RegistrySnapshot, ctx: RequestContext, message: str, window: ConversationContext
    ) -> Routed:
        run = _Run(ctx)
        views = {t.entity_type_id: t for t in snapshot.entity_types_for(ctx.tenant_id)}
        types = self._types(ctx, snapshot, views)
        when = When(ctx.received_at, ctx.timezone, ctx.locale)
        pending = window.pending_clarification
        result: IntentResult | None = None
        if pending is not None:
            result = self._continue(snapshot, ctx, pending, message, views, types, when)
        if result is None:
            if fold(message) in window.offered:
                # A sentence the platform offered, sent back: a model wrote it, so it is treated as a model's
                # proposal (02 §3.3) and carries what the turn that offered it carried (05 §2.3).
                run.ctx = self._offered_wording(ctx, window)
                run.reasons.append("offered_wording")
            result = await self._understanding.understand(ctx, message, window)
            if window.taint.untrusted_content and (
                result.standalone_text is not None or len(result.parts) >= 2
            ):
                # Text a model wrote after reading a document is acted on: the request starts tainted.
                run.ctx = run.ctx.model_copy(update={"taint": _union(run.taint, window.taint)})
        if result.fallback:
            run.reasons.append("fallback_intent")
        ctx2 = run.ctx

        hints = AskHints(
            locale=ctx.locale,
            intent_titles={i.intent_id: i.title for i in snapshot.intents_for(ctx.tenant_id)},
        )
        plan_intent = self._intent(snapshot, ctx2, result)

        if len(result.parts) >= 2 and not has_blocking_flag(
            self._signals(result, [], plan_intent, ctx2, hints)
        ):
            decision = self._compound(result, ctx2)
            return self._routed(
                decision,
                run,
                pending,
                stale=window.pending_expired,
                offered=[fold(p.text) for p in result.parts],
            )

        signals = self._signals(result, [], plan_intent, ctx2, hints)
        if not is_accepted(signals) or plan_intent is None:
            if is_unknown(signals) and not has_blocking_flag(signals):
                titles = await visible_titles(snapshot, self._policy, ctx2, limit=MAX_TITLES)
                signals = signals.model_copy(update={"hints": hints.model_copy(update={"catalogue": titles})})
            decision = select_execution_mode(self._safe(signals, plan_intent))
            return self._routed(decision, run, pending, stale=window.pending_expired)

        decision, keep = await self._accepted(
            snapshot, ctx2, message, window, result, plan_intent, views, types, when, hints, run
        )
        return self._routed(decision, run, pending, stale=window.pending_expired, keep=keep)

    # ------------------------------------------------------------------------------------------ the pieces

    def _safe(self, signals: RoutingSignals, intent: IntentView | None) -> RoutingSignals:
        """An intent the registry no longer has cannot be routed on: the table sees it as no intent."""
        if intent is None and signals.intent.candidates and not has_blocking_flag(signals):
            return signals.model_copy(update={"intent": signals.intent.model_copy(update={"candidates": []})})
        return signals

    async def _accepted(
        self,
        snapshot: RegistrySnapshot,
        ctx: RequestContext,
        message: str,
        window: ConversationContext,
        result: IntentResult,
        intent: IntentView,
        views: Mapping[str, EntityTypeView],
        types: EntityTypes,
        when: When,
        hints: AskHints,
        run: _Run,
    ) -> tuple[RoutingDecision, PendingClarification | None]:
        if intent.strategy == "plan":
            # A plan intent's values are what the user said, this message and their earlier ones (05 §5.1).
            turns = [m.content for m in reversed(window.messages[-HISTORY_TURNS:]) if m.role == "user"]
            result = result.model_copy(
                update={
                    "entities": collect_plan_values(intent, result.entities, turns, types=types, when=when)
                }
            )
        source = Source.of_intent(intent, result.entities, message)
        found = await discover(snapshot, self._policy, ctx, source)
        mentions = dict(result.unresolved_mentions)
        if any(c.authorized for c in found):
            resolution = await resolve_lookups(result, intent, views, self._entities, ctx, limit=MAX_LOOKUPS)
            result = resolution.result
            mentions.update(resolution.mentions)
            if resolution.failed:
                run.reasons.append("entity_lookup_failed")
            source = Source.of_intent(intent, result.entities, message)
            found = [
                c.model_copy(update={"missing_inputs": missing_inputs(v, source)})
                for c in found
                if (v := snapshot.capability(c.capability_id)) is not None
            ]
        signals = RoutingSignals(
            intent=result,
            candidates=found,
            strategy="plan" if intent.strategy == "plan" else "single",
            planning_enabled=ctx.tenant_settings.planning.enabled,
            required_entities_missing=[
                e.name
                for e in intent.entities
                if e.required and e.name not in result.entities and intent.strategy == "plan"
            ],
            hints=self._hints(ctx, intent, views, result, mentions, hints),
        )
        decision = await self._decided(
            snapshot, ctx, signals, select_execution_mode(signals), select_execution_mode
        )
        return decision, self._pending_of(ctx, decision, signals, intent)

    async def _decided(
        self,
        snapshot: RegistrySnapshot,
        ctx: RequestContext,
        signals: RoutingSignals,
        decision: RoutingDecision,
        select: Selector,
    ) -> RoutingDecision:
        """A refusal for want of authorisation is a decision (02 §12.5): `authorize`, once, on the primary
        candidate, so the refusal has a stored, audited decision behind it with this request's id."""
        if decision.reason_codes != ["unauthorized"] or not signals.candidates:
            return decision
        primary = signals.candidates[0]
        view = snapshot.capability(primary.capability_id)
        assert view is not None  # discovery read it from this snapshot
        asked = await self._policy.authorize(
            "capability.invoke",
            capability_resource(
                view, enabled=snapshot.is_enabled(ctx.tenant_id, view.capability_id), reaches_outside=False
            ),
            ctx,
        )
        if not asked.allow:
            return decision
        # The engine's answer changed between the check and the decision: the candidate is authorised after
        # all, and the table is asked again with that.
        first = primary.model_copy(
            update={
                "authorized": True,
                "deny_reasons": [],
                "approval_required": asked.obligations.require_approval.required,
            }
        )
        return select(signals.model_copy(update={"candidates": [first, *signals.candidates[1:]]}))

    def _compound(self, result: IntentResult, ctx: RequestContext) -> RoutingDecision:
        """Several requests in one message: asked one at a time, nothing dropped (02 §8.7). Each option is a
        complete request, so nothing is kept for the reply. WP-4.5 routes the parts."""
        question = ask.one_at_a_time([p.text for p in result.parts], ctx.locale)
        counters.inc(CLARIFICATIONS_COUNTER, reason="compound_request")
        return RoutingDecision(
            execution_mode="clarify",
            intent=None,
            intent_confidence=0.0,
            entities={},
            capability=None,
            capability_version=None,
            candidates=[],
            planner_required=False,
            approval_required=False,
            reason_codes=["compound_request"],
            clarification=question,
            decision_table_version=DECISION_TABLE_VERSION,
        )

    def _offered_wording(self, ctx: RequestContext, window: ConversationContext) -> RequestContext:
        previous = next((m for m in reversed(window.messages) if m.role == "assistant"), None)
        taint = ctx.taint
        if previous is not None and previous.tainted and ctx.conversation_id is not None:
            taint = _union(
                taint, Taint(untrusted_content=True, sources=[f"conversation:{ctx.conversation_id}"])
            )
        return ctx.model_copy(update={"origin": "proposal", "taint": taint})

    def _types(
        self, ctx: RequestContext, snapshot: RegistrySnapshot, views: Mapping[str, EntityTypeView]
    ) -> EntityTypes:
        key = (ctx.tenant_id, snapshot.revision)
        found = self._compiled.get(key)
        if found is None:
            for stale in [k for k in self._compiled if k[0] == ctx.tenant_id]:
                del self._compiled[stale]
            found = self._compiled[key] = EntityTypes(views)
        return found

    @staticmethod
    def _intent(snapshot: RegistrySnapshot, ctx: RequestContext, result: IntentResult) -> IntentView | None:
        if not result.candidates:
            return None
        wanted = result.candidates[0].intent_id
        return next((i for i in snapshot.intents_for(ctx.tenant_id) if i.intent_id == wanted), None)

    def _signals(
        self,
        result: IntentResult,
        candidates: list[CandidateCapability],
        intent: IntentView | None,
        ctx: RequestContext,
        hints: AskHints,
    ) -> RoutingSignals:
        return RoutingSignals(
            intent=result,
            candidates=candidates,
            strategy="plan" if intent is not None and intent.strategy == "plan" else "single",
            planning_enabled=ctx.tenant_settings.planning.enabled,
            hints=hints,
        )

    @staticmethod
    def _hints(
        ctx: RequestContext,
        intent: IntentView,
        views: Mapping[str, EntityTypeView],
        result: IntentResult,
        mentions: Mapping[str, str],
        base: AskHints,
    ) -> AskHints:
        primary = ctx.locale.split("-")[0]
        entity_for_input: dict[str, str] = {}
        prompts: dict[str, str] = {}
        labels: dict[str, str] = {}
        choices: dict[str, list[EntityOption]] = {}
        for entity in intent.entities:
            entity_for_input[entity.maps_to or entity.name] = entity.name
            if entity.prompt:
                prompts[entity.name] = (
                    entity.prompt.get(ctx.locale) or entity.prompt.get(primary) or entity.prompt.get("en", "")
                )
                if not prompts[entity.name]:
                    del prompts[entity.name]
            view = views.get(entity.type)
            if view is not None:
                labels[entity.name] = (
                    view.label.get(primary) or view.label.get("en") or entity.name.replace("_", " ")
                )
                if view.extractor in ("gazetteer", "enum"):
                    offer = ask.option_choices(view.values)
                    if offer:
                        choices[entity.name] = offer
        return base.model_copy(
            update={
                "entity_for_input": entity_for_input,
                "prompts": prompts,
                "labels": labels,
                "choices": choices,
                "mentions": {**mentions, **result.unresolved_mentions},
            }
        )

    # --- continuing a clarification ---------------------------------------------------------------------

    def _continue(
        self,
        snapshot: RegistrySnapshot,
        ctx: RequestContext,
        pending: PendingClarification,
        message: str,
        views: Mapping[str, EntityTypeView],
        types: EntityTypes,
        when: When,
    ) -> IntentResult | None:
        """The reply to the question the conversation is waiting on (02 §8.5): an option by its label or its
        position, or the missing values extracted from the reply. `None` when it is not an answer — the
        message is then an ordinary one."""
        if pending.intent is None:
            return None
        intent = next((i for i in snapshot.intents_for(ctx.tenant_id) if i.intent_id == pending.intent), None)
        if intent is None:
            return None
        slots = {e.name: e for e in intent.entities}
        entities = dict(pending.entities)
        chosen_options = ask.match_reply(pending, message)
        for name, option in chosen_options.items():
            slot = slots.get(name)
            if slot is None:
                return None
            view = views.get(slot.type)
            entities[name] = EntityValue(
                type=slot.type,
                value=option.value,
                raw=message,
                label=option.label if view is not None and view.extractor == "lookup" else None,
            )
        unresolved: dict[str, str] = {}
        rest = [
            Slot(n, slots[n].type, True, slots[n].many)
            for n in pending.missing
            if n in slots and n not in entities
        ]
        if rest:
            found = extract(message, rest, types, when)
            entities.update(found.entities)
            for wanted in rest:
                view = views.get(wanted.type_id)
                if wanted.name in found.entities:
                    continue
                if view is not None and view.extractor == "lookup":
                    # A reply to "which customer?" is usually the name alone: the whole reply is the mention.
                    unresolved[wanted.name] = found.unresolved.get(wanted.name, message)
        filled = all(n in entities or n in unresolved for n in pending.missing)
        if not filled or not pending.missing:
            return None
        return IntentResult(
            candidates=[IntentCandidate(intent_id=pending.intent, confidence=1.0)],
            entities=entities,
            unresolved_mentions=unresolved,
            language=ctx.locale.split("-")[0].lower(),
            classifier="clarification",
            classifier_version=CLASSIFIER_VERSION,
        )

    # --- the result ------------------------------------------------------------------------------------

    @staticmethod
    def _routed(
        decision: RoutingDecision,
        run: _Run,
        waiting: PendingClarification | None,
        *,
        stale: bool = False,
        keep: PendingClarification | None = None,
        offered: list[str] | None = None,
    ) -> Routed:
        """`waiting` is the clarification the conversation was waiting on when the message arrived: whatever
        happens, it is used up — replaced by `keep` when this message asks a new question, else dropped."""
        decision = decision.model_copy(update={"reason_codes": [*decision.reason_codes, *run.reasons]})
        return Routed(
            decision=decision,
            origin=run.ctx.origin,
            taint=run.ctx.taint,
            pending=keep,
            clear_pending=(waiting is not None or stale) and keep is None,
            offered=offered or [],
        )

    def _pending_of(
        self, ctx: RequestContext, decision: RoutingDecision, signals: RoutingSignals, intent: IntentView
    ) -> PendingClarification | None:
        """What the reply to a question is matched against (02 §8.5) — only for a question about a value of
        this intent (row 6). A question about which intent, or which of several requests, is answered by a
        message that is classified afresh (02 §8.7)."""
        question = decision.clarification
        if decision.execution_mode != "clarify" or question is None or not question.missing:
            return None
        name = question.missing[0]
        if name not in {e.name for e in intent.entities}:
            return None  # nothing the reply could be extracted for
        options = signals.intent.ambiguous_mentions.get(name) or signals.hints.choices.get(name, [])
        return ask.pending_for(
            request_id=ctx.request_id,
            intent=intent.intent_id,
            capability=decision.capability,
            entities=decision.entities,
            clarification=question,
            options={name: options},
            now=self._clock.now(),
        )

    def _record(self, ctx: RequestContext, routed: Routed) -> None:
        decision = routed.decision
        if decision.clarification is not None:
            counters.inc(CLARIFICATIONS_COUNTER, reason=decision.reason_codes[0])
        _log.info(
            "request.routed",
            request_id=ctx.request_id,
            tenant_id=ctx.tenant_id,
            execution_mode=decision.execution_mode,
            intent_id=decision.intent,
            capability_id=decision.capability,
            reason_codes=decision.reason_codes,
            entities=sorted(decision.entities),
            candidates=len(decision.candidates),
            authorized=sum(1 for c in decision.candidates if c.authorized),
            asked=None if decision.clarification is None else decision.clarification.missing,
            origin=routed.origin,
            tainted=routed.taint.untrusted_content,
            decision_table_version=decision.decision_table_version,
        )
