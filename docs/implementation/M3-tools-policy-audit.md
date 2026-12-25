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
| `aep/migrations/versions/0004_policy_decisions.py` | `runtime.policy_decisions` (03 §6) |
| `aep/policies/platform/authz.rego` | The baseline of 04 §4.3, replacing the deny-all placeholder |
| `aep/policies/platform/authz_test.rego` | One test per rule and per reason code (list below) |
| `aep/src/aep/policies/models.py` | `PolicyInput` and its parts (`PolicySubject`, `PolicyAction`, `PolicyResource`, `PolicyContext`, `ActingAgent`; `ApprovalContext` is imported from `aep.common.approvals`, below); `PolicyDecision`, `Obligations`, `RequireApproval`, `RequireConfirmation` (02 §12.1, §12.4) |
| `aep/src/aep/common/approvals.py` | `ApprovalContext` — defined once, in `common`, because the policy input, the tool gateway and (from WP-5.1) the approval service all use it |
| `aep/src/aep/policies/ports.py` | `PolicyDecisionPoint` protocol |
| `aep/src/aep/policies/opa.py` | `OpaPolicyDecisionPoint` |
| `aep/src/aep/policies/static.py` | `StaticPolicyDecisionPoint` — the same rules in Python, for unit tests |
| `aep/src/aep/policies/resources.py` | Builders: `capability_resource(view, enabled)`, `tool_resource(view, capability)`, `knowledge_resource(view)`, `owned_resource(type, id, tenant_id, owner_id)`, `platform_resource(type)` |
| `aep/src/aep/policies/service.py` | `PolicyService.authorize(...) -> PolicyDecision` and `.require(...)` |
| `aep/src/aep/policies/bundle.py` | `build_bundle(platform_dir, pack_dirs, out_dir) -> BundleInfo`; `validate_pack_policy(path, pack_id) -> list[Issue]`; `OpaCli` |
| `aep/src/aep/policies/revision.py` | `PolicyRevisionWatcher` — reads `data.aep.meta` every 30 s, records new revisions in `control.policy_bundles` |
| `aep/src/aep/registry/rules/safety.py` | Implement rule S9 with `validate_pack_policy` |
| `aep/src/aep/registry/lifecycle.py` | Activation precondition: pack policy hash present in the running bundle (04 §4.2) |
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
  `context.data_residency` and `tenant_settings` from the tenant row. `context.origin`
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
  beyond 02 §12.1, and is set to null after `AEP_POLICY_INPUT_RETENTION_DAYS` (add the setting; the job that
  does it arrives with WP-7.6). With the setting at 0, store `null`.
- **`authorize(..., dry_run=True)`** builds the same input and asks the same engine, stores no row and emits
  no `policy.evaluated`. It exists for the explanation of WP-7.6 and is not reachable from any request path.
- **`PolicyService.record_platform_denial(action, resource, ctx, reason)`** stores a decision the platform
  made before asking the engine — `tenant.suspended`, `subject.locked`, `authz.expired` (02 §12.4) — with the
  same row shape and the same audit event, so a denial looks the same wherever it was decided. Its callers
  arrive with WP-5.2.
- **`require`** = `authorize` then raise `policy.denied` when `allow` is false. The error's `details` carry the
  `decision_id` only; reason codes stay server-side.
- **Static implementation.** A line-for-line Python rendering of the Rego rules. The container refuses to build
  with it unless `AEP_ENV=test`. A parity test keeps the two from drifting.
- **Bundle build.** Copy `aep/policies/platform/*.rego` and, for each pack directory that has
  `policies/policy.rego`, that file to `build/packs/<pack_id>/`; validate each pack file; write `meta.rego`
  (`package aep.meta`, `revision`, `pack_policies`); run `opa check --strict` and `opa test` on the result. Any
  failure leaves the previous `build/` in place (write to a temporary directory and swap).
- **`OpaCli`.** Runs the `opa` binary from `PATH`; when absent, falls back to
  `docker run --rm -v <dir>:/w openpolicyagent/opa:1.23.0-static …`; when neither works, raises a clear error.
