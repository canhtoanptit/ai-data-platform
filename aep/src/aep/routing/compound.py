"""Compound requests (02 §8.7, 05 §4.6): a message that holds several requests has each part routed as a
request of its own, and the message as a whole is answered by the parts that can run.

`route_compound` takes the classifier's `parts` (two or more, already cleaned as a request's text is) and, in
message order:

1. every part goes through the `TextGuard` first: one it blocks is `refused` with the decision row 1 of the
   table gives any blocked request (`guard.blocked`) and is never classified; one it flags is used and
   `suspected_injection` is recorded;
2. with `routing.compound_requests: ask` no part is routed: each is `deferred` (`own_request`) with no
   decision — nothing classified, looked up or asked of policy;
3. a part beyond the limit — `AEP_COMPOUND_MAX_PARTS`, and never more than the request's budget has tasks
   for (`max_tasks`, four times `max_parallel_tasks`) — is `deferred` (`too_many_parts`), a part that needs
   the one before it `deferred` (`depends_on_previous`); neither is classified;
4. every other part is routed by `route_part` — the routing service's own path for a single request:
   classified with `allow_parts=False` and no conversation, its values grounded in the user's own words
   (`ground_part_entities`), then discovery, lookups, the decision table and the refusal-is-a-decision rule,
   as the caller. The parts are routed in one task group: the first error cancels the others and is raised
   as it was. The request's three lookups (05 §4.5) are handed out in part order (`LookupShare`), so which
   part got them does not depend on which classification returned first;
5. each decision is mapped to a status (`map_part`, the table of 02 §8.7).

The outcome: a refusal (`guard.blocked`) when the guard blocked every part; the one-at-a-time clarification
when the tenant asks for it or no part can run — with the parts filled, nothing kept for the reply, and every
part the guard did not block offered; else a `compound` decision, the first `needs_input` part that names a
capability as the pending clarification (with the part's wording as `part_text`, stored by the request
service once the run has started), and the wording of every deferred part offered (`content_meta.offered`,
05 §2.3). Either way the fields of a single request are empty and the reason code is `compound_request`,
followed by `degraded_classification` when any part's decision holds it — the top level of the answer then
carries the warning too (02 §5.2).

A part is a request: nothing here classifies, authorises or resolves anything itself. This module never
imports `planning` or `orchestration`; what runs is the request service's to compose (05 §1).
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol

from aep.common.ports import TextGuard
from aep.common.routing_types import (
    AskHints,
    EntityOption,
    EntityValue,
    IntentResult,
    PartRouting,
    PendingClarification,
    RoutingDecision,
    RoutingSignals,
)
from aep.common.text import fold
from aep.common.types import JsonValue, RequestContext
from aep.intent.entities import EntityTypes, Slot, When, extract
from aep.intent.text import Folded
from aep.intent.thresholds import CLASSIFIER_VERSION
from aep.memory.context_window import ConversationContext
from aep.registry.views import IntentView
from aep.routing import clarification as ask
from aep.routing.decision_table import select_execution_mode
from aep.routing.plan_values import user_words
from aep.routing.thresholds import DECISION_TABLE_VERSION, MAX_LOOKUPS

__all__ = [
    "COMPOUND_REQUEST",
    "DEGRADED_CLASSIFICATION",
    "PARTS_DROPPED",
    "CompoundRouting",
    "LookupShare",
    "PartRouter",
    "RoutedPart",
    "deferred_wording",
    "ground_part_entities",
    "map_part",
    "part_limit",
    "route_compound",
    "users_span",
]

COMPOUND_REQUEST: Final = "compound_request"
SUSPECTED_INJECTION: Final = "suspected_injection"  # advisory (02 §20.3): recorded, and the part runs
# 02 §8.4: the classifier answered without its model (05 §3.5); a part's, joined into the message's.
DEGRADED_CLASSIFICATION: Final = "degraded_classification"
# 02 §8.4: the model named more parts than the classifier keeps (`IntentResult.parts_dropped`).
PARTS_DROPPED: Final = "parts_dropped"
# The blocking flag of row 1 (`aep.routing.thresholds.BLOCKING_SAFETY_FLAGS`): what a blocked part is routed
# with, so its refusal is the one a blocked request gets.
_BLOCKED: Final = "blocked"
_PROBE: Final = "value"  # the one slot a grounding extraction fills

PartStatus = Literal["run", "needs_input", "deferred", "refused"]
DeferredReason = Literal["own_request", "depends_on_previous", "too_many_parts"]

# 02 §8.7, step 2: a part's own decision, as a status of the compound request.
_STATUS_OF: Final[Mapping[str, tuple[PartStatus, DeferredReason | None]]] = {
    "direct_tool": ("run", None),
    "retrieval": ("run", None),
    "single_agent": ("run", None),
    "clarify": ("needs_input", None),
    "workflow": ("deferred", "own_request"),
    "planned_multi_step": ("deferred", "own_request"),
    "refuse_or_escalate": ("refused", None),
}


def map_part(index: int, text: str, decision: RoutingDecision) -> PartRouting:
    """A part's decision as its status in the compound request (02 §8.7): a read runs; a question is asked; a
    governed action, a workflow or a plan is not started — it is its own request; a refusal is a refusal. A
    part is classified with `allow_parts=False`, so its decision is never `compound` itself."""
    mapped = _STATUS_OF.get(decision.execution_mode)
    if mapped is None:
        raise ValueError(f"a part's decision cannot be {decision.execution_mode!r}")
    status, reason = mapped
    return PartRouting(index=index, text=text, status=status, reason=reason, decision=decision)


def deferred_wording(parts: Sequence[PartRouting]) -> list[str]:
    """The folded wording of every deferred part: what the answer offers the user to send on its own, and so
    what a later message equal to one of them is recognised by (`content_meta.offered`, 05 §2.3). Routing
    hands it over with the decision; the finalizer writes it from the stored decision."""
    return [fold(part.text) for part in parts if part.status == "deferred"]


# ------------------------------------------------------------------------------------------- grounding


def _found(text: str, type_id: str, types: EntityTypes, when: When) -> list[JsonValue]:
    """Every distinct value the type's extractor finds in `text`, in order (at most five, as a `many` entity
    keeps): the values the user wrote."""
    got = extract(text, [Slot(_PROBE, type_id, True, True)], types, when).entities.get(_PROBE)
    if got is None:
        return []
    return list(got.value) if isinstance(got.value, list) else [got.value]


def _kept_items(entity: EntityValue, present: Sequence[JsonValue]) -> EntityValue | None:
    """A `many` entity with only the items the user wrote; None when none is."""
    assert isinstance(entity.value, list)
    items = list(entity.value)
    kept = [item for item in items if item in present]
    if not kept:
        return None
    if len(kept) == len(items):
        return entity
    spans = entity.raw.split(", ")
    raws = (
        [span for item, span in zip(items, spans, strict=True) if item in present]
        if len(spans) == len(items)
        else [str(item) for item in kept]
    )
    return entity.model_copy(update={"value": kept, "raw": ", ".join(raws)})


def _bounded(folded: str, start: int, end: int) -> bool:
    """`folded[start:end]` stands as whole words: at the start or end of the text, or next to a character
    that is neither a letter nor a digit (02 §8.7 step 3)."""
    return (start == 0 or not folded[start - 1].isalnum()) and (
        end == len(folded) or not folded[end].isalnum()
    )


def users_span(mention: str, user_text: str) -> str | None:
    """Where the user wrote `mention`, as whole words of the folded text, in the user's own spelling — the
    span of their message (or of one of their earlier turns, one per line of `user_text`) behind the match, as
    `ModelClassifier` recovers an entity's span. None when the user did not write it: "Stone" is not in
    "milestones"."""
    wanted = fold(mention)
    if not wanted:
        return None
    for line in user_text.split("\n"):
        written = Folded.of(line)
        at = written.folded.find(wanted)
        while at != -1:
            if _bounded(written.folded, at, at + len(wanted)):
                return written.original_span(at, at + len(wanted))
            at = written.folded.find(wanted, at + 1)
    return None


def ground_part_entities(
    part_result: IntentResult,
    intent_spec: IntentView | None,
    user_text: str,
    *,
    types: EntityTypes,
    when: When,
) -> IntentResult:
    """A part's values, kept only where the user wrote them (02 §8.7 step 3, 05 §4.6). The part's wording is
    a model's; the values are the user's. `user_text` is the message and the user's own earlier turns
    (`routing.plan_values.user_words`).

    - Each entity value the part produced is kept only if the same extractor — its type's — finds that value
      in `user_text`; for a `many` entity, the items it finds.
    - An ambiguity keeps the options the extractor finds there, when two or more remain.
    - A mention that was not resolved — a `lookup` entity's, which routing would search, and any other, which
      a question would quote back — is kept only if its folded text occurs in the folded `user_text` as
      whole words, and it becomes the user's own span (`users_span`): a search is never run on, and a
      question never quotes, words the user did not write, or the model's spelling of words they did.

    What is dropped is treated as not given: a required entity becomes a question (row 6)."""
    slots = {} if intent_spec is None else {e.name: e for e in intent_spec.entities}
    seen: dict[str, list[JsonValue]] = {}

    def present(type_id: str) -> list[JsonValue]:
        if type_id not in seen:
            seen[type_id] = _found(user_text, type_id, types, when)
        return seen[type_id]

    entities: dict[str, EntityValue] = {}
    for name, entity in part_result.entities.items():
        if isinstance(entity.value, list):
            kept = _kept_items(entity, present(entity.type))
            if kept is not None:
                entities[name] = kept
        elif entity.value in present(entity.type):
            entities[name] = entity
    ambiguous: dict[str, list[EntityOption]] = {}
    for name, options in part_result.ambiguous_mentions.items():
        slot = slots.get(name)
        if slot is None:
            continue
        found = present(slot.type)
        remaining = [option for option in options if option.value in found]
        if len(remaining) >= 2:
            ambiguous[name] = remaining
    unresolved = {
        name: span
        for name, raw in part_result.unresolved_mentions.items()
        if (span := users_span(raw, user_text)) is not None
    }
    return part_result.model_copy(
        update={"entities": entities, "ambiguous_mentions": ambiguous, "unresolved_mentions": unresolved}
    )


# -------------------------------------------------------------------------------------------- lookups


class LookupShare:
    """The request's lookups (05 §4.5: at most three, every part together), handed out in part order. A part
    claims the searches it wants once every part before it has claimed or finished, so the parts can be routed
    concurrently and still the first parts' lookups are the ones that run."""

    def __init__(self, limit: int, order: Sequence[int]) -> None:
        self._left = max(limit, 0)
        self._order = list(order)
        self._settled = {key: asyncio.Event() for key in self._order}
        self._stopped = False

    def claim_for(self, key: int) -> Callable[[int], Awaitable[int]]:
        async def claim(wanted: int) -> int:
            for earlier in self._order[: self._order.index(key)]:
                await self._settled[earlier].wait()
            # After another part's routing failed the request is over: nothing more is looked up for it.
            granted = 0 if self._stopped else min(max(wanted, 0), self._left)
            self._left -= granted
            self._settled[key].set()
            return granted

        return claim

    def done(self, key: int) -> None:
        """The part will claim nothing (it was settled before a lookup, or it failed): the next may go on."""
        self._settled[key].set()

    def stop(self) -> None:
        """A part's routing failed: every later claim is granted nothing, whichever part makes it."""
        self._stopped = True
        for settled in self._settled.values():
            settled.set()


