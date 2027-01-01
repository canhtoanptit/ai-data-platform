"""Resolving `lookup` entities (05 §4.5): values that live in a system of record are looked up here, not in
`aep.intent`, because a lookup is an execution and must pass policy, tenant isolation and audit as any other.

It runs between discovery and selection, only for an accepted intent with at least one authorised candidate.
At most three lookups per request, run together, each under two seconds; a timeout, a denial, a tool failure
or a malformed answer is `NotFound(failed=True)` — the user is told nothing was found, never why (a caller who
may not search an entity space learns only that nothing was found) — and the decision gains the reason code
`entity_lookup_failed`. `NullEntityResolver` is registered until WP-3.3's resolver, which searches through the
invoker as the caller, replaces it.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

import structlog

from aep.common.entities import LookupEntitySpec
from aep.common.ports import Ambiguous, EntityResolver, NotFound, Resolved
from aep.common.routing_types import EntityValue, IntentResult
from aep.common.types import RequestContext
from aep.observability import counters
from aep.registry.views import EntityTypeView, IntentView
from aep.routing.thresholds import LOOKUP_QUERY_CHARACTERS, LOOKUP_TIMEOUT_SECONDS, MAX_LOOKUPS

_log = structlog.get_logger(__name__)

LOOKUPS_COUNTER: Final = "aep_entity_lookups_total"


class NullEntityResolver:
    """Everything is `NotFound` (not failed): no search can run until WP-3.3 builds the invoker. Not a skipped
    check — a mention nobody could settle is asked about."""

    async def resolve(
        self, entity_type: LookupEntitySpec, raw: str, ctx: RequestContext
    ) -> Resolved | Ambiguous | NotFound:
        return NotFound()


@dataclass(frozen=True)
class Resolution:
    result: IntentResult
    mentions: Mapping[str, str] = field(default_factory=dict)  # the words of each mention that was searched
    failed: bool = False  # at least one search itself failed: the reason code `entity_lookup_failed`
    searched: int = 0  # how many searches ran, for a caller that shares the limit between parts


async def _one(
    resolver: EntityResolver, spec: LookupEntitySpec, raw: str, ctx: RequestContext
) -> Resolved | Ambiguous | NotFound:
    try:
        async with asyncio.timeout(LOOKUP_TIMEOUT_SECONDS):
            return await resolver.resolve(spec, raw[:LOOKUP_QUERY_CHARACTERS], ctx)
    except Exception as exc:  # the cancellation of the whole request is a BaseException and passes through
        # Denied, timed out, a failing tool, a malformed answer: one outcome, and the error is never shown.
        _log.info("entity.lookup_failed", entity_type=spec.entity_type_id, error=type(exc).__name__)
        return NotFound(failed=True)


def searchable(
    intent: IntentResult, intent_spec: IntentView, types: Mapping[str, EntityTypeView]
) -> list[tuple[str, str, LookupEntitySpec, str]]:
    """The mentions a lookup would search, in the intent's order: `(entity name, type id, lookup, mention)`.
    A `many` lookup entity is not searched: its mention is several values in one string, and one search
    cannot tell them apart. How many there are is what a part of a compound request claims from the
    request's limit (05 §4.6) before it searches."""
    wanted: list[tuple[str, str, LookupEntitySpec, str]] = []
    for slot in intent_spec.entities:
        raw = intent.unresolved_mentions.get(slot.name)
        view = types.get(slot.type)
        if raw is None or slot.many or view is None or view.lookup is None:
            continue
        wanted.append((slot.name, slot.type, view.lookup, raw))
    return wanted


async def resolve_lookups(
    intent: IntentResult,
    intent_spec: IntentView,
    types: Mapping[str, EntityTypeView],
    resolver: EntityResolver,
    ctx: RequestContext,
    *,
    limit: int = MAX_LOOKUPS,
) -> Resolution:
    """`intent` with each searchable mention moved into `entities` (resolved) or `ambiguous_mentions`; a
    mention not found stays in `unresolved_mentions`. Only the first `limit` mentions are searched; further
    ones stay unresolved (`searchable`)."""
    wanted = searchable(intent, intent_spec, types)[: max(limit, 0)]
    if not wanted:
        return Resolution(intent)
    outcomes = await asyncio.gather(*(_one(resolver, spec, raw, ctx) for _, _, spec, raw in wanted))

    entities = dict(intent.entities)
    unresolved = dict(intent.unresolved_mentions)
    ambiguous = dict(intent.ambiguous_mentions)
    mentions: dict[str, str] = {}
    failed = False
    for (name, type_id, _spec, raw), outcome in zip(wanted, outcomes, strict=True):
        mentions[name] = raw
        match outcome:
            case Resolved():
                entities[name] = EntityValue(
                    type=type_id, value=outcome.value, raw=raw, label=outcome.label, confidence=1.0
                )
                unresolved.pop(name, None)
                counters.inc(LOOKUPS_COUNTER, outcome="resolved")
            case Ambiguous():
                ambiguous[name] = list(outcome.options)
                unresolved.pop(name, None)
                counters.inc(LOOKUPS_COUNTER, outcome="ambiguous")
            case NotFound():
                failed = failed or outcome.failed
                counters.inc(LOOKUPS_COUNTER, outcome="failed" if outcome.failed else "not_found")
    result = intent.model_copy(
        update={"entities": entities, "unresolved_mentions": unresolved, "ambiguous_mentions": ambiguous}
    )
    return Resolution(result, mentions, failed, len(wanted))
