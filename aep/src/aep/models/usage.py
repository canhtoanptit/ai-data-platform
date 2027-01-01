"""`runtime.model_calls`: one row per call a gateway made, success or failure (03 §5, 02 §15).

A row holds identifiers, counts and costs — never a prompt, a message or a reply (rule 15). A call made on
the platform's own account (`_platform`, WP-2.3) is written through `platform_session()` and found under that
tenant; every other through the tenant's own session, as row security requires.

A row that cannot be written is logged and counted and does not fail the call: the call has been made and
paid for, and the answer is wanted. The counter is what an operator watches for lost usage.
"""

from decimal import Decimal
from typing import Literal, Protocol

import structlog
from pydantic import Field
from sqlalchemy import insert

from aep.common.ids import new_id
from aep.common.types import ContractModel
from aep.models.ports import ModelCallContext
from aep.observability import counters
from aep.storage.engine import Engines
from aep.storage.session import PLATFORM_TENANT, platform_session, tenant_session
from aep.storage.tables import model_calls

_log = structlog.get_logger(__name__)

CallStatus = Literal["ok", "error"]
_MICRODOLLAR = Decimal("0.000001")


class ModelCallRecord(ContractModel):
    profile: str
    status: CallStatus
    latency_ms: int
    provider_model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cost_usd: Decimal | None = Field(default=None)
    error_code: str | None = None


class CallRecorder(Protocol):
    """What the gateway needs to record a call: `UsageRecorder`, or a list in a unit test."""

    async def record(self, ctx: ModelCallContext, call: ModelCallRecord) -> str | None: ...


class UsageRecorder:
    def __init__(self, engines: Engines) -> None:
        self._engines = engines

    async def record(self, ctx: ModelCallContext, call: ModelCallRecord) -> str | None:
        """Write the row; its id, or None when the write failed."""
        call_id = new_id("mdl")
        values = {
            "model_call_id": call_id,
            "tenant_id": ctx.tenant_id,
            "request_id": ctx.request_id,
            "workflow_id": ctx.workflow_id,
            "task_id": ctx.task_id,
            "agent_run_id": ctx.agent_run_id,
            "purpose": ctx.purpose,
            "profile": call.profile,
            "provider_model": call.provider_model,
            "prompt_id": ctx.prompt_id,
            "prompt_version": ctx.prompt_version,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            "cached_tokens": call.cached_tokens,
            "cost_usd": None if call.cost_usd is None else call.cost_usd.quantize(_MICRODOLLAR),
            "latency_ms": call.latency_ms,
            "status": call.status,
            "error_code": call.error_code,
        }
        try:
            if ctx.tenant_id == PLATFORM_TENANT:
                async with platform_session(self._engines) as conn:
                    await conn.execute(insert(model_calls).values(**values))
            else:
                async with tenant_session(self._engines, ctx.tenant_id) as conn:
                    await conn.execute(insert(model_calls).values(**values))
        except Exception as exc:
            _log.error("model.call_record_failed", profile=call.profile, error=type(exc).__name__)
            counters.inc("aep_model_call_record_failed_total", profile=call.profile)
            return None
        return call_id
