# The baseline of 04 §4.3, verbatim below this header (tests/unit/test_policy_bundle.py compares the two): the
# document is the specification of behaviour, and this file is it. `aep policies build` copies it into the
# bundle with every pack's policy file and a generated `meta.rego` (package aep.meta: revision, pack_policies).
# `aep.policies.static` renders the same rules in Python for unit tests; `test_static_and_opa_agree` keeps the
# two from drifting.
package aep.authz

import data.aep.meta
import data.aep.packs

# ---------- helpers ----------------------------------------------------------

has_permission(p) if p in input.subject.permissions

has_permission(p) if {
    some granted in input.subject.permissions
    endswith(granted, ".*")
    startswith(p, trim_suffix(granted, "*"))
}

# What is open to someone other than the owner — a trace, a workflow's status, an approval —
# is open to a person. A machine reads and cancels what it started itself and nothing of
# anyone else's, whatever it holds: `platform.audit.read` lets it export the audit trail
# (the action `audit.read`), not read through these.
person_holds(p) if {
    input.subject.type == "user"
    has_permission(p)
}

governed_actions := {"capability.invoke", "tool.execute", "knowledge.read"}

owner_read_actions  := {"request.read", "conversation.read", "workflow.read", "trace.read"}
owner_write_actions := {"conversation.delete", "workflow.cancel"}

platform_permission := {
    "registry.read": "platform.registry.read",
    "registry.submit": "platform.registry.submit",
    "registry.evaluate_live": "platform.registry.evaluate_live",
    "cli.use": "platform.cli.use",
    "registry.review": "platform.registry.review",
    "registry.activate": "platform.registry.activate",
    "tenant.admin": "platform.tenant.admin",
    "audit.read": "platform.audit.read",
    "killswitch.use": "platform.killswitch",
    "approval.decide": "platform.approvals.decide",
    "understanding.review": "platform.understanding.review",
    "knowledge.write": "platform.knowledge.ingest",
    "knowledge.review": "platform.knowledge.review",
    "guards.review": "platform.guards.review",
    "quality.review": "platform.quality.review",
    "request.inspect": "platform.requests.inspect",
    "tenants.manage": "platform.tenants.manage",
    "audit.read_platform": "platform.tenants.manage",
    "access.admin": "platform.access.admin",
    "subjects.lock": "platform.subjects.lock",
    "subjects.unlock": "platform.access.admin",
    "quality.export": "platform.quality.review",
    "evaluations.read": "platform.registry.read",
    "models.read": "platform.registry.read",
    "evaluations.approve_baseline": "platform.registry.review",
}

status_ok if input.resource.status in {"active", "deprecated"}

# Actions on what every tenant shares. Only a subject of the operator tenant may
# take them (§4.7). `subject.operator` is a fact the platform computes.
operator_actions := {"registry.read", "registry.submit", "registry.review", "registry.activate",
                     "killswitch.use", "tenants.manage", "audit.read_platform",
                     "evaluations.read", "models.read", "evaluations.approve_baseline"}

# Actions an operator may take on a resource of another tenant. A person only:
# a machine is never an operator acting on a tenant.
operator_reach := {"tenants.manage", "admin_change.decide", "admin_change.cancel",
                   "subjects.lock", "subjects.unlock", "subjects.read", "usage.read"}

operator_on_tenant if {
    input.subject.operator == true
    input.subject.type == "user"
    input.action.name in operator_reach
    has_permission("platform.tenants.manage")
}

# Everything administrative, and the part of it a machine may do (§3.8).
admin_actions := object.keys(platform_permission) |
                 {"admin_change.decide", "admin_change.cancel", "admin_change.read", "access.read",
                  "subjects.read", "usage.read", "quality.read", "reports.read", "requests.search"}

machine_admin_actions := {"registry.submit", "registry.read", "knowledge.write", "audit.read", "subjects.lock"}

# Every action this baseline has a rule for, or deliberately has none for: `model.use` is
# decided on classification and residency alone; `me.work` and `admin_change.read` are open
# to any signed-in person of the tenant, because the service returns only what the caller
# may see.
known_actions := governed_actions | owner_read_actions | owner_write_actions | admin_actions |
                 {"approval.read", "model.use", "me.work"}

