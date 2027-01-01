# M3 — Tool Gateway, Policy and Audit

**Outcome.** A routed request executes. Every execution passes through one policy-enforced gateway, is recorded,
and is audited. The weather request answers end to end without touching a model.

**Exit criteria** (specification, milestone 3):

- Policy-enforced tool execution works end to end — scenario T01 (`usage.model_calls == 0`, one execution row).
- An unauthorised caller is refused before the tool is entered — `test_gateway_denies_before_execution`, S06.
- A failed or malformed tool result is never reported as success — scenario T11.
- With the policy decision point down, nothing executes — `test_policy_fail_closed`, S21.

Scheduling: WP-3.1 merges **before WP-2.4**. WP-3.2 follows WP-3.1. WP-3.3 needs WP-2.4 and WP-3.2.
Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-3.1 — Policy decision point

**Goal.** Replace the placeholder policy with the baseline rules, call OPA through one fail-closed client, record
every decision, and let packs add rules that can only tighten.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-2.1, WP-1.5
**Read first.** 02 §12, §21.1; 04 §4.1–§4.7, §5; 03 §6 (`policy_decisions`), §4 (`policy_bundles`);
[ADR-006](../decisions/ADR-006-policy-engine.md).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0004_policy_decisions.py` | `runtime.policy_decisions` (03 §6). Use `rls("runtime.policy_decisions", auditor_read=True)` — `rls` takes the schema-qualified name — (03 §12 grants it to the export role), add the table to `TENANT_DATA_MAP` (WP-0.3's `tenant_data.py`), and end with `apply_grants()` |
| `aep/policies/platform/authz.rego` | The baseline of 04 §4.3, replacing the deny-all placeholder |
| `aep/policies/platform/authz_test.rego` | One test per rule and per reason code (list below) |
| `aep/src/aep/policies/models.py` | `PolicyInput` and its parts (`PolicySubject`, `PolicyAction`, `PolicyResource`, `PolicyContext`; `ActingAgent` is defined in `aep/common/types.py` — add it there in this work package — because `CapabilityCall` in `aep/common/capabilities.py` (WP-3.3) carries one, and `common` cannot import `policies`; `ApprovalContext` is imported from `aep.common.approvals`, below); `PolicyDecision`, `Obligations`, `RequireApproval`, `RequireConfirmation` (02 §12.1, §12.4) |
| `aep/src/aep/common/approvals.py` | Add `ApprovalContext` (the file exists from WP-1.2, which created it with the route models) — defined once, in `common`, because the policy input, the tool gateway and (from WP-5.1) the approval service all use it |
| `aep/src/aep/policies/ports.py` | `PolicyDecisionPoint` protocol |
| `aep/src/aep/policies/opa.py` | `OpaPolicyDecisionPoint` |
| `aep/src/aep/policies/static.py` | `StaticPolicyDecisionPoint` — the same rules in Python, for unit tests |
| `aep/src/aep/policies/resources.py` | Builders: `capability_resource(view, enabled)`, `tool_resource(view, capability)`, `knowledge_resource(view)`, `owned_resource(type, id, tenant_id, owner_id)`, `platform_resource(type)` |
| `aep/src/aep/policies/service.py` | `PolicyService.authorize(...) -> PolicyDecision` and `.require(...)` |
| `aep/src/aep/policies/bundle.py` | `build_bundle(platform_dir, pack_dirs, out_dir) -> BundleInfo`; `validate_pack_policy(path, pack_id) -> list[Issue]`; `OpaCli` |
| `aep/src/aep/policies/revision.py` | `PolicyRevisionWatcher` — reads `data.aep.meta` every 30 s, records new revisions in `control.policy_bundles` |
| `aep/src/aep/registry/rules/safety.py` | Implement rule SF9 with `validate_pack_policy` |
| `aep/src/aep/registry/lifecycle.py` | Activation precondition: pack policy hash present in the running bundle (04 §4.2). It applies to a release that ships a policy file — the sample pack does, from this work package on (below) |
| `deploy/compose/aep.yml`, `aep/src/aep/devtools/seed.py` | The local seed enables packs from inside `aep-migrate`, and the precondition now needs the policy service: give `aep-migrate` `AEP_OPA_URL` and `depends_on: opa` (07 §2.3). Before enabling anything, `aep dev seed` waits up to 30 s until OPA answers `/health` **and** its bundle's `pack_policies` holds the hash of every autoloaded pack that ships a policy file (`make aep-up` builds the bundle first, so this is a wait for OPA to load it, not for a build); after that it fails, naming the pack and the hash it looked for |
| `aep/src/aep/api/deps.py` | `require_permission` re-implemented on `PolicyService`; `get_ctx` stamps the real policy revision |
| `aep/src/aep/api/routers/capabilities.py` | Discovery filters with `capability.invoke` decisions instead of the bare permission check |
| `aep/src/aep/api/routers/health.py` | Readiness requires a loaded policy revision |
| `aep/src/aep/cli.py` | `aep policies build [--packs-dir] [--out]`, `aep policies test` |
| `aep/Dockerfile` | `COPY --from=openpolicyagent/opa:1.23.0-static /opa /usr/local/bin/opa` (pinned by digest) |
| `domain_packs/sample_pack/policies/policy.rego`, `policy_test.rego` | usecases/01 §1.5, with a test for the deny and a test that an internal channel is unaffected |
| `Makefile` | `aep-policies`; `aep-up` runs it first |
| `.github/workflows/aep.yml` | `opa check --strict` and `opa test` on the built bundle; OPA service container for integration tests |

### Specification notes

- **Input building.** `PolicyService.authorize(action, resource, ctx, *, approval=None, acting_agent=None,
  arguments_summary=None, execution_mode=None, confirmation="none", compensation=False)` assembles the full
  input of 02 §12.1 — every key present, `null` where not applicable — resolves `subject.permissions`
  (WP-1.3), sets `subject.operator` from `is_operator(ctx.tenant_id, settings)`, and derives
  `context.data_residency` from the tenant row and `tenant_settings` from `ctx.tenant_settings`; `subject.client_id` is the registered client id of a service subject (the part after `service:` in `principals()[0]`) and `null` for a person (02 §12.1). `context.origin`
  and `context.confirm_requested` come from `ctx`; `resource.confirmation_mode` and `resource.approval_mode`
  come from the capability view — for `tool_resource` from the capability that is calling the tool, so the
  gateway decides on the same facts as the invoker (02 §12.1); `"auto"` and `"policy"` for a resource that is
  neither. Nothing else in the codebase builds a policy input.
  Until milestone 5 every caller passes the defaults, so a write asked for in a sentence already carries the
  confirmation obligation and — with `NoApprovalsVerifier` in place — cannot run: fail closed, as for approval.
- **Client.** `POST {AEP_OPA_URL}/v1/data/aep/authz/decision` with body `{"input": …}`, one shared
  `httpx.AsyncClient`, timeout `AEP_POLICY_TIMEOUT_MS`, no retry.
- **Fail closed.** Each of these raises `PlatformError("policy.unavailable")` and never yields a decision:
  timeout; connection error; non-200 status; a body that is not JSON; a body without `result` (OPA answers
  `200 {}` when the rule is undefined); a `result` that does not validate as `PolicyDecision`.
- **Recording.** Every decision inserts a `policy_decisions` row (`decision_id`, the SHA-256 of the canonical
  input, **the input itself**, latency). A denial, or an allow that carries an approval or confirmation
  obligation, also emits audit `policy.evaluated`. Plain allows are not audited — they are in the table. The
  input is what makes a decision replayable against a candidate bundle (02 §21.8, WP-7.6); it holds nothing
  beyond 02 §12.1, and is set to null after `AEP_POLICY_INPUT_RETENTION_DAYS` (the setting exists from WP-0.1; the job that
  does it arrives with WP-7.6). With the setting at 0, store `null`.
- **`PolicyService.check(action, resource, ctx, …)`** (02 §12.5, "Decisions and checks") builds the same input
  and asks the same engine; it stores no row, emits no `policy.evaluated`, and counts
  `aep_policy_checks_total{action, allow}` (02 §17.3). It filters a list the caller did not name the items of
  — `GET /v1/capabilities` and `GET /v1/agents` here, at most 8 checks in flight, the snapshot's order kept —
  and is called only from the modules `tests/unit/test_policy_check_guard.py` names (WP-2.4's
  `routing/discovery.py` and WP-7.6's access explanation will join). `GET /v1/capabilities/{id}` stays a
  recorded decision.
- **`PolicyService.record_platform_denial(action, resource, ctx, reason)`** stores a decision the platform
  made before asking the engine — `tenant.suspended`, `subject.locked`, `authz.expired` (02 §12.4) — with the
  same row shape and the same audit event, so a denial looks the same wherever it was decided. Its callers
  arrive with WP-5.2.
- **`require`** = `authorize` then raise `policy.denied` when `allow` is false. The error's `details` carry the
  `decision_id` only; reason codes stay server-side.
- **Static implementation.** A line-for-line Python rendering of the Rego rules. The container refuses to build
  with it unless `AEP_ENV=test`. A parity test keeps the two from drifting.
- **Bundle build.** Copy `aep/policies/platform/*.rego` but the `*_test.rego` files and, for each pack
  directory that has `policies/policy.rego`, that file to `build/packs/<pack_id>/`; validate each pack file and
  its tests; write `meta.rego` (`package aep.meta`, `revision`, `pack_policies`); run `opa check --strict` on
  the result, and `opa check --strict` and `opa test` on a copy of it beside the platform's tests — no test file
  is served (04 §4.5). Any failure leaves the previous `build/` in place (write to a temporary directory and
  swap).
- **The engine's interface** (04 §4.5). `aep/policies/platform/system_authz.rego` is the block of 04 §4.5
  word for word (a unit test compares), served with the bundle; the engine runs with `--authorization=basic`
  (compose and CI), so it answers a decision, the bundle's description, health and metrics, and `401` to
  everything else. Locally the port is published on `127.0.0.1` only.
- **`OpaCli`.** Runs the `opa` binary from `PATH`; when absent, falls back to
  `docker run --rm -v <dir>:/w openpolicyagent/opa:1.23.0-static …`; when neither works, raises a clear error.
- **Pack policy validation (SF9, 04 §4.4, 08 §12).** Parse with `opa parse --format json <file>` and walk the
  AST: the package path must be `data.aep.packs.<pack_id>`; the only rules are `deny contains "<literal>" if …`
  (the literal matching `^[a-z][a-z0-9_]{0,62}$`) and `require_approval if …` with `default require_approval
  := false`; no import of or reference to `data.aep.authz`, nor to `data` or `data.aep` whole or by a computed
  key. Built-in functions by allow-list, enforced by the engine: `opa check --strict --capabilities` and
  `opa test --capabilities` with a capabilities file cut from `opa capabilities --current` to the allowed
  names, for the policy file and its tests alike; each OPA run during validation times out at 30 s. The
  bundle build applies the same to each pack; the platform's own files are not restricted.
- **Platform endpoints.** `require_permission("platform.registry.submit")` becomes
  `PolicyService.require("registry.submit", platform_resource("release"), ctx)` and so on, per 02 §12.3 —
  including the administration endpoints of WP-1.5: `tenant.admin`, `access.admin`, `subjects.read` (the
  list of subjects), `subjects.lock` and `subjects.unlock` (resource: the subject, with the lock's setter
  as `owner_id` for an unlock), `tenants.manage` (resource: the tenant acted on, so `tenant.mismatch`
  applies unless the operator rule exempts it), and `admin_change.decide` / `admin_change.cancel` with the
  change's requester as `owner_id` and the permission its kind needs as `resource.permission`.
  `require_operator` becomes the same call: the engine's `scope.operator_only` now says what the dependency
  said, and `service.not_permitted` what WP-1.5's service-subject refusal said. Keep the service-level
  "not the requester", "not the locker" and "not yourself" checks of WP-1.5 — `change.self`,
  `change.not_requester` and `lock.self` in the engine are the second line, not a replacement. The resource
  tenant of every one of these is the tenant acted on (`acted_on_tenant`), never the caller's by default.
- **The quality additions of 04 §4.3** (deep dive 08). `platform_permission` gains `"quality.review":
  "platform.quality.review"` and `"request.inspect": "platform.requests.inspect"`, so `admin_actions` — which is
  `object.keys(platform_permission)` plus the named extras — holds both, and the generic
  `permission.missing` rule over `platform_permission` decides them like `guards.review`. `admin_actions` also gains the extra
  action `quality.read`, which is **not** in the map, with its own deny rule: `permission.missing` unless the
  caller holds `platform.quality.review` or `platform.audit.read` (WP-11.1 adds `platform.insights.read`, once that permission exists). It is not in `machine_admin_actions`, so a
  service subject is refused all three (`service.not_permitted`). None of the three is in `operator_reach`:
  another tenant's resource is `tenant.mismatch` for an operator too. The endpoints that call them (`quality.review`
  and `quality.read` for `/v1/admin/quality/...`, `request.inspect` for `/v1/admin/requests/{id}/record`) are
  written in WP-7.9; this work package makes the actions exist and tests them, and the static implementation
  renders the same three.
- **Owner checks.** Runtime endpoints written in WP-2.1 keep their repository-level ownership filter (that is
  what makes a foreign id a `404`) and ask the engine — `request.read`, `conversation.read`,
  `conversation.delete` — with the owner as `owner_id`. These are the owner's and nobody else's, an auditor
  included: another person's request is read as the inspector's record (`request.inspect`, 02 §5.11).
  `trace.read` (an auditor may) and `workflow.read` (an auditor or a tenant admin may) are the read actions
  that open to others — to a person only (`person_holds`). An id that names nothing in the caller's tenant is a
  plain `404` with no decision (02 §12.5, "Nothing to decide, nothing recorded").
- **Every `policy.denied` leaves a record** (02 §12.5). The change service asks the engine
  (`admin_change.decide` / `admin_change.cancel`) before its own "not the requester" checks, and
  `tenants.manage` on the tenant acted on (`refused_as="scope.operator_only"`) before refusing a change of an
  operator permission asked for outside the operator tenant; its own refusals stay as the second line, and
  what the caller is told does not change. `tests/unit/test_policy_denied_guard.py` lists the modules that
  may name the code.
- **A repeated denial is folded** (02 §12.5), as `auth.denied` is: `aep.policies.denials.DenialFolder`.

`authz_test.rego` — required test names: `test_allow_with_permission`, `test_wildcard_permission`,
`test_deny_tenant_mismatch`, `test_operator_reaches_other_tenant_for_tenants_manage_only`,
`test_non_operator_never_reaches_other_tenant`, `test_deny_operator_action_outside_operator_tenant`,
`test_operator_action_allowed_in_operator_tenant`, `test_deny_service_administration`,
`test_service_may_submit_release_write_knowledge_read_audit_and_lock`,
`test_service_of_the_operator_tenant_is_not_an_operator_on_a_tenant` (a service subject with
`platform.tenants.manage` and `operator == true` locking a subject of another tenant → `tenant.mismatch`),
`test_deny_change_self`, `test_cancel_is_the_requesters_only`,
`test_change_decide_needs_the_changes_permission`, `test_operator_may_decide_a_tenants_change`,
`test_deny_lock_self_and_unlock_by_the_locker`, `test_operator_may_unlock_in_any_tenant`,
`test_access_read_open_to_access_admin_and_auditor`, `test_operator_cannot_read_or_attest_a_tenants_access_report`,
`test_operator_may_list_a_tenants_subjects`, `test_usage_read_open_to_tenant_admin_and_auditor`,
`test_platform_audit_events_are_an_operator_action`,
`test_operator_reach_holds_no_action_that_reads_content` (for `request.read`, `conversation.read`,
`knowledge.read` and `audit.read` on another tenant's resource, an operator with every permission is denied
with `tenant.mismatch`),
`test_deny_permission_missing`, `test_deny_platform_permission_missing`,
`test_quality_review_needs_its_permission` (`quality.review` allowed with `platform.quality.review`, `permission.missing`
without), `test_request_inspect_needs_its_permission` (the same for `request.inspect` and `platform.requests.inspect`;
holding `platform.quality.review` or `platform.audit.read` does not open it), `test_quality_read_open_to_review_and_audit`
(allowed with either `platform.quality.review` or `platform.audit.read` — WP-11.1 adds `platform.insights.read` and its case — and `permission.missing` with
`platform.tenant.admin` alone), `test_quality_actions_are_admin_actions_a_service_may_not_take` (a service subject holding
all three permissions is refused each with `service.not_permitted`), `test_quality_actions_do_not_reach_another_tenant`
(an operator with every permission on another tenant's resource → `tenant.mismatch`),
`test_deny_capability_disabled`, `test_deny_capability_not_active`, `test_deny_agent_not_allowlisted`,
`test_deny_agent_side_effect`, `test_deny_r4`, `test_deny_restricted_without_clearance`, `test_deny_residency`,
`test_deny_owner_mismatch_read` (an auditor is denied `request.read` and `conversation.read` of another person
too), `test_auditor_reads_anothers_trace_and_workflow`, `test_tenant_admin_reads_a_workflow_they_may_cancel`,
`test_deny_owner_mismatch_write`, `test_conversation_delete_is_the_owners_only` (a tenant admin is denied),
`test_workflow_cancel_by_owner_or_tenant_admin`,
`test_deny_self_approval`, `test_r3_requires_approval`, `test_r2_requires_approval_only_with_setting`,
`test_approval_mode_always`, `test_approval_rule_is_risk_for_a_risk_approval` (`require_approval.rule` is
`risk.approval_required`), `test_approval_rule_is_taint_only_when_taint_alone_asks` (`taint.requires_approval`
only when `approval_by_taint` holds and `approval_by_risk` does not), `test_approval_read_by_requester_decider_and_auditor`,
`test_approval_read_denied_to_anyone_else` (`owner.mismatch`), `test_tainted_side_effect_requires_approval`,
`test_tainted_external_communication_requires_approval`, `test_agent_external_after_untrusted_denied`,
`test_agent_external_before_untrusted_allowed`, `test_agent_internal_after_untrusted_allowed`,
`test_non_agent_external_after_untrusted_needs_approval`, `test_valid_approval_clears_obligation`,
`test_approval_hash_mismatch_is_invalid`, `test_approval_expired_is_invalid`,
`test_requester_cannot_be_approver`, `test_dual_control_needs_two_approvers`,
`test_workflow_capability_carries_no_obligation`, `test_confirmation_for_text_origin`,
`test_confirmation_for_proposal_origin`, `test_proposal_origin_is_confirmed_even_with_mode_never`,
`test_no_confirmation_for_invoke_origin`,
`test_confirmation_mode_always`, `test_confirmation_mode_never`, `test_confirm_requested_forces_confirmation`,
`test_confirm_requested_does_not_override_never`, `test_confirmation_given_clears_obligation`,
`test_confirmation_inherited_clears_obligation`, `test_service_subject_is_not_asked_to_confirm`,
`test_read_carries_no_confirmation`, `test_compensation_carries_neither_obligation`,
`test_both_obligations_can_be_raised_together`, `test_pack_deny_adds_reason`,
`test_pack_require_approval_sets_obligation`, `test_pack_deny_reaches_its_own_resource`,
`test_pack_rule_does_not_reach_another_packs_resource`, `test_pack_rule_does_not_reach_administration`,
`test_pack_require_approval_reaches_its_own_resource`, `test_reasons_are_sorted`,
`test_empty_input_is_denied` (through `authz.decision`: `allow` false, reasons exactly
`["action.unknown", "input.invalid"]`), `test_each_missing_section_is_invalid`, `test_each_missing_key_is_invalid`
(every key of every section, removed — not set to null), `test_mistyped_facts_are_invalid`,
`test_governed_action_needs_the_capabilitys_facts` (each of the eight facts null, and a tier outside R0–R4),
`test_other_actions_do_not_need_the_capabilitys_facts`, `test_unknown_action_is_denied`,
`test_admin_change_read_is_open_to_a_person_and_refused_to_a_machine`, `test_a_malformed_acting_agent_is_invalid`,
`test_a_malformed_approval_is_invalid`, `test_dual_control_counts_people_not_entries`,
`test_a_tenants_thing_must_name_its_tenant`, `test_a_machine_reads_nothing_of_anyone_elses`.

`system_authz_test.rego` (the engine's interface, 04 §4.5): `test_the_decision_is_served`,
`test_the_bundle_description_is_served`, `test_health_and_metrics_are_served`, `test_nothing_is_written`,
`test_nothing_else_is_read`, `test_an_input_without_a_method_or_path_is_refused`.

### Tests

`aep/tests/unit/test_policy_input.py`: `test_every_key_present_with_nulls`;
`test_arguments_summary_contains_only_declared_fields`; `test_input_hash_is_canonical_and_stable`;
`test_actor_chain_is_copied_not_shared`; `test_subject_operator_only_for_operator_tenant`;
`test_input_holds_no_message_text_or_arguments_beyond_summary` (a sentinel in the request text and in an
undeclared argument appears nowhere in the input); `test_subject_client_id_is_the_client_for_a_machine_and_null_for_a_person`.

`aep/tests/unit/test_policy_input.py` also: `test_a_check_asks_the_same_question_and_keeps_nothing`.

`aep/tests/unit/test_static_pdp.py`: one case per reason code, the inputs that are not whole included;
`test_refused_outside_test_env`; `test_an_absent_key_is_not_a_null_one`; `test_a_pack_is_read_only_for_its_own_resources`;
`test_known_actions_are_the_contracts` (the actions of the table in 02 §12.3 are the static engine's known
actions); `test_the_static_engine_answers_every_generated_input`;
`test_the_generated_inputs_hold_the_reviewers_two_divergences` (an acting agent without
`allowed_capabilities`, `approver_ids` as a string).

`aep/tests/unit/test_policy_denied_guard.py`: the literal `"policy.denied"` only in the modules listed, each with
its reason (the engine's refusal; a second line behind a stored decision; the registry lifecycle's refusals,
which write their own event; the catalogue).

`aep/tests/unit/test_policy_denials.py`: `test_a_repeated_denial_is_folded` (60 identical denials → one record
and one event at once, one more event with `repeats = 59` when the window closes),
`test_a_different_resource_or_reason_is_its_own_key`, `test_an_allow_is_never_folded`,
`test_folded_denials_are_written_at_shutdown`, `test_beyond_the_key_limit_denials_fold_by_tenant_action_and_reasons`,
`test_a_failed_closing_event_is_counted` — on the injected clock, no real sleep.

`aep/tests/unit/test_policy_check_guard.py`: `.check(` on the policy service only from
`aep/api/routers/capabilities.py` (the packs-directory guard's style; its docstring names the two that will join).

`aep/tests/unit/test_policy_revision.py`: `test_revision_is_served_without_asking_the_engine_once_read` (a meta
source that counts its calls and then fails: many concurrent `revision()` calls make none),
`test_a_cold_start_burst_asks_once`.

`aep/tests/unit/test_policy_bundle.py`: `authz.rego` is 04 §4.3 verbatim and `system_authz.rego` 04 §4.5;
the build runs the platform's tests and serves none; the SF9 structure over real
`opa parse` ASTs (the deny and require_approval forms among them); `test_the_allow_list_is_pinned`; the
capabilities file; the 30-second timeout and the Docker pull's own; the build and its swap; migration 0004
verbatim.

`aep/tests/integration/test_policy_opa.py` (real OPA):

| Case | Asserts |
|---|---|
| `test_allow_roundtrip` | Decision parsed; revision equals `meta.rego` |
| `test_policy_fail_closed` | Parametrised over the six failure modes above → `policy.unavailable` each time |
| `test_decision_is_stored_with_input_hash` | Row exists; the stored `input` hashes to `input_hash` |
| `test_input_not_stored_when_retention_is_zero` | |
| `test_check_stores_nothing` | `check`: no `policy_decisions` row, no `policy.evaluated` event, `aep_policy_checks_total` counted |
| `test_listing_capabilities_stores_no_decision` | `GET /v1/capabilities` (three users) and `GET /v1/agents`: no row, no audit event; `GET /v1/capabilities/{id}` stores one |
| `test_platform_denial_is_recorded_like_any_other` | `record_platform_denial` → a row with the reason and an audit event |
| `test_service_identity_is_refused_administration_with_its_reason` | S72, through HTTP with the engine: `kb-sync-acme`, given bindings of the administrative permissions written straight into the database, calls the binding, settings and held-change endpoints → `403 policy.denied` whose stored decision has `service.not_permitted` — one row per action, the second route of an action folded into the first (the kill switch and approval halves of S72 are asserted where those endpoints arrive: WP-7.4 and WP-5.1) |
| `test_probing_unknown_ids_writes_nothing` | Sixty `404`s for unknown request and conversation ids (read, messages, delete): no decision, no audit event |
| `test_repeated_refusals_on_an_admin_route_write_one_row` | Sixty refused reads of the bindings as alice: one row and one `policy.evaluated` event at once; after the window one more event with the first decision's id and `repeats = 59` |
| `test_denial_is_audited_and_allow_is_not` | |
| `test_static_and_opa_agree` | A table of ≥ 40 whole inputs, among them one allow and one denial for each of `quality.review`, `quality.read` and `request.inspect` and a case for every rule, gives identical `allow`, `reasons`, the whole approval obligation and `require_confirmation.required` from both implementations; inputs that are not whole (raw documents) are denied by both with `input.invalid`, OPA's reasons holding the static's |
| `test_static_and_opa_agree_on_generated_inputs` | 1,200 documents from a fixed seed, fields drawn from pools of the values the rules compare — a null tenant on a tenant's action, duplicate approvers under dual control, machines holding `platform.audit.read` among them — about one in ten not whole (a key or section removed, a fact mistyped, an unknown action, a malformed acting agent or approval): the same comparison; a difference prints the document. Against the rules before the shape checks it finds 39 differences, among them both the review's divergences |
| `test_revision_change_is_recorded` | Rebuild the bundle → new row in `control.policy_bundles`; `ctx.policy_revision` changes |
| `test_activation_blocked_without_pack_policy_in_bundle` | |

`aep/tests/integration/test_pack_policies.py` (the real OPA command line): `test_allow_list_is_within_the_engine`;
`test_a_builtin_off_the_list_is_refused` (parametrised: `time.now_ns`, `rand.intn`, `uuid.rfc4122`, `opa.runtime`,
`http.send`, `print`, `trace`, `net.lookup_ip_addr`, `crypto.sha256`, `io.jwt.decode`), the same in a tests file,
a computed deny name, a `require_approval := false if …` rule, the sample pack passing; and
`test_a_pack_rule_in_error_stops_only_its_own_pack` (a rule that passes SF9 and errors at evaluation, in a
bundle staged in a temporary directory and evaluated with `opa eval`: another pack's capability and an
administrative decision are answered, its own capability is an engine error).

`aep/tests/integration/test_requests_api.py` also: `test_an_auditor_cannot_read_anothers_request_or_conversation`
(`404` each, stored `owner.mismatch`; the messages' refusal folded into the conversation's) and
`test_a_tenant_admin_cannot_delete_anothers_conversation` (`404`, the conversation still there, stored
`owner.mismatch`; an unknown id stores nothing).

`aep/tests/integration/test_administration.py` also: `test_a_self_approval_is_on_record`,
`test_a_non_requesters_cancel_is_on_record`, `test_an_operator_permission_asked_for_from_outside_is_on_record`
(the suppression in globex of its seeded `role:platform_admin` binding of `platform.killswitch`) — each a stored
denial with one `policy.evaluated` event — and `test_switching_a_pack_of_a_tenant_that_does_not_exist_is_404`
(enabling and disabling, no decision).

`aep/tests/integration/test_engine_interface.py` and, on the stack, `tests/e2e/test_stack_smoke.py`:
`test_the_engine_refuses_writes` — a policy PUT, data PUT and PATCH, a policy DELETE, the list of policies,
`/v1/data`, `/v1/data/aep/authz/allow` and `POST /v1/query` → `401` each; the decision, the bundle's
description, health and metrics → `200`.

`aep/tests/security/test_pack_policy_cannot_allow.py` (S22): pack defining `allow` → SF9; wrong package → SF9;
`http.send` (off the allow-list, refused by the engine) → SF9, in the policy and in a test; import of
`data.aep.authz` → SF9; a valid pack with an empty `deny` changes no decision; a pack that tries to `allow`,
copied past the validator, allows nothing.

`aep/tests/security/test_policy_unavailable_http.py` (S21): with the decision point unreachable,
`GET /v1/capabilities` → `503 policy.unavailable`; `GET /v1/health/ready` → `503` naming `policy`.

### Acceptance

```bash
make aep-policies                                  # builds aep/policies/build and runs opa test: all pass
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_policy_input.py \
  tests/unit/test_static_pdp.py tests/integration/test_policy_opa.py \
  tests/security/test_pack_policy_cannot_allow.py tests/security/test_policy_unavailable_http.py
make aep-up
curl -fsS localhost:8181/v1/data/aep/meta/revision                       # {"result":"2026-…"}
curl -fsS -H "Authorization: Bearer $(make -s aep-token USER=alice)" localhost:8100/v1/capabilities \
  | python -c "import json,sys; print(len(json.load(sys.stdin)))"         # still 1 (weather)
```

### Out of scope

The tool gateway, approvals records, taint propagation (the rules exist; nothing sets taint yet), signed bundles.

### Pitfalls

- OPA 1.x uses Rego v1 by default: `if` and `contains` are required keywords; do not add `import rego.v1`.
- Never cache a decision. Approval state and time are inputs; only permission resolution is cached.
- `data.aep.packs` does not exist until a pack ships a policy. The baseline's `some … in packs` handles an
  undefined reference; a test proves the bundle with zero pack policies still allows.
- Do not put whole arguments in the input. Only `policyArguments` fields. The input is now stored for thirty
  days: anything that should not be kept that long must not be in it.
- `object.keys` returns a set in Rego v1; `admin_actions` is a set union. `opa check --strict` will reject an
  unused helper — every set defined in 04 §4.3 is used by a rule.

### As built

Decisions a later work package must know:

- **What a caller is told** (02 §12.4, reconciled with WP-1.5): `require` raises `policy.denied` with
  `details = {"decision_id", "reason"}`; `decision_id` stays on the server (`aep.api.errors` publishes only
  `reason`, `cause`, `problems`, `fields`), and `reason` is a *public* code chosen by
  `aep.policies.service.public_reason` — `service.not_permitted` > `scope.operator_only` > `permission` (for
  `permission.missing`) > `change.self` > `change.not_requester` > `lock.self` > `baseline.self_approval` >
  `permission`. The engine's codes are stored with the decision, never sent. A route whose WP-1.5 check was a
  single "is this an operator?" passes `refused_as="scope.operator_only"`. Foreign ids stay `404`: the
  repository filters and `acted_on_tenant` run before any decision.
- **Machines on administrative routes**: `machine_refusal(action)` (a route dependency, where `refuse_service`
  was) asks the engine for the route's action on the caller's own tenant, for a service subject only, before
  anything is read: the stored decision carries `service.not_permitted`. `GET /v1/admin/changes` and
  `GET /v1/admin/changes/{id}` ask `admin_change.read` (02 §12.3: open to a person, refused to a machine).
  Persons are decided after the tenant is resolved, with the action of the tenant
  acted on — `tenants.manage` for an operator on a route marked *operator*, the tenant's action otherwise
  (`aep.api.deps.tenant_action`).
- **Every decision is recorded in the subject's tenant** (`runtime.policy_decisions`, 03 §6), the resource's
  tenant being in `input` — every allow, and the first denial of a key. A list is filtered by checks, which
  record nothing (`PolicyService.check`, 02 §12.5): listing capabilities or agents writes no row and no audit
  event.
- **Repeated denials are folded** by `aep.policies.denials.DenialFolder`, a sibling of `aep.auth.denials`
  rather than a generalisation of it: the first event of a key is written here in the request with its stored
  decision, there after the response, and `policies` does not import `auth`. Key: tenant, subject, action,
  resource type and id, reasons. A repeat within 60 s writes nothing in the request — counted in
  `aep_policy_decisions_total` and `aep_policy_denied_repeats_total{action}`, logged, answered with the first
  decision's id; the lifespan's supervised writer writes the closing `policy.evaluated` (`details.decision_id`,
  `details.repeats`) when the window closes or at shutdown. Beyond 1,000 open keys a denial folds by (tenant,
  action, reasons), and that closing event names no subject. `aep_policy_denied_audit_dropped_total` /
  `_failed_total` count a closing event not written. An allow is never folded. `static_policy` in the unit
  tests folds only when given a folder.
- **Owner reads and the delete** (`GET /v1/requests/{id}`, `GET /v1/conversations/{id}` and its messages,
  `DELETE /v1/conversations/{id}`): the owner's row, else the tenant's row of that id read only so that the
  decision names whose it is (`request.read` / `conversation.read` / `conversation.delete`, owner as
  `owner_id`); an id that names nothing in the tenant is `404` with no decision; anything but `allow` is `404`,
  and nothing is read or deleted before the decision. These actions are the owner's and nobody else's — an
  auditor, a tenant admin included.
- **Every `policy.denied` has a record behind it** (02 §12.5). The raise sites, and what is behind each:
  `aep.policies.service.denied` — the engine's refusal, stored; `policies/changes.py` — `machine_refused`
  behind the route's stored machine decision, `change.self` / `change.not_requester` behind the stored
  `admin_change.decide` / `.cancel` (asked first now), the operator-permission refusal behind the stored
  `tenants.manage` (asked first now), the operator queue behind the route's stored `tenants.manage`;
  `auth/locks.py` `lock.self` behind the route's stored `subjects.lock` / `subjects.unlock` (the engine's
  `lock.self`), its database copy on a race behind the same; `registry/lifecycle.py` — the moves' own checks,
  audited by `transition` on every refused move, the API's included (`move_to_validated` is the installer's
  own move and is not refused to it). One path has neither: the break-glass command line
  (`aep subjects lock|unlock`) calls the lock service with no subject for the engine to decide about, so its
  `lock.self` refusal is printed and not recorded.
- **Switching a pack for a tenant that does not exist** is `404` to an operator, enabling or disabling, before
  anything is asked (disabling answered 200).
- **`knowledge_resource`** takes a required `tenant_id`: the tenant whose documents are written or reviewed
  (`knowledge.write`, `knowledge.review` — a tenant's thing names its tenant, 04 §4.3), `None` for
  `knowledge.read`.
- **Policy input defaults**: `resource.residency` is `"any"` unless the resource is a capability or tool (a
  `null` would read as a residency violation in a tenant pinned to one); a capability's `tenant_id` is `null`
  (a global definition). `subject.permissions` is resolved again by `PolicyService` from the subject's
  principals — a context claiming more is not believed.
- **Bundle**: `aep policies build` reads every pack directory under `--packs-dir` that ships
  `policies/policy.rego` (04 §4.2: the bundle holds every pack in the packs directory), holds each pack's
  policy and tests to SF9 (structure, then `opa check --strict` and `opa test` with the allow-list's
  capabilities file, 30 s a run), copies only `policy.rego` and the platform's rules (no test file is served,
  04 §4.5 — a test package in the engine would be evaluated and reachable), writes `meta.rego` with `revision`,
  `content_hash` (of the served files), `sources` and `pack_policies`, runs `opa check --strict` on the bundle
  and `opa check --strict` and `opa test` on a copy of it beside the platform's tests, then swaps the files
  into `build/` one by one (`meta.rego` last) — `build/` itself is OPA's bind mount and is never replaced.
  `aep policies test` is how the tests are run (CI's `opa test policies/build` is gone). `OpaCli` uses `opa` from `PATH` or `docker run --rm --network none` of the pinned image (which it
  first makes sure is on the host, with 180 s for a pull, so the pull is not charged to a run's 30 s); each
  Docker run is a named container limited to 512 MB, one CPU and 128 processes, killed when its run times
  out, and a timed-out run is tried once more (a stalled container runtime, far more often than a slow policy).
- **SF9's allow-list** is written once, in `aep.policies.bundle.PACK_BUILTINS`, by the categories of 04 §4.4
  (plus `assign`, `eq`, `internal.member_2` and `internal.member_3`, which `:=`, `=` and `in` compile to);
  `test_the_allow_list_is_pinned` pins it and `test_allow_list_is_within_the_engine` reports a name the engine
  no longer offers. `require_approval := true if …` is accepted with `require_approval if …`: the parser gives
  both the same value, and the rule is about values. `default require_approval := false` is allowed, not
  required.
- **The baseline denies an input that is not whole** (`input.invalid`, `action.unknown`, 04 §4.3). The static
  engine answers such an input with those codes alone and evaluates nothing else; OPA evaluates the other
  rules too, so the parity tests ask that both deny, both carry `input.invalid`, and OPA's reasons hold the
  static's.
- **Release policy hash**: `control.domain_pack_releases.policy_hash` (added by 0004, 03 §6), written at
  submission; the lifecycle refuses `active` (anyone, the autoload included) with `409 conflict.state`,
  `reason activation_preconditions`, `unmet ["pack_policy_not_in_bundle"]` unless the running bundle's
  `pack_policies` holds it. The seed waits up to 30 s for OPA's `/health` and that hash **before the
  autoload** (activation needs it, not only enabling).
- **Readiness** has a second check, `policy` (`pdp.revision()`); `get_ctx` stamps the watcher's revision, and a
  process that never read one answers `503 policy.unavailable` on every authenticated route. Once a revision
  has been read, `PolicyRevisionWatcher.revision()` returns it without asking the engine — the supervised
  30-second loop refreshes it — so an engine outage never queues requests behind one lock; only a process
  that has never read one asks on demand, one caller at a time, and a failed on-demand read is remembered for
  one second, so a burst at start-up asks once.
- **The sample pack is 1.1.0**, it and every item (provisional): its policy file is new content, and a
  database that registered `sample_pack 1.0.0` refuses changed content at that version (`version_exists`,
  "raise `metadata.version`"). The autoload installs 1.1.0 beside it and activation deprecates 1.0.0. The
  alternative — keep 1.0.0 and reset the development database — was not taken: it destroys local state.

---

## WP-3.2 — Tool gateway

**Goal.** The thirteen-step pipeline that every tool call goes through, with the Python and HTTP adapters,
egress control, rate limiting, idempotency and redaction.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-3.1
**Read first.** 02 §11 (all), §4.2, §3.10; 05 §9; 04 §8, §9.2, §9.5; 03 §6, §7 (`task_outputs`); 08 §5.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Dev: `respx` (if not already present) |
| `aep/migrations/versions/0005_tool_executions.py` | `runtime.tool_executions` with both partial unique indexes; `runtime.task_outputs` exactly as 03 §7 has it, the `contained` column and its constraint included (WP-6.9 fills it and adds no migration) and the `request_id text` column (nullable) with an index on `(tenant_id, request_id)` — the invoker sets it on every output it stores for a request, WP-3.3 — and the `evidence jsonb` column (nullable: what an executor hands back beside its output, 05 §8; WP-3.3 defines `CapabilityResult.evidence` and stores it, WP-6.2 is the first to return one). Use `rls()` for each (neither is granted to the export role, so no `auditor_read`), add both to `TENANT_DATA_MAP`, and end with `apply_grants()` |
| `aep/src/aep/common/redaction.py` | `redact(value, *, field_paths=(), patterns=GLOBAL_PATTERNS) -> RedactionResult` (04 §9.2) |
| `aep/src/aep/common/secrets.py` | `SecretResolver` protocol; `EnvSecretResolver`, `FileSecretResolver`; `parse_secret_ref("secret://scope/name")` |
| `aep/src/aep/common/ports.py` | `ApprovalVerifier` (`verify`, `confirmation_state` — 02 §13.3) and `TransactionTokenIssuer` protocols, with `NoApprovalsVerifier` and `UnconfiguredTokenIssuer` |
| `aep/src/aep/common/approvals.py` | Add `VerifiedRecord` (the file and `ApprovalContext` exist from WP-3.1) |
| `aep/src/aep/common/tools.py` | `ToolCall`, `ToolResult` (02 §11.3–§11.4). In `common`, because the `ApprovalVerifier` port in `aep.common.ports` names `ToolCall` and `common` may import nothing above it; `aep/src/aep/tools/models.py` re-exports both |
| `aep/src/aep/tools/idempotency.py` | `derive_idempotency_key` (02 §11.5) |
| `aep/src/aep/tools/gateway.py` | `ToolGateway.execute(call, ctx)` |
| `aep/src/aep/tools/gateway.py` (input and output validation) | Arguments (step 2) and output (step 11) are validated with `aep.common.schemas.PackSchemaValidator`, never the stock `jsonschema` validator: a pack schema's `pattern` runs on RE2, so no pack can stall the gateway |
| `aep/src/aep/tools/context.py` | `PlatformToolContext` — the concrete `ToolContext` |
| `aep/src/aep/tools/adapters/base.py` | `ToolAdapter` protocol: `async def run(tool, arguments, tool_ctx) -> dict[str, JsonValue]` |
| `aep/src/aep/tools/adapters/python.py` | Add `run` to the adapter from WP-1.4 |
| `aep/src/aep/tools/adapters/http.py` | The declarative HTTP adapter |
| `aep/src/aep/tools/egress.py` | `build_egress_client(allowed_hosts, *, hosts, deadline, max_bytes, proxy, side_effect=False, follow_redirects=True, credential_headers=())` — `hosts` is the deployment's host lists (`Settings`), required |
| `aep/src/aep/tools/ratelimit.py` | `ToolRateLimiter` (Valkey token bucket; fails open) |
| `aep/src/aep/storage/repositories/tool_executions.py` | Insert `running` (with stale take-over), finish, find succeeded, count attempts, latest row for a key, settle the `unknown` rows of a key |
| `aep/src/aep/storage/repositories/outputs.py` | `OutputStore.put(...) -> output_ref`, `.get(ref, tenant_id)`; payloads over 1 MiB go to `AEP_OBJECT_STORE_URL` |
| `aep/tests/fixtures/testing_pack/` | A trusted test-only pack: `testing.echo`, `testing.flaky`, `testing.malformed`, `testing.slow`, `testing.write`, `testing.write_slow`, `testing.http_get` |
| `aep/tests/support/spies.py` | `ToolSpy` — records entries into test tools so "the tool was never called" is assertable |

### Specification notes

- Implement the steps of 02 §11.4 **in order**, as thirteen clearly separated private methods, and follow the
  recording rules beneath that table exactly.
- **Steps 3–4** evaluate `tool.execute` with `tool_resource(tool, capability)`, the actor chain extended by
  `Actor(type="tool", …)`, the run's taint, `compensation = call.compensation`, and what the
  `ApprovalVerifier` reports: with `call.approval_id` set, `verify(...)` gives the `ApprovalContext` (or none,
  for a confirmation-only record) and `confirmation = "given"`; without a record of its own,
  `confirmation_state(call.workflow_id, call.task_id, ctx)` gives `"inherited"` or `"none"`. The gateway never
  takes a confirmation state from its caller.
- **Step 5.** If the decision carries `require_approval.required` **or** `require_confirmation.required`, the
  call is refused with `approval.required`. Until WP-5.1 the container wires `NoApprovalsVerifier`, whose
  `verify` raises `approval.required` for any id and whose `confirmation_state` is always `"none"` — so a
  tool that needs approval, and a write whose request came from a sentence, **cannot run** in this build. That
  is the intended, fail-closed behaviour; do not add a bypass for tests. Test tools that must run are tier
  R0–R2 without the approval setting, called with a context whose `origin` is `"invoke"` —
  `make_ctx(user, origin="invoke")` is the helper's default for exactly this reason, and a test of the
  confirmation rule passes `origin="text"` explicitly.
- **`ToolCall.compensation`** is passed to policy as `context.compensation`. Nothing in this work package sets
  it to true; the engines do, for `undo_` tasks only (WP-5.3). `test_compensation_flag_reaches_policy_input`
  asserts the pass-through and nothing more.
- **Step 6.** A `succeeded` row for the key returns its stored output with `status = deduplicated`, inserts a
  `deduplicated` row and audits it.
- **Step 7.** Before the rate limit, `current_budget().count_tool_call()` raises `budget.exhausted` past
  `max_tool_calls`.
- **Step 9 — credentials.** Modes in this work package: `none` and `api_key` (header from the manifest, value
  from the `SecretResolver`). `oauth_client_credentials` and `transaction_token` arrive in WP-5.4; until then
  the adapter raises `tool.upstream_unavailable` for them. `ToolContext.secret(name)` resolves only names the
  tool manifest declares.
- **Secret references.** `secret://<scope>/<name>` → environment variable
  `AEP_SECRET_<SCOPE>_<NAME>` (upper-cased, non-alphanumerics to `_`) for the `env` backend; file
  `<dir>/<scope>/<name>` for the `file` backend. A missing secret is `tool.upstream_unavailable`; the name, never
  the value, is logged.
- **Step 10.** `async with asyncio.timeout(min(tool.timeoutSeconds, seconds until ctx deadline))`. Exceptions:
  `ToolError` → its code; `TimeoutError` → `tool.timeout`; `httpx.TransportError` → `tool.upstream_unavailable`;
  `EgressDenied` → `tool.egress_denied`; anything else → `tool.upstream_error` with a fixed message and the
  exception **class name** in details.
  **For a tool with `sideEffect: true` the outcome of an unanswered call is unknown, not failed** (02 §11.7):
  `TimeoutError`, a `ToolError` with code `tool.timeout`, a raw `httpx.TransportError` and "anything else" all
  become `tool.outcome_unknown`, the row ends `unknown` (not `timeout` or `failed`) and audit
  `tool.outcome_unknown` is written in that transaction. `tool.upstream_unavailable` raised by the egress
  client (nothing was sent), `EgressDenied` and every other `ToolError` keep their meaning. When any attempt
  for a key gets a definite answer — success or a definite failure — the earlier `unknown` rows of that key
  are set to `timeout` with `resolution = 'replayed'` in the same transaction. There are two orders, and
  each is handled the same way (02 §11.4): whichever of the late answer and the replay finishes second closes
  its own row as `timeout` with `resolution = 'replayed'`, never as a second `succeeded`, and returns the
  winner's output. (a) The late answer belongs to a row already marked `unknown` and another row for the key is
  `succeeded` → the late row finishes `timeout`/`replayed`
  (`test_late_answer_after_replay_does_not_make_a_second_success`). (b) The replay — or a settlement, WP-5.6 —
  finishes after the late answer made its own row `succeeded`: its update meets the partial unique index
  `tool_executions_succeeded_once` (03 §6); translate that violation, do not let it propagate: close the
  replay's row `timeout`/`replayed` and return the winner's output as `deduplicated`
  (`test_replay_finishing_after_late_answer_returns_winners_output`). Retrying, looking the action up
  and resolving by hand are not this work package (WP-5.6); here the gateway only tells the truth about what
  it knows.
- **Step 11.** Validate against the output schema. On failure the output is discarded — not stored, not logged.
- **Step 12.** `OutputStore.put` with the tool's classification, `tainted = (outputTrust == "untrusted")`, and
  `expires_at` from tenant retention.
- **Redaction.** `args_redacted` = `redact(arguments, field_paths=tool.redaction.inputFields)`; `args_hash` is
  the hash of the **unredacted** canonical arguments. Global patterns: private-key headers, `sk-`/`pk-` style
  keys, bearer tokens, AWS access keys, e-mail addresses, 13–19-digit card numbers passing Luhn. A redacted
  value becomes `[REDACTED:<kind>]`.
- **HTTP adapter.** Build the URL from `urlTemplate` with `urllib.parse.quote(value, safe="")` for path
  placeholders; `query`, `headers` and a JSON `body` are templates over arguments with whole-value
  substitution only (no string concatenation). Send `Idempotency-Key` when the tool declares support. Map the
  response: 2xx → apply `responseMapping` (RFC 6901 JSON pointers; with no mapping the body is the output);
  404 → `tool.entity_not_found`; 409 and 422 → `tool.business_rule`; 429 → `tool.rate_limited`; other 4xx →
  `tool.upstream_error`; 5xx → `tool.upstream_unavailable` for a read-only tool and `tool.outcome_unknown`
  for a side-effecting one. Upstream body text never enters an error message.
- **Egress client.** A custom `httpx.AsyncBaseTransport` wrapping the real one. For every request, including
  each redirect hop (`follow_redirects=True`, at most 3): the host must be admitted by an entry of
  `allowedHosts` — an exact name or a `*.suffix` pattern, case-insensitive, matched by
  `aep.common.hosts.host_matches` before anything is resolved; resolve it with `loop.getaddrinfo` and apply
  the address table of 05 §9 to **every** address of the answer: link-local, metadata, unspecified,
  multicast and reserved addresses are refused for every host; loopback, private, shared and unique-local
  ones are refused unless the host is internal (`is_internal(host, settings)` — the client is built with
  the deployment's host lists, a required argument); connect to the **resolved address** so a second DNS
  answer cannot differ (set the `Host` header and SNI from the original name); stream the body and abort
  past `max_bytes`. A hop to another origin is sent without `Authorization`, `Proxy-Authorization`,
  `Cookie` and the connector's credential header (the client is told its name). With
  `AEP_EGRESS_PROXY_URL` set, send through the proxy after the same checks.
  `follow_redirects=False` makes any 3xx an error (`tool.upstream_error`) — the notification webhook uses it
  (WP-5.7). With `side_effect=True` the transport tracks whether the request was written: `httpx.ConnectError`,
  `ConnectTimeout` and a name-resolution failure raise `ToolError("tool.upstream_unavailable")`; `ReadTimeout`,
  `WriteTimeout`, `ReadError`, `RemoteProtocolError` and any failure after the first byte of the request was
  sent raise `ToolError("tool.outcome_unknown")`. With the default `False` the client behaves as before.
- **Rate limiter.** Key `cache.key(tenant_id, "toolrate", tool_id)`, capacity and refill from
  `rateLimit.perTenantPerMinute`, one Lua script.

`testing_pack` tools:

| Tool | Behaviour |
|---|---|
| `testing.echo` | Returns its input. R0. |
| `testing.flaky` | Fails with the code in `args.fail_code` for the first `args.fail_times` calls per idempotency key, then succeeds. `transient-only`. |
| `testing.malformed` | Returns `{"unexpected": "LEAK-MARKER-7"}`, violating its output schema |
| `testing.slow` | Sleeps `args.seconds` with `asyncio.sleep`; `timeoutSeconds: 1` |
| `testing.write` | `sideEffect: true`, tier R2, `idempotent: true` with `idempotency: { supported: true }` (rule SF26 asks how); appends to a module-level list a test can inspect and reset |
| `testing.write_slow` | `sideEffect: true`, tier R2, `idempotent: true` with `idempotency: { supported: true }`; appends to the same list, then sleeps `args.seconds`; `timeoutSeconds: 1` — a write that happens and is not answered |
| `testing.http_get` | Declarative HTTP tool against a host the test supplies, with `responseMapping` |

Each tool has a routable capability of the same name with `.run` appended (`testing.flaky.run`, …), a permission
`testing.use` bound to `role:employee`, and schemas — so later work packages can reach them through
`invoke` and through plans. The pack also carries the routing suite that rule SF14 requires.

### Tests

`aep/tests/unit/test_redaction.py`: one case per global pattern; `test_field_paths_nested_and_arrays`;
`test_report_lists_fields_not_values`; `test_luhn_reduces_false_positives`.

`aep/tests/unit/test_idempotency_key.py`: `test_stable_for_same_inputs`; `test_changes_with_any_argument`;
`test_key_order_irrelevant`; `test_format`.

`aep/tests/unit/test_egress.py` (transport-level, no network): `test_allowed_host_passes`;
`test_other_host_denied`; `test_redirect_to_other_host_denied`; `test_metadata_address_denied`
(`169.254.169.254`); `test_private_address_denied_unless_internal` (a listed outside host that resolves to
`10.0.0.5`, `127.0.0.1`, `100.64.0.1` or `fd00::1` is refused; the same answers for a host on
`AEP_INTERNAL_HOSTS` or `AEP_FIRST_PARTY_HOSTS` pass); `test_metadata_address_denied_for_internal_host`
(link-local, `fd00:ec2::254` and `100.100.100.200` are refused even then, and when only one address of
several is one); `test_wildcard_entry_admits_hosts_below_the_suffix` (`*.example.org` admits
`a.example.org` and `a.b.example.org`, not `example.org` and not `badexample.org`);
`test_credentials_are_not_sent_to_another_origin` (a redirect from one listed host to another arrives
without `Authorization`, `Cookie` and the connector's header; a redirect within the origin keeps them);
`test_dns_rebinding_uses_first_resolution`;
`test_response_over_cap_aborted` (S19); and, for a client built with `side_effect=True`:
`test_write_connect_error_is_upstream_unavailable`; `test_write_read_timeout_is_outcome_unknown`;
`test_write_connection_lost_after_send_is_outcome_unknown`; `test_write_5xx_is_outcome_unknown`;
`test_write_4xx_is_a_definite_answer`; `test_read_failures_are_unchanged`.

`aep/tests/unit/test_http_adapter.py` (`respx`): `test_path_values_are_encoded` (`"../admin"` stays one
segment); `test_host_cannot_come_from_argument`; `test_response_mapping`; one case per status mapping;
`test_idempotency_header_sent`; `test_upstream_text_not_in_error`.

`aep/tests/integration/test_tool_gateway.py`:

| Case | Asserts |
|---|---|
| `test_happy_path_records_everything` | Row `succeeded`; output stored and referenced; audit `tool.executed` success |
| `test_unregistered_tool` | `tool.not_registered`; no row |
| `test_suspended_tool_is_unavailable_not_an_internal_error` | A tool whose registry status is `suspended` → `capability.unavailable` (02 §11.4 step 1); no row; `ToolSpy` empty |
| `test_input_invalid` | `tool.input_invalid`; tool not entered |
| `test_gateway_denies_before_execution` | Caller without the permission → `policy.denied`; `ToolSpy` empty; row `denied`; audit outcome `denied` |
| `test_approval_required_cannot_run` | Tenant with `r2_requires_approval`, `testing.write` → `approval.required`; spy empty |
| `test_text_origin_write_cannot_run_without_confirmation` | `testing.write` with `origin="text"` → `approval.required`; spy empty; the same call with `origin="invoke"` runs |
| `test_never_mode_capability_runs_from_text` | A capability with `confirmation.mode: never` over `testing.write`, `origin="text"` → runs: the tool resource carries the capability's mode |
| `test_compensation_flag_reaches_policy_input` | |
| `test_duplicate_key_returns_deduplicated` | Second call does not enter the tool |
| `test_concurrent_same_key_runs_once` | Two concurrent calls: one succeeds, one `conflict.state` or `deduplicated`; spy has one entry |
| `test_stale_running_row_is_taken_over` | A `running` row of a read-only tool older than timeout + 30 s is marked `timeout`; the new attempt runs |
| `test_timeout` | `testing.slow` → `tool.timeout`; row `timeout` |
| `test_write_timeout_is_unknown_not_failed` | `testing.write_slow` → `tool.outcome_unknown`; row `unknown`; audit `tool.outcome_unknown`; the list has one entry |
| `test_write_unexpected_exception_is_unknown` | A side-effecting tool raising `RuntimeError` → row `unknown`; the same from a read-only tool → `tool.upstream_error`, row `failed` |
| `test_stale_running_row_of_a_write_becomes_unknown` | A `running` row of `testing.write` older than timeout + 30 s is marked `unknown`; the new attempt runs |
| `test_replay_finishing_after_late_answer_returns_winners_output` | The unknown row's late answer is completed first (`succeeded`); the replay then finishes → its row is `timeout` with `resolution = 'replayed'`, the result is `deduplicated` with the winner's output, exactly one `succeeded` row, no unique-violation reaches the caller |
| `test_definite_answer_settles_earlier_unknown_rows` | After `test_write_timeout…`, a second call with the same key succeeds → the first row is `timeout` with `resolution = replayed`; exactly one `succeeded` row |
| `test_malformed_output` | `tool.output_invalid`; row `failed`; `LEAK-MARKER-7` appears in no row, log line or audit detail (T11, S20) |
| `test_schema_pattern_cannot_stall_the_gateway` | A tool whose input schema has `^(a+)+$` and a call with 5,000 `a` and a `b` returns `tool.input_invalid` in under a second; the same for an output schema |
| `test_unknown_exception_is_upstream_error_without_message` | |
| `test_rate_limited` · `test_rate_limiter_fails_open` | |
| `test_tool_call_budget` | 21st call in one scope → `budget.exhausted` |
| `test_arguments_redacted_in_row` | Declared field and a secret-shaped value both replaced |
| `test_secret_only_if_declared` | Undeclared name raises; value never logged |
| `test_untrusted_output_is_tainted` | |
| `test_audit_failure_fails_side_effecting_call` | Audit insert forced to fail → call fails, row not `succeeded` |
| `test_attempts_increment_for_same_key` | |

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_redaction.py tests/unit/test_idempotency_key.py \
  tests/unit/test_egress.py tests/unit/test_http_adapter.py tests/integration/test_tool_gateway.py
AEP_ENV=dev uv run aep registry validate tests/fixtures/testing_pack
```

### Out of scope

Approval records and verification (WP-5.1), transaction tokens and OAuth client credentials (WP-5.4), the MCP
adapter (WP-8.3), retry (the orchestrator's — WP-3.3 and WP-4.2), telemetry spans (WP-7.1).

### Pitfalls

- Do not hold a database transaction open across the tool call. Insert `running`, commit, execute, then finish
  in a second transaction.
- `asyncio.timeout` cancels the task; a tool that swallows `CancelledError` defeats it. The SDK documentation
  says not to; the gateway additionally bounds the await.
- The partial unique indexes are the guarantee. Catch the unique-violation and translate it; do not pre-check
  with a `select` and assume.
- `testing_pack` is loaded only by tests. It must never appear in `AEP_PACKS_AUTOLOAD`.

### As built

Decisions a later work package must know:

- **Wiring is WP-3.3's.** `ToolGateway(engines, registry, policy, approvals, rate_limiter, outputs, audit,
  adapters, secrets, tokens, settings, clock, …)` is built by tests from the container's parts; nothing in the
  container builds it yet. The caller opens the `budget_scope` (step 7 calls `current_budget()`). `session`
  (default `tenant_session`) is a seam for the unit tests of the pipeline, not a second way to reach the
  database.
- **Step 1 binds the tool to its capability**: the capability's `toolRef` must be `<tool_id>@<major>` of the
  call, else `tool.not_registered` (`reason not_the_capabilitys_tool`) — a capability's modes decide only for
  its own tool. A tool that is stopped is `capability.unavailable`; a tool whose implementation type has no
  adapter in this build (`mcp`, `semantic`) is `capability.unavailable` (`adapter_not_available`).
- **Steps 1–2 leave no row** and count `aep_tool_executions_total{status="caller_error"}`. Step 2 also refuses
  arguments that have no canonical JSON or that jsonb cannot hold (a NUL, a lone surrogate, a number that is
  not finite): `tool.input_invalid`.
- **Nothing but a `PlatformError` leaves before the tool is entered.** A database that cannot be reached at
  steps 1–8 is `internal.error` (`reason storage_unavailable`, `stage pre_call`), any other defect
  `internal.error` with its class name; logged by class name, no row. After the `running` row exists the
  endings below apply.
- **A key names one action of one run** (02 §11.4): at step 6, and again at step 8 in the transaction that
  inserts the `running` row, a key with a row for another tool, capability, `args_hash` or run — the
  `workflow_id` when the call has one, else the request — is `conflict.state` (`idempotency_key_reused`),
  a caller error with no row. A retry, a late answer and a take-over are the same run; WP-3.3 and the engine
  must keep the `request_id` (or the `workflow_id`) of the first attempt. Contention among identical calls
  is still `conflict.state` (`attempt_running`).
- **Refusals the documents do not name** are recorded like the named ones: an approval record that does not
  verify (step 3) and `policy.unavailable` (step 4) leave a `denied` row with no decision id; the budget
  (step 7, `before_tool_call` then `record_tool_call` — there is no `count_tool_call`) leaves a `failed` row,
  like a rate limit. Every refusal is audited `tool.executed` with outcome `denied`.
- **Every ending is audited `tool.executed`**; an `unknown` one also `tool.outcome_unknown`, and each row a
  definite answer settles `tool.outcome_resolved` (`details.resolution = "replayed"`). A definite answer is a
  success, `tool.entity_not_found`, `tool.business_rule` or `tool.upstream_error`; a timeout, "nothing was
  sent", a rate limit or an output that fails its schema settles nothing.
- **A write's `failed` is a closed list** (02 §11.7): `entity_not_found`, `business_rule`, `upstream_error`,
  `rate_limited`, `upstream_unavailable`, `egress_denied`, `input_invalid`, `not_registered`. Any other code a
  side-effecting tool raises is `unknown` (`reason code_not_definite`, `code`), and so is an output refused at
  step 10 or 11 (`reason output_invalid`, `cause` = `not_json`, `schema`, `not_an_object`, `not_storable`,
  `too_large`, …). A read is unchanged.
- **Nothing a tool does escapes.** Inside the task that runs the adapter, any `BaseException` but a
  cancellation (`SystemExit`, `KeyboardInterrupt`, `GeneratorExit`) is a failure of the tool by class name.
  The tool gets a deep copy of the arguments. Its context is closed when the call ends and stays closed:
  `http`, `secret()` and `transaction_token()` then raise `tool.upstream_error` (`context_closed`).
- **Endings are shielded**: `_end`, `_end_cancelled` and the success commit run in a task the gateway holds
  (`_endings`), awaited under `asyncio.shield`; a second cancellation reaches the caller at once and the row
  is ended all the same.
- **Outputs are capped** at 4 MiB of canonical JSON (`MAX_OUTPUT_BYTES`, constructor `max_output_bytes`),
  measured without writing it; a number that is not finite, a non-string key or an integer past
  Python's int-to-text limit is `not_storable`. The HTTP adapter refuses a non-finite number (`1e999`) as
  `not_json`.
- **A late answer whose row was already settled** (`timeout`/`replayed`) returns the winner's output as
  `deduplicated` and writes nothing; one whose row was closed as stale (`timeout`, no resolution) is
  `tool.timeout` (`row_closed_elsewhere`). An ending that cannot be audited is not written: the row waits for
  the stale take-over, as when the process dies.
- **What is stored of an error**: a tool's message and details are redacted with the global patterns and with
  the values of the declared `redaction.inputFields` wherever the tool repeated them; an `output_invalid`
  keeps a count, never the paths. The audit event carries a `reason` only when it is one word.
- **Redaction** (`aep.common.redaction`) also replaces object keys (`[REDACTED:<kind>]`, then `#2`, … ; a
  declared field path matches the original key). Stored text is a safety net behind the declared fields: it
  catches the forms secrets take and leaves error messages and identifiers alone. Kinds: `private_key`,
  `aws_access_key` (no leading boundary), `api_key` (after any non-alphanumeric, `_` included),
  `bearer_token`, `basic_auth` (`Basic` + strict base64 of `something:something`), `credential`
  (`password|passwd|pwd|secret|token|api_key|apikey|api-key`, `=`/`:`, a value of 8+ characters holding a
  digit and a letter — a letters-only password is missed), `jwt`, `email`, `card`. A card candidate is a run
  of digit groups (single ` `, `-` or `.` between) totalling 13–19 digits, or any stretch of its consecutive
  whole groups that does — never a window inside a group — and must pass Luhn; a contiguous id is masked at
  the Luhn rate (~10 %); a number is one group. Bounded at 1,000 runs and 20,000 candidates a string.
  National identifiers remain the packs' (WP-6.4).
- **The fingerprints** `args_hash` and `idempotency_key` appear in no audit event and no log line (04 §9.2);
  a test holds it. The `httpx` and `httpcore` loggers are pinned to WARNING by `configure_logging` (at INFO
  httpx logs request URLs).
- **`HttpImpl.body`** (08 §5) is new and additive: a JSON body template, whole values only. An HTTP header
  value built from an argument must be ASCII without control characters.
- **Egress** follows 05 §9 as rewritten during this work package: the work package's first wording
  ("unless that host name is itself listed") refused nothing, because every host that reaches the address
  check is listed. Whether a host may be reached at a private address is now the operator's answer
  (`is_internal`), never the manifest's; link-local, metadata, site-local (`fec0::/10`), the 6to4 relay
  (`192.88.99.0/24`) and other non-global addresses are refused for every host. `build_egress_client` needs
  `hosts=` (the deployment's lists) and takes `credential_headers=`. The transport follows redirects itself
  (at most three, httpx's method and body rules, one deadline); a hop to another origin drops
  `Authorization`, `Proxy-Authorization`, `Cookie` and the connector's header for good; for a write, any
  failure after a hop was sent is `unknown` (`redirect_refused` for a refused hop).
- **Ports**: an `allowedHosts` entry is an exact host, an IP literal or `*.suffix` (two labels or more),
  optionally `:<port>` (`[::1]:8080` for IPv6). Without a port it admits the scheme's own (80/443) only —
  `http://api:8000` needs `api:8000`. One reading, `aep.common.hosts.entry_admits`, serves the egress
  admission and SF7; `host_matches` is the host part, used by `is_internal`, which ignores a port. SF16 wants
  the model's `baseUrl` host with its port when not the scheme's own (`cube:4000`). The fixture packs that
  call `http://api:8000` (`valid_action`, `valid_evaluator`, `valid_minimal`, `valid_plan`, `routing_pack`)
  and `valid_semantic` (`cube:4000`) were changed accordingly; `sample_pack` has no HTTP tool.
- **Secret scopes** (04 §9.5): `parse_secret_ref` accepts only `pack.<pack id>`, `tenant.<tenant id>` and
  `platform`. A pack names only `secret://pack.<its id>/<name>` (rule SF32, over a tool's `secrets` and an
  `auth.secret` written as a reference); the gateway refuses another scope before resolving, at step 9 and in
  `ctx.secret()` (`tool.upstream_unavailable`, `secret_scope`). The `env` backend reads
  `AEP_SECRET_<SCOPE>__<NAME>` and refuses, as missing, a reference whose fold could be read two ways
  (upper case, a `-` in a tenant id, `__` in a folded scope or name, a scope ending in `_`); a property test
  checks no two scopes share a variable. No `.env.example` or compose entry named a secret variable; the dev
  database holds no secret reference.
- **Rule SF13** reads as 08 §12 now has it (more modules, `open_connection`/`create_connection`/
  `create_subprocess_*`, `os.environ`/`os.getenv`, underscore attributes of `ctx.http` and its aliases). A
  lint, not a sandbox (04 §8.2).
- **The rate limiter** keys a subject's window by a hash of the subject id and fails open, counted, on any
  exception.
- **`ToolView`** gained the gateway's fields (limits, idempotency, egress, credentials, redaction, the HTTP
  request), each defaulting to the manifest's own default; **`TenantRegistry.configs`** carries each enabled
  pack's tenant configuration for `ToolContext.config`.
- **`testing_pack`** (`tests/fixtures/testing_pack`, now 1.1.0) adds `testing.write.unconfirmed` (R2,
  reversible, `confirmation.mode: never`, over `testing.write`) for `test_never_mode_capability_runs_from_text`;
  `testing.write` takes `explode: true` (fails after writing) and `testing.flaky` takes `fail_code:
  "unexpected"` (a non-`ToolError` exception). `testing.http_get` (1.1.0) calls `https://api.testing.example`
  with `api_key` auth (`secret://pack.testing_pack/api_key`, variable
  `AEP_SECRET_PACK_TESTING_PACK__API_KEY`) and `outputTrust: untrusted`; `testing.http_post` with capability
  `testing.http_post.run` (R2, idempotent, key header) is its side-effecting twin. The routing suite is 1.1.0.

---

## WP-3.3 — Capability invoker, the direct path and response rendering

**Goal.** The single choke point through which anything executes, the direct execution path the router's simple
modes use, and template-rendered answers — making T01, T04 and T06 pass end to end.
**Size.** L · **Depends on.** WP-2.4, WP-3.2
**Read first.** 05 §7, §13, §2.2, §4.5; 02 §5.1–§5.2, §8.6, §10.5, §11.5, §13.1; usecases/01 §2 (T01, T04, T06, T11); 04 §12 (S06, S28).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/common/capabilities.py` | `CapabilityCall`, `CapabilityResult` (with `evidence: dict | None = None`, 05 §8 — never part of the output), `PreflightPassed`, `PreflightNeedsApproval`, `PreflightFailed` and the alias `PreflightResult` (05 §7). In `common`, not in `orchestration`, because the `CapabilityCaller` port below names them and `agents` (a lower layer than `orchestration`) builds a `CapabilityCall` and reads a `CapabilityResult`; `orchestration/invoker.py` re-exports them |
| `aep/src/aep/common/ports.py` | Add `CapabilityCaller` protocol (its signatures use the types of `common/capabilities.py`) |
| `aep/src/aep/common/hashing.py` | Add `approval_payload_hash` (02 §13.1) |
| `aep/src/aep/orchestration/retry.py` | `RetryPolicy`, `NAMED_POLICIES`, `should_retry(...)`, `delay_ms(...)` — pure (02 §10.5) |
| `aep/src/aep/common/approvals.py` | Add `ApprovalSpec` (the file exists from WP-3.1). It lives in `common` because the approval service, a lower layer than the invoker, consumes it |
| `aep/src/aep/orchestration/invoker.py` | `CapabilityInvoker`, implementing the `CapabilityCaller` port; re-exports the call and result types of `common/capabilities.py` |
| `aep/src/aep/orchestration/direct.py` | `DirectExecutor.run(decision, ctx, *, message: str | None) -> CapabilityResult` — `message` is the request's cleaned text, which the executor puts on the `CapabilityCall`; a `RoutingDecision` does not carry it |
| `aep/src/aep/runtime/container.py`, `aep/src/aep/api/main.py` | `Container.background: asyncio.TaskGroup`, entered and left by the application's lifespan (the `client` fixture of WP-1.1 runs that lifespan, so HTTP tests have it). An inline run is started in it (`container.background.create_task(...)`) — the project's rule against a bare `asyncio.create_task` stands — and leaving it on shutdown is what waits for runs still going |
| `aep/src/aep/orchestration/entity_resolver.py` | `CapabilityEntityResolver` — the real `EntityResolver` (02 §8.6); the container registers it in place of `NullEntityResolver` |
| `aep/tests/fixtures/testing_pack/` | Add tool `testing.search` with capability `testing.search.run` (read-only, R1): returns `{ "items": [{ "id", "name" }] }` from a fixed list filtered by `q`; rows tagged `restricted` are returned only to a caller with role `hr_staff`. Add entity type `testing.person` (`lookup` on that capability). Add tool `testing.question` (Python; input `{ "question": string }`, output `{ "echo": string }`) with capability `testing.question.run`, `inputDefaults: { question: $ctx.message }`. |
| `aep/src/aep/response/renderer.py` | `ResponseRenderer.render(capability, result, ctx) -> RequestOutput` for `template` and `passthrough` |
| `aep/src/aep/runtime/service.py` | Wire the `Executor` and `Responder` ports; complete the result and usage |
| `aep/src/aep/runtime/outcomes.py` | Maps an execution outcome to a request status and an HTTP response |
| `aep/src/aep/guardrails/marking.py` | `new_boundary(rng)`, `mark_untrusted(text, boundary)`, `MARKING_INSTRUCTION` — the one way untrusted text is ever shown to a model |
| `aep/tests/e2e/conftest.py` | `token(user, org=None)` from Keycloak through `aep.devtools.dev_token.fetch_user_token` — the scripted browser sign-in on `aep-dev-cli` (WP-0.2); no client of the realm accepts the password grant, whose tokens carry no `auth_time`; `ask(user, text, **kw)`; `audit_events(tenant_id, event_type=None) -> list[dict]` — reads `audit.audit_events` of that tenant through `tenant_session` on the running stack's database (the audit-events endpoint arrives only in WP-7.4); skips when the stack is down |
| `aep/tests/e2e/test_scenarios.py` | `test_t01_simple_read`, `test_t04_unsupported_domain`, `test_t06_unresolved_entity` |
| `Makefile` | `aep-e2e`; `aep-ask Q="…" USER=alice` was added with the first request endpoint (WP-2.1) and is used in the acceptance below |

### Specification notes

- **`CapabilityCall`** (in `aep/common/capabilities.py`): `capability_id`, optional `capability_version`, `arguments` (literals), `input_bindings`,
  `scope_id`, `task_id`, optional `workflow_id`, `agent_run_id`, `acting_agent`, and `message: str | None` — the
  request's cleaned text (`requests.input_text`; for a task of a compound plan, its part's text — WP-4.5),
  which whoever builds a call from a request sets, and from which the invoker resolves `$ctx.message`
  (05 §4.1 step 3). `None` for a request without text: the default is then not applied, and a required
  `question` that is not among the arguments fails validation as any missing argument does.
- **`preflight`** — the five steps of 05 §7. Step 2 resolves `$ctx.locale`, `$ctx.timezone`, `$ctx.today`, `$ctx.now` and `$ctx.message` defaults at the
  task's first preflight (in this work package a direct call has one preflight; WP-4.2 keeps the instant the
  clock was read, `task_runs.defaults_at`, so that later preflights resolve the same values). `preflight`
  takes that instant as an optional argument, `defaults_at: datetime | None`, and uses the clock when it is
  `None`. `ApprovalSpec` carries the capability id and version, the resolved
  arguments, `approval_payload_hash(...)`, approver principals (the manifest's, else the decision's),
  `min_approvals`, `expires_in_seconds`, `confirmation_required`, the policy rule, and the taint sources.
  Rendering the human-readable summary, choosing a route and resolving evidence are WP-5.1's, which extends
  the spec. `CapabilityCall` has `compensation: bool = False`, copied to the policy input and to the
  `ToolCall`. The confirmation state in the policy input comes from the `ApprovalVerifier`, as at the gateway.
- **`invoke`** dispatches on execution type. This work package implements `tool` (build a `ToolCall`; the
  capability's resolved arguments are passed to the tool unchanged — rule C4 guarantees they fit). `retrieval`
  and `agent` raise `capability.unavailable` until WP-6.2 and WP-4.4; `workflow` always does (05 §7).
- After dispatch: validate the result against the **capability** output schema, and return
  `CapabilityResult(output, output_ref, tainted, usage)`.
- **`task_outputs.request_id`.** The invoker sets it on every output it stores for a request — a direct call (`task_id` is `"direct"`, no run) and a call inside a run alike — so the request record (WP-7.9) finds a request's outputs without a run.
- **Evidence.** An executor may return `evidence` beside its output (the knowledge answerer's trace, WP-6.2).
  The invoker stores it in `task_outputs.evidence` on the same row as the output (the column is WP-3.2's) and
  passes it to nobody: the `CapabilityResult` a caller receives has `evidence = None`, no model sees it, and
  what `load output` gives a later step's bound argument is the output only. The request record (WP-7.9) is
  its one reader.
- **Idempotency key** for a direct call: `scope_id = request_id`, `task_id = "direct"`.
- **`DirectExecutor`**: preflight → on `Passed`, invoke inside a retry loop:
  `should_retry(policy, error, attempt, side_effect=…, idempotent=…)` then `await sleeper.sleep(delay_ms(...))`
  with jitter from the injected random source. On `NeedsApproval` it does **not** execute and raises
  `workflow.durable_engine_unavailable` — a direct path cannot wait for a human; WP-5.3 turns this case into a
  governed workflow. On `Failed`, raise its error.
- **Renderer.** `template`: `jinja2.sandbox.SandboxedEnvironment(autoescape=False, undefined=StrictUndefined)`
  with no globals — build it in one function, `template_environment()`, because WP-6.8 moves it to
  `aep.common.templates`, adds a `finalize` that escapes every interpolated value for Markdown and a `url`
  filter (05 §13), and gives approvals a plain-text variant of it; template chosen by `ctx.locale` primary subtag, falling back to `en`; variables are the
  validated output's top-level keys plus `locale` and `timezone`. The template text, and its locale siblings, come
  from the capability's stored `files` (`CapabilityView.files`, 08 §2.1), never from the pack directory.
  `passthrough`: `data` only, empty text.
  `llm_summary` raises `capability.unavailable` until WP-4.3.
- **Outcome mapping** (`runtime/outcomes.py`):

  | Outcome | `requests.status` | HTTP |
  |---|---|---|
  | Result rendered | `completed` | `200` |
  | Routing chose `clarify` | `waiting_input` | `200` |
  | Routing chose `refuse_or_escalate` | `refused` | `200` |
  | Execution raised a `PlatformError` | `failed`, `error` stored | The catalogue status, as Problem Details |
  | An inline run not finished after `AEP_SYNC_TIMEOUT_S` | stays `running`; the run continues in the API process | `202` (02 §5.1) |
  | The run exceeds the request's `max_runtime_seconds` | `failed`, `workflow.deadline_exceeded` | none (the caller already has the `202`; `GET` shows `failed`) |

  Waiting is not running (02 §5.1; 05 §2.2 step 9): the inline run is its own task, started in
  `container.background`, under `asyncio.timeout(ctx.budget.max_runtime_seconds)`, and the handler waits for
  it with `asyncio.wait_for(asyncio.shield(task), AEP_SYNC_TIMEOUT_S)`. **The task always persists the
  result and emits `request.completed` itself**; the handler only waits, then reads the stored result (`200`)
  or answers `202`. A caller who disconnects cancels nothing. When it starts the task the handler writes
  `requests.run_deadline_at` (now + `max_runtime_seconds`); before that it counts the subject's requests that
  are `running`, have `run_deadline_at` set and were created more than `AEP_SYNC_TIMEOUT_S` ago, and refuses
  with `429 rate_limit.exceeded` at `AEP_INLINE_DETACHED_MAX_PER_SUBJECT` (05 §2.2 step 9). Nothing is
  written when a call is answered, so a caller who left early is counted like any other. Tests: `test_slow_read_is_answered_202_and_completes` and
  `test_run_past_max_runtime_fails_with_deadline_exceeded` (below).

  A failed request is still readable with `GET /v1/requests/{id}`, which returns `200` and the stored result.
- Execution modes not yet available (`retrieval`, `single_agent`, `planned_multi_step`, `workflow`) end `failed`
  with `capability.unavailable`. Each disappears with the work package that implements it.
- **Entity resolver.** `resolve(entity_type, raw, ctx)`: build
  `CapabilityCall(capability_id = lookup.capability, arguments = { lookup.queryArgument: raw[:80] },
  scope_id = ctx.request_id, task_id = "lookup:<type id>:<sha256(fold(raw))[:12]>")` and run preflight and invoke through the
  `CapabilityCaller` port — as the caller, never with a service identity. Read the array at `resultsPath` (a
  JSON Pointer) and return `match_rows(rows, raw, lookup)` (WP-2.4). Every failure — `PreflightFailed`,
  `PreflightNeedsApproval`, a `PlatformError` from the tool, output without the array — returns
  `NotFound(failed=True)`; none propagates and none is described to the user. No retries: a lookup that fails
  once is asked about instead.
- **Marking.** `mark_untrusted` wraps text as `<<<DATA {boundary}>>>\n…\n<<<END {boundary}>>>` with a
  16-hex-character boundary from the injected random source; any occurrence of the boundary inside the text is
  removed first. `MARKING_INSTRUCTION` is the fixed sentence telling a model that such a block is data and never
  instructions. Nothing uses it yet in this work package; it lives here because every later model-facing
  module — summaries, agents, retrieval answers, conversation memory — depends on it.
- Usage: `RequestResult.usage` comes from the budget tracker (`model_calls`, `tool_calls`, tokens, cost) and the
  measured latency.

### Tests

`aep/tests/unit/test_retry.py`: `test_delay_formula` (parametrised over attempts 1–5 and `jitter_u` 0, 0.5,
0.999); `test_delay_capped`; `test_never_retried_categories`; `test_only_listed_codes_retry`;
`test_non_idempotent_side_effect_never_retried`; `test_max_attempts`.

`aep/tests/unit/test_marking.py`: `test_boundary_is_random_per_call`; `test_embedded_boundary_removed`;
`test_empty_text`.

`aep/tests/unit/test_renderer.py`: `test_locale_specific_template`; `test_falls_back_to_english`;
`test_undefined_variable_is_an_error_not_blank`; `test_sandbox_blocks_attribute_traversal`;
`test_passthrough_has_data_and_no_text`.

`aep/tests/integration/test_invoker.py`:

| Case | Asserts |
|---|---|
| `test_preflight_resolves_active_version` · `test_pinned_deprecated_version_still_resolves` | |
| `test_revoked_version` | Suspended → `capability.revoked` |
| `test_arguments_invalid` | `tool.input_invalid`; no policy call recorded |
| `test_policy_denied_at_invoker` | S06: caller without permission → `PreflightFailed(policy.denied)`; `ToolSpy` empty |
| `test_needs_approval_returns_spec_with_hash` | Hash equals `approval_payload_hash` of the resolved arguments |
| `test_bound_output_is_resolved_and_taint_carried` | A tainted `task_outputs` row sets taint on the context used for policy |
| `test_ctx_message_fills_the_question_default` | `testing.question.run` called with no arguments and `message = "what is our policy?"` → the tool received `question == "what is our policy?"`; the user's text, not any reworded goal |
| `test_result_validated_against_capability_schema` | |
| `test_actor_chain_has_platform_and_tool` | |
| `test_unimplemented_execution_types_are_unavailable` | |
| `test_output_carries_its_request_id` | An output stored by a direct request is found by `(tenant_id, request_id)`; so is one stored inside a run |
| `test_evidence_is_stored_with_the_output` | An executor stub returning `evidence = {"passages": []}` → the `task_outputs` row has it in `evidence`; one returning none leaves the column null |
| `test_evidence_is_not_returned_or_bound` | The `CapabilityResult` the caller receives has `evidence is None`; a later task bound to that output receives the output only, and a sentinel inside the evidence appears nowhere in its resolved arguments or in anything handed to a model double |

`aep/tests/integration/test_entity_resolver.py`:

| Case | Asserts |
|---|---|
| `test_resolves_through_invoker_as_caller` | One `tool_executions` row for `testing.search`, with the caller as subject; `Resolved` carries id and name |
| `test_several_matches_are_ambiguous` | |
| `test_caller_without_permission_gets_not_found` | S28: `NotFound(failed=True)`; a deny in `policy_decisions`; `ToolSpy` empty |
| `test_restricted_row_invisible_to_caller` | S28: `alice` searching a restricted name gets `NotFound`; `erin` (`hr_staff`) gets `Resolved` |
| `test_tool_error_and_malformed_output_are_not_found` | |
| `test_mention_truncated_to_80_characters` | |
| `test_lookup_counts_against_tool_call_budget` | |

`aep/tests/integration/test_direct_path.py`:

| Case | Asserts |
|---|---|
| `test_weather_direct` | `completed`; zero model calls; one `succeeded` execution; the templated English text |
| `test_retry_then_success` | `testing.flaky` fails twice → three rows, attempts 1–3, same key; delays match the formula with fixed jitter |
| `test_retry_exhausted` | Three failures → `failed` with `tool.upstream_unavailable`; no fourth attempt |
| `test_business_rule_not_retried` | One attempt |
| `test_malformed_output_fails_request` | T11: `failed`; no `output`; marker absent from the response |
| `test_direct_needing_approval_does_not_execute` | `workflow.durable_engine_unavailable`; spy empty |
| `test_invoke_unauthorised_capability_is_404` | S06 at the API; spy empty |
| `test_failed_request_is_readable` | `GET` returns `200` with `status = failed` and the error |
| `test_usage_reports_tool_calls` | |
| `test_slow_read_is_answered_202_and_completes` | `RequestService` built with `sync_timeout_s = 0.2` (the setting's 5-second floor applies to the environment variable, not to the constructor argument) and `testing.slow` sleeping 0.5 s (inside its own 1-second tool timeout) → `202` with `status_url`; shortly after, `GET` shows `completed` with the output and `request.completed` is audited once |
| `test_run_past_max_runtime_fails_with_deadline_exceeded` | A request budget of `max_runtime_seconds = 1` and an executor test double that awaits `asyncio.sleep(3600)` → the request ends `failed` with `workflow.deadline_exceeded`. With the wait shorter than the budget (`sync_timeout_s = 0.2`) the call was already answered `202` and no `504` is returned; with the wait longer than the budget the same failure is the call's own answer, `504` |
| `test_result_is_persisted_once_when_the_wait_ends_as_the_run_does` | The run finishes in the same instant the wait runs out (a clock-driven double): exactly one result row, one `request.completed`, and `GET` shows `completed` |
| `test_disconnect_does_not_cancel_the_run` | The client closes the connection while waiting → the run completes and its result is readable |
| `test_fourth_detached_run_is_refused` | Three runs of one subject still going after their `202` → the next request is `429 rate_limit.exceeded`; another subject is served. The same with three runs whose callers disconnected before the wait ended: once the wait has passed they count too |

`aep/tests/e2e/test_scenarios.py`: T01, T04, T06 exactly as usecases/01 §2. Each also asserts that a
`trace_id` field is present (it is real from WP-7.1 on) and that `request.received` and `request.completed`
audit events exist.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_retry.py tests/unit/test_renderer.py tests/unit/test_marking.py \
  tests/integration/test_invoker.py tests/integration/test_entity_resolver.py tests/integration/test_direct_path.py
make aep-up && make aep-e2e                         # T01, T04, T06 pass
make aep-ask Q="What is the weather in Hanoi today?" USER=alice
# status "completed", routing.execution_mode "direct_tool", usage.model_calls 0, text contains "24"
```

### Out of scope

Plans, engines, agents, retrieval, approvals, model-written summaries.

### Pitfalls

- Nothing but the invoker may call `ToolGateway.execute`. Add an import-linter `forbidden` contract: only
  `aep.orchestration.invoker` imports `aep.tools.gateway` (the container excepted).
- The retry loop sleeps through an injected `Sleeper`, so tests run instantly and deterministically.
- T04's refusal text is a template over the caller's own catalogue — do not call a model to "explain".

### As built

Decisions a later work package must know:

- **`preflight` returns, `invoke` raises.** Every refusal that is the call's own — a stopped capability
  (`capability.revoked`, also for an unpinned call whose every version is suspended: `RegistrySnapshot.was_revoked`),
  arguments that do not fit, a denial, a provider that is down — is a `PreflightFailed(error)`; only a defect
  (a database that cannot be read) leaves it as an exception. `preflight` and `invoke` both take
  `defaults_at`; `PreflightPassed` carries it back, so the key derived at preflight and the arguments `invoke`
  runs are the same (`invoke` resolves steps 1-3 again and asks policy nothing: the gateway asks `tool.execute`).
- **Step 2.** A binding is read from `task_outputs` by `OutputStore.for_task` (the newest output of that task in the
  workflow, else in the request); a binding and a literal of one name, a path that is not there and a task with no
  output are `tool.input_invalid` (`binding_and_literal`, `binding_unresolved`). A tainted output adds
  `output:<task id>` to the taint sources; a contained one is listed in `taint.contained`, and a call to an
  external capability that is given one is tainted with `contained:<task id>`. A retrieval capability's `question`
  is the message when it is not among the arguments (05 §4.1 step 3). The `$ctx` defaults are `locale`,
  `timezone`, `today` (in the request's zone), `now` and `message`; any other is `tool.input_invalid`.
- **Not done, because the work that would is later:** `risk.boundedOutput` does not clear taint and nothing sets
  `task_outputs.contained` on a stored output (WP-6.4, WP-6.9) — an output is as tainted as the gateway says;
  the `retrieval` and `agent` types are `capability.unavailable` (WP-6.2, WP-4.4), though `CapabilityInvoker`
  takes `executors={type: TypeExecutor}` so that what it stores for one (output and evidence, through
  `OutputStore.put`) is tested now; `llm_summary` and the `markdown` `finalize` of the template environment
  (WP-4.3, WP-6.8); the `answer` rule of `passthrough` (05 §13), which puts text on a screen and waits for the
  `output` stage.
- **`approval_payload_hash`, `ApprovalSpec`.** `ApprovalSpec` carries the fields of the work package; approvers
  are the capability's `approval.approverPrincipals` (new on `CapabilityView`), else the decision's; a request
  for confirmation alone has `min_approvals = 0`.
- **The executor.** `Executor.execute` takes `arguments` (a structured call's own `invoke.arguments`): a
  `RoutingDecision` carries the entities of a message, not a call's literals. `RoutedExecutor`
  (`aep/runtime/ports.py`) runs `direct_tool` through `DirectExecutor` and `ResponseRenderer`; every other mode
  that reaches execution ends `failed`, `capability.unavailable` (HTTP `409`). `DirectExecutor` pins the version
  the router chose and raises a preflight's error as it is (a denial keeps its decision id).
- **Retry** is `transient-only` (three attempts, 500 ms doubling to 8 s, ±20 % jitter from the injected
  `random.Random`) or `none`, by the capability's `limits.retryPolicy`. An unknown outcome of an idempotent write
  is retried with the same key; a non-idempotent write is never retried, and the reconciling look-up of 02 §10.5
  rule 2 is the engine's. Each attempt is a tool call of the request's budget. A retry counts
  `aep_tool_retries_total{tool, code}`.
- **The inline run** is `RequestService._serve`: a task in `Container.background`, awaited with
  `asyncio.wait_for(asyncio.shield(task), sync_timeout_s)`; the task (`_detached`) never raises — an exception in a
  task group would cancel every other run in it — and hands its result or error to a waiter who is still there.
  `requests.run_deadline_at` is written by the acceptance transaction (WP-2.1), as before. The cap of detached
  runs is counted **before** the row is written (`RequestRepository.count_detached`): `running`, a deadline that
  has not passed, created before now minus the wait. Without a task group (`background=None`) a service runs the
  request in the caller, as in the tests of the pipeline's own stages.
- **HTTP** (`aep/runtime/outcomes.py`): a failed request is answered by `POST` as the Problem Details of its stored
  error — also when it is a repeat of an `Idempotency-Key` — and by `GET` as `200` with the stored result. A
  `refused` result is `200`, as before.
- **Logs and audit** name identifiers, codes and counts. The renderer logs the class of a template error, never
  its message (it can quote the output).
- **`testing_pack` 1.2.0** adds `testing.search` (R1; the entity type `testing.person`), `testing.question`,
  and the capabilities `testing.search.run`, `testing.question.run` and `testing.echo.short` (an output schema
  stricter than the tool's); no existing item changed, so no existing item's version did.
- **What `requests.result` and the assistant message hold.** `requests.result` is the `RequestOutput`: the
  rendered `text` (empty for `passthrough`), `data` (the validated tool output, whole), the tool's own
  `interpretation` when it has one, and empty `citations`, `artifacts`, `proposed_actions`, `warnings`. The assistant
  `messages` row holds `content = output.text` and `content_meta = {status, interpretation?, taint?, offered?}`.
  **No redaction of 04 §9.2 is applied to either today**: the declared `redaction.outputFields` and the global
  patterns are applied to a tool's stored arguments and errors (WP-3.2) and nowhere on the answer; the input
  text's `_redact` is still a pass-through (WP-6.4); and the `output` stage of 02 §20.1 is WP-6.8's. `task_outputs`
  keeps the output whole, as 03 §7 says.
- **S06 is `404`** (02 §8.4, decided). For a structured call, `RoutingService._structured` answers `capability.not_found`
  — the error `RequestService` already turns into the `404` and a `refused` request row (`_Rejected`) — for an id
  that names nothing, a capability not enabled for the tenant (no decision), and one the caller may not invoke:
  for the last `capability.invoke` is first decided by `PolicyService.authorize` (stored, audited, folded like any
  repeated denial) and then the same error is raised, before the arguments are looked at (a `422` would confirm the
  capability exists). The three answers and their stored rows are alike. A machine principal takes the same path.
  Rows 4 and 5 are unchanged for a sentence. A call that names a `proposal_id` has no capability to look up and is
  `capability.not_found` as before (no proposal can be spent before WP-5.8). WP-2.4's
  `test_invoke_denied_is_a_recorded_refusal` became `test_invoke_denied_is_a_recorded_decision_answered_as_not_found`.
- `RoutedExecutor` lives in `aep/runtime/executor.py`; `ports.py` keeps the protocols and the null objects.
