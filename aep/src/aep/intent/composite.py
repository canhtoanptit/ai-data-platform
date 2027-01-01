"""The cascade (05 §3.5): rules, then similarity, then the model — each stage only when the one before could
not settle the message.

    rules      patterns and exact examples; no model, no embedding. One intent at 0.95 with every required
               entity settled is the answer, and is returned at once — unless the message looks like several
               requests (the compound hint), when the model is asked whether it is.
    similarity one embedding call; selects the model's candidates, and — only for a tenant that turned
               `routing.similarity_fast_accept` on — may settle a message whose nearest examples agree.
    model      chooses among the candidates and copies out entity spans; may split the message into parts.

A fast path's answer stands when the model, asked only to look for parts, finds none: its opinion of the
*intent* is not consulted for a message the rules had settled. When the model is unavailable the fast path's
answer is returned with `degraded = True`; with no fast path, the rules' candidates, else the examples'
if they
agree, else nothing.

`T_HIGH` and `T_LOW` are constructor arguments: this package may not import `aep.routing`, so the composition
root passes the routing constants in.
"""

from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import structlog

from aep.common.errors import PlatformError
from aep.common.routing_types import IntentCandidate, IntentResult
from aep.common.types import RequestContext
from aep.intent.calls import call_context
from aep.intent.compound import compound_hint
from aep.intent.entities import EntityTypes, Extraction, Slot, When, extract, is_settled
from aep.intent.examples import ExampleIndexes, NearestResult
from aep.intent.model_classifier import ModelClassifier
from aep.intent.ports import HistoryTurn
from aep.intent.rules import RuleClassifier
from aep.intent.text import Folded
from aep.intent.thresholds import (
    CLASSIFIER_VERSION,
    DEFAULT_T_HIGH,
    DEFAULT_T_LOW,
    EXAMPLE_ACCEPT_CONFIDENCE,
)
from aep.models.ports import ModelGateway
from aep.registry.views import CapabilityView, EntityTypeView, IntentView

_log = structlog.get_logger(__name__)

# What an unavailable classifier model is: it did not answer, so the cascade goes on without it. A model
# the tenant's data policy keeps the message from, and one that answered twice in the wrong shape, are the
# same to a caller (05 §3.5). `budget.exhausted` is not on the list: that is the request's own failure.
_UNAVAILABLE = frozenset(
    {"model.unavailable", "model.rate_limited", "model.policy_violation", "model.output_invalid"}
)
_KEEP_PER_TENANT = 2
_FALLBACK_TYPES = frozenset({"retrieval", "agent"})
_EXTRACT_FOR = 3  # the entities of this many top candidates are extracted
_Found = Callable[[Sequence[IntentCandidate]], Extraction]  # the entities of a set of candidates


@dataclass(frozen=True)
class _Compiled:
    """What is built once per tenant and registry revision: the rules' patterns and the extractors."""

    rules: RuleClassifier
    types: EntityTypes
    intents: dict[str, IntentView]


