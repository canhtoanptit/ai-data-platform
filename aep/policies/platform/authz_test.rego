# Tests of the baseline (04 §4.3): one per rule and per reason code. Every input is complete — each key of
# 02 §12.1 present — because the rules are deny-only: a missing key could hide a denial. Pack policies are
# replaced by `with data.aep.packs as …` in every test, so the result is the baseline's alone whatever packs
# the bundle being tested holds.
package aep.authz_test

import data.aep.authz

# ---------- inputs ------------------------------------------------------------------------------------------

neutral_resource := {
	"type": "tenant", "id": "*", "version": null, "tenant_id": null, "owner_id": null, "pack_id": null,
	"domain": null, "permission": null, "execution_type": null, "risk_tier": null, "side_effect": null,
	"external_communication": null, "approval_mode": "policy", "confirmation_mode": "auto",
	"classification": null, "residency": "any", "enabled_for_tenant": null, "status": null,
}

weather := object.union(neutral_resource, {
	"type": "capability", "id": "weather.current.read", "version": "1.0.0", "pack_id": "sample_pack",
	"domain": "sample", "permission": "weather.read", "execution_type": "tool", "risk_tier": "R1",
	"side_effect": false, "external_communication": false, "classification": "internal",
	"enabled_for_tenant": true, "status": "active",
})

purchase_order := object.union(weather, {
	"id": "procurement.purchase_order.create", "pack_id": "procurement_pack", "domain": "procurement",
	"permission": "procurement.po.create", "risk_tier": "R2", "side_effect": true,
})

base_context := {
	"request_id": "req_01", "channel": "portal", "execution_mode": null, "environment": "test",
	"time": "2027-01-01T00:00:00Z",
	"tenant_settings": {"r2_requires_approval": false, "r3_dual_control": false},
	"taint": {"untrusted_content": false}, "origin": "invoke", "confirm_requested": false,
	"compensation": false, "confirmation": "none", "acting_agent": null, "approval": null,
	"arguments_summary": null, "data_residency": "any",
}

person(id, tenant, operator, permissions) := {
	"type": "user", "id": id, "client_id": null, "tenant_id": tenant, "operator": operator,
	"roles": [], "groups": [], "attributes": {}, "permissions": permissions,
}

machine(id, tenant, operator, permissions) := object.union(person(id, tenant, operator, permissions), {
	"type": "service", "client_id": "release-pipeline",
})

alice := person("u-alice", "acme", true, ["weather.read", "procurement.po.create"])

# A person of the operator tenant holding the operator permission; nothing else.
operator := person("u-carol", "acme", true, ["platform.tenants.manage"])

everything := ["platform.*", "data.*", "weather.*", "procurement.*", "collections.*"]

doc(subject, action, resource, context) := {
	"subject": subject,
	"actor_chain": [{"type": subject.type, "id": subject.id}],
	"action": {"name": action},
	"resource": object.union(neutral_resource, resource),
	"context": object.union(base_context, context),
}

of_tenant(type, id, tenant, owner) := object.union(neutral_resource, {
	"type": type, "id": id, "tenant_id": tenant, "owner_id": owner,
})

release := object.union(neutral_resource, {"type": "release", "id": "*"})

agent(allowed) := {"id": "sample.briefing_agent", "version": "1.0.0", "allowed_capabilities": allowed}

approval(patch) := object.union({
	"approval_id": "apr_01", "status": "approved", "payload_hash": "h1", "expected_payload_hash": "h1",
	"approver_ids": ["u-boss"], "requested_by": "u-alice", "expires_at": "2027-01-02T00:00:00Z",
}, patch)

# ---------- evaluation ----------------------------------------------------------------------------------------

deny_of(d) := r if {
	r := authz.deny with input as d with data.aep.packs as {}
}

allowed(d) if {
	authz.allow with input as d with data.aep.packs as {}
}

reasons_of(d) := r if {
	r := authz.reasons with input as d with data.aep.packs as {}
}

decision_of(d) := r if {
	r := authz.decision with input as d with data.aep.packs as {} with data.aep.meta.revision as "test-revision"
}

approval_of(d) := r if {
	r := decision_of(d).obligations.require_approval
}

confirmation_required(d) := r if {
	r := decision_of(d).obligations.require_confirmation.required
}

denied_with(d, reason) if reason in deny_of(d)

deny_of_with_packs(d, packs) := r if {
	r := authz.deny with input as d with data.aep.packs as packs
}

# ---------- the input must be whole, and the action known -------------------------------------------------------

test_empty_input_is_denied if {
	d := authz.decision with input as {} with data.aep.packs as {} with data.aep.meta.revision as "test-revision"
	d.allow == false
	d.reasons == ["action.unknown", "input.invalid"]
}

test_a_whole_input_is_whole if {
	d := doc(alice, "capability.invoke", weather, {})
	authz.input_whole with input as d
	not denied_with(d, "input.invalid")
}

test_each_missing_section_is_invalid if {
	every action in ["capability.invoke", "tenant.admin"] {
		d := doc(person("u-1", "acme", true, everything), action, weather, {})
		every section in ["subject", "action", "resource", "context"] {
			denied_with(object.remove(d, [section]), "input.invalid")
		}
	}
}

test_each_missing_key_is_invalid if {
	# `object.union` merges deep, so the section is taken out first and put back without the key.
	d := doc(alice, "capability.invoke", weather, {})
	every section in ["subject", "action", "resource", "context"] {
		every key, _ in d[section] {
			broken := object.union(object.remove(d, [section]), {section: object.remove(d[section], [key])})
			not key in object.keys(broken[section])
			denied_with(broken, "input.invalid")
		}
	}
}

