"""Reference rules R1-R4 (08 §12): what a manifest names exists, and who may hold what."""

from collections.abc import Iterator
from dataclasses import dataclass

from aep.registry.issues import Issue, error
from aep.registry.loader import PackBundle
from aep.registry.rules.context import BUILTIN_ENTITY_TYPES, Rule, RuleEnv


@dataclass(frozen=True)
class Ref:
    file: str
    path: str
    kind: str  # the kind of item named
    value: str
    versioned: bool = False  # `id@major`


def named_refs(env: RuleEnv) -> Iterator[Ref]:
    """Every item a manifest names, with where it names it."""
    ix = env.ix
    for c in ix.caps.values():
        i = c.spec.implementation
        if i.tool_ref:
            yield Ref(c.file, "/spec/implementation/toolRef", "Tool", i.tool_ref, True)
        if i.agent_ref:
            yield Ref(c.file, "/spec/implementation/agentRef", "Agent", i.agent_ref, True)
        if i.workflow_ref:
            yield Ref(c.file, "/spec/implementation/workflowRef", "Workflow", i.workflow_ref, True)
        for n, src in enumerate(i.knowledge_sources or []):
            yield Ref(c.file, f"/spec/implementation/knowledgeSources/{n}", "KnowledgeSource", src)
        if c.spec.reconcile:
            yield Ref(c.file, "/spec/reconcile/capability", "Capability", c.spec.reconcile.capability)
        for n, u in enumerate(c.spec.risk.undoes):
            yield Ref(c.file, f"/spec/risk/undoes/{n}", "Capability", u)
    for t in ix.tools.values():
        impl = t.spec.implementation
        if impl.type == "semantic":
            yield Ref(t.file, "/spec/implementation/modelRef", "SemanticModel", impl.model_ref, True)
        elif impl.type == "mcp":
            yield Ref(t.file, "/spec/implementation/serverRef", "McpServer", impl.server_ref, True)
    for a in ix.agents.values():
        for n, cap in enumerate(a.spec.allowed_capabilities):
            yield Ref(a.file, f"/spec/allowedCapabilities/{n}", "Capability", cap)
        for n, call in enumerate(a.spec.context):
            yield Ref(a.file, f"/spec/context/{n}/capability", "Capability", call.capability)
        for n, cap in enumerate(a.spec.may_propose):
            yield Ref(a.file, f"/spec/mayPropose/{n}", "Capability", cap)
    for w in ix.workflows.values():
        for n, step in enumerate(w.spec.steps):
            yield Ref(w.file, f"/spec/steps/{n}/capability", "Capability", step.capability)
            if step.compensation:
                yield Ref(
                    w.file,
                    f"/spec/steps/{n}/compensation/capability",
                    "Capability",
                    step.compensation.capability,
                )
    for it in ix.intents.values():
        for n, cap in enumerate(it.spec.capabilities):
            yield Ref(it.file, f"/spec/capabilities/{n}", "Capability", cap)
        for n, ent in enumerate(it.spec.entities):
            if ent.type not in BUILTIN_ENTITY_TYPES:
                yield Ref(it.file, f"/spec/entities/{n}/type", "EntityType", ent.type)
    for et in ix.entities.values():
        if et.spec.lookup:
            yield Ref(et.file, "/spec/lookup/capability", "Capability", et.spec.lookup.capability)
    for s in ix.suites.values():
        if s.spec.target and s.spec.target.capability:
            yield Ref(s.file, "/spec/target/capability", "Capability", s.spec.target.capability)
        if s.spec.target and s.spec.target.semantic_model:
            yield Ref(s.file, "/spec/target/semanticModel", "SemanticModel", s.spec.target.semantic_model)
    for ev in ix.evaluators.values():
        yield Ref(ev.file, "/spec/target/capability", "Capability", ev.spec.target.capability)


