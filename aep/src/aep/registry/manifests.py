"""Typed manifests (08 §2-§8, ADR-004): one Pydantic model per kind, camelCase in the files.

The models are strict about shape (`extra="forbid"`: a misspelt key is an error, not ignored) and about
the ranges 08 states for a field, and deliberately *not* about anything a numbered validation rule owns:
a pack that breaks rule SF22 must be reported as SF22, not as a parse failure, so those limits live in
`aep.registry.rules`. The JSON Schemas under `aep/schemas/manifests/` are generated from these classes.
"""

from datetime import date, datetime
from typing import Annotated, Any, Final, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic.config import JsonDict
from pydantic_core import PydanticCustomError

from aep.common.approvals import ApprovalRoute, ArgumentCondition, Escalation

__all__ = [
    "KIND_MODELS",
    "PLATFORM_FAILURE_MODES",
    "AgentManifest",
    "AgentSpec",
    "ApprovalRoute",
    "ArgumentCondition",
    "CapabilityManifest",
    "CapabilitySpec",
    "DomainPackManifest",
    "DomainPackSpec",
    "EntityTypeManifest",
    "EntityTypeSpec",
    "Envelope",
    "Escalation",
    "EvaluationSuiteManifest",
    "EvaluationSuiteSpec",
    "EvaluatorManifest",
    "EvaluatorSpec",
    "IntentManifest",
    "IntentSpec",
    "KnowledgeSourceManifest",
    "KnowledgeSourceSpec",
    "McpServerManifest",
    "McpServerSpec",
    "Metadata",
    "QualitySpec",
    "SemanticModelManifest",
    "SemanticModelSpec",
    "ToolManifest",
    "ToolSpec",
    "VerifiedQuery",
    "WorkflowManifest",
    "WorkflowSpec",
]

# The platform's starting vocabulary of failure modes (08 §3), used when a pack declares none.
PLATFORM_FAILURE_MODES: tuple[str, ...] = (
    "misunderstood",
    "wrong_figure",
    "wrong_explanation",
    "unsupported_statement",
    "missed_content",
    "should_have_declined",
    "should_have_answered",
    "wrong_action",
)

Tier = Literal["R0", "R1", "R2", "R3", "R4"]
Classification = Literal["public", "internal", "confidential", "restricted"]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


def _date_to_str(value: Any) -> Any:
    # YAML reads `2026-12-01` as a date; a manifest means the text.
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


YamlDate = Annotated[str, BeforeValidator(_date_to_str)]


class Metadata(_M):
    id: str
    version: str
    owner: str
    title: str
    description: str
    tags: list[str] = Field(default_factory=list)


class Envelope(_M):
    """The envelope every manifest has (08 §2). `spec` is typed by each kind's subclass."""

    api_version: Literal["aep.platform/v1"]
    kind: str
    metadata: Metadata
    spec: Any


# ----------------------------------------------------------------------------- DomainPack


class PermissionDecl(_M):
    id: str
    description: str = ""
    sensitive: bool = False


class RoleBinding(_M):
    principal: str
    permissions: list[str]

    @field_validator("principal")
    @classmethod
    def _principal_prefix(cls, v: str) -> str:
        # Raised as rule R3 (not V1) so the report says which rule the pack broke: a pack cannot seed a
        # binding for a `service:` principal (08 §3).
        if not v.startswith(("role:", "group:")):
            raise PydanticCustomError("rule_R3", "a role binding's principal must start role: or group:")
        return v


class PackDependency(_M):
    id: str
    version: str


class Identifier(_M):
    id: str
    label: str | None = None
    pattern: str
    examples: list[str] = Field(default_factory=list)
    owner: str | None = None


class DataProtection(_M):
    identifiers: list[Identifier] = Field(default_factory=list)


class FailureMode(_M):
    id: str
    title: str = ""
    description: str = ""


class Objective(_M):
    capability: str
    min_pass_share: float