# ------------------------------------------------------------------------------------------- routing


@dataclass(frozen=True)
class RoutedPart:
    """What routing one part came to: its routing, and — for a question about a value of its intent — the
    pending clarification a reply would continue (02 §8.5)."""

    routing: PartRouting
    pending: PendingClarification | None = None


class PartRouter(Protocol):
    """The single-request path for one part (`RoutingService._part`): `index`, the part's text, whether the
    guard flagged it, the user's own words it is grounded in, and its claim on the request's lookups."""

    async def __call__(
        self,
        index: int,
        text: str,
        *,
        flagged: bool,
        user_text: str,
        claim: Callable[[int], Awaitable[int]],
    ) -> RoutedPart: ...


@dataclass(frozen=True)
class CompoundRouting:
    """`route_compound`'s answer: the decision, and what the decision does not carry — the pending
    clarification to keep once the run has started, the wording the answer offers (folded), and whether a part
    was flagged (`suspected_injection` on the request)."""

    decision: RoutingDecision
    pending: PendingClarification | None = None
    offered: list[str] = field(default_factory=list)
    flagged: bool = False


def _empty_single(
    mode: Literal["compound", "clarify", "refuse_or_escalate"], parts: list[PartRouting], **fields: object
) -> RoutingDecision:
    """02 §8.7 step 4: the fields that describe a single request are empty; each part's own values are in its
    decision. The reason code `compound_request`, then `degraded_classification` when a part's own decision
    holds it: the one place the parts' code is joined into the message's, so that the answer's top level
    carries the warning as its parts do (02 §5.2)."""
    degraded = any(
        p.decision is not None and DEGRADED_CLASSIFICATION in p.decision.reason_codes for p in parts
    )
    return RoutingDecision.model_validate(
        {
            "execution_mode": mode,
            "intent": None,
            "intent_confidence": 0.0,
            "entities": {},
            "capability": None,
            "capability_version": None,
            "candidates": [],
            "planner_required": False,
            "approval_required": False,
            "reason_codes": [COMPOUND_REQUEST, *([DEGRADED_CLASSIFICATION] if degraded else [])],
            "parts": parts,
            "decision_table_version": DECISION_TABLE_VERSION,
            **fields,
        }
    )


