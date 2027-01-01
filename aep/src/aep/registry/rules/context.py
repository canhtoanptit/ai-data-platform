"""What every rule is given: the bundle, the facts about the deployment, and an index of the pack."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from aep.common.hosts import HostLists
from aep.common.ports import PlanExampleChecker
from aep.registry.contract_hash import Contract
from aep.registry.issues import Issue, error, warning
from aep.registry.loader import LoadedManifest, PackBundle
from aep.registry.manifests import (
    AgentSpec,
    CapabilitySpec,
    DomainPackManifest,
    EntityTypeSpec,
    EvaluationSuiteSpec,
    EvaluatorSpec,
    IntentSpec,
    KnowledgeSourceSpec,
    McpServerSpec,
    SemanticModelSpec,
    ToolSpec,
    WorkflowSpec,
)
from aep.registry.rules.schemautil import Schema

BUILTIN_ENTITY_TYPES = frozenset(
    {"platform.date_expression", "platform.number", "platform.quantity", "platform.email"}
)
TIERS = ("R0", "R1", "R2", "R3", "R4")
CLASSIFICATIONS = ("public", "internal", "confidential", "restricted")
# 02 §2: the grammar of every dotted id, and of a permission.
ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_-]*){1,4}$")
PACK_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
PERMISSION_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$")
VERSIONED_RE = re.compile(r"^(?P<id>[^@\s]+)@(?P<major>\d+)$")


def tier_rank(tier: str) -> int:
    return TIERS.index(tier)


@dataclass(frozen=True)
class ExistingItem:
    """An item already registered by some pack: enough to find collisions and breaking changes."""

    pack_id: str
    version: str
    contract: Contract | None = None


Existing = Mapping[tuple[str, str], ExistingItem]


@dataclass
class Entry[S]:
    file: str
    id: str
    version: str
    spec: S
    manifest: LoadedManifest

    @property
    def major(self) -> str:
        return self.version.split(".")[0]


@dataclass
class RuleEnv:
    platform_version: str
    granted_tier: Literal["trusted_in_process", "isolated_remote"]
    existing: Existing
    internal_hosts: HostLists
    today: date
    plan_checker: PlanExampleChecker | None = None
    info: list[str] = field(default_factory=list)
    # Work one rule does that another needs (the parsed Python of the pack, for C1, C2 and SF13).
    cache: dict[str, Any] = field(default_factory=dict)
    ix: "Index" = field(init=False)


class Index:
    """The pack's items by kind and id. A duplicate id keeps its first entry; V2 reports the rest."""

    def __init__(self, bundle: PackBundle, existing: Existing) -> None:
        self.bundle = bundle
        self.existing = existing
        self.pack: Entry[Any] | None = None
        self.caps: dict[str, Entry[CapabilitySpec]] = {}
        self.tools: dict[str, Entry[ToolSpec]] = {}
        self.agents: dict[str, Entry[AgentSpec]] = {}
        self.workflows: dict[str, Entry[WorkflowSpec]] = {}
        self.intents: dict[str, Entry[IntentSpec]] = {}
        self.entities: dict[str, Entry[EntityTypeSpec]] = {}
        self.sources: dict[str, Entry[KnowledgeSourceSpec]] = {}
        self.models: dict[str, Entry[SemanticModelSpec]] = {}
        self.suites: dict[str, Entry[EvaluationSuiteSpec]] = {}
        self.evaluators: dict[str, Entry[EvaluatorSpec]] = {}
        self.servers: dict[str, Entry[McpServerSpec]] = {}
        self.all: list[Entry[Any]] = []
        self.duplicates: list[Entry[Any]] = []
        tables: dict[str, dict[str, Any]] = {
            "Capability": self.caps,
            "Tool": self.tools,
            "Agent": self.agents,
            "Workflow": self.workflows,
            "Intent": self.intents,
            "EntityType": self.entities,
            "KnowledgeSource": self.sources,
            "SemanticModel": self.models,
            "EvaluationSuite": self.suites,
            "Evaluator": self.evaluators,
            "McpServer": self.servers,
        }
        # Items that did not parse are still *there*: a reference to one is V1's to report, not a second
        # error that says the item does not exist.
        self.broken: set[tuple[str, str]] = {
            (m.kind, m.id) for m in bundle.manifests if m.model is None and m.id
        }
        for m in bundle.manifests:
            model = m.model
            if model is None:
                continue
            entry: Entry[Any] = Entry(
                m.file,
                model.metadata.id,
                model.metadata.version,
                model.spec,
                m,
            )
            self.all.append(entry)
            if m.kind == "DomainPack":
                if self.pack is None:
                    self.pack = entry
                else:
                    self.duplicates.append(entry)
                continue
            table = tables[m.kind]
            if entry.id in table:
                self.duplicates.append(entry)
            else:
                table[entry.id] = entry
        self._deps = {d.id for d in self.pack.spec.depends_on} if self.pack else set()

    # -- the pack itself

    @property
    def pack_id(self) -> str:
        return self.pack.id if self.pack else self.bundle.dir_name

    @property
    def pack_file(self) -> str:
        return self.pack.file if self.pack else "pack.yaml"

    @property
    def pack_spec(self) -> Any | None:
        return self.pack.spec if self.pack else None

    @property
    def pack_model(self) -> DomainPackManifest | None:
        return self.pack.manifest.model if self.pack else None  # type: ignore[return-value]

    @property
    def domains(self) -> set[str]:
        # Lower-cased: an id that breaks the grammar is V2's to report, not a cascade of R2 errors.
        ids = [*self.caps, *(i for k, i in self.broken if k == "Capability")]
        return {c.split(".")[0].lower() for c in ids}

    def permission_decl(self, permission: str) -> Any | None:
        spec = self.pack_spec
        if spec is None:
            return None
        return next((p for p in spec.permissions if p.id == permission), None)

    def declared_permissions(self) -> set[str]:
        spec = self.pack_spec
        return {p.id for p in spec.permissions} if spec else set()

    # -- resolution across the pack and its declared dependencies

    def external(self, kind: str, item_id: str) -> ExistingItem | None:
        item = self.existing.get((kind, item_id))
        return item if item is not None and item.pack_id in self._deps else None

    def resolves(self, kind: str, item_id: str) -> bool:
        tables: dict[str, Mapping[str, Any]] = {
            "Capability": self.caps,
            "Tool": self.tools,
            "Agent": self.agents,
            "Workflow": self.workflows,
            "KnowledgeSource": self.sources,
            "EntityType": self.entities,
            "SemanticModel": self.models,
            "McpServer": self.servers,
        }
        if item_id in tables.get(kind, {}) or (kind, item_id) in self.broken:
            return True
        return self.external(kind, item_id) is not None

    def resolve_versioned(self, kind: str, ref: str) -> bool:
        """`id@major`: the id resolves and, for a local item, the major version matches."""
        m = VERSIONED_RE.match(ref)
        if m is None:
            return False
        tables: dict[str, dict[str, Entry[Any]]] = {
            "Tool": self.tools,
            "Agent": self.agents,
            "Workflow": self.workflows,
            "SemanticModel": self.models,
            "McpServer": self.servers,
        }
        if (kind, m["id"]) in self.broken:
            return True
        local = tables[kind].get(m["id"])
        if local is not None:
            return bool(local.major == m["major"])
        ext = self.external(kind, m["id"])
        return ext is not None and ext.version.split(".")[0] == m["major"]

    def tool_of(self, cap: Entry[CapabilitySpec]) -> Entry[ToolSpec] | None:
        ref = cap.spec.implementation.tool_ref
        if cap.spec.execution_type != "tool" or ref is None:
            return None
        m = VERSIONED_RE.match(ref)
        return self.tools.get(m["id"]) if m else None

    def semantic_model_of(self, tool: Entry[ToolSpec]) -> Entry[SemanticModelSpec] | None:
        impl = tool.spec.implementation
        if impl.type != "semantic":
            return None
        m = VERSIONED_RE.match(impl.model_ref)
        return self.models.get(m["id"]) if m else None

    # -- schemas

    def schema(self, rel: str | None) -> Schema | None:
        return self.bundle.schemas.get(rel) if rel else None

    def tool_schemas(self, tool: Entry[ToolSpec]) -> tuple[Schema | None, Schema | None]:
        impl = tool.spec.implementation
        if impl.type == "semantic":
            sem = self.bundle.semantic_schemas
            return sem.get(f"{impl.operation}-input"), sem.get(f"{impl.operation}-output")
        return self.schema(tool.spec.input_schema), self.schema(tool.spec.output_schema)

    def cap_schemas(self, cap: Entry[CapabilitySpec]) -> tuple[Schema | None, Schema | None]:
        """A capability's schemas; one over a semantic tool inherits the tool's, a retrieval's are fixed."""
        spec = cap.spec
        if spec.execution_type == "retrieval":
            return RETRIEVAL_INPUT, RETRIEVAL_OUTPUT
        own_in, own_out = self.schema(spec.input_schema), self.schema(spec.output_schema)
        tool = self.tool_of(cap)
        if tool is not None and tool.spec.implementation.type == "semantic":
            t_in, t_out = self.tool_schemas(tool)
            return own_in or t_in, own_out or t_out
        return own_in, own_out

    # -- what an agent names, wherever it is defined (08 §12: SF4, C9, K13)

    def callee(self, cid: str) -> tuple[CapabilitySpec, Schema | None] | None:
        """A capability an agent's allow-list or `context` names, with its input schema: this pack's own by
        its manifest, else a declared dependency's by the item the registry holds — the agent rules read both
        alike. None when neither holds it (R1 reports that) or the registered manifest cannot be read."""
        own = self.caps.get(cid)
        if own is not None:
            return own.spec, self.cap_schemas(own)[0]
        spec = self._registered("Capability", cid, CapabilitySpec)
        if spec is None:
            return None
        item = self.external("Capability", cid)
        schema = None if item is None or item.contract is None else item.contract.input_schema
        return spec, (RETRIEVAL_INPUT if spec.execution_type == "retrieval" else schema)

    def tool_spec(self, ref: str | None) -> ToolSpec | None:
        """The tool a capability's `toolRef` names, this pack's or a declared dependency's."""
        m = VERSIONED_RE.match(ref or "")
        if m is None:
            return None
        own = self.tools.get(m["id"])
        return own.spec if own is not None else self._registered("Tool", m["id"], ToolSpec)

    def source_spec(self, source_id: str) -> KnowledgeSourceSpec | None:
        own = self.sources.get(source_id)
        return (
            own.spec
            if own is not None
            else self._registered("KnowledgeSource", source_id, KnowledgeSourceSpec)
        )

    def _registered[T: BaseModel](self, kind: str, item_id: str, model: type[T]) -> T | None:
        item = self.external(kind, item_id)
        if item is None or item.contract is None:
            return None
        try:
            return model.model_validate(dict(item.contract.spec))
        except ValidationError:
            return None

    def routable_caps(self) -> list[Entry[CapabilitySpec]]:
        return [c for c in self.caps.values() if c.spec.routable]

    def workflow_cap_uses(self) -> dict[str, list[tuple[Entry[WorkflowSpec], int]]]:
        """Capability id -> the workflow steps that use it."""
        uses: dict[str, list[tuple[Entry[WorkflowSpec], int]]] = {}
        for wf in self.workflows.values():
            for i, step in enumerate(wf.spec.steps):
                uses.setdefault(step.capability, []).append((wf, i))
        return uses


RETRIEVAL_INPUT: Schema = {
    "type": "object",
    "additionalProperties": False,
    "required": ["question"],
    "properties": {"question": {"type": "string", "maxLength": 4000}},
}
# 02 §14.3 `RagAnswer`: a retrieval capability's output is platform-defined; rules only need it to exist.
RETRIEVAL_OUTPUT: Schema = {"type": "object", "additionalProperties": True, "properties": {}}

RuleFn = Callable[[PackBundle, RuleEnv], list[Issue]]
Rule = tuple[str, RuleFn]

__all__ = ["Entry", "ExistingItem", "Index", "Rule", "RuleEnv", "RuleFn", "error", "warning"]
