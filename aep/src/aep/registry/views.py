"""The read models other modules use (WP-1.3): what a capability, tool, agent, intent or evaluator *is* once
registered, without the manifest's every field.

Each is built from a stored `ItemRecord` by parsing its manifest with the same model the validator used, so a
view and a validation never disagree about a field. Views are immutable; the snapshot hands them out.
"""

from collections.abc import Mapping
from datetime import date, datetime
from types import MappingProxyType
from typing import Any

import yaml
from pydantic import Field, field_validator

from aep.common.entities import LookupEntitySpec
from aep.common.types import ContractModel, JsonValue
from aep.registry.manifests import (
    AgentManifest,
    CapabilityManifest,
    DomainPackManifest,
    EntityTypeManifest,
    EvaluatorManifest,
    IntentManifest,
    ToolManifest,
    WorkflowManifest,
)
from aep.registry.repository import ItemRecord, ReleaseRecord
from aep.sdk.pack_yaml import PackYamlError, load_pack_yaml


def _read_only(files: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(files))


class CapabilityView(ContractModel):
    capability_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    title: str
    description: str
    domain: str
    execution_type: str
    routable: bool
    permission: str
    risk_tier: str
    side_effect: bool
    classification: str
    # The facts a policy decision rests on (02 §12.1): the resource of `capability.invoke` is built from them.
    external_communication: bool = False
    approval_mode: str = "policy"
    confirmation_mode: str = "auto"
    residency: str = "any"
    policy_arguments: list[str] = Field(default_factory=list)
    # What routing reads to say which inputs are still missing, and where the capability may be offered
    # (05 §4.1 steps 2-3): the manifest's `inputDefaults` (a literal, or `$ctx.<name>`) and
    # `availability.channels`.
    input_defaults: dict[str, JsonValue] = Field(default_factory=dict)
    channels: list[str] = Field(default_factory=lambda: ["*"])
    tags: list[str] = Field(default_factory=list)
    tool_ref: str | None = None
    agent_ref: str | None = None
    workflow_ref: str | None = None
    # What running and answering a capability reads (05 §7, §13): the retry policy and whether the task is
    # idempotent, whether its output is bounded (02 §20.7), who approves it when approval is asked for, how
    # the answer is worded (`response.mode`, and the template's path as the manifest writes it; its text
    # is in `files`).
    retry_policy: str = "transient-only"
    idempotent: bool = False
    bounded_output: bool = False
    approver_principals: list[str] = Field(default_factory=list)
    approval_expiry_seconds: int | None = None
    response_mode: str = "template"
    response_template: str | None = None
    # `response.numericGrounding` (08 §4.2, 05 §8): every number of an agent's answer must be in the results
    # it cites, or the answer is flagged `ungrounded_numbers` (WP-4.4).
    numeric_grounding: bool = False
    # What the plan validator reads (02 §9.3 checks 11, 14, 15), each defaulting to the manifest's own default
    # (08 §4): the classification an input may carry at most, the inputs a planner may write itself (the
    # manifest's `planning.freeTextInputs`; `aep.planning.grounding.free_text_inputs` adds a retrieval's
    # `question`), the inputs a planner may fill only through a binding (`planning.boundInputs`, read through
    # `aep.planning.grounding.bound_inputs`), and the look-up that settles a write whose outcome is unknown
    # (`reconcile.capability`).
    max_input_classification: str = "restricted"
    # The manifest's `data.redactInputFields` (WP-4.2): what a task's stored input shows redacted, with the
    # tool's own `redaction.inputFields` and the global patterns.
    redact_input_fields: list[str] = Field(default_factory=list)
    declared_free_text_inputs: list[str] = Field(default_factory=list)
    declared_bound_inputs: list[str] = Field(default_factory=list)
    reconcile_capability: str | None = None
    input_schema: dict[str, JsonValue] | None = None
    output_schema: dict[str, JsonValue] | None = None
    contract_hash: str
    # The text of the templates and prompts this item's manifest names, by the path it writes (08 §2): what
    # the request path reads instead of the pack's files. Read-only, and served from the snapshot.
    files: Mapping[str, str] = Field(default_factory=dict)

    @field_validator("files", mode="after")
    @classmethod
    def _files_read_only(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return _read_only(value)

    @classmethod
    def from_item(cls, item: ItemRecord) -> "CapabilityView":
        manifest = CapabilityManifest.model_validate(item.manifest)
        spec = manifest.spec
        return cls(
            capability_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            title=manifest.metadata.title,
            description=manifest.metadata.description,
            domain=spec.domain,
            execution_type=spec.execution_type,
            routable=spec.routable,
            permission=spec.authorization.permission,
            risk_tier=spec.risk.tier,
            side_effect=spec.risk.side_effect,
            classification=spec.data.classification,
            external_communication=spec.risk.external_communication,
            approval_mode=spec.approval.mode,
            confirmation_mode=spec.confirmation.mode,
            residency=spec.data.residency,
            policy_arguments=list(spec.authorization.policy_arguments),
            input_defaults=dict(spec.input_defaults),
            channels=list(spec.availability.channels),
            tags=list(manifest.metadata.tags),
            tool_ref=spec.implementation.tool_ref,
            agent_ref=spec.implementation.agent_ref,
            workflow_ref=spec.implementation.workflow_ref,
            retry_policy=spec.limits.retry_policy,
            idempotent=spec.risk.idempotent,
            bounded_output=spec.risk.bounded_output,
            approver_principals=list(spec.approval.approver_principals),
            approval_expiry_seconds=spec.approval.expiry_seconds,
            response_mode=spec.response.mode,
            response_template=spec.response.template,
            numeric_grounding=spec.response.numeric_grounding,
            max_input_classification=spec.data.max_input_classification,
            redact_input_fields=list(spec.data.redact_input_fields),
            declared_free_text_inputs=list(spec.planning.free_text_inputs),
            declared_bound_inputs=list(spec.planning.bound_inputs),
            reconcile_capability=None if spec.reconcile is None else spec.reconcile.capability,
            input_schema=item.input_schema,
            output_schema=item.output_schema,
            contract_hash=item.contract_hash,
            files=item.files,
        )


class HttpToolView(ContractModel):
    """A declarative HTTP tool's request and response mapping (08 §5), as the HTTP adapter reads it."""

    method: str
    url_template: str
    query: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: dict[str, JsonValue] | None = None
    response_mapping: dict[str, str] = Field(default_factory=dict)


class ToolView(ContractModel):
    tool_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    permission: str
    risk_tier: str
    side_effect: bool
    implementation_type: str
    auth_mode: str
    output_trust: str
    input_schema: dict[str, JsonValue] | None = None
    output_schema: dict[str, JsonValue] | None = None
    contract_hash: str
    # What the Python adapter needs and nothing else: the entry point the manifest names, the package the
    # pack declares, and the tier its release was granted. None for a tool that is not Python.
    entrypoint: str | None = None
    python_package: str | None = None
    granted_tier: str | None = None
    # What the gateway needs (WP-3.2, 02 §11.4): the manifest's limits, idempotency, egress, credentials and
    # redaction, and an HTTP tool's request. Each default is the manifest's own (08 §5).
    classification: str = "internal"
    timeout_seconds: int = 10
    idempotent: bool = False
    idempotency_supported: bool = False
    idempotency_key_header: str | None = None
    idempotency_key_field: str | None = None
    rate_per_tenant_per_minute: int | None = None
    rate_per_subject_per_hour: int | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    secrets: dict[str, str] = Field(default_factory=dict)  # name -> secret://scope/name
    auth_header: str | None = None  # api_key: the header the credential goes in
    auth_secret: str | None = None  # api_key: the name, under `secrets`, of the credential
    auth_audiences: list[str] = Field(default_factory=list)  # transaction_token
    redact_input_fields: list[str] = Field(default_factory=list)
    redact_output_fields: list[str] = Field(default_factory=list)
    http: HttpToolView | None = None

    @classmethod
    def from_item(cls, item: ItemRecord, release: ReleaseRecord | None = None) -> "ToolView":
        spec = ToolManifest.model_validate(item.manifest).spec
        implementation = spec.implementation
        package = DomainPackManifest.model_validate(release.manifest).spec.python_package if release else None
        auth = spec.connector.auth
        http = (
            HttpToolView(
                method=implementation.method,
                url_template=implementation.url_template,
                query=dict(implementation.query),
                headers=dict(implementation.headers),
                body=implementation.body,
                response_mapping=dict(implementation.response_mapping),
            )
            if implementation.type == "http"
            else None
        )
        return cls(
            tool_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            permission=spec.permission,
            risk_tier=spec.risk_tier,
            side_effect=spec.side_effect,
            implementation_type=spec.implementation.type,
            auth_mode=spec.connector.auth.mode,
            output_trust=spec.output_trust,
            input_schema=item.input_schema,
            output_schema=item.output_schema,
            contract_hash=item.contract_hash,
            entrypoint=implementation.entrypoint if implementation.type == "python" else None,
            python_package=package,
            granted_tier=release.trust_tier if release else None,
            classification=spec.data_classification,
            timeout_seconds=spec.timeout_seconds,
            idempotent=spec.idempotent,
            idempotency_supported=spec.idempotency.supported,
            idempotency_key_header=spec.idempotency.key_header,
            idempotency_key_field=spec.idempotency.key_field,
            rate_per_tenant_per_minute=spec.rate_limit.per_tenant_per_minute,
            rate_per_subject_per_hour=spec.rate_limit.per_subject_per_hour,
            allowed_hosts=list(spec.connector.egress.allowed_hosts),
            secrets=dict(spec.secrets),
            auth_header=auth.header,
            auth_secret=auth.secret,
            auth_audiences=list(auth.audiences),
            redact_input_fields=list(spec.redaction.input_fields),
            redact_output_fields=list(spec.redaction.output_fields),
            http=http,
        )


class AgentContextCall(ContractModel):
    """One entry of an agent's `context` (08 §6): a capability called before the first model step, with
    arguments that are literals or `$input.<property>` references to the agent's own input."""

    capability: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class AgentView(ContractModel):
    agent_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    title: str
    description: str
    purpose: str
    model_profile: str
    allowed_capabilities: list[str] = Field(default_factory=list)
    may_propose: list[str] = Field(default_factory=list)
    input_schema: dict[str, JsonValue] | None = None
    output_schema: dict[str, JsonValue] | None = None
    contract_hash: str
    # What the agent runtime reads (05 §8, WP-4.4), each defaulting to the manifest's own default (08 §6): the
    # prompt's path as the manifest writes it (its text is in `files`), the context calls, the three hard
    # limits, and whether the run is given the conversation's history.
    prompt: str = ""
    context: list[AgentContextCall] = Field(default_factory=list)
    max_steps: int = 8
    max_tool_calls: int = 10
    max_runtime_seconds: int = 90
    session_memory: bool = False
    # The text of the templates and prompts this item's manifest names, by the path it writes (08 §2): what
    # the request path reads instead of the pack's files. Read-only, and served from the snapshot.
    files: Mapping[str, str] = Field(default_factory=dict)

    @field_validator("files", mode="after")
    @classmethod
    def _files_read_only(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return _read_only(value)

    @classmethod
    def from_item(cls, item: ItemRecord) -> "AgentView":
        manifest = AgentManifest.model_validate(item.manifest)
        spec = manifest.spec
        return cls(
            agent_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            title=manifest.metadata.title,
            description=manifest.metadata.description,
            purpose=spec.purpose,
            model_profile=spec.model_profile,
            allowed_capabilities=list(spec.allowed_capabilities),
            may_propose=list(spec.may_propose),
            input_schema=item.input_schema,
            output_schema=item.output_schema,
            contract_hash=item.contract_hash,
            files=item.files,
            prompt=spec.prompt,
            context=[
                AgentContextCall(capability=entry.capability, arguments=dict(entry.arguments))
                for entry in spec.context
            ],
            max_steps=spec.limits.max_steps,
            max_tool_calls=spec.limits.max_tool_calls,
            max_runtime_seconds=spec.limits.max_runtime_seconds,
            session_memory=spec.memory.session_memory,
        )


class WorkflowStepView(ContractModel):
    step_id: str
    capability: str


class WorkflowView(ContractModel):
    """A `Workflow` (08 §7) as routing reads it: which capabilities its steps call, so that the approval a
    step would demand is known before the workflow is chosen (05 §4.1 step 4)."""

    workflow_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    steps: list[WorkflowStepView] = Field(default_factory=list)

    @classmethod
    def from_item(cls, item: ItemRecord) -> "WorkflowView":
        manifest = WorkflowManifest.model_validate(item.manifest)
        return cls(
            workflow_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            steps=[WorkflowStepView(step_id=s.id, capability=s.capability) for s in manifest.spec.steps],
        )


class IntentEntityView(ContractModel):
    """One entity an intent declares (08 §8.1)."""

    name: str
    type: str
    required: bool = False
    many: bool = False
    maps_to: str | None = None
    default: JsonValue = None
    prompt: dict[str, str] | None = None


class IntentPlanExample(ContractModel):
    """One plan example of a plan intent (08 §8.1) as the installer stored it: the request, the values found
    in it, and the tasks an expert expects, as JSON. The planner shows it to the model (05 §5.1); rule C10 has
    checked it against the plan validator when the pack was validated."""

    request: str
    entities: dict[str, JsonValue] = Field(default_factory=dict)
    tasks: list[dict[str, JsonValue]] = Field(default_factory=list)


def _json_of(value: Any) -> Any:
    """YAML reads `2026-12-01` as a date; an example means the text (as the plan validator reads it)."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_of(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json_of(v) for v in value]
    return value


def _plan_examples(paths: list[str], files: Mapping[str, str]) -> list[IntentPlanExample]:
    """The examples a plan intent names, read from the text the installer stored with the item (08 §2.1) -
    never from the pack's directory. One that is not stored or does not read is left out: the pack validator
    reported it (rules V3, C10) before the release could be activated."""
    examples: list[IntentPlanExample] = []
    for path in paths:
        text = files.get(path)
        if text is None:
            continue
        try:
            document = load_pack_yaml(text)
            examples.append(IntentPlanExample.model_validate(_json_of(document)))
        except (PackYamlError, yaml.YAMLError, ValueError, TypeError):
            continue
    return examples


class IntentView(ContractModel):
    """An intent as the classifier reads it (05 §3): what it is for, how users ask for it, what it is not for,
    and the entities it takes. The manifest's `metadata` and `spec` in one place. A plan intent's examples are
    what the planner reads (`plan_examples`, WP-4.3)."""

    intent_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    title: str
    description: str
    strategy: str
    capabilities: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    not_for: str | None = None
    negative_examples: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)
    exclude_patterns: list[str] = Field(default_factory=list)
    entities: list[IntentEntityView] = Field(default_factory=list)
    plan_examples: list[IntentPlanExample] = Field(default_factory=list)

    @classmethod
    def from_item(cls, item: ItemRecord) -> "IntentView":
        manifest = IntentManifest.model_validate(item.manifest)
        spec = manifest.spec
        return cls(
            intent_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            title=manifest.metadata.title,
            description=manifest.metadata.description,
            strategy=spec.strategy,
            capabilities=list(spec.capabilities),
            examples=list(spec.examples),
            not_for=spec.not_for,
            negative_examples=list(spec.negative_examples),
            patterns=list(spec.patterns),
            exclude_patterns=list(spec.exclude_patterns),
            entities=[
                IntentEntityView(
                    name=e.name,
                    type=e.type,
                    required=e.required,
                    many=e.many,
                    maps_to=e.maps_to,
                    default=e.default,
                    prompt=e.prompt,
                )
                for e in spec.entities
            ],
            plan_examples=_plan_examples(list(spec.plan_examples), item.files),
        )


class EntityTypeView(ContractModel):
    """An `EntityType` (08 §8.2) as the extractors read it. A gazetteer's or enum's values are in `values`
    — canonical value to aliases — because the installer stores a gazetteer file's content in the item (a
    request never reads a pack's files)."""

    entity_type_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    extractor: str
    values: dict[str, list[str]] = Field(default_factory=dict)
    pattern: str | None = None
    normalize: str | None = None
    mention_patterns: list[str] = Field(default_factory=list)
    label: dict[str, str] = Field(default_factory=dict)
    lookup_capability: str | None = None
    # The whole `lookup` block of a lookup type, for the resolver (02 §8.6); None for every other extractor.
    lookup: LookupEntitySpec | None = None

    @classmethod
    def from_item(cls, item: ItemRecord) -> "EntityTypeView":
        manifest = EntityTypeManifest.model_validate(item.manifest)
        spec = manifest.spec
        return cls(
            entity_type_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            extractor=spec.extractor,
            values={k: list(v) for k, v in (spec.values or {}).items()},
            pattern=spec.pattern,
            normalize=spec.normalize,
            mention_patterns=list(spec.mention_patterns),
            label=dict(spec.label),
            lookup_capability=None if spec.lookup is None else spec.lookup.capability,
            lookup=None
            if spec.lookup is None
            else LookupEntitySpec(
                entity_type_id=item.item_id,
                capability=spec.lookup.capability,
                query_argument=spec.lookup.query_argument,
                results_path=spec.lookup.results_path,
                value_field=spec.lookup.value_field,
                label_field=spec.lookup.label_field,
                max_options=spec.lookup.max_options,
                label=spec.label.get("en", ""),
            ),
        )


class EvaluatorView(ContractModel):
    """An `Evaluator` (08 §8.7) as the registry serves it: stored and listed here, run by WP-7.10."""

    evaluator_id: str
    version: str
    pack_id: str
    release_id: str
    status: str
    target_capability: str
    failure_mode: str
    profile: str
    shows: list[str] = Field(default_factory=list)
    contract_hash: str
    # The text of the templates and prompts this item's manifest names, by the path it writes (08 §2): what
    # the request path reads instead of the pack's files. Read-only, and served from the snapshot.
    files: Mapping[str, str] = Field(default_factory=dict)

    @field_validator("files", mode="after")
    @classmethod
    def _files_read_only(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return _read_only(value)

    @classmethod
    def from_item(cls, item: ItemRecord) -> "EvaluatorView":
        spec = EvaluatorManifest.model_validate(item.manifest).spec
        return cls(
            evaluator_id=item.item_id,
            version=item.version,
            pack_id=item.pack_id,
            release_id=item.release_id,
            status=item.status,
            target_capability=spec.target.capability,
            failure_mode=spec.failure_mode,
            profile=spec.profile,
            shows=list(spec.shows),
            contract_hash=item.contract_hash,
            files=item.files,
        )