def blocked_part(ctx: RequestContext) -> RoutingDecision:
    """A part the guard blocked: row 1 of the table, as for any blocked request (`guard.blocked`,
    `safety_block`, the refusal text a blocked message gets) — built by the table from a result that carries
    the blocking flag and nothing else, because the part was never classified."""
    signals = RoutingSignals(
        intent=IntentResult(
            candidates=[],
            entities={},
            language=ctx.locale.split("-")[0].lower(),
            safety_flags=[_BLOCKED],
            classifier="guard",
            classifier_version=CLASSIFIER_VERSION,
        ),
        candidates=[],
        strategy="single",
        planning_enabled=ctx.tenant_settings.planning.enabled,
        hints=AskHints(locale=ctx.locale),
    )
    return select_execution_mode(signals)


def part_limit(ctx: RequestContext, max_parts: int) -> int:
    """How many parts are routed (02 §8.7 step 1): `AEP_COMPOUND_MAX_PARTS`, and never more than the
    request's budget has tasks for — `max_tasks`, and four times `max_parallel_tasks` (check 10 of 02 §9.3) —
    since every routed part may become a task of the plan."""
    budget = ctx.budget
    return min(max_parts, budget.max_tasks, 4 * budget.max_parallel_tasks)


def _first_error(group: BaseExceptionGroup[BaseException]) -> BaseException:
    """The error that stopped the parts: the first that is not a cancellation — a cancellation only when the
    request itself was cancelled."""
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            return _first_error(error)
        if not isinstance(error, asyncio.CancelledError):
            return error
    return group.exceptions[0]