action_known if input.action.name in known_actions

# ---------- the input must be whole, and the action known --------------------

# This is a policy of denials: a rule that cannot read a fact adds nothing, and nothing
# added reads as "allowed". (`not f(input.x)` is not a guard: when `input.x` is absent the
# whole body is undefined and the rule is silent.) So the baseline first refuses an input
# that is not the whole document of 02 §12.1, and an action it does not know. The platform
# builds every input from one typed model, so neither happens in a correct build: these
# rules are what keeps a wrong build, or a query made by hand, from being answered "allow".
input_keys := {
    "subject": {"type", "id", "client_id", "tenant_id", "operator", "roles", "groups", "attributes",
                "permissions"},
    "action": {"name"},
    "resource": {"type", "id", "version", "tenant_id", "owner_id", "pack_id", "domain", "permission",
                 "execution_type", "risk_tier", "side_effect", "external_communication", "approval_mode",
                 "confirmation_mode", "classification", "residency", "enabled_for_tenant", "status"},
    "context": {"request_id", "channel", "execution_mode", "environment", "time", "tenant_settings",
                "taint", "origin", "confirm_requested", "compensation", "confirmation", "acting_agent",
                "approval", "arguments_summary", "data_residency"},
}

keys_present if {
    every section, keys in input_keys {
        count(keys - object.keys(input[section])) == 0
    }
}

# The facts the rules compare, of the type they compare them as.
facts_typed if {
    input.subject.type in {"user", "service"}
    is_string(input.subject.id)
    is_string(input.subject.tenant_id)
    is_boolean(input.subject.operator)
    is_array(input.subject.permissions)
    is_string(input.action.name)
    is_string(input.resource.type)
    is_string(input.resource.id)
    is_string(input.resource.residency)
    is_string(input.context.channel)
    is_string(input.context.time)
    is_string(input.context.data_residency)
    is_boolean(input.context.tenant_settings.r2_requires_approval)
    is_boolean(input.context.tenant_settings.r3_dual_control)
    is_boolean(input.context.taint.untrusted_content)
    is_boolean(input.context.confirm_requested)
    is_boolean(input.context.compensation)
    input.context.origin in {"text", "invoke", "proposal", "service"}
    input.context.confirmation in {"none", "given", "inherited"}
    agent_shaped
    approval_shaped
}

# The acting agent and the approval are null or whole: a rule that reads a list of allowed
# capabilities or of approvers must find a list.
agent_shaped if input.context.acting_agent == null

agent_shaped if {
    is_string(input.context.acting_agent.id)
    is_array(input.context.acting_agent.allowed_capabilities)
}

approval_shaped if input.context.approval == null

approval_shaped if {
    a := input.context.approval
    is_string(a.status)
    is_string(a.payload_hash)
    is_string(a.expected_payload_hash)
    is_string(a.requested_by)
    is_string(a.expires_at)
    is_array(a.approver_ids)
    every id in a.approver_ids {
        is_string(id)
        id != ""
    }
}

# What a governed action is decided on — the facts of the capability, tool or source —
# is never null: a null tier would escape `risk.r4_restricted`, a null side effect every
# rule about side effects.
governed_facts_typed if {
    is_string(input.resource.permission)
    is_string(input.resource.execution_type)
    is_string(input.resource.status)
    is_string(input.resource.classification)
    is_boolean(input.resource.side_effect)
    is_boolean(input.resource.external_communication)
    is_boolean(input.resource.enabled_for_tenant)
    input.resource.risk_tier in {"R0", "R1", "R2", "R3", "R4"}
}

input_whole if {
    keys_present
    facts_typed
    not action_governed
}

input_whole if {
    keys_present
    facts_typed
    governed_facts_typed
}

action_governed if input.action.name in governed_actions

# ---------- deny rules: each adds one reason code -----------------------------

deny contains "input.invalid" if not input_whole

# A resource with no tenant is a definition every tenant shares — a capability, a tool, a
# knowledge source being read, a model profile, a release, the platform's own records.
# Everything else belongs to a tenant, and a question about it that names none is refused:
# `tenant.mismatch` below could not see it.
shared_actions := governed_actions | operator_actions | {"model.use"}

