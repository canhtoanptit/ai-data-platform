"""The rule groups of 08 §12, one module each, in the order a report lists them."""

from aep.registry.rules import contracts, coverage, references, safety, structure
from aep.registry.rules.context import Rule

# (group module name, rules): the group is what the work package's table calls the module.
GROUPS: list[tuple[str, list[Rule]]] = [
    ("structure", structure.RULES),
    ("references", references.RULES),
    ("contracts", contracts.RULES),
    ("safety", safety.RULES),
    ("coverage", coverage.RULES),
]
ALL_RULES: list[Rule] = [rule for _, rules in GROUPS for rule in rules]