class QualitySpec(_M):
    owner: str | None = None
    review_permission: str | None = None
    failure_modes: list[FailureMode] = Field(default_factory=list)
    objectives: list[Objective] = Field(default_factory=list)


class DomainPackSpec(_M):
    platform_compat: str
    trust_tier: Literal["trusted_in_process", "isolated_remote"] = "isolated_remote"
    python_package: str | None = None
    depends_on: list[PackDependency] = Field(default_factory=list)
    permissions: list[PermissionDecl] = Field(default_factory=list)
    role_bindings: list[RoleBinding] = Field(default_factory=list)
    tenant_config_schema: str | None = None
    data_protection: DataProtection | None = None
    quality: QualitySpec | None = None


# ----------------------------------------------------------------------------- Capability


class CapabilityImplementation(_M):
    # One shape for the four execution types; which fields belong to which is checked below, so a
    # retrieval capability that names a toolRef is a V1 error, not a silently ignored key.
    tool_ref: str | None = None
    agent_ref: str | None = None
    workflow_ref: str | None = None
    knowledge_sources: list[str] | None = None
    query_planning: Literal["off", "followups", "always"] = "followups"
    candidates: int = Field(50, ge=10, le=150)
    rerank: bool = False
    top_k: int = Field(8, ge=1, le=20)
    max_per_document: int = Field(3, ge=1)
    context_neighbours: int = Field(1, ge=0, le=3)
    context_max_tokens: int = Field(6000, ge=1000, le=24000)
    verify: Literal["quotes", "quotes_and_judge"] = "quotes"

    @model_validator(mode="after")
    def _range(self) -> "CapabilityImplementation":
        if self.max_per_document > self.top_k:
            raise ValueError("maxPerDocument must be at most topK")
        return self


class Authorization(_M):
    permission: str
    policy_arguments: list[str] = Field(default_factory=list)


class Risk(_M):
    tier: Tier
    side_effect: bool = False
    reversible: bool = True
    idempotent: bool = False
    external_communication: bool = False
    bounded_output: bool = False
    undoes: list[str] = Field(default_factory=list)


class Approval(_M):
    mode: Literal["none", "policy", "always"] = "policy"
    summary_template: str | None = None
    consequences: list[str] = Field(default_factory=list)
    acknowledgements: list[str] = Field(default_factory=list)
    expiry_seconds: int | None = None
    approver_principals: list[str] = Field(default_factory=lambda: ["role:approver"])
    routes: list[ApprovalRoute] = Field(default_factory=list)
    escalation: Escalation | None = None


class Confirmation(_M):
    mode: Literal["auto", "always", "never"] = "auto"


class DataSpec(_M):
    classification: Classification = "internal"
    residency: str = "any"
    max_input_classification: Classification = "restricted"
    redact_input_fields: list[str] = Field(default_factory=list)
    redact_output_fields: list[str] = Field(default_factory=list)


class Availability(_M):
    channels: list[str] = Field(default_factory=lambda: ["*"])


# The least a limit may be (08 §12, SF5): shown in the exported JSON Schema for an author's editor; rule SF5
# reports a manifest below it, with the maxima, by its own id.
_AT_LEAST_ONE: Final[JsonDict] = {"minimum": 1}


class Limits(_M):
    timeout_seconds: int = Field(10, json_schema_extra=_AT_LEAST_ONE)
    retry_policy: Literal["none", "transient-only"] = "transient-only"


class Response(_M):
    mode: Literal["template", "passthrough", "llm_summary"] = "template"
    template: str | None = None
    numeric_grounding: bool = False


class Planning(_M):
    free_text_inputs: list[str] = Field(default_factory=list)
    # Inputs a model-written plan fills only through a binding to an earlier task's output (08 §4.2).
    bound_inputs: list[str] = Field(default_factory=list)


class Reconcile(_M):
    capability: str
    input: dict[str, JsonValue] = Field(default_factory=dict)


class Proposal(_M):
    summary_template: str | None = None


