"""The values of a plan intent (05 §5.1): what the message gave, completed from the user's earlier messages.

"and against Q1?" after "Compare sales for Q2 and Q3" is planned on three quarters, all of them values the
user wrote. The message's entities come first; for each entity of the intent, its extractor is run over the
user messages among the turns the classifier was shown, most recent first, and what it finds is added — as
the value when the message gave none, as further items (distinct, at most five in all) when the entity is
`many`. An assistant turn is never read: a value a model wrote is not one the user gave. The result replaces
`IntentResult.entities` for the rest of the request. Pure, given the extractors.
"""

from collections.abc import Mapping, Sequence

from aep.common.routing_types import EntityValue
from aep.common.types import JsonValue
from aep.intent.entities import EntityTypes, Slot, When, extract
from aep.registry.views import IntentView
from aep.routing.thresholds import MAX_PLAN_VALUES


def _items(value: JsonValue) -> list[JsonValue]:
    return list(value) if isinstance(value, list) else [value]


def collect_plan_values(
    intent_spec: IntentView,
    message_entities: Mapping[str, EntityValue],
    user_turns: Sequence[str],
    *,
    types: EntityTypes,
    when: When,
) -> dict[str, EntityValue]:
    """`user_turns` are the texts of the user's earlier messages, most recent first."""
    values = dict(message_entities)
    for slot_view in intent_spec.entities:
        slot = Slot.of(slot_view)
        for turn in user_turns:
            held = values.get(slot.name)
            if held is not None and not slot.many:
                break
            found = extract(turn, [slot], types, when).entities.get(slot.name)
            if found is None:
                continue
            if held is None:
                values[slot.name] = found
                continue
            merged = _items(held.value)
            added = [i for i in _items(found.value) if i not in merged][: MAX_PLAN_VALUES - len(merged)]
            if added:
                values[slot.name] = held.model_copy(
                    update={"value": [*merged, *added], "raw": f"{held.raw}, {found.raw}"}
                )
    return values
