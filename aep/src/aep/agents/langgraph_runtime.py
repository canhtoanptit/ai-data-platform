"""`LangGraphAgentRuntime`: an agent as a bounded, read-only tool loop (05 §8, deep dive 04 §3.12).

LangGraph supplies the control flow and nothing else: a `StateGraph` of three nodes — `model`, `tools`,
`finalize` — joined by the edges of 05 §8, compiled once per agent version, with no checkpointer and no
interrupt. The nodes are the platform's own coroutines: `model` calls `ModelGateway.chat`, `tools` and the
context calls call the `CapabilityCaller` port. No LangChain model, tool or runnable is written here.

    START → model ─┬─ tool calls ─────→ tools ─┬─ → model
                   ├─ final_answer ───→ finalize ─┬─ valid → END
                   │                              └─ invalid, a repair left → model
                   └─ a model call failed → END   └─ no progress → END

**One run, in order.**

1. The `agent_runs` row is written `running` (05 §8: always written; finished whatever the ending).
2. Everything below runs inside `asyncio.timeout(maxRuntimeSeconds)`; the graph is run with
   `recursion_limit = 2 * maxSteps + 4`, LangGraph's default being effectively unbounded.
3. **Offered functions**: the manifest's allow-list (less what is not served, writes, or is an agent or a
   workflow) ∩ what a check of `capability.invoke` with the agent acting allows —
   `CapabilityCaller.may_invoke`, once. Plus `final_answer`, whose parameters are the agent's output schema.
4. **Context** (`agents.context`): each entry through the invoker, `ctx_<n>`, before any model call. A failure
   ends the run `failed`, `context_failed`, with no model call.
5. **Messages.** The system message is the header line of the agent's own prompt, the platform preamble
   (`platform.agent.preamble@1`) with the marking sentence, then the prompt's body — the stored text of the
   agent item (`AgentView.files`), never a pack file, and the same for every run, so its hash is the prompt's.
   The first user message is the conversation's history when the manifest sets `memory.sessionMemory` (a
   block; the summary and every turn a tainted request wrote are marked, each assistant turn with an
   interpretation followed by `Executed as: …`), then the agent input as JSON (marked when the run starts
   tainted), then the context blocks.
6. **`model`**: `tool_choice="required"`, `purpose="agent"`, the agent's profile, the prompt's id and version.
   Before each call, `last = steps ≥ maxSteps - 1 or tool_calls_made ≥ maxToolCalls`; when `last`, only
   `final_answer` is offered and the platform's last-step message is appended once — as a message, never in
   the system prompt. The runtime numbers every call the model asks for itself, `call_1`, `call_2`, … in the
   order asked, and writes its own ids into the conversation: a model's id is text it chose, and here it
   becomes a task id, an idempotency key's component and a citation.
7. **`tools`**: in the order the model listed them, each call takes one of the `maxToolCalls` left (the rest
   are answered `budget.exhausted`) and is checked against the `CallLedger` before anything runs — a repeat of
   a call that succeeded (or that the context made) is answered with a `duplicate_call` note, a call that
   failed is run again once, the third identical failing call is not run; the second duplicate of the run, or
   that third failure, ends it `limit_exceeded`, `no_progress`. A function that was not offered is
   `tool.not_registered` and reaches nothing. What is left runs through the invoker, at most three at once,
   each with `acting_agent`, the agent run as its scope and its call id as its task id. A result goes back as
   `fit_result(output, 6000)`, marked when tainted; an error as `{"error": {"code", "message"}}` with the
   catalogue's message (`policy.denied`, `tool.not_registered`, `budget.exhausted` and `approval.required`
   — a call whose decision carries an obligation is not made — the code alone).
8. **`finalize`**: the `final_answer` arguments against the agent's output schema, and every `cited_calls` id
   a call of this run that was invoked and succeeded — not a context call, not a duplicate. One repair round,
   the issues going back as the tool message; the second failure ends the run `failed`, `output_invalid`. A
   reply that calls no function, or another function on the last step, is a failed final answer too.

**Taint.** The run starts with the request's taint, joined with the conversation's when it is given history;
it turns on with the first tainted context or tool result, and every later call is made with it — so policy
refuses an outside call after an untrusted read (`agent.external_after_untrusted`). The result is as tainted
as the run.

**Budget.** Every model call is checked against and charged to the request's budget by the gateway, every tool
call by the invoker's gateway (`tool_executions` and `model_calls` rows carry the agent run id); the run's own
limits are in addition. The run's `usage` is its own calls — each model call made (the tokens its reply
reports), and each capability call that reached `invoke` (what its result reports, one tool call when it
failed) — never the request tracker's difference, which a plan's tasks running beside the agent share.

What is left for later work packages, by seam: `mayPropose` and the `proposed_actions` parameter
(`final_answer_spec`, `_finalize`: WP-5.8); a context or tool result the gateway `flagged` in an `enforce`
tenant (`ToolResult.flagged` is not on `CapabilityResult` yet: WP-6.4); the run inside one Temporal activity
with a heartbeat (WP-5.2 calls `run` unchanged).
"""

import asyncio
import json
import operator
import random
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, Protocol, TypedDict, cast

import structlog
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langsmith.run_helpers import tracing_context

