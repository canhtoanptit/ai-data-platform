"""A plan intent's values (05 §5.1): the message's, completed from the user's earlier messages."""

from datetime import UTC, datetime

import pytest

from aep.common.routing_types import EntityValue
from aep.intent.entities import EntityTypes, When
from aep.registry.views import IntentView
from aep.routing.plan_values import collect_plan_values
from tests.support.registry import registry_with
from tests.support.routing import ROUTING_PACK

pytestmark = pytest.mark.unit

snapshot = registry_with(ROUTING_PACK, enabled={"acme": ["routing_pack"]})
TYPES = EntityTypes({t.entity_type_id: t for t in snapshot.entity_types_for("acme")})
INTENT: IntentView = next(i for i in snapshot.intents_for("acme") if i.intent_id == "rt.compare_periods")
WHEN = When(datetime(2026, 12, 6, tzinfo=UTC))


def quarters(*values: str) -> dict[str, EntityValue]:
    return {"periods": EntityValue(type="rt.quarter", value=list(values), raw=", ".join(values))}


def periods(found: dict[str, EntityValue]) -> object:
    return found["periods"].value


def test_the_messages_own_value_comes_first_then_earlier_ones_most_recent_first() -> None:
    found = collect_plan_values(
        INTENT, quarters("Q1"), ["then Q4 as well", "Compare Q2 and Q3"], types=TYPES, when=WHEN
    )
    assert periods(found) == ["Q1", "Q4", "Q2", "Q3"]


def test_a_message_without_the_value_takes_it_from_the_turns() -> None:
    assert periods(collect_plan_values(INTENT, {}, ["Compare Q2 and Q3"], types=TYPES, when=WHEN)) == [
        "Q2",
        "Q3",
    ]


def test_a_value_is_not_repeated_and_at_most_five_are_kept() -> None:
    found = collect_plan_values(INTENT, quarters("Q1", "Q2"), ["Q2 and Q3", "Q4 Q1"], types=TYPES, when=WHEN)
    assert periods(found) == ["Q1", "Q2", "Q3", "Q4"]
    many = collect_plan_values(
        INTENT, quarters("Q1", "Q2", "Q3", "Q4"), ["Q1 Q2 Q3 Q4 Q5"], types=TYPES, when=WHEN
    )
    assert periods(many) == ["Q1", "Q2", "Q3", "Q4"]  # Q5 is no quarter; the list is not padded
    assert len(periods(many)) <= 5  # type: ignore[arg-type]


def test_nothing_in_the_turns_leaves_the_message_as_it_was() -> None:
    given = quarters("Q1")
    assert collect_plan_values(INTENT, given, ["hello there"], types=TYPES, when=WHEN) == given
    assert collect_plan_values(INTENT, {}, [], types=TYPES, when=WHEN) == {}


def test_the_input_is_not_changed() -> None:
    given = quarters("Q1")
    before = {k: v.model_copy() for k, v in given.items()}
    collect_plan_values(INTENT, given, ["Q2"], types=TYPES, when=WHEN)
    assert given == before
