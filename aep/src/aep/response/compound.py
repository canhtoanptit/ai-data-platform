"""A compound request's answer (05 §13, 02 §5.2 `parts[]`): every part answered or accounted for, with no
model call.

`render_compound(decision, state, outputs, locale)` assembles it from the stored decision's parts, in message
order:

- a `run` part whose task `succeeded` is `answered`, and its `output` is what its own capability's renderer
  made of its stored result (`outputs`, by task id) — text, data, citations, artifacts, interpretation and
  warnings, exactly as the same request asked alone, each next to the evidence that was checked against it;
- a `run` part whose task did not succeed is `failed`, with the task's error and `compound.failed`;
- `needs_input`: the part's clarification and `compound.needs_input` with its question;
- `deferred`: `compound.deferred.<reason>`, quoting the part's wording for the user to send on its own;
- `refused`: the part's refusal — the text and the error a single request gets, naming nothing it may not.

`output.text` is each part's wording in bold (`compound.part_heading`) with its answer or sentence below,
parts separated by a blank line, and a last line `compound.more_parts` when the decision holds
`parts_dropped` (the model named more parts than the classifier keeps). The part's wording is a value a
template interpolates: in the heading and in the deferred sentences it is one line, escaped for Markdown by
`aep.common.templates.markdown_value` (05 §13), so a part cannot close its own heading and write another's;
`output.parts[i].text` keeps it as it is. The top level has no data, citations, artifacts or interpretation —
nothing is lifted out of a part — and the warning `compound_answer`. A part whose own decision holds
`degraded_classification` has that warning in its own output; the top level gets it from the request's
reason codes when the request ends (`aep.runtime.finalize`).

`CompoundAnswer` is the `PlanRenderer` the finalizer uses for a plan of source `compound`: it rebuilds each
succeeded part's `CapabilityResult` from the stored output and evidence (`aep.response.stored.result_of`)
and hands it to the same `ResponseRenderer` the direct path uses. A figure an agent part's answer does not
ground adds `ungrounded_numbers` to that part and records `guard.flagged`, as the direct path does. A part
whose answer cannot be rendered is `failed` with that error; the others are still answered.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from aep.common.errors import ErrorInfo, PlatformError
from aep.common.i18n import t
from aep.common.plan import Plan, part_task_id
from aep.common.request_models import ClarificationView, OutputPart, RequestOutput
from aep.common.routing_types import PartRouting, RoutingDecision, conceals_target
from aep.common.templates import markdown_value
from aep.common.types import JsonValue
from aep.guardrails.numeric import UNGROUNDED_NUMBERS, FlagRecorder, GroundingFlag
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.response.renderer import ResponseRenderer, answer_misses
from aep.response.stored import OutputReader, result_of
from aep.response.summariser import run_actors
from aep.storage.repositories.outputs import StoredOutput
from aep.storage.repositories.requests import StoredRequest
from aep.storage.repositories.workflows import StoredTask, StoredWorkflow

__all__ = ["COMPOUND_ANSWER", "CompoundAnswer", "PartRun", "joined_interpretation", "render_compound"]

COMPOUND_ANSWER: Final = "compound_answer"  # the warning of every compound answer (02 §5.2)
# 02 §8.4 reason codes this renderer reads (routing's names; `response` does not import `routing`).
_DEGRADED: Final = "degraded_classification"
_PARTS_DROPPED: Final = "parts_dropped"
_DEFERRED: Final[Mapping[str, str]] = {
    "own_request": "compound.deferred.own_request",
    "depends_on_previous": "compound.deferred.depends_on_previous",
    "too_many_parts": "compound.deferred.too_many_parts",
}


@dataclass(frozen=True)
class PartRun:
    """How the task of a `run` part ended: its status (`succeeded`, `failed`, …) and its error."""

    status: str
    error: ErrorInfo | None = None


def _named(part: PartRouting) -> tuple[str | None, str | None]:
    """What a part routed to — none for a part that was not routed, and none for a refusal that must not say
    what it is about (02 §12.4), by the rule the result's own `routing` follows."""
    decision = part.decision
    if decision is None or conceals_target(decision):
        return None, None
    return decision.intent, decision.capability


def _entry(
    part: PartRouting,
    state: Mapping[str, PartRun],
    outputs: Mapping[str, RequestOutput],
    locale: str,
) -> tuple[OutputPart, str]:
    """One part's entry of `output.parts` and the text below its heading."""
    intent, capability = _named(part)
    base = OutputPart(
        index=part.index, text=part.text, status="answered", intent=intent, capability=capability
    )
    decision = part.decision
    if part.status == "run":
        task_id = part_task_id(part.index)
        ran, answer = state.get(task_id), outputs.get(task_id)
        if ran is not None and ran.status == "succeeded" and answer is not None:
            if (
                decision is not None
                and _DEGRADED in decision.reason_codes
                and _DEGRADED not in answer.warnings
            ):
                # Understood without the classifier's model (05 §3.5): the part's answer says so itself.
                answer = answer.model_copy(update={"warnings": [*answer.warnings, _DEGRADED]})
            return base.model_copy(update={"output": answer}), answer.text
        error = ran.error if ran is not None and ran.error is not None else None
        failed = error or PlatformError("internal.error", details={"reason": "part_not_run"}).to_error_info()
        return base.model_copy(update={"status": "failed", "error": failed}), t("compound.failed", locale)
    if part.status == "needs_input" and decision is not None and decision.clarification is not None:
        question = decision.clarification
        asked = ClarificationView(
            question=question.question, missing=question.missing, options=question.options
        )
        return (
            base.model_copy(update={"status": "needs_input", "clarification": asked}),
            t("compound.needs_input", locale, question=question.question),
        )
    if part.status == "deferred" and part.reason is not None:
        return (
            base.model_copy(update={"status": "deferred", "reason": part.reason}),
            t(_DEFERRED[part.reason], locale, text=markdown_value(part.text)),
        )
    # Refused — the single request's refusal (`TemplateResponder`): the decision's error and its message.
    refusal = decision.refusal if decision is not None else None
    if refusal is None:
        refusal = PlatformError("capability.not_found", t("refuse.unsupported", locale)).to_error_info()
    return base.model_copy(update={"status": "refused", "error": refusal}), refusal.message