from aep.agents.calls import CallFailed, CallLedger, call_key, invoke_once
from aep.agents.context import ContextBlock, ContextFailed, load_context
from aep.agents.functions import (
    FINAL_ANSWER,
    final_answer_spec,
    offerable,
    offered_functions,
    to_function_name,
)
from aep.agents.ports import STATUS_OF, AgentRunResult, AgentRunScope, RunStatus, StopReason
from aep.auth.principal import subject_ref
from aep.common.capabilities import CapabilityCall, CapabilityResult, CitedResult
from aep.common.clock import Clock
from aep.common.errors import ERROR_CATALOGUE, ErrorInfo, PlatformError
from aep.common.fit import RESULT_LIMIT, fit_result
from aep.common.hashing import canonical_json
from aep.common.ids import IdPrefix, new_id
from aep.common.plan import CLASSIFICATION_ORDER
from aep.common.ports import CapabilityCaller
from aep.common.schemas import validate_instance
from aep.common.types import (
    ActingAgent,
    Classification,
    JsonValue,
    RequestContext,
    Taint,
    UsageSummary,
)
from aep.guardrails.marking import MARKING_INSTRUCTION, mark_untrusted, new_boundary
from aep.memory.context_window import ConversationContext
from aep.models.ports import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    FunctionSpec,
    ModelCallContext,
    ModelGateway,
    ModelToolCall,
)
from aep.models.prompts import PROMPT_FILES, Prompt, load_prompt
from aep.observability import counters
from aep.registry.snapshot import CurrentSnapshot, RegistrySnapshot
from aep.registry.views import AgentView, CapabilityView
from aep.storage.engine import Engines
from aep.storage.repositories.agent_runs import AgentRunRepository, NewAgentRun
from aep.storage.session import tenant_session

__all__ = [
    "LAST_STEP_MESSAGE",
    "MAX_CONCURRENT_CALLS",
    "AgentRunRecorder",
    "AgentState",
    "HistorySource",
    "LangGraphAgentRuntime",
    "StoredAgentRuns",
    "recursion_limit",
]

_log = structlog.get_logger(__name__)

PREAMBLE_FILE: Final = PROMPT_FILES / "agent_preamble.md"
# 05 §8 "The last step", word for word: the platform's message, appended once.
LAST_STEP_MESSAGE: Final = (
    "This is your last step. Answer from the results you have. If they are not enough, say so in the "
    "answer's fields."
)
MAX_CONCURRENT_CALLS: Final = 3
TOOL_RESULT_LIMIT: Final = RESULT_LIMIT  # 6 000 characters (05 §8)
CALL_PREFIX: Final = "call_"
_MICRODOLLAR: Final = Decimal("0.000001")
_MAX_ISSUES: Final = 10  # validation issues fed back to the model in the repair round
_ISSUE_CHARACTERS: Final = 200
# A pack prompt's header line (08 §6): as the platform's own prompts write it, the version an integer.
_HEADER: Final = re.compile(r"<!--\s*prompt:\s*(?P<id>[A-Za-z0-9][A-Za-z0-9_.-]*)@(?P<version>[0-9]+)\s*-->")
_TOOL_REF: Final = re.compile(r"^(?P<tool>[A-Za-z0-9_.\-]+)@(?P<major>[0-9]+)$")
# One call's arguments, as canonical JSON (05 §8): more is `tool.input_invalid`, and is not sent back.
ARGUMENTS_LIMIT: Final = 32 * 1024
# The schema violations shown to the model for arguments the preflight refused (05 §8).
VIOLATIONS_SHOWN: Final = 10
# A function that was not offered is keyed by its name as written, apart from every capability (05 §8).
_UNKNOWN: Final = "function:"
# Codes a model is told nothing more about than the code: a denial's reasons and a message would say why.
_CODE_ONLY: Final = frozenset(
    {"policy.denied", "tool.not_registered", "budget.exhausted", "approval.required"}
)
RUNS_COUNTER: Final = "aep_agent_runs_total"
DUPLICATES_COUNTER: Final = "aep_agent_duplicate_calls_total"

Route = Literal["tools", "finalize", "model", "end"]


def recursion_limit(max_steps: int) -> int:
    """05 §8: set explicitly — LangGraph's default is effectively unbounded. The loop needs at most
    `2 * maxSteps + 2` node runs (each model call, then the node it sends the run to); 2 to spare."""
    return 2 * max_steps + 4


# =================================================================================================== ports


class AgentRunRecorder(Protocol):
    """Where a run's `agent_runs` row is written: when it starts, and when it ends (05 §8)."""

    async def started(self, run: NewAgentRun) -> None: ...

    async def finished(self, tenant_id: str, result: AgentRunResult, finished_at: datetime) -> None: ...


class HistorySource(Protocol):
    """The conversation window (05 §2.3, `memory.context_window.ContextWindow`), for an agent whose manifest
    sets `memory.sessionMemory`."""

    async def load(self, conversation_id: str, ctx: RequestContext) -> ConversationContext: ...


class StoredAgentRuns:
    """`AgentRunRecorder` over `runtime.agent_runs`, each write in a transaction of the run's tenant."""

    def __init__(self, engines: Engines, repository: AgentRunRepository | None = None) -> None:
        self._engines = engines
        self._repo = repository or AgentRunRepository()

    async def started(self, run: NewAgentRun) -> None:
        async with tenant_session(self._engines, run.tenant_id) as conn:
            await self._repo.insert(conn, run)

    async def finished(self, tenant_id: str, result: AgentRunResult, finished_at: datetime) -> None:
        async with tenant_session(self._engines, tenant_id) as conn:
            await self._repo.finish(
                conn,
                tenant_id=tenant_id,
                agent_run_id=result.agent_run_id,
                status=result.status,
                stop_reason=result.stop_reason,
                steps=result.steps,
                tool_calls=result.tool_calls,
                tainted=result.tainted,
                usage=result.usage,
                error=result.error,
                finished_at=finished_at,
            )


# =================================================================================================== state


class AgentState(TypedDict):
    """05 §8's state, and where the node that ran last sends the run (`route`): the conditional edges read it.
    The messages are OpenAI-shaped plain dicts (`ChatMessage` dumped)."""

    messages: Annotated[list[dict[str, Any]], operator.add]
    steps: int
    tool_calls_made: int
    final_output: dict[str, Any] | None
    stop_reason: str | None
    route: str


@dataclass
class _Ending:
    status: RunStatus
    stop_reason: StopReason | None
    error: ErrorInfo | None = None


