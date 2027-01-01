"""`RoutingService.route` (05 §4.4): from a request to the execution mode it will run in.

Text: classify (or continue the clarification the conversation is waiting on), then, for an intent that is
sure enough, discover the capabilities, resolve `lookup` entities, and let the decision table choose. A
message that holds several requests (02 §8.7) has each part routed by that same path (`_decide`, through
`_part`: classified with no conversation and no nested parts, its values grounded in the user's own words)
and is answered by `aep.routing.compound.route_compound` — a `compound` decision, or the one-at-a-time
clarification. Structured (`invoke`): no classification; an unknown capability is `404`, arguments that fail
the schema `422`, and the table applies from row 5.

What this module stores, and what it leaves to its caller. It stores **one** thing itself: when no
candidate is authorised, the refusal is a decision (02 §12.5), so `PolicyService.authorize` is called once, on
the primary candidate, and the refusal has a stored, audited decision behind it. Nothing else here stores a
policy decision — the checks discovery asks are questions. Everything else routing decided is returned in
`Routed`: the request's origin and taint (05 §2.3), the clarification to keep or to drop, and the wording the
answer offered. `RequestService` writes them, in the transaction that stores the routing decision.

A reply continues the clarification the conversation is waiting on only when it is an answer (02 §8.5, 05
§4.3): not several requests, no intent of its own by the rules, and an option, the missing values with at most
`PENDING_REPLY_EXTRA_WORDS` other words, or a `lookup` mention. The reply to a part's question
(`PendingClarification.part_text`) continues that part alone: origin `proposal`, the asking turn's taint, and
the part's wording before the reply wherever the request's own text is used (`Routed.continued_part`).

Reason codes routing appends to the row the table chose (02 §8.4): `fallback_intent`, `entity_lookup_failed`,
`degraded_classification` (the classifier answered without its model), `parts_dropped` (a message with parts
whose model named more than five), `offered_wording`.

Nothing here logs or audits message text: the log line carries identifiers, codes, counts and entity names.
"""

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import structlog

from aep.common.clock import Clock
from aep.common.compound import compound_hint
from aep.common.errors import PlatformError
from aep.common.ports import EntityResolver, NullTextGuard, TextGuard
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
from aep.intent.rules import RuleClassifier
from aep.intent.thresholds import CLASSIFIER_VERSION
from aep.memory.context_window import ContextMessage, ConversationContext
from aep.observability import counters
from aep.policies.resources import capability_resource
from aep.policies.service import PolicyService
from aep.registry.snapshot import RegistryCache, RegistrySnapshot
from aep.registry.views import EntityTypeView, IntentView
from aep.routing import clarification as ask
from aep.routing.compound import (
    DEGRADED_CLASSIFICATION,
    PARTS_DROPPED,
    SUSPECTED_INJECTION,
    RoutedPart,
    ground_part_entities,
    map_part,
    route_compound,
)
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
from aep.routing.entity_resolution import resolve_lookups, searchable
from aep.routing.plan_values import collect_plan_values, user_turns
from aep.routing.thresholds import MAX_LOOKUPS, MAX_TITLES, PENDING_REPLY_EXTRA_WORDS

_log = structlog.get_logger(__name__)

CLARIFICATIONS_COUNTER = "aep_clarifications_total"
Selector = Callable[[RoutingSignals], RoutingDecision]
# A part's claim on the request's lookups (`LookupShare`): how many it wants in, how many it may run out.
Claim = Callable[[int], Awaitable[int]]
DEFAULT_MAX_PARTS = 3  # `AEP_COMPOUND_MAX_PARTS` (02 §19); the composition root passes the setting


class Understanding(Protocol):
    """What routing needs of classification (`aep.runtime.understanding.ClassifierUnderstanding`), declared
    here because `routing` may not import `runtime`."""

    async def understand(
        self, ctx: RequestContext, text: str, window: ConversationContext
    ) -> IntentResult: ...

    async def understand_part(self, ctx: RequestContext, text: str) -> IntentResult:
        """One part of a compound request, as a message of its own: no conversation, no nested parts."""
        ...


def _union(a: Taint, b: Taint) -> Taint:
    return Taint(
        untrusted_content=a.untrusted_content or b.untrusted_content,
        sources=list(dict.fromkeys([*a.sources, *b.sources])),
        contained=list(dict.fromkeys([*a.contained, *b.contained])),
    )


_WORD = re.compile(r"[^\W_]+")


