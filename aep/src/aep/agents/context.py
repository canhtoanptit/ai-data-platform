"""An agent's `context` (08 §6, 05 §8 "Context before the first step"): the capabilities it is given before
its model writes anything.

`load_context(agent, agent_input, caller, ctx, …)` calls each manifest entry in order, before the first
`model` step. The arguments are the entry's literals, with every `$input.<property>` read from the validated
agent input (a property the input does not hold leaves the argument out, as an absent `$ctx.message` does).
Each call goes through the `CapabilityCaller` exactly as a call of the `tools` node does — a preflight with
the agent acting, so policy decides again and the decision is stored, then the invoker — with the task id
`ctx_<n>` (from 1) and the agent run as its scope. It is a real capability call: what it returns depends on
who is asking, so there is no shortcut around the invoker "because it is only metadata".

Each result is serialised by `fit_result` within `AEP_AGENT_CONTEXT_MAX_CHARS` and, when the invoker says it
is tainted, wrapped by `mark_untrusted` with a boundary of its own; the run's taint turns on with it, and the
next context call is made with that taint. A call that fails ends the run: the first failure is raised as
`ContextFailed` with its error, and no model call is made — an agent that could not load its context would
only guess. A capability the caller may not use is not skipped: its denial fails the run like any error.

A context call is in the run's `CallLedger` (asking again for what the context gave is a duplicate) and counts
as a tool call; its `ctx_<n>` id is never valid in `cited_calls`. The counts are the caller's as the calls
happen — `on_call()` as each starts, `on_usage(usage)` as each returns — so a run cut short while its context
loads (`maxRuntimeSeconds`) still records the calls it made.
"""

import copy
from collections.abc import Callable, Mapping
from typing import Final

from pydantic import Field

from aep.agents.calls import CallFailed, invoke_once
from aep.common.capabilities import CapabilityCall
from aep.common.errors import ErrorInfo
from aep.common.fit import fit_result
from aep.common.ports import CapabilityCaller
from aep.common.types import ActingAgent, ContractModel, JsonValue, RequestContext, Taint, UsageSummary
from aep.guardrails.marking import mark_untrusted
from aep.registry.views import AgentView

__all__ = ["CONTEXT_PREFIX", "ContextBlock", "ContextFailed", "context_arguments", "load_context"]

CONTEXT_PREFIX: Final = "ctx_"
_INPUT_REFERENCE: Final = "$input."


class ContextBlock(ContractModel):
    """One context call that succeeded: `text` is what the model is shown — fitted, and marked when tainted —
    inside `<context capability="…">`; `output` is the whole result."""

    call_id: str
    capability_id: str
    arguments: dict[str, JsonValue]
    output: dict[str, JsonValue]
    output_ref: str
    tainted: bool
    text: str
    usage: UsageSummary = Field(default_factory=UsageSummary)

    def rendered(self) -> str:
        return f'<context capability="{self.capability_id}">\n{self.text}\n</context>'


class ContextFailed(Exception):
    """A context call failed: the run ends `failed`, stop reason `context_failed`, with this error."""

    def __init__(
        self, number: int, capability_id: str, error: ErrorInfo, usage: UsageSummary | None = None
    ) -> None:
        super().__init__(error.code)
        self.usage = usage or UsageSummary()  # what the failed call counts for, when it reached `invoke`
        self.number = number  # the context calls made, the one that failed included
        self.call_id = f"{CONTEXT_PREFIX}{number}"
        self.capability_id = capability_id
        self.error = error


def context_arguments(
    arguments: Mapping[str, JsonValue], agent_input: Mapping[str, JsonValue]
) -> dict[str, JsonValue]:
    """The entry's arguments with each `$input.<property>` resolved against the agent input; any other value
    is a literal, copied."""
    resolved: dict[str, JsonValue] = {}
    for name, value in arguments.items():
        if isinstance(value, str) and value.startswith(_INPUT_REFERENCE):
            prop = value[len(_INPUT_REFERENCE) :]
            if prop in agent_input:
                resolved[name] = copy.deepcopy(agent_input[prop])
        else:
            resolved[name] = copy.deepcopy(value)
    return resolved


def _tainted(taint: Taint, source: str) -> Taint:
    return Taint(
        untrusted_content=True,
        sources=list(dict.fromkeys([*taint.sources, source])),
        contained=list(taint.contained),
    )


async def load_context(
    agent: AgentView,
    agent_input: Mapping[str, JsonValue],
    caller: CapabilityCaller,
    ctx: RequestContext,
    *,
    agent_run_id: str,
    acting_agent: ActingAgent,
    message: str | None,
    limit: int,
    boundary: Callable[[], str],
    taint_source: Callable[[str], str],
    on_call: Callable[[], None] = lambda: None,
    on_usage: Callable[[UsageSummary], None] = lambda usage: None,
) -> list[ContextBlock]:
    """The agent's context blocks, in manifest order (see the module). `ctx` carries the run's taint at the
    start; `taint_source(capability_id)` names the source a tainted result adds. Raises `ContextFailed`, whose
    usage is the failed call's own (`on_usage` is not called for it)."""
    blocks: list[ContextBlock] = []
    for number, entry in enumerate(agent.context, start=1):
        call_id = f"{CONTEXT_PREFIX}{number}"
        arguments = context_arguments(entry.arguments, agent_input)
        call = CapabilityCall(
            capability_id=entry.capability,
            arguments=arguments,
            scope_id=agent_run_id,
            task_id=call_id,
            agent_run_id=agent_run_id,
            acting_agent=acting_agent,
            message=message,
        )
        on_call()
        try:
            result = await invoke_once(caller, call, ctx)
        except CallFailed as failed:
            usage = UsageSummary(tool_calls=1 if failed.counts else 0)
            raise ContextFailed(number, entry.capability, failed.error.to_error_info(), usage) from None
        on_usage(result.usage)
        text = fit_result(result.output, limit)
        if result.tainted:
            text = mark_untrusted(text, boundary())
            ctx = ctx.model_copy(update={"taint": _tainted(ctx.taint, taint_source(entry.capability))})
        blocks.append(
            ContextBlock(
                call_id=call_id,
                capability_id=entry.capability,
                arguments=arguments,
                output=result.output,
                output_ref=result.output_ref,
                tainted=result.tainted,
                text=text,
                usage=result.usage,
            )
        )
    return blocks