@dataclass
class _Call:
    """One call the model asked for in the turn being handled, under the id the runtime gave it."""

    call_id: str
    name: str
    arguments: dict[str, JsonValue]
    # Arguments that were not one JSON object (02 §15 `malformed`, or holding a NaN or an infinity), or that
    # are larger than `ARGUMENTS_LIMIT`: such a call reaches nothing, and `arguments` is then `{}` — also in
    # the conversation the model is shown next (05 §8).
    unreadable: Literal["malformed", "oversize"] | None = None


@dataclass
class _Run:
    """One run, besides the graph's state: handed to every node as LangGraph's run context, so the graph is
    compiled once per agent version and shared by every run of it. It also keeps the counts (`steps`,
    `tool_calls_made`) the nodes write to the state, so a run cut short by its time limit still records
    them."""

    agent: AgentView
    agent_run_id: str
    scope: AgentRunScope
    acting: ActingAgent
    call_ctx: ModelCallContext
    ctx: RequestContext  # the agent run's context, with the run's taint as it stands
    classification: Classification
    final_spec: FunctionSpec
    offered: dict[str, CapabilityView] = field(default_factory=dict)  # function name → capability
    specs: list[FunctionSpec] = field(default_factory=list)  # the offered functions, not `final_answer`
    ledger: CallLedger = field(default_factory=CallLedger)
    results: dict[str, CitedResult] = field(default_factory=dict)  # call id → a result the model was shown
    turn: list[_Call] = field(default_factory=list)  # the calls of the last model turn
    turn_was_last: bool = False
    final_call: _Call | None = None
    next_call: int = 0
    repairs: int = 0
    last_step_sent: bool = False
    steps: int = 0
    tool_calls_made: int = 0
    output: dict[str, JsonValue] | None = None
    evidence: list[CitedResult] = field(default_factory=list)
    ending: _Ending | None = None
    usage: UsageSummary = field(default_factory=UsageSummary)  # the run's own calls (see the module)

    def call_id(self) -> str:
        self.next_call += 1
        return f"{CALL_PREFIX}{self.next_call}"


# ================================================================================================ helpers


def _higher(a: Classification, b: str) -> Classification:
    ranked = [c for c in (a, b) if c in CLASSIFICATION_ORDER]
    return cast(Classification, max(ranked, key=CLASSIFICATION_ORDER.index)) if ranked else a


def _with_source(taint: Taint, source: str) -> Taint:
    return Taint(
        untrusted_content=True,
        sources=list(dict.fromkeys([*taint.sources, source])),
        contained=list(taint.contained),
    )


def _merge(a: Taint, b: Taint) -> Taint:
    if not b.untrusted_content and not b.contained:
        return a
    return Taint(
        untrusted_content=a.untrusted_content or b.untrusted_content,
        sources=list(dict.fromkeys([*a.sources, *b.sources])),
        contained=list(dict.fromkeys([*a.contained, *b.contained])),
    )


def taint_source(view: CapabilityView | None, capability_id: str) -> str:
    """02 §20.7's source of a tainted result: the tool that returned it (`tool:<tool_id>`); for a capability
    that is not a tool — a retrieval, whose sources are WP-6.2's to name — the capability."""
    match = None if view is None else _TOOL_REF.match(view.tool_ref or "")
    return f"tool:{match['tool']}" if match is not None else f"capability:{capability_id}"


def _error_message(code: str) -> str:
    """What a model is told of an error: the code, and the catalogue's own sentence for it — never the
    message the failure carried, which a tool or an outside system may have written. A denial, an unknown
    function, a spent limit and an obligation nobody in the run can meet are the code alone."""
    if code in _CODE_ONLY or code not in ERROR_CATALOGUE:
        return json.dumps({"error": {"code": code}})
    return json.dumps({"error": {"code": code, "message": ERROR_CATALOGUE[code].message}})


def _failure_message(failed: CallFailed) -> str:
    """A failed call's tool message. Arguments the preflight refused carry the platform's own violations —
    the JSON Pointer and the keyword of each, at most `VIOLATIONS_SHOWN`, never a value — so the model can
    correct them (05 §8). Only the preflight's: an adapter or an upstream system may say `tool.input_invalid`
    too, and its words are not the platform's."""
    code = failed.error.code
    shown = None if failed.invoked or code != "tool.input_invalid" else _violations(failed.error.details)
    if shown is None:
        return _error_message(code)
    message = ERROR_CATALOGUE[code].message
    return json.dumps({"error": {"code": code, "message": message, "violations": shown[:VIOLATIONS_SHOWN]}})


def _violations(details: Mapping[str, JsonValue]) -> list[JsonValue] | None:
    """The details of the invoker's own input check (`{"violations": [{"path", "message"}, …]}`, and nothing
    else), or None."""
    violations = details.get("violations")
    if set(details) != {"violations"} or not isinstance(violations, list):
        return None
    for item in violations:
        if (
            not isinstance(item, dict)
            or set(item) != {"path", "message"}
            or not all(isinstance(value, str) for value in item.values())
        ):
            return None
    return list(violations)


def _read_call(call_id: str, call: ModelToolCall) -> _Call:
    """A call the model asked for, under the runtime's id. Arguments the gateway marked `malformed`, that do
    not encode as canonical JSON (a NaN or an infinity a gateway let through), or that are larger than
    `ARGUMENTS_LIMIT` as canonical JSON, are dropped: the call is `unreadable` and has none (05 §8)."""
    if call.malformed:
        return _Call(call_id, call.name, {}, "malformed")
    try:
        size = len(canonical_json(call.arguments))
    except ValueError:
        return _Call(call_id, call.name, {}, "malformed")
    if size > ARGUMENTS_LIMIT:
        return _Call(call_id, call.name, {}, "oversize")
    return _Call(call_id, call.name, dict(call.arguments))


def _one_string(text: str | None) -> str:
    return json.dumps(text or "", ensure_ascii=False)


def _count_call(run: _Run) -> None:
    run.tool_calls_made += 1


