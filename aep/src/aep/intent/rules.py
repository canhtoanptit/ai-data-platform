"""The rule classifier (05 §3.2): two deterministic matchers and no model.

- **Patterns**, optional per intent: regular expressions applied to the folded text; `excludePatterns` veto a
  match. Compiled once per registry revision with `aep.common.patterns.compile_pattern` (RE2, linear time),
  never with `re` — a pack's pattern cannot stall the loop whatever it says. A pattern that will not
  compile is
  skipped and logged: pack validation (rule SF11) refuses it, so it can only come from a registry written some
  other way, and a request is never failed for it.
- **Exact example**: the folded message equals a folded positive example of the intent.

One intent matched is 0.95. Two or more are 0.60 each — deliberately below `T_HIGH`, so the model or a
question settles which. None is no candidates.
"""

from collections.abc import Sequence

import structlog

from aep.common.patterns import CompiledPattern, PatternError, compile_pattern
from aep.common.routing_types import IntentCandidate
from aep.intent.text import fold
from aep.intent.thresholds import RULE_SHARED, RULE_SINGLE
from aep.registry.views import IntentView

_log = structlog.get_logger(__name__)


def _compile_all(sources: Sequence[str], intent_id: str, field: str) -> list[CompiledPattern]:
    out: list[CompiledPattern] = []
    for source in sources:
        try:
            out.append(compile_pattern(source))
        except PatternError as exc:
            _log.warning("intent.pattern_skipped", intent_id=intent_id, field=field, reason=str(exc))
    return out


class RuleClassifier:
    def __init__(self, intents: Sequence[IntentView]) -> None:
        self._patterns: dict[str, tuple[list[CompiledPattern], list[CompiledPattern]]] = {}
        self._examples: dict[str, list[str]] = {}  # folded positive example -> the intents that claim it
        for intent in intents:
            include = _compile_all(intent.patterns, intent.intent_id, "patterns")
            exclude = _compile_all(intent.exclude_patterns, intent.intent_id, "excludePatterns")
            if include:  # an intent with no patterns is never matched by pattern
                self._patterns[intent.intent_id] = (include, exclude)
            for example in intent.examples:
                claimed = self._examples.setdefault(fold(example), [])
                if intent.intent_id not in claimed:
                    claimed.append(intent.intent_id)

    def match(self, folded: str) -> list[IntentCandidate]:
        """The intents `folded` (already folded text) matches, with the confidence 05 §3.2 gives."""
        matched: list[str] = []
        for intent_id, (include, exclude) in self._patterns.items():
            if any(p.search(folded) for p in include) and not any(p.search(folded) for p in exclude):
                matched.append(intent_id)
        for intent_id in self._examples.get(folded, []):
            if intent_id not in matched:
                matched.append(intent_id)
        confidence = RULE_SINGLE if len(matched) == 1 else RULE_SHARED
        return [IntentCandidate(intent_id=i, confidence=confidence) for i in sorted(matched)]
