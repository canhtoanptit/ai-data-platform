"""The constants of routing (02 §8.2) and the version of the decision table that uses them.

`T_HIGH`, `T_LOW` and `MARGIN` are about how sure the classifier is, not about how many steps a request needs;
the similarity constants are `aep.intent.thresholds`'. Change a value here and bump `DECISION_TABLE_VERSION`:
it is stored with every decision, so a replay knows which table decided.
"""

from datetime import timedelta
from typing import Final

T_HIGH: Final = 0.80  # at or above: the intent is accepted
T_LOW: Final = 0.50  # below: the intent is treated as unknown
MARGIN: Final = (
    0.15  # a smaller gap between top-1 and top-2 (with top-1 below SURE) makes the request ambiguous
)
SURE: Final = 0.95  # a top-1 at or above this is never ambiguous because of a close second

DECISION_TABLE_VERSION: Final = "decision-table/1"

# Entity resolution (05 §4.5).
MAX_LOOKUPS: Final = 3  # lookups per request, all parts together
# 02 §8.5, 05 §4.3: a reply answers the question when the extractors fill every missing value and at most this
# many words of it lie outside what they took ("2 seconds please"); more, and it is a sentence of its own.
PENDING_REPLY_EXTRA_WORDS: Final = 4
LOOKUP_TIMEOUT_SECONDS: Final = 2.0
LOOKUP_QUERY_CHARACTERS: Final = 80  # how much of the mention is sent as the search text

# Clarification (02 §8.5).
PENDING_TTL: Final = timedelta(minutes=10)
MAX_CHOICES: Final = 8  # an enum or gazetteer this short is offered as options; a longer one is not listed
MAX_INTENT_OPTIONS: Final = 3  # intents offered when the intent itself is in doubt
MAX_TITLES: Final = 5  # capability titles named in the "unsupported" text
MAX_PLAN_VALUES: Final = 5  # values of a `many` entity kept when completing a plan's values (05 §5.1)

# A safety flag the guard stage sets when a request must not run (02 §8.4 row 1). `suspected_injection` is
# advisory and is not in this set: it is recorded and the request runs (02 §20.3).
BLOCKING_SAFETY_FLAGS: Final = frozenset({"blocked"})
