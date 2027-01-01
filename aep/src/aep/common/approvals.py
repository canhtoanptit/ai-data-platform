"""Approval route models (02 §13.5). They live in `common` because the approval service and the invoker
use them and a lower layer may not import `registry`; the manifests use these same classes.

`ApprovalContext` is the approval that accompanies a call, as policy sees it (02 §12.1 `context.approval`).
It is defined once, here, because the policy input, the tool gateway and the approval service all use it.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

CONDITION_OPS = ("equals", "not_equals", "in", "exists", "gt", "lt")


class _CamelModel(BaseModel):
    # Manifest keys are camelCase, Python is snake_case; a misspelt key is an error, not ignored.
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


class ArgumentCondition(_CamelModel):
    argument: str  # dotted path into the resolved arguments
    # A plain string checked by a validator rather than a Literal, so that a pack with an unknown operator
    # is reported as rule SF22 (the rule that owns routes) and not as a parse failure. The JSON Schema
    # still lists the operators.
    op: Annotated[str, Field(json_schema_extra={"enum": list(CONDITION_OPS)})]
    value: JsonValue = None

    @field_validator("op")
    @classmethod
    def _known_op(cls, v: str) -> str:
        if v not in CONDITION_OPS:
            raise PydanticCustomError(
                "rule_SF22", "an approval condition's op is one of {ops}", {"ops": CONDITION_OPS}
            )
        return v


class Escalation(_CamelModel):
    after_seconds: int  # 300 - 604800 (rule SF22 checks it against the approval's expiry)
    principals: list[str]


class ApprovalContext(BaseModel):
    """`context.approval` of the policy input (02 §12.1): what the platform read from the stored record and
    recomputed, never what a caller asserts.

    `payload_hash` is the hash stored on the approval; `expected_payload_hash` is recomputed from the
    arguments about to run — null for a record that needed only the requester's confirmation (`min_approvals =
    0`), which policy sees as `context.confirmation` alone. `expires_at` is RFC 3339, as the engine parses it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: str
    status: Literal["awaiting_confirmation", "pending", "approved", "rejected", "expired", "cancelled"]
    payload_hash: str
    expected_payload_hash: str | None
    approver_ids: list[str]
    requested_by: str
    expires_at: str


class ApprovalSpec(BaseModel):
    """What is asked of the people a call waits for (05 §7): the resolved action, its hash, who may approve,
    how many must, for how long, whether the requester confirms first, and why. Rendering a summary for them,
    choosing a route and resolving evidence are the approval service's (WP-5.1), which extends this."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capability_id: str
    capability_version: str
    arguments: dict[str, JsonValue]
    payload_hash: str
    approver_principals: list[str]
    min_approvals: int
    expires_in_seconds: int
    confirmation_required: bool
    policy_rule: str
    taint_sources: list[str] = Field(default_factory=list)


class VerifiedRecord(BaseModel):
    """What the `ApprovalVerifier` (02 §13.3) found for the record a call carries: the approval as policy sees
    it — `None` for a record that needed only the requester's confirmation — and whether that confirmation was
    given. Read from stored records by the verifier; never a value a caller passes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    approval: ApprovalContext | None
    confirmation: Literal["given", "none"]


class ApprovalRoute(_CamelModel):
    when: list[ArgumentCondition] = Field(default_factory=list)  # all must hold; empty = always
    approver_principals: list[str]
    min_approvals: int = 1  # 1 - 3 (rule SF22)
    escalation: Escalation | None = None
