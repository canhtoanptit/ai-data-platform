"""The literal arguments a routed request gives its capability (05 §4.1 step 3): the one function the direct
path (`aep.orchestration.direct`) and the compound compiler (`aep.planning.compiler`, 05 §5.3) both use.

It lives here, below both, because proposing and executing may not import each other (05 §1): a part of a
compound request is run with the arguments the direct path would have given the same decision, and two
copies of the rule could drift apart. It reads only what an intent declares about each entity — its name, the
input it fills (`mapsTo`) and its default — so it takes that much of the registry's `IntentEntityView`.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from aep.common.routing_types import RoutingDecision
from aep.common.types import JsonValue

__all__ = ["EntitySlot", "IntentSlots", "arguments_of"]


class EntitySlot(Protocol):
    """One entity an intent declares (08 §8.1), as far as the arguments need it."""

    @property
    def name(self) -> str: ...

    @property
    def maps_to(self) -> str | None: ...

    @property
    def default(self) -> JsonValue: ...


class IntentSlots(Protocol):
    """An intent, as far as the arguments need it: the entities it declares (the registry's `IntentView`)."""

    @property
    def entities(self) -> Sequence[EntitySlot]: ...


def arguments_of(
    decision: RoutingDecision,
    intent: IntentSlots | None,
    given: Mapping[str, JsonValue] | None,
) -> dict[str, JsonValue]:
    """The literal arguments of a routed request: a structured call's own (`given`), or — for a message —
    each entity of the intent (None when the intent is unknown) that names a capability input (`mapsTo`),
    else the entity's declared default. What is still absent is filled from `inputDefaults` by the invoker's
    preflight (05 §4.1 step 3), on the direct path and in a plan alike."""
    arguments: dict[str, JsonValue] = dict(given or {})
    if intent is None:
        return arguments
    for entity in intent.entities:
        target = entity.maps_to or entity.name
        held = decision.entities.get(entity.name)
        if held is not None:
            arguments.setdefault(target, held.value)
        elif entity.default is not None:
            arguments.setdefault(target, entity.default)
    return arguments