- **Pack policy validation (S9).** Parse with `opa parse --format json <file>` and walk the AST: the package path
  must be `data.aep.packs.<pack_id>`; every rule head must be named `deny` or `require_approval`; no import
  under `data.aep.authz`; no call to `http.send`, `opa.runtime`, or any built-in beginning `net.` or `crypto.`.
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
- **Owner checks.** Runtime endpoints written in WP-2.1 keep their repository-level ownership filter (that is
  what makes a foreign id a `404`); add the `request.read` / `conversation.read` policy call so an auditor with
  `platform.audit.read` can read another user's request **within their own tenant**.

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
`test_deny_capability_disabled`, `test_deny_capability_not_active`, `test_deny_agent_not_allowlisted`,
`test_deny_agent_side_effect`, `test_deny_r4`, `test_deny_restricted_without_clearance`, `test_deny_residency`,
`test_deny_owner_mismatch_read`, `test_auditor_reads_other_owner`, `test_deny_owner_mismatch_write`,
`test_deny_self_approval`, `test_r3_requires_approval`, `test_r2_requires_approval_only_with_setting`,
`test_approval_mode_always`, `test_tainted_side_effect_requires_approval`,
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
`test_pack_require_approval_sets_obligation`, `test_reasons_are_sorted`.

### Tests

`aep/tests/unit/test_policy_input.py`: `test_every_key_present_with_nulls`;
`test_arguments_summary_contains_only_declared_fields`; `test_input_hash_is_canonical_and_stable`;
`test_actor_chain_is_copied_not_shared`; `test_subject_operator_only_for_operator_tenant`;
`test_input_holds_no_message_text_or_arguments_beyond_summary` (a sentinel in the request text and in an
undeclared argument appears nowhere in the input).

`aep/tests/unit/test_static_pdp.py`: one case per reason code; `test_refused_outside_test_env`.

`aep/tests/integration/test_policy_opa.py` (real OPA):

| Case | Asserts |
|---|---|
| `test_allow_roundtrip` | Decision parsed; revision equals `meta.rego` |
| `test_policy_fail_closed` | Parametrised over the six failure modes above → `policy.unavailable` each time |
| `test_decision_is_stored_with_input_hash` | Row exists; the stored `input` hashes to `input_hash` |
| `test_input_not_stored_when_retention_is_zero` | |
| `test_dry_run_stores_nothing` | No `policy_decisions` row, no `policy.evaluated` event |
| `test_platform_denial_is_recorded_like_any_other` | `record_platform_denial` → a row with the reason and an audit event |
| `test_service_identity_is_refused_administration_with_its_reason` | S72, through HTTP with the engine: `kb-sync-acme`, given bindings of the administrative permissions written straight into the database, calls the binding and settings endpoints → `403 policy.denied` whose stored decision has `service.not_permitted` (the kill switch and approval halves of S72 are asserted where those endpoints arrive: WP-7.4 and WP-5.1) |
| `test_denial_is_audited_and_allow_is_not` | |
| `test_static_and_opa_agree` | A table of ≥ 40 inputs gives identical `allow`, `reasons`, `require_approval.required` and `require_confirmation.required` from both implementations |
| `test_revision_change_is_recorded` | Rebuild the bundle → new row in `control.policy_bundles`; `ctx.policy_revision` changes |
| `test_activation_blocked_without_pack_policy_in_bundle` | |

