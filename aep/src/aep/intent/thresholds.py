"""The similarity constants of 02 §8.2.

`S_ACCEPT` and `S_SUPPORT` are cosine similarities and belong to the embedding model behind
`embedding-default`: they are starting points, confirmed by the intent suites (06 §6.2), and changing
the model
means re-running them. They live here and are never written inline. `T_HIGH`, `T_LOW` and `MARGIN` are
`aep.routing.thresholds`' — this package may not import `aep.routing`, so the composition root hands the first
two to the composite.
"""

from typing import Final

S_ACCEPT: Final = 0.92  # the nearest example at or above this may be accepted without the model (opt-in)
S_SUPPORT: Final = 0.75  # a neighbouring example at or above this counts as evidence
K_NEIGHBOURS: Final = 8  # examples retrieved per message
MAX_MODEL_CANDIDATES: Final = 15  # most intents shown to the classifier model

# What the rule classifier says (05 §3.2).
RULE_SINGLE: Final = 0.95
RULE_SHARED: Final = 0.60  # deliberately below T_HIGH
# A similarity-only acceptance and a unanimous-neighbour degraded answer (05 §3.5).
EXAMPLE_ACCEPT_CONFIDENCE: Final = 0.90

DEFAULT_T_HIGH: Final = 0.80
DEFAULT_T_LOW: Final = 0.50

CLASSIFIER_VERSION: Final = "intent-cascade/1"  # stamped on every IntentResult; bump when the cascade changes
MAX_PARTS: Final = 5
MAX_TEXT_CHARACTERS: Final = 300  # a stand-alone wording, and each part
MAX_INTENTS_FROM_MODEL: Final = 3
HISTORY_TURNS: Final = 2  # the last turns of the conversation the model may read
