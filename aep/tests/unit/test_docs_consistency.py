"""The implementation plan and its work packages must agree, and links between documents must resolve.

Every work package edits the documents it corrects (00-plan rule 5); these checks keep seventy-two of them
from drifting apart.
"""

import re
from itertools import pairwise
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

DOCS = Path(__file__).resolve().parents[3] / "docs"
PLAN = DOCS / "implementation" / "00-plan.md"

_NODE = re.compile(r"\b(W\d+)\[(\d+\.\d+) ")
_NODE_ID = re.compile(r"\bW\d+")
_HEADING = re.compile(r"^## WP-(\d+\.\d+) ", re.MULTILINE)
_DEPENDS = re.compile(r"\*\*Depends on\.\*\*([^\n]*)")
_WP_ID = re.compile(r"WP-(\d+\.\d+)")
_LINK = re.compile(r"\]\(([^)\s]+)\)")


def _graph() -> tuple[dict[str, str], dict[str, set[str]]]:
    text = PLAN.read_text(encoding="utf-8")
    block = text.split("```mermaid", 1)[1].split("```", 1)[0]
    ids = {node: wp for node, wp in _NODE.findall(block)}
    needs: dict[str, set[str]] = {wp: set() for wp in ids.values()}
    for line in block.splitlines():
        # A line may chain several arrows: `A --> B --> C`.
        chain = [m.group(0) for part in line.split("-->") if (m := _NODE_ID.search(part))]
        for src, dst in pairwise(chain):
            needs[ids[dst]].add(ids[src])
    return ids, needs


def _work_packages() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted((DOCS / "implementation").glob("M*.md")):
        text = path.read_text(encoding="utf-8")
        heads = list(_HEADING.finditer(text))
        for i, head in enumerate(heads):
            body = text[head.end() : heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            line = _DEPENDS.search(body)
            if line is not None:
                found[head.group(1)] = set(_WP_ID.findall(line.group(1)))
            else:
                # The hardening milestone states its dependencies in one table at the top of the file.
                pattern = rf"^\| WP-{re.escape(head.group(1))}\b[^|]*\|[^|]*\|([^|]*)\|"
                row = re.search(pattern, text, re.MULTILINE)
                assert row is not None, f"WP-{head.group(1)} in {path.name} states no dependencies"
                found[head.group(1)] = set(_WP_ID.findall(row.group(1)))
    return found


def test_every_node_of_the_plan_is_a_work_package_and_the_reverse() -> None:
    ids, _ = _graph()
    assert sorted(ids.values()) == sorted(_work_packages())
    assert len(ids) == len(set(ids.values()))


def test_each_depends_on_line_matches_the_plan() -> None:
    _, needs = _graph()
    packages = _work_packages()
    wrong = {wp: (sorted(packages[wp]), sorted(needs[wp])) for wp in packages if packages[wp] != needs[wp]}
    assert not wrong, f"work package says / plan says: {wrong}"


def test_the_plan_has_no_cycle() -> None:
    _, needs = _graph()
    done: set[str] = set()
    while len(done) < len(needs):
        ready = {wp for wp, deps in needs.items() if wp not in done and deps <= done}
        assert ready, f"cycle among {sorted(set(needs) - done)}"
        done |= ready


def test_links_between_documents_resolve() -> None:
    broken: list[str] = []
    for path in sorted(DOCS.rglob("*.md")):
        text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        for target in _LINK.findall(text):
            if re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("#") or target == "…":
                continue  # another site, a mail address, an anchor in the same file, or an elided example
            if not (path.parent / target.split("#", 1)[0]).exists():
                broken.append(f"{path.relative_to(DOCS)} -> {target}")
    assert not broken, broken
