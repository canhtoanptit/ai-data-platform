"""The plan validator: the fifteen checks of 02 §9.3 that stand between a proposal and execution (05 §5.2).

`PlanValidator.validate(plan, ctx, *, source, grounding=None)` runs the checks in the contract's order, but
for check 5, which is asked last and only of a plan the other fourteen accepted (its issues are reported in
its place). Check 1 failing returns at once; otherwise every issue of every check is collected, and a check
that needs what an earlier one established for a task (an id, a capability, its version) passes over a task
that lacks it silently — `plan.input_invalid` is never reported for a task whose capability is unknown. The
report names its plan (`plan_hash`).

| # | Check | Function | Code |
|---|---|---|---|
| 1 | parses, storable, ≤ 200 tasks and 1 MiB, the source's mode | `check_01_schema` | `plan.schema_invalid` |
| 2 | task ids unique, of the pattern, no `undo_` | `check_02_task_ids` | `plan.schema_invalid` |
| 3 | registered; a planner's: offered | `check_03_capabilities` | `plan.unknown_capability` |
| 4 | active or pinned, enabled, not a workflow | `check_04_availability` | `plan.capability_not_available` |
| 5 | policy allows each task and undo | `PlanValidator._check_05_policy` | `plan.unauthorized_task` |
| 6 | every reference names a task | `check_06_references` | `plan.unknown_task_ref` |
| 7 | no cycle (Kahn) | `check_07_cycle` | `plan.cycle` |
| 8 | literal input fits the input schema; not a compound plan's | `check_08_inputs` | `plan.input_invalid` |
| 9 | every binding resolves, to a type that can fit | `check_09_bindings` | `plan.binding_invalid` |
| 10 | tasks, depth, width within budget | `check_10_budget` | `plan.budget_exceeded` |
| 11 | a write is safe to settle | `check_11_idempotency` | `plan.side_effect_without_idempotency` |
| 12 | model plan reads only; planner: no optional or pin | `check_12_model_plan` | `plan.forbidden_content` |
| 13 | no statement, command, code, address | `check_13_content` | `plan.forbidden_content` |
| 14 | classification does not flow down | `check_14_classification` | `plan.data_policy_violation` |
| 15 | a planner's literals grounded; bound inputs bound | `check_15_grounding` | `plan.ungrounded_argument` |

A planner plan with no tasks is the planner declining: the one issue `plan.not_possible`, and no other check.

**Hostile input.** The plan is written by a model from a user's words, so it is parsed strictly and walked
without recursion, every pattern run over its text is RE2, and an issue's message and details hold names, ids,
paths and codes — never a value of the plan. A value that is not a name of the right shape (a task id outside
the pattern, an argument key that is not an identifier) is replaced by its position or by `?`. A check that
raises anyway — a defect — is reported as `plan.schema_invalid` (`reason: check_failed`) and logged by class
name: an invalid plan is a report, never a crash, and never a plan that passed because a check did not run.

**What is written.** The validator calls no model and stores nothing. Check 5 is a policy *decision* (02
§12.5): `PolicyService.authorize` records it, as every decision is recorded — at most one per task and one per
compensation, and none for a plan another check refused (a plan over `max_tasks` among them); check 1 refuses
a plan of more than 200 tasks or 1 MiB. An invalid plan lists no approval and no confirmation. A policy engine
that cannot be reached is `policy.unavailable`, raised: no plan is valid without its decisions.

`PlanValidator.normalise(plan, report)` returns the plan that will be stored and run: versions pinned, implied
dependencies added, tasks in stable topological order — for the plan the report names, and no other.
`ExampleChecker` is the `PlanExampleChecker` port of `aep.common.ports` (WP-1.2): checks 1 to 4 (the type
part of 4) and 6 to 15 over a pack's plan example, with no caller and no tenant, from the bundle being
validated and its declared dependencies.
"""

import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Final, Protocol

import structlog
from pydantic import BaseModel, ValidationError

from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.hosts import HostLists, is_external
from aep.common.paths import PathError, Resolved, Segment, definite_child, parse_path, resolve_in_schema
from aep.common.patterns import compile_pattern
from aep.common.plan import (
    CLASSIFICATION_ORDER,
    MODE_OF_SOURCE,
    PLAN_SOURCES,
    TASK_ID_PATTERN,
    UNDO_PREFIX,
    CompensationSpec,
    Condition,
    EvidenceRef,
    InputBinding,
    Plan,
    PlanContent,
    PlanGrounding,
    PlanIssue,
    PlanSource,
    PlanTask,
    PlanValidationReport,
    PollSpec,
)
from aep.common.schemas import resolve_local_refs, validate_with_unknowns
from aep.common.types import ExecutionBudget, JsonValue, RequestContext
from aep.observability import counters
from aep.planning.content_rules import scan
from aep.planning.graph import Ancestry, levels, topological_order
from aep.planning.grounding import Grounds, bound_literals, ground, ungrounded_arguments
from aep.policies.models import Confirmation, PolicyDecision
from aep.policies.resources import capability_resource, policy_arguments_summary
from aep.policies.service import PolicyService
from aep.registry.loader import PackBundle
from aep.registry.manifests import CapabilitySpec
from aep.registry.rules.context import Index
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import CapabilityView

__all__ = ["CapabilityFacts", "ExampleChecker", "PlanValidator"]

_log = structlog.get_logger(__name__)

VALIDATIONS_COUNTER: Final = "aep_plan_validations_total"

