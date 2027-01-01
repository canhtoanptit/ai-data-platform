"""The `llm_summary` response mode, and the answer of a planner's plan (05 §13, WP-4.3).

**`llm_summary`** (`LlmSummariser`): profile `general-reasoning`, prompt `platform.respond.summary@1`, no
tools. The result is serialised and shortened to 6,000 characters by `fit_result` (05 §8: whole rows dropped
from each leaf's table and counted; what still does not fit cut and ending `…[truncated]`, which the prompt
explains), placed in a marked data block (`mark_untrusted`, with a boundary
drawn for this one call) and the model is told to state figures exactly, add nothing that is not in the data
and answer in the request's locale. The model call goes through the gateway, which checks and charges the
budget in scope — the finalizer opens one seeded from the run's counters, so the summary counts against the
request's budget.

**A planner's answer** (`PlannedAnswer`, the `PlanRenderer` the finalizer uses for plans of source
`planner`):

- The text is the final capability's template when the plan has one leaf, it succeeded and its capability
  declares `response.mode: template`; otherwise `llm_summary` over the plan's result, with every succeeded
  leaf's output attached as an artifact (02 §5.2: shown as it was returned, never re-typed by a model; its
  kind is `artifact_kind`'s, the renderer's one rule).
- `data` is the plan's result (02 §9.2); `interpretation` the numbered list of what ran (02 §5.2, 05 §5.4).
- Every summary is checked by the numeric-grounding guard (`guardrails/numeric.py`, 05 §13) against the
  outputs of the leaves that succeeded, whatever the capabilities declare: a figure none of them holds adds
  the warning `ungrounded_numbers`, and `guard.flagged` is recorded (the count, never the text). Flagged,
  never blocked. A template's text is not checked: the platform wrote it over the output.
- A failed run is worded by `fail.plan_step`: the failed step's capability title, and that nothing was changed
  — true of every planner plan, which only reads. No summary of the steps that did succeed (05 §13).

**A leaf an agent produced** (05 §13, WP-4.5): an answer a model wrote is never evidence; what it cites is.
The leaf's result is rebuilt from its stored output and evidence (`aep.response.stored.result_of`) and given
to the renderer the direct path uses: its artifacts are the results the agent cited, not its `{answer,
cited_calls}`; the summary's numeric guard reads those cited results for that leaf, not the agent's
sentences, so a figure the agent made up and the summary repeats is flagged; and where the capability sets
`numericGrounding`, the agent's own answer is checked as when asked alone, a miss adding
`ungrounded_numbers` to the request and recording `guard.flagged` (`answer: agent`). A single succeeded leaf
that is a `passthrough` agent is answered exactly as the single request would be, with no summary call. A
bounded agent has no cited results to show (02 §20.7): its leaf is an ordinary output.
"""

import random
from collections.abc import Mapping, Sequence
from typing import Final, Literal

from aep.auth.principal import subject_ref
from aep.common.capabilities import CapabilityResult
from aep.common.errors import PlatformError
from aep.common.fit import RESULT_LIMIT, fit_result
from aep.common.i18n import t
from aep.common.plan import CLASSIFICATION_ORDER, Plan
from aep.common.request_models import Artifact, RequestOutput
from aep.common.types import Actor, Classification, JsonValue
from aep.guardrails.marking import MARKING_INSTRUCTION, mark_untrusted, new_boundary
from aep.guardrails.numeric import UNGROUNDED_NUMBERS, FlagRecorder, GroundingFlag, ungrounded_numbers
from aep.models.ports import ChatMessage, ChatRequest, ModelCallContext, ModelGateway
from aep.models.prompts import PROMPT_FILES, Prompt, load_prompt
from aep.planning.interpretation import render_plan_interpretation
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import CapabilityView
from aep.response.renderer import ResponseRenderer, answer_misses, artifact_kind
from aep.response.stored import OutputReader, result_of
from aep.storage.repositories.outputs import StoredOutput
from aep.storage.repositories.requests import StoredRequest
from aep.storage.repositories.workflows import StoredWorkflow

__all__ = ["SUMMARY_LIMIT", "SUMMARY_PROFILE", "LlmSummariser", "PlannedAnswer", "run_actors"]

SUMMARY_PROFILE: Final = "general-reasoning"
SUMMARY_LIMIT: Final = RESULT_LIMIT
PROMPT_FILE: Final = PROMPT_FILES / "respond_summary.md"


