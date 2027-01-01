"""`CapabilityEntityResolver`: the real `EntityResolver` (02 §8.6, 05 §4.5).

A value that lives in a system of record is looked up by calling the entity type's declared capability —
through the `CapabilityCaller` port, as the caller, never with an identity of the platform's own — so the
search passes policy, tenant isolation, the tool gateway and audit like any other execution, and counts
against the request's tool-call budget.

Every way a lookup can go wrong — a refusal of preflight, an approval it would need, a tool's error, an
output without the array — is `NotFound(failed=True)`. Nothing is raised and nothing is described to the
person: one who may not search an entity space learns only that nothing was found. There are no retries: a
lookup that fails once is asked about instead.
"""

import hashlib
from typing import Final

import structlog

from aep.common.capabilities import CapabilityCall, PreflightPassed
from aep.common.entities import LookupEntitySpec, match_rows
from aep.common.errors import PlatformError
from aep.common.ports import Ambiguous, CapabilityCaller, NotFound, Resolved
from aep.common.text import fold
from aep.common.types import JsonValue, RequestContext

__all__ = ["CapabilityEntityResolver", "json_pointer"]

_log = structlog.get_logger(__name__)

QUERY_CHARACTERS: Final = 80


def json_pointer(document: JsonValue, pointer: str) -> JsonValue:
    """The value at an RFC 6901 pointer; `LookupError` when there is none."""
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        raise LookupError(pointer)
    current = document
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and key.isdigit() and int(key) < len(current):
            current = current[int(key)]
        else:
            raise LookupError(pointer)
    return current


class CapabilityEntityResolver:
    def __init__(self, caller: CapabilityCaller) -> None:
        self._caller = caller

    async def resolve(
        self, entity_type: LookupEntitySpec, raw: str, ctx: RequestContext
    ) -> Resolved | Ambiguous | NotFound:
        mention = raw[:QUERY_CHARACTERS]
        digest = hashlib.sha256(fold(mention).encode("utf-8")).hexdigest()[:12]
        call = CapabilityCall(
            capability_id=entity_type.capability,
            arguments={entity_type.query_argument: mention},
            scope_id=ctx.request_id,
            task_id=f"lookup:{entity_type.entity_type_id}:{digest}",
        )
        try:
            preflight = await self._caller.preflight(call, ctx)
            if not isinstance(preflight, PreflightPassed):
                return self._failed(entity_type, "preflight")
            result = await self._caller.invoke(
                call, ctx, idempotency_key=preflight.idempotency_key, defaults_at=preflight.defaults_at
            )
        except PlatformError as exc:
            return self._failed(entity_type, exc.code)
        try:
            rows = json_pointer(result.output, entity_type.results_path)
        except LookupError:
            return self._failed(entity_type, "no_results_array")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return self._failed(entity_type, "results_not_rows")
        return match_rows([row for row in rows if isinstance(row, dict)], mention, entity_type)

    def _failed(self, entity_type: LookupEntitySpec, why: str) -> NotFound:
        # The reason stays in the log; the person is told nothing was found (05 §4.5 step 4).
        _log.info("entity.lookup_not_run", entity_type=entity_type.entity_type_id, why=why)
        return NotFound(failed=True)