def _other_words(folded_reply: str, taken: Sequence[str]) -> int:
    """How many words of the folded reply lie outside the spans the extractors took (02 §8.5): a word is a
    run of letters and digits; a span is an extracted value's `raw` (each of a `many` value's spans)."""
    rest = folded_reply
    for raw in taken:
        for span in raw.split(", "):
            wanted = fold(span)
            if wanted:
                rest = rest.replace(wanted, " ", 1)
    return len(_WORD.findall(rest))


async def _alone(wanted: int) -> int:
    """A single request's claim on its lookups: all three are its own (05 §4.5)."""
    return min(max(wanted, 0), MAX_LOOKUPS)


@dataclass(frozen=True)
class _Scope:
    """What every part of one message is routed against: the snapshot being served, the conversation (for a
    plan intent's values, 05 §5.1), the entity types and the wording of questions."""

    snapshot: RegistrySnapshot
    window: ConversationContext
    views: Mapping[str, EntityTypeView]
    types: EntityTypes
    when: When
    hints: AskHints


@dataclass
class _Run:
    """What routing has decided about the request besides its decision, while it is being decided."""

    ctx: RequestContext
    reasons: list[str] = field(default_factory=list)
    # Safety flags routing added to the request's own (02 §8.1): `suspected_injection` for a flagged part.
    flags: list[str] = field(default_factory=list)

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
        *,
        guard: TextGuard | None = None,
        max_parts: int = DEFAULT_MAX_PARTS,
    ) -> None:
        self._registry = registry
        self._policy = policy
        self._understanding = understanding
        self._entities = entities
        self._clock = clock
        # The guard on request text a model wrote — here, the parts of a compound request (05 §4.6): the
        # real one is WP-6.4's; until then nothing can flag a text.
        self._guard: TextGuard = guard or NullTextGuard()
        self._max_parts = max_parts
        self._compiled: dict[tuple[str, int], EntityTypes] = {}
        # The rules of 05 §3.2 over the tenant's intents, per revision: what tells a reply from a request of
        # its own (02 §8.5). No model call.
        self._rules: dict[tuple[str, int], RuleClassifier] = {}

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
        # The request whose question this message answered: its message and this reply are the planner's goal.
        answered = pending.request_id if pending is not None and result is not None else None
        # The part whose question this message answered (02 §8.5 `part_text`): the request it completes is
        # that part, worded by the classifier — a proposal, with the asking turn's taint (02 §3.3, 05 §2.3).
        continued_part = pending.part_text if pending is not None and result is not None else None
        if continued_part is not None and pending is not None:
            asking = next(
                (
                    m
                    for m in reversed(window.messages)
                    if m.role == "assistant" and m.request_id == pending.request_id
                ),
                None,
            )
            run.ctx = self._as_proposal(ctx, asking)
            if asking is None and window.taint.untrusted_content:
                # The asking turn has left the window: what it carried is in the window's own taint (its
                # summary's), which is taken instead — failing toward marking, never toward trusting.
                run.ctx = run.ctx.model_copy(update={"taint": _union(run.ctx.taint, window.taint)})
        if result is None:
            offering = self._offering(fold(message), window)
            if offering is not None:
                # A sentence the platform offered, sent back: a model wrote it, so it is treated as a model's
                # proposal (02 §3.3) and carries what the latest turn that offered it carried (05 §2.3).
                run.ctx = self._as_proposal(ctx, offering)
                run.reasons.append("offered_wording")
            result = await self._understanding.understand(ctx, message, window)
            if window.taint.untrusted_content and (
                result.standalone_text is not None or len(result.parts) >= 2
            ):
                # Text a model wrote after reading a document is acted on: the request starts tainted.
                run.ctx = run.ctx.model_copy(update={"taint": _union(run.taint, window.taint)})
        if result.fallback:
            run.reasons.append("fallback_intent")
        if result.degraded:
            run.reasons.append(DEGRADED_CLASSIFICATION)
        ctx2 = run.ctx

        hints = AskHints(
            locale=ctx.locale,
            intent_titles={i.intent_id: i.title for i in snapshot.intents_for(ctx.tenant_id)},
        )
        # Row 1 (a blocking flag on the whole message) is applied first, as for any request (WP-4.5).
        if len(result.parts) >= 2 and not has_blocking_flag(self._signals(result, [], None, ctx2, hints)):
            scope = _Scope(snapshot, window, views, types, when, hints)

            async def route_part(
                index: int, text: str, *, flagged: bool, user_text: str, claim: Claim
            ) -> RoutedPart:
                return await self._part(
                    scope, ctx2, index, text, flagged=flagged, user_text=user_text, claim=claim
                )

            compound = await route_compound(
                ctx2,
                message,
                result,
                window=window,
                route_part=route_part,
                guard=self._guard,
                max_parts=self._max_parts,
            )
            if compound.flagged:
                run.flags.append(SUSPECTED_INJECTION)
            if result.parts_dropped > 0:
                run.reasons.append(PARTS_DROPPED)
            return self._routed(
                compound.decision,
                run,
                pending,
                stale=window.pending_expired,
                keep=compound.pending,
                offered=compound.offered,
            )

        scope = _Scope(snapshot, window, views, types, when, hints)
        decision, keep = await self._decide(scope, ctx2, message, result, run.reasons, _alone)
        if keep is not None and continued_part is not None:
            # A continued part that asks again is still that part: the next reply continues it too.
            keep = keep.model_copy(update={"part_text": f"{continued_part}\n{message}"})
        return self._routed(
            decision,
            run,
            pending,
            stale=window.pending_expired,
            keep=keep,
            standalone=result.standalone_text if decision.execution_mode == "planned_multi_step" else None,
            answered=answered if decision.execution_mode == "planned_multi_step" else None,
            continued_part=continued_part,
        )

    # ------------------------------------------------------------------------- one request, or one part

    async def _decide(
        self,
        scope: "_Scope",
        ctx: RequestContext,
        message: str,
        result: IntentResult,
        reasons: list[str],
        claim: Claim,
    ) -> tuple[RoutingDecision, PendingClarification | None]:
        """From a classification to a decision (05 §4.1-§4.5): the path every request takes, a part of a
        compound request included. An intent that is not sure enough, or that the registry no longer has,
        goes straight to the table; an accepted one through discovery, lookups and the table."""
        plan_intent = self._intent(scope.snapshot, ctx, result)
        signals = self._signals(result, [], plan_intent, ctx, scope.hints)
        if not is_accepted(signals) or plan_intent is None:
            if is_unknown(signals) and not has_blocking_flag(signals):
                titles = await visible_titles(scope.snapshot, self._policy, ctx, limit=MAX_TITLES)
                catalogue = scope.hints.model_copy(update={"catalogue": titles})
                signals = signals.model_copy(update={"hints": catalogue})
            return select_execution_mode(self._safe(signals, plan_intent)), None
        return await self._accepted(
            scope.snapshot,
            ctx,
            message,
            scope.window,
            result,
            plan_intent,
            scope.views,
            scope.types,
            scope.when,
            scope.hints,
            reasons,
            claim,
        )

    async def _part(
        self,
        scope: "_Scope",
        ctx: RequestContext,
        index: int,
        text: str,
        *,
        flagged: bool,
        user_text: str,
        claim: Claim,
    ) -> RoutedPart:
        """One part of a compound request, routed as a request of its own (02 §8.7 step 2): classified by the
        same cascade with no conversation and no nested parts, its values kept only where the user wrote
        them, then `_decide` — discovery, lookups, the table, the refusal that is a decision — as the
        caller. Its reason codes (`fallback_intent`, `entity_lookup_failed`) are its own decision's."""
        result = await self._understanding.understand_part(ctx, text)
        if flagged:
            result = result.model_copy(update={"safety_flags": [*result.safety_flags, SUSPECTED_INJECTION]})
        result = ground_part_entities(
            result, self._intent(scope.snapshot, ctx, result), user_text, types=scope.types, when=scope.when
        )
        reasons: list[str] = ["fallback_intent"] if result.fallback else []
        if result.degraded:
            reasons.append(DEGRADED_CLASSIFICATION)
        decision, pending = await self._decide(scope, ctx, text, result, reasons, claim)
        if reasons:
            decision = decision.model_copy(update={"reason_codes": [*decision.reason_codes, *reasons]})
        if pending is not None:
            # The reply continues this part alone (02 §8.5): it is kept with the part's wording.
            pending = pending.model_copy(update={"part_text": text})
        return RoutedPart(map_part(index, text, decision), pending)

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
        reasons: list[str],
        claim: Claim,
    ) -> tuple[RoutingDecision, PendingClarification | None]:
        if intent.strategy == "plan":
            # A plan intent's values are what the user said, this message and their earlier ones (05 §5.1).
            turns = list(reversed(user_turns(window)))
            result = result.model_copy(
                update={
                    "entities": collect_plan_values(intent, result.entities, turns, types=types, when=when)
                }
            )
        source = Source.of_intent(intent, result.entities, message)
        found = await discover(snapshot, self._policy, ctx, source)
        mentions = dict(result.unresolved_mentions)
        unsearched: set[str] = set()
        if any(c.authorized for c in found):
            # At most three lookups per request (05 §4.5): all of them for a single request, a part's share
            # of them for a part of a compound one.
            wanted = searchable(result, intent, views)
            limit = await claim(len(wanted))
            resolution = await resolve_lookups(result, intent, views, self._entities, ctx, limit=limit)
            result = resolution.result
            mentions.update(resolution.mentions)
            # A mention the request's three lookups did not reach was not searched: it is asked for as a
            # missing input, never reported as not found (05 §4.3, §4.5). No mention to quote back.
            unsearched = {name for name, _, _, _ in wanted[max(limit, 0) :]}
            if resolution.failed:
                reasons.append("entity_lookup_failed")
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
            hints=self._hints(ctx, intent, views, result, mentions, hints, unsearched=unsearched),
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

    @staticmethod
    def _offering(folded: str, window: ConversationContext) -> ContextMessage | None:
        """The latest assistant turn of the window that offered this wording (`content_meta.offered`): any
        turn the window holds, not only the previous one — a button that sends an older offer is the same
        offer (05 §2.3). None when no turn offered it."""
        if folded not in window.offered:
            return None
        return next(
            (m for m in reversed(window.messages) if m.role == "assistant" and folded in m.offered), None
        )

    @staticmethod
    def _as_proposal(ctx: RequestContext, turn: ContextMessage | None) -> RequestContext:
        """A request whose wording a model chose — offered wording sent back, the reply to a part's question:
        origin `proposal` (02 §3.3), with the taint of the turn that offered or asked (05 §2.3)."""
        taint = ctx.taint
        if turn is not None and turn.tainted and ctx.conversation_id is not None:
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

    def _rules_for(self, ctx: RequestContext, snapshot: RegistrySnapshot) -> RuleClassifier:
        key = (ctx.tenant_id, snapshot.revision)
        found = self._rules.get(key)
        if found is None:
            for stale in [k for k in self._rules if k[0] == ctx.tenant_id]:
                del self._rules[stale]
            found = self._rules[key] = RuleClassifier(snapshot.intents_for(ctx.tenant_id))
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
        *,
        unsearched: set[str] | frozenset[str] = frozenset(),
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
                # A lookup mention that was not searched is not among them: without a mention to quote, the
                # question is the entity's own (`decision_table._question`).
                "mentions": {
                    name: raw
                    for name, raw in {**mentions, **result.unresolved_mentions}.items()
                    if name not in unsearched
                },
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
        """The reply to the question the conversation is waiting on (02 §8.5, 05 §4.3 "A reply is a reply"),
        for every pending question: it does not look like several requests (the compound hint); the rules
        find no intent in it but the pending one; and it is an option by its label or its position, or the
        missing values extracted with at most `PENDING_REPLY_EXTRA_WORDS` words of the reply outside what the
        extractors took, or — for a `lookup` entity — the whole reply as the mention. `None` when it is not an
        answer: the message is then an ordinary one, classified from scratch."""
        if pending.intent is None:
            return None
        intent = next((i for i in snapshot.intents_for(ctx.tenant_id) if i.intent_id == pending.intent), None)
        if intent is None:
            return None
        folded = fold(message)
        if compound_hint(folded):
            return None
        if any(c.intent_id != pending.intent for c in self._rules_for(ctx, snapshot).match(folded)):
            return None  # a request of its own, whatever values it happens to hold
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
            if found.entities and not unresolved:
                taken = [v.raw for name, v in found.entities.items() if name in {w.name for w in rest}]
                if _other_words(folded, taken) > PENDING_REPLY_EXTRA_WORDS:
                    return None  # a sentence that holds the value, not an answer to the question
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
        standalone: str | None = None,
        answered: str | None = None,
        continued_part: str | None = None,
    ) -> Routed:
        """`waiting` is the clarification the conversation was waiting on when the message arrived: whatever
        happens, it is used up — replaced by `keep` when this message asks a new question, else dropped.
        `standalone` is the classifier's stand-alone wording, and `answered` the request whose clarification
        this message answered, both handed on for the planner's goal only."""
        codes = list(dict.fromkeys([*decision.reason_codes, *run.reasons]))
        decision = decision.model_copy(update={"reason_codes": codes})
        if run.flags:
            # What routing added to the request's safety flags (a flagged part): codes only, never text.
            _log.info("request.flagged", request_id=run.ctx.request_id, safety_flags=sorted(set(run.flags)))
        return Routed(
            decision=decision,
            origin=run.ctx.origin,
            taint=run.ctx.taint,
            pending=keep,
            clear_pending=(waiting is not None or stale) and keep is None,
            offered=offered or [],
            standalone_text=standalone,
            answered_request_id=answered,
            continued_part=continued_part,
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
            parts=[(p.index, p.status, p.reason) for p in decision.parts],
        )