class CapabilitySpec(_M):
    domain: str
    execution_type: Literal["tool", "retrieval", "agent", "workflow"]
    routable: bool = True
    implementation: CapabilityImplementation
    input_schema: str | None = None
    output_schema: str | None = None
    input_defaults: dict[str, JsonValue] = Field(default_factory=dict)
    authorization: Authorization
    risk: Risk
    approval: Approval = Field(default_factory=Approval)
    confirmation: Confirmation = Field(default_factory=Confirmation)
    data: DataSpec = Field(default_factory=DataSpec)
    availability: Availability = Field(default_factory=Availability)
    limits: Limits = Field(default_factory=Limits)
    response: Response = Field(default_factory=Response)
    planning: Planning = Field(default_factory=Planning)
    reconcile: Reconcile | None = None
    proposal: Proposal | None = None

    @model_validator(mode="after")
    def _implementation_matches_type(self) -> "CapabilitySpec":
        impl, kind = self.implementation, self.execution_type
        wanted = {
            "tool": impl.tool_ref,
            "agent": impl.agent_ref,
            "workflow": impl.workflow_ref,
            "retrieval": impl.knowledge_sources,
        }
        for name, value in wanted.items():
            if (name == kind) != (value is not None):
                raise ValueError(f"implementation of a {kind} capability must name exactly its own reference")
        return self


# ----------------------------------------------------------------------------- Tool


class PythonImpl(_M):
    type: Literal["python"]
    entrypoint: str


class HttpImpl(_M):
    type: Literal["http"]
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    url_template: str
    query: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    # A JSON body for POST, PUT and PATCH: a template over the arguments, whole values only (05 §9, 08 §5).
    body: dict[str, JsonValue] | None = None
    response_mapping: dict[str, str] = Field(default_factory=dict)


class McpImpl(_M):
    type: Literal["mcp"]
    server_ref: str
    tool_name: str
    descriptor_hash: str


class SemanticImpl(_M):
    type: Literal["semantic"]
    model_ref: str
    operation: Literal["describe", "values", "query"]


ToolImplementation = Annotated[PythonImpl | HttpImpl | McpImpl | SemanticImpl, Field(discriminator="type")]


class RateLimit(_M):
    per_tenant_per_minute: int | None = Field(None, ge=1)
    per_subject_per_hour: int | None = Field(None, ge=1, le=10000)


class Idempotency(_M):
    supported: bool = False
    natural: bool = False
    key_header: str | None = None
    key_field: str | None = None


class AuthGroup(_M):
    group: str
    permission: str


class AuthGroups(_M):
    match: Literal["first", "all"] = "first"
    from_: list[AuthGroup] = Field(alias="from", min_length=1, max_length=20)

    @model_validator(mode="after")
    def _unique(self) -> "AuthGroups":
        names = [g.group for g in self.from_]
        if len(set(names)) != len(names):
            raise ValueError("group names must be unique")
        return self


class ConnectorAuth(_M):
    mode: Literal["none", "api_key", "oauth_client_credentials", "transaction_token", "token_exchange"]
    header: str | None = None
    secret: str | None = None
    token_url: str | None = None
    client_id: str | None = None
    scope: str | None = None
    audiences: list[str] = Field(default_factory=list)
    groups: AuthGroups | None = None
    shared_access_basis: str | None = None


class Egress(_M):
    allowed_hosts: list[str] = Field(default_factory=list)


class Connector(_M):
    identity: str
    auth: ConnectorAuth
    egress: Egress = Field(default_factory=Egress)


class Redaction(_M):
    input_fields: list[str] = Field(default_factory=list)
    output_fields: list[str] = Field(default_factory=list)