test_mistyped_facts_are_invalid if {
	d := doc(alice, "capability.invoke", weather, {})
	every subject_patch in [{"operator": "false"}, {"type": "agent"}, {"permissions": "weather.read"}, {"id": 7}, {"tenant_id": null}] {
		denied_with(object.union(d, {"subject": object.union(alice, subject_patch)}), "input.invalid")
	}
	denied_with(object.union(d, {"action": {"name": 7}}), "input.invalid")
	every resource_patch in [{"type": null}, {"id": 5}, {"residency": null}] {
		denied_with(object.union(d, {"resource": object.union(weather, resource_patch)}), "input.invalid")
	}
	every context_patch in [
		{"taint": {"untrusted_content": "no"}}, {"origin": "magic"}, {"confirmation": "yes"},
		{"channel": null}, {"time": 5}, {"data_residency": null}, {"confirm_requested": "false"},
		{"compensation": 0}, {"tenant_settings": {"r2_requires_approval": "yes", "r3_dual_control": false}},
		{"tenant_settings": {"r2_requires_approval": false, "r3_dual_control": null}},
	] {
		denied_with(doc(alice, "capability.invoke", weather, context_patch), "input.invalid")
	}
}

test_governed_action_needs_the_capabilitys_facts if {
	every key in ["permission", "execution_type", "status", "classification", "side_effect",
		"external_communication", "enabled_for_tenant", "risk_tier"] {
		every action in ["capability.invoke", "tool.execute", "knowledge.read"] {
			denied_with(doc(alice, action, object.union(weather, {key: null}), {}), "input.invalid")
		}
	}
	denied_with(doc(alice, "capability.invoke", object.union(weather, {"risk_tier": "R5"}), {}), "input.invalid")
	denied_with(doc(alice, "tool.execute", object.union(weather, {"risk_tier": "r1"}), {}), "input.invalid")
	denied_with(doc(alice, "knowledge.read", object.union(weather, {"side_effect": "false"}), {}), "input.invalid")
}

test_other_actions_do_not_need_the_capabilitys_facts if {
	admin := person("u-1", "acme", true, ["platform.tenant.admin"])
	allowed(doc(admin, "tenant.admin", of_tenant("tenant", "acme", "acme", null), {}))
	allowed(doc(alice, "request.read", of_tenant("request", "req_1", "acme", "u-alice"), {}))
	allowed(doc(operator, "tenants.manage", of_tenant("tenant", "globex", "globex", null), {}))
}

test_unknown_action_is_denied if {
	d := doc(person("u-1", "acme", true, everything), "tenent.admin", of_tenant("tenant", "acme", "acme", null), {})
	deny_of(d) == {"action.unknown"}
	not allowed(d)
	not denied_with(doc(person("u-1", "acme", true, everything), "tenant.admin", of_tenant("tenant", "acme", "acme", null), {}), "action.unknown")
}

test_every_known_action_is_known if {
	every a in authz.known_actions {
		not denied_with(doc(person("u-1", "acme", true, everything), a, weather, {}), "action.unknown")
	}
}

test_admin_change_read_is_open_to_a_person_and_refused_to_a_machine if {
	acme := of_tenant("tenant", "acme", "acme", null)
	allowed(doc(person("u-1", "acme", false, []), "admin_change.read", acme, {}))
	deny_of(doc(machine("svc-1", "acme", true, everything), "admin_change.read", acme, {})) == {"service.not_permitted"}
}

# ---------- permission and wildcard ----------------------------------------------------------------------------

test_allow_with_permission if {
	d := doc(alice, "capability.invoke", weather, {})
	allowed(d)
	reasons_of(d) == ["ok"]
	decision_of(d).allow == true
	decision_of(d).policy_revision == "test-revision"
}

test_wildcard_permission if {
	allowed(doc(person("u-1", "acme", true, ["weather.*"]), "capability.invoke", weather, {}))
	denied_with(doc(person("u-1", "acme", true, ["collections.*"]), "capability.invoke", weather, {}), "permission.missing")

	# Only a trailing ".*" is a wildcard.
	denied_with(doc(person("u-1", "acme", true, ["weath*"]), "capability.invoke", weather, {}), "permission.missing")
}

test_deny_permission_missing if {
	d := doc(person("u-1", "acme", true, []), "capability.invoke", weather, {})
	deny_of(d) == {"permission.missing"}
	not allowed(d)
}

test_deny_platform_permission_missing if {
	d := doc(person("u-1", "acme", true, ["platform.registry.submit"]), "registry.read", release, {})
	deny_of(d) == {"permission.missing"}
	allowed(doc(person("u-1", "acme", true, ["platform.registry.read"]), "registry.read", release, {}))
}

# ---------- tenants and the operator ---------------------------------------------------------------------------

test_deny_tenant_mismatch if {
	d := doc(alice, "request.read", of_tenant("request", "req_02", "globex", "u-alice"), {})
	deny_of(d) == {"tenant.mismatch"}

	# A null tenant is a global definition.
	allowed(doc(alice, "capability.invoke", weather, {}))
}

test_operator_reaches_other_tenant_for_tenants_manage_only if {
	globex := of_tenant("tenant", "globex", "globex", null)
	allowed(doc(operator, "tenants.manage", globex, {}))
	richer := person("u-carol", "acme", true, ["platform.tenants.manage", "platform.tenant.admin", "platform.access.admin"])
	deny_of(doc(richer, "tenant.admin", globex, {})) == {"tenant.mismatch"}
	deny_of(doc(richer, "access.admin", globex, {})) == {"tenant.mismatch"}
}

