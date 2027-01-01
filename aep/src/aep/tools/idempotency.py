"""The idempotency key of a logical action (02 §11.5).

Stable across retries of the same task — a retry re-enters the gateway with the same key, which is how the
partial unique indexes of `runtime.tool_executions` find the earlier attempt — and different for any change
in the tenant, the scope, the task, the capability's version or any argument.
"""

from aep.common.hashing import canonical_json, sha256_hex
from aep.common.types import JsonValue

__all__ = ["derive_idempotency_key"]


def derive_idempotency_key(
    *,
    tenant_id: str,
    scope_id: str,
    task_id: str,
    capability_id: str,
    capability_version: str,
    arguments: JsonValue,
) -> str:
    """`idem_` and 32 hex characters. `scope_id` is the workflow id, or the request id for a direct call."""
    material = canonical_json([tenant_id, scope_id, task_id, capability_id, capability_version, arguments])
    return "idem_" + sha256_hex(material)[:32]