`aep/tests/security/test_pack_policy_cannot_allow.py` (S22): pack defining `allow` → S9; wrong package → S9;
`http.send` → S9; import of `data.aep.authz` → S9; a valid pack with an empty `deny` changes no decision.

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
| `aep/migrations/versions/0005_tool_executions.py` | `runtime.tool_executions` with both partial unique indexes; `runtime.task_outputs` |
| `aep/src/aep/common/redaction.py` | `redact(value, *, field_paths=(), patterns=GLOBAL_PATTERNS) -> RedactionResult` (04 §9.2) |
| `aep/src/aep/common/secrets.py` | `SecretResolver` protocol; `EnvSecretResolver`, `FileSecretResolver`; `parse_secret_ref("secret://scope/name")` |
| `aep/src/aep/common/ports.py` | `ApprovalVerifier` (`verify`, `confirmation_state` — 02 §13.3) and `TransactionTokenIssuer` protocols, with `NoApprovalsVerifier` and `UnconfiguredTokenIssuer` |
| `aep/src/aep/common/approvals.py` | Add `VerifiedRecord` (the file and `ApprovalContext` exist from WP-3.1) |
| `aep/src/aep/common/tools.py` | `ToolCall`, `ToolResult` (02 §11.3–§11.4). In `common`, because the `ApprovalVerifier` port in `aep.common.ports` names `ToolCall` and `common` may import nothing above it; `aep/src/aep/tools/models.py` re-exports both |
| `aep/src/aep/tools/idempotency.py` | `derive_idempotency_key` (02 §11.5) |
| `aep/src/aep/tools/gateway.py` | `ToolGateway.execute(call, ctx)` |
| `aep/src/aep/tools/context.py` | `PlatformToolContext` — the concrete `ToolContext` |
| `aep/src/aep/tools/adapters/base.py` | `ToolAdapter` protocol: `async def run(tool, arguments, tool_ctx) -> dict[str, JsonValue]` |
| `aep/src/aep/tools/adapters/python.py` | Add `run` to the adapter from WP-1.4 |
| `aep/src/aep/tools/adapters/http.py` | The declarative HTTP adapter |
| `aep/src/aep/tools/egress.py` | `build_egress_client(allowed_hosts, *, deadline, max_bytes, proxy, side_effect=False, follow_redirects=True)` |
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
  are set to `timeout` with `resolution = 'replayed'` in the same transaction. The reverse race is handled
  the same way: when the answer that arrives late belongs to a row already marked `unknown` and another row
  for the key is `succeeded`, finish the late row as `timeout`/`replayed`, never as a second `succeeded`
  (`test_late_answer_after_replay_does_not_make_a_second_success`). Retrying, looking the action up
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
  each redirect hop (`follow_redirects=True`, at most 3): the host must be in `allowedHosts` (exact,
  case-insensitive); resolve it with `loop.getaddrinfo` and reject loopback, private, link-local, unique-local
  and unspecified addresses unless that host name is itself listed; connect to the **resolved address** so a
  second DNS answer cannot differ (set the `Host` header and SNI from the original name); stream the body and
  abort past `max_bytes`. With `AEP_EGRESS_PROXY_URL` set, send through the proxy after the same checks.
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
| `testing.write` | `sideEffect: true`, tier R2, `idempotent: true`; appends to a module-level list a test can inspect and reset |
| `testing.write_slow` | `sideEffect: true`, tier R2, `idempotent: true`; appends to the same list, then sleeps `args.seconds`; `timeoutSeconds: 1` — a write that happens and is not answered |
| `testing.http_get` | Declarative HTTP tool against a host the test supplies, with `responseMapping` |

Each tool has a routable capability of the same name with `.run` appended (`testing.flaky.run`, …), a permission
`testing.use` bound to `role:employee`, and schemas — so later work packages can reach them through
`invoke` and through plans. The pack also carries the routing suite that rule S14 requires.

### Tests

`aep/tests/unit/test_redaction.py`: one case per global pattern; `test_field_paths_nested_and_arrays`;
`test_report_lists_fields_not_values`; `test_luhn_reduces_false_positives`.

`aep/tests/unit/test_idempotency_key.py`: `test_stable_for_same_inputs`; `test_changes_with_any_argument`;
`test_key_order_irrelevant`; `test_format`.

`aep/tests/unit/test_egress.py` (transport-level, no network): `test_allowed_host_passes`;
`test_other_host_denied`; `test_redirect_to_other_host_denied`; `test_metadata_address_denied`
(`169.254.169.254`); `test_private_address_denied_unless_listed`; `test_dns_rebinding_uses_first_resolution`;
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
| `test_definite_answer_settles_earlier_unknown_rows` | After `test_write_timeout…`, a second call with the same key succeeds → the first row is `timeout` with `resolution = replayed`; exactly one `succeeded` row |
| `test_malformed_output` | `tool.output_invalid`; row `failed`; `LEAK-MARKER-7` appears in no row, log line or audit detail (T11, S20) |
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
uv run aep registry validate tests/fixtures/testing_pack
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

---