def rule_R1(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every `toolRef`, `agentRef`, `workflowRef`, knowledge source, entity type and capability named
    anywhere resolves, in this pack or in a declared dependency."""
    ix, out = env.ix, []
    for ref in named_refs(env):
        if ref.versioned:
            if not ix.resolve_versioned(ref.kind, ref.value):
                out.append(
                    error(
                        "R1",
                        ref.file,
                        ref.path,
                        f"{ref.value!r} is not a {ref.kind} of this pack or its dependencies, as id@major",
                    )
                )
        elif not ix.resolves(ref.kind, ref.value):
            out.append(error("R1", ref.file, ref.path, f"{ref.kind} {ref.value!r} does not resolve"))
    return out


def used_permissions(env: RuleEnv) -> Iterator[tuple[str, str, str]]:
    """(file, path, permission) for every permission a manifest of the pack uses."""
    ix = env.ix
    for c in ix.caps.values():
        yield c.file, "/spec/authorization/permission", c.spec.authorization.permission
    for t in ix.tools.values():
        yield t.file, "/spec/permission", t.spec.permission
        groups = t.spec.connector.auth.groups
        for n, g in enumerate(groups.from_ if groups else []):
            yield t.file, f"/spec/connector/auth/groups/from/{n}/permission", g.permission
    for s in ix.sources.values():
        yield s.file, "/spec/permission", s.spec.permission


def rule_R2(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every permission used is declared in `pack.yaml` and begins with one of the pack's own domains."""
    ix, out = env.ix, list[Issue]()
    if ix.pack is None:
        return out  # no usable pack.yaml: V1 has said so, and nothing can be declared
    declared, domains = ix.declared_permissions(), ix.domains
    for file, path, perm in used_permissions(env):
        if perm not in declared:
            out.append(error("R2", file, path, f"permission {perm!r} is not declared in pack.yaml"))
        elif perm.split(".")[0].lower() not in domains:
            out.append(
                error("R2", file, path, f"permission {perm!r} does not begin with one of {sorted(domains)}")
            )
    for n, p in enumerate(ix.pack_spec.permissions if ix.pack_spec else []):
        if p.id.split(".")[0].lower() not in domains:
            out.append(
                error(
                    "R2",
                    ix.pack_file,
                    f"/spec/permissions/{n}/id",
                    f"{p.id!r} must begin with one of the pack's domains {sorted(domains)}",
                )
            )
    return out


def sensitive_permissions(env: RuleEnv) -> set[str]:
    """Declared `sensitive: true`, or gating a tier R3 or `restricted` capability of the pack (08 §3)."""
    ix = env.ix
    out = {p.id for p in (ix.pack_spec.permissions if ix.pack_spec else []) if p.sensitive}
    for c in ix.caps.values():
        if c.spec.risk.tier == "R3" or c.spec.data.classification == "restricted":
            out.add(c.spec.authorization.permission)
    return out


def rule_R3(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A role binding names only permissions this pack declares, only `role:` or `group:` principals, and
    never gives `role:employee` a sensitive permission."""
    ix = env.ix
    out = [i for i in bundle.load_issues if i.rule == "R3"]
    if ix.pack_spec is None:
        return out
    declared, sensitive = ix.declared_permissions(), sensitive_permissions(env)
    for n, binding in enumerate(ix.pack_spec.role_bindings):
        for perm in binding.permissions:
            path = f"/spec/roleBindings/{n}"
            if perm not in declared:
                out.append(
                    error(
                        "R3", ix.pack_file, path, f"binding grants {perm!r}, which this pack does not declare"
                    )
                )
            elif perm in sensitive and binding.principal == "role:employee":
                out.append(
                    error(
                        "R3",
                        ix.pack_file,
                        path,
                        f"sensitive permission {perm!r} may not be bound to role:employee",
                    )
                )
    return out


def rule_R4(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """No id collides with an active item owned by another pack."""
    ix, out = env.ix, []
    for entry in ix.all:
        old = env.existing.get((entry.manifest.kind, entry.id))
        if old is not None and old.pack_id != ix.pack_id:
            out.append(
                error(
                    "R4",
                    entry.file,
                    "/metadata/id",
                    f"{entry.manifest.kind} {entry.id!r} is already owned by pack {old.pack_id!r}",
                )
            )
    return out


RULES: list[Rule] = [("R1", rule_R1), ("R2", rule_R2), ("R3", rule_R3), ("R4", rule_R4)]