action_shared if input.action.name in shared_actions

deny contains "input.invalid" if {
    input.resource.tenant_id == null
    not action_shared
}

deny contains "action.unknown" if not action_known

# Tenant isolation. A resource with a null tenant is a global definition.
deny contains "tenant.mismatch" if {
    input.resource.tenant_id != null
    input.resource.tenant_id != input.subject.tenant_id
    not operator_on_tenant
}

deny contains "scope.operator_only" if {
    input.action.name in operator_actions
    input.subject.operator != true
}

deny contains "service.not_permitted" if {
    input.subject.type == "service"
    input.action.name in admin_actions
    not input.action.name in machine_admin_actions
}

# The permission the resource itself asks for — a capability's, a tool's, a source's, or
# the one a held change needed. A named rule, so that its negation holds whatever is there.
resource_permission_held if has_permission(input.resource.permission)

deny contains "permission.missing" if {
    input.action.name in governed_actions
    not resource_permission_held
}

deny contains "permission.missing" if {
    required := platform_permission[input.action.name]
    not has_permission(required)
    not operator_on_tenant
}

# Confirming a held administrative change (§4.7) needs the permission the change
# itself needed — carried on the resource — and a different person.
deny contains "permission.missing" if {
    input.action.name == "admin_change.decide"
    not resource_permission_held
    not operator_on_tenant
}

deny contains "change.self" if {
    input.action.name == "admin_change.decide"
    input.resource.owner_id == input.subject.id
}

# Withdrawing a held change is its requester's, and nobody else's.
deny contains "change.not_requester" if {
    input.action.name == "admin_change.cancel"
    input.resource.owner_id != input.subject.id
}

# Nobody locks or unlocks themselves, and whoever set a lock does not lift it.
# For an unlock, the resource's owner_id is the subject that set the lock.
deny contains "lock.self" if {
    input.action.name in {"subjects.lock", "subjects.unlock"}
    input.resource.id == input.subject.id
}

deny contains "lock.self" if {
    input.action.name == "subjects.unlock"
    input.resource.owner_id == input.subject.id
}

# The access report, its explanation and its review are open to those who grant and
# those who audit — of the tenant itself: an operator does not attest a tenant's access.
deny contains "permission.missing" if {
    input.action.name == "access.read"
    not has_permission("platform.access.admin")
    not has_permission("platform.audit.read")
}

# The list of subjects: the same two, and an operator, who must be able to find
# the subject to lock. Usage: those who administer, those who audit, an operator.
deny contains "permission.missing" if {
    input.action.name == "subjects.read"
    not has_permission("platform.access.admin")
    not has_permission("platform.audit.read")
    not operator_on_tenant
}

deny contains "permission.missing" if {
    input.action.name == "usage.read"
    not has_permission("platform.tenant.admin")
    not has_permission("platform.audit.read")
    not has_permission("platform.insights.read")
    not operator_on_tenant
}

# The quality summary holds counts and no content: open to those who review answers,
# those who audit and a use case's owner (`platform.insights.read`) — of the tenant itself.
deny contains "permission.missing" if {
    input.action.name == "quality.read"
    not has_permission("platform.quality.review")
    not has_permission("platform.audit.read")
    not has_permission("platform.insights.read")
}

# The approvals, cost and guards reports hold counts, rates and identifiers, never text: the owner and the
# auditor. The approvals report's per-approver section (`by_approver`) is returned only to a holder of
# `platform.audit.read`, by the service. The quality-evidence report is not here: it is `audit.read`.
deny contains "permission.missing" if {
    input.action.name == "reports.read"
    not has_permission("platform.insights.read")
    not has_permission("platform.audit.read")
}

# Finding a request is not reading it: those who may inspect a record, and auditors.
deny contains "permission.missing" if {
    input.action.name == "requests.search"
    not has_permission("platform.requests.inspect")
    not has_permission("platform.audit.read")
}

# Whoever submitted a release does not approve a baseline for one of its runs.
# The resource's owner_id is that submitter; it is null for a run with no release.
deny contains "baseline.self_approval" if {
    input.action.name == "evaluations.approve_baseline"
    input.resource.owner_id != null
    input.resource.owner_id == input.subject.id
}