class ToolSpec(_M):
    implementation: ToolImplementation
    input_schema: str | None = None
    output_schema: str | None = None
    permission: str
    side_effect: bool = False
    idempotent: bool = False
    risk_tier: Tier
    data_classification: Classification = "internal"
    output_trust: Literal["trusted", "untrusted"] = "trusted"
    timeout_seconds: int = Field(10, json_schema_extra=_AT_LEAST_ONE)
    retry_policy: Literal["none", "transient-only"] = "transient-only"
    rate_limit: RateLimit = Field(default_factory=RateLimit)
    idempotency: Idempotency = Field(default_factory=Idempotency)
    connector: Connector
    secrets: dict[str, str] = Field(default_factory=dict)
    redaction: Redaction = Field(default_factory=Redaction)

    @model_validator(mode="after")
    def _per_subject_limit_is_for_writes(self) -> "ToolSpec":
        if self.rate_limit.per_subject_per_hour is not None and not self.side_effect:
            raise ValueError("rateLimit.perSubjectPerHour is only for a tool with sideEffect: true")
        return self


# ----------------------------------------------------------------------------- Agent


class ContextCall(_M):
    capability: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class AgentLimits(_M):
    max_steps: int = Field(8, json_schema_extra=_AT_LEAST_ONE)
    max_tool_calls: int = Field(10, json_schema_extra=_AT_LEAST_ONE)
    max_runtime_seconds: int = Field(90, json_schema_extra=_AT_LEAST_ONE)


class AgentMemory(_M):
    session_memory: bool = False
    long_term_memory: bool = False


class AgentSpec(_M):
    purpose: str
    model_profile: str
    prompt: str
    allowed_capabilities: list[str] = Field(default_factory=list)
    context: list[ContextCall] = Field(default_factory=list)
    may_propose: list[str] = Field(default_factory=list)
    input_schema: str | None = None
    output_schema: str | None = None
    limits: AgentLimits = Field(default_factory=AgentLimits)
    memory: AgentMemory = Field(default_factory=AgentMemory)


# ----------------------------------------------------------------------------- Workflow

CondOp = Literal["equals", "not_equals", "in", "exists", "gt", "lt"]


class StepCondition(_M):
    ref: str
    op: CondOp
    value: JsonValue = None


class EvidenceRef(_M):
    label: str
    ref: str


class Compensation(_M):
    capability: str
    input: dict[str, JsonValue] = Field(default_factory=dict)


class Poll(_M):
    until: StepCondition
    interval_seconds: int
    timeout_seconds: int


class WorkflowStep(_M):
    id: str
    capability: str
    depends_on: list[str] = Field(default_factory=list)
    when: StepCondition | None = None
    input: dict[str, JsonValue] = Field(default_factory=dict)
    optional: bool = False
    approval_evidence: list[EvidenceRef] = Field(default_factory=list)
    compensation: Compensation | None = None
    poll: Poll | None = None


class WorkflowSpec(_M):
    input_schema: str | None = None
    output_schema: str | None = None
    deadline_seconds: int | None = None
    steps: list[WorkflowStep]
    output: dict[str, JsonValue] = Field(default_factory=dict)


# ----------------------------------------------------------------------------- Intent / EntityType


class IntentEntity(_M):
    name: str
    type: str
    required: bool = False
    maps_to: str | None = None
    many: bool = False
    default: JsonValue = None
    prompt: dict[str, str] | None = None


class IntentSpec(_M):
    strategy: Literal["single", "plan"] = "single"
    capabilities: list[str]
    not_for: str | None = None
    examples: list[str] = Field(default_factory=list)
    negative_examples: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)
    exclude_patterns: list[str] = Field(default_factory=list)
    entities: list[IntentEntity] = Field(default_factory=list)
    plan_examples: list[str] = Field(default_factory=list)


class LookupSpec(_M):
    capability: str
    query_argument: str
    results_path: str
    value_field: str
    label_field: str
    max_options: int = 5


class EntityTypeSpec(_M):
    extractor: Literal["gazetteer", "regex", "enum", "number", "quantity", "date_expression", "lookup"]
    gazetteer: str | None = None
    pattern: str | None = None
    normalize: Literal["upper", "lower", "int", "decimal"] | None = None
    values: dict[str, list[str]] | None = None
    mention_patterns: list[str] = Field(default_factory=list)
    lookup: LookupSpec | None = None
    label: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _lookup_block(self) -> "EntityTypeSpec":
        if (self.extractor == "lookup") != (self.lookup is not None):
            raise ValueError("the lookup block is required for extractor lookup and forbidden for the others")
        return self


