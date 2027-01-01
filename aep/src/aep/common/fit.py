"""`fit_result`: a result made small enough to show a model (05 §8), without cutting a table mid-structure.

A result is serialised as compact JSON. When that is longer than the limit, its **tables** are shortened: a
table is a `rows` array at the top level of the result, or at the top level of one of its members — the shape
of a plan's result, `{task id: output}`. Rows are dropped from the end, one at a time from whichever table has
the most rows left (the first of them in the result's order on a tie), until the text fits; every table keeps
at least one row, and one that lost rows gets its own `"rows_omitted": <n>` beside it (one that lost none gets
none, and a `rows_omitted` the tool wrote itself beside a shortened table is replaced by the true count). The
model sees valid, smaller tables and knows which are partial.

A result that still does not fit — no table in it, or rows that are themselves too long — is cut at the limit
and ends with `TRUNCATED` (`…[truncated]`), the marker inside the limit: the platform's prompts say what it
means, and a model is never shown a cut result that looks whole. The artifact a user is shown is always the
whole result; this only shapes what a model reads.

The work is bounded: the result is serialised once, each dropped row once, and the shortened result once; the
length of each state in between is kept by arithmetic (compact JSON is the concatenation of its parts), so
100,000 rows cost one pass, not one serialisation of the whole per row.

One function for every caller: the plan summary (WP-4.3) and an agent's tool results (WP-4.4).
"""

import heapq
import json
from dataclasses import dataclass
from typing import Final

from aep.common.types import JsonValue

__all__ = ["RESULT_LIMIT", "ROWS_OMITTED", "TRUNCATED", "fit_result"]

RESULT_LIMIT: Final = 6000  # characters
ROWS_OMITTED: Final = "rows_omitted"
TRUNCATED: Final = "…[truncated]"
ROWS: Final = "rows"
# What `"rows_omitted": <n>` adds beside an array when the object does not already hold the key: a comma, the
# quoted key and a colon (the count's digits are added on their own).
_NEW_COUNT: Final = len(',"rows_omitted":')
_ENCODER: Final = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))


def _dump(value: JsonValue) -> str:
    return _ENCODER.encode(value)


@dataclass
class _Table:
    """One `rows` array and where it is: `key` is the member of the result that holds it, None for the
    result itself."""

    key: str | None
    holder: dict[str, JsonValue]
    rows: list[JsonValue]
    kept: int
    count_cost: int  # what adding the count costs, less its digits

    def count_length(self) -> int:
        """The characters the count adds to the text at the current `kept`: none while nothing is dropped."""
        dropped = len(self.rows) - self.kept
        return 0 if dropped == 0 else self.count_cost + len(str(dropped))


def _table(key: str | None, holder: dict[str, JsonValue]) -> _Table | None:
    rows = holder.get(ROWS)
    if not isinstance(rows, list):
        return None
    # A count the holder already has is replaced in place: its old text goes, the key's text stays.
    count_cost = -len(_dump(holder[ROWS_OMITTED])) if ROWS_OMITTED in holder else _NEW_COUNT
    return _Table(key=key, holder=holder, rows=rows, kept=len(rows), count_cost=count_cost)


def _tables(result: JsonValue) -> list[_Table]:
    """The result's tables in its own order: its own `rows`, then each member's."""
    if not isinstance(result, dict):
        return []
    found = [_table(None, result)]
    found += [_table(key, member) for key, member in result.items() if isinstance(member, dict)]
    return [table for table in found if table is not None]


def _shortened(table: _Table) -> dict[str, JsonValue]:
    """The table's holder with the rows it keeps and, when it lost any, their count."""
    holder: dict[str, JsonValue] = {**table.holder, ROWS: table.rows[: table.kept]}
    dropped = len(table.rows) - table.kept
    if dropped:
        holder[ROWS_OMITTED] = dropped
    return holder


def _rebuilt(result: dict[str, JsonValue], tables: list[_Table]) -> dict[str, JsonValue]:
    out = dict(result)
    own = next((table for table in tables if table.key is None), None)
    if own is not None:
        out = _shortened(own)
    for table in tables:
        if table.key is not None:
            out[table.key] = _shortened(table)
    return out


def _cut(text: str, limit: int) -> str:
    return text[: limit - len(TRUNCATED)] + TRUNCATED


def fit_result(result: JsonValue, limit: int = RESULT_LIMIT) -> str:
    """`result` as text of at most `limit` characters (see the module): the compact JSON when it fits, else
    with rows dropped from its tables, else cut and ending with `TRUNCATED`."""
    if limit < len(TRUNCATED):
        raise ValueError(f"the limit is at least {len(TRUNCATED)} characters, the truncation marker's length")
    text = _dump(result)
    if len(text) <= limit:
        return text
    tables = _tables(result)
    if not tables or not isinstance(result, dict):
        return _cut(text, limit)
    length = len(text)
    # Longest first: most rows left, then the result's order. A table with one row left loses no more.
    queue = [(-table.kept, order) for order, table in enumerate(tables) if table.kept > 1]
    heapq.heapify(queue)
    while length > limit and queue:
        _, order = heapq.heappop(queue)
        table = tables[order]
        before = table.count_length()
        length -= len(_dump(table.rows[table.kept - 1])) + 1  # the row and the comma before it
        table.kept -= 1
        length += table.count_length() - before
        if table.kept > 1:
            heapq.heappush(queue, (-table.kept, order))
    shortened = _dump(_rebuilt(result, tables))
    if len(shortened) <= limit:
        return shortened
    return _cut(shortened, limit)
