"""Values that live in a system of record: what a `lookup` entity type asks, and what its rows come to
(02 §8.6, 05 §4.5).

`LookupEntitySpec` is the part of an entity type's manifest a resolver needs — the capability to search with,
the argument that takes the user's words, where the rows are and which fields name them. It is defined here,
below `registry`, because the port (`aep.common.ports.EntityResolver`) is implemented by modules that may not
import the registry; the registry's `EntityTypeView` builds one from the stored manifest.

`match_rows` is the row-count table of 05 §4.5 as a pure function. The resolver in `aep.orchestration`
(WP-3.3) reads the array at `resultsPath` and calls it; routing tests call it through a scripted resolver.
"""

from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import Field

from aep.common.ports import Ambiguous, NotFound, Resolved
from aep.common.routing_types import EntityOption
from aep.common.text import fold
from aep.common.types import ContractModel, JsonValue

MAX_ROWS_READ: Final = 20  # the rows of a search result that are looked at, whatever the tool returned


class LookupEntitySpec(ContractModel):
    entity_type_id: str
    capability: str
    query_argument: str
    results_path: str
    value_field: str
    label_field: str
    max_options: int = Field(5, ge=2, le=10)
    label: str = ""  # the type's label in English, for wording a question about it


def match_rows(
    rows: Sequence[Mapping[str, JsonValue]], raw: str, spec: LookupEntitySpec
) -> Resolved | Ambiguous | NotFound:
    """What the rows a search returned for `raw` come to.

    Only the first 20 rows are read, and a row without the value or the label field is skipped — a malformed
    row is not a match. Then: exactly one row whose folded label equals the folded mention is `Resolved`, even
    if other rows came back; exactly one row is `Resolved`; two up to `max_options` are `Ambiguous`; none, or
    more than `max_options`, is `NotFound` (the user is asked to be more specific).
    """
    usable: list[tuple[JsonValue, str]] = []
    for row in rows[:MAX_ROWS_READ]:
        if spec.value_field not in row or spec.label_field not in row:
            continue
        label = row[spec.label_field]
        value = row[spec.value_field]
        if not isinstance(label, str) or not label.strip() or value is None:
            continue
        usable.append((value, label))
    wanted = fold(raw)
    exact = [(value, label) for value, label in usable if fold(label) == wanted]
    if len(exact) == 1:
        return Resolved(value=exact[0][0], label=exact[0][1])
    if len(usable) == 1:
        return Resolved(value=usable[0][0], label=usable[0][1])
    if 2 <= len(usable) <= spec.max_options:
        return Ambiguous(options=[EntityOption(value=value, label=label) for value, label in usable])
    return NotFound()