test_non_operator_never_reaches_other_tenant if {
	# Holding the permission by name is not being an operator: the tenant decides that.
	grace := person("u-grace", "globex", false, ["platform.tenants.manage", "platform.access.admin"])
	acme := of_tenant("tenant", "acme", "acme", null)
	denied_with(doc(grace, "tenants.manage", acme, {}), "tenant.mismatch")
	denied_with(doc(grace, "subjects.read", acme, {}), "tenant.mismatch")
	denied_with(doc(grace, "admin_change.decide", of_tenant("admin_change", "chg_1", "acme", "u-x"), {}), "tenant.mismatch")
}

test_deny_operator_action_outside_operator_tenant if {
	grace := person("u-grace", "globex", false, ["platform.registry.submit"])
	deny_of(doc(grace, "registry.submit", release, {})) == {"scope.operator_only"}
}

test_operator_action_allowed_in_operator_tenant if {
	allowed(doc(person("u-1", "acme", true, ["platform.registry.submit"]), "registry.submit", release, {}))
	allowed(doc(operator, "tenants.manage", of_tenant("tenant", "tenant", null, null), {}))
}

test_platform_audit_events_are_an_operator_action if {
	platform_events := of_tenant("audit_events", "*", null, null)
	allowed(doc(operator, "audit.read_platform", platform_events, {}))
	grace := person("u-grace", "globex", false, ["platform.tenants.manage", "platform.audit.read"])
	denied_with(doc(grace, "audit.read_platform", platform_events, {}), "scope.operator_only")

	# A person of the operator tenant without the operator permission.
	deny_of(doc(alice, "audit.read_platform", platform_events, {})) == {"permission.missing"}
}

test_operator_reach_holds_no_action_that_reads_content if {
	omni := person("u-carol", "acme", true, everything)
	denied_with(doc(omni, "request.read", of_tenant("request", "req_9", "globex", "u-dave"), {}), "tenant.mismatch")
	denied_with(doc(omni, "conversation.read", of_tenant("conversation", "conv_9", "globex", "u-dave"), {}), "tenant.mismatch")
	knowledge := object.union(weather, {"type": "knowledge_source", "id": "hr", "tenant_id": "globex"})
	deny_of(doc(omni, "knowledge.read", knowledge, {})) == {"tenant.mismatch"}
	deny_of(doc(omni, "audit.read", of_tenant("audit_events", "*", "globex", null), {})) == {"tenant.mismatch"}
}

# ---------- machines -------------------------------------------------------------------------------------------

test_deny_service_administration if {
	bot := machine("svc-1", "acme", true, everything)
	acme := of_tenant("tenant", "acme", "acme", null)
	every action in ["tenant.admin", "access.admin", "tenants.manage", "subjects.read", "usage.read", "access.read"] {
		denied_with(doc(bot, action, acme, {}), "service.not_permitted")
	}
	denied_with(doc(bot, "admin_change.decide", of_tenant("admin_change", "chg_1", "acme", "u-x"), {}), "service.not_permitted")
	denied_with(doc(bot, "subjects.unlock", of_tenant("subject", "u-x", "acme", "u-y"), {}), "service.not_permitted")
	denied_with(doc(bot, "registry.review", release, {}), "service.not_permitted")
	denied_with(doc(bot, "killswitch.use", release, {}), "service.not_permitted")
}

test_service_may_submit_release_write_knowledge_read_audit_and_lock if {
	bot := machine("svc-1", "acme", true, [
		"platform.registry.submit", "platform.registry.read", "platform.knowledge.ingest",
		"platform.audit.read", "platform.subjects.lock",
	])
	allowed(doc(bot, "registry.submit", release, {}))
	allowed(doc(bot, "registry.read", release, {}))
	allowed(doc(bot, "knowledge.write", of_tenant("knowledge_source", "hr", "acme", null), {}))
	allowed(doc(bot, "audit.read", of_tenant("audit_events", "*", "acme", null), {}))
	allowed(doc(bot, "subjects.lock", of_tenant("subject", "u-x", "acme", null), {}))
}

test_service_of_the_operator_tenant_is_not_an_operator_on_a_tenant if {
	bot := machine("svc-1", "acme", true, ["platform.tenants.manage", "platform.subjects.lock"])
	deny_of(doc(bot, "subjects.lock", of_tenant("subject", "u-dave", "globex", null), {})) == {"tenant.mismatch"}
}

# ---------- held changes and locks -----------------------------------------------------------------------------

change(tenant, requester, permission) := object.union(of_tenant("admin_change", "chg_1", tenant, requester), {
	"permission": permission,
})

test_deny_change_self if {
	frank := person("u-frank", "acme", true, ["platform.access.admin"])
	deny_of(doc(frank, "admin_change.decide", change("acme", "u-frank", "platform.access.admin"), {})) == {"change.self"}
}

test_cancel_is_the_requesters_only if {
	frank := person("u-frank", "acme", true, ["platform.access.admin"])
	allowed(doc(frank, "admin_change.cancel", change("acme", "u-frank", "platform.access.admin"), {}))
	deny_of(doc(frank, "admin_change.cancel", change("acme", "u-erin", "platform.access.admin"), {})) == {"change.not_requester"}

	# Not even an operator withdraws another person's change.
	denied_with(doc(operator, "admin_change.cancel", change("globex", "u-grace", "platform.access.admin"), {}), "change.not_requester")
}

test_change_decide_needs_the_changes_permission if {
	held := change("acme", "u-erin", "platform.access.admin")
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "admin_change.decide", held, {})) == {"permission.missing"}
	allowed(doc(person("u-1", "acme", true, ["platform.access.admin"]), "admin_change.decide", held, {}))
}

