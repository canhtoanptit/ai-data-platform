"""A finished task's answer, rebuilt from what was stored (WP-4.5): `result_of(stored, load, registry)`.

The renderer (`ResponseRenderer`) reads a `CapabilityResult`. On the direct path the invoker hands one over;
a task of a run has only what it stored — its output and, for an agent, the evidence beside it
(`{agent_run_id, stop_reason, cited: [{call_id, capability_id, output_ref}]}`, WP-4.4). This rebuilds the
same result from those: the output as stored, and for an agent-backed capability its `AgentAnswer`, each
cited output loaded by its `output_ref` in the request's tenant and titled with its capability's title from
the registry. Then the one renderer serves both: a part of a compound request is rendered as the same
request asked alone would be — text, artifacts, interpretation, `limit_exceeded` and `ungrounded_numbers` —
and a planner plan's agent leaf is evidenced by what the agent cited, never by its own sentences (05 §13).

A bounded capability's result carries no `agent` part (02 §20.7), as on the direct path. A cited output that
cannot be read is `internal.error`: an answer is never shown without the evidence it was checked against.
"""

from collections.abc import Awaitable, Callable
from typing import Final, Protocol

from aep.common.capabilities import AgentAnswer, CapabilityResult, CitedResult
from aep.common.errors import PlatformError
from aep.common.types import JsonValue
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import CapabilityView
from aep.storage.repositories.outputs import StoredOutput

__all__ = ["Load", "OutputReader", "result_of"]

# Reads a stored output by its `output_ref`, in the request's tenant (`OutputStore.get` bound to it).
Load = Callable[[str], Awaitable[StoredOutput | None]]


class OutputReader(Protocol):
    """Where a renderer reads a task's stored output and its evidence (`OutputStore`)."""

    async def get(self, output_ref: str, tenant_id: str) -> StoredOutput | None: ...


_STOP_REASONS: Final = frozenset({"final_answer", "forced_final"})


def _title(registry: RegistrySnapshot, capability_id: str) -> str:
    """The cited capability's title, as the agent runtime titled it when the answer was written; its id when
    the registry no longer serves it."""
    try:
        view = registry.capability(capability_id)
    except PlatformError:
        view = None
    return view.title if view is not None else capability_id


def _text(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


async def _agent_answer(
    evidence: dict[str, JsonValue], load: Load, registry: RegistrySnapshot
) -> AgentAnswer | None:
    """The stored evidence of an agent's completed run as its `AgentAnswer`; None when the evidence is not an
    agent's (a knowledge answer's trace)."""
    run_id, stop_reason, cited = (
        _text(evidence.get("agent_run_id")),
        evidence.get("stop_reason"),
        evidence.get("cited"),
    )
    if run_id is None or stop_reason not in _STOP_REASONS or not isinstance(cited, list):
        return None
    found: list[CitedResult] = []
    for entry in cited:
        if not isinstance(entry, dict):
            raise PlatformError("internal.error", details={"reason": "evidence_unreadable"})
        call_id, capability_id, output_ref = (
            _text(entry.get("call_id")),
            _text(entry.get("capability_id")),
            _text(entry.get("output_ref")),
        )
        if call_id is None or capability_id is None or output_ref is None:
            raise PlatformError("internal.error", details={"reason": "evidence_unreadable"})
        output = await load(output_ref)
        if output is None:
            raise PlatformError("internal.error", details={"reason": "cited_output_missing"})
        found.append(
            CitedResult(
                call_id=call_id,
                capability_id=capability_id,
                title=_title(registry, capability_id),
                output_ref=output_ref,
                output=output.content,
            )
        )
    return AgentAnswer(
        agent_run_id=run_id,
        stop_reason="forced_final" if stop_reason == "forced_final" else "final_answer",
        evidence=found,
    )


async def result_of(
    stored: StoredOutput, load: Load, registry: RegistrySnapshot, *, capability: CapabilityView
) -> CapabilityResult:
    """The `CapabilityResult` a stored task output stands for (see the module). `capability` is the task's:
    whether it is agent-backed and bounded decides whether the result has an `agent` part, as the invoker
    decided when it ran."""
    agent = None
    if capability.execution_type == "agent" and not capability.bounded_output and stored.evidence:
        agent = await _agent_answer(stored.evidence, load, registry)
    return CapabilityResult(
        output=dict(stored.content),
        output_ref=stored.output_ref,
        tainted=stored.tainted,
        agent=agent,
    )
