"""The one reader of a pack's YAML (08 §2): safe YAML, with no anchors, aliases or merge keys.

An alias makes a reader build what a file does not hold: ten lines of nested aliases expand to a billion
nodes (the "billion laughs"), and a pack is read by the validator, the installer and every process that loads
the registry. A pack is reviewed text, and an anchor saves its author nothing a reviewer should have to
expand in their head, so none is read: the first anchor, alias or merge key ends the reading with
`PackYamlError`, which names the line. Nesting deep enough to exhaust the parser's stack is refused the same
way. Every place that parses a pack's YAML — manifests, plan examples, data files, gazetteers, front matter,
the pack's own `pack.yaml` — goes through `load_pack_yaml`: the registry's loader, its rules and installer,
the policy bundler, and `aep.sdk.testing`, so a pack's own tests read it as the platform does. (It lives in
the SDK, which imports nothing of the platform, so that all of them can import it.)
"""

from typing import Any

import yaml
from yaml.events import AliasEvent, CollectionStartEvent, ScalarEvent

__all__ = ["PackYamlError", "line_of", "load_pack_yaml"]

_MERGE_TAG = "tag:yaml.org,2002:merge"


class PackYamlError(yaml.MarkedYAMLError):
    """A pack file YAML does not read, or reads only with what a pack may not use. `problem_mark` is where."""


class _PackLoader(yaml.SafeLoader):
    """`SafeLoader` that refuses an anchor or an alias when it meets its event — before anything is built —
    and a merge key (`<<`) when it meets the key."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()  # type: ignore[no-untyped-call]  # PyYAML's parser is untyped
        mark: Any = getattr(event, "start_mark", None)
        if isinstance(event, AliasEvent):
            raise PackYamlError(problem="an alias is not allowed in a pack", problem_mark=mark)
        if isinstance(event, ScalarEvent | CollectionStartEvent) and event.anchor is not None:
            raise PackYamlError(problem="an anchor is not allowed in a pack", problem_mark=mark)
        return super().compose_node(parent, index)

    def flatten_mapping(self, node: Any) -> None:
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                raise PackYamlError(
                    problem="a merge key is not allowed in a pack", problem_mark=key_node.start_mark
                )
        super().flatten_mapping(node)


def load_pack_yaml(text: str) -> Any:
    """The document `text` holds. A `yaml.YAMLError` when it is not YAML; `PackYamlError`, one of them, when
    it holds an anchor, an alias or a merge key, or nests past what the parser can follow."""
    loader = _PackLoader(text)
    try:
        return loader.get_single_data()
    except RecursionError:
        raise PackYamlError(problem="nested too deeply", problem_mark=None) from None
    finally:
        loader.dispose()


def line_of(exc: yaml.YAMLError) -> int | None:
    """The 1-based line an error points at, when it points at one."""
    mark = getattr(exc, "problem_mark", None)
    return mark.line + 1 if mark is not None else None