test_operator_may_decide_a_tenants_change if {
	allowed(doc(operator, "admin_change.decide", change("globex", "u-grace", "platform.access.admin"), {}))
}

test_deny_lock_self_and_unlock_by_the_locker if {
	admin := person("u-frank", "acme", true, ["platform.subjects.lock", "platform.access.admin"])
	deny_of(doc(admin, "subjects.lock", of_tenant("subject", "u-frank", "acme", null), {})) == {"lock.self"}
	deny_of(doc(admin, "subjects.unlock", of_tenant("subject", "u-frank", "acme", "u-erin"), {})) == {"lock.self"}
	deny_of(doc(admin, "subjects.unlock", of_tenant("subject", "u-bob", "acme", "u-frank"), {})) == {"lock.self"}
	allowed(doc(admin, "subjects.unlock", of_tenant("subject", "u-bob", "acme", "u-erin"), {}))
}

test_operator_may_unlock_in_any_tenant if {
	allowed(doc(operator, "subjects.unlock", of_tenant("subject", "u-dave", "globex", "u-grace"), {}))
	allowed(doc(operator, "subjects.lock", of_tenant("subject", "u-dave", "globex", null), {}))
}

# ---------- access, subjects, usage ----------------------------------------------------------------------------

test_access_read_open_to_access_admin_and_auditor if {
	acme := of_tenant("access_report", "acme", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.access.admin"]), "access.read", acme, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "access.read", acme, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "access.read", acme, {})) == {"permission.missing"}
}

test_operator_cannot_read_or_attest_a_tenants_access_report if {
	globex := of_tenant("access_report", "globex", "globex", null)
	deny_of(doc(person("u-carol", "acme", true, everything), "access.read", globex, {})) == {"tenant.mismatch"}
}

test_operator_may_list_a_tenants_subjects if {
	allowed(doc(operator, "subjects.read", of_tenant("tenant", "globex", "globex", null), {}))
	acme := of_tenant("tenant", "acme", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "subjects.read", acme, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "subjects.read", acme, {})) == {"permission.missing"}
}

