"""The counters the code increments are the metrics 02 §17.3 lists (WP-2.2).

It reads the source for every string literal that looks like a counter name — `aep_..._total` — and the
document for the names in its table, so a counter added without a catalogue row fails here."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "aep" / "src" / "aep"
CONTRACTS = REPO / "docs" / "platform" / "02-contracts.md"

LITERAL = re.compile(r"""["'](aep_[a-z0-9_]+_total)["']""")


def catalogue() -> set[str]:
    text = CONTRACTS.read_text(encoding="utf-8")
    section = text[text.index("### 17.3 Metrics") :]
    section = section[: section.index("\n### ", 10)]
    names: set[str] = set()
    for row in re.findall(r"^\|([^|]+)\|", section, flags=re.M):  # the first cell; a row may name several
        names.update(re.findall(r"`([a-z0-9_]+)`", row))
    return names


def counters_in_code() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(SRC.rglob("*.py")):
        for name in LITERAL.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, str(path.relative_to(SRC)))
    return found


def test_every_counter_the_code_names_is_in_the_catalogue() -> None:
    listed = catalogue()
    missing = {name: where for name, where in counters_in_code().items() if name not in listed}
    assert missing == {}, "add these to the metric table of 02 §17.3 (name, type, labels, meaning)"


def test_the_scan_finds_the_counters_it_should() -> None:
    names = set(counters_in_code())
    assert {"aep_model_call_record_failed_total", "aep_cache_tenant_mismatch_total"} <= names
    assert "aep_model_served_mismatch_total" in catalogue()