# `me.work` has no rule: what waits for the caller is counted by the service functions
# that serve each list, each under its own permission. An authenticated subject is enough.
# `quality.export`, `evaluations.read`, `models.read` and `evaluations.approve_baseline`
# are in `platform_permission` above.

# The transition `security_review -> approved` is refused, `baseline.self_approval`, for a reviewer who
# approved through the interface a baseline the release must name (08 §9). That check is made by the
# registry service with the lifecycle checks of 08 §9, not here: policy holds no list of baselines.

deny contains "capability.disabled" if {
    input.action.name in governed_actions
    input.resource.enabled_for_tenant == false
}

deny contains "capability.not_active" if {
    input.action.name in governed_actions
    not status_ok
}

# An agent may only call what its manifest lists...
agent_allowed if input.resource.id in input.context.acting_agent.allowed_capabilities

deny contains "agent.not_allowlisted" if {
    input.context.acting_agent != null
    input.action.name == "capability.invoke"
    not agent_allowed
}

# ...and may never cause a side effect. Agents read and propose; workflows write.
deny contains "agent.side_effect_forbidden" if {
    input.context.acting_agent != null
    input.resource.side_effect == true
}

# ...and may call a tool or a retrieval, never another agent and never a workflow:
# the deepest chain is request -> plan task -> agent -> capability.
deny contains "agent.callee_forbidden" if {
    input.context.acting_agent != null
    input.action.name == "capability.invoke"
    input.resource.execution_type in {"agent", "workflow"}
}

# ...and, once it has read untrusted content, may send nothing outside the
# enterprise: there is nobody inside an agent run to approve it. `external_communication`
# is the capability's declaration or what the platform computed from the tool's
# egress list (02 §20.8).
deny contains "agent.external_after_untrusted" if {
    input.context.acting_agent != null
    input.context.taint.untrusted_content == true
    input.resource.external_communication == true
}

deny contains "risk.r4_restricted" if input.resource.risk_tier == "R4"

deny contains "classification.exceeds_clearance" if {
    input.resource.classification == "restricted"
    not has_permission("data.clearance.restricted")
}

deny contains "residency.violation" if {
    input.context.data_residency != "any"
    input.resource.residency != "any"
    input.resource.residency != input.context.data_residency
}

# What a person asked and what they were answered is theirs to read, and through these
# actions nobody else's: another person's request is read as the inspector's record
# (`request.inspect`, 02 §5.11), which takes its own permission and leaves an audit event.
deny contains "owner.mismatch" if {
    input.action.name in {"request.read", "conversation.read"}
    input.resource.owner_id != input.subject.id
}

# A request's trace and a workflow's status hold states, names and timings, never content:
# open to the owner and to an auditor, and the workflow to the administrator who may cancel it.
deny contains "owner.mismatch" if {
    input.action.name == "trace.read"
    input.resource.owner_id != input.subject.id
    not person_holds("platform.audit.read")
}

deny contains "owner.mismatch" if {
    input.action.name == "workflow.read"
    input.resource.owner_id != input.subject.id
    not person_holds("platform.audit.read")
    not person_holds("platform.tenant.admin")
}

# A conversation is deleted by the person it belongs to and by nobody else: a tenant's
# data leaves by retention, by a subject's erasure or by the tenant's purge (03 §13), never
# one conversation at a time at a third person's hand. A workflow may also be cancelled by
# the tenant's administrator — a run must be stoppable when its requester is not there.
deny contains "owner.mismatch" if {
    input.action.name == "conversation.delete"
    input.resource.owner_id != input.subject.id
}

deny contains "owner.mismatch" if {
    input.action.name == "workflow.cancel"
    input.resource.owner_id != input.subject.id
    not person_holds("platform.tenant.admin")
}

# An approval is read by its requester, by those who may decide approvals, and by
# auditors. Which approvals a decider sees is the approval service's rule — the
# record's own route (02 §13.3 rule 1) — and it answers "not found" for the rest.
deny contains "owner.mismatch" if {
    input.action.name == "approval.read"
    input.resource.owner_id != input.subject.id
    not person_holds("platform.approvals.decide")
    not person_holds("platform.audit.read")
}

