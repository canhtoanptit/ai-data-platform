"""The policy decision point's input and answer (02 §12.1, §12.4).

The input follows the AuthZEN information model — subject, action, resource, context — and every key of 02
§12.1 is always present, `null` where it does not apply, so a rule never has to tell "absent" from "null".
It holds identifiers, roles, attributes and the few arguments a capability exposes to policy; it is stored
with the decision for `AEP_POLICY_INPUT_RETENTION_DAYS` so a candidate bundle can be replayed over it (02
§21.8), and therefore holds nothing else — never a message, a document or a whole payload (plan rule 15).

`ActingAgent` and `ApprovalContext` are defined in `common`, because `CapabilityCall` (WP-3.3) and the
approval service carry them too and `common` cannot import `policies`.
"""

from typing import Literal, Self

from pydantic import Field, JsonValue, StrictBool, StrictInt, model_validator

from aep.common.approvals import ApprovalContext
from aep.common.types import ActingAgent, Actor, ContractModel

__all__ = [
    "ActingAgent",
    "ApprovalContext",
    "Confirmation",
    "Obligations",
    "PolicyAction",
    "PolicyContext",
    "PolicyDecision",
    "PolicyInput",
    "PolicyResource",
    "PolicySubject",
    "PolicyTaint",
    "RequireApproval",
    "RequireConfirmation",
    "RunningBundle",
    "TenantPolicySettings",
]

# Whether the requester has confirmed, as the platform read it from stored records (02 §12.1).
Confirmation = Literal["none", "given", "inherited"]


class PolicySubject(ContractModel):
    type: Literal["user", "service"]
    id: str
    client_id: str | None  # the registered client of a machine; null for a person
    tenant_id: str
    operator: bool  # the subject's tenant is AEP_OPERATOR_TENANT — a fact the platform computes
    roles: list[str]
    groups: list[str]
    attributes: dict[str, str]
    permissions: list[str]  # resolved by `aep.policies.permissions` (02 §12.2)


class PolicyAction(ContractModel):
    name: str


class PolicyResource(ContractModel):
    """Every key of 02 §12.1's resource. A resource that is not a capability, tool or knowledge source has
    `null` for the capability's facts, `"policy"` and `"auto"` for its two modes, and `"any"` for its
    residency: the baseline compares `resource.residency` with the tenant's, and a `null` there would read as
    a mismatch for every tenant whose data must stay in a region (02 §12.1)."""

    type: str
    id: str
    version: str | None = None
    tenant_id: str | None = None  # null: a global definition, which `tenant.mismatch` never applies to
    owner_id: str | None = None
    pack_id: str | None = None
    domain: str | None = None
    permission: str | None = None
    execution_type: str | None = None
    risk_tier: str | None = None
    side_effect: bool | None = None
    external_communication: bool | None = None
    approval_mode: str = "policy"
    confirmation_mode: str = "auto"
    classification: str | None = None
    residency: str = "any"
    enabled_for_tenant: bool | None = None
    status: str | None = None


class TenantPolicySettings(ContractModel):
    r2_requires_approval: bool
    r3_dual_control: bool


class PolicyTaint(ContractModel):
    untrusted_content: bool


class PolicyContext(ContractModel):
    request_id: str | None
    channel: str
    execution_mode: str | None
    environment: str
    time: str  # RFC 3339, when the decision is asked for
    tenant_settings: TenantPolicySettings
    taint: PolicyTaint
    origin: Literal["text", "invoke", "proposal", "service"]
    confirm_requested: bool
    compensation: bool
    confirmation: Confirmation
    acting_agent: ActingAgent | None
    approval: ApprovalContext | None
    # Only the fields the capability lists under `spec.authorization.policyArguments` (04 §4.4); null for an
    # action that has no arguments.
    arguments_summary: dict[str, JsonValue] | None
    data_residency: str


class PolicyInput(ContractModel):
    subject: PolicySubject
    actor_chain: list[Actor]
    action: PolicyAction
    resource: PolicyResource
    context: PolicyContext

    def document(self) -> dict[str, JsonValue]:
        """The input as the engine receives it and as it is stored: every key, `null` included."""
        dumped: dict[str, JsonValue] = self.model_dump(mode="json")
        return dumped


# --- the answer (02 §12.4) ---------------------------------------------------------------------------------
# Strict: the engine's answer is parsed, never coerced. A `"true"` where a boolean belongs is a broken answer,
# and a broken answer is `policy.unavailable` (fail closed), never a decision.


class RequireApproval(ContractModel):
    required: StrictBool
    approver_principals: list[str]
    min_approvals: StrictInt
    expires_in_seconds: StrictInt
    rule: str


class RequireConfirmation(ContractModel):
    required: StrictBool
    rule: str


class Obligations(ContractModel):
    require_approval: RequireApproval
    require_confirmation: RequireConfirmation
    redact_fields: list[str]
    max_rows: StrictInt | None
    log_level: str


class PolicyDecision(ContractModel):
    """`allow = true` with `require_approval.required = true` means "allowed once approved" (02 §12.4): a
    pause, never permission to run. The platform assigns `decision_id` (`pdn_…`) when it stores the decision;
    an engine never sends one."""

    allow: StrictBool
    reasons: list[str] = Field(min_length=1)
    obligations: Obligations
    policy_revision: str = Field(min_length=1)
    decision_id: str | None = None

    @model_validator(mode="after")
    def _allow_matches_reasons(self) -> Self:
        # The baseline answers `["ok"]` exactly when nothing denies. An answer that allows with a reason to
        # deny, or denies with none, is not one this platform's rules can give: it is refused as malformed.
        if self.allow != (self.reasons == ["ok"]):
            raise ValueError("allow must be true exactly when reasons is ['ok']")
        return self

    @property
    def obligation_raised(self) -> bool:
        return self.obligations.require_approval.required or self.obligations.require_confirmation.required


# --- the running bundle (04 §4.2, `data.aep.meta`) ---------------------------------------------------------


class BundleSource(ContractModel):
    source: str  # "platform", or the pack id whose policy file this is
    hash: str  # "sha256:<hex>" of the file (the platform's: of all its files)


class RunningBundle(ContractModel):
    """What `aep policies build` wrote into `meta.rego`, as the engine serves it."""

    revision: str = Field(min_length=1)  # "<UTC date>.<short hash of all files>"
    content_hash: str
    sources: list[BundleSource]
    pack_policies: dict[str, str]  # pack id -> "sha256:<hex>" of its policies/policy.rego