async def route_compound(
    ctx: RequestContext,
    message: str,
    result: IntentResult,
    *,
    window: ConversationContext,
    route_part: PartRouter,
    guard: TextGuard,
    max_parts: int,
    lookups: int = MAX_LOOKUPS,
) -> CompoundRouting:
    """The parts of `result` (two or more) routed, and the outcome (see the module). `message` and `window`
    give the user's own words the parts are grounded in; `route_part` is the routing service's single-request
    path for one part."""
    user_text = user_words(message, window)
    limit = part_limit(ctx, max_parts)
    one_at_a_time = ctx.tenant_settings.routing.compound_requests == "ask"
    routed: dict[int, PartRouting] = {}
    pending: dict[int, PendingClarification] = {}
    to_route: list[tuple[int, str, bool]] = []
    blocked: set[int] = set()
    flagged = False
    for index, part in enumerate(result.parts, start=1):
        # The guard first, in every mode (05 §4.6): a blocked part is refused wherever it stands.
        verdict = guard.check(part.text, ctx)
        if verdict == "block":
            routed[index] = PartRouting(
                index=index, text=part.text, status="refused", decision=blocked_part(ctx)
            )
            blocked.add(index)
            continue
        flagged = flagged or verdict == "flag"
        if one_at_a_time:
            # Listed, not routed: the user is only told to send it on its own (02 §8.7 step 1).
            routed[index] = PartRouting(index=index, text=part.text, status="deferred", reason="own_request")
            continue
        if index > limit:
            routed[index] = PartRouting(
                index=index, text=part.text, status="deferred", reason="too_many_parts"
            )
            continue
        if part.depends_on_previous:
            routed[index] = PartRouting(
                index=index, text=part.text, status="deferred", reason="depends_on_previous"
            )
            continue
        to_route.append((index, part.text, verdict == "flag"))

    share = LookupShare(lookups, [index for index, _, _ in to_route])

    async def one(index: int, text: str, flag: bool) -> RoutedPart:
        try:
            return await route_part(
                index, text, flagged=flag, user_text=user_text, claim=share.claim_for(index)
            )
        except BaseException:
            share.stop()
            raise
        finally:
            share.done(index)

    tasks: list[asyncio.Task[RoutedPart]] = []
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(index, text, flag)) for index, text, flag in to_route]
    except BaseExceptionGroup as failed:
        # One part's routing failed — the request's budget spent by a classification, a defect: the others
        # were cancelled with it, and the error is the request's, raised as it was (05 §4.6).
        raise _first_error(failed) from None
    for task in tasks:
        answer = task.result()
        routed[answer.routing.index] = answer.routing
        if answer.pending is not None:
            pending[answer.routing.index] = answer.pending
    parts = [routed[index] for index in range(1, len(result.parts) + 1)]

    if len(blocked) == len(parts):
        # metric: aep_compound_requests_total{handling="refused", parts=len(parts)} (WP-7.1)
        # Nothing the user may send: refused as row 1 refuses a blocked message (02 §8.7 step 4).
        refusal = blocked_part(ctx).refusal
        return CompoundRouting(_empty_single("refuse_or_escalate", parts, refusal=refusal), None, [], flagged)
    if one_at_a_time or all(p.status != "run" for p in parts):
        # metric: aep_compound_requests_total{handling="asked", parts=len(parts)} (WP-7.1)
        # Each option is a complete request the user can send; nothing is kept for the reply, and nothing the
        # guard blocked is handed back (02 §8.7 step 7).
        texts = [part.text for part in parts if part.index not in blocked]
        decision = _empty_single("clarify", parts, clarification=ask.one_at_a_time(texts, ctx.locale))
        return CompoundRouting(decision, None, [fold(text) for text in texts], flagged)
    # metric: aep_compound_requests_total{handling="answered", parts=len(parts)} (WP-7.1)
    kept = next(
        (
            pending[p.index]
            for p in parts
            if p.status == "needs_input"
            and p.decision is not None
            and p.decision.capability is not None
            and p.index in pending
        ),
        None,
    )
    return CompoundRouting(_empty_single("compound", parts), kept, deferred_wording(parts), flagged)
