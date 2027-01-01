"""The model planner and the planning loop (05 §5.1, 02 §9.1, §9.3; WP-4.3).

A model's plan is a **proposal**. `ModelPlanner.propose` asks the model for a `PlanDraft` — a `Plan` without
an id — and reads what comes back; `PlanningService.plan` gives each proposal an id of the platform's,
validates it with the grounding built from the user's own words, stores it with its report, and returns only
the normalised plan of a valid report. Nothing here executes anything, and nothing here repairs a plan: a plan
the validator refuses goes back to the model with the issues, or the request is refused.

**What the model is shown** (the seven parts of 05 §5.1, in order). The system message holds what the
platform and the pack's author wrote: the prompt file `platform.planner@2` (the role, the output contract,
the rules), up to three plan examples of the intent as `Request:`, `Values:`, `Plan:` blocks — only those
whose every task uses a capability of this call's catalogue, so the prompt names nothing the catalogue does
not — the catalogue as compact JSON (id, title, description, input and output schema, free-text inputs, bound
inputs) and the plan's task limits. The user message holds what came from the request: "Values from the
request", a compact JSON object of entity name -> `{"value", "label"}`, then the goal — the classifier's
stand-alone wording when it wrote one, after a clarification the message asked about and the reply,
otherwise the message. No conversation, no subject, no data, no tool result: the input has no field for any of
them (`PlannerInput`), and the call's context (tenant, request, pseudonymous subject reference) travels beside
the input to the gateway, never into the prompt.

**The catalogue** is the intent's capabilities that are enabled for the tenant and authorised for the caller
(the routing decision's authorised candidates), each read again from the registry; one that has a side effect,
is above tier R1 or is a workflow is left out even if a manifest listed it (rule SF19 should have refused the
pack; this is the second line, and the validator's checks 3 and 12 the third).

**Structured output.** The response schema is `PlanDraft`'s with `tasks[].capability_id` an `enum` of the
catalogue's ids, `execution_mode` the planner's one mode, and the fields only an authored workflow may hold —
`when`, `poll`, `compensation`, `approval_evidence`, `output_bindings` — removed altogether, as are a task's
`optional` and `capability_version`: a planner's task is needed or it is not in the plan, and the platform
resolves versions (check 12 refuses either if a model writes it anyway). The reply is read
with `ModelGateway.chat` and parsed here, not with `structured`: `structured` adds a repair call of its own
after a reply that does not parse (02 §15), which would let one proposal cost two model calls. Here a reply
that is not a `PlanDraft` is handed to the validator as the data the model returned; check 1 refuses it with
the location of each fault and never its value, and it is revised like any other refused plan. So the loop
makes **at most three model calls** — one proposal and two revisions — whatever a model returns. A `plan_id`
the model writes is dropped before the draft is read (the platform assigns the id); `reasoning_summary` is cut
to 500 characters before the draft is read, so before storage.

**The loop** (05 §5.1): one `PlanGrounding` — the offered ids, the user's own words (the message and the user
messages among the turns the classifier was shown, never the reworded goal) and the values — for every
validation of every attempt. Each attempt is stored in `runtime.plans` with its report and `revision_count`
— the normalised plan when valid, else the plan as written — and `plan.validated` is audited and put on the
progress stream in the same transaction. A valid report ends the loop. A declined plan (no tasks:
`plan.not_possible` alone) makes no revision call and the request is refused with `refuse.plan_not_possible`.
Any other refused plan is revised with its issues; the third refused plan refuses the request with
`plan.schema_invalid` and `refuse.plan_invalid`. What a revision is given of the previous attempt is the
validator's issues and nothing else — not the previous plan, not a task result, not a tool's error — at most
`MAX_FED_BACK` of them: a report's list is not capped (a 200-task plan can have hundreds), and a prompt is.
An issue carries names, ids, paths and codes, never a value (02 §9.3), so it can be shown as it is. What is
stored of a refused attempt, whether or not it parsed as a `Plan`, is at most `MAX_PLAN_BYTES` of canonical
JSON; beyond that, or when it cannot be stored as JSON, the platform's id alone.

A model error (`model.unavailable` and the like) ends planning with that error: no partial or default plan.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol

import structlog
from pydantic import JsonValue, ValidationError

from aep.auth.principal import subject_ref
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json
from aep.common.i18n import t
from aep.common.ids import IdPrefix, new_id
from aep.common.plan import MODE_OF_SOURCE, Plan, PlanGrounding, PlanIssue, PlanValidationReport
from aep.common.routing_types import EntityValue, RoutingDecision
from aep.common.types import RequestContext
from aep.models.ports import ChatMessage, ChatRequest, ModelCallContext, ModelGateway
from aep.models.prompts import PROMPT_FILES, Prompt, load_prompt
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.planning.grounding import bound_inputs, free_text_inputs
from aep.planning.models import (
    PlanDraft,
    PlanExample,
    PlannerCapability,
    PlannerConstraints,
    PlannerInput,
    PlanTask,
)
from aep.planning.validator import MAX_PLAN_BYTES, PlanValidator
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import CapabilityView, IntentView
from aep.storage.engine import Engines
from aep.storage.outbox import Outbox
from aep.storage.repositories.workflows import PlanRepository
from aep.storage.session import tenant_session

__all__ = [
    "MAX_FED_BACK",
    "MAX_MODEL_CALLS",
    "PLANNER_PROFILE",
    "AttemptRecorder",
    "ModelPlanner",
    "PlanAttempt",
    "PlanRejected",
    "Planner",
    "PlanningService",
    "StoredAttempts",
    "UnreadableDraft",
    "planner_messages",
    "planner_schema",
]

_log = structlog.get_logger(__name__)

PLANNER_PROFILE: Final = "high-accuracy-planner"
PROMPT_FILE: Final = PROMPT_FILES / "planner.md"
MAX_MODEL_CALLS: Final = 3  # one proposal and two revisions (05 §5.1, 02 §9.3)
MAX_FED_BACK: Final = 10  # issues shown to a revision
MAX_EXAMPLES: Final = 3
MAX_REASONING_CHARACTERS: Final = 500
_PLANNABLE_TIERS: Final = frozenset({"R0", "R1"})
# Fields of a task only an authored workflow may hold (02 §9.2): not in the planner's response schema at all.
_WORKFLOW_TASK_FIELDS: Final = ("when", "poll", "compensation", "approval_evidence")
# Fields of a task a planner does not write (02 §9.3 check 12): every task is needed; versions are resolved.
_PLATFORM_TASK_FIELDS: Final = ("optional", "capability_version")
_WORKFLOW_PLAN_FIELDS: Final = ("output_bindings",)
_DECLINED: Final = "plan.not_possible"


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# ============================================================================================ the prompt


def planner_schema(capability_ids: Sequence[str]) -> dict[str, JsonValue]:
    """`PlanDraft`'s JSON Schema as the model is given it: `capability_id` an `enum` of the catalogue,
    `execution_mode` the planner's one mode, the workflow-only fields and `optional` and `capability_version`
    removed (see the module)."""
    schema: dict[str, JsonValue] = PlanDraft.model_json_schema()
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name in _WORKFLOW_PLAN_FIELDS:
            properties.pop(name, None)
        properties["execution_mode"] = {"type": "string", "enum": [MODE_OF_SOURCE["planner"]]}
    defs = schema.get("$defs")
    if isinstance(defs, dict):
        task = defs.get("PlanTask")
        if isinstance(task, dict) and isinstance(task.get("properties"), dict):
            task_properties = task["properties"]
            assert isinstance(task_properties, dict)
            for name in (*_WORKFLOW_TASK_FIELDS, *_PLATFORM_TASK_FIELDS):
                task_properties.pop(name, None)
            task_properties["capability_id"] = {"type": "string", "enum": list(capability_ids)}
        # What only the removed fields referred to.
        for unused in ("Condition", "PollSpec", "CompensationSpec", "EvidenceRef"):
            defs.pop(unused, None)
    return schema


def _example_task(task: PlanTask) -> dict[str, JsonValue]:
    """A task as an example shows it: what the expert wrote, a binding always with its path."""
    shown: dict[str, JsonValue] = task.model_dump(mode="json", exclude_defaults=True)
    if task.input_bindings:
        shown["input_bindings"] = {
            name: binding.model_dump(mode="json") for name, binding in task.input_bindings.items()
        }
    return shown


def _example_block(example: PlanExample) -> str:
    tasks = [_example_task(task) for task in example.tasks]
    return "\n".join(
        [
            f"Request: {example.request}",
            f"Values: {_compact(example.entities)}",
            f"Plan: {_compact({'tasks': tasks})}",
        ]
    )


def _catalogue_entry(capability: PlannerCapability) -> dict[str, JsonValue]:
    return {
        "capability_id": capability.capability_id,
        "title": capability.title,
        "description": capability.description,
        "input_schema": capability.input_schema,
        "output_schema": capability.output_schema,
        "free_text_inputs": list(capability.free_text_inputs),
        "bound_inputs": list(capability.bound_inputs),
    }


def _issue_shown(issue: PlanIssue) -> dict[str, JsonValue]:
    """An issue as a revision is shown it: the validator's own fields, which hold no value of the plan."""
    shown: dict[str, JsonValue] = {"code": issue.code, "message": issue.message}
    if issue.task_id is not None:
        shown["task_id"] = issue.task_id
    if issue.details:
        shown["details"] = issue.details
    return shown


