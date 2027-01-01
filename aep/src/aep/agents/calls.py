"""Repeated calls (05 §8, deep dive 04 §3.12): an agent that asks for the same call again is not given it
again.

`call_key(capability_id, arguments)` names a call by what it does: SHA-256 over the capability id and the
canonical JSON of the arguments (02 §3.10: keys sorted, no insignificant whitespace). Nothing is normalised —
not a value, not an argument that looks unimportant — so a slightly different query is a different call and is
allowed; the same call with its keys in another order is the same call. Arguments that cannot be written as
canonical JSON (a NaN, an infinity) raise `ValueError`: the runtime answers such a call as invalid and runs
nothing.

`CallLedger` records each call of a run — its key, its id, how it ended — and answers the three questions the
`tools` node asks before it invokes anything: `duplicate_of(key)` (the id of the first call of that key that
succeeded, if any), `failures(key)` (how many calls of that key failed, invoked or refused) and
`duplicates_seen` (how many calls of the run were answered as a duplicate). A context call is in the ledger
too (`context=True`): asking for what the context already gave is a duplicate, and a context call is never
citable. A call whose first copy in the same turn then failed is recorded `copy`: it is answered with that
error, and it is neither a failure of its own nor a duplicate (05 §8) — the model had not seen the error when
it asked, and its one retry is still its to make.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from aep.common.capabilities import CapabilityCall, CapabilityResult, PreflightFailed, PreflightPassed
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ports import CapabilityCaller
from aep.common.types import JsonValue, RequestContext

__all__ = ["CallFailed", "CallLedger", "CallOutcome", "LedgerEntry", "call_key", "invoke_once"]

CallOutcome = Literal["succeeded", "failed", "duplicate", "copy"]


def call_key(capability_id: str, arguments: Mapping[str, JsonValue]) -> str:
    """The key of a call: the capability id and the canonical JSON of its arguments, hashed. `ValueError` for
    arguments canonical JSON cannot hold (NaN, infinities)."""
    return sha256_hex(canonical_json({"capability_id": capability_id, "arguments": dict(arguments)}))


@dataclass(frozen=True)
class LedgerEntry:
    call_id: str
    key: str
    capability_id: str
    outcome: CallOutcome
    context: bool = False


@dataclass
class CallLedger:
    entries: list[LedgerEntry] = field(default_factory=list)

    def record(
        self, call_id: str, key: str, capability_id: str, outcome: CallOutcome, *, context: bool = False
    ) -> LedgerEntry:
        entry = LedgerEntry(call_id, key, capability_id, outcome, context)
        self.entries.append(entry)
        return entry

    def duplicate_of(self, key: str) -> str | None:
        """The id of the first call of `key` that succeeded in this run, if one did."""
        return next((e.call_id for e in self.entries if e.key == key and e.outcome == "succeeded"), None)

    def failures(self, key: str) -> int:
        return sum(1 for e in self.entries if e.key == key and e.outcome == "failed")

    @property
    def duplicates_seen(self) -> int:
        return sum(1 for e in self.entries if e.outcome == "duplicate")

    def citable(self, call_id: str) -> bool:
        """A call an answer may cite: one the model asked for that was invoked and succeeded — not a context
        call, not a duplicate (only the earlier id may be cited), not one that failed or never ran."""
        return any(e.call_id == call_id and e.outcome == "succeeded" and not e.context for e in self.entries)


class CallFailed(Exception):
    """A call that did not succeed: its error, and whether it got as far as `invoke` (`False`: the preflight
    refused it, and nothing ran)."""

    def __init__(self, error: PlatformError, *, invoked: bool) -> None:
        super().__init__(error.code)
        self.error = error
        self.invoked = invoked

    @property
    def counts(self) -> bool:
        """Whether the failed call is one of the run's own tool calls (05 §8 "What a run costs"): it reached
        `invoke`, as the task runner counts a failed attempt (02 §10.4), and the request's budget did not
        refuse it there."""
        return self.invoked and self.error.code != "budget.exhausted"


async def invoke_once(
    caller: CapabilityCaller, call: CapabilityCall, ctx: RequestContext
) -> CapabilityResult:
    """One call through the invoker, as every engine makes one: `preflight` — where policy decides again,
    with the agent acting, and the decision is stored — then `invoke` with the key and the instant it gave.

    Nothing is retried: the model sees the error and may ask again, once (05 §8 "Repeated calls"). A failure
    is raised as `CallFailed`, with the error as it was. A call whose decision carries an obligation (an
    approval, a confirmation) is not made: nobody inside an agent run can give one, and an agent requests and
    reserves nothing (05 §8) — it is `approval.required`, and the model is told the code alone.
    """
    passed = await caller.preflight(call, ctx)
    if isinstance(passed, PreflightFailed):
        error = PlatformError(passed.error.code, passed.error.message, details=passed.error.details)
        raise CallFailed(error, invoked=False)
    if not isinstance(passed, PreflightPassed):
        raise CallFailed(
            PlatformError("approval.required", details={"reason": "agent_cannot_wait"}), invoked=False
        )
    try:
        return await caller.invoke(
            call, ctx, idempotency_key=passed.idempotency_key, defaults_at=passed.defaults_at
        )
    except PlatformError as exc:
        raise CallFailed(exc, invoked=True) from None