_TASK_ID: Final = compile_pattern(TASK_ID_PATTERN)
# 02 §2: a capability id; an id longer than this is not echoed.
_CAPABILITY_ID: Final = compile_pattern(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_-]*){1,4}$")
_MAX_ID_LENGTH: Final = 128
# A key is repeated in a detail only when it has the shape of a name: anything else may be what a user typed.
_NAME: Final = compile_pattern(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_MAX_PATH_LENGTH: Final = 200
_MAX_LISTED: Final = 20
# Past Python's int-to-text limit: not canonical JSON, so not a plan that can be stored or hashed.
_MAX_INT_BITS: Final = 14_000
_MAX_POLLS: Final = 500
# Check 1's ceilings: budgets have no upper bound in the contract, so without these the cost of a validation
# and the size of its report would be whatever a model returned.
MAX_PLAN_TASKS: Final = 200
MAX_PLAN_BYTES: Final = 1 << 20
# The JSON Schema type names check 9 compares; any other value of `type` leaves the node uncertain.
_TYPE_NAMES: Final = frozenset({"string", "integer", "number", "boolean", "null", "object", "array"})
_NUMERIC: Final = frozenset({"integer", "number"})
_TIERS: Final = ("R0", "R1", "R2", "R3", "R4")
_SCALARS: Final = frozenset({"string", "integer", "number", "boolean", "null"})
_CTX: Final = "$ctx."

_MESSAGES: Final[Mapping[tuple[str, str], str]] = {
    ("plan.schema_invalid", "not_a_plan"): "The plan does not have the shape of a plan.",
    ("plan.schema_invalid", "not_storable"): "The plan holds a value that cannot be stored as JSON.",
    ("plan.schema_invalid", "execution_mode"): "The plan's execution mode is not the one its source gives.",
    ("plan.schema_invalid", "no_tasks"): "A plan of this source has at least one task.",
    ("plan.schema_invalid", "too_large"): "The plan has more than 200 tasks or is larger than 1 MiB.",
    ("plan.schema_invalid", "task_id_pattern"): (
        "A task id is a lower-case letter followed by at most 39 lower-case letters, digits or underscores."
    ),
    ("plan.schema_invalid", "reserved_prefix"): "Task ids beginning undo_ are reserved for compensations.",
    ("plan.schema_invalid", "duplicate_task_id"): "Task ids are unique within a plan.",
    ("plan.schema_invalid", "check_failed"): "The plan could not be validated.",
    ("plan.unknown_capability", "not_registered"): "The task names a capability that is not registered.",
    (
        "plan.unknown_capability",
        "not_offered",
    ): "The task names a capability that was not offered to the planner.",
    ("plan.capability_not_available", "not_active"): "The capability has no active version.",
    (
        "plan.capability_not_available",
        "version_not_found",
    ): "The pinned version of the capability does not exist.",
    ("plan.capability_not_available", "revoked"): "The capability, or its pinned version, was stopped.",
    ("plan.capability_not_available", "not_enabled"): "The capability is not enabled for the tenant.",
    ("plan.capability_not_available", "not_valid"): "The capability's manifest is not valid.",
    ("plan.capability_not_available", "nested_workflow_unsupported"): (
        "A workflow is started from a request, never run as a task of a plan."
    ),
    ("plan.unauthorized_task", "denied"): "Policy does not allow the caller this task's capability.",
    ("plan.unknown_task_ref", "unknown"): "The task refers to a task that is not in the plan.",
    ("plan.cycle", "cycle"): "The tasks depend on each other in a cycle.",
    ("plan.input_invalid", "bound_and_literal"): "An argument is given both as a literal and as a binding.",
    ("plan.input_invalid", "unknown_argument"): "A bound argument is not an input of the capability.",
    ("plan.input_invalid", "schema"): "The literal input does not match the capability's input schema.",
    ("plan.input_invalid", "no_input_schema"): "The capability has no input schema to check the input with.",
    ("plan.input_invalid", "not_checkable"): "The input could not be checked against the input schema.",
    ("plan.binding_invalid", "path_syntax"): "A binding path is $ followed by .name or [index] segments.",
    (
        "plan.binding_invalid",
        "optional_task",
    ): "A binding may not name an optional task: its output may never exist.",
    ("plan.binding_invalid", "not_the_compensated_task"): (
        "A compensation binds only to the output of the task it compensates."
    ),
    (
        "plan.binding_invalid",
        "not_an_earlier_task",
    ): "The binding names a task that does not run before this one.",
    ("plan.binding_invalid", "path_not_in_output"): (
        "The binding path does not exist in the output of the producing capability."
    ),
    ("plan.binding_invalid", "evidence_not_scalar"): (
        "An evidence binding must resolve to a scalar or an array of scalars."
    ),
    ("plan.binding_invalid", "type_mismatch"): (
        "The bound output's type can never be a value of the argument's type."
    ),
    ("plan.budget_exceeded", "max_tasks"): "The plan has more tasks than the budget allows.",
    ("plan.budget_exceeded", "depth"): "The plan's longest chain of tasks is longer than the budget allows.",
    ("plan.budget_exceeded", "max_parallel"): "The plan runs more tasks side by side than the budget allows.",
    ("plan.side_effect_without_idempotency", "unsafe_write"): (
        "A side-effecting task's capability is not idempotent or reconcilable, and nothing compensates it."
    ),
    ("plan.forbidden_content", "not_in_model_plan"): "A model-written plan may not contain this field.",
    ("plan.forbidden_content", "side_effect_in_model_plan"): (
        "A model-written plan may not contain a side-effecting task."
    ),
    ("plan.forbidden_content", "tier_above_r1"): "A planner plan may not contain a task above tier R1.",
    ("plan.forbidden_content", "optional_task"): "A planner plan may not contain an optional task.",
    ("plan.forbidden_content", "pinned_version"): (
        "A planner plan may not pin a capability version other than the one the platform resolves."
    ),
    ("plan.forbidden_content", "r4_task"): "No plan may contain a task of tier R4.",
    (
        "plan.forbidden_content",
        "poll_on_side_effect",
    ): "A polling task's capability must be side-effect free.",
    ("plan.forbidden_content", "poll_iterations"): "A poll may run at most 500 times (timeout ÷ interval).",
    (
        "plan.forbidden_content",
        "forbidden_pattern",
    ): "A literal input holds a statement, a command, code or an address.",
    ("plan.data_policy_violation", "classification"): (
        "The binding moves output into a capability cleared only for a lower classification."
    ),
    ("plan.ungrounded_argument", "ungrounded"): "The argument's value does not come from the request.",
    ("plan.ungrounded_argument", "bound_input"): (
        "The argument takes another task's result: it is filled only through a binding, never a literal."
    ),
    ("plan.not_possible", "declined"): "The offered capabilities cannot meet the goal.",
}

# The field names of the plan's own models: a location in a parse error keeps these and nothing else.
_FIELD_NAMES: Final = frozenset(
    name
    for model in (Plan, PlanTask, InputBinding, Condition, PollSpec, CompensationSpec, EvidenceRef)
    for name in model.model_fields
)


# ============================================================================================ small helpers


def _safe_task(task_id: object) -> str | None:
    return task_id if isinstance(task_id, str) and _TASK_ID.fullmatch(task_id) is not None else None


def _safe_capability(capability_id: object) -> str | None:
    if not isinstance(capability_id, str) or len(capability_id) > _MAX_ID_LENGTH:
        return None
    return capability_id if _CAPABILITY_ID.fullmatch(capability_id) is not None else None


def _safe_name(name: object) -> str:
    return name if isinstance(name, str) and _NAME.fullmatch(name) is not None else "?"


def _safe_pointer(segments: Iterable[Segment]) -> str:
    return "/" + "/".join(str(s) if isinstance(s, int) else _safe_name(s) for s in segments)


def _issue(
    code: str,
    reason: str,
    *,
    task: PlanTask | None = None,
    index: int | None = None,
    **details: JsonValue,
) -> PlanIssue:
    task_id = _safe_task(task.task_id) if task is not None else None
    if task is not None and task_id is None and index is not None:
        details["index"] = index
    return PlanIssue(
        code=code, task_id=task_id, message=_MESSAGES[(code, reason)], details={"reason": reason, **details}
    )


def _rank(values: Sequence[str], value: str, *, unknown: int) -> int:
    return values.index(value) if value in values else unknown


# ================================================================================== the capability, as read


@dataclass(frozen=True)
class CapabilityFacts:
    """What the checks read of a capability, from the registry (a `CapabilityView`) or from a bundle being
    validated. `view` is the registry's, from which check 5 builds the policy resource; None for a bundle."""

    capability_id: str
    version: str
    execution_type: str
    risk_tier: str
    side_effect: bool
    idempotent: bool
    reconcilable: bool
    classification: str
    max_input_classification: str
    input_schema: Mapping[str, Any] | None
    output_schema: Mapping[str, Any] | None
    input_defaults: Mapping[str, JsonValue]
    declared_free_text_inputs: tuple[str, ...]
    declared_bound_inputs: tuple[str, ...] = ()
    view: CapabilityView | None = None

    @classmethod
    def of_view(cls, view: CapabilityView) -> "CapabilityFacts":
        return cls(
            capability_id=view.capability_id,
            version=view.version,
            execution_type=view.execution_type,
            risk_tier=view.risk_tier,
            side_effect=view.side_effect,
            idempotent=view.idempotent,
            reconcilable=view.reconcile_capability is not None,
            classification=view.classification,
            max_input_classification=view.max_input_classification,
            input_schema=_followed(view.input_schema),
            output_schema=_followed(view.output_schema),
            input_defaults=dict(view.input_defaults),
            declared_free_text_inputs=tuple(view.declared_free_text_inputs),
            declared_bound_inputs=tuple(view.declared_bound_inputs),
            view=view,
        )

    @classmethod
    def of_spec(
        cls,
        capability_id: str,
        version: str,
        spec: CapabilitySpec,
        schemas: tuple[Mapping[str, Any] | None, Mapping[str, Any] | None],
    ) -> "CapabilityFacts":
        return cls(
            capability_id=capability_id,
            version=version,
            execution_type=spec.execution_type,
            risk_tier=spec.risk.tier,
            side_effect=spec.risk.side_effect,
            idempotent=spec.risk.idempotent,
            reconcilable=spec.reconcile is not None,
            classification=spec.data.classification,
            max_input_classification=spec.data.max_input_classification,
            input_schema=_followed(schemas[0]),
            output_schema=_followed(schemas[1]),
            input_defaults=dict(spec.input_defaults),
            declared_free_text_inputs=tuple(spec.planning.free_text_inputs),
            declared_bound_inputs=tuple(spec.planning.bound_inputs),
        )


def _followed(schema: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """A capability's schema with its local references followed (`resolve_local_refs`): checks 8, 9, 13 and
    15 read a node's own keywords, and a `$ref` would hide them."""
    if schema is None:
        return None
    resolved = resolve_local_refs(dict(schema))
    return resolved if isinstance(resolved, Mapping) else schema


class _Catalogue(Protocol):
    def exists(self, capability_id: str) -> bool:
        """Check 3: some version of it is registered."""
        ...

    def resolve(self, capability_id: str, version: str | None) -> CapabilityFacts | str:
        """Check 4: the capability a task may use, or the reason it may not."""
        ...


class _SnapshotCatalogue:
    """The registry snapshot, for one tenant (checks 3 and 4 at run time)."""

    def __init__(self, snapshot: RegistrySnapshot, tenant_id: str) -> None:
        self._snapshot = snapshot
        self._tenant = snapshot.tenant(tenant_id)
        self._facts: dict[tuple[str, str], CapabilityFacts] = {}  # one per version, for this validation

    def exists(self, capability_id: str) -> bool:
        return self._snapshot.has_capability(capability_id)

    def resolve(self, capability_id: str, version: str | None) -> CapabilityFacts | str:
        try:
            view = self._snapshot.capability(capability_id, version)
        except PlatformError:
            return "revoked"  # a pinned version that was suspended or retired
        if view is None:
            if version is not None:
                return "version_not_found"
            # No version is served: stopped (suspended or retired), or never active.
            return "revoked" if self._snapshot.only_stopped_capability(capability_id) else "not_active"
        if view.status not in ("active", "deprecated") or (version is None and view.status != "active"):
            return "not_active"
        enabled = view.pack_id in self._tenant.enabled_packs and self._tenant.overrides.get(
            capability_id, True
        )
        if not enabled:
            return "not_enabled"
        if view.execution_type == "workflow":
            return "nested_workflow_unsupported"
        key = (view.capability_id, view.version)
        if key not in self._facts:  # its schemas are resolved once, however many tasks use it
            self._facts[key] = CapabilityFacts.of_view(view)
        return self._facts[key]


class _BundleCatalogue:
    """A pack that is not installed: its own capabilities and those of the packs it declares it depends on
    (08 §12 C10). No tenant, so nothing is "enabled" — only the type part of check 4 applies."""

    def __init__(self, ix: Index) -> None:
        self._ix = ix
        self._facts: dict[str, CapabilityFacts] = {}

    def exists(self, capability_id: str) -> bool:
        ix = self._ix
        return (
            capability_id in ix.caps
            or ("Capability", capability_id) in ix.broken
            or ix.external("Capability", capability_id) is not None
        )

    def resolve(self, capability_id: str, version: str | None) -> CapabilityFacts | str:
        ix = self._ix
        local = ix.caps.get(capability_id)
        if local is not None:
            spec: CapabilitySpec = local.spec
            found_version = local.version
            schemas = ix.cap_schemas(local)
        else:
            dependency = ix.external("Capability", capability_id)
            if dependency is None or dependency.contract is None:
                return "not_valid"  # present but did not parse: V1 reports it
            try:
                spec = CapabilitySpec.model_validate(dependency.contract.spec)
            except ValidationError:
                return "not_valid"
            found_version = dependency.version
            schemas = (dependency.contract.input_schema, dependency.contract.output_schema)
        if version is not None and version != found_version:
            return "version_not_found"
        if spec.execution_type == "workflow":
            return "nested_workflow_unsupported"
        if capability_id not in self._facts:
            self._facts[capability_id] = CapabilityFacts.of_spec(capability_id, found_version, spec, schemas)
        return self._facts[capability_id]


# =============================================================================================== the run


@dataclass
class _Run:
    """One validation: the parsed plan and what each check established for the ones after it."""

    plan: PlanContent
    source: PlanSource
    offered: frozenset[str]
    grounds: Grounds | None
    budget: ExecutionBudget
    plan_hash: str
    written_ids: set[str] = field(default_factory=set)  # every id as written, for check 6
    kept: list[tuple[int, PlanTask]] = field(default_factory=list)  # passed check 2
    by_id: dict[str, PlanTask] = field(default_factory=dict)
    known: set[str] = field(default_factory=set)  # passed check 3
    known_compensations: set[str] = field(default_factory=set)  # task ids whose compensation passed check 3
    # A planner task's capability version as the platform resolves it, unpinned (check 12 `pinned_version`).
    current_versions: dict[str, str | None] = field(default_factory=dict)
    facts: dict[str, CapabilityFacts] = field(default_factory=dict)  # passed check 4
    compensations: dict[str, CapabilityFacts] = field(default_factory=dict)
    resolved_versions: dict[str, str] = field(default_factory=dict)
    approvals: list[str] = field(default_factory=list)
    confirmations: list[str] = field(default_factory=list)
    levels: list[list[str]] = field(default_factory=list)
    cycle: list[str] = field(default_factory=list)
    in_cycle: frozenset[str] = frozenset()
    order: list[str] = field(default_factory=list)

    def tasks(self) -> list[PlanTask]:
        return [task for _, task in self.kept]

    def link(self) -> list[PlanIssue]:
        """The graph of the tasks that passed check 2: a helper, not a check (checks 5, 7, 9, 10 read it).
        Returns no issue; run under `_guarded` as check 7's groundwork, so a defect here is `check_failed`."""
        tasks = self.tasks()
        self.levels, self.cycle = levels(tasks)
        self.in_cycle = frozenset(self.cycle)
        self.order = topological_order(tasks)
        return []

    def estimated(self) -> dict[str, int]:
        return {
            "tasks": len(self.plan.tasks),
            "depth": len(self.levels),
            "max_parallel": max((len(level) for level in self.levels), default=0),
        }


# ====================================================================================== check 1: the schema


def _location(loc: Sequence[int | str]) -> str:
    return "/" + "/".join(str(p) if isinstance(p, int) else (p if p in _FIELD_NAMES else "?") for p in loc)


def _not_storable(value: object) -> bool:
    """What jsonb and canonical JSON cannot both hold: a NUL or a lone surrogate in a string or a key, a
    number that is not finite, an integer too long to write as text. Walked with a stack."""
    stack: list[object] = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if "\x00" in node:
                return True
            try:
                node.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(node, bool) or node is None:
            continue
        elif isinstance(node, float):
            if not math.isfinite(node):
                return True
        elif isinstance(node, int):
            if node.bit_length() > _MAX_INT_BITS:
                return True
        elif isinstance(node, dict):
            for key, item in node.items():
                if not isinstance(key, str):
                    return True
                stack.append(key)
                stack.append(item)
        elif isinstance(node, list | tuple):
            stack.extend(node)
        else:
            return True
    return False


def _too_large(limit: str, value: int, allowed: int) -> PlanIssue:
    return _issue("plan.schema_invalid", "too_large", limit=limit, value=value, allowed=allowed)


def plan_hash(parsed: PlanContent) -> str:
    """The SHA-256 of the plan's canonical JSON as check 1 parsed it, its `plan_id` included when it has one:
    what a report names its plan by, and what `normalise` holds a plan to."""
    return sha256_hex(canonical_json(parsed.model_dump()))


def check_01_schema(plan: object, source: PlanSource) -> PlanContent | PlanIssue:
    """Check 1 (`_check_01`), without the hash."""
    return _check_01(plan, source)[0]


def _check_01(plan: object, source: PlanSource) -> tuple[PlanContent | PlanIssue, str]:
    """Check 1: the plan parses as a `Plan` (strictly: nothing is coerced), every value of it can be stored as
    JSON, it has at most 200 tasks and its canonical JSON at most 1 MiB, its `execution_mode` is its source's
    (02 §9.2: a model must not be able to claim where a plan came from), and a plan that is not a planner's
    has a task. A model instance is checked again from its data. A task list past the ceiling is refused
    before anything is parsed. With the parsed plan or the issue, its hash (`plan_hash`): empty when it did
    not parse or cannot be stored."""
    try:
        data = plan.model_dump(warnings=False) if isinstance(plan, BaseModel) else plan
        if not isinstance(data, Mapping):
            return _issue("plan.schema_invalid", "not_a_plan"), ""
        written = data.get("tasks")
        if isinstance(written, list | tuple) and len(written) > MAX_PLAN_TASKS:
            return _too_large("tasks", len(written), MAX_PLAN_TASKS), ""
        model: type[PlanContent] = Plan if "plan_id" in data else PlanContent
        parsed = model.model_validate(data, strict=True)
    except ValidationError as exc:
        errors: list[JsonValue] = [
            {"location": _location(e["loc"]), "type": e["type"]}
            for e in exc.errors(include_url=False, include_context=False, include_input=False)[:_MAX_LISTED]
        ]
        return _issue("plan.schema_invalid", "not_a_plan", errors=errors), ""
    except Exception as exc:  # a mapping that misbehaves, a model that cannot be dumped: not a plan
        _log.info("plan.unparseable", error=type(exc).__name__)
        return _issue("plan.schema_invalid", "not_a_plan"), ""
    dumped = parsed.model_dump()
    if _not_storable(dumped):
        return _issue("plan.schema_invalid", "not_storable"), ""
    encoded = canonical_json(dumped)
    digest = sha256_hex(encoded)
    if len(encoded) > MAX_PLAN_BYTES:
        return _too_large("bytes", len(encoded), MAX_PLAN_BYTES), digest
    if parsed.execution_mode != MODE_OF_SOURCE[source]:
        return _issue("plan.schema_invalid", "execution_mode", expected=MODE_OF_SOURCE[source]), digest
    if not parsed.tasks and source != "planner":
        return _issue("plan.schema_invalid", "no_tasks"), digest
    return parsed, digest


# ===================================================================================== check 2: task ids


def check_02_task_ids(run: _Run) -> list[PlanIssue]:
    """Check 2: unique, of the pattern of 02 §2, none beginning `undo_`. The first task of a repeated id keeps
    it; a task that fails here is passed over by every later check."""
    issues: list[PlanIssue] = []
    for index, task in enumerate(run.plan.tasks):
        tid = task.task_id
        run.written_ids.add(tid)
        if _TASK_ID.fullmatch(tid) is None:
            issues.append(_issue("plan.schema_invalid", "task_id_pattern", task=task, index=index))
        elif tid.startswith(UNDO_PREFIX):
            issues.append(_issue("plan.schema_invalid", "reserved_prefix", task=task, index=index))
        elif tid in run.by_id:
            issues.append(_issue("plan.schema_invalid", "duplicate_task_id", task=task, index=index))
        else:
            run.kept.append((index, task))
            run.by_id[tid] = task
    return issues


# ============================================================================ checks 3 and 4: capabilities


def _refused_capability(run: _Run, catalogue: _Catalogue, capability_id: str) -> str | None:
    """Check 3's reason for one capability id, or None. For a `planner` plan the only question is whether the
    planner was offered it: every other id is `not_offered`, registered or not, so a refused plan never says
    what exists outside the list the planner was given (02 §9.3)."""
    if run.source == "planner":
        if capability_id not in run.offered:
            return "not_offered"
        return None if catalogue.exists(capability_id) else "not_registered"
    return None if catalogue.exists(capability_id) else "not_registered"


def check_03_capabilities(run: _Run, catalogue: _Catalogue) -> list[PlanIssue]:
    """Check 3: every capability id — a task's and a compensation's — is registered; for a planner plan, one
    the planner was offered (`not_offered` for every other id). A task or compensation refused here is never
    read again by a check that reads its capability: checks 4 onwards see only `run.known` and
    `run.known_compensations`."""
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        cid = task.capability_id
        shown = {"capability_id": c} if (c := _safe_capability(cid)) else {}
        reason = _refused_capability(run, catalogue, cid)
        if reason is not None:
            issues.append(_issue("plan.unknown_capability", reason, task=task, index=index, **shown))
        else:
            run.known.add(task.task_id)
        comp = task.compensation
        if comp is None:
            continue
        comp_reason = _refused_capability(run, catalogue, comp.capability_id)
        if comp_reason is None:
            run.known_compensations.add(task.task_id)
            continue
        shown = {"capability_id": c} if (c := _safe_capability(comp.capability_id)) else {}
        issues.append(
            _issue(
                "plan.unknown_capability",
                comp_reason,
                task=task,
                index=index,
                field="compensation",
                **shown,
            )
        )
    return issues


def check_04_availability(run: _Run, catalogue: _Catalogue) -> list[PlanIssue]:
    """Check 4: the version the task pins (active or deprecated), else the active one; enabled for the tenant;
    not a workflow (a workflow is started from a request, never nested in a plan — 05 §7)."""
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        if task.task_id not in run.known:
            continue
        got = catalogue.resolve(task.capability_id, task.capability_version)
        if isinstance(got, str):
            shown = {"capability_id": c} if (c := _safe_capability(task.capability_id)) else {}
            issues.append(_issue("plan.capability_not_available", got, task=task, index=index, **shown))
            continue
        run.facts[task.task_id] = got
        run.resolved_versions[task.task_id] = got.version
        if run.source == "planner" and task.capability_version is not None:
            # What the platform resolves with no pin — the version the planner was shown (check 12).
            current = catalogue.resolve(task.capability_id, None)
            run.current_versions[task.task_id] = None if isinstance(current, str) else current.version
        comp = task.compensation
        if comp is not None and task.task_id in run.known_compensations:
            undo = catalogue.resolve(comp.capability_id, None)
            if isinstance(undo, str):
                shown = {"capability_id": c} if (c := _safe_capability(comp.capability_id)) else {}
                issues.append(
                    _issue(
                        "plan.capability_not_available",
                        undo,
                        task=task,
                        index=index,
                        field="compensation",
                        **shown,
                    )
                )
            else:
                run.compensations[task.task_id] = undo
    return issues


# ==================================================================================== check 6: references


def _references(task: PlanTask) -> Iterator[tuple[str, str]]:
    for ref in task.depends_on:
        yield "depends_on", ref
    for binding in task.input_bindings.values():
        yield "input_bindings", binding.task_id
    if task.when is not None:
        yield "when", task.when.path.task_id
    if task.poll is not None:
        yield "poll", task.poll.until.path.task_id
    if task.compensation is not None:
        for binding in task.compensation.input_bindings.values():
            yield "compensation", binding.task_id
    for evidence in task.approval_evidence:
        yield "approval_evidence", evidence.binding.task_id


def check_06_references(run: _Run) -> list[PlanIssue]:
    """Check 6: every `depends_on` and every binding's `task_id` — in inputs, conditions, polls,
    compensations, evidence and `output_bindings` — names a task of the plan."""
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        reported: set[tuple[str, str]] = set()
        for where, ref in _references(task):
            if ref in run.written_ids or (where, ref) in reported:
                continue
            reported.add((where, ref))
            shown = {"ref": r} if (r := _safe_task(ref)) else {}
            issues.append(
                _issue("plan.unknown_task_ref", "unknown", task=task, index=index, field=where, **shown)
            )
    for name, binding in run.plan.output_bindings.items():
        if binding.task_id not in run.written_ids:
            shown = {"ref": r} if (r := _safe_task(binding.task_id)) else {}
            issues.append(
                _issue(
                    "plan.unknown_task_ref",
                    "unknown",
                    task=None,
                    index=None,
                    field="output_bindings",
                    output=_safe_name(name),
                    **shown,
                )
            )
    return issues


# ========================================================================================= check 7: cycle


def check_07_cycle(run: _Run) -> list[PlanIssue]:
    """Check 7: Kahn's algorithm leaves nothing; what it leaves on a cycle is `details.cycle`."""
    if not run.cycle:
        return []
    return [_issue("plan.cycle", "cycle", cycle=list(run.cycle))]


# ========================================================================================= check 8: inputs


def _admits(schema: Mapping[str, Any], name: str) -> bool:
    return resolve_in_schema(schema, (name,)).outcome != "invalid"


def _input_issues(
    task: PlanTask,
    index: int,
    literal: Mapping[str, JsonValue],
    bindings: Mapping[str, InputBinding],
    facts: CapabilityFacts,
    where: str,
) -> list[PlanIssue]:
    issues: list[PlanIssue] = []
    both = [n for n in bindings if n in literal]
    if both:
        names: list[JsonValue] = [_safe_name(n) for n in both[:_MAX_LISTED]]
        issues.append(
            _issue(
                "plan.input_invalid",
                "bound_and_literal",
                task=task,
                index=index,
                field=where,
                arguments=names,
            )
        )
    schema = facts.input_schema
    if schema is None:
        issues.append(_issue("plan.input_invalid", "no_input_schema", task=task, index=index, field=where))
        return issues
    unknown = [n for n in bindings if not _admits(schema, n)]
    if unknown:
        names = [_safe_name(n) for n in unknown[:_MAX_LISTED]]
        issues.append(
            _issue(
                "plan.input_invalid", "unknown_argument", task=task, index=index, field=where, arguments=names
            )
        )
    # Bound arguments, and what `inputDefaults` (and a retrieval's implicit `question`) fill, are present
    # wherever the schema asks for them, with values not known here: nothing is said of those values.
    present = set(bindings) | set(facts.input_defaults)
    if facts.execution_type == "retrieval":
        present.add("question")
    # A bound name the schema does not take is `unknown_argument` above, not a second issue here.
    admitted = frozenset(n for n in present if n not in unknown and _admits(schema, n))
    try:
        violations = validate_with_unknowns(schema, dict(literal), admitted)
    except Exception as exc:  # a schema the engine cannot apply to this value: fail closed
        _log.info("plan.input_not_checkable", error=type(exc).__name__)
        issues.append(_issue("plan.input_invalid", "not_checkable", task=task, index=index, field=where))
        return issues
    if violations:
        shown: list[JsonValue] = [
            {"path": _safe_pointer(p for p in v.path.split("/")[1:] if p), "message": v.message}
            for v in violations[:_MAX_LISTED]
        ]
        issues.append(
            _issue("plan.input_invalid", "schema", task=task, index=index, field=where, violations=shown)
        )
    return issues


def check_08_inputs(run: _Run) -> list[PlanIssue]:
    """Check 8: the literal input against the input schema, what is bound, defaulted or implied counting as
    present wherever the schema asks for it and nothing refused that turns on its value
    (`validate_with_unknowns`); a name both literal and bound; a bound name the schema does not take. A
    compensation's input against its own capability's schema, the same way.

    Not applied to a `compound` plan (02 §9.3, §8.7): its tasks are independent requests, each checked by its
    own preflight when it is released, so a part whose value the schema refuses fails alone, with the error
    the same text sent alone ends with — never the whole request."""
    if run.source == "compound":
        return []
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        facts = run.facts.get(task.task_id)
        if facts is not None:
            issues += _input_issues(task, index, task.input, task.input_bindings, facts, "input")
        comp, undo = task.compensation, run.compensations.get(task.task_id)
        if comp is not None and undo is not None:
            issues += _input_issues(task, index, comp.input, comp.input_bindings, undo, "compensation")
    return issues


# ======================================================================================= check 9: bindings


def _is_scalar(node: Any) -> bool:
    if not isinstance(node, Mapping):
        return False
    declared = node.get("type")
    types = (
        {declared} if isinstance(declared, str) else set(declared) if isinstance(declared, list) else set()
    )
    if types:
        return types <= _SCALARS and types != {"null"}
    if "const" in node:
        return not isinstance(node["const"], dict | list)
    if isinstance(node.get("enum"), list) and node["enum"]:
        return all(not isinstance(v, dict | list) for v in node["enum"])
    branches = node.get("anyOf") or node.get("oneOf")
    if isinstance(branches, list) and branches:
        return all(_is_scalar(b) or (isinstance(b, Mapping) and b.get("type") == "null") for b in branches)
    return False


def _scalar_or_scalar_array(node: Any) -> bool:
    if _is_scalar(node):
        return True
    if not isinstance(node, Mapping):
        return False
    declared = node.get("type")
    return declared == "array" and _is_scalar(node.get("items"))


def _types(node: Any) -> frozenset[str] | None:
    """The type names a schema node declares, or None when it declares none this check can read."""
    if not isinstance(node, Mapping):
        return None
    declared = node.get("type")
    names = [declared] if isinstance(declared, str) else declared if isinstance(declared, list) else None
    if not names or not all(isinstance(n, str) and n in _TYPE_NAMES for n in names):
        return None
    return frozenset(names)


def _widen(types: frozenset[str]) -> frozenset[str]:
    return types | _NUMERIC if types & _NUMERIC else types


def _can_meet(actual: frozenset[str], expected: frozenset[str]) -> bool:
    """`integer` and `number` meet both ways: an integer is a number, and a number may be a whole one."""
    return bool(_widen(actual) & _widen(expected))


def _bindings(task: PlanTask) -> Iterator[tuple[str, str, InputBinding]]:
    """(kind, name, binding) for every binding a task carries."""
    for name, binding in task.input_bindings.items():
        yield "input_bindings", name, binding
    if task.when is not None:
        yield "when", "", task.when.path
    if task.poll is not None:
        yield "poll", "", task.poll.until.path
    if task.compensation is not None:
        for name, binding in task.compensation.input_bindings.items():
            yield "compensation", name, binding
    for n, evidence in enumerate(task.approval_evidence):
        yield "approval_evidence", str(n), evidence.binding


def _binding_issues(
    run: _Run,
    task: PlanTask | None,
    index: int | None,
    kind: str,
    name: str,
    binding: InputBinding,
    ancestry: Ancestry | None,
) -> list[PlanIssue]:
    where: dict[str, JsonValue] = {"field": kind}
    if kind in ("input_bindings", "compensation", "output_bindings"):
        where["argument"] = _safe_name(name)
    elif kind == "approval_evidence":
        where["entry"] = int(name)

    def issue(reason: str) -> PlanIssue:
        return _issue("plan.binding_invalid", reason, task=task, index=index, **where)

    try:
        segments = parse_path(binding.path)
    except PathError:
        return [issue("path_syntax")]
    if len(binding.path) <= _MAX_PATH_LENGTH:
        where["path"] = binding.path
    producer = run.by_id.get(binding.task_id)
    if producer is None:
        return []  # no such task: check 6's (or a task check 2 set aside)
    found: list[PlanIssue] = []
    if producer.optional:
        found.append(issue("optional_task"))
    if task is not None:
        tid, ref = task.task_id, binding.task_id
        in_cycle = tid in run.in_cycle or ref in run.in_cycle
        earlier = ancestry is not None and ancestry.runs_before(ref, tid)
        if kind == "compensation" and ref != tid:
            found.append(issue("not_the_compensated_task"))
        elif kind in ("when", "approval_evidence") and not in_cycle and not earlier:
            found.append(issue("not_an_earlier_task"))
        elif kind == "poll" and ref != tid and not in_cycle and not earlier:
            found.append(issue("not_an_earlier_task"))
    facts = run.facts.get(binding.task_id)
    if facts is None:
        return found  # the producer's capability did not resolve (checks 3, 4)
    resolved = (
        resolve_in_schema(facts.output_schema, segments)
        if facts.output_schema is not None
        else Resolved("unknown_allowed")  # no output schema: the invoker accepts any output
    )
    if resolved.outcome == "invalid":
        found.append(issue("path_not_in_output"))
    elif kind == "approval_evidence" and not (
        resolved.outcome == "found" and _scalar_or_scalar_array(resolved.node)
    ):
        found.append(issue("evidence_not_scalar"))
    elif (
        resolved.outcome == "found"
        and not resolved.branched  # one reading among several: the type rule says nothing
        and task is not None
        and kind in ("input_bindings", "compensation")
    ):
        consumer = (run.facts if kind == "input_bindings" else run.compensations).get(task.task_id)
        mismatch = _type_mismatch(resolved.node, consumer, name)
        if mismatch is not None:
            actual, expected = mismatch
            found.append(
                _issue(
                    "plan.binding_invalid",
                    "type_mismatch",
                    task=task,
                    index=index,
                    **where,
                    expected=[str(t) for t in sorted(expected)],
                    actual=[str(t) for t in sorted(actual)],
                )
            )
    return found


def _type_mismatch(
    produced: Any, consumer: CapabilityFacts | None, name: str
) -> tuple[frozenset[str], frozenset[str]] | None:
    """(actual, expected) when the producer's node and the argument's node both declare a type and the two can
    never meet; None whenever either side is uncertain (no type, branches, a path into an open object)."""
    if consumer is None or consumer.input_schema is None:
        return None
    actual = _types(produced)
    expected = _types(definite_child(consumer.input_schema, name))
    if actual is None or expected is None or _can_meet(actual, expected):
        return None
    return actual, expected


def check_09_bindings(run: _Run) -> list[PlanIssue]:
    """Check 9: every binding path parses and resolves against the producing capability's output schema
    (`unknown_allowed` is accepted); an evidence binding ends at a scalar or an array of scalars; a
    compensation binds only to its own task's output; a condition, a poll and evidence read a task that runs
    earlier (a poll may read its own); no binding names an optional task; and an input binding — a task's or
    a compensation's — whose resolved output type and argument type are both declared can meet (02 §9.1: a
    plan is fixed before its first task runs, so a mismatch found at task three cannot be revised)."""
    issues: list[PlanIssue] = []
    needs_order = any(t.when is not None or t.poll is not None or t.approval_evidence for _, t in run.kept)
    ancestry = Ancestry(run.tasks()) if needs_order else None
    for index, task in run.kept:
        for kind, name, binding in _bindings(task):
            issues += _binding_issues(run, task, index, kind, name, binding, ancestry)
    for name, binding in run.plan.output_bindings.items():
        issues += _binding_issues(run, None, None, "output_bindings", name, binding, ancestry)
    return issues


# ========================================================================================= check 10: budget


def check_10_budget(run: _Run) -> list[PlanIssue]:
    """Check 10: tasks ≤ `max_tasks`; longest path (tasks on it) ≤ twice `max_agent_hops`; widest level ≤
    four times `max_parallel_tasks`."""
    estimated = run.estimated()
    limits = (
        ("max_tasks", estimated["tasks"], run.budget.max_tasks),
        ("depth", estimated["depth"], run.budget.max_agent_hops * 2),
        ("max_parallel", estimated["max_parallel"], run.budget.max_parallel_tasks * 4),
    )
    return [
        _issue("plan.budget_exceeded", name, limit=name, value=value, allowed=allowed)
        for name, value, allowed in limits
        if value > allowed
    ]


# ================================================================================== check 11: idempotency


def check_11_idempotency(run: _Run) -> list[PlanIssue]:
    """Check 11: a side-effecting task's capability is idempotent or declares a `reconcile` look-up, or the
    task carries a compensation — a write whose outcome is unknown must be safe to settle (05 §6.8)."""
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        facts = run.facts.get(task.task_id)
        if facts is None or not facts.side_effect:
            continue
        if facts.idempotent or facts.reconcilable or task.compensation is not None:
            continue
        issues.append(
            _issue(
                "plan.side_effect_without_idempotency",
                "unsafe_write",
                task=task,
                index=index,
                capability_id=facts.capability_id,
            )
        )
    return issues


# ============================================================================ check 12: what a model may do


def _model_plan_fields(task: PlanTask) -> list[str]:
    present = []
    if task.when is not None:
        present.append("when")
    if task.poll is not None:
        present.append("poll")
    if task.compensation is not None:
        present.append("compensation")
    if task.approval_evidence:
        present.append("approval_evidence")
    return present


def check_12_model_plan(run: _Run) -> list[PlanIssue]:
    """Check 12: a `planner` or `compound` plan has no `when`, `poll`, `compensation`, `approval_evidence` or
    `output_bindings` and no side-effecting task; a `planner` plan nothing above tier R1 (a compound plan may
    hold the R2 read the direct path would have run), no `optional` task and no `capability_version` other
    than the one the platform resolves unpinned (absent, or that version: a normalised plan validates as the
    original did); no plan a task — or a compensation, which becomes one — of tier R4; a polling task's
    capability is side-effect free and polls at most 500 times."""
    issues: list[PlanIssue] = []
    model_written = run.source in ("planner", "compound")
    if model_written and run.plan.output_bindings:
        issues.append(_issue("plan.forbidden_content", "not_in_model_plan", field="output_bindings"))
    for index, task in run.kept:
        facts = run.facts.get(task.task_id)
        if model_written:
            for name in _model_plan_fields(task):
                issues.append(
                    _issue("plan.forbidden_content", "not_in_model_plan", task=task, index=index, field=name)
                )
            if facts is not None and facts.side_effect:
                issues.append(
                    _issue("plan.forbidden_content", "side_effect_in_model_plan", task=task, index=index)
                )
        if facts is not None:
            tier = _rank(_TIERS, facts.risk_tier, unknown=len(_TIERS))
            if run.source == "planner" and tier > 1:
                issues.append(
                    _issue(
                        "plan.forbidden_content",
                        "tier_above_r1",
                        task=task,
                        index=index,
                        tier=facts.risk_tier,
                    )
                )
            if tier >= 4:
                issues.append(_issue("plan.forbidden_content", "r4_task", task=task, index=index))
        if run.source == "planner":
            # A model does not decide which step an answer can do without (05 §13), and the planner was shown
            # the schemas of the version the platform resolves: it pins no other.
            if task.optional:
                issues.append(_issue("plan.forbidden_content", "optional_task", task=task, index=index))
            pinned = task.capability_version
            if (
                pinned is not None
                and facts is not None
                and pinned != run.current_versions.get(task.task_id, facts.version)
            ):
                issues.append(_issue("plan.forbidden_content", "pinned_version", task=task, index=index))
        undo = run.compensations.get(task.task_id)
        if undo is not None and _rank(_TIERS, undo.risk_tier, unknown=len(_TIERS)) >= 4:
            # A compensation becomes an `undo_` task: "no task of tier R4" covers it.
            issues.append(
                _issue("plan.forbidden_content", "r4_task", task=task, index=index, field="compensation")
            )
        poll = task.poll
        if poll is not None:
            if facts is not None and facts.side_effect:
                issues.append(_issue("plan.forbidden_content", "poll_on_side_effect", task=task, index=index))
            if poll.timeout_seconds > _MAX_POLLS * poll.interval_seconds:
                issues.append(_issue("plan.forbidden_content", "poll_iterations", task=task, index=index))
    return issues


# ==================================================================================== check 13: content


def _content_issues(
    task: PlanTask, index: int, literal: Mapping[str, JsonValue], facts: CapabilityFacts, where: str
) -> list[PlanIssue]:
    issues: list[PlanIssue] = []
    for name, value in literal.items():
        # The argument's own name is scanned with its value: an open schema takes names the model chose.
        findings = scan({name: value}, facts.input_schema)
        if not findings:
            continue
        kinds: list[JsonValue] = [str(kind) for kind in sorted({f.kind for f in findings})]
        issues.append(
            _issue(
                "plan.forbidden_content",
                "forbidden_pattern",
                task=task,
                index=index,
                field=where,
                argument=_safe_name(name),
                kinds=kinds,
                path=_safe_pointer(findings[0].path),
            )
        )
    return issues


def check_13_content(run: _Run) -> list[PlanIssue]:
    """Check 13: no string in a literal input — at any depth, keys included — is a SQL statement, a shell
    command, code that runs or an address (unless the field says `format: uri`). A tripwire over sentences:
    the patterns are statement-shaped (`aep.planning.content_rules`), so a note that says "update the address
    and set the priority" goes through."""
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        facts = run.facts.get(task.task_id)
        if facts is not None:
            issues += _content_issues(task, index, task.input, facts, "input")
        comp, undo = task.compensation, run.compensations.get(task.task_id)
        if comp is not None and undo is not None:
            issues += _content_issues(task, index, comp.input, undo, "compensation")
    return issues


# ============================================================================== check 14: classification


def _flows_down(producer: CapabilityFacts, consumer: CapabilityFacts) -> bool:
    # An unknown classification reads as the highest, an unknown ceiling as the lowest: fail closed.
    top = len(CLASSIFICATION_ORDER) - 1
    made = _rank(CLASSIFICATION_ORDER, producer.classification, unknown=top)
    allowed = _rank(CLASSIFICATION_ORDER, consumer.max_input_classification, unknown=0)
    return made > allowed


def check_14_classification(run: _Run) -> list[PlanIssue]:
    """Check 14: for each binding into a capability — a task's inputs, a compensation's — the producer's
    `data.classification` is at most the consumer's `data.maxInputClassification`."""
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        pairs: list[tuple[str, str, InputBinding, CapabilityFacts | None]] = [
            ("input_bindings", n, b, run.facts.get(task.task_id)) for n, b in task.input_bindings.items()
        ]
        if task.compensation is not None:
            undo = run.compensations.get(task.task_id)
            pairs += [("compensation", n, b, undo) for n, b in task.compensation.input_bindings.items()]
        for where, name, binding, consumer in pairs:
            producer = run.facts.get(binding.task_id)
            if consumer is None or producer is None or binding.task_id not in run.by_id:
                continue
            if _flows_down(producer, consumer):
                issues.append(
                    _issue(
                        "plan.data_policy_violation",
                        "classification",
                        task=task,
                        index=index,
                        field=where,
                        argument=_safe_name(name),
                        producer=binding.task_id,
                        classification=producer.classification,
                        max_input_classification=consumer.max_input_classification,
                    )
                )
    return issues


# =================================================================================== check 15: grounding


def check_15_grounding(run: _Run) -> list[PlanIssue]:
    """Check 15 (planner plans only): a bound input has no literal at all (`bound_input`), and every other
    literal leaf comes from the request (`ungrounded`) — `aep.planning.grounding`. One issue per argument,
    `details = {"argument": a}`; never the value."""
    if run.source != "planner" or run.grounds is None:
        return []
    issues: list[PlanIssue] = []
    for index, task in run.kept:
        facts = run.facts.get(task.task_id)
        if facts is None:
            continue
        for name in bound_literals(task, facts):
            issues.append(
                _issue(
                    "plan.ungrounded_argument",
                    "bound_input",
                    task=task,
                    index=index,
                    argument=_safe_name(name),
                )
            )
        for name in ungrounded_arguments(task, facts, run.grounds):
            issues.append(
                _issue(
                    "plan.ungrounded_argument",
                    "ungrounded",
                    task=task,
                    index=index,
                    argument=_safe_name(name),
                )
            )
    return issues


# ================================================================================================ running


def _policy_summary(
    view: CapabilityView, literal: Mapping[str, JsonValue], bound: Mapping[str, InputBinding]
) -> dict[str, JsonValue]:
    """`policy_arguments_summary` — the invoker's — over what the plan knows of the arguments: the literal
    input, and each literal `inputDefaults` value for a name neither written nor bound (a `$ctx.` default is
    not known until preflight, a bound argument not until its producer has run)."""
    known: dict[str, JsonValue] = dict(literal)
    for name, default in view.input_defaults.items():
        if name in known or name in bound or (isinstance(default, str) and default.startswith(_CTX)):
            continue
        known[name] = default
    return policy_arguments_summary(known, view.policy_arguments)


def _guarded(number: int, check: Callable[[], list[PlanIssue]]) -> list[PlanIssue]:
    """A check that raises has found a defect, not a plan: the plan is invalid, and the log says which check
    by class name. Never a plan that passed because a check did not run."""
    try:
        return check()
    except PlatformError:
        raise
    except Exception as exc:
        _log.error("plan.check_failed", check=number, error=type(exc).__name__)
        return [_issue("plan.schema_invalid", "check_failed", check=number)]


def _static_checks(run: _Run) -> list[Callable[[], list[PlanIssue]]]:
    return [
        lambda: check_06_references(run),
        lambda: check_07_cycle(run),
        lambda: check_08_inputs(run),
        lambda: check_09_bindings(run),
        lambda: check_10_budget(run),
        lambda: check_11_idempotency(run),
        lambda: check_12_model_plan(run),
        lambda: check_13_content(run),
        lambda: check_14_classification(run),
        lambda: check_15_grounding(run),
    ]


def _start(
    plan: object, source: PlanSource, grounding: PlanGrounding | None, budget: ExecutionBudget
) -> _Run | PlanValidationReport:
    """Check 1, and the planner's declining; a report when either ends the validation."""
    parsed, digest = _check_01(plan, source)
    if isinstance(parsed, PlanIssue):
        return _report([parsed], {}, plan_hash=digest)
    if source == "planner" and not parsed.tasks:
        return _report([_issue("plan.not_possible", "declined")], {}, plan_hash=digest)
    return _Run(
        plan=parsed,
        source=source,
        offered=grounding.offered if grounding is not None else frozenset(),
        grounds=ground(grounding) if grounding is not None and source == "planner" else None,
        budget=budget,
        plan_hash=digest,
    )


def _report(
    issues: list[PlanIssue],
    estimated: dict[str, int],
    run: _Run | None = None,
    *,
    plan_hash: str = "",
) -> PlanValidationReport:
    """The report. An invalid plan pauses for nothing: its approvals and confirmations are empty."""
    valid = not issues
    return PlanValidationReport(
        valid=valid,
        issues=issues,
        resolved_versions=dict(run.resolved_versions) if run is not None else {},
        approvals_required=list(run.approvals) if run is not None and valid else [],
        confirmations_required=list(run.confirmations) if run is not None and valid else [],
        estimated=estimated or {"tasks": 0, "depth": 0, "max_parallel": 0},
        plan_hash=run.plan_hash if run is not None else plan_hash,
    )


def _finish(report: PlanValidationReport, source: PlanSource) -> PlanValidationReport:
    codes = sorted({issue.code for issue in report.issues})
    if report.valid:
        counters.inc(VALIDATIONS_COUNTER, source=source, outcome="valid", code="none")
    for code in codes:
        counters.inc(VALIDATIONS_COUNTER, source=source, outcome="invalid", code=code)
    _log.info(
        "plan.validated",
        source=source,
        valid=report.valid,
        codes=codes,
        issues=len(report.issues),
        tasks=report.estimated.get("tasks", 0),
    )
    return report


def _check_arguments(source: object, grounding: object) -> None:
    if source not in PLAN_SOURCES:
        raise ValueError(f"source must be one of {PLAN_SOURCES}")
    if source == "planner" and grounding is None:
        raise ValueError("a planner plan is validated with its grounding (02 §9.3)")
    if grounding is not None and not isinstance(grounding, PlanGrounding):
        raise TypeError("grounding must be a PlanGrounding")


class PlanValidator:
    """Holds the registry and the policy service (02 §9.3); `hosts` is the deployment's host lists, from which
    a capability's tool is judged to reach outside (02 §20.8), as the invoker judges it."""

    def __init__(
        self, registry: CurrentSnapshot | RegistrySnapshot, policy: PolicyService, hosts: HostLists
    ) -> None:
        self._registry = registry
        self._policy = policy
        self._hosts = hosts

    async def _snapshot(self) -> RegistrySnapshot:
        if isinstance(self._registry, RegistrySnapshot):
            return self._registry
        return await self._registry.current()

    async def validate(
        self,
        plan: object,
        ctx: RequestContext,
        *,
        source: PlanSource,
        grounding: PlanGrounding | None = None,
    ) -> PlanValidationReport:
        """The report on `plan` — a `Plan`, a draft, or the data a model returned. `ValueError` for a planner
        plan without `grounding` (a programming error, not a plan issue); `policy.unavailable` when policy
        cannot decide. Anything wrong with the plan itself is an issue in the report."""
        _check_arguments(source, grounding)
        started = _start(plan, source, grounding, ctx.budget)
        if isinstance(started, PlanValidationReport):
            return _finish(started, source)
        run = started
        snapshot = await self._snapshot()
        catalogue = _SnapshotCatalogue(snapshot, ctx.tenant_id)
        issues = _guarded(2, lambda: check_02_task_ids(run))
        linked = _guarded(7, run.link)
        if linked:  # no graph to read: what checks 1 and 2 found, and the defect
            return _finish(_report(issues + linked, run.estimated(), run), source)
        issues += _guarded(3, lambda: check_03_capabilities(run, catalogue))
        issues += _guarded(4, lambda: check_04_availability(run, catalogue))
        later: list[PlanIssue] = []
        for number, check in enumerate(_static_checks(run), start=6):
            later += _guarded(number, check)
        # Check 5 is asked last, and only of a plan the other fourteen accepted: a decision is stored and
        # audited, and a plan that will not run must not be able to write one (02 §9.3). Its issues stand in
        # their place in the order.
        if not issues and not later:
            try:
                issues += await self._check_05_policy(run, ctx, snapshot)
            except PlatformError:
                raise
            except Exception as exc:
                _log.error("plan.check_failed", check=5, error=type(exc).__name__)
                issues.append(_issue("plan.schema_invalid", "check_failed", check=5))
        return _finish(_report(issues + later, run.estimated(), run), source)

    # ------------------------------------------------------------------------------------ check 5: policy

    def _reaches_outside(self, snapshot: RegistrySnapshot, view: CapabilityView) -> bool:
        """`is_external` over the hosts of the capability's tool, computed as the invoker does (05 §7)."""
        if view.execution_type != "tool" or not view.tool_ref:
            return False
        tool_id, _, major = view.tool_ref.partition("@")
        if not major.isdigit():
            return False
        try:
            tool = snapshot.tool(tool_id, major)
        except PlatformError:
            return False  # a stopped tool: the invoker refuses the task before policy is asked
        return tool is not None and is_external(tool.allowed_hosts, self._hosts)

    async def _check_05_policy(
        self, run: _Run, ctx: RequestContext, snapshot: RegistrySnapshot
    ) -> list[PlanIssue]:
        """Check 5: `capability.invoke` decided by `PolicyService.authorize` — stored and audited — for each
        task (05 §5.2), with the plan's execution mode and the arguments policy reads (`policyArguments`) as
        far as the plan knows them: the task's literal input, and a literal `inputDefaults` value for a name
        the task neither writes nor binds. A bound argument is unknown until its producer has run: it is
        absent, and the invoker decides again with the resolved arguments (05 §7), so for it the pre-check is
        a prediction and nothing is enforced here that is not enforced there.

        Tasks in topological order with `confirmation = "none"` until a side-effecting task has carried the
        confirmation obligation, `"inherited"` after it (02 §9.3), so one task is normally named. An approval
        or a confirmation is not an issue: the task is listed. A compensation's capability is asked too, with
        `compensation = True`: an undo the caller may not run refuses the plan before its first step; an undo
        carries no obligation (05 §6.6), so nothing of its decision is listed.

        One decision per distinct (capability, version, confirmation state, compensation, summary). It runs
        after the other checks and only when they found nothing (`validate`): a plan that will not run — one
        past `max_tasks` among them — writes no decision."""
        issues: list[PlanIssue] = []
        position = {task.task_id: index for index, task in run.kept}
        state: Confirmation = "none"
        asked: dict[tuple[str, str, str, bool, bytes], PolicyDecision] = {}

        async def decide(
            view: CapabilityView,
            literal: Mapping[str, JsonValue],
            bound: Mapping[str, InputBinding],
            confirmation: Confirmation,
            compensation: bool,
        ) -> PolicyDecision:
            summary = _policy_summary(view, literal, bound)
            key = (view.capability_id, view.version, confirmation, compensation, canonical_json(summary))
            decision = asked.get(key)
            if decision is None:
                decision = await self._policy.authorize(
                    "capability.invoke",
                    capability_resource(
                        view, enabled=True, reaches_outside=self._reaches_outside(snapshot, view)
                    ),
                    ctx,
                    arguments_summary=summary,
                    execution_mode=run.plan.execution_mode,
                    confirmation=confirmation,
                    compensation=compensation,
                )
                asked[key] = decision
            return decision

        for tid in run.order:
            task = run.by_id[tid]
            facts = run.facts.get(tid)
            if facts is not None and facts.view is not None:
                view = facts.view
                decision = await decide(view, task.input, task.input_bindings, state, False)
                if not decision.allow:
                    issues.append(
                        _issue(
                            "plan.unauthorized_task",
                            "denied",
                            task=task,
                            index=position[tid],
                            capability_id=view.capability_id,
                        )
                    )
                else:
                    if decision.obligations.require_approval.required:
                        run.approvals.append(tid)
                    if decision.obligations.require_confirmation.required:
                        run.confirmations.append(tid)
                        if facts.side_effect:
                            state = "inherited"
            comp, undo = task.compensation, run.compensations.get(tid)
            if comp is not None and undo is not None and undo.view is not None:
                decision = await decide(undo.view, comp.input, comp.input_bindings, "none", True)
                if not decision.allow:
                    issues.append(
                        _issue(
                            "plan.unauthorized_task",
                            "denied",
                            task=task,
                            index=position[tid],
                            field="compensation",
                            capability_id=undo.view.capability_id,
                        )
                    )
        # Issues in plan order, like every other check's.
        return sorted(issues, key=lambda i: position.get(i.task_id or "", 0))

    # ------------------------------------------------------------------------------------------ normalise

    def normalise(self, plan: Plan, report: PlanValidationReport) -> Plan:
        """The plan that will be stored and executed: every task's version pinned from
        `report.resolved_versions`, the producers its bindings name added to `depends_on`, the tasks in stable
        topological order (ties by original position). Nothing else changes. Only a valid plan, with the
        report `validate` gave it, is normalised: anything else is a programming error (`ValueError`) — the
        plan's hash must be the report's `plan_hash` (a plan changed after it was validated, or another plan
        with the same ids, is refused), and its ids, task count and versions the report's."""
        if not report.valid:
            raise ValueError("only a valid plan is normalised")
        if not isinstance(plan, Plan):
            raise ValueError("normalise takes a Plan, with its id")
        parsed = Plan.model_validate(plan.model_dump(), strict=True)
        if not report.plan_hash or plan_hash(parsed) != report.plan_hash:
            raise ValueError("the report does not belong to this plan")
        ids = [task.task_id for task in parsed.tasks]
        if (
            set(report.resolved_versions) != set(ids)
            or len(set(ids)) != len(ids)
            or report.estimated.get("tasks") != len(ids)
        ):
            raise ValueError("the report does not belong to this plan")
        tasks: dict[str, PlanTask] = {}
        for task in parsed.tasks:
            version = report.resolved_versions[task.task_id]
            if task.capability_version is not None and task.capability_version != version:
                raise ValueError("the report does not belong to this plan")
            depends = list(
                dict.fromkeys([*task.depends_on, *(b.task_id for b in task.input_bindings.values())])
            )
            tasks[task.task_id] = task.model_copy(
                update={"capability_version": version, "depends_on": depends}
            )
        order = topological_order(list(tasks.values()))
        return parsed.model_copy(update={"tasks": [tasks[tid] for tid in order]})


# ========================================================================================= plan examples


def _json_of(value: Any) -> Any:
    """YAML reads `2026-12-01` as a date; an example means the text."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_of(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json_of(v) for v in value]
    return value


def _one_line(issue: PlanIssue) -> str:
    """An issue as the pack validator prints it: code, task, message, and the names it carries."""
    parts = [issue.code]
    if issue.task_id is not None:
        parts.append(f"task `{issue.task_id}`")
    text = ": ".join(parts) + f": {issue.message}"
    shown = [
        f"{key} {value}"
        for key in ("argument", "field", "capability_id", "ref", "path", "limit")
        if isinstance(value := issue.details.get(key), str | int)
    ]
    return text + (f" ({', '.join(shown)})" if shown else "")


class ExampleChecker:
    """The `PlanExampleChecker` port (WP-1.2), which rule C10 calls for each plan example of a pack (08 §12).

    An example is validated as a `planner` plan with the checks that need no caller and no tenant — 1 to 3,
    the type part of 4, and 6 to 15 — capabilities resolved from the bundle being validated and the packs it
    declares it depends on (`existing`, the items the registry holds), the example's `request` and `entities`
    as the grounding and the intent's capabilities as what was offered. No policy is asked, no tenant's
    enablement is read, no file is opened: the bundle is already loaded. The budget is the platform's default.
    """

    def check(
        self,
        tasks: Sequence[Mapping[str, Any]],
        intent_spec: Any,
        entities: Mapping[str, Any],
        request: str,
        bundle: Any,
        *,
        existing: Mapping[tuple[str, str], Any] | None = None,
    ) -> list[str]:
        if not isinstance(bundle, PackBundle):
            raise TypeError("the bundle being validated is a PackBundle")
        try:
            grounding = PlanGrounding(
                offered=frozenset(str(c) for c in getattr(intent_spec, "capabilities", [])),
                user_text=request if isinstance(request, str) else "",
                entities=_json_of(dict(entities)),
            )
        except (ValidationError, TypeError, ValueError):
            return ["plan.schema_invalid: the example's entities are not JSON values"]
        plan = {
            "plan_id": "plan_example",
            "goal": grounding.user_text,
            "execution_mode": MODE_OF_SOURCE["planner"],
            "tasks": _json_of(list(tasks)),
        }
        report = self.report(plan, grounding, Index(bundle, existing or {}))
        return [_one_line(issue) for issue in report.issues]

    @staticmethod
    def report(plan: object, grounding: PlanGrounding, ix: Index) -> PlanValidationReport:
        started = _start(plan, "planner", grounding, ExecutionBudget())
        if isinstance(started, PlanValidationReport):
            return started
        run = started
        catalogue = _BundleCatalogue(ix)
        issues = _guarded(2, lambda: check_02_task_ids(run))
        linked = _guarded(7, run.link)
        if linked:
            return _report(issues + linked, run.estimated(), run)
        issues += _guarded(3, lambda: check_03_capabilities(run, catalogue))
        issues += _guarded(4, lambda: check_04_availability(run, catalogue))
        for number, check in enumerate(_static_checks(run), start=6):
            issues += _guarded(number, check)
        return _report(issues, run.estimated(), run)
