"""`FakeEntityResolver` (00-plan §4): an `EntityResolver` scripted per (entity type id, mention), so a routing
test needs no system of record behind a `lookup` entity.

The mention is compared folded, as the real resolver's `match_rows` compares labels. What nothing scripted
answers is `NotFound()`. Every call is kept, with the text it was given, for "the resolver was not called"
and "at most three lookups" assertions.
"""

import asyncio
from collections.abc import Mapping

from aep.common.entities import LookupEntitySpec
from aep.common.ports import Ambiguous, NotFound, Resolved
from aep.common.text import fold
from aep.common.types import RequestContext

Outcome = Resolved | Ambiguous | NotFound | Exception


class FakeEntityResolver:
    def __init__(
        self, script: Mapping[tuple[str, str], Outcome] | None = None, *, delay_seconds: float = 0.0
    ) -> None:
        self._script = {(type_id, fold(raw)): outcome for (type_id, raw), outcome in (script or {}).items()}
        self._delay = delay_seconds
        self.calls: list[tuple[str, str]] = []

    def when(self, type_id: str, raw: str, outcome: Outcome) -> None:
        self._script[(type_id, fold(raw))] = outcome

    async def resolve(
        self, entity_type: LookupEntitySpec, raw: str, ctx: RequestContext
    ) -> Resolved | Ambiguous | NotFound:
        self.calls.append((entity_type.entity_type_id, raw))
        if self._delay:
            await asyncio.sleep(self._delay)
        outcome = self._script.get((entity_type.entity_type_id, fold(raw)), NotFound())
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
