"""Re-export of `aep.common.compound.compound_hint` (written in WP-1.2, where rule K10 needs it)."""

from aep.common.compound import COMPOUND_MIN_SIDE_TOKENS, JOINERS, compound_hint

__all__ = ["COMPOUND_MIN_SIDE_TOKENS", "JOINERS", "compound_hint"]
