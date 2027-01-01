"""`match_rows` (05 §4.5): what the rows of a search come to, as a pure function."""

import pytest

from aep.common.entities import MAX_ROWS_READ, LookupEntitySpec, match_rows
from aep.common.ports import Ambiguous, NotFound, Resolved

pytestmark = pytest.mark.unit


def spec(max_options: int = 5) -> LookupEntitySpec:
    return LookupEntitySpec(
        entity_type_id="rt.customer",
        capability="rt.customers.search",
        query_argument="q",
        results_path="/items",
        value_field="customer_id",
        label_field="name",
        max_options=max_options,
    )


def row(value: str, label: str) -> dict[str, str]:
    return {"customer_id": value, "name": label}


def test_single_row_resolves() -> None:
    assert match_rows([row("c1", "Acme Corporation")], "acme", spec()) == Resolved(
        value="c1", label="Acme Corporation"
    )


def test_exact_folded_label_wins_over_other_rows() -> None:
    rows = [row("c1", "Acme"), row("c2", "Acme Holdings")]
    assert match_rows(rows, "  ACME ", spec()) == Resolved(value="c1", label="Acme")


def test_two_to_max_options_is_ambiguous() -> None:
    rows = [row("c1", "Acme Corporation"), row("c2", "Acme Holdings")]
    outcome = match_rows(rows, "acme", spec())
    assert isinstance(outcome, Ambiguous)
    assert [(o.value, o.label) for o in outcome.options] == [
        ("c1", "Acme Corporation"),
        ("c2", "Acme Holdings"),
    ]
    five = [row(f"c{i}", f"Acme {i}") for i in range(5)]
    assert isinstance(match_rows(five, "acme", spec(max_options=5)), Ambiguous)


def test_more_than_max_options_is_not_found() -> None:
    rows = [row(f"c{i}", f"Acme {i}") for i in range(6)]
    assert match_rows(rows, "acme", spec(max_options=5)) == NotFound()


def test_no_rows_is_not_found() -> None:
    assert match_rows([], "acme", spec()) == NotFound()


def test_row_missing_a_field_is_skipped() -> None:
    rows = [{"name": "No id"}, {"customer_id": "c9"}, row("c1", "Acme")]
    assert match_rows(rows, "acme", spec()) == Resolved(value="c1", label="Acme")
    # Skipped rows are not matches: two unusable rows and no usable one is nothing found.
    assert match_rows([{"name": "No id"}, {"customer_id": "c9"}], "acme", spec()) == NotFound()


def test_at_most_20_rows_read() -> None:
    # Twenty rows that do not match, then the exact one: the 21st is never looked at.
    rows = [row(f"c{i}", f"Other {i}") for i in range(MAX_ROWS_READ)] + [row("late", "Acme")]
    outcome = match_rows(rows, "acme", spec(max_options=10))
    assert outcome == NotFound()  # 20 usable rows exceed maxOptions; the exact match beyond 20 did not count
    found_in_time = [row("early", "Acme")] + [row(f"c{i}", f"Other {i}") for i in range(30)]
    assert match_rows(found_in_time, "acme", spec()) == Resolved(value="early", label="Acme")