class LlmSummariser:
    def __init__(
        self,
        models: ModelGateway,
        rng: random.Random,
        *,
        prompt: Prompt | None = None,
        profile: str = SUMMARY_PROFILE,
    ) -> None:
        self._models = models
        self._rng = rng
        self._prompt = prompt or load_prompt(PROMPT_FILE)
        self._profile = profile

    @property
    def prompt(self) -> Prompt:
        return self._prompt

    def messages(self, result: JsonValue, *, locale: str, limit: int = SUMMARY_LIMIT) -> list[ChatMessage]:
        """The summary's messages: the instruction and the marking sentence, then the locale and the result as
        marked data."""
        block = mark_untrusted(fit_result(result, limit), new_boundary(self._rng))
        return [
            ChatMessage(role="system", content=f"{self._prompt.text.rstrip()}\n\n{MARKING_INSTRUCTION}"),
            ChatMessage(
                role="user", content=f"Answer in the language of the locale {locale}.\n\nResults:\n{block}"
            ),
        ]

    async def summarise(
        self,
        result: JsonValue,
        *,
        locale: str,
        call: ModelCallContext,
        classification: Classification,
        limit: int = SUMMARY_LIMIT,
    ) -> str:
        """The summary's text. A reply with no text is `model.output_invalid`; a model error as raised."""
        request = ChatRequest(
            profile=self._profile,
            messages=self.messages(result, locale=locale, limit=limit),
            temperature=0.0,
            data_classification=classification,
        )
        reply = await self._models.chat(request, call)
        text = (reply.content or "").strip()
        if not text:
            raise PlatformError("model.output_invalid", details={"reason": "empty_summary"})
        return text


def _leaves(plan: Plan) -> list[str]:
    needed = {d for task in plan.tasks for d in task.depends_on}
    return [task.task_id for task in plan.tasks if task.task_id not in needed]


def _view(snapshot: RegistrySnapshot, capability_id: str, version: str | None) -> CapabilityView | None:
    try:
        return snapshot.capability(capability_id, version)
    except PlatformError:
        return None


def run_actors(run: StoredWorkflow) -> list[Actor]:
    """Who a finding about a run's answer is recorded for: the run's subject, then the platform."""
    principal = run.principal_snapshot
    first = (
        Actor(type="service", id=principal.client_id or principal.subject_id)
        if principal.subject_type == "service"
        else Actor(type="user", id=principal.subject_id)
    )
    return [first, Actor(type="platform", id="aep-api")]


def _highest(classifications: Sequence[str]) -> Classification:
    """The highest classification among the outputs summarised: what the model profile must be cleared for."""
    ranked = [c for c in classifications if c in CLASSIFICATION_ORDER]
    best = max(ranked, key=CLASSIFICATION_ORDER.index) if ranked else "internal"
    return best  # type: ignore[return-value]


