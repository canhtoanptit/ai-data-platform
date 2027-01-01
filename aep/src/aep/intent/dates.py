"""Date expressions (05 §3.3), English only.

Supported: `today`, `tomorrow`, `yesterday`; `this`, `next` or `last` with `week`, `month`, `quarter` or
`year`; `Q1`-`Q4` with an optional four-digit year; and ISO dates (`YYYY-MM-DD`). A day is an ISO date, a span
is `{"start": date, "end": date}` with both ends inclusive; a week starts on Monday. They are resolved against
the request's `received_at` in its time zone, so "today" is the caller's today.

The text is the *folded* text (05 §3.1). `locale` is accepted so a second language can be added without
changing a caller; only English words are known today, whatever it says.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aep.common.types import JsonValue

# The platform's own patterns, not a pack's, and none of them nests a repetition: `re` is safe here.
_PATTERN: Final = re.compile(
    r"\b(?:"
    r"(?P<iso>\d{4}-\d{2}-\d{2})"
    r"|(?P<day>today|tomorrow|yesterday)"
    r"|(?P<rel>this|next|last)\s+(?P<unit>week|month|quarter|year)"
    r"|q(?P<q>[1-4])(?:\s+(?P<qyear>\d{4}))?"
    r")\b"
)


@dataclass(frozen=True)
class DateMatch:
    value: JsonValue  # an ISO date, or {"start": ..., "end": ...}
    start: int  # where the expression is in the text it was found in
    end: int


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _span(first: date, last: date) -> dict[str, JsonValue]:
    return {"start": first.isoformat(), "end": last.isoformat()}


def _quarter(year: int, q: int) -> dict[str, JsonValue]:
    first = date(year, 3 * (q - 1) + 1, 1)
    following = date(year + (q == 4), 1 if q == 4 else 3 * q + 1, 1)
    return _span(first, following - timedelta(days=1))


def _month(year: int, month: int) -> dict[str, JsonValue]:
    following = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return _span(date(year, month, 1), following - timedelta(days=1))


def _relative(today: date, rel: str, unit: str) -> dict[str, JsonValue]:
    step = {"this": 0, "next": 1, "last": -1}[rel]
    if unit == "week":
        monday = today - timedelta(days=today.weekday()) + timedelta(weeks=step)
        return _span(monday, monday + timedelta(days=6))
    if unit == "month":
        index = today.year * 12 + (today.month - 1) + step
        return _month(index // 12, index % 12 + 1)
    if unit == "quarter":
        index = today.year * 4 + (today.month - 1) // 3 + step
        return _quarter(index // 4, index % 4 + 1)
    year = today.year + step
    return _span(date(year, 1, 1), date(year, 12, 31))


def parse_date_expression(text: str, now: datetime, tz: str, locale: str = "en") -> DateMatch | None:
    """The first date expression in `text`, or None."""
    today = now.astimezone(_zone(tz) if now.tzinfo is not None else UTC).date()
    for m in _PATTERN.finditer(text):
        value: JsonValue
        try:
            if m["iso"]:
                value = date.fromisoformat(m["iso"]).isoformat()
            elif m["day"]:
                days = {"today": 0, "tomorrow": 1, "yesterday": -1}[m["day"]]
                value = (today + timedelta(days=days)).isoformat()
            elif m["rel"]:
                value = _relative(today, m["rel"], m["unit"])
            else:
                value = _quarter(int(m["qyear"]) if m["qyear"] else today.year, int(m["q"]))
        except (ValueError, OverflowError):
            continue  # 2026-13-45 and "Q1 0000" are not dates; keep looking
        return DateMatch(value, m.start(), m.end())
    return None