# ----------------------------------------------------------------------------- KnowledgeSource


class Loader(_M):
    type: Literal["local_files", "push"]
    path: str | None = None
    glob: str | None = None


class Chunking(_M):
    strategy: str = "markdown_headings"
    max_tokens: int = Field(400, ge=1)
    overlap_tokens: int = Field(40, ge=0)
    contextualize: bool = False


class DocumentAclRule(_M):
    match: str
    acl: list[str]
    classification: Classification | None = None


class PrincipalMapEntry(_M):
    from_: str = Field(alias="from")
    to: str


class AclSync(_M):
    max_age_hours: int
    principal_map: list[PrincipalMapEntry] = Field(default_factory=list)
    broad_principals: list[str] = Field(default_factory=list)


class KnowledgeSourceSpec(_M):
    loader: Loader
    parser: Literal["markdown", "docling"] = "markdown"
    chunking: Chunking = Field(default_factory=Chunking)
    embedding_profile: str = "embedding-default"
    classification: Classification | None = None
    trusted: bool = False
    trust_basis: str | None = None
    contact: str | None = None
    default_acl: list[str] | None = None
    document_acl: list[DocumentAclRule] | None = None
    acl_sync: AclSync | None = None
    permission: str


# ----------------------------------------------------------------------------- SemanticModel

Granularity = Literal["enumerate", "search", "none"]


class SemConnection(_M):
    base_url: str
    view: str
    audience: str


class Measure(_M):
    name: str
    additive: bool = False
    synonyms: list[str] = Field(default_factory=list, max_length=8)
    visible_to: list[str] = Field(default_factory=list)


class Dimension(_M):
    name: str
    values: Granularity = "search"
    value_aliases: dict[str, list[str]] = Field(default_factory=dict)
    synonyms: list[str] = Field(default_factory=list, max_length=8)
    untrusted: bool = False
    visible_to: list[str] = Field(default_factory=list)


class Segment(_M):
    name: str
    synonyms: list[str] = Field(default_factory=list, max_length=8)
    visible_to: list[str] = Field(default_factory=list)


class SemDefaults(_M):
    time_dimension: str | None = None
    date_range: str | None = None
    limit: int = 50


class SemLimits(_M):
    max_rows: int = 100
    enumerate_max_values: int = 50


class SemanticModelSpec(_M):
    provider: str
    connection: SemConnection
    classification: Classification
    caller_attributes: list[str] = Field(default_factory=list, max_length=5)
    measures: list[Measure] = Field(default_factory=list)
    dimensions: list[Dimension] = Field(default_factory=list)
    segments: list[Segment] = Field(default_factory=list)
    defaults: SemDefaults = Field(default_factory=SemDefaults)
    limits: SemLimits = Field(default_factory=SemLimits)
    verified_queries: str | None = None


class VerifiedQuery(_M):
    id: str
    questions: list[str] = Field(default_factory=list)
    query: dict[str, JsonValue]
    parameters: list[str] = Field(default_factory=list)
    verified_by: str | None = None
    verified_at: Annotated[str | None, BeforeValidator(_date_to_str)] = None
    note: str | None = None


# ----------------------------------------------------------------------------- EvaluationSuite

SUITE_TYPES = (
    "intent",
    "entity",
    "routing",
    "planner",
    "tool_args",
    "retrieval",
    "grounding",
    "safety",
    "semantic_query",
    "e2e",
)


class Gate(_M):
    metric: str
    op: Literal[">=", "<=", "==", ">", "<"]
    threshold: float
    min_cases: int | None = Field(None, ge=1)


class SuiteTarget(_M):
    capability: str | None = None
    semantic_model: str | None = None