class PlannedAnswer:
    """The `PlanRenderer` of a planner's plan (see the module)."""

    def __init__(
        self,
        registry: CurrentSnapshot | RegistrySnapshot,
        summariser: LlmSummariser,
        templates: ResponseRenderer | None = None,
        *,
        limit: int | None = None,
        flags: FlagRecorder | None = None,
        outputs: OutputReader | None = None,
    ) -> None:
        self._registry = registry
        self._summariser = summariser
        self._templates = templates or ResponseRenderer()
        self._limit = limit  # None: `SUMMARY_LIMIT` as the module holds it when the answer is written
        self._flags = flags
        # Where an agent leaf's stored output and evidence are read from (WP-4.5). Without it an agent leaf
        # is answered as any other output — a test of the summary alone.
        self._outputs = outputs

    async def _snapshot(self) -> RegistrySnapshot:
        """The snapshot being served (a fixed one in a test)."""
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
        snapshot = await self._snapshot()
        statuses = {task.task_id: task.status for task in run.tasks}
        interpretation = render_plan_interpretation(plan, statuses, outputs, snapshot) or None
        by_id = {task.task_id: task for task in plan.tasks}
        leaves = _leaves(plan)
        refs = {task.task_id: task.output_ref for task in run.tasks}
        if len(leaves) == 1 and statuses.get(leaves[0]) == "succeeded" and leaves[0] in outputs:
            final = by_id[leaves[0]]
            view = _view(snapshot, final.capability_id, final.capability_version)
            if view is not None and view.response_mode == "template" and view.response_template:
                text = self._templates.template_text(
                    view, result, locale=request.locale, timezone=request.timezone
                )
                return RequestOutput(text=text, data=result, interpretation=interpretation)
            answer = await self._agent_leaf(request, snapshot, view, refs.get(leaves[0]))
            if answer is not None and view is not None and view.response_mode == "passthrough":
                # The single request's answer, as it is asked alone: no summary call (05 §13).
                return await self._rendered(request, run, view, answer)
        artifacts: list[Artifact] = []
        classifications: list[str] = []
        leaf_outputs: list[JsonValue] = []
        warnings: list[str] = []
        for task_id in leaves:
            if statuses.get(task_id) != "succeeded" or task_id not in outputs:
                continue
            task = by_id[task_id]
            view = _view(snapshot, task.capability_id, task.capability_version)
            output = outputs[task_id]
            classifications.append(view.classification if view is not None else "internal")
            answer = await self._agent_leaf(request, snapshot, view, refs.get(task_id))
            if answer is not None and view is not None:
                # What the agent cited is the leaf's evidence and its artifacts; its sentences are neither.
                rendered = await self._rendered(request, run, view, answer)
                artifacts.extend(rendered.artifacts)
                assert answer.agent is not None
                leaf_outputs.extend(cited.output for cited in answer.agent.evidence)
                if UNGROUNDED_NUMBERS in rendered.warnings and UNGROUNDED_NUMBERS not in warnings:
                    warnings.append(UNGROUNDED_NUMBERS)
                continue
            leaf_outputs.append(output)
            artifacts.append(
                Artifact(
                    kind=artifact_kind(output),
                    title=view.title if view is not None else task.capability_id,
                    capability_id=task.capability_id,
                    output_ref=refs.get(task_id),
                    data=output,
                )
            )
        call = ModelCallContext(
            tenant_id=request.tenant_id,
            request_id=request.request_id,
            subject_ref=subject_ref(request.tenant_id, request.subject_id),
            purpose="respond",
            prompt_id=self._summariser.prompt.id,
            prompt_version=self._summariser.prompt.version,
            workflow_id=run.workflow_id,
        )
        text = await self._summariser.summarise(
            result,
            locale=request.locale,
            call=call,
            classification=_highest(classifications),
            limit=self._limit if self._limit is not None else SUMMARY_LIMIT,
        )
        missing = ungrounded_numbers(text, leaf_outputs)
        if missing:
            if UNGROUNDED_NUMBERS not in warnings:
                warnings.append(UNGROUNDED_NUMBERS)
            await self._flag(request, run, len(missing))
        return RequestOutput(
            text=text, data=result, interpretation=interpretation, artifacts=artifacts, warnings=warnings
        )

    async def _agent_leaf(
        self,
        request: StoredRequest,
        snapshot: RegistrySnapshot,
        view: CapabilityView | None,
        output_ref: str | None,
    ) -> CapabilityResult | None:
        """A leaf an agent produced, rebuilt from its stored output and evidence with its cited results; None
        for any other leaf, a bounded agent's (which cites nothing it may show) and one whose evidence this
        renderer cannot read."""
        if (
            self._outputs is None
            or view is None
            or output_ref is None
            or view.execution_type != "agent"
            or view.bounded_output
        ):
            return None
        reader = self._outputs

        async def load(ref: str) -> StoredOutput | None:
            return await reader.get(ref, request.tenant_id)

        stored = await load(output_ref)
        if stored is None:
            raise PlatformError("internal.error", details={"reason": "leaf_output_missing"})
        found = await result_of(stored, load, snapshot, capability=view)
        return found if found.agent is not None else None

    async def _rendered(
        self, request: StoredRequest, run: StoredWorkflow, view: CapabilityView, answer: CapabilityResult
    ) -> RequestOutput:
        """An agent leaf's answer as the renderer gives it when the capability is asked alone — artifacts from
        its cited results, its `numericGrounding` checked — with `guard.flagged` recorded for a miss, as the
        direct path records it."""
        rendered = self._templates.answer(view, answer, locale=request.locale, timezone=request.timezone)
        if UNGROUNDED_NUMBERS in rendered.warnings:
            count = len(answer_misses(view, answer, rendered.text))
            await self._flag(request, run, count, answer="agent", capability_id=view.capability_id)
        return rendered

    async def _flag(
        self,
        request: StoredRequest,
        run: StoredWorkflow,
        count: int,
        *,
        answer: Literal["agent", "plan_summary"] = "plan_summary",
        capability_id: str | None = None,
    ) -> None:
        if self._flags is None:
            return
        # metric: aep_guard_findings_total{stage="output", guard="numeric_grounding"} (WP-6.4)
        await self._flags.record(
            GroundingFlag(
                tenant_id=request.tenant_id,
                request_id=request.request_id,
                subject_id=request.subject_id,
                actor=run_actors(run),
                trace_id=request.trace_id,
                workflow_id=run.workflow_id,
                capability_id=capability_id,
                answer=answer,
                count=count,
            )
        )

    async def failure_text(self, request: StoredRequest, run: StoredWorkflow, plan: Plan) -> str | None:
        """`fail.plan_step` naming the step whose failure failed the run (its id is in the run's error); None
        for a run that failed with no step to name (a defect closed as lost)."""
        if run.status != "failed" or run.error is None:
            return None
        task_id = run.error.details.get("task_id")
        task = next((t_ for t_ in plan.tasks if t_.task_id == task_id), None)
        if task is None:
            return None
        snapshot = await self._snapshot()
        view = _view(snapshot, task.capability_id, task.capability_version)
        title = view.title if view is not None else task.capability_id
        return t("fail.plan_step", request.locale, step=title)