def _count_usage(run: _Run, usage: UsageSummary) -> None:
    run.usage = _plus(run.usage, usage)


def _dump(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _plus(total: UsageSummary, delta: UsageSummary) -> UsageSummary:
    return UsageSummary(
        model_calls=total.model_calls + delta.model_calls,
        tool_calls=total.tool_calls + delta.tool_calls,
        input_tokens=total.input_tokens + delta.input_tokens,
        output_tokens=total.output_tokens + delta.output_tokens,
        cached_tokens=total.cached_tokens + delta.cached_tokens,
        cost_usd=total.cost_usd + delta.cost_usd,
    )


def split_prompt(text: str) -> tuple[str | None, str, str | None, str | None]:
    """The agent prompt's header line (when its first line is one), its body, and the id and version the
    header names. A header whose version is not an integer (`@1`) is not one."""
    first, _, rest = text.partition("\n")
    match = _HEADER.fullmatch(first.strip())
    if match is None:
        return None, text, None, None
    return first.strip(), rest, match["id"], match["version"]


def history_block(window: ConversationContext, boundary: Callable[[], str]) -> str | None:
    """The conversation so far (05 §2.3, §8), one block: the summary, always marked (a model wrote it); each
    turn in order — the user's own words never marked, an assistant turn that a tainted request wrote marked —
    and each assistant turn that has an interpretation followed by the line `Executed as: <interpretation>` (a
    plan's numbered lines joined by `; `). Each turn's text is one JSON string on one line after `User:` or
    `Assistant:`, so nothing a turn holds can begin a line: an `Executed as:` line is the platform's alone.

    A user turn that was the platform's offered wording sent back (`model_worded`, WP-4.5) is not the user's
    own words — the classifier worded it — so it is marked like a turn a tainted request wrote."""
    parts: list[str] = []
    if window.summary:
        parts.append("Summary of earlier turns:\n" + mark_untrusted(window.summary, boundary()))
    for message in window.messages:
        if message.role == "user":
            said = f"User: {_one_string(message.content)}"
            parts.append(mark_untrusted(said, boundary()) if message.model_worded else said)
            continue
        if message.role != "assistant":
            continue
        turn = f"Assistant: {_one_string(message.content)}"
        if message.interpretation:
            lines = [line.strip() for line in message.interpretation.splitlines() if line.strip()]
            turn += "\nExecuted as: " + "; ".join(lines)
        parts.append(mark_untrusted(turn, boundary()) if message.tainted else turn)
    if not parts:
        return None
    return "The conversation so far, oldest first:\n<history>\n" + "\n".join(parts) + "\n</history>"


def _issues(violations: Sequence[Any]) -> list[str]:
    return [f"{v.path or '/'}: {v.message}"[:_ISSUE_CHARACTERS] for v in violations[:_MAX_ISSUES]]


def _status_of_error(error: PlatformError) -> RunStatus:
    """A run ended by an error the stop-reason table has no row for: `limit_exceeded` when the request's own
    budget was spent, `failed` otherwise."""
    return "limit_exceeded" if error.code == "budget.exhausted" else "failed"


def _after_model(state: AgentState) -> Literal["tools", "finalize", "end"]:
    route = state["route"]
    return "tools" if route == "tools" else "finalize" if route == "finalize" else "end"


def _after_tools(state: AgentState) -> Literal["model", "end"]:
    return "model" if state["route"] == "model" else "end"


def _after_finalize(state: AgentState) -> Literal["model", "end"]:
    return "model" if state["route"] == "model" else "end"


# ================================================================================================ runtime


class LangGraphAgentRuntime:
    def __init__(
        self,
        *,
        models: ModelGateway,
        caller: CapabilityCaller,
        registry: CurrentSnapshot | RegistrySnapshot,
        runs: AgentRunRecorder,
        clock: Clock,
        rng: random.Random,
        context_limit: int,
        history: HistorySource | None = None,
        preamble: Prompt | None = None,
        id_factory: Callable[[str], str] = new_id,
    ) -> None:
        self._models = models
        self._caller = caller
        self._registry = registry
        self._runs = runs
        self._clock = clock
        self._rng = rng
        self._context_limit = context_limit
        self._history = history
        self._preamble = preamble or load_prompt(PREAMBLE_FILE)
        self._new_id = id_factory
        self._graphs: dict[tuple[str, str], CompiledStateGraph[Any, Any, Any, Any]] = {}

    @property
    def preamble(self) -> Prompt:
        return self._preamble

    async def _snapshot(self) -> RegistrySnapshot:
        if isinstance(self._registry, RegistrySnapshot):
            return self._registry
        return await self._registry.current()

    # ------------------------------------------------------------------------------------------- the graph

    def graph_for(self, agent: AgentView) -> CompiledStateGraph[Any, Any, Any, Any]:
        """The compiled graph of `agent`'s version: built on first use and kept (05 §8: once per version)."""
        key = (agent.agent_id, agent.version)
        graph = self._graphs.get(key)
        if graph is None:
            graph = self._build_graph()
            self._graphs[key] = graph
        return graph

    def _build_graph(self) -> CompiledStateGraph[Any, Any, Any, Any]:
        builder: StateGraph[Any, Any, Any, Any] = StateGraph(AgentState, context_schema=_Run)
        builder.add_node("model", self._model_node)
        builder.add_node("tools", self._tools_node)
        builder.add_node("finalize", self._finalize_node)
        builder.add_edge(START, "model")
        builder.add_conditional_edges(
            "model", _after_model, {"tools": "tools", "finalize": "finalize", "end": END}
        )
        builder.add_conditional_edges("tools", _after_tools, {"model": "model", "end": END})
        builder.add_conditional_edges("finalize", _after_finalize, {"model": "model", "end": END})
        # `debug=False` as written, not `langchain-core`'s process-wide debug setting: a graph in debug prints
        # every task's input and output.
        return builder.compile(checkpointer=None, debug=False)

    # ------------------------------------------------------------------------------------------- one run

    async def run(
        self,
        agent: AgentView,
        agent_input: Mapping[str, JsonValue],
        ctx: RequestContext,
        *,
        scope: AgentRunScope,
    ) -> AgentRunResult:
        agent_run_id = self._new_id(IdPrefix.AGENT_RUN)
        await self._runs.started(
            NewAgentRun(
                agent_run_id=agent_run_id,
                tenant_id=ctx.tenant_id,
                request_id=ctx.request_id,
                workflow_id=scope.workflow_id,
                task_id=scope.task_id,
                agent_id=agent.agent_id,
                agent_version=agent.version,
                started_at=self._clock.now(),
            )
        )
        run = _Run(
            agent=agent,
            agent_run_id=agent_run_id,
            scope=scope,
            acting=ActingAgent(
                id=agent.agent_id,
                version=agent.version,
                allowed_capabilities=list(agent.allowed_capabilities),
            ),
            call_ctx=self._call_ctx(agent, ctx, scope, agent_run_id, agent.agent_id, agent.version),
            ctx=ctx,
            classification=scope.classification,
            final_spec=final_answer_spec(agent),
        )
        try:
            limit = asyncio.timeout(agent.max_runtime_seconds)
            try:
                async with limit:
                    await self._run(run, agent_input)
            except TimeoutError:
                if not limit.expired():
                    raise
                run.ending = _Ending("limit_exceeded", "max_runtime")
            except ContextFailed as failed:
                # The calls were counted as they started; the failed one's usage is its own.
                run.usage = _plus(run.usage, failed.usage)
                run.ending = _Ending("failed", "context_failed", failed.error)
            except GraphRecursionError:
                # Cannot happen: the step and call limits end the loop first. A defect, closed like one.
                _log.error("agent.recursion_limit", agent=agent.agent_id, agent_run_id=agent_run_id)
                run.ending = _Ending("failed", None, PlatformError("internal.error").to_error_info())
            except PlatformError as exc:
                run.ending = _Ending(_status_of_error(exc), None, exc.to_error_info())
        except asyncio.CancelledError:
            run.ending = _Ending("cancelled", "cancelled")
            await self._record(run)
            raise
        except Exception as exc:
            # A defect: the row is still finished, then the error goes on to the invoker's caller.
            _log.error(
                "agent.run_failed", agent=agent.agent_id, agent_run_id=agent_run_id, error=type(exc).__name__
            )
            run.ending = _Ending("failed", None, PlatformError("internal.error").to_error_info())
            await self._record(run)
            raise
        return await self._record(run)

    def _call_ctx(
        self,
        agent: AgentView,
        ctx: RequestContext,
        scope: AgentRunScope,
        agent_run_id: str,
        prompt_id: str,
        prompt_version: str,
    ) -> ModelCallContext:
        return ModelCallContext(
            tenant_id=ctx.tenant_id,
            request_id=ctx.request_id,
            subject_ref=subject_ref(ctx.tenant_id, ctx.principal.subject_id),
            purpose="agent",
            capability_id=scope.capability_id,
            agent_id=agent.agent_id,
            agent_run_id=agent_run_id,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            workflow_id=scope.workflow_id,
            task_id=scope.task_id,
        )

    async def _run(self, run: _Run, agent_input: Mapping[str, JsonValue]) -> None:
        """Steps 3 to 8 of the module, on `run`: the offered functions, the history, the context, the
        messages, then the graph."""
        agent, ctx = run.agent, run.ctx
        prompt_text = agent.files.get(agent.prompt)
        if prompt_text is None:
            # An agent whose prompt was not stored: a defect of the release, never a run without its prompt.
            _log.error("agent.prompt_missing", agent=agent.agent_id)
            raise PlatformError("internal.error", details={"reason": "agent_prompt_missing"})
        header, body, prompt_id, prompt_version = split_prompt(prompt_text)
        run.call_ctx = self._call_ctx(
            agent,
            ctx,
            run.scope,
            run.agent_run_id,
            prompt_id or agent.agent_id,
            prompt_version or agent.version,
        )
        snapshot = await self._snapshot()
        candidates = offerable(agent, snapshot)
        authorised = await self._caller.may_invoke(
            [view.capability_id for view in candidates], ctx, acting_agent=run.acting
        )
        run.specs = offered_functions(candidates, authorised)
        run.offered = {spec.name: view for spec, view in _paired(run.specs, candidates)}
        window: ConversationContext | None = None
        if agent.session_memory and self._history is not None and ctx.conversation_id is not None:
            window = await self._history.load(ctx.conversation_id, ctx)
            run.ctx = ctx.model_copy(update={"taint": _merge(ctx.taint, window.taint)})
        started_tainted = run.ctx.taint.untrusted_content
        blocks = await load_context(
            agent,
            agent_input,
            self._caller,
            run.ctx,
            agent_run_id=run.agent_run_id,
            acting_agent=run.acting,
            message=run.scope.message,
            limit=self._context_limit,
            boundary=self._boundary,
            taint_source=lambda capability_id: taint_source(
                snapshot.capability(capability_id), capability_id
            ),
            on_call=lambda: _count_call(run),
            on_usage=lambda usage: _count_usage(run, usage),
        )
        for block in blocks:
            called = snapshot.capability(block.capability_id)
            run.ledger.record(
                block.call_id,
                call_key(block.capability_id, block.arguments),
                block.capability_id,
                "succeeded",
                context=True,
            )
            if block.tainted:
                run.ctx = run.ctx.model_copy(
                    update={"taint": _with_source(run.ctx.taint, taint_source(called, block.capability_id))}
                )
            if called is not None:
                run.classification = _higher(run.classification, called.classification)
        first = self._first_message(agent_input, window, blocks, marked=started_tainted)
        initial: AgentState = {
            "messages": [
                {"role": "system", "content": self._system_message(header, body)},
                {"role": "user", "content": first},
            ],
            "steps": 0,
            "tool_calls_made": run.tool_calls_made,
            "final_output": None,
            "stop_reason": None,
            "route": "model",
        }
        # No tracing of the library's own (05 §8): `langchain-core` adds a LangSmith tracer to every node when
        # the environment turns tracing on, and it would send the prompt, the user's words and the tool
        # results past the model gateway. `tracing_context(enabled=False)` sets LangSmith's own context
        # variable, which `langsmith.utils.tracing_is_enabled` reads before the environment: every task the
        # graph spawns copies this context, so no node gets a tracer, whatever the environment or another
        # import says.
        with tracing_context(enabled=False):
            await self.graph_for(agent).ainvoke(
                initial,
                config={"recursion_limit": recursion_limit(agent.max_steps)},
                context=run,
            )

    def _boundary(self) -> str:
        return new_boundary(self._rng)

    def _system_message(self, header: str | None, body: str) -> str:
        """The agent prompt's header line; the platform preamble (its own header left out) and the marking
        sentence; the agent prompt's body. The same text for every run of the agent's version."""
        _, _, preamble = self._preamble.text.partition("\n")
        parts = [preamble.strip(), MARKING_INSTRUCTION, body.strip()]
        text = "\n\n".join(part for part in parts if part)
        return f"{header}\n{text}" if header else text

    def _first_message(
        self,
        agent_input: Mapping[str, JsonValue],
        window: ConversationContext | None,
        blocks: Sequence[ContextBlock],
        *,
        marked: bool,
    ) -> str:
        parts: list[str] = []
        history = None if window is None else history_block(window, self._boundary)
        if history:
            parts.append(history)
        given = _dump(dict(agent_input))
        # The input is the user's words and the values routing found. A run that starts tainted may have had
        # some of it worded by a model that had read untrusted text (05 §2.3), so it is then shown as data.
        parts.append("Input:\n" + (mark_untrusted(given, self._boundary()) if marked else given))
        parts.extend(block.rendered() for block in blocks)
        return "\n\n".join(parts)

    # --------------------------------------------------------------------------------------------- model

    async def _model_node(self, state: AgentState, runtime: Runtime[_Run]) -> dict[str, Any]:
        run = runtime.context
        agent = run.agent
        steps, made = state["steps"], state["tool_calls_made"]
        if steps > agent.max_steps:
            # `maxSteps + 1` model calls is the most a run makes (the last step and its one repair), and the
            # edges cannot ask for another. A defect, closed like one.
            run.ending = _Ending("failed", None, PlatformError("internal.error").to_error_info())
            return {"route": "end"}
        last = steps >= agent.max_steps - 1 or made >= agent.max_tool_calls
        added: list[dict[str, Any]] = []
        if last and not run.last_step_sent:
            added.append({"role": "user", "content": LAST_STEP_MESSAGE})
            run.last_step_sent = True
        tools = [run.final_spec] if last else [*run.specs, run.final_spec]
        assert not last or [t.name for t in tools] == [FINAL_ANSWER], (
            "the last step offers final_answer alone"
        )
        request = ChatRequest(
            profile=agent.model_profile,
            messages=[ChatMessage.model_validate(m) for m in [*state["messages"], *added]],
            tools=tools,
            tool_choice="required",
            temperature=0.0,
            data_classification=run.classification,
        )
        try:
            reply: ChatResult = await self._models.chat(request, run.call_ctx)
        except PlatformError as exc:
            # A call the budget refused was not made; any other failure was, and counts as a step.
            made_call = exc.code != "budget.exhausted"
            run.steps = steps + (1 if made_call else 0)
            run.usage = _plus(run.usage, UsageSummary(model_calls=1 if made_call else 0))
            malformed = exc.code == "model.output_invalid"
            run.ending = _Ending(
                _status_of_error(exc), "output_invalid" if malformed else None, exc.to_error_info()
            )
            return {"messages": added, "steps": run.steps, "route": "end"}
        run.steps = steps + 1
        tokens = reply.usage
        run.usage = _plus(
            run.usage,
            UsageSummary(
                model_calls=1,
                input_tokens=tokens.input_tokens,
                output_tokens=tokens.output_tokens,
                cached_tokens=tokens.cached_tokens,
                cost_usd=tokens.cost_usd or Decimal(0),
            ),
        )
        run.turn = [_read_call(run.call_id(), call) for call in reply.tool_calls]
        run.turn_was_last = last
        assistant: dict[str, Any] = {"role": "assistant", "content": reply.content}
        if run.turn:
            assistant["tool_calls"] = [
                {"id": call.call_id, "name": call.name, "arguments": call.arguments} for call in run.turn
            ]
        finals = [call for call in run.turn if call.name == FINAL_ANSWER]
        run.final_call = finals[0] if finals else None
        others = [call for call in run.turn if call.name != FINAL_ANSWER]
        route: Route = "tools" if others and not finals and not last else "finalize"
        return {"messages": [*added, assistant], "steps": run.steps, "route": route}

    # --------------------------------------------------------------------------------------------- tools

    async def _tools_node(self, state: AgentState, runtime: Runtime[_Run]) -> dict[str, Any]:
        run = runtime.context
        made = state["tool_calls_made"]
        left = max(0, run.agent.max_tool_calls - made)
        answers: dict[str, str] = {}
        invoke: list[tuple[_Call, CapabilityView, str]] = []  # the calls that run, with their keys
        # A repeat of a call of this turn: (call, capability, key, the id of the call that runs it).
        same_turn: list[tuple[_Call, str, str, str]] = []
        pending: dict[str, str] = {}  # key → the id of the call of this turn that runs it
        stopped = False
        for index, call in enumerate(run.turn):
            if index >= left:
                # Beyond what `maxToolCalls` leaves: answered, never run; the next model call is the last
                # step.
                answers[call.call_id] = _error_message("budget.exhausted")
                _refused(run, call, "budget.exhausted")
                continue
            made += 1
            view = run.offered.get(call.name)
            if call.unreadable is not None:
                # What could not be read, or should not have been sent, reaches nothing and is compared
                # with nothing: a key of its own.
                run.ledger.record(call.call_id, f"unreadable:{call.call_id}", call.name, "failed")
                _refused(run, call, "tool.input_invalid")
                answers[call.call_id] = _error_message("tool.input_invalid")
                continue
            # An offered function by its capability; any other name as the model wrote it, so a misspelt name
            # is never a repeat of the real function (05 §8).
            capability_id = view.capability_id if view is not None else _UNKNOWN + call.name
            key = call_key(capability_id, call.arguments)
            earlier = run.ledger.duplicate_of(key)
            if earlier is not None:
                run.ledger.record(call.call_id, key, capability_id, "duplicate")
                _duplicate(run, call)
                answers[call.call_id] = json.dumps({"note": "duplicate_call", "same_as": earlier})
                if run.ledger.duplicates_seen >= 2:
                    stopped = True
                    break
                continue
            if key in pending:
                same_turn.append((call, capability_id, key, pending[key]))
                answers[call.call_id] = json.dumps({"note": "duplicate_call", "same_as": pending[key]})
                continue
            if run.ledger.failures(key) >= 2:
                # The third identical failing call: not run, and the run has stopped making progress.
                run.ledger.record(call.call_id, key, capability_id, "failed")
                _refused(run, call, "no_progress")
                stopped = True
                break
            if view is None:
                run.ledger.record(call.call_id, key, capability_id, "failed")
                _refused(run, call, "tool.not_registered")
                answers[call.call_id] = _error_message("tool.not_registered")
                continue
            pending[key] = call.call_id
            invoke.append((call, view, key))
        run.tool_calls_made = made
        if stopped:
            run.ending = _Ending("limit_exceeded", "no_progress")
            return {"tool_calls_made": made, "route": "end"}
        outcomes = await self._invoke_all(run, invoke)
        for call, view, key in invoke:
            outcome = outcomes[call.call_id]
            if isinstance(outcome, CapabilityResult):
                run.ledger.record(call.call_id, key, view.capability_id, "succeeded")
                answers[call.call_id] = self._shown(run, call, view, outcome)
            else:
                run.ledger.record(call.call_id, key, view.capability_id, "failed")
                answers[call.call_id] = _failure_message(outcome)
        for call, capability_id, key, original in same_turn:
            # A repeat of a call of the same turn is settled by how that call ended: a duplicate of a success;
            # or, of a failure, that failure's answer — and not a failure of its own: the model had not seen
            # the error when it asked, and its one retry is still its to make (05 §8).
            first = outcomes[original]
            if isinstance(first, CapabilityResult):
                run.ledger.record(call.call_id, key, capability_id, "duplicate")
                _duplicate(run, call)
            else:
                run.ledger.record(call.call_id, key, capability_id, "copy")
                answers[call.call_id] = _failure_message(first)
        messages = [
            {"role": "tool", "tool_call_id": call.call_id, "content": answers[call.call_id]}
            for call in run.turn
        ]
        keys = {key for _, _, key in invoke}
        if run.ledger.duplicates_seen >= 2 or any(run.ledger.failures(key) >= 3 for key in keys):
            run.ending = _Ending("limit_exceeded", "no_progress")
            return {"messages": messages, "tool_calls_made": made, "route": "end"}
        return {"messages": messages, "tool_calls_made": made, "route": "model"}

    async def _invoke_all(
        self, run: _Run, calls: Sequence[tuple[_Call, CapabilityView, str]]
    ) -> dict[str, CapabilityResult | CallFailed]:
        """The calls that run, at most three at once, each with the run's taint as the turn began: a call made
        before an untrusted read is not affected by it (05 §8 "The run's own taint")."""
        gate = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
        ctx = run.ctx
        outcomes: dict[str, CapabilityResult | CallFailed] = {}

        async def one(call: _Call, view: CapabilityView) -> None:
            async with gate:
                capability_call = CapabilityCall(
                    capability_id=view.capability_id,
                    arguments=call.arguments,
                    scope_id=run.agent_run_id,
                    task_id=call.call_id,
                    agent_run_id=run.agent_run_id,
                    acting_agent=run.acting,
                    message=run.scope.message,
                )
                try:
                    result = await invoke_once(self._caller, capability_call, ctx)
                except CallFailed as failed:
                    _log.info(
                        "agent.call_failed",
                        agent_run_id=run.agent_run_id,
                        call_id=call.call_id,
                        code=failed.error.code,
                    )
                    outcomes[call.call_id] = failed
                    if failed.counts:  # reached `invoke`, and the request's budget did not refuse it
                        run.usage = _plus(run.usage, UsageSummary(tool_calls=1))
                else:
                    outcomes[call.call_id] = result
                    run.usage = _plus(run.usage, result.usage)

        try:
            async with asyncio.TaskGroup() as group:
                for call, view, _ in calls:
                    group.create_task(one(call, view))
        except BaseExceptionGroup as group:
            # A defect in a call is raised as it was, not as the task group's exception group (05 §8 "A
            # defect"): the run's row is written with `internal.error`, and the request ends as any defect
            # does.
            raise group.exceptions[0] from None
        return outcomes

    def _shown(self, run: _Run, call: _Call, view: CapabilityView, result: CapabilityResult) -> str:
        """A result as the model reads it — fitted, marked when tainted — and what the run learns from it: its
        taint, its classification, the result itself for the answer's artifacts."""
        text = fit_result(result.output, TOOL_RESULT_LIMIT)
        if result.tainted:
            text = mark_untrusted(text, self._boundary())
            run.ctx = run.ctx.model_copy(
                update={"taint": _with_source(run.ctx.taint, taint_source(view, view.capability_id))}
            )
        run.classification = _higher(run.classification, view.classification)
        run.results[call.call_id] = CitedResult(
            call_id=call.call_id,
            capability_id=view.capability_id,
            title=view.title,
            output_ref=result.output_ref,
            output=result.output,
        )
        return text

    # ------------------------------------------------------------------------------------------ finalize

    async def _finalize_node(self, state: AgentState, runtime: Runtime[_Run]) -> dict[str, Any]:
        run = runtime.context
        final = run.final_call
        issues = _check_final(run, final)
        if not issues:
            assert final is not None
            run.output = dict(final.arguments)
            cited = final.arguments.get("cited_calls", [])
            ids = (
                list(dict.fromkeys(c for c in cited if isinstance(c, str))) if isinstance(cited, list) else []
            )
            run.evidence = [run.results[call_id] for call_id in ids]
            stop: StopReason = "forced_final" if run.turn_was_last else "final_answer"
            run.ending = _Ending("completed", stop)
            return {"final_output": run.output, "stop_reason": stop, "route": "end"}
        if run.repairs >= 1 or state["steps"] > run.agent.max_steps:
            error = PlatformError("model.output_invalid", details={"reason": "final_answer"})
            run.ending = _Ending("failed", "output_invalid", error.to_error_info())
            return {"stop_reason": "output_invalid", "route": "end"}
        run.repairs += 1
        feedback = json.dumps(
            {"error": {"code": "model.output_invalid", "issues": issues}}, ensure_ascii=False
        )
        messages: list[dict[str, Any]] = []
        for call in run.turn:
            if call is final:
                content = feedback
            elif call.name in run.offered and not run.turn_was_last:
                content = json.dumps({"error": {"code": "model.output_invalid", "message": _NOT_RUN}})
            else:
                content = _error_message("tool.not_registered")
            messages.append({"role": "tool", "tool_call_id": call.call_id, "content": content})
        if final is None:
            # A reply that called no function has no call to answer: the issues go back as a message.
            messages.append({"role": "user", "content": feedback})
        return {"messages": messages, "route": "model"}

    # ----------------------------------------------------------------------------------------- recording

    async def _record(self, run: _Run) -> AgentRunResult:
        ending = run.ending or _Ending("failed", None, PlatformError("internal.error").to_error_info())
        if ending.stop_reason is not None and STATUS_OF[ending.stop_reason] != ending.status:
            raise AssertionError("a stop reason says the status (05 §8)")
        result = AgentRunResult(
            agent_run_id=run.agent_run_id,
            output=run.output,
            evidence=run.evidence if ending.status == "completed" else [],
            status=ending.status,
            stop_reason=ending.stop_reason,
            steps=run.steps,
            tool_calls=run.tool_calls_made,
            # Six decimal places, as the request's usage shows them (02 §3.9).
            usage=run.usage.model_copy(update={"cost_usd": run.usage.cost_usd.quantize(_MICRODOLLAR)}),
            tainted=run.ctx.taint.untrusted_content,
            taint_sources=list(run.ctx.taint.sources),
            classification=run.classification,
            error=ending.error,
        )
        # Shielded: a cancelled run is recorded before its `CancelledError` goes on.
        await asyncio.shield(self._runs.finished(run.ctx.tenant_id, result, self._clock.now()))
        # metric: aep_agent_runs_total{agent, status, stop_reason} (WP-7.1)
        counters.inc(
            RUNS_COUNTER,
            agent=run.agent.agent_id,
            status=result.status,
            stop_reason=result.stop_reason or "none",
        )
        # metric: aep_agent_steps{agent} — `result.steps`, one observation per run (WP-7.1)
        _log.info(
            "agent.run_finished",
            agent=run.agent.agent_id,
            agent_run_id=run.agent_run_id,
            status=result.status,
            stop_reason=result.stop_reason,
            steps=result.steps,
            tool_calls=result.tool_calls,
        )
        return result


_NOT_RUN: Final = "Not run: final_answer ends the run."


def _paired(
    specs: Sequence[FunctionSpec], candidates: Sequence[CapabilityView]
) -> list[tuple[FunctionSpec, CapabilityView]]:
    by_name = {to_function_name(view.capability_id): view for view in candidates}
    return [(spec, by_name[spec.name]) for spec in specs]


def _check_final(run: _Run, final: _Call | None) -> list[str]:
    """What is wrong with the final answer; nothing when it stands. The paths and the schema's words go back
    to the model, which wrote the values they may quote."""
    if final is None:
        return ["call final_answer to finish: it is the only way to answer"]
    if run.turn_was_last and len(run.turn) > 1:
        return ["this is your last step: call final_answer and nothing else"]
    if final.unreadable == "malformed":
        return ["/: the arguments were not one JSON object"]
    if final.unreadable == "oversize":
        return [f"/: the arguments are larger than {ARGUMENTS_LIMIT} bytes"]
    arguments = final.arguments
    issues = _issues(validate_instance(run.agent.output_schema or {"type": "object"}, dict(arguments)))
    cited = arguments.get("cited_calls")
    if not isinstance(cited, list):
        # Whatever the schema lets through: an answer says which calls it rests on (05 §8).
        issues.append("/cited_calls: must be a list of the ids of the calls the answer rests on")
    else:
        for index, call_id in enumerate(cited):
            if not isinstance(call_id, str) or not run.ledger.citable(call_id):
                issues.append(f"/cited_calls/{index}: not the id of a call of this run that succeeded")
    return list(dict.fromkeys(issues))[:_MAX_ISSUES]


def _duplicate(run: _Run, call: _Call) -> None:
    # metric: aep_agent_duplicate_calls_total{agent} (WP-7.1)
    counters.inc(DUPLICATES_COUNTER, agent=run.agent.agent_id)
    _log.info("agent.duplicate_call", agent_run_id=run.agent_run_id, call_id=call.call_id)


def _refused(run: _Run, call: _Call, reason: str) -> None:
    _log.info("agent.call_refused", agent_run_id=run.agent_run_id, call_id=call.call_id, reason=reason)