def planner_messages(prompt: Prompt, planner_input: PlannerInput) -> list[ChatMessage]:
    """The planner's messages: the seven parts of 05 §5.1 in order — the prompt file (1-3), the plan
    examples (4), the catalogue with the plan's limits (5) in the system message; the values (6) and the goal
    (7) in a user message — and, on a revision, the previous attempt's issues in a second user message."""
    examples = planner_input.examples[:MAX_EXAMPLES]
    example_text = (
        "\n\n".join(_example_block(e) for e in examples) if examples else "(this intent has no plan example)"
    )
    limits = planner_input.constraints
    system = "\n\n".join(
        [
            prompt.text.rstrip(),
            "Plan examples - a request, the values found in it, and the plan an expert expects:\n\n"
            + example_text,
            "Catalogue - the only capabilities a plan may use:\n"
            + _compact([_catalogue_entry(c) for c in planner_input.candidate_capabilities]),
            "Limits: "
            + _compact({"max_tasks": limits.max_tasks, "max_parallel_tasks": limits.max_parallel_tasks}),
        ]
    )
    values = {name: {"value": v.value, "label": v.label} for name, v in planner_input.entities.items()}
    request = f"Values from the request:\n{_compact(values)}\n\nGoal:\n{planner_input.user_goal}"
    messages = [ChatMessage(role="system", content=system), ChatMessage(role="user", content=request)]
    if planner_input.previous_errors:
        shown = planner_input.previous_errors[:MAX_FED_BACK]
        messages.append(
            ChatMessage(
                role="user",
                content=(
                    "The previous plan was rejected. These are the issues the platform found"
                    f" ({len(shown)} shown):\n{_compact([_issue_shown(i) for i in shown])}"
                    "\n\nWrite a new plan."
                ),
            )
        )
    return messages


