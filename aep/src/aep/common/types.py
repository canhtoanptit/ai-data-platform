"""Core types shared by every module (02 §3)."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator

__all__ = [
    "ActingAgent",
    "Actor",
    "Channel",
    "ContractModel",
    "ExecutionBudget",
    "JsonValue",
    "Principal",
    "PrincipalSnapshot",
    "RequestContext",
    "StrictBody",
    "Taint",
    "TenantSettings",
    "UsageSummary",
]


# A person's sentence in a request — a reason, a comment, a purpose — is measured after its surrounding
# whitespace is removed, and stored so (02 §5): ten spaces and two letters is not a ten-character reason.
TrimmedReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)]
TrimmedComment = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
TrimmedPurpose = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=200)]


# One type for the channel of a request, shared by the request body and the context (02 §3.3, §5.1).
Channel = Literal["portal", "console", "api", "teams", "slack", "mcp", "a2a", "eval"]


class ContractModel(BaseModel):
    """Base of every boundary model: unknown fields are an error and values do not change (02 §1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class StrictBody(ContractModel):
    """The base of every request body model: unknown fields refused, nothing coerced (02 §5).

    Defined here, below the API, because the request pipeline takes the body of `POST /v1/requests` and may
    not import `aep.api`; `aep.api.body` re-exports it, and that is the name routers use.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ExecutionBudget(ContractModel):
    # Bounds (02 §3.5): a run that may release nothing, or that has no time, would only wait for its deadline,
    # so these three are at least 1; a count, the tokens and the cost may be 0 (nothing of that kind allowed).
    # A tenant's per-request budget is one of these, so a setting below a bound is refused with it.
    max_tasks: int = Field(8, ge=1)
    max_parallel_tasks: int = Field(3, ge=1)
    max_agent_hops: int = Field(4, ge=0)  # call-chain depth: plan task -> agent -> capability (05 §7)
    max_runtime_seconds: int = Field(120, ge=1)
    max_model_calls: int = Field(12, ge=0)
    max_tool_calls: int = Field(20, ge=0)
    max_tokens: int = Field(60_000, ge=0)
    max_cost_usd: Decimal = Field(Decimal("0.50"), ge=0)


class Actor(ContractModel):
    type: Literal["user", "service", "platform", "agent", "tool", "approver"]
    id: str
    version: str | None = None


class ActingAgent(ContractModel):
    """The agent that makes a capability call on the subject's behalf (02 §12.1 `context.acting_agent`).

    Defined here, below `policies`, because the policy input and `CapabilityCall` (WP-3.3) both carry one and
    `common` may not import `policies`. `allowed_capabilities` is the agent's manifest list, as registered.
    """

    id: str
    version: str
    allowed_capabilities: list[str]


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


# --- 02 §3.4: the `settings` column of control.tenants ------------------------------------------------------
# Every key of the document with its default, and the range the document gives where it gives one. A stored
# document that holds none of a group's keys loads with that group's defaults.

DetectionMode = Literal["observe", "enforce"]
Classification = Literal["public", "internal", "confidential", "restricted"]  # 04 §9.1
ContentCapture = Literal["metadata_only", "reference", "full"]


class TenantBudget(ContractModel):
    per_request: ExecutionBudget = Field(default_factory=ExecutionBudget)
    daily_cost_usd: float = 50.0
    monthly_cost_usd: float = 1000.0
    max_concurrent_workflows: int = Field(20, ge=1, le=500)


class RateLimits(ContractModel):
    requests_per_minute_per_user: int = 30
    requests_per_minute_per_tenant: int = 600


class RetentionSettings(ContractModel):
    conversation_days: int = 30
    request_days: int = 90
    task_output_days: int = 30
    captured_content_days: int = Field(14, ge=1, le=30)


class ApprovalSettings(ContractModel):
    r2_requires_approval: bool = False
    r3_dual_control: bool = False
    default_expiry_seconds: int = 86400
    decision_max_auth_age_seconds: int = Field(900, ge=300, le=86400)
    authz_window_seconds: int = Field(604800, ge=3600, le=604800)  # 02 §21.3
    reminder_after_fraction: float = Field(0.5, ge=0.1, le=0.9)


class NotificationSettings(ContractModel):
    webhook_url: str | None = None  # write-only: shown everywhere as `scheme://host sha256:<16 hex>` (§21.3)
    secret_ref: str | None = None
    link_base: str | None = None
    include_summary: bool = False

    @field_validator("webhook_url")
    @classmethod
    def _an_address(cls, value: str | None) -> str | None:
        """An http(s) address with a host and no whitespace — so the masked form the platform shows, which
        has a space in it, can never be sent back as if it were the address."""
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname or any(c.isspace() for c in value):
            raise ValueError("an http(s) address with a host and no whitespace")
        return value


class PlanningSettings(ContractModel):
    enabled: bool = True


class ModelPolicySettings(ContractModel):
    max_classification_external: Classification = "internal"


class DetectionSettings(ContractModel):
    user_input: DetectionMode = "observe"
    content: DetectionMode = "observe"


class ValueGuardSettings(ContractModel):
    email: DetectionMode = "enforce"
    phone: DetectionMode = "observe"
    identifier: DetectionMode = "enforce"


class GuardSettings(ContractModel):
    link_allowlist: list[str] = Field(default_factory=list)
    injection_block_score: float = Field(0.95, ge=0.80, le=1.0)
    detection: DetectionSettings = Field(default_factory=DetectionSettings)
    values: ValueGuardSettings = Field(default_factory=ValueGuardSettings)
    strict_sources: bool = False
    trusted_sources: list[str] = Field(default_factory=list)
    review_enabled: bool = False


class RoutingSettings(ContractModel):
    fallback_intent: str | None = None
    similarity_fast_accept: bool = False
    compound_requests: Literal["answer", "ask"] = "answer"


class UnderstandingSettings(ContractModel):
    review_enabled: bool = False
    review_sample_rate: float = Field(0.02, ge=0.0, le=1.0)


class QualitySettings(ContractModel):
    review_enabled: bool = False
    review_target_per_week: int = Field(30, ge=0, le=500)
    double_review_share: float = Field(0.0, ge=0.0, le=0.5)
    online_evaluation: Literal["off", "code", "judges"] = "code"
    online_judge_budget_usd_per_day: float = Field(5.0, ge=0.0, le=1000.0)


class AccessSettings(ContractModel):
    broad_principals: list[str] = Field(default_factory=lambda: ["role:employee"])


class TenantSettings(ContractModel):
    """A tenant's own settings (02 §3.4). Read for a request from the tenant cache, never from a token."""

    default_locale: str = "en"
    default_timezone: str = "UTC"
    budget: TenantBudget = Field(default_factory=TenantBudget)
    rate_limits: RateLimits = Field(default_factory=RateLimits)
    retention: RetentionSettings = Field(default_factory=RetentionSettings)
    approvals: ApprovalSettings = Field(default_factory=ApprovalSettings)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    planning: PlanningSettings = Field(default_factory=PlanningSettings)
    # Never above the platform ceiling AEP_CONTENT_CAPTURE: `aep.common.settings.effective_content_capture`.
    content_capture: ContentCapture = "metadata_only"
    model_policy: ModelPolicySettings = Field(default_factory=ModelPolicySettings)
    guards: GuardSettings = Field(default_factory=GuardSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    understanding: UnderstandingSettings = Field(default_factory=UnderstandingSettings)
    quality: QualitySettings = Field(default_factory=QualitySettings)
    access: AccessSettings = Field(default_factory=AccessSettings)


# --- 02 §3.1-§3.3: who is calling, and the request they are making ------------------------------------------


class Principal(ContractModel):
    """The only representation of "who is calling" inside the platform (02 §3.1).

    Every fact here was granted by the tenant the token is for: a person's roles and groups come from that
    tenant's entry of the organization claim and from nowhere else (04 §2.2). The raw bearer token is not a
    field (`aep.auth.context.current_token()`).
    """

    subject_id: str  # token `sub`
    subject_type: Literal["user", "service"]
    tenant_id: str  # resolved, validated against control.tenants
    username: str | None = None
    email: str | None = None
    email_verified: bool = False  # token `email_verified`; false when the claim is absent or not a boolean
    roles: frozenset[str]  # granted in THIS tenant
    groups: frozenset[str] = frozenset()  # paths relative to the organization; none for a service
    attributes: dict[str, str] = Field(default_factory=dict)  # team, department, region — from those groups
    scopes: frozenset[str] = frozenset()
    authorized_party: str | None = None  # token `azp`: an allowed client, or a registered service client
    token_id: str | None = None  # token `jti`
    auth_time: datetime | None = None  # None when absent: a sign-in of unknown age is too old
    expires_at: datetime
    permissions: frozenset[str] = frozenset()  # resolved from control.role_bindings (02 §12.2), WP-1.3

    def principals(self) -> list[str]:
        """Access principals for ACL matching, most specific first.

        ['user:<sub>', 'email:<email>', 'role:<r>'..., 'group:<g>'..., 'tenant:<tenant_id>']; a service
        subject starts with 'service:<client id>' in place of 'user:<sub>'. 'email:<email>' (lower-cased) only
        when the address is verified: documents synchronised from a source system name readers by address,
        and an address nobody verified must never open one (04 §9.8).
        """
        if self.subject_type == "service":
            first = f"service:{self.authorized_party}"
        else:
            first = f"user:{self.subject_id}"
        result = [first]
        if self.email and self.email_verified:
            result.append(f"email:{self.email.lower()}")
        result.extend(f"role:{role}" for role in sorted(self.roles))
        result.extend(f"group:{group}" for group in sorted(self.groups))
        result.append(f"tenant:{self.tenant_id}")
        return result


class PrincipalSnapshot(ContractModel):
    """What a durable workflow stores so its tasks can be authorised after the token expired (02 §3.2).

    An input to policy, not a credential.
    """

    subject_id: str
    subject_type: Literal["user", "service"]
    tenant_id: str
    roles: list[str]
    groups: list[str]
    attributes: dict[str, str]
    permissions: list[str]
    # The registered client of a service subject; a resumed step needs it for the `service:<client id>`
    # principal and for policy's `subject.client_id`.
    client_id: str | None = None
    captured_at: datetime


class RequestContext(ContractModel):
    """Created once per request and passed explicitly to every service call (02 §3.3)."""

    request_id: str
    trace_id: str  # 32 hex characters (W3C trace id)
    tenant_id: str
    principal: Principal
    conversation_id: str | None = None
    channel: Channel = "api"
    locale: str = "en"  # BCP 47
    timezone: str = "UTC"  # IANA name
    received_at: datetime
    registry_revision: int
    policy_revision: str
    idempotency_key: str | None = None
    budget: ExecutionBudget
    actor_chain: list[Actor]  # starts as [user or service, platform]
    taint: Taint = Field(default_factory=Taint)
    origin: Literal["text", "invoke", "proposal", "service"] = "text"
    confirm_requested: bool = False
    # As read for this request, from the tenant cache (at most 60 s old; dropped in-process by a settings
    # change, 02 §21.3) — never from the token.
    tenant_settings: TenantSettings
