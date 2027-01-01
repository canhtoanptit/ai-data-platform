"""`validate_pack`: every rule of 08 §12 over a loaded pack, every failure reported, none raised — a rule that
raises is reported as an error of that rule."""

from datetime import date
from typing import Literal

import structlog

from aep.common.clock import Clock, SystemClock
from aep.common.hosts import HostLists
from aep.common.ports import PlanExampleChecker
from aep.registry.issues import Issue, ValidationReport, error
from aep.registry.loader import PackBundle
from aep.registry.rules import ALL_RULES
from aep.registry.rules.context import Existing, Index, RuleEnv, RuleFn

_log = structlog.get_logger(__name__)


def _guarded(rule_id: str, rule: RuleFn, bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A rule that raises has met a pack it was not written for: that is an error of that rule — the pack does
    not validate — never a validator that stops, nor a rule that silently passed. The log names the rule and
    the exception's class, never a value of the pack."""
    try:
        return rule(bundle, env)
    except Exception as exc:
        _log.error("pack.rule_failed", rule=rule_id, error=type(exc).__name__)
        return [error(rule_id, "", "", "the rule could not be checked")]


def validate_pack(
    bundle: PackBundle,
    *,
    platform_version: str,
    granted_tier: Literal["trusted_in_process", "isolated_remote"],
    existing: Existing,
    internal_hosts: HostLists,
    plan_checker: PlanExampleChecker | None = None,
    clock: Clock | None = None,
) -> ValidationReport:
    """`internal_hosts` is the first-party and internal host lists of the deployment doing the validating
    (rule SF27): the installer validates again with its own, so SF27 can fail there for a pack that passed
    elsewhere. Rules V, R, C and SF report errors; the coverage rules K1-K17 report warnings."""
    today: date = (clock or SystemClock()).now().date()
    env = RuleEnv(platform_version, granted_tier, existing, internal_hosts, today, plan_checker)
    try:
        env.ix = Index(bundle, existing)
    except Exception as exc:
        # The index every rule reads could not be built from this pack: the same defect as a rule that
        # raises, met one step earlier. No rule can run, so the pack is invalid on that alone.
        _log.error("pack.index_failed", error=type(exc).__name__)
        return ValidationReport(valid=False, issues=[error("V1", "", "", "the pack could not be indexed")])
    issues: list[Issue] = []
    for rule_id, rule in ALL_RULES:
        issues.extend(_guarded(rule_id, rule, bundle, env))
    seen: set[tuple[str, str, str, str]] = set()
    unique = []
    for i in issues:
        key = (i.rule, i.file, i.path, i.message)
        if key not in seen:
            seen.add(key)
            unique.append(i)
    return ValidationReport(
        valid=not any(i.severity == "error" for i in unique), issues=unique, info=list(env.info)
    )