# ============================================================================================ the planner


class UnreadableDraft(Exception):
    """A reply that is not a `PlanDraft`. `written` is what the model returned, for the validator to report on
    (check 1) and for storage as written: the JSON it parsed to (a `plan_id` in it dropped), or None when the
    reply was not JSON at all. Never logged or shown: it is model output."""

    def __init__(self, written: object) -> None:
        super().__init__("the reply is not a plan draft")
        self.written = written


class Planner(Protocol):
    async def propose(self, planner_input: PlannerInput, *, call: ModelCallContext) -> PlanDraft: ...


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")  # NaN, Infinity: a value JSON cannot store


def _read(content: str | None) -> object:
    try:
        return json.loads(content or "", parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        return None


class ModelPlanner:
    """One model call per proposal, with the response schema of `planner_schema` (see the module)."""

    def __init__(
        self, models: ModelGateway, *, prompt: Prompt | None = None, profile: str = PLANNER_PROFILE
    ) -> None:
        self._models = models
        self._prompt = prompt or load_prompt(PROMPT_FILE)
        self._profile = profile

    @property
    def prompt(self) -> Prompt:
        return self._prompt

    @property
    def profile(self) -> str:
        return self._profile

    async def propose(self, planner_input: PlannerInput, *, call: ModelCallContext) -> PlanDraft:
        """The model's draft; `UnreadableDraft` when the reply is not one. A model error is raised as the
        gateway raised it."""
        request = ChatRequest(
            profile=self._profile,
            messages=planner_messages(self._prompt, planner_input),
            temperature=0.0,
            response_schema=planner_schema([c.capability_id for c in planner_input.candidate_capabilities]),
            data_classification="internal",
        )
        result = await self._models.chat(request, call)
        written = _read(result.content)
        if not isinstance(written, dict):
            raise UnreadableDraft(written)
        data = dict(written)
        if data.pop("plan_id", None) is not None:
            _log.info("plan.draft_id_dropped", request_id=call.request_id)
        summary = data.get("reasoning_summary")
        if isinstance(summary, str) and len(summary) > MAX_REASONING_CHARACTERS:
            data["reasoning_summary"] = summary[:MAX_REASONING_CHARACTERS]
        try:
            return PlanDraft.model_validate(data, strict=True)
        except ValidationError:
            raise UnreadableDraft(data) from None


# ============================================================================================== attempts


@dataclass(frozen=True)
class PlanAttempt:
    """One attempt of the loop, as it is stored: `plan` is the normalised plan of a valid report, else the
    plan as written — a `Plan`, or the JSON object the model returned when it is not one."""

    plan_id: str
    plan: Plan | dict[str, JsonValue]
    report: PlanValidationReport
    revision_count: int
    profile: str
    prompt_version: str

    @property
    def status(self) -> Literal["validated", "rejected"]:
        return "validated" if self.report.valid else "rejected"


class AttemptRecorder(Protocol):
    async def record(self, ctx: RequestContext, attempt: PlanAttempt) -> None: ...


class StoredAttempts:
    """`runtime.plans`, `plan.validated` in the audit trail and on the progress stream — in one transaction,
    so an attempt that is stored is audited and streamed, or none of the three. The event carries the plan's
    id, its validity, the revision count and the issue codes; never a value of the plan."""

    def __init__(
        self,
        engines: Engines,
        clock: Clock,
        audit: AuditEmitter,
        outbox: Outbox,
        *,
        plans: PlanRepository | None = None,
    ) -> None:
        self._engines = engines
        self._clock = clock
        self._audit = audit
        self._outbox = outbox
        self._plans = plans or PlanRepository()

    async def record(self, ctx: RequestContext, attempt: PlanAttempt) -> None:
        report = attempt.report
        codes: list[JsonValue] = [*sorted({issue.code for issue in report.issues})]
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            await self._plans.insert(
                conn,
                plan=attempt.plan,
                report=report,
                tenant_id=ctx.tenant_id,
                request_id=ctx.request_id,
                source="planner",
                status=attempt.status,
                created_at=self._clock.now(),
                revision_count=attempt.revision_count,
                planner_profile=attempt.profile,
                prompt_version=attempt.prompt_version,
            )
            await self._audit.emit(
                conn,
                AuditEvent(
                    tenant_id=ctx.tenant_id,
                    event_type="plan.validated",
                    outcome="success" if report.valid else "failure",
                    actor=ctx.actor_chain,
                    subject_id=ctx.principal.subject_id,
                    target={"type": "plan", "id": attempt.plan_id},
                    request_id=ctx.request_id,
                    trace_id=ctx.trace_id,
                    details={
                        "plan_id": attempt.plan_id,
                        "source": "planner",
                        "valid": report.valid,
                        "revision_count": attempt.revision_count,
                        "codes": codes,
                        "issues": len(report.issues),
                        "tasks": report.estimated.get("tasks", 0),
                        "prompt_version": attempt.prompt_version,
                    },
                ),
            )
            await self._outbox.emit(
                conn,
                "plan.validated",
                tenant_id=ctx.tenant_id,
                request_id=ctx.request_id,
                trace_id=ctx.trace_id,
                data={
                    "plan_id": attempt.plan_id,
                    "valid": report.valid,
                    "revision_count": attempt.revision_count,
                    "codes": codes,
                },
            )


# =========================================================================================== the service


class PlanRejected(PlatformError):
    """The planning loop ended without a valid plan: declined (`plan.not_possible`) or refused after the third
    attempt (`plan.schema_invalid`). The message is the localised refusal; `plan_id` names the last stored
    attempt and `report` is its report — what `plan_only` shows."""

    def __init__(self, code: str, message: str, *, plan_id: str, report: PlanValidationReport, attempts: int):
        codes: list[JsonValue] = [*sorted({issue.code for issue in report.issues})]
        super().__init__(code, message, details={"attempts": attempts, "codes": codes})
        self.plan_id = plan_id
        self.report = report


def _storable(value: object, depth: int = 0) -> bool:
    """Whether `value` can be kept in a `jsonb` column as it is: no NUL and no lone surrogate in a string or a
    key, no number that is not finite. Check 1 says the same of a plan that parses; a reply that does not
    parse is checked here before it is stored as written."""
    if depth > 200:
        return False
    if isinstance(value, str):
        return "\x00" not in value and _encodes(value)
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return True
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    if isinstance(value, list):
        return all(_storable(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _storable(k) and _storable(v, depth + 1) for k, v in value.items())
    return False


def _encodes(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _fits(value: object) -> bool:
    """Whether a refused attempt can be stored as written: JSON a `jsonb` column keeps, and at most
    `MAX_PLAN_BYTES` of canonical JSON — the ceiling check 1 holds a plan to (05 §5.1)."""
    if not _storable(value):
        return False
    try:
        return len(canonical_json(value)) <= MAX_PLAN_BYTES
    except (TypeError, ValueError, RecursionError):
        return False


def _as_written(written: object, plan_id: str) -> dict[str, JsonValue]:
    """What is stored of an attempt that is not a `Plan`: the object the model wrote, with the platform's id,
    when it fits (`_fits`); otherwise only the id."""
    if isinstance(written, dict):
        stored: dict[str, JsonValue] = {**written, "plan_id": plan_id}
        if _fits(stored):
            return stored
    return {"plan_id": plan_id}


def _declined(report: PlanValidationReport) -> bool:
    return [issue.code for issue in report.issues] == [_DECLINED]


class PlanningService:
    """`plan(ctx, decision, *, goal, user_text)` — the loop of 05 §5.1 (see the module). `goal` is the
    classifier's stand-alone wording, else the message; `user_text` is the message followed by the user
    messages among the turns the classifier was shown. Neither is in the routing decision, which is stored:
    the request service hands them over from what routing returned and from the conversation window."""

    def __init__(
        self,
        registry: CurrentSnapshot | RegistrySnapshot,
        validator: PlanValidator,
        planner: ModelPlanner,
        attempts: AttemptRecorder,
    ) -> None:
        self._registry = registry
        self._validator = validator
        self._planner = planner
        self._attempts = attempts

    async def _snapshot(self) -> RegistrySnapshot:
        """The snapshot being served (a fixed one in a test)."""
        if isinstance(self._registry, RegistrySnapshot):
            return self._registry
        return await self._registry.current()

    async def plan(
        self, ctx: RequestContext, decision: RoutingDecision, *, goal: str, user_text: str
    ) -> tuple[Plan, PlanValidationReport]:
        """The normalised plan and its report, valid. `PlanRejected` when the planner declined or three
        plans were refused; a model error, `budget.exhausted` or `policy.unavailable` as raised."""
        snapshot = await self._snapshot()
        intent = _intent(snapshot, ctx, decision)
        catalogue = _catalogue(snapshot, ctx, decision, intent)
        if not catalogue:
            raise PlatformError("capability.unavailable", details={"reason": "no_plannable_capability"})
        names = {entity.name for entity in intent.entities}
        entities: dict[str, EntityValue] = {n: v for n, v in decision.entities.items() if n in names}
        base = PlannerInput(
            request_id=ctx.request_id,
            tenant_id=ctx.tenant_id,
            user_goal=goal,
            locale=ctx.locale,
            entities=entities,
            candidate_capabilities=catalogue,
            examples=_examples(intent, catalogue),
            constraints=PlannerConstraints(
                max_tasks=ctx.budget.max_tasks,
                max_parallel_tasks=ctx.budget.max_parallel_tasks,
                max_agent_hops=ctx.budget.max_agent_hops,
                max_runtime_seconds=ctx.budget.max_runtime_seconds,
            ),
        )
        grounding = PlanGrounding(
            offered=frozenset(c.capability_id for c in catalogue),
            user_text=user_text,
            entities={name: value.value for name, value in entities.items()},
        )
        prompt = self._planner.prompt
        call = ModelCallContext(
            tenant_id=ctx.tenant_id,
            request_id=ctx.request_id,
            subject_ref=subject_ref(ctx.tenant_id, ctx.principal.subject_id),
            purpose="plan",
            prompt_id=prompt.id,
            prompt_version=prompt.version,
        )
        previous: list[PlanIssue] = []
        last_id, last_report = (
            "",
            PlanValidationReport(
                valid=False,
                issues=[],
                resolved_versions={},
                approvals_required=[],
                confirmations_required=[],
                estimated={},
            ),
        )
        for attempt in range(MAX_MODEL_CALLS):
            planner_input = base.model_copy(update={"previous_errors": previous[:MAX_FED_BACK]})
            plan_id = new_id(IdPrefix.PLAN)
            candidate: object
            try:
                draft = await self._planner.propose(planner_input, call=call)
            except UnreadableDraft as unreadable:
                # What the model returned goes to the validator as it is, with the platform's id when it is an
                # object: check 1 names every fault by where it is, never by its value.
                written = unreadable.written
                candidate = {**written, "plan_id": plan_id} if isinstance(written, dict) else written
            except PlatformError as exc:
                if exc.code.startswith("model."):
                    # metric: aep_planner_outcomes_total{intent, outcome="unavailable"} (WP-7.1)
                    _log.warning(
                        "plan.model_failed", request_id=ctx.request_id, code=exc.code, attempt=attempt
                    )
                raise
            else:
                candidate = Plan(plan_id=plan_id, **draft.model_dump())
            report = await self._validator.validate(candidate, ctx, source="planner", grounding=grounding)
            stored: Plan | dict[str, JsonValue]
            if report.valid and isinstance(candidate, Plan):
                stored = self._validator.normalise(candidate, report)
            elif isinstance(candidate, Plan):
                # One cap for every refused attempt, parsed or not (a draft refused as too large included).
                stored = candidate if _fits(candidate.model_dump(mode="json")) else {"plan_id": plan_id}
            else:
                stored = _as_written(candidate, plan_id)
            await self._attempts.record(
                ctx,
                PlanAttempt(
                    plan_id=plan_id,
                    plan=stored,
                    report=report,
                    revision_count=attempt,
                    profile=self._planner.profile,
                    prompt_version=f"{prompt.id}@{prompt.version}",
                ),
            )
            _log.info(
                "plan.attempt",
                request_id=ctx.request_id,
                plan_id=plan_id,
                attempt=attempt,
                valid=report.valid,
                codes=sorted({issue.code for issue in report.issues}),
            )
            if report.valid and isinstance(stored, Plan):
                # metric: aep_planner_outcomes_total{intent, outcome=first_try (attempt 0) | revised} (WP-7.1)
                return stored, report
            if _declined(report):
                # metric: aep_planner_outcomes_total{intent, outcome="not_possible"} (WP-7.1)
                titles = ", ".join(c.title for c in catalogue)
                raise PlanRejected(
                    "plan.not_possible",
                    t("refuse.plan_not_possible", ctx.locale, titles=titles),
                    plan_id=plan_id,
                    report=report,
                    attempts=attempt + 1,
                )
            previous = list(report.issues)
            last_id, last_report = plan_id, report
        # metric: aep_planner_outcomes_total{intent, outcome="rejected"} (WP-7.1)
        raise PlanRejected(
            "plan.schema_invalid",
            t("refuse.plan_invalid", ctx.locale),
            plan_id=last_id,
            report=last_report,
            attempts=MAX_MODEL_CALLS,
        )


# ====================================================================================== what it reads


def _intent(snapshot: RegistrySnapshot, ctx: RequestContext, decision: RoutingDecision) -> IntentView:
    intent = next((i for i in snapshot.intents_for(ctx.tenant_id) if i.intent_id == decision.intent), None)
    if intent is None or intent.strategy != "plan":
        # The decision named it a moment ago, in a snapshot this one replaced.
        raise PlatformError("capability.unavailable", details={"reason": "plan_intent_not_available"})
    return intent


def _plannable(view: CapabilityView) -> bool:
    """Read-only, tier R0 or R1, not a workflow: what a model may sequence (02 §9.1, rule SF19)."""
    return not view.side_effect and view.risk_tier in _PLANNABLE_TIERS and view.execution_type != "workflow"


def _catalogue(
    snapshot: RegistrySnapshot, ctx: RequestContext, decision: RoutingDecision, intent: IntentView
) -> list[PlannerCapability]:
    """The intent's capabilities, in the intent's order, that routing found authorised for the caller and the
    registry still serves enabled for the tenant, and that a model may sequence."""
    authorised = {c.capability_id for c in decision.candidates if c.authorized}
    catalogue: list[PlannerCapability] = []
    for capability_id in dict.fromkeys(intent.capabilities):
        if capability_id not in authorised or not snapshot.is_enabled(ctx.tenant_id, capability_id):
            continue
        view = snapshot.capability(capability_id)
        if view is None or not _plannable(view):
            continue
        catalogue.append(
            PlannerCapability(
                capability_id=view.capability_id,
                version=view.version,
                title=view.title,
                description=view.description,
                input_schema=dict(view.input_schema or {}),
                output_schema=dict(view.output_schema or {}),
                free_text_inputs=free_text_inputs(view),
                bound_inputs=bound_inputs(view),
            )
        )
    return catalogue


def _examples(intent: IntentView, catalogue: Sequence[PlannerCapability]) -> list[PlanExample]:
    """Up to three of the intent's plan examples, as the registry stored them. One whose tasks do not read as
    plan tasks is left out (rule C10 validated every example with the pack), and so is one with a task whose
    capability is not in this call's catalogue (05 §5.1): the prompt names nothing the caller was not
    offered."""
    offered = {capability.capability_id for capability in catalogue}
    examples: list[PlanExample] = []
    for stored in intent.plan_examples:
        try:
            tasks = [PlanTask.model_validate(task) for task in stored.tasks]
        except ValidationError:
            continue
        if any(task.capability_id not in offered for task in tasks):
            continue
        examples.append(PlanExample(request=stored.request, entities=dict(stored.entities), tasks=tasks))
        if len(examples) == MAX_EXAMPLES:
            break
    return examples
