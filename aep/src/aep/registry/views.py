"""The read models other modules use (WP-1.3): what a capability, tool, agent, intent or evaluator *is* once
registered, without the manifest's every field.

Each is built from a stored `ItemRecord` by parsing its manifest with the same model the validator used, so a
view and a validation never disagree about a field. Views are immutable; the snapshot hands them out.
"""

from pydantic import Field

from aep.common.types import ContractModel, JsonValue
from aep.registry.manifests import (
    AgentManifest,
    CapabilityManifest,
    DomainPackManifest,
    EvaluatorManifest,
    IntentManifest,
    ToolManifest,
)
from aep.registry.repository import ItemRecord, ReleaseRecord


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
    tags: list[str] = Field(default_factory=list)
    tool_ref: str | None = None
    agent_ref: str | None = None
    workflow_ref: str | None = None
    input_schema: dict[str, JsonValue] | None = None
    output_schema: dict[str, JsonValue] | None = None
    contract_hash: str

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
            tags=list(manifest.metadata.tags),
            tool_ref=spec.implementation.tool_ref,
            agent_ref=spec.implementation.agent_ref,
            workflow_ref=spec.implementation.workflow_ref,
            input_schema=item.input_schema,
            output_schema=item.output_schema,
            contract_hash=item.contract_hash,
        )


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

    @classmethod
    def from_item(cls, item: ItemRecord, release: ReleaseRecord | None = None) -> "ToolView":
        spec = ToolManifest.model_validate(item.manifest).spec
        implementation = spec.implementation
        package = DomainPackManifest.model_validate(release.manifest).spec.python_package if release else None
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
        )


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
        )


class IntentView(ContractModel):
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
        )