## WP-3.3 — Capability invoker, the direct path and response rendering

**Goal.** The single choke point through which anything executes, the direct execution path the router's simple
modes use, and template-rendered answers — making T01, T04 and T06 pass end to end.
**Size.** L · **Depends on.** WP-2.4, WP-3.2
**Read first.** 05 §7, §13, §2.2, §4.5; 02 §5.1–§5.2, §8.6, §10.5, §11.5, §13.1; usecases/01 §2 (T01, T04, T06, T11); 04 §12 (S06, S28).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/common/ports.py` | Add `CapabilityCaller` protocol |
| `aep/src/aep/common/hashing.py` | Add `approval_payload_hash` (02 §13.1) |
| `aep/src/aep/orchestration/retry.py` | `RetryPolicy`, `NAMED_POLICIES`, `should_retry(...)`, `delay_ms(...)` — pure (02 §10.5) |
| `aep/src/aep/common/approvals.py` | Add `ApprovalSpec` (the file exists from WP-3.1). It lives in `common` because the approval service, a lower layer than the invoker, consumes it |
| `aep/src/aep/orchestration/invoker.py` | `CapabilityCall`, `PreflightPassed / PreflightNeedsApproval / PreflightFailed`, `CapabilityResult`, `CapabilityInvoker` |
| `aep/src/aep/orchestration/direct.py` | `DirectExecutor.run(decision, ctx) -> CapabilityResult` |
| `aep/src/aep/orchestration/entity_resolver.py` | `CapabilityEntityResolver` — the real `EntityResolver` (02 §8.6); the container registers it in place of `NullEntityResolver` |
| `aep/tests/fixtures/testing_pack/` | Add tool `testing.search` with capability `testing.search.run` (read-only, R1): returns `{ "items": [{ "id", "name" }] }` from a fixed list filtered by `q`; rows tagged `restricted` are returned only to a caller with role `hr_staff`. Add entity type `testing.person` (`lookup` on that capability). |
| `aep/src/aep/response/renderer.py` | `ResponseRenderer.render(capability, result, ctx) -> RequestOutput` for `template` and `passthrough` |
| `aep/src/aep/runtime/service.py` | Wire the `Executor` and `Responder` ports; complete the result and usage |
| `aep/src/aep/runtime/outcomes.py` | Maps an execution outcome to a request status and an HTTP response |
| `aep/src/aep/guardrails/marking.py` | `new_boundary(rng)`, `mark_untrusted(text, boundary)`, `MARKING_INSTRUCTION` — the one way untrusted text is ever shown to a model |
| `aep/tests/e2e/conftest.py` | `token(user)` from Keycloak (password grant, client `aep-dev-cli`); `ask(user, text, **kw)`; skips when the stack is down |
| `aep/tests/e2e/test_scenarios.py` | `test_t01_simple_read`, `test_t04_unsupported_domain`, `test_t06_unresolved_entity` |
| `Makefile` | `aep-e2e` |

### Specification notes

- **`CapabilityCall`**: `capability_id`, optional `capability_version`, `arguments` (literals), `input_bindings`,
  `scope_id`, `task_id`, optional `workflow_id`, `agent_run_id`, `acting_agent`.
- **`preflight`** — the five steps of 05 §7. `ApprovalSpec` carries the capability id and version, the resolved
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
  validated output's top-level keys plus `locale` and `timezone`. `passthrough`: `data` only, empty text.
  `llm_summary` raises `capability.unavailable` until WP-4.3.
- **Outcome mapping** (`runtime/outcomes.py`):

  | Outcome | `requests.status` | HTTP |
  |---|---|---|
  | Result rendered | `completed` | `200` |
  | Routing chose `clarify` | `waiting_input` | `200` |
  | Routing chose `refuse_or_escalate` | `refused` | `200` |
  | Execution raised a `PlatformError` | `failed`, `error` stored | The catalogue status, as Problem Details |
  | `AEP_SYNC_TIMEOUT_S` exceeded | `failed`, `workflow.deadline_exceeded` | `504` |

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
| `test_result_validated_against_capability_schema` | |
| `test_actor_chain_has_platform_and_tool` | |
| `test_unimplemented_execution_types_are_unavailable` | |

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