test_usage_read_open_to_tenant_admin_and_auditor if {
	acme := of_tenant("usage", "acme", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "usage.read", acme, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "usage.read", acme, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.insights.read"]), "usage.read", acme, {}))
	allowed(doc(operator, "usage.read", of_tenant("usage", "globex", "globex", null), {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.access.admin"]), "usage.read", acme, {})) == {"permission.missing"}
}

# ---------- quality, reports, search, baselines ----------------------------------------------------------------

test_quality_review_needs_its_permission if {
	acme := of_tenant("quality", "acme", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.quality.review"]), "quality.review", acme, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.audit.read"]), "quality.review", acme, {})) == {"permission.missing"}
}

test_request_inspect_needs_its_permission if {
	record := of_tenant("request", "req_1", "acme", "u-dave")
	allowed(doc(person("u-1", "acme", true, ["platform.requests.inspect"]), "request.inspect", record, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.quality.review"]), "request.inspect", record, {})) == {"permission.missing"}
	deny_of(doc(person("u-1", "acme", true, ["platform.audit.read"]), "request.inspect", record, {})) == {"permission.missing"}
}

test_quality_read_open_to_review_and_audit if {
	acme := of_tenant("quality", "acme", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.quality.review"]), "quality.read", acme, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "quality.read", acme, {}))

	# 04 §4.3 already names `platform.insights.read` in this rule, and 02 §12.2 already defines it.
	allowed(doc(person("u-1", "acme", true, ["platform.insights.read"]), "quality.read", acme, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "quality.read", acme, {})) == {"permission.missing"}
}

test_quality_actions_are_admin_actions_a_service_may_not_take if {
	bot := machine("svc-1", "acme", true, ["platform.quality.review", "platform.audit.read", "platform.requests.inspect"])
	acme := of_tenant("quality", "acme", "acme", null)
	every action in ["quality.review", "quality.read", "request.inspect"] {
		deny_of(doc(bot, action, acme, {})) == {"service.not_permitted"}
	}
}

test_quality_actions_do_not_reach_another_tenant if {
	omni := person("u-carol", "acme", true, everything)
	globex := of_tenant("quality", "globex", "globex", null)
	every action in ["quality.review", "quality.read", "request.inspect"] {
		deny_of(doc(omni, action, globex, {})) == {"tenant.mismatch"}
	}
}

test_reports_read_open_to_insights_and_audit if {
	acme := of_tenant("report", "approvals", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.insights.read"]), "reports.read", acme, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "reports.read", acme, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "reports.read", acme, {})) == {"permission.missing"}
}

test_requests_search_open_to_inspect_and_audit if {
	acme := of_tenant("request", "*", "acme", null)
	allowed(doc(person("u-1", "acme", true, ["platform.requests.inspect"]), "requests.search", acme, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "requests.search", acme, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.quality.review"]), "requests.search", acme, {})) == {"permission.missing"}
}

test_deny_baseline_self_approval if {
	reviewer := person("u-erin", "acme", true, ["platform.registry.review"])
	run := object.union(neutral_resource, {"type": "evaluation_run", "id": "evr_1", "owner_id": "u-erin"})
	deny_of(doc(reviewer, "evaluations.approve_baseline", run, {})) == {"baseline.self_approval"}
	allowed(doc(reviewer, "evaluations.approve_baseline", object.union(run, {"owner_id": "u-bob"}), {}))
	allowed(doc(reviewer, "evaluations.approve_baseline", object.union(run, {"owner_id": null}), {}))
}

# ---------- the capability itself ------------------------------------------------------------------------------

test_deny_capability_disabled if {
	d := doc(alice, "capability.invoke", object.union(weather, {"enabled_for_tenant": false}), {})
	deny_of(d) == {"capability.disabled"}
}

test_deny_capability_not_active if {
	deny_of(doc(alice, "capability.invoke", object.union(weather, {"status": "suspended"}), {})) == {"capability.not_active"}
	allowed(doc(alice, "capability.invoke", object.union(weather, {"status": "deprecated"}), {}))
}

test_deny_agent_not_allowlisted if {
	deny_of(doc(alice, "capability.invoke", weather, {"acting_agent": agent(["sales.revenue.read"])})) == {"agent.not_allowlisted"}
	allowed(doc(alice, "capability.invoke", weather, {"acting_agent": agent(["weather.current.read"])}))
}

test_deny_agent_side_effect if {
	ctx := {"acting_agent": agent(["procurement.purchase_order.create"])}
	denied_with(doc(alice, "capability.invoke", purchase_order, ctx), "agent.side_effect_forbidden")
}

# An agent calls a tool or a retrieval, never another agent and never a workflow — even one its allow-list
# names (04 §4.3, S09).
test_deny_agent_callee if {
	briefing := object.union(weather, {"id": "sample.briefing.create", "execution_type": "agent"})
	deny_of(doc(alice, "capability.invoke", briefing, {"acting_agent": agent(["sample.briefing.create"])})) == {"agent.callee_forbidden"}
	started := object.union(weather, {"id": "procurement.po.start", "execution_type": "workflow"})
	deny_of(doc(alice, "capability.invoke", started, {"acting_agent": agent(["procurement.po.start"])})) == {"agent.callee_forbidden"}
	retrieval := object.union(weather, {"id": "kb.policies.search", "execution_type": "retrieval"})
	allowed(doc(alice, "capability.invoke", retrieval, {"acting_agent": agent(["kb.policies.search"])}))
	allowed(doc(alice, "capability.invoke", weather, {"acting_agent": agent(["weather.current.read"])}))
	# Without an agent acting, an agent capability is any capability.
	allowed(doc(alice, "capability.invoke", briefing, {}))
}

test_deny_r4 if {
	deny_of(doc(alice, "capability.invoke", object.union(weather, {"risk_tier": "R4"}), {})) == {"risk.r4_restricted"}
}

test_deny_restricted_without_clearance if {
	restricted := object.union(weather, {"classification": "restricted"})
	deny_of(doc(alice, "capability.invoke", restricted, {})) == {"classification.exceeds_clearance"}
	cleared := person("u-1", "acme", true, ["weather.read", "data.clearance.restricted"])
	allowed(doc(cleared, "capability.invoke", restricted, {}))
}

test_deny_residency if {
	in_us := object.union(weather, {"residency": "us"})
	deny_of(doc(alice, "capability.invoke", in_us, {"data_residency": "eu"})) == {"residency.violation"}
	allowed(doc(alice, "capability.invoke", in_us, {"data_residency": "us"}))
	allowed(doc(alice, "capability.invoke", in_us, {"data_residency": "any"}))
	allowed(doc(alice, "capability.invoke", weather, {"data_residency": "eu"}))
}

# ---------- owners and approvals as resources ------------------------------------------------------------------

test_deny_owner_mismatch_read if {
	deny_of(doc(alice, "request.read", of_tenant("request", "req_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
	deny_of(doc(alice, "conversation.read", of_tenant("conversation", "conv_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
	allowed(doc(alice, "request.read", of_tenant("request", "req_1", "acme", "u-alice"), {}))
	allowed(doc(alice, "conversation.read", of_tenant("conversation", "conv_1", "acme", "u-alice"), {}))

	# Not an auditor either: another person's request is read as the inspector's record (02 §5.11).
	auditor := person("u-1", "acme", true, ["platform.audit.read", "platform.tenant.admin"])
	deny_of(doc(auditor, "request.read", of_tenant("request", "req_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
	deny_of(doc(auditor, "conversation.read", of_tenant("conversation", "conv_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
}

test_auditor_reads_anothers_trace_and_workflow if {
	auditor := person("u-1", "acme", true, ["platform.audit.read"])
	allowed(doc(auditor, "trace.read", of_tenant("request", "req_2", "acme", "u-bob"), {}))
	allowed(doc(auditor, "workflow.read", of_tenant("workflow", "wf_2", "acme", "u-bob"), {}))
	allowed(doc(alice, "trace.read", of_tenant("request", "req_1", "acme", "u-alice"), {}))
	deny_of(doc(alice, "trace.read", of_tenant("request", "req_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
	deny_of(doc(alice, "workflow.read", of_tenant("workflow", "wf_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
}

test_tenant_admin_reads_a_workflow_they_may_cancel if {
	admin := person("u-1", "acme", true, ["platform.tenant.admin"])
	allowed(doc(admin, "workflow.read", of_tenant("workflow", "wf_2", "acme", "u-bob"), {}))
	allowed(doc(admin, "workflow.cancel", of_tenant("workflow", "wf_2", "acme", "u-bob"), {}))

	# The workflow's status, not the request or the trace behind it.
	deny_of(doc(admin, "trace.read", of_tenant("request", "req_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
	deny_of(doc(admin, "request.read", of_tenant("request", "req_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
}

test_deny_owner_mismatch_write if {
	deny_of(doc(alice, "conversation.delete", of_tenant("conversation", "conv_2", "acme", "u-bob"), {})) == {"owner.mismatch"}
	allowed(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "workflow.cancel", of_tenant("workflow", "wf_2", "acme", "u-bob"), {}))

	# Reading another's conversation does not open deleting it.
	denied_with(doc(person("u-1", "acme", true, ["platform.audit.read"]), "conversation.delete", of_tenant("conversation", "conv_2", "acme", "u-bob"), {}), "owner.mismatch")
}

test_conversation_delete_is_the_owners_only if {
	theirs := of_tenant("conversation", "conv_2", "acme", "u-bob")
	allowed(doc(person("u-bob", "acme", true, []), "conversation.delete", theirs, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "conversation.delete", theirs, {})) == {"owner.mismatch"}
	deny_of(doc(person("u-1", "acme", true, everything), "conversation.delete", theirs, {})) == {"owner.mismatch"}
}

test_workflow_cancel_by_owner_or_tenant_admin if {
	theirs := of_tenant("workflow", "wf_2", "acme", "u-bob")
	allowed(doc(person("u-bob", "acme", true, []), "workflow.cancel", theirs, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "workflow.cancel", theirs, {}))
	deny_of(doc(person("u-1", "acme", true, ["platform.audit.read"]), "workflow.cancel", theirs, {})) == {"owner.mismatch"}
}

test_deny_self_approval if {
	approver := person("u-alice", "acme", true, ["platform.approvals.decide"])
	deny_of(doc(approver, "approval.decide", of_tenant("approval", "apr_1", "acme", "u-alice"), {})) == {"approval.self"}
	allowed(doc(approver, "approval.decide", of_tenant("approval", "apr_1", "acme", "u-bob"), {}))
}

test_approval_read_by_requester_decider_and_auditor if {
	record := of_tenant("approval", "apr_1", "acme", "u-bob")
	allowed(doc(person("u-bob", "acme", true, []), "approval.read", record, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.approvals.decide"]), "approval.read", record, {}))
	allowed(doc(person("u-1", "acme", true, ["platform.audit.read"]), "approval.read", record, {}))
}

test_approval_read_denied_to_anyone_else if {
	record := of_tenant("approval", "apr_1", "acme", "u-bob")
	deny_of(doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "approval.read", record, {})) == {"owner.mismatch"}
}

# ---------- the approval obligation ----------------------------------------------------------------------------

test_r3_requires_approval if {
	d := doc(alice, "capability.invoke", object.union(purchase_order, {"risk_tier": "R3"}), {})
	allowed(d)
	approval_of(d).required == true
	approval_of(d).min_approvals == 1
}

test_r2_requires_approval_only_with_setting if {
	approval_of(doc(alice, "capability.invoke", purchase_order, {})).required == false
	setting := {"tenant_settings": {"r2_requires_approval": true, "r3_dual_control": false}}
	approval_of(doc(alice, "capability.invoke", purchase_order, setting)).required == true
}

test_approval_mode_always if {
	always := object.union(weather, {"approval_mode": "always"})
	approval_of(doc(alice, "capability.invoke", always, {})).required == true
	approval_of(doc(alice, "capability.invoke", weather, {})).required == false
}

test_approval_rule_is_risk_for_a_risk_approval if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	approval_of(doc(alice, "capability.invoke", r3, {})).rule == "risk.approval_required"

	# Asked for by both: the risk is the reason it is recorded under.
	tainted := {"taint": {"untrusted_content": true}}
	approval_of(doc(alice, "capability.invoke", r3, tainted)).rule == "risk.approval_required"
}

test_approval_rule_is_taint_only_when_taint_alone_asks if {
	tainted := {"taint": {"untrusted_content": true}}
	a := approval_of(doc(alice, "capability.invoke", purchase_order, tainted))
	a.required == true
	a.rule == "taint.requires_approval"
}

test_tainted_side_effect_requires_approval if {
	approval_of(doc(alice, "capability.invoke", purchase_order, {"taint": {"untrusted_content": true}})).required == true
	approval_of(doc(alice, "capability.invoke", purchase_order, {})).required == false
}

test_tainted_external_communication_requires_approval if {
	mail := object.union(weather, {"external_communication": true})
	approval_of(doc(alice, "capability.invoke", mail, {"taint": {"untrusted_content": true}})).required == true
	approval_of(doc(alice, "capability.invoke", mail, {})).required == false
}

test_agent_external_after_untrusted_denied if {
	mail := object.union(weather, {"id": "mail.send", "external_communication": true})
	ctx := {"acting_agent": agent(["mail.send"]), "taint": {"untrusted_content": true}}
	deny_of(doc(alice, "capability.invoke", mail, ctx)) == {"agent.external_after_untrusted"}
}

test_agent_external_before_untrusted_allowed if {
	mail := object.union(weather, {"id": "mail.send", "external_communication": true})
	allowed(doc(alice, "capability.invoke", mail, {"acting_agent": agent(["mail.send"])}))
}

test_agent_internal_after_untrusted_allowed if {
	ctx := {"acting_agent": agent(["weather.current.read"]), "taint": {"untrusted_content": true}}
	allowed(doc(alice, "capability.invoke", weather, ctx))
}

test_non_agent_external_after_untrusted_needs_approval if {
	mail := object.union(weather, {"id": "mail.send", "external_communication": true})
	d := doc(alice, "capability.invoke", mail, {"taint": {"untrusted_content": true}})
	allowed(d)
	approval_of(d).required == true
}

test_valid_approval_clears_obligation if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	d := doc(alice, "capability.invoke", r3, {"approval": approval({})})
	allowed(d)
	approval_of(d).required == false
}

test_approval_hash_mismatch_is_invalid if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	d := doc(alice, "capability.invoke", r3, {"approval": approval({"expected_payload_hash": "h2"})})
	deny_of(d) == {"approval.invalid"}
	approval_of(d).required == true
}

test_approval_expired_is_invalid if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	expired := approval({"expires_at": "2026-12-31T23:59:59Z"})
	deny_of(doc(alice, "capability.invoke", r3, {"approval": expired})) == {"approval.invalid"}
	not_approved := approval({"status": "pending"})
	deny_of(doc(alice, "capability.invoke", r3, {"approval": not_approved})) == {"approval.invalid"}
}

test_requester_cannot_be_approver if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	own := approval({"approver_ids": ["u-alice"]})
	deny_of(doc(alice, "capability.invoke", r3, {"approval": own})) == {"approval.invalid"}

	# An approval given to someone else is not this subject's.
	theirs := approval({"requested_by": "u-bob"})
	deny_of(doc(alice, "capability.invoke", r3, {"approval": theirs})) == {"approval.invalid"}
}

test_dual_control_needs_two_approvers if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	dual := {"tenant_settings": {"r2_requires_approval": false, "r3_dual_control": true}}
	approval_of(doc(alice, "capability.invoke", r3, dual)).min_approvals == 2
	one := object.union(dual, {"approval": approval({})})
	deny_of(doc(alice, "capability.invoke", r3, one)) == {"approval.invalid"}
	two := object.union(dual, {"approval": approval({"approver_ids": ["u-boss", "u-other"]})})
	allowed(doc(alice, "capability.invoke", r3, two))
	approval_of(doc(alice, "capability.invoke", r3, two)).required == false
}

test_workflow_capability_carries_no_obligation if {
	workflow := object.union(purchase_order, {"risk_tier": "R3", "execution_type": "workflow"})
	d := doc(alice, "capability.invoke", workflow, {"origin": "text"})
	approval_of(d).required == false
	confirmation_required(d) == false
}

# ---------- the confirmation obligation ------------------------------------------------------------------------

test_confirmation_for_text_origin if {
	confirmation_required(doc(alice, "capability.invoke", purchase_order, {"origin": "text"})) == true
}

test_confirmation_for_proposal_origin if {
	confirmation_required(doc(alice, "capability.invoke", purchase_order, {"origin": "proposal"})) == true
}

test_proposal_origin_is_confirmed_even_with_mode_never if {
	never := object.union(purchase_order, {"confirmation_mode": "never"})
	confirmation_required(doc(alice, "capability.invoke", never, {"origin": "proposal"})) == true
}

test_no_confirmation_for_invoke_origin if {
	confirmation_required(doc(alice, "capability.invoke", purchase_order, {"origin": "invoke"})) == false
}

test_confirmation_mode_always if {
	always := object.union(purchase_order, {"confirmation_mode": "always"})
	confirmation_required(doc(alice, "capability.invoke", always, {"origin": "invoke"})) == true
}

test_confirmation_mode_never if {
	never := object.union(purchase_order, {"confirmation_mode": "never"})
	confirmation_required(doc(alice, "capability.invoke", never, {"origin": "text"})) == false
}

test_confirm_requested_forces_confirmation if {
	confirmation_required(doc(alice, "capability.invoke", purchase_order, {"confirm_requested": true})) == true
}

test_confirm_requested_does_not_override_never if {
	never := object.union(purchase_order, {"confirmation_mode": "never"})
	confirmation_required(doc(alice, "capability.invoke", never, {"confirm_requested": true})) == false
}

test_confirmation_given_clears_obligation if {
	confirmation_required(doc(alice, "capability.invoke", purchase_order, {"origin": "text", "confirmation": "given"})) == false
}

test_confirmation_inherited_clears_obligation if {
	confirmation_required(doc(alice, "capability.invoke", purchase_order, {"origin": "text", "confirmation": "inherited"})) == false
}

test_service_subject_is_not_asked_to_confirm if {
	bot := machine("svc-1", "acme", true, ["procurement.po.create"])
	confirmation_required(doc(bot, "capability.invoke", purchase_order, {"origin": "text"})) == false
}

test_read_carries_no_confirmation if {
	always := object.union(weather, {"confirmation_mode": "always"})
	confirmation_required(doc(alice, "capability.invoke", always, {"origin": "text"})) == false
}

test_compensation_carries_neither_obligation if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	d := doc(alice, "capability.invoke", r3, {"origin": "text", "compensation": true})
	approval_of(d).required == false
	confirmation_required(d) == false
}

test_both_obligations_can_be_raised_together if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	d := doc(alice, "capability.invoke", r3, {"origin": "text"})
	allowed(d)
	approval_of(d).required == true
	confirmation_required(d) == true
}

# ---------- packs and the decision -----------------------------------------------------------------------------

test_pack_deny_adds_reason if {
	# `weather` is the sample pack's: the rules read are those of the resource's own pack.
	d := doc(alice, "capability.invoke", weather, {})
	reasons := authz.deny with input as d with data.aep.packs as {"sample_pack": {"deny": {"no_weather"}}}
	reasons == {"pack.sample_pack.no_weather"}
	not authz.allow with input as d with data.aep.packs as {"sample_pack": {"deny": {"no_weather"}}}
}

test_pack_require_approval_sets_obligation if {
	d := doc(alice, "capability.invoke", weather, {})
	packs := {"sample_pack": {"deny": set(), "require_approval": true}}
	authz.approval_required with input as d with data.aep.packs as packs
	authz.allow with input as d with data.aep.packs as packs

	# A pack saying false changes nothing.
	not authz.approval_required with input as d with data.aep.packs as {"sample_pack": {"require_approval": false}}
}

test_pack_deny_reaches_its_own_resource if {
	d := doc(alice, "capability.invoke", weather, {})
	packs := {"sample_pack": {"deny": {"no_weather"}}, "other_pack": {"deny": {"everything"}}}
	deny_of_with_packs(d, packs) == {"pack.sample_pack.no_weather"}

	# A tool and a knowledge source of the pack too.
	tool := object.union(weather, {"type": "tool", "id": "weather_provider.current"})
	deny_of_with_packs(doc(alice, "tool.execute", tool, {}), packs) == {"pack.sample_pack.no_weather"}
}

test_pack_rule_does_not_reach_another_packs_resource if {
	d := doc(alice, "capability.invoke", weather, {})
	packs := {"other_pack": {"deny": {"everything"}, "require_approval": true}}
	authz.allow with input as d with data.aep.packs as packs
	not authz.approval_required with input as d with data.aep.packs as packs
}

test_pack_rule_does_not_reach_administration if {
	packs := {"sample_pack": {"deny": {"everything"}, "require_approval": true}}
	admin := doc(person("u-1", "acme", true, ["platform.tenant.admin"]), "tenant.admin", of_tenant("tenant", "acme", "acme", null), {})
	authz.allow with input as admin with data.aep.packs as packs
	record := doc(alice, "request.read", of_tenant("request", "req_1", "acme", "u-alice"), {})
	authz.allow with input as record with data.aep.packs as packs
}

test_pack_require_approval_reaches_its_own_resource if {
	d := doc(alice, "capability.invoke", weather, {})
	authz.approval_required with input as d with data.aep.packs as {"sample_pack": {"deny": set(), "require_approval": true}}
	not authz.approval_required with input as d with data.aep.packs as {"other_pack": {"require_approval": true}}
}

test_pack_cannot_allow if {
	# Whatever a pack defines besides `deny` and `require_approval` is never read.
	d := doc(person("u-1", "acme", true, []), "capability.invoke", weather, {})
	packs := {"sample_pack": {"allow": true, "deny": set(), "decision": {"allow": true}, "reasons": ["ok"]}}
	not authz.allow with input as d with data.aep.packs as packs
}

test_zero_pack_policies_still_allow if {
	authz.allow with input as doc(alice, "capability.invoke", weather, {}) with data.aep.packs as {}
}

test_reasons_are_sorted if {
	d := doc(person("u-1", "globex", false, []), "capability.invoke", object.union(weather, {
		"tenant_id": "acme", "risk_tier": "R4", "enabled_for_tenant": false, "status": "retired",
	}), {})
	reasons_of(d) == ["capability.disabled", "capability.not_active", "permission.missing", "risk.r4_restricted", "tenant.mismatch"]
	decision_of(d).reasons == reasons_of(d)
	decision_of(d).allow == false
}

# ---------- round 2: shapes, people, tenants ----------------------------------------------------------------

test_a_malformed_acting_agent_is_invalid if {
	every bad in [{}, {"id": "x"}, "x", {"id": "x", "allowed_capabilities": "weather.current.read"}] {
		denied_with(doc(alice, "capability.invoke", weather, {"acting_agent": bad}), "input.invalid")
	}
	not denied_with(doc(alice, "capability.invoke", weather, {"acting_agent": agent(["weather.current.read"])}), "input.invalid")
}

test_a_malformed_approval_is_invalid if {
	every patch in [{"approver_ids": "xy"}, {"approver_ids": ["", ""]}, {"approver_ids": [1]}, {"status": null}] {
		denied_with(doc(alice, "capability.invoke", weather, {"approval": approval(patch)}), "input.invalid")
	}
}

test_dual_control_counts_people_not_entries if {
	r3 := object.union(purchase_order, {"risk_tier": "R3"})
	dual := {"r2_requires_approval": false, "r3_dual_control": true}
	twice := doc(alice, "capability.invoke", r3, {"tenant_settings": dual, "approval": approval({"approver_ids": ["u-boss", "u-boss"]})})
	approval_of(twice).required == true
	denied_with(twice, "approval.invalid")
	two := doc(alice, "capability.invoke", r3, {"tenant_settings": dual, "approval": approval({"approver_ids": ["u-boss", "u-chief"]})})
	approval_of(two).required == false
	not denied_with(two, "approval.invalid")
}

test_a_tenants_thing_must_name_its_tenant if {
	admin := person("u-1", "acme", true, everything)
	every a in ["tenant.admin", "access.admin", "subjects.lock", "audit.read", "approval.decide", "request.read", "me.work", "knowledge.write"] {
		denied_with(doc(admin, a, neutral_resource, {}), "input.invalid")
	}
	every a in ["registry.read", "tenants.manage", "audit.read_platform", "model.use"] {
		not denied_with(doc(admin, a, neutral_resource, {}), "input.invalid")
	}
	not denied_with(doc(alice, "capability.invoke", weather, {}), "input.invalid")
}

test_a_machine_reads_nothing_of_anyone_elses if {
	exporter := machine("svc-siem", "acme", true, ["platform.audit.read", "platform.tenant.admin", "platform.approvals.decide"])
	every a in ["trace.read", "workflow.read", "workflow.cancel", "approval.read"] {
		denied_with(doc(exporter, a, of_tenant("workflow", "wf_1", "acme", "u-alice"), {}), "owner.mismatch")
		not denied_with(doc(exporter, a, of_tenant("workflow", "wf_1", "acme", "svc-siem"), {}), "owner.mismatch")
	}
	auditor := person("u-aud", "acme", false, ["platform.audit.read"])
	not denied_with(doc(auditor, "trace.read", of_tenant("request", "req_1", "acme", "u-alice"), {}), "owner.mismatch")
}
