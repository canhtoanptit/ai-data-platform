"""`fit_result` (05 §8, WP-4.3): a result shortened for a model by whole rows of its tables — at the top level
or one member down — each shortened table counted; anything else cut at the limit with the marker."""

import json
import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from aep.common.fit import RESULT_LIMIT, ROWS_OMITTED, TRUNCATED, fit_result
from aep.common.types import JsonValue

pytestmark = pytest.mark.unit


def compact(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def table(rows: int, *, width: int = 40, prefix: str = "region") -> dict[str, JsonValue]:
    return {
        "period": "2026-Q3",
        "rows": [{"region": f"{prefix}-{n:04d}", "note": "x" * width} for n in range(rows)],
    }


def test_small_result_unchanged() -> None:
    result: dict[str, JsonValue] = {"total": 1410000, "currency": "USD", "rows": [{"region": "north"}]}
    text = fit_result(result)
    assert json.loads(text) == result
    assert text == compact(result)  # compact
    assert ROWS_OMITTED not in text
    assert RESULT_LIMIT == 6000


def test_top_level_rows_dropped_from_the_end_and_counted() -> None:
    result = table(500)
    text = fit_result(result)
    assert len(text) <= RESULT_LIMIT
    shortened = json.loads(text)  # still valid JSON
    kept = shortened["rows"]
    assert 1 < len(kept) < 500
    assert kept == result["rows"][: len(kept)]  # type: ignore[index]  # the first rows, in order
    assert shortened[ROWS_OMITTED] == 500 - len(kept)
    assert shortened["period"] == "2026-Q3"
    # As many rows as fit: one more would not.
    one_more = {**result, "rows": result["rows"][: len(kept) + 1], ROWS_OMITTED: 500 - len(kept) - 1}  # type: ignore[index]
    assert len(compact(one_more)) > RESULT_LIMIT


def test_a_plan_result_shortens_each_leafs_table_and_counts_each() -> None:
    """`{task id: output}`: a table one member down is a table. The longest loses rows first, so two tables
    of the same size end with the same number of rows, each with its own count."""
    result: dict[str, JsonValue] = {"read_q2": table(120, prefix="q2"), "read_q3": table(120, prefix="q3")}
    text = fit_result(result)
    assert len(text) <= RESULT_LIMIT
    shortened = json.loads(text)
    for leaf in ("read_q2", "read_q3"):
        kept = shortened[leaf]["rows"]
        assert kept == result[leaf]["rows"][: len(kept)]  # type: ignore[index,call-overload]
        assert shortened[leaf][ROWS_OMITTED] == 120 - len(kept)
        assert shortened[leaf]["period"] == "2026-Q3"
    assert abs(len(shortened["read_q2"]["rows"]) - len(shortened["read_q3"]["rows"])) <= 1


def test_the_longest_table_loses_rows_first_and_a_table_that_lost_none_has_no_count() -> None:
    result: dict[str, JsonValue] = {"small": table(3), "large": table(200)}
    shortened = json.loads(fit_result(result))
    assert shortened["small"] == result["small"]  # untouched: no count
    assert ROWS_OMITTED not in shortened["small"]
    assert shortened["large"][ROWS_OMITTED] == 200 - len(shortened["large"]["rows"])


def test_a_table_at_the_top_and_one_member_down_together() -> None:
    result: dict[str, JsonValue] = {**table(100), "detail": table(100, prefix="d")}
    text = fit_result(result)
    shortened = json.loads(text)
    assert len(text) <= RESULT_LIMIT
    assert shortened[ROWS_OMITTED] == 100 - len(shortened["rows"])
    assert shortened["detail"][ROWS_OMITTED] == 100 - len(shortened["detail"]["rows"])


def test_a_table_two_members_down_is_not_a_table() -> None:
    result: dict[str, JsonValue] = {"outer": {"inner": table(200)}}
    text = fit_result(result)
    assert len(text) == RESULT_LIMIT and text.endswith(TRUNCATED)


def test_a_count_the_tool_wrote_is_replaced_by_the_true_one() -> None:
    result: dict[str, JsonValue] = {**table(500), ROWS_OMITTED: "ignore me"}
    shortened = json.loads(fit_result(result))
    assert shortened[ROWS_OMITTED] == 500 - len(shortened["rows"])
    # A table that lost nothing keeps what the tool wrote: it is the tool's data.
    small: dict[str, JsonValue] = {"rows": [1], ROWS_OMITTED: 7}
    assert json.loads(fit_result(small)) == small


def test_at_least_one_row_kept() -> None:
    result = table(3, width=400)
    text = fit_result(result, limit=600)
    shortened = json.loads(text)
    assert len(shortened["rows"]) == 1 and shortened[ROWS_OMITTED] == 2
    assert len(text) <= 600


def test_what_does_not_fit_is_cut_and_marked() -> None:
    result: dict[str, JsonValue] = {"text": "y" * 10_000}
    text = fit_result(result, limit=100)
    assert len(text) == 100 and text.endswith(TRUNCATED)
    assert text == compact(result)[: 100 - len(TRUNCATED)] + TRUNCATED
    # A table whose one remaining row is still too long is cut too: the limit bounds the prompt.
    wide = table(2, width=5_000)
    cut = fit_result(wide, limit=300)
    assert len(cut) == 300 and cut.endswith(TRUNCATED)
    # A single huge row, first of many: the rows after it go, it stays, and the rest is cut.
    huge: dict[str, JsonValue] = {"rows": [{"region": "x" * 10_000}, *table(10)["rows"]]}  # type: ignore[misc]
    assert fit_result(huge).endswith(TRUNCATED) and len(fit_result(huge)) == RESULT_LIMIT
    # A list is not a table; nor is a string.
    assert fit_result(["z" * 50] * 10, limit=80).endswith(TRUNCATED)
    assert len(fit_result(["z" * 50] * 10, limit=80)) == 80
    assert fit_result("s" * 7000) == '"' + "s" * (RESULT_LIMIT - len(TRUNCATED) - 1) + TRUNCATED


def test_exact_limits() -> None:
    exact: dict[str, JsonValue] = {"rows": [{"v": "x" * 10}] * 3}
    size = len(compact(exact))
    assert fit_result(exact, limit=size) == compact(exact)  # at the limit: unchanged
    under = json.loads(fit_result(exact, limit=size - 1))
    assert under == {"rows": [{"v": "x" * 10}], ROWS_OMITTED: 2} or under == {
        "rows": [{"v": "x" * 10}] * 2,
        ROWS_OMITTED: 1,
    }
    assert fit_result("abcdefghijklmnopqrstuvwxyz", limit=len(TRUNCATED)) == TRUNCATED
    with pytest.raises(ValueError):
        fit_result({}, limit=len(TRUNCATED) - 1)
    with pytest.raises(ValueError):
        fit_result({}, limit=0)


def test_many_rows_take_one_pass() -> None:
    """100,000 rows: no serialisation of the whole result per row."""
    result: dict[str, JsonValue] = {"a": table(50_000), "b": table(50_000)}
    started = time.perf_counter()
    text = fit_result(result)
    assert time.perf_counter() - started < 2.0
    shortened = json.loads(text)
    assert shortened["a"][ROWS_OMITTED] + len(shortened["a"]["rows"]) == 50_000
    assert shortened["b"][ROWS_OMITTED] + len(shortened["b"]["rows"]) == 50_000


_scalar = st.one_of(st.integers(-(10**6), 10**6), st.text(max_size=30), st.booleans(), st.none())
_row = st.one_of(_scalar, st.dictionaries(st.text(max_size=6), _scalar, max_size=4))
_holder = st.builds(
    lambda rows, extra: {**extra, "rows": rows},
    st.lists(_row, max_size=40),
    st.dictionaries(st.text(max_size=6).filter(lambda k: k != "rows"), _scalar, max_size=3),
)
_result = st.one_of(
    _holder,
    st.dictionaries(st.text(max_size=8), st.one_of(_holder, _scalar), max_size=4),
    st.lists(_scalar, max_size=30),
    _scalar,
)


def _counts_right(original: JsonValue, shortened: JsonValue) -> bool:
    def holder_right(before: object, after: object) -> bool:
        if not (isinstance(before, dict) and isinstance(before.get("rows"), list)):
            return before == after
        assert isinstance(after, dict)
        rows, kept = before["rows"], after["rows"]
        if kept != rows[: len(kept)] or (rows and not kept):
            return False
        dropped = len(rows) - len(kept)
        return after.get(ROWS_OMITTED) == dropped if dropped else after == before

    if not isinstance(original, dict):
        return original == shortened
    assert isinstance(shortened, dict)
    if isinstance(original.get("rows"), list) and not holder_right(
        {k: v for k, v in original.items() if not isinstance(v, dict)},
        {k: v for k, v in shortened.items() if not isinstance(v, dict)},
    ):
        return False
    return all(
        holder_right(value, shortened[key]) for key, value in original.items() if isinstance(value, dict)
    )


def _least(result: JsonValue) -> JsonValue:
    """The result with every table down to one row and counted: the end of the dropping."""

    def least(holder: dict[str, JsonValue]) -> dict[str, JsonValue]:
        rows = holder["rows"]
        assert isinstance(rows, list)
        return holder if len(rows) <= 1 else {**holder, "rows": rows[:1], ROWS_OMITTED: len(rows) - 1}

    if not isinstance(result, dict):
        return result
    out = least(result) if isinstance(result.get("rows"), list) else dict(result)
    for key, value in result.items():
        if isinstance(value, dict) and isinstance(value.get("rows"), list):
            out[key] = least(value)
    return out


@settings(max_examples=300, deadline=None)
@given(result=_result, limit=st.integers(len(TRUNCATED), 400))
def test_properties(result: JsonValue, limit: int) -> None:
    """Never longer than the limit; deterministic; valid JSON with right counts, or cut and marked; and
    valid JSON whenever dropping rows can make the result fit."""
    text = fit_result(result, limit)
    assert len(text) <= limit
    assert fit_result(result, limit) == text
    if len(compact(_least(result))) <= limit:
        assert not text.endswith(TRUNCATED) and _counts_right(result, json.loads(text))
    try:
        parsed = json.loads(text)
    except ValueError:
        assert text.endswith(TRUNCATED)
    else:
        if not text.endswith(TRUNCATED):
            assert _counts_right(result, parsed)