class CompositeClassifier:
    def __init__(
        self,
        gateway: ModelGateway,
        examples: ExampleIndexes,
        model: ModelClassifier,
        *,
        t_high: float = DEFAULT_T_HIGH,
        t_low: float = DEFAULT_T_LOW,
    ) -> None:
        self._gateway = gateway
        self._examples = examples
        self._model = model
        self._t_high = t_high
        self._t_low = t_low
        self._compiled: OrderedDict[tuple[str, int], _Compiled] = OrderedDict()

    # --------------------------------------------------------------------------------------- the registry

    def _compiled_for(
        self,
        ctx: RequestContext,
        intents: Sequence[IntentView],
        entity_types: Mapping[str, EntityTypeView],
    ) -> _Compiled:
        key = (ctx.tenant_id, ctx.registry_revision)
        found = self._compiled.get(key)
        if found is None:
            found = _Compiled(
                RuleClassifier(intents), EntityTypes(entity_types), {i.intent_id: i for i in intents}
            )
            self._compiled[key] = found
            mine = sorted((k for k in self._compiled if k[0] == ctx.tenant_id), key=lambda k: k[1])
            for stale in mine[:-_KEEP_PER_TENANT]:
                del self._compiled[stale]
        else:
            self._compiled.move_to_end(key)
        return found

    # ------------------------------------------------------------------------------------------ the cascade

    async def classify(
        self,
        text: str,
        ctx: RequestContext,
        candidates: Sequence[IntentView],
        *,
        entity_types: Mapping[str, EntityTypeView] | None = None,
        capabilities: Mapping[str, CapabilityView] | None = None,
        history: Sequence[HistoryTurn] = (),
        allow_parts: bool = True,
    ) -> IntentResult:
        language = ctx.locale.split("-")[0].lower()
        if not candidates:
            return self._result([], "rules", Extraction(), language)
        compiled = self._compiled_for(ctx, candidates, entity_types or {})
        folded = Folded.of(text)
        when = When(ctx.received_at, ctx.timezone, ctx.locale)
        rule_candidates = compiled.rules.match(folded.folded)
        compound = allow_parts and compound_hint(folded.folded)

        def found_for(cands: Sequence[IntentCandidate]) -> Extraction:
            return self._extraction(compiled, cands, text, folded, when)

        fast: IntentResult | None = None
        if len(rule_candidates) == 1 and rule_candidates[0].confidence >= self._t_high:
            extraction = found_for(rule_candidates)
            if self._settled(compiled, rule_candidates[0].intent_id, extraction):
                fast = self._result(rule_candidates, "rules", extraction, language)
        if fast is not None and not compound:
            return fast

        # The rules did not settle it (or the message may be several requests): similarity, one
        # embedding call.
        index = self._examples.for_revision(ctx.tenant_id, ctx.registry_revision, candidates)
        near = await index.nearest(text, self._gateway, call_context(ctx, "intent"))
        if fast is None and ctx.tenant_settings.routing.similarity_fast_accept and near is not None:
            agreed = near.unanimous()
            if agreed is not None and agreed in compiled.intents:
                guess = [IntentCandidate(intent_id=agreed, confidence=EXAMPLE_ACCEPT_CONFIDENCE)]
                extraction = found_for(guess)
                if self._settled(compiled, agreed, extraction):
                    fast = self._result(guess, "example", extraction, language)
        if fast is not None and not compound:
            return fast

        try:
            model = await self._model.classify(
                text,
                ctx,
                candidates,
                entity_types=entity_types,
                types=compiled.types,
                rule_ids=[c.intent_id for c in rule_candidates],
                nearest=near,
                history=history,
                allow_parts=allow_parts,
            )
        except PlatformError as exc:
            if exc.code not in _UNAVAILABLE:
                raise
            _log.warning("intent.model_unavailable", code=exc.code)
            return self._degraded(fast, rule_candidates, near, found_for, language)

        if fast is not None and len(model.parts) < 2:
            # The model was asked one thing — is this several requests? — and said no.
            return fast.model_copy(
                update={
                    "standalone_text": model.standalone_text,
                    "safety_flags": list(model.safety_flags),
                    "language": model.language,
                }
            )
        return self._merge(compiled, model, rule_candidates, found_for, candidates, capabilities, ctx)

    # ------------------------------------------------------------------------------------------- the pieces

    def _extraction(
        self,
        compiled: _Compiled,
        cands: Sequence[IntentCandidate],
        text: str,
        folded: Folded,
        when: When,
    ) -> Extraction:
        merged = Extraction()
        for candidate in list(cands)[:_EXTRACT_FOR]:
            intent = compiled.intents.get(candidate.intent_id)
            if intent is None:
                continue
            slots = [Slot.of(e) for e in intent.entities if e.name not in merged.entities]
            one = extract(text, slots, compiled.types, when, folded=folded)
            merged.entities.update(one.entities)
            for name, value in one.unresolved.items():
                merged.unresolved.setdefault(name, value)
            for name, options in one.ambiguous.items():
                merged.ambiguous.setdefault(name, options)
        return merged

    @staticmethod
    def _settled(compiled: _Compiled, intent_id: str, extraction: Extraction) -> bool:
        intent = compiled.intents[intent_id]
        return all(is_settled(Slot.of(e), extraction, compiled.types) for e in intent.entities if e.required)

    @staticmethod
    def _result(
        cands: Sequence[IntentCandidate],
        classifier: str,
        extraction: Extraction,
        language: str,
        *,
        degraded: bool = False,
        fallback: bool = False,
    ) -> IntentResult:
        return IntentResult(
            candidates=sorted(cands, key=lambda c: (-c.confidence, c.intent_id)),
            entities=extraction.entities,
            unresolved_mentions=extraction.unresolved,
            ambiguous_mentions=extraction.ambiguous,
            language=language,
            classifier=classifier,
            classifier_version=CLASSIFIER_VERSION,
            degraded=degraded,
            fallback=fallback,
        )

    def _degraded(
        self,
        fast: IntentResult | None,
        rule_candidates: Sequence[IntentCandidate],
        near: NearestResult | None,
        found_for: _Found,
        language: str,
    ) -> IntentResult:
        if fast is not None:
            return fast.model_copy(update={"degraded": True})
        if rule_candidates:
            return self._result(rule_candidates, "rules", found_for(rule_candidates), language, degraded=True)
        agreed = None if near is None else near.degraded_intent()
        if agreed is not None:
            guess = [IntentCandidate(intent_id=agreed, confidence=self._t_high)]
            return self._result(guess, "example", found_for(guess), language, degraded=True)
        return self._result([], "rules", Extraction(), language, degraded=True)

    def _merge(
        self,
        compiled: _Compiled,
        model: IntentResult,
        rule_candidates: Sequence[IntentCandidate],
        found_for: _Found,
        intents: Sequence[IntentView],
        capabilities: Mapping[str, CapabilityView] | None,
        ctx: RequestContext,
    ) -> IntentResult:
        # What the extractors found wins; the model's spans fill the names still missing.
        extraction = found_for(model.candidates)
        for name, value in model.entities.items():
            if name not in extraction.entities and name not in extraction.ambiguous:
                extraction.entities[name] = value
        for name, options in model.ambiguous_mentions.items():
            if name not in extraction.entities:
                extraction.ambiguous.setdefault(name, options)
        for name, mention in model.unresolved_mentions.items():
            if name not in extraction.entities:
                extraction.unresolved.setdefault(name, mention)
        for name in extraction.entities:
            extraction.unresolved.pop(name, None)
            extraction.ambiguous.pop(name, None)
        contributed = {c.intent_id for c in rule_candidates} & {c.intent_id for c in model.candidates}
        merged = model.model_copy(
            update={
                "entities": extraction.entities,
                "unresolved_mentions": extraction.unresolved,
                "ambiguous_mentions": extraction.ambiguous,
                "classifier": "rules+llm" if contributed else "llm",
            }
        )
        if all(c.confidence < self._t_low for c in merged.candidates) and not merged.safety_flags:
            fallback = self._fallback(ctx, compiled, capabilities)
            if fallback is not None:
                guess = [IntentCandidate(intent_id=fallback, confidence=self._t_high)]
                return merged.model_copy(
                    update={
                        "candidates": guess,
                        "fallback": True,
                        **_entity_fields(found_for(guess)),
                    }
                )
        return merged

    def _fallback(
        self, ctx: RequestContext, compiled: _Compiled, capabilities: Mapping[str, CapabilityView] | None
    ) -> str | None:
        """The tenant's fallback intent if it can be used. Only what this package can see is checked — the
        intent is enabled, `single`, and its primary capability reads and does not write; routing's ordinary
        authorisation check (decision table row 5) does the rest."""
        wanted = ctx.tenant_settings.routing.fallback_intent
        if wanted is None:
            return None
        intent = compiled.intents.get(wanted)
        primary = (
            capabilities.get(intent.capabilities[0])
            if intent and intent.capabilities and capabilities
            else None
        )
        if (
            intent is None
            or intent.strategy != "single"
            or primary is None
            or primary.execution_type not in _FALLBACK_TYPES
            or primary.side_effect
        ):
            _log.warning("intent.fallback_unusable", tenant_id=ctx.tenant_id, intent_id=wanted)
            return None
        return wanted


def _entity_fields(extraction: Extraction) -> dict[str, object]:
    return {
        "entities": extraction.entities,
        "unresolved_mentions": extraction.unresolved,
        "ambiguous_mentions": extraction.ambiguous,
    }