def render_compound(
    decision: RoutingDecision,
    state: Mapping[str, PartRun],
    outputs: Mapping[str, RequestOutput],
    locale: str,
) -> RequestOutput:
    """The answer of a compound request (see the module). `state` is each `run` part's task as it ended and
    `outputs` the answered parts' own outputs, both by task id (`part_<index>`)."""
    entries: list[OutputPart] = []
    blocks: list[str] = []
    for part in decision.parts:
        entry, below = _entry(part, state, outputs, locale)
        # metric: aep_compound_parts_total{status=entry.status, reason=entry.reason} (WP-7.1)
        entries.append(entry)
        heading = t("compound.part_heading", locale, text=markdown_value(part.text))
        blocks.append(f"{heading}\n{below}" if below else heading)
    if _PARTS_DROPPED in decision.reason_codes:
        blocks.append(t("compound.more_parts", locale))
    return RequestOutput(text="\n\n".join(blocks), warnings=[COMPOUND_ANSWER], parts=entries)


def joined_interpretation(output: RequestOutput) -> str | None:
    """What the assistant message keeps as its interpretation (05 §13): the answered parts' own, joined by a
    line break — the top level has none. None when no part has one."""
    lines = [
        part.output.interpretation
        for part in output.parts
        if part.status == "answered" and part.output is not None and part.output.interpretation
    ]
    return "\n".join(lines) or None


# ============================================================================================ the renderer


class CompoundAnswer:
    """The `PlanRenderer` of a plan of source `compound` (see the module)."""

    def __init__(
        self,
        registry: CurrentSnapshot | RegistrySnapshot,
        outputs: OutputReader,
        renderer: ResponseRenderer | None = None,
        *,
        flags: FlagRecorder | None = None,
    ) -> None:
        self._registry = registry
        self._outputs = outputs
        self._renderer = renderer or ResponseRenderer()
        self._flags = flags

    async def _snapshot(self) -> RegistrySnapshot:
        if isinstance(self._registry, RegistrySnapshot):
            return self._registry
        return await self._registry.current()

    async def render(
        self,
        request: StoredRequest,
        run: StoredWorkflow,
        plan: Plan,
        result: dict[str, JsonValue],
        *,
        outputs: Mapping[str, dict[str, JsonValue]],
    ) -> RequestOutput:
        decision = request.routing
        if decision is None or decision.execution_mode != "compound":
            raise PlatformError("internal.error", details={"reason": "compound_decision_missing"})
        snapshot = await self._snapshot()
        state = {task.task_id: PartRun(task.status, task.error) for task in run.tasks}
        answered: dict[str, RequestOutput] = {}
        for task in run.tasks:
            if task.status != "succeeded" or task.output_ref is None:
                continue
            try:
                answered[task.task_id] = await self._part(request, run, snapshot, task)
            except PlatformError as exc:
                # This part's answer cannot be shown (its evidence is gone, its mode cannot render): it is
                # reported as failed; the others are still answered.
                state[task.task_id] = PartRun("failed", exc.to_error_info())
        return render_compound(decision, state, answered, request.locale)

    async def _part(
        self, request: StoredRequest, run: StoredWorkflow, snapshot: RegistrySnapshot, task: StoredTask
    ) -> RequestOutput:
        """One succeeded part, rendered as the same request asked alone would be."""
        assert task.output_ref is not None
        capability = snapshot.capability(task.capability_id, task.capability_version)
        if capability is None:
            raise PlatformError("capability.not_found")

        async def load(output_ref: str) -> StoredOutput | None:
            return await self._outputs.get(output_ref, request.tenant_id)

        stored = await load(task.output_ref)
        if stored is None:
            raise PlatformError("internal.error", details={"reason": "part_output_missing"})
        found = await result_of(stored, load, snapshot, capability=capability)
        output = self._renderer.answer(capability, found, locale=request.locale, timezone=request.timezone)
        if UNGROUNDED_NUMBERS in output.warnings and self._flags is not None:
            # metric: aep_guard_findings_total{stage="output", guard="numeric_grounding"} (WP-6.4)
            await self._flags.record(
                GroundingFlag(
                    tenant_id=request.tenant_id,
                    request_id=request.request_id,
                    subject_id=request.subject_id,
                    actor=run_actors(run),
                    trace_id=request.trace_id,
                    workflow_id=run.workflow_id,
                    capability_id=capability.capability_id,
                    answer="agent",
                    count=len(answer_misses(capability, found, output.text)),
                )
            )
        return output

    async def failure_text(self, request: StoredRequest, run: StoredWorkflow, plan: Plan) -> str | None:
        """A compound run fails only by a defect — every task is optional (05 §4.6): the error's own words."""
        return None
