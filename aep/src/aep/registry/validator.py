"""`validate_pack`: every rule of 08 §12 over a loaded pack, every failure reported, none raised."""

from datetime import date
from typing import Literal

from aep.common.clock import Clock, SystemClock
from aep.common.hosts import HostLists
from aep.common.ports import PlanExampleChecker
from aep.registry.issues import Issue, ValidationReport
from aep.registry.loader import PackBundle
from aep.registry.rules import ALL_RULES
from aep.registry.rules.context import Existing, Index, RuleEnv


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
    env.ix = Index(bundle, existing)
    issues: list[Issue] = []
    for _, rule in ALL_RULES:
        issues.extend(rule(bundle, env))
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
