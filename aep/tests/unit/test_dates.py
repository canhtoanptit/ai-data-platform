"""Date expressions (05 §3.3): English, resolved against the request's instant in its zone."""

from datetime import UTC, datetime

import pytest

from aep.intent.dates import parse_date_expression

pytestmark = pytest.mark.unit

TZ = "Asia/Ho_Chi_Minh"
# 2026-12-06 is a Sunday. 09:15 UTC is 16:15 there, the same day.
NOW = datetime(2026, 12, 6, 9, 15, 30, tzinfo=UTC)


def span(first: str, last: str) -> dict[str, str]:
    return {"start": first, "end": last}


CASES = [
    ("today", "2026-12-06"),
    ("tomorrow", "2026-12-07"),
    ("yesterday", "2026-12-05"),
    ("this week", span("2026-11-30", "2026-12-06")),  # a week starts on Monday: today is its last day
    ("next week", span("2026-12-07", "2026-12-13")),
    ("last week", span("2026-11-23", "2026-11-29")),
    ("this month", span("2026-12-01", "2026-12-31")),
    ("next month", span("2027-01-01", "2027-01-31")),  # across the year
    ("last month", span("2026-11-01", "2026-11-30")),
    ("this quarter", span("2026-10-01", "2026-12-31")),
    ("next quarter", span("2027-01-01", "2027-03-31")),  # across the year
    ("last quarter", span("2026-07-01", "2026-09-30")),
    ("this year", span("2026-01-01", "2026-12-31")),
    ("next year", span("2027-01-01", "2027-12-31")),
    ("last year", span("2025-01-01", "2025-12-31")),
    ("q1", span("2026-01-01", "2026-03-31")),
    ("q2", span("2026-04-01", "2026-06-30")),
    ("q3", span("2026-07-01", "2026-09-30")),
    ("q4", span("2026-10-01", "2026-12-31")),
    ("q2 2025", span("2025-04-01", "2025-06-30")),
    ("q4 2027", span("2027-10-01", "2027-12-31")),
    ("2026-02-28", "2026-02-28"),
    ("2024-02-29", "2024-02-29"),  # a leap day
    ("revenue for q3 please", span("2026-07-01", "2026-09-30")),
    ("what is the weather in hanoi tomorrow?", "2026-12-07"),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_expression(text: str, expected: object) -> None:
    found = parse_date_expression(text, NOW, TZ, "en")
    assert found is not None
    assert found.value == expected


def test_the_span_says_where_the_expression_is() -> None:
    text = "weather in hanoi next week please"
    found = parse_date_expression(text, NOW, TZ)
    assert found is not None and text[found.start : found.end] == "next week"


def test_today_is_the_callers_today_not_utc_today() -> None:
    late = datetime(2026, 12, 6, 20, 0, tzinfo=UTC)  # already Monday in Ho Chi Minh City
    found = parse_date_expression("today", late, TZ)
    assert found is not None and found.value == "2026-12-07"
    assert parse_date_expression("today", late, "UTC") is not None
    utc = parse_date_expression("today", late, "UTC")
    assert utc is not None and utc.value == "2026-12-06"


def test_the_first_expression_wins() -> None:
    found = parse_date_expression("compare tomorrow with yesterday", NOW, TZ)
    assert found is not None and found.value == "2026-12-07"


@pytest.mark.parametrize(
    "text", ["", "nothing here", "2026-13-45", "q5", "next decade", "today's", "quarterly", "q2x", "q1 0000"]
)
def test_not_a_date(text: str) -> None:
    found = parse_date_expression(text, NOW, TZ)
    # "today's" has a word boundary after "today": a date. The others are not.
    assert (found is not None) == (text == "today's")


def test_an_unknown_zone_is_utc() -> None:
    found = parse_date_expression("today", datetime(2026, 12, 6, 23, 0, tzinfo=UTC), "Nowhere/Land")
    assert found is not None and found.value == "2026-12-06"


def test_an_invalid_date_does_not_hide_a_later_valid_one() -> None:
    found = parse_date_expression("2026-13-45 or 2026-01-02", NOW, TZ)
    assert found is not None and found.value == "2026-01-02"
