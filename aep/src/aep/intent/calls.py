"""The `ModelCallContext` of a model call made on a request's behalf."""

from aep.auth.principal import subject_ref
from aep.common.types import RequestContext
from aep.models.ports import ModelCallContext, Purpose


def call_context(
    ctx: RequestContext, purpose: Purpose, *, prompt_id: str | None = None, prompt_version: str | None = None
) -> ModelCallContext:
    return ModelCallContext(
        tenant_id=ctx.tenant_id,
        request_id=ctx.request_id,
        subject_ref=subject_ref(ctx.tenant_id, ctx.principal.subject_id),
        purpose=purpose,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
    )