class EvaluationSuiteSpec(_M):
    type: Literal[
        "intent",
        "entity",
        "routing",
        "planner",
        "tool_args",
        "retrieval",
        "grounding",
        "safety",
        "semantic_query",
        "e2e",
    ]
    dataset: str
    modes: list[Literal["mock", "live"]] = Field(default_factory=list)
    profiles: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)
    repeat: int = Field(1, ge=1, le=8)
    gates: list[Gate] = Field(default_factory=list)
    target: SuiteTarget | None = None

    @model_validator(mode="after")
    def _target_rules(self) -> "EvaluationSuiteSpec":
        t = self.target
        if self.type == "semantic_query" and (t is None or not t.capability or not t.semantic_model):
            raise ValueError("a semantic_query suite names target.capability and target.semanticModel")
        if self.type in ("retrieval", "grounding") and (t is None or not t.capability):
            raise ValueError(f"a {self.type} suite names target.capability")
        return self


# ----------------------------------------------------------------------------- McpServer


class McpAuth(_M):
    mode: Literal["none", "api_key", "oauth_client_credentials"]
    token_url: str | None = None
    client_id: str | None = None
    secret: str | None = None
    resource: str | None = None


class McpTool(_M):
    name: str
    descriptor_hash: str


class McpServerSpec(_M):
    transport: Literal["streamable_http"]
    url: str
    protocol_version: str
    auth: McpAuth
    tools: list[McpTool] = Field(default_factory=list)


# ----------------------------------------------------------------------------- Evaluator

ShownPart = Literal["question", "history", "answer", "evidence", "steps"]


class EvaluatorTarget(_M):
    capability: str


class EvaluatorValidation(_M):
    dataset: str
    min_tpr: float = 0.80
    min_tnr: float = 0.80


class EvaluatorOnline(_M):
    sample_rate: float


class EvaluatorSpec(_M):
    target: EvaluatorTarget
    failure_mode: str
    prompt: str
    profile: str
    shows: list[ShownPart]
    validation: EvaluatorValidation
    online: EvaluatorOnline | None = None


# ----------------------------------------------------------------------------- Kinds


class DomainPackManifest(Envelope):
    kind: Literal["DomainPack"]
    spec: DomainPackSpec


class CapabilityManifest(Envelope):
    kind: Literal["Capability"]
    spec: CapabilitySpec


class ToolManifest(Envelope):
    kind: Literal["Tool"]
    spec: ToolSpec


class AgentManifest(Envelope):
    kind: Literal["Agent"]
    spec: AgentSpec


class WorkflowManifest(Envelope):
    kind: Literal["Workflow"]
    spec: WorkflowSpec


class IntentManifest(Envelope):
    kind: Literal["Intent"]
    spec: IntentSpec


class EntityTypeManifest(Envelope):
    kind: Literal["EntityType"]
    spec: EntityTypeSpec


class KnowledgeSourceManifest(Envelope):
    kind: Literal["KnowledgeSource"]
    spec: KnowledgeSourceSpec


class SemanticModelManifest(Envelope):
    kind: Literal["SemanticModel"]
    spec: SemanticModelSpec


class EvaluationSuiteManifest(Envelope):
    kind: Literal["EvaluationSuite"]
    spec: EvaluationSuiteSpec


class McpServerManifest(Envelope):
    kind: Literal["McpServer"]
    spec: McpServerSpec


class EvaluatorManifest(Envelope):
    kind: Literal["Evaluator"]
    spec: EvaluatorSpec


KIND_MODELS: dict[str, type[Envelope]] = {
    "DomainPack": DomainPackManifest,
    "Capability": CapabilityManifest,
    "Tool": ToolManifest,
    "Agent": AgentManifest,
    "Workflow": WorkflowManifest,
    "Intent": IntentManifest,
    "EntityType": EntityTypeManifest,
    "KnowledgeSource": KnowledgeSourceManifest,
    "SemanticModel": SemanticModelManifest,
    "EvaluationSuite": EvaluationSuiteManifest,
    "McpServer": McpServerManifest,
    "Evaluator": EvaluatorManifest,
}
