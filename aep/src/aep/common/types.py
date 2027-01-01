"""Core types shared by every module (02 §3). `Principal` and `RequestContext` arrive with WP-1.1."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

__all__ = ["Actor", "ContractModel", "ExecutionBudget", "JsonValue", "Taint", "UsageSummary"]


class ContractModel(BaseModel):
    """Base of every boundary model: unknown fields are an error and values do not change (02 §1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ExecutionBudget(ContractModel):
    max_tasks: int = 8
    max_parallel_tasks: int = 3
    max_agent_hops: int = 4  # call-chain depth: plan task -> agent -> capability (05 §7)
    max_runtime_seconds: int = 120
    max_model_calls: int = 12
    max_tool_calls: int = 20
    max_tokens: int = 60_000
    max_cost_usd: Decimal = Decimal("0.50")


class Actor(ContractModel):
    type: Literal["user", "service", "platform", "agent", "tool", "approver"]
    id: str
    version: str | None = None


class Taint(ContractModel):
    untrusted_content: bool = False  # a model in this run may have read text an outsider could have written
    sources: list[
        str
    ] = []  # 'knowledge:<source_id>', 'tool:<tool_id>', 'conversation:<id>', 'contained:<task_id>'
    contained: list[str] = []  # task ids of bounded outputs this step was given (02 §20.7)


class UsageSummary(ContractModel):
    model_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: Decimal = Decimal("0")  # serialised as a string: "0.004120"
    latency_ms: int = 0
