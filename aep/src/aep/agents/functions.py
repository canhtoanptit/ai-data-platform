"""What an agent's model is offered (05 §8 "Functions offered to the model"): capability → function spec.

The offered functions are the intersection of the agent manifest's `allowedCapabilities` and what policy lets
the subject invoke with the agent acting (a check of `capability.invoke` per capability, through the
`CapabilityCaller` port — the caller cannot be offered what the user may not do), computed once at the start
of a run. Each becomes an OpenAI-style function: its name the capability id with `.` replaced by `__`, its
description the capability manifest's own, its parameters the capability's input schema. One synthetic
function is always added, `final_answer`, whose parameters are the agent's output schema: calling it is the
only way to finish, which forces structured output.

The allow-list is enforced twice, and this is the first time: a function that is not offered is answered as
unknown and never reaches the invoker. The second is policy on every call (`agent.not_allowlisted`,
`agent.side_effect_forbidden`). Here a listed capability is also left out when it is not served, when it
writes, when it is an agent or a workflow (no agent-to-agent calls, no agent-started workflows, 08 §6), or
when its id holds `__` — the one id the name mapping could not read back. A manifest that lists one should
have been refused (rules SF4, SF5); this is the second line.

Descriptions come from the registry's manifests only — never from an external server's description of a tool
(04 §8.1).
"""

from collections.abc import Collection, Sequence
from typing import Final

from aep.models.ports import FunctionSpec
from aep.registry.snapshot import RegistrySnapshot
from aep.registry.views import AgentView, CapabilityView

__all__ = [
    "FINAL_ANSWER",
    "final_answer_spec",
    "from_function_name",
    "function_spec",
    "offerable",
    "offered_functions",
    "to_function_name",
]

FINAL_ANSWER: Final = "final_answer"
FINAL_ANSWER_DESCRIPTION: Final = (
    "Finish: your answer, in the fields of this function. List in cited_calls the ids of the calls whose "
    "results the answer rests on. Calling it ends your work."
)
_SEPARATOR: Final = "__"
_CALLABLE_TYPES: Final = frozenset({"tool", "retrieval"})
_SERVED: Final = frozenset({"active", "deprecated"})


def to_function_name(capability_id: str) -> str:
    """`weather.current.read` → `weather__current__read`."""
    return capability_id.replace(".", _SEPARATOR)


def from_function_name(name: str) -> str:
    """The inverse of `to_function_name`: reversible because a capability id never contains `__`."""
    return name.replace(_SEPARATOR, ".")


def function_spec(capability: CapabilityView) -> FunctionSpec:
    return FunctionSpec(
        name=to_function_name(capability.capability_id),
        description=capability.description,
        parameters=dict(capability.input_schema or {"type": "object"}),
    )


def final_answer_spec(agent: AgentView) -> FunctionSpec:
    """`final_answer`, whose parameters are the agent's output schema as registered."""
    return FunctionSpec(
        name=FINAL_ANSWER,
        description=FINAL_ANSWER_DESCRIPTION,
        parameters=dict(agent.output_schema or {"type": "object"}),
    )


def offerable(agent: AgentView, snapshot: RegistrySnapshot) -> list[CapabilityView]:
    """The capabilities of the agent's allow-list that could be offered at all, in the manifest's order, once
    each — before policy is asked about any of them."""
    found: list[CapabilityView] = []
    for capability_id in dict.fromkeys(agent.allowed_capabilities):
        if _SEPARATOR in capability_id or capability_id == FINAL_ANSWER:
            continue
        view = snapshot.capability(capability_id)
        if (
            view is None
            or view.status not in _SERVED
            or view.side_effect
            or view.execution_type not in _CALLABLE_TYPES
        ):
            continue
        found.append(view)
    return found


def offered_functions(
    candidates: Sequence[CapabilityView], authorised: Collection[str]
) -> list[FunctionSpec]:
    """The function specs of the candidates policy allowed, in the candidates' order. `final_answer` is not
    among them: it is added to every model call, and is the only function of the last one."""
    return [function_spec(view) for view in candidates if view.capability_id in authorised]