deny contains "approval.self" if {
    input.action.name == "approval.decide"
    input.resource.owner_id == input.subject.id
}

deny contains "approval.invalid" if {
    input.context.approval != null
    not approval_valid
}

# Pack rules can only add denials, and only to a decision about something the pack itself
# ships: the rules read are those of the resource's own pack, and no other's. A rule in one
# pack never reaches another pack's capability, an administrative action or a record, and a
# rule that cannot be evaluated stops that pack's capabilities and nothing else.
deny contains reason if {
    some rule in packs[input.resource.pack_id].deny
    reason := sprintf("pack.%s.%s", [input.resource.pack_id, rule])
}

# ---------- approval obligation -------------------------------------------------

approval_by_risk if input.resource.risk_tier == "R3"

approval_by_risk if {
    input.resource.risk_tier == "R2"
    input.context.tenant_settings.r2_requires_approval == true
}

approval_by_risk if input.resource.approval_mode == "always"

approval_by_risk if packs[input.resource.pack_id].require_approval == true

# A run that has read untrusted content may not change state or talk to the
# outside world without a human looking first.
approval_by_taint if {
    input.context.taint.untrusted_content == true
    input.resource.side_effect == true
}

approval_by_taint if {
    input.context.taint.untrusted_content == true
    input.resource.external_communication == true
}

approval_needed if approval_by_risk

approval_needed if approval_by_taint

# The record keeps why it was asked for: an approval the action needs anyway, or one
# needed only because of what the run had read. The guards report counts the second.
approval_rule := "taint.requires_approval" if {
    approval_by_taint
    not approval_by_risk
} else := "risk.approval_required"

min_approvals := 2 if {
    input.resource.risk_tier == "R3"
    input.context.tenant_settings.r3_dual_control == true
} else := 1

requester_is_approver if input.context.approval.requested_by in input.context.approval.approver_ids

approval_valid if {
    a := input.context.approval
    a.status == "approved"
    a.payload_hash == a.expected_payload_hash
    a.requested_by == input.subject.id
    not requester_is_approver
    count({id | some id in a.approver_ids}) >= min_approvals
    time.parse_rfc3339_ns(a.expires_at) > time.parse_rfc3339_ns(input.context.time)
}

# A workflow capability is only a container: approval is demanded at the step
# that performs the side effect, where the concrete payload exists.
# An undo is authorised by the action it reverses (§6.2): it carries no obligation.
approval_required if {
    input.action.name in governed_actions
    input.resource.execution_type != "workflow"
    input.context.compensation != true
    approval_needed
    not approval_valid
}

default approval_required := false

# ---------- confirmation obligation ---------------------------------------------

# The requester sees the resolved action before the first side effect of a run,
# unless they entered its values themselves in a form (origin "invoke").
confirmation_needed if input.resource.confirmation_mode == "always"

confirmation_needed if {
    input.resource.confirmation_mode == "auto"
    input.context.origin == "text"
}

# Values a model chose are always shown to the person who presses the button,
# whatever the capability says about confirmation.
confirmation_needed if input.context.origin == "proposal"

confirmation_needed if {
    input.resource.confirmation_mode != "never"
    input.context.confirm_requested == true
}

confirmation_required if {
    input.action.name in governed_actions
    input.resource.execution_type != "workflow"
    input.resource.side_effect == true
    input.subject.type == "user"
    input.context.compensation != true
    input.context.confirmation == "none"
    confirmation_needed
}

default confirmation_required := false

# ---------- decision ------------------------------------------------------------

allow if count(deny) == 0

default allow := false

reasons := ["ok"] if count(deny) == 0

reasons := sort([r | some r in deny]) if count(deny) > 0

decision := {
    "allow": allow,
    "reasons": reasons,
    "obligations": {
        "require_approval": {
            "required": approval_required,
            "approver_principals": ["role:approver"],
            "min_approvals": min_approvals,
            "expires_in_seconds": 86400,
            "rule": approval_rule,
        },
        "require_confirmation": {
            "required": confirmation_required,
            "rule": "confirmation.required",
        },
        "redact_fields": [],
        "max_rows": null,
        "log_level": "metadata_only",
    },
    "policy_revision": meta.revision,
}
