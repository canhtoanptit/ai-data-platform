# M5 — Durable Workflows and Human Approval

**Outcome.** A write is confirmed by the person who asked for it when its values were not theirs, pauses for a
structured, payload-bound approval by the right people — who are told — and cannot run without either.
Workflows survive process restarts, wait for days, and never perform a side effect twice; a write that was
sent and not answered is settled, never reported as failed. An agent can propose an action and cannot perform
one. Tools can carry the user's identity to first-party services without holding the user's token.

**Exit criteria** (specification, milestone 5; [ADR-022](../decisions/ADR-022-governed-actions.md)):

- A side-effecting request cannot execute before approval, and one asked for in a sentence waits for its
  requester's confirmation before any approver is asked — scenario T05.
- An approval for one payload does not authorise another — scenario T14.
- A workflow waiting for approval survives a worker restart and completes —
  `test_workflow_survives_worker_restart`.
- A retried or redelivered side effect executes exactly once — `test_redelivery_does_not_repeat_side_effect`.
- A write that was sent and not answered results in one action, or in a stop that a person settles —
  scenario T18.
- An agent's proposed action runs only as its user's own confirmed request — scenario T19.

Order: 5.1 → 5.2 → 5.3, then 5.5 and 5.6 in parallel, then 5.7 and 5.8 in parallel. WP-5.4 is independent of
the others and may run in parallel once WP-3.2 has merged.
Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-5.1 — Approvals

**Goal.** Authorization records — with routes, evidence and acknowledgements — the approval decision rules,
the API, and verification at the tool gateway.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.2, WP-4.6
**Read first.** 02 §13.1–§13.3, §13.5, §13.6 (the `Notification` model only), §5.7, §11.4 (steps 3–5), §12.1
(`context.approval`, `context.confirmation`); 04 §6.1–§6.2, §4.3 (the approval and confirmation rules); 03 §8;
08 §4.2–§4.3 (the `approval.*` fields); 05 §6.7; usecases/01 §2 (T14).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0007_approvals.py` | All five tables of 03 §8: `approval_requests`, `approval_decisions`, `approval_views`, `notifications`, `proposed_actions` (the last is used from WP-5.8). `notifications` is the table of 03 §8 as deep dive 09 changed it: `approval_id` is nullable (`on delete cascade` kept), there is a column `ref text`, the `kind` check lists the eight kinds of 02 §13.6, and a second check requires an `approval_id` for every kind that starts `approval.`. Use `rls()` for each; pass `auditor_read=True` for `approval_requests`, `approval_decisions`, `approval_views` and `proposed_actions` (03 §12 grants them to the export role) and not for `notifications`; add the five tables to `TENANT_DATA_MAP`; end with `apply_grants()`. `approval_requests.policy_rule` stores the obligation's `rule` |
| `aep/src/aep/common/approvals.py` | Extend `ApprovalSpec` (from WP-3.3) with everything 05 §6.7 lists, `policy_rule` (`risk.approval_required` or `taint.requires_approval`, from the decision's obligation) included; add `EvidenceItem`. One definition, in `common`, used by the invoker above and the service below. The route and escalation models (`ApprovalRoute`, `Escalation`, `ArgumentCondition`) are already in this file (WP-1.2) |
| `aep/src/aep/common/ports.py` | `EngineSignals` — `signal_approval(workflow_id, task_id, decision)`, `cancel(workflow_id, reason)`. The approval service calls the engines only through it (`approvals` may not import `orchestration`); until WP-5.2 the container wires a recording stub |
| `aep/src/aep/orchestration/invoker.py` | Build the full spec at preflight: `select_route`, `render_evidence` over the task's `approval_evidence`, `step_up` (tier R3 or a tainted run), the undo title (the title of the task's compensation capability), the titles of the plan's other side-effecting tasks not yet run, the taint sources; take `context.approval` and `context.confirmation` from the `ApprovalVerifier` |
| `aep/src/aep/approvals/models.py` | `ApprovalView`, `ApprovalDecisionInput`, `ApprovalStatus`, `Notification` (02 §13.6: the general model, with a nullable `approval_id`, `ref`, `count` and the eight kinds) |
| `aep/src/aep/approvals/routes.py` | `select_route(approval, arguments) -> (position, ApprovalRoute)` and the condition evaluator (02 §13.5); pure; imports the route models from `aep.common.approvals` |
| `aep/src/aep/approvals/rendering.py` | `render_summary(capability, arguments)`, `render_consequences(...)`, `display_payload(...)`, `render_evidence(refs, outputs) -> list[EvidenceItem]` |
| `aep/src/aep/approvals/service.py` | `ApprovalService`: `create`, `get` (records the first view), `list`, `decide`, `expire_due`, `resignal_stuck` |
| `aep/src/aep/approvals/verifier.py` | `StoredApprovalVerifier` — the real `ApprovalVerifier` |
| `aep/src/aep/storage/repositories/approvals.py` | Insert request, insert decision, set status, insert a view if absent, insert a notification row. **No method updates `payload` or `payload_hash`.** |
| `aep/src/aep/api/routers/approvals.py` | The list, read and decision endpoints of 02 §5.7 (the confirmation endpoint is WP-5.5) |
| `aep/src/aep/worker/jobs/approval_sweeper.py` | Expires overdue approvals; re-signals decided approvals whose task is still waiting |
| `aep/src/aep/runtime/container.py` | Wire the verifier into the gateway and the invoker, replacing `NoApprovalsVerifier` |
| `aep/src/aep/locales/*.yaml` | `approval.pending_notice`, `approval.rejected`, `approval.expired` |
| `aep/tests/fixtures/testing_pack/` | Tool `testing.approved_write` (Python; input `{ quantity: integer, unit_price: number, supplier_id: string = "SUP-1" }`, output `{ recorded: true, total: number }`; `sideEffect: true`, `idempotent: true` with `idempotency: { supported: true }` (rule SF26); records `(idempotency key, quantity, unit_price)` into `ToolSpy`) and routable capability `testing.approved_write.run`: tier R3, permission `testing.use`, `approval.mode: policy`, `approval.summaryTemplate` (`Record {{ quantity }} units at {{ unit_price }} from {{ supplier_id }}`), one consequence (`Commits {{ "%.2f"\|format(quantity * unit_price) }} in total`), one acknowledgement (`The quantity matches the request`), `expirySeconds: 3600`, and the three routes `quantity > 10000` → `role:approver`, `minApprovals: 2`; `quantity > 1000` → `role:approver`; otherwise → `role:data_steward`, `retryPolicy: transient-only`. Its tests are the first to need an approvable capability: WP-5.1 and WP-5.2 use it, WP-5.3 adds the purchase order |

### Specification notes

- **`create(spec, ctx, *, workflow_id, task_id)`** is idempotent: an open record — `awaiting_confirmation`
  or `pending` — for the same (workflow, task, payload hash) is returned instead of a second one being
  inserted; `create_approval` is an activity that Temporal may run more than once. An open record for the
  same task with a **different** hash is set to `cancelled` first — the payload changed, so the old request is
  void. Stores everything in the `ApprovalSpec` (05 §6.7): the rendered summary and consequences, the
  display-redacted payload, the hash, the origin and conversation of the request, `requested_by` = the subject
  id, the acting agent if any, the policy rule, the route position, approver principals, `min_approvals`,
  the evidence, the acknowledgements, `reversible`, the undo title, the later steps, the taint sources,
  `step_up`, the escalation, and `approval_lifetime_seconds = min(spec.expires_in_seconds, 7 days)`. `policy_rule` comes from the decision's
  obligation (`risk.approval_required`, or `taint.requires_approval` when taint alone asked; 04 §4.3).
- **The two starting states.** With `spec.confirmation_required`: status `awaiting_confirmation`,
  `expires_at = now + AEP_CONFIRMATION_TTL_S`, audit and stream event `confirmation.requested`, **no
  notification** — approvers are not asked about what nobody has confirmed. Otherwise: status `pending`,
  `pending_at = now`, `expires_at = now + approval_lifetime_seconds`, audit and stream event
  `approval.requested`, and one `approval.requested` notification row inserted in the same transaction
  (`Notification` built by `build_notification(record, kind, tenant_settings)`; `summary` only when the
  tenant sets `notifications.include_summary`). Nothing sends it yet: delivery is WP-5.7. In this work
  package a record that starts `awaiting_confirmation` can only lapse; the decision that moves it on is
  WP-5.5 — fail closed until then.
- **Routes.** The invoker calls `select_route` when it builds the spec. `min_approvals` is
  `max(route.min_approvals, obligation.min_approvals)` when the decision carries the approval obligation and
  0 when it carries only the confirmation obligation. Conditions: `equals`, `not_equals`, `in`, `exists`,
  `gt`, `lt` on a dotted path; `gt`/`lt` through `Decimal` when both sides are numbers or numeric strings,
  false otherwise; a missing argument is false for everything but `exists`.
- **Evidence.** `render_evidence` loads each bound output, takes the value at the path, and renders a scalar
  as text cut at 200 characters or an array of scalars joined with `", "` cut at 500; `untrusted` is the
  producing output's `tainted` flag. Never rendered through a template engine: evidence values are data.
- **Rendering** uses the capability's `approval.summaryTemplate` (a file: its text is in the capability's stored
  `files`, `CapabilityView.files`, 08 §2.1 — never read from the pack directory) and `approval.consequences`
  (template strings) in a `SandboxedEnvironment` with `StrictUndefined`, variables = the resolved arguments.
  No model is involved. `display_payload` applies the capability's `redactInputFields`; the **hash is over the
  unredacted arguments** and was computed by the invoker.
- **`decide`** implements the ten rules of 02 §13.3 in that order, in one transaction with
  `select … for update` on the approval row. Rule 9 counts an approval only while its approver is not locked
  at this moment (`LockCheck.is_locked_now`, the table, no cache): the decision row is inserted, but an
  `approve` by a locked approver is not counted toward `min_approvals`. The decision row records `payload_hash` as submitted,
  `acknowledged`, `review_ms` and `evidence` (`auth_time`, the token's `acr` if present, a SHA-256 of the
  client address, the user agent truncated to 200 characters). On reaching `approved` or `rejected` it inserts
  an `approval.decided` notification row for the requester — none when the requester is a service subject: no
  person reads a machine's inbox (02 §13.6), and the approvers' notification is unaffected.
- **Step-up** (rule 7). The router maps `auth.step_up_required` to `401` with
  `WWW-Authenticate: Bearer error="insufficient_user_authentication", error_description="A recent sign-in is required to decide this approval", max_age="<decision_max_auth_age_seconds>"`.
  A principal without `auth_time` is treated as too old. No decision row and no `approval.decided` audit
  event are written; write a log line (not an audit event — the name is in no registry) `approval.step_up_challenged` with the approval id.
- **First view.** `get` called by an eligible approver (not the requester, not an auditor) inserts the
  `approval_views` row if absent. `review_ms` = decision time − `first_viewed_at`, or 0 with no row.
- After commit, call `EngineSignals.signal_approval(workflow_id, task_id, decision)` once the approval has
  reached `approved` or `rejected`. A failed signal does not undo the decision: `resignal_stuck` (run by the sweeper)
  re-sends for decided approvals whose `task_runs.status` is still `waiting_approval` after 30 seconds.
- **Visibility.** The policy action `approval.read` allows the requester, a holder of
  `platform.approvals.decide`, or a holder of `platform.audit.read` (04 §4.3); the service then narrows a
  decider to the records whose route names them (`principals() ∩ approver_principals ≠ ∅`, 02 §13.3 rule 1)
  and only once the record is past `awaiting_confirmation`. Anyone else, and a decider the route does not
  name, gets `404`.
  `scope=mine` lists what the caller requested; `scope=assigned` lists pending approvals the caller is eligible
  for and did not request.
- **Verifier.** `StoredApprovalVerifier` implements both methods of the port (02 §13.3).
  `confirmation_state(workflow_id, task_id, ctx)`: `"inherited"` when another task of that workflow has a
  record with `confirmed_at` set and `requested_by == ctx.principal.subject_id`, else `"none"` (also for a
  call with no workflow). `verify(approval_id, call, ctx) -> VerifiedRecord`:
  1. Load in the tenant; missing → `approval.mismatch` (an id from another tenant is indistinguishable).
  2. `workflow_id` and `task_id` equal the call's, and the capability id and version match → else `approval.mismatch`.
  3. Status `rejected` → `approval.rejected`; `expired` or past `expires_at` → `approval.expired`;
     `awaiting_confirmation`, `pending` or `cancelled` → `approval.required`. An `approved` record whose
     `confirmation_required` is true and `confirmed_at` is null is a contradiction → `approval.mismatch`.
  4. Recompute `approval_payload_hash` from the call's arguments and `requested_by`; differs from the stored
     hash → `approval.mismatch`.
  5. **Approvers still standing.** For every `approve` decision the record counts, `LockCheck.is_locked_now`
     (the table, no cache): if any of them is locked now, raise `approval.not_authorized` with
     `details.reason = "approver_locked"` — a lock withdraws what the locked person approved and has not yet
     been carried out (02 §13.3, "Verification at execution time"). The verifier raises; the caller records it:
     at the invoker's preflight it is `PreflightFailed`, at the gateway the row is `denied` and audited as for
     any verification failure. What that person approved and was carried out is not undone.
  6. Return `VerifiedRecord(approval: ApprovalContext | None, confirmation: "given" | "none")`:
     `confirmation` is `"given"` when the record was confirmed by the subject; `approval` is the
     `ApprovalContext` (stored hash, recomputed hash, approver ids, requester, expiry) when
     `min_approvals ≥ 1` and `None` for a confirmation-only record (02 §12.1). A caller that gets
     `confirmation = "none"` from a record asks `confirmation_state` for the workflow.
- **Where it runs.** The invoker's preflight and the gateway's step 3 both call the verifier — `verify` when
  an approval id is present, `confirmation_state` otherwise — so the gateway reads the confirmation from the
  store and never from the invoker; policy then evaluates the same facts independently (rule
  `approval.invalid` is the backstop). A
  decision that still carries the obligation at gateway step 5 is `approval.required`.
- **Sweeper.** `expire_due`: `pending` approvals past `expires_at` → `expired`, audit `approval.expired`, an
  `approval.expired` notification row for the requester, signal the engine. A record still
  `awaiting_confirmation` past `expires_at` → `expired`, audit `confirmation.decided` with `via = expired`,
  and `engine.cancel(workflow_id, "confirmation.expired")`. Register as job `approval_sweeper`, interval 30 s; it works per tenant through tenant sessions
  after listing due rows with the ops session (add the job name to `ALLOWED_OPS_JOBS`).

### Tests

`aep/tests/unit/test_approval_rendering.py`: `test_summary_from_template`; `test_consequences_rendered`;
`test_undefined_variable_fails_creation`; `test_display_payload_redacts_but_hash_does_not_change`.

`aep/tests/integration/test_approvals.py`:

| Case | Asserts |
|---|---|
| `test_create_is_idempotent_per_payload` | |
| `test_changed_payload_cancels_old_request` | |
| `test_approve_happy_path` | Status `approved`; audit `approval.decided`; engine signalled once |
| `test_reject` | One rejection → `rejected` |
| `test_self_approval_refused` | S14: `403 approval.self_approval` |
| `test_wrong_hash_refused` | `409 approval.mismatch`; no decision row |
| `test_not_eligible_refused` | `403 approval.not_authorized` |
| `test_eligible_without_decide_permission_refused` | Policy `approval.decide` denies |
| `test_expired_cannot_be_decided` | S15: marked `expired`; `409 approval.expired` |
| `test_already_decided_is_conflict` | `409 conflict.state` |
| `test_dual_control_needs_two_distinct_approvers` | `min_approvals = 2`; same approver twice → unique violation → `conflict.state` |
| `test_foreign_tenant_approval_is_404` | S04 |
| `test_visibility_rules` | Requester, approver, auditor see it; another employee gets `404` |
| `test_list_scopes` | |
| `test_approval_payload_is_immutable` | The repository has no update path; a raw `UPDATE` in the test changes the row and the next verification fails with `approval.mismatch` |
| `test_failed_signal_is_retried_by_sweeper` | |
| `test_sweeper_expires_and_audits` | |
| `test_record_starts_awaiting_confirmation_and_tells_no_approver` | Spec with `confirmation_required` → status, 15-minute `expires_at`, zero notification rows; an eligible approver gets `404` |
| `test_record_starting_pending_queues_one_notification` | Row `approval.requested`, status `pending`; body holds no payload and, by default, no summary |
| `test_awaiting_confirmation_cannot_be_decided` | An eligible approver's decision → `404` (the record is not visible to them yet); the requester's own → `409 conflict.state` |
| `test_create_is_idempotent_while_awaiting_confirmation` | `create` twice with the same spec → one record, one `confirmation.requested` event |
| `test_inherited_confirmation_comes_from_the_store` | A second task of a workflow whose first record was confirmed → `confirmation_state` is `"inherited"`; by another subject, or in another workflow → `"none"` |
| `test_named_role_without_decide_permission_cannot_decide` | A route naming a role that lacks `platform.approvals.decide` → that role's holder is eligible, sees the record, and gets `403 approval.not_authorized` |
| `test_unconfirmed_record_lapses_and_cancels_the_workflow` | Sweeper → `expired`; the engine spy received `cancel` with `confirmation.expired` |
| `test_route_selected_by_amount` | `testing.approved_write.run` (its three routes, the table of 08 §4.3 over `quantity`): 500 → `role:data_steward`, 1; 5 000 → `role:approver`, 1; 50 000 → `role:approver`, 2; the position is stored |
| `test_service_requester_gets_no_notification` | An approval requested by a service subject: the `approval.requested` row for the approvers exists; no `approval.decided` or `approval.expired` row is queued for the requester |
| `test_policy_rule_is_stored` | A risk approval stores `policy_rule = "risk.approval_required"`; a tier R2 write approved only because the run is tainted stores `taint.requires_approval` |
| `test_decider_not_named_by_the_route_gets_404` | A holder of `platform.approvals.decide` whose roles no route names: `GET` is `404`; the requester and an auditor read it |
| `test_locked_approver_is_not_counted` | Dual control: the first approver is locked, then the second approves → status still `pending`, one more approval is needed; the locked approver's decision row exists |
| `test_route_cannot_lower_policy_minimum` | Tenant `r3_dual_control` with a route of 1 → `min_approvals = 2` |
| `test_evidence_is_stored_and_marked_untrusted` | Two refs, one from a tainted output → two items, one `untrusted` |
| `test_reject_needs_a_reason` | S45: `422 approval.incomplete`; no decision row |
| `test_approve_needs_every_acknowledgement` | S45: missing, extra and out-of-range positions → `422`; exact → `200` |
| `test_old_sign_in_is_challenged` | S45: R3 record, `auth_time` 20 minutes ago → `401` with the `WWW-Authenticate` challenge and `max_age`; no row. A tier R2 record accepts the same token |
| `test_missing_auth_time_is_challenged` | |
| `test_service_identity_cannot_approve` | S45: `403 approval.not_authorized` |
| `test_review_time_recorded` | Read, then decide after 12 s on the test clock → `review_ms = 12000`; decide without reading → 0; the requester's own read creates no view |
| `test_confirmation_only_record_gives_no_approval_context` | A confirmed `min_approvals = 0` record verifies as `approval = None`, `confirmation = "given"`; policy then clears both obligations |

`aep/tests/unit/test_approval_routes.py`: one case per operator; `test_numeric_string_compares_as_decimal`;
`test_missing_argument_is_false_except_exists`; `test_first_matching_route_wins`;
`test_no_routes_uses_approver_principals`; `test_select_route_is_pure`.

`aep/tests/integration/test_approval_binding.py` — scenario T14, at the gateway, with `ToolSpy`:
`test_modified_payload_is_refused` (`quantity: 500` → `approval.mismatch`; spy empty; audit `tool.executed`
outcome `denied`); `test_original_payload_runs`; `test_approval_for_other_task_refused`;
`test_expired_approval_refused`; `test_rejected_approval_refused`; `test_pending_approval_is_required`;
`test_policy_backstop_denies_if_verifier_is_bypassed` (call policy directly with a mismatching
`ApprovalContext` → `approval.invalid`); `test_approval_of_a_locked_approver_is_refused_at_execution` (approved
by `bob`, `bob` locked, then the original payload → `approval.not_authorized` with
`details.reason == "approver_locked"`; spy empty; the same record verifies again after the lock is lifted).
All of these use `testing.approved_write.run` (`quantity: 500` is the modified payload; the approved one is
`quantity: 100`).

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_approval_rendering.py \
  tests/unit/test_approval_routes.py tests/integration/test_approvals.py tests/integration/test_approval_binding.py
```

### Out of scope

Pausing and resuming a workflow (WP-5.2), the procurement sample (WP-5.3), the requester's confirmation
decision and the typed reply (WP-5.5), delivering notifications, reminders and escalation (WP-5.7).

### Pitfalls

- **A run that ends while a task waits for a person leaves a record behind.** The core (WP-4.2) cancels a
  `waiting_approval` task when its run fails, is cancelled or expires; it knows nothing of the approval
  record. Whoever performs `CompleteWorkflow` for such a run cancels the open records of its tasks
  (`cancelled`, reason `run_ended`), in the same place the run's end is audited — else an approver decides
  on an action that can no longer run. Test it for a failed sibling, a cancel and a deadline.

- The summary an approver reads must come from the template and the stored arguments — never from the request
  text, the plan's `reasoning_summary` or a model.
- Compare hashes with `hmac.compare_digest`.
- `requested_by` is part of the hash. An approval obtained by one user cannot be replayed by another.
- A route decides who and may raise how many. It never decides whether: with no approval obligation in the
  policy decision, `min_approvals` is 0 whatever the routes say.
- Nobody edits a payload — not an approver, not the requester. There is no endpoint for it and there must not
  be one; a different payload is a different request.
- The notification row is inserted in the transaction of the state change and nothing in this module opens a
  network connection.

---

## WP-5.2 — The Temporal engine and the worker

**Goal.** Run any validated plan durably: pause for approval, wait on timers, survive restarts, cancel cleanly.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-5.1, WP-1.5
**Read first.** 05 §6.4–§6.5, §14; 02 §10.4, §10.6, §3.2; 04 §3.5, §3.7; 07 §2.1 (the `temporal` and `aep-worker` rows);
[ADR-002](../decisions/ADR-002-orchestration-engines.md). Then the Temporal Python SDK documentation for the
pinned version — workflows, activities, updates, signals, testing.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | `temporalio==1.37.0`; pytest marker `durable` (needs the Compose `durable` profile) |
| `aep/src/aep/orchestration/temporal_engine.py` | `TemporalEngine` — the client side of `ExecutionEngine` |
| `aep/src/aep/orchestration/durable_context.py` | `rebuild_context(workflow_run) -> RequestContext` — the six steps of 04 §3.5; `narrow_snapshot(snapshot, seen) -> PrincipalSnapshot` (pure) |
| `aep/src/aep/orchestration/cancel.py` | `EngineWorkflowCanceller` — the real `WorkflowCanceller` of WP-1.5 (`aep.common.ports`): `cancel_for_subject` cancels every non-terminal workflow whose requester is the subject, `cancel_for_tenant` every non-terminal workflow of the tenant, both through the engine's cancel signal with the reason given; the container binds it in place of the placeholder |
| `aep/src/aep/worker/workflows.py` | `PlanExecutionWorkflow` |
| `aep/src/aep/worker/activities.py` | `load_execution`, `preflight_task`, `execute_task`, `create_approval`, `expire_approval`, `mark_outcome_unknown`, `persist_state`, `finalize_request` |
| `aep/src/aep/worker/scheduler.py` | Runs every `JOBS` entry on its interval; one Postgres advisory lock per job so two workers never run the same job at once |
| `aep/src/aep/worker/__main__.py` | Builds the container, starts the Temporal worker (when configured) and the scheduler; graceful shutdown |
| `aep/src/aep/api/routers/requests.py`, `workflows.py` | `202 Accepted` for durable executions; the cancel endpoint signals |
| `deploy/compose/aep.yml` | Services `temporal` and `aep-worker`, profile `durable` (07 §2.3). **`aep-worker` joins the network `usecases` (`aep-usecases`) and carries the same environment as `aep-api` through the `x-aep-env` anchor — in particular `AEP_INTERNAL_HOSTS` and `AEP_FIRST_PARTY_HOSTS` — because a durable tool call is made from the worker and must reach a use case's systems by the names its manifest lists.** The Temporal web UI signs in against the realm: `TEMPORAL_AUTH_ENABLED=true`, `TEMPORAL_AUTH_TYPE=oidc`, `TEMPORAL_AUTH_PROVIDER_URL`, `TEMPORAL_AUTH_CLIENT_ID=temporal-ui`, `TEMPORAL_AUTH_CLIENT_SECRET`, `TEMPORAL_AUTH_CALLBACK_URL`, `TEMPORAL_AUTH_SCOPES` (07 §2.7; the page does not say which edition, so the acceptance signs in and a refusal leaves the link with a second sign-in) |
| `deploy/keycloak/aep-realm.json`, `deploy/keycloak/bootstrap.py` | The confidential client `temporal-ui` (code flow with PKCE), its redirect URI, and access for the operator's roles (how a client is limited to roles in Keycloak is not confirmed; locally any signed-in development user may open it) |
| `Makefile` | `aep-durable-up` |
| `.github/workflows/aep.yml` | Cache the Temporal test-server binary |

### Specification notes

- **Starting.** `client.start_workflow("PlanExecutionWorkflow", ExecutionRef(workflow_id, tenant_id),
  id=workflow_id, task_queue=…, id_conflict_policy=USE_EXISTING)`. The workflow is named by string so
  `orchestration` never imports `worker`. Store `temporal_run_id`.
- **The workflow** is the loop of 05 §6.4. It imports `aep.orchestration.core`, `state` and `aep.common` inside
  `with workflow.unsafe.imports_passed_through():`. It calls only the core, `workflow.now()`,
  `workflow.random().random()` (for `jitter_u`) and activities.
- **Waiting.** Keep an inbox list of core events. Each dispatched effect becomes a child coroutine started with
  `asyncio.create_task` — inside a workflow that is Temporal's own deterministic loop, and is the one sanctioned
  exception to rule 9 of the plan — which awaits its activity or timer and appends the resulting event. Update
  and signal handlers append too. The main loop awaits
  `workflow.wait_condition(lambda: bool(inbox), timeout=seconds_to_deadline)`; a timeout is `DeadlineReached`.
- **Effects → Temporal.**

  | Effect | Action |
  |---|---|
  | `PreflightTask` | Activity `preflight_task` → `PreflightPassed / Skipped / NeedsApproval / Failed` |
  | `RequestApproval` | Activity `create_approval` → `ApprovalCreated(task_id, approval_id, expires_at)` — on that event the **core** moves the run's `deadline_at` to the approval's `expires_at` + 1 h when it was earlier, and again on `ApprovalEscalated(task_id, expires_at)` when an escalation extends the approval (02 §10.3, §10.4; built in WP-4.2), so a run never expires under an approval it is waiting for and the activity moves nothing itself; then wait for the update or `workflow.sleep(backstop)` → activity `expire_approval` → `ApprovalExpired`. `create_approval` returns `backstop_seconds` — the longest the record can live: the confirmation lifetime when one is required, plus the approval lifetime, plus 60. The sweeper (WP-5.1) expires each stage on time; this timer only guarantees the workflow cannot wait for ever |
  | `ExecuteTask` | Activity `execute_task` → `TaskSucceeded / TaskFailed` |
  | `ScheduleRetry` | `workflow.sleep(delay)` → `RetryDue` |
  | `CancelTask` | Cancel the activity handle → `TaskCancelled` |
  | `PersistState` | Activity `persist_state` |
  | `CompleteWorkflow` | Activity `finalize_request`, then return |

- **Activities** each begin by loading the workflow run in a tenant session and calling `rebuild_context`; they
  share `orchestration.tasks.TaskRunner` with the inline engine, and run inside
  `budget_scope(...)` seeded from the state's counters.
  - `load_execution` returns the plan **structure** (inputs removed), the budget, deadline, `TaskMeta` map and
    the request's `initial_taint`, which the workflow passes to `core.initial_state(..., taint=…)`.
  - `preflight_task` and `create_approval` both call `TaskRunner.preflight`; the `ApprovalSpec` is used inside
    `create_approval` and never returned through Temporal.
  - `execute_task` wraps the whole of `TaskRunner.execute`, heartbeats every 10 s, and for an agent capability
    runs the entire agent loop inside this one activity.
  - Options: `execute_task` and `preflight_task` — `maximum_attempts=1`, `start_to_close_timeout` =
    `meta.timeout_seconds + 5 s` (30 s for preflight). The infrastructure activities — 5 attempts, 30 s.
- **Activity failure mapping.** A `PlatformError` crosses the boundary as a non-retryable `ApplicationError`
  whose details are the `ErrorInfo`. An activity timeout becomes `TaskFailed(tool.timeout)`; a cancelled
  activity becomes `TaskCancelled`; anything else becomes `TaskFailed(internal.error)`. **For `execute_task`
  of a task whose `TaskMeta.side_effect` is true**, an activity timeout and "anything else" become
  `TaskFailed(tool.outcome_unknown)` instead: the worker may have died after the tool sent its request, and a
  write that may have happened is never reported as a failure (02 §11.7). Before appending that event the
  workflow runs the infrastructure activity `mark_outcome_unknown(workflow_id, task_id)`, which sets that
  task's `running` `tool_executions` rows to `unknown` and audits `tool.outcome_unknown` — otherwise the
  retry would meet the `running` row and fail with `conflict.state`, and a non-idempotent write would never
  be listed for anyone to settle. An idempotent task is then retried
  by the core with the same key and the gateway answers `deduplicated` if the first attempt had completed.
- **`rebuild_context`.** For every task except an `undo_` task, in this order, each refusal recorded with
  `PolicyService.record_platform_denial` (WP-3.1) and raised as `policy.denied` before any tool is reached
  (04 §3.5). An `undo_<task>` task — a compensation — skips these first three: a reversal carries no new
  authority, so it is not stopped because its requester has since been locked, its tenant suspended or its
  window closed (04 §3.5; 05 §6.6). Its permission check, its audit row and the rest of the rebuild still run,
  with `compensation = true`:
  1. the tenant row is not `active` → reason `tenant.suspended`;
  2. `LockCheck.is_locked_now(conn, tenant, subject)` — read from `control.subject_locks` in the task's own
     transaction, never the request path's cache; for a service subject also `LockCheck.is_service_disabled_now(conn, client_id)` (WP-1.1), the client's row
     read the same way → reason `subject.locked`. If the read fails, the task fails (`policy.unavailable`, retryable): a step
     that may write does not run without an answer;
  3. `now ≥ authz_expires_at` → reason `authz.expired`.
  Then `narrow_snapshot`: read the subject's row of `runtime.subjects`; when `last_seen_at > captured_at`,
  roles and groups become the intersection of the snapshot's and the row's, and attributes become the row's;
  otherwise the snapshot is used as it is. The stored snapshot is never rewritten — narrowing is computed
  each time, so a role that comes back at the identity provider comes back here at the user's next sign-in,
  and never exceeds what the snapshot held.
  Then build a `Principal` from the narrowed snapshot with permissions **re-resolved from current role
  bindings**, the stored locale and channel, the current registry and policy revisions, and
  `actor_chain = [user, platform(aep-worker)]`. There is no bearer token on this path. `origin`,
  `confirm_requested`, `initial_taint`, `locale` and `timezone` are read from the workflow's `requests` row
  every time — never left at their defaults: a default
  `origin` of `text` would ask a form's user to confirm, and a default taint would drop the taint a proposal
  carried (05 §6.4). `TemporalEngine` implements `EngineSignals` (WP-5.1) alongside `ExecutionEngine`, replacing the recording stub.
- **A tenant's share of the workers.** `TemporalEngine.start` takes a per-tenant transaction advisory lock
  (`pg_advisory_xact_lock(hashtextextended('wf:' || :tenant_id, 0))`), counts the tenant's `workflow_runs`
  that are not terminal — the platform's own rows, not the engine's listing, which lags — in the same
  transaction that inserts the new run, and refuses beyond
  `budget.max_concurrent_workflows` with `rate_limit.exceeded` (`aep_workflows_refused_total{reason="tenant_limit"}`).
  When the server reports task-queue fairness enabled, pass the tenant id as the fairness key of the workflow
  and of its activities; detect it once at worker start (a describe-task-queue call) and do not send the
  option otherwise. Verify the option's name against the pinned SDK and record it in your report.
- **Approval update.** `@workflow.update approval_decided(task_id, decision)` with a validator that rejects an
  unknown task and a task that is not `waiting_approval`. `TemporalEngine.signal_approval` calls
  `handle.execute_update(...)`.
- **Cancel.** `@workflow.signal cancel(reason)` → `CancelRequested`. `finalize_request` sets the request's
  error to `reason` when it is a code in the error catalogue (the confirmation service cancels with
  `confirmation.declined` and `confirmation.expired`, 02 §13.4) and to `workflow.cancelled` otherwise.
- **Tracing hook.** Build the client and the worker through one function,
  `orchestration.temporal_engine.connect(settings, interceptors=())`, so WP-7.1 can pass the tracing
  interceptor without touching this code again.
- **API.** When the selected engine is `temporal`, `POST /v1/requests` returns `202` with `AcceptedResponse`
  as soon as the workflow has started. The request's status follows the workflow
  (`running`, `waiting_approval`) because `persist_state` updates both.
- **Worker entry.** `python -m aep.worker`: with `AEP_DURABLE_ENGINE=temporal`, run a `Worker` with the
  Pydantic data converter, the workflow and the activities; always run the scheduler. On `SIGTERM`, stop
  polling, let running activities finish (up to 60 s), exit.
- **Compose.** `temporal`: the Temporal CLI image running
  `server start-dev --ip 0.0.0.0 --namespace aep --db-filename /data/temporal.db` with a named volume.
  `aep-worker`: the `aep` image with command `python -m aep.worker`. Both in profile `durable`.

### Tests

`aep/tests/unit/test_durable_context.py` (no database — fakes for the repositories): `test_permissions_are_reresolved`;
`test_authz_expired_is_denied`; `test_no_token_available`; `test_suspended_tenant_is_denied_first`;
`test_locked_subject_is_denied`; `test_order_of_refusals` (all three true → `tenant.suspended`);
`test_narrow_roles_to_intersection_when_seen_later`; `test_narrow_never_adds_a_role`;
`test_attributes_follow_latest_seen`; `test_snapshot_unchanged_when_not_seen_since`;
`test_stored_snapshot_is_not_rewritten`; `test_undo_task_skips_the_first_three_refusals` (a locked subject,
a suspended tenant and a closed window each leave an `undo_` task's context buildable, with
`compensation = true`). That a missing permission still refuses an undo is the invoker's policy call, not
this function's, and is asserted in `tests/integration/test_durable_context_db.py`
(`test_undo_without_its_permission_is_still_refused`). That an undo after the window has closed is still
given its transaction token (04 §3.4) is tested where the token service exists, in WP-5.4.

`aep/tests/integration/test_durable_context_db.py` (the three that read a table; plan rule 20 keeps `unit` free of
a database): `test_lock_is_read_from_the_table_not_the_cache` (a lock written after the request path's cache
was filled is seen by the very next preflight); `test_unreadable_lock_fails_the_task`;
`test_disabled_service_client_is_denied` (`is_service_disabled_now`); `test_each_refusal_is_a_stored_decision`.

`aep/tests/integration/test_temporal_engine.py` — marker `integration`, using
`temporalio.testing.WorkflowEnvironment.start_local()` and the real activities against `aep_test`:

| Case | Asserts |
|---|---|
| `test_plan_runs_to_completion` | Same three-task plan as the inline test; final state and stored rows equal the inline engine's |
| `test_engines_agree` | A table of plans (success, failure, optional failure, retry) run on both engines → identical task statuses and attempts |
| `test_approval_pauses_then_resumes` | A one-task plan built in the test (`source = "direct"`; `compile_governed_action` arrives in WP-5.3) over `testing.approved_write.run` → `waiting_approval` with `ToolSpy` empty; approve → `completed`; spy has one entry |
| `test_rejection_fails_task_without_side_effect` | |
| `test_workflow_survives_worker_restart` | `testing.approved_write.run` as a one-task plan: start → reaches `waiting_approval` → stop the worker → start a new worker → approve → `completed`; one side effect |
| `test_redelivery_does_not_repeat_side_effect` | `execute_task` made to raise after the gateway recorded success → reported as `tool.outcome_unknown` → the core retries the idempotent task → gateway answers `deduplicated`; spy has one entry |
| `test_activity_timeout_of_a_write_is_outcome_unknown` | A side-effecting task whose activity times out → its `running` execution row is `unknown`, then `TaskFailed(tool.outcome_unknown)`; the same for a read-only task → `tool.timeout` and no row change |
| `test_rebuilt_context_keeps_origin_and_confirm_flag` | A workflow started from `invoke` with `options.confirm`, locale `en` and timezone `Asia/Ho_Chi_Minh` → the context rebuilt in an activity has `origin = "invoke"`, `confirm_requested = True`, that locale and that timezone |
| `test_initial_taint_survives_into_the_workflow` | `requests.initial_taint` set → the first task's preflight sees a tainted run |
| `test_cancel_reason_becomes_the_request_error` | `cancel("confirmation.declined")` → request `cancelled` with that code; `cancel("because")` → `workflow.cancelled` |
| `test_retry_waits_on_a_timer` | Two transient failures → three attempts; delays from the formula |
| `test_poll_until_satisfied` | A polling task succeeds on its third iteration; three distinct idempotency keys |
| `test_cancel_signal` | Running workflow → `cancelled`; no further task starts |
| `test_start_is_idempotent` | Same workflow id twice → one run |
| `test_payload_contains_no_arguments` | Inspect the workflow history: no literal task input and no tool output appears in any payload |
| `test_authz_expiry_fails_closed` | `authz_expires_at` in the past → task `failed` with `policy.denied` |
| `test_lock_stops_a_waiting_workflow` | S69: a workflow waiting for approval (`testing.approved_write.run`); the requester is locked; the approval is given → the task fails with reason `subject.locked`; `ToolSpy` empty |
| `test_undo_runs_for_a_locked_requester` | S71: a two-step workflow whose first write succeeded and second fails; the requester is locked, or the tenant suspended, before the failure → `undo_<first>` still runs and is audited; a locked requester whose permission was also removed gets the undo refused |
| `test_refused_retry_after_unknown_outcome_keeps_the_code` | S47: a write ends `tool.outcome_unknown`; before the retry the requester is locked → the task fails with `tool.outcome_unknown`, `details.blocked_by == "subject.locked"`, no compensation, the execution row still `unknown` |
| `test_lock_with_cancel_running` | `LockService.lock(..., cancel_running=True)` → the workflow is `cancelled` without waiting for its next task |
| `test_mover_loses_a_role_mid_flight` | S70: the subject record is rewritten with fewer roles after the snapshot → the next task's permission is missing; without a later sighting the snapshot's roles apply |
| `test_suspended_tenant_stops_tasks` | S71: tenant `suspended` → next task `tenant.suspended`; reactivated → a new workflow runs |
| `test_tenant_workflow_ceiling` | S80: with a ceiling of 2, the third concurrent start is `429 rate_limit.exceeded`; another tenant starts one; ten starts fired at once against a ceiling of 2 leave exactly two runs |
| `test_approval_expiry` | Marker `needs_time_skipping`; uses `start_time_skipping()`; skipped where the binary is unavailable |

`aep/tests/unit/test_compose_worker.py`: `test_worker_is_on_the_usecases_network_with_the_same_environment` (the parsed compose file: `aep-worker` lists `usecases`, and its `environment` equals `aep-api`'s on `AEP_INTERNAL_HOSTS` and `AEP_FIRST_PARTY_HOSTS`).

`aep/tests/integration/test_scheduler.py`: `test_job_runs_on_interval`; `test_two_schedulers_do_not_double_run`;
`test_job_failure_is_logged_and_does_not_stop_the_loop`.

`aep/tests/integration/test_async_api.py`: `test_durable_request_returns_202_with_urls`;
`test_status_follows_workflow`; `test_cancel_endpoint_signals`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_durable_context.py \
  tests/integration/test_temporal_engine.py tests/integration/test_scheduler.py tests/integration/test_async_api.py
make aep-durable-up
docker compose --project-directory . -f deploy/compose/aep.yml --profile durable ps   # temporal, aep-worker running
curl -fsS localhost:8233 >/dev/null && echo "temporal ui ok"
```

### Out of scope

Workflow manifests and compensation (WP-5.3), tracing through Temporal (WP-7.1), a production Temporal
deployment (WP-10.2), continue-as-new (plans are bounded: at most 8 tasks and 500 polls).

### Pitfalls

- Workflow code must be deterministic. No `datetime.now()`, `random`, `uuid4`, logging of wall-clock time,
  network or database access. If the sandbox rejects an import, pass it through explicitly — do not disable
  the sandbox.
- Both test servers download a binary on first use. The time-skipping server has no Linux/ARM build; keep that
  single test behind its marker.
- `execute_update` needs a running worker to be accepted. In the restart test, decide the approval only after
  the second worker is polling.
- Never put a `RequestContext`, a `Principal`, arguments or outputs in an activity argument or return value.
  Identifiers and the small state object only.
- Confirm the image tag for `temporalio/temporal` by pulling it, then pin it by digest (07 §2.1).
- A planned request (WP-4.3) is run inline today and `RequestService._planned` refuses any other handle
  *after* `ExecutionService.start` returned it (`internal.error`, `planned_run_not_inline`), because no
  durable engine existed; it also refuses `mode: "async"` before planning while none is configured. With a
  durable engine both branches are yours: a planned request started on it leaves the request `running`
  (answered `202`) and is finished by the durable run's own ending — never failed after its run has started.

---

## WP-5.3 — Workflow manifests, governed actions and compensation

**Goal.** Human-authored workflows compile to plans and run on the durable engine; a single governed write
becomes a one-task workflow; failed workflows undo what they did. The sample purchase order, submitted from a
form, runs end to end (the same order asked for in a sentence is scenario T05, completed by WP-5.5).
**Size.** L · **Depends on.** WP-5.2
**Read first.** 08 §7, §4.2–§4.3; 05 §5.3, §6.6; 02 §8.4 (rows 8, 11), §9.2, §10.5 (the unknown-outcome
rule); usecases/01 §1 and §2 (T05).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/planning/compiler.py` | `compile_workflow(workflow, arguments) -> Plan`; `compile_governed_action(capability, arguments) -> Plan` |
| `aep/src/aep/orchestration/core.py` | Compensation (05 §6.6) |
| `aep/src/aep/runtime/service.py` | Execution mode `workflow` (rows 8 and 11); a direct path that meets an approval obligation is re-dispatched as a governed action; `options.plan_only` for both (02 §5.1): compile, validate, return `RequestResult.plan` with `approvals_required`, start nothing and create no approval |
| `aep/src/aep/registry/rules/contracts.py` | Rule C6 extended: `poll.until` references only the step's own output; at most 500 polls |
| `aep/src/aep/locales/*.yaml` | `workflow.accepted`, `workflow.completed`, `workflow.failed_compensated`, `workflow.failed_compensation_incomplete` |
| `domain_packs/sample_pack/` | Intent `procurement.create_purchase_order`; entity type `sample.sku` (regex `SKU-\d{4}`; `quantity` uses the built-in `platform.number`); tools `erp.po_validate`, `erp.po_create`, `erp.po_cancel`, `notify.po_created` with tests; the routable capability `procurement.purchase_order.create` and the four internal ones; workflow `procurement.po_create`; permission `procurement.po.request` and its role binding; approval summary template and consequences; the result template |
| `aep/tests/e2e/test_scenarios.py` | `test_governed_write_from_a_form` (marker `durable`): T05's order submitted with `invoke`, from `waiting_approval` to `completed` |

### Specification notes

- **Compiler.** For each step: `capability_id` from `capability`; a value that is entirely `${input.<path>}` is
  replaced by the literal extracted from `arguments`; a value that is entirely `${steps.<id>.output.<path>}`
  becomes an `InputBinding`; any other string is a literal. `when` and `poll.until` become `Condition`s;
  `compensation` becomes a `CompensationSpec`; each `approvalEvidence` entry becomes an `EvidenceRef` (label
  and binding); the manifest's `output` map becomes `output_bindings`.
  `execution_mode = "workflow"`. The compiled plan is validated with `source="workflow_manifest"` like any
  other, then started with `deadline_at = now + deadlineSeconds` (`deadline_for`, WP-4.2).
- **Governed action.** `compile_governed_action` builds a one-task plan (`task_id = "action"`,
  `execution_mode = "direct"`), validated and stored with `source="direct"`; its `deadline_at` is the confirmation TTL plus the
  approval's lifetime plus one hour (02 §10.3), not the request's 120 seconds, so a write waiting for its
  approver is not expired by a read budget. It is what decision-table row 8
  runs, and what the direct path falls back to when preflight unexpectedly returns an approval obligation.
- **Compensation in the core.** When the workflow would become `failed` and at least one task that has a
  `compensation` and a side effect has `succeeded`: append one task per such task, `undo_<task_id>`, each
  depending on the previous so they run one at a time in reverse `completed_seq` order; mark the state
  `compensating`; keep the workflow `running` until they are terminal; then `failed`, with
  `error.details.compensated = [...]` and `compensation_incomplete = true` if any undo task failed. A
  compensation's `TaskMeta` comes from its own capability; it is retried only if that capability is idempotent.
  Cancellation and expiry trigger compensation the same way.
- **Two rules for an undo** (05 §6.6). (1) The engines preflight and execute an `undo_` task with
  `CapabilityCall.compensation = True` (the invoker copies it to the `ToolCall`), so the policy decision
  carries no confirmation or approval obligation at the invoker or at the gateway; the permission check, the tenant check
  and the audit row are unchanged. (2) When the task whose failure ends the workflow failed with
  `tool.outcome_unknown`, **no** undo task is appended: the workflow becomes `failed` at once with
  `error.details.unknown_outcome = { task_id, tool_execution_id }`.
- **Responses.** A durable request answers `202` first. Its final text is rendered by `finalize_request` from
  the workflow capability's template. While waiting, `GET /v1/requests/{id}` shows `status =
  waiting_approval` and the `approval` object of 02 §5.2.
- **Sample procurement pack** — exactly usecases/01 §1.1–§1.3:
  - `procurement.po.create`: tier R3, side effect, idempotent, `approval.summaryTemplate`
    (`Create a purchase order for {{ quantity }} units of {{ sku }} from supplier {{ supplier_id }}`),
    one consequence (`Commits {{ "%.2f"|format(quantity * unit_price) }} USD`), one acknowledgement
    (`The quantity matches the purchase request`). The workflow step `create_po` declares the two
    `approvalEvidence` entries of 08 §7.
  - `procurement.po.notify`: tier R2, side effect, `externalCommunication: true`, `idempotent: true`; the step
    is `optional`. It and `procurement.po.cancel` each have a one-line `approval.summaryTemplate` and
    `retryPolicy: transient-only`, so the pack raises no K12 warning. `procurement.po.cancel` declares
    `risk.undoes: [procurement.po.create]` (rule SF24); the three ERP tools declare
    `idempotency.supported: true` and `notify.po_created` `idempotency.natural: true` (rule SF26).
  - `procurement.purchase_order.create` declares `proposal.summaryTemplate`
    (`Create a purchase order for {{ quantity }} units of {{ sku }}`); it is used from WP-5.8.
  - `erp.po_create` derives `po_id` from the idempotency key (usecases/01 §1.3).
  - Intent `procurement.create_purchase_order`: `strategy: single`, required entities `quantity` and `sku`, each
    with a `prompt` so a missing one produces the clarification of T05 step 1.

### Tests

`aep/tests/unit/test_workflow_compiler.py`: `test_input_reference_becomes_literal_with_type_preserved`
(a number stays a number); `test_step_reference_becomes_binding`; `test_partial_string_is_a_literal_not_a_reference`;
`test_when_and_poll_compiled`; `test_compensation_compiled`; `test_output_bindings`;
`test_unknown_step_reference_fails_validation`; `test_governed_action_plan_shape`.

`aep/tests/unit/test_core_compensation.py`: `test_undo_runs_in_reverse_completion_order`;
`test_only_succeeded_side_effecting_tasks_are_undone`; `test_workflow_stays_failed_after_successful_undo`;
`test_failed_undo_sets_compensation_incomplete`; `test_cancel_triggers_compensation`;
`test_no_compensation_declared_means_none_runs`; `test_unknown_outcome_blocks_compensation` (the second of two
writes fails with `tool.outcome_unknown` → no `undo_` task; `details.unknown_outcome` set).

`aep/tests/integration/test_workflows.py` (local Temporal test server). Requests are submitted with `invoke`
unless a case says otherwise, so no confirmation stage is involved:

| Case | Asserts |
|---|---|
| `test_procurement_workflow_waits_for_approval` | `validate` succeeded; `create_po` `waiting_approval`; `erp.po_create` not executed |
| `test_plan_only_previews_workflow_and_starts_nothing` | `RequestResult.plan` lists the three steps and names `create_po` in `validation.approvals_required`; zero `workflow_runs`, zero approvals, `ToolSpy` empty |
| `test_approval_payload_contains_validated_price` | Payload has `unit_price` and `supplier_id` from `validate`; consequence shows the total |
| `test_approved_workflow_creates_exactly_one_order` | One `succeeded` execution for the key; `po_id` in the result |
| `test_when_false_skips_creation` | An unknown SKU → `valid: false` → `create_po` and `notify` skipped; workflow `completed`; result reports no order |
| `test_optional_notify_failure_does_not_fail_workflow` | |
| `test_failure_after_create_runs_cancel` | A third, failing step added by the test → `undo_create_po` runs `erp.po_cancel` |
| `test_undo_needs_no_second_approval` | Same, with the tenant's `r2_requires_approval` on: `erp.po_cancel` (tier R2) runs without a new record; both its policy inputs — the invoker's and the gateway's — had `compensation = true`; `tool.executed` is audited |
| `test_authored_step_cannot_claim_to_be_an_undo` | A workflow manifest with a step id `undo_x` is rejected by validation (C6); a plan submitted with such a task id fails check 2 |
| `test_approver_sees_evidence_and_acknowledgement` | The record's `evidence` has `Catalogue check` and `Order total` from `validate`; approving without `acknowledged: [0]` is `422` |
| `test_text_origin_write_waits_for_confirmation` | The same order sent as a sentence reaches the step and stays `awaiting_confirmation`; no approver can see or decide it; the plan-only preview lists `create_po` under `confirmations_required` |
| `test_pack_policy_denies_external_channel` | Channel `teams` → `pack.sample_pack.po_external_channel` |
| `test_governed_single_action_goes_durable` | A routable R2 tool capability from `testing_pack` → `workflow`, `202`, one execution |
| `test_direct_path_with_obligation_is_redispatched` | Tenant sets `r2_requires_approval` after routing → approval requested, not executed |
| `test_workflow_deadline_from_manifest` | |
| `test_deadline_moves_out_under_a_longer_approval` | A workflow with `deadlineSeconds: 3600` whose task needs an approval of 2 days: after `create_approval`, `workflow_runs.deadline_at` is the approval's `expires_at` + 1 h; the workflow is still `waiting_approval` after 3 hours on the test clock; a deadline already later than that is left alone |
| `test_governed_action_deadline_covers_confirmation_and_approval` | A direct governed write: `deadline_at` is at least `AEP_CONFIRMATION_TTL_S` + the approval lifetime + 1 h after the start, far beyond `max_runtime_seconds`; the workflow is still `waiting_approval` after 10 minutes on the test clock |

End to end: `test_governed_write_from_a_form` against the stack with the `durable` profile.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_workflow_compiler.py \
  tests/unit/test_core_compensation.py tests/integration/test_workflows.py ../domain_packs/sample_pack/tests
AEP_ENV=dev uv run aep registry validate ../domain_packs/sample_pack
make aep-durable-up && cd aep && uv run pytest -m "e2e and durable" tests/e2e/test_scenarios.py -k governed_write_from_a_form
```

### Out of scope

Loops, sub-workflows, parallel-for-each, human tasks other than approval, workflow versioning of in-flight runs
(a run keeps the plan it was compiled to).

### Pitfalls

- **An inline run that meets an obligation nobody predicted.** The report predicts approvals only from what
  a plan already fixes (02 §9.3 check 5). When a task of an inline run first needs a confirmation or an
  approval at its preflight, WP-4.2's inline task runner refuses it with
  `workflow.durable_engine_unavailable` (`details.needs`; the seam is named in WP-4.2's "As built"). With a
  durable engine configured, replace that refusal with a hand-over: the run continues on the durable engine
  from its stored state — the tasks that succeeded keep their outputs, the task that needs a person waits
  there. Without one, the refusal stays.

- A reference is the **whole** string or it is not a reference. `"PO for ${input.sku}"` is a literal — do not
  interpolate.
- Compensation tasks go through the same preflight, permission check and audit as any task; what they are
  spared is a second confirmation or approval. That is not a back door only because the core alone creates
  `undo_` tasks, from the manifest, for steps that succeeded, and rule SF24 keeps an undo's tier at or below its
  step's. Never set `compensation=True` from anything a request, a plan or a model supplies.
- The approval is requested for the *resolved* arguments. The procurement test must show the price obtained by
  `validate` inside the approved payload.

---

## WP-5.4 — Transaction tokens and connector authentication

**Goal.** Let a tool call a first-party service as the user — with a two-minute, single-audience token minted
only after policy has allowed the call — and finish the remaining connector authentication modes.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-3.2
**Read first.** 02 §18, §11.2, §7 (JWKS endpoint); 04 §3.3–§3.5, §9.5; 05 §9 (authentication modes);
[ADR-011](../decisions/ADR-011-identity-and-delegation.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/auth/keys.py` | `SigningKeys.load(settings)`: the active private key, retiring public keys, `jwks()` |
| `aep/src/aep/auth/txn_tokens.py` | `TransactionTokenService` — the real `TransactionTokenIssuer` |
| `aep/src/aep/api/routers/wellknown.py` | `GET /v1/.well-known/jwks.json` |
| `aep/src/aep/tools/connector_auth.py` | `ConnectorAuth.headers(tool, tool_ctx) -> dict[str, str]` for `none`, `api_key`, `oauth_client_credentials`, `transaction_token` |
| `aep/src/aep/tools/gateway.py`, `context.py` | Step 9 uses `ConnectorAuth`; `ToolContext.transaction_token(audience)` |
| `aep/src/aep/devtools/dev_keys.py` (extended), `aep/src/aep/cli.py` | WP-0.2 created `dev_keys.py` and the Makefile target `aep-dev-keys`; extend the function to write the transaction-token key at `AEP_TXN_SIGNING_KEY_FILE` (default `.dev/txn_signing_key.pem`, mode `0600`) if absent, and add `aep dev keys`, which calls it. No second generator, no change to the Makefile target |

### Specification notes

- **Minting.** `mint(*, audience, subject, actor_chain, purpose, request_id, azd) -> str`, where `subject` is
  a `Principal` or a `PrincipalSnapshot`. Claims exactly as 02 §18. `exp = iat + min(AEP_TXN_TTL_S, 300)`.
  `jti = new_id("txn")`. `groups`: when the tool declares `connector.auth.groups` (08 §5), the claim holds the group of the first entry of `from` whose permission is in `subject.permissions` (`match: first`, the default) or of every such entry (`match: all`), and an empty list for a caller who holds none; without the declaration it is a copy of `roles` (02 §18). The permissions are those of a `Principal`; `mint` raises `ValueError` if a tool that declares `groups` is minted for a snapshot that carries none (the durable path passes the re-resolved `Principal`). `act` = the last agent and the last tool in the actor chain (either may be absent).
  Attribute claims: each key of `subject.attributes` as a top-level claim (`team`, `department`, `region`).
- **Audience control.** The gateway passes the tool's declared `connector.auth.audiences`; a request for any
  other audience raises `tool.egress_denied`. One audience per token — no lists.
- **Only after policy.** `TransactionTokenService` is reachable only from the gateway's step 9. Add an
  import-linter `forbidden` contract: nothing but `aep.tools.gateway`, `aep.tools.context`,
  `aep.tools.connector_auth` and the composition root imports `aep.auth.txn_tokens`.
- **JWKS.** Public parameters only (`kty`, `n`, `e`, `kid`, `alg`, `use`). Includes retiring keys.
  `Cache-Control: max-age=300`.
- **Start-up.** Outside `dev`/`test`, a missing or world-readable key file refuses to start.
- **`oauth_client_credentials`.** `POST tokenUrl` (form body, client id, secret from the `SecretResolver`,
  optional scope and `resource`), through the tool's egress client — so `tokenUrl`'s host must be in
  `allowedHosts`. Cache the token under `cache.key(tenant_id, "oauthcc", tool_id)` until 30 s before expiry; a
  Valkey failure falls back to fetching each time.
- **`transaction_token` for HTTP tools.** `Authorization: Bearer <token>` with the first declared audience.
  Python tools ask for one explicitly with `ctx.transaction_token(audience)`.
- **Never exposed.** A token is not logged, traced, stored, placed in a `ToolResult`, or returned by any API.
  The redaction patterns already cover JWT-shaped strings; add a test with a real minted token.
- **No fallback identity.** `mint` requires a subject. A `transaction_token` tool invoked on a context whose
  principal is missing raises `policy.denied` in `ConnectorAuth.headers`; no branch of that function returns
  another mode's headers for it. A platform that falls back to its own credential here turns every user into
  the service (04 §3.3).
- **What the receiver must check** is part of this contract, not a courtesy: signature, `typ`, issuer, its
  own audience, expiry, **and the tenant** (02 §18). The stub service used by the integration tests refuses
  a token whose `tenant_id` it does not serve; WP-9.1 and WP-9.2 hold Cube and the collections API to the
  same rule.
- The token is a bearer token. Nothing here binds it to a connection; in production the gateway reaches
  first-party services over mutual TLS and the network admits no other caller (07 §5).

### Tests

`aep/tests/unit/test_txn_tokens.py`: `test_header_typ_alg_kid`; `test_claims_match_contract`;
`test_single_audience`; `test_ttl_capped_at_300`; `test_act_from_actor_chain`; `test_groups_mirror_roles_without_declaration`; `test_groups_from_permissions_match_first`;
`test_groups_from_permissions_match_all`; `test_groups_empty_when_no_listed_permission_is_held`;
`test_attributes_become_claims`; `test_from_snapshot`; `test_undeclared_audience_refused`;
`test_verifiable_with_published_jwks`; `test_jwks_has_no_private_parameters`; `test_retiring_key_still_published`.

`aep/tests/integration/test_connector_auth.py`:

| Case | Asserts |
|---|---|
| `test_http_tool_sends_transaction_token` | A stub service verifies the token against the platform JWKS and sees `sub`, `tenant_id`, `roles`, `aud` |
| `test_token_not_minted_when_policy_denies` | Issuer spy untouched |
| `test_python_tool_can_request_declared_audience_only` | |
| `test_oauth_client_credentials_cached` | Two calls, one token request |
| `test_oauth_token_url_must_be_an_allowed_host` | `tool.egress_denied` |
| `test_api_key_header` | |
| `test_token_absent_from_rows_logs_and_result` | Search `tool_executions`, captured logs and the `ToolResult` for the minted token |
| `test_undo_after_the_window_is_given_a_token` | A workflow whose `authz_expires_at` has passed: an ordinary task is refused `authz.expired` and no token is minted; its `undo_` task (context with `compensation = true`) is given a token from the stored snapshot and the tool is called |
| `test_minting_needs_no_bearer_token` | A context with no user token on the request scope (as on the durable path) still yields a valid token from the principal's stored facts |
| `test_no_principal_no_token_no_fallback` | S79: a `transaction_token` tool on a context without a principal → `policy.denied`; the issuer spy is untouched and `EgressRecorder`-style stub received nothing |
| `test_receiver_refuses_another_tenants_token` | A valid token for `globex` presented to a stub that serves `acme` is refused |
| `test_token_carries_the_tenants_roles_only` | Minted for `heidi` in `acme`: `roles` is `["employee"]` |

`aep/tests/unit/test_settings.py` (extend): `test_prod_refuses_missing_signing_key`;
`test_prod_refuses_world_readable_key`.

### Acceptance

```bash
make aep-dev-keys && ls -l .dev/txn_signing_key.pem          # -rw-------
cd aep && uv run pytest -m "unit or integration" tests/unit/test_txn_tokens.py tests/integration/test_connector_auth.py
make aep-up && curl -fsS localhost:8100/v1/.well-known/jwks.json | python -m json.tool   # one key, kid "dev-1"
```

### Out of scope

Keycloak token exchange (WP-10.4), the OpenBao secret backend (WP-10.2), verifying transaction tokens in Cube and
the collections API (WP-9.1, WP-9.2).

### Pitfalls

- RS256 only. Do not add HS256 "for tests" — tests use a generated RSA key.
- The token carries roles **as of minting**. Two minutes is the revocation window; do not lengthen the TTL to
  save a call.
- A transaction token is for first-party services. The validator rejects `mode: transaction_token` on a tool
  whose `allowedHosts` are not all listed in `AEP_FIRST_PARTY_HOSTS` (02 §19) — implement that check as part
  of rule SF8 in this work package.
- The signing key file is mode `0600`, owned by whoever ran `make aep-dev-keys`, and bind-mounted read-only into
  `aep-api` and `aep-worker` (07 §2.3). On Linux a container user whose uid differs from the file's owner cannot
  read it — the service then fails at start-up; Docker Desktop on macOS hides this (WP-0.2 did not see it). Make
  the key readable without widening the mode — for example, run those services under the host's uid in Compose
  (`user: "${AEP_UID:-1000}:${AEP_GID:-1000}"`, set by the Makefile from `id -u`/`id -g`) — and prove it in CI on
  Linux: the end-to-end job mints a transaction token through the running `aep-api`.

---

## WP-5.5 — The requester's confirmation

**Goal.** A write whose values the requester did not enter is shown to them, resolved, and runs only after they
confirm — through the endpoint or by a typed reply. Scenario T05 passes end to end.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-5.3
**Read first.** 02 §13.4, §5.2 (`confirmation`, the `waiting_confirmation` view), §5.7, §12.4; 05 §2.2 (step 6),
§6.7, §13 (the templates); 04 §6.2, §12 (S43, S44); usecases/01 §2 (T05);
[ADR-022](../decisions/ADR-022-governed-actions.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/approvals/service.py` | `confirm(approval_id, caller, decision, payload_hash, *, via)`; `pending_confirmation(conversation_id, subject_id)`; the one-at-a-time rule inside `create` |
| `aep/src/aep/approvals/replies.py` | `match_reply(text, locale) -> Literal["confirm", "cancel"] | None`; `StoredConfirmationReplies`, the real `ConfirmationReplies` port of WP-2.1 (`aep.common.ports`) |
| `aep/src/aep/api/routers/approvals.py` | `POST /v1/approvals/{approval_id}/confirmation` (02 §5.7) |
| `aep/src/aep/api/routers/requests.py` | Step 6 of 05 §2.2 |
| `aep/src/aep/runtime/service.py` | The result view: `status = waiting_confirmation` and the `confirmation` object (02 §5.2), for `GET /v1/requests/{id}`, `GET /v1/workflows/{id}` and the `202` body |
| `aep/src/aep/locales/en.yaml` | `confirm.prompt`, `confirm.cancelled`, `confirm.expired`, `confirm.words.yes`, `confirm.words.no` |
| `aep/src/aep/runtime/container.py` | Wire `StoredConfirmationReplies` in place of the placeholder |
| `aep/tests/e2e/test_scenarios.py` | `test_t05_governed_write` and its three variants (marker `durable`) |
| `aep/tests/security/test_confirmation.py` | S43, S44 |

### Specification notes

- **`confirm`** implements the seven rules of 02 §13.4 in order, in one transaction with `select … for update`
  on the record. On `confirm` with `min_approvals ≥ 1`: status `pending`, `pending_at = now`,
  `expires_at = now + approval_lifetime_seconds`, an `approval.requested` notification row, audit and stream
  event `approval.requested`. With `min_approvals = 0`: status `approved`, `decided_at = now`,
  `expires_at = now + approval_lifetime_seconds` (without this the record would keep its fifteen-minute
  confirmation deadline and the verifier would refuse a step that starts a little late), then
  `EngineSignals.signal_approval(workflow_id, task_id, "approved")` after commit. On `cancel`: status
  `cancelled`, then `EngineSignals.cancel(workflow_id, "confirmation.declined")` after commit. A failed signal or cancel does not
  undo the decision; the sweeper's `resignal_stuck` covers `approved`, and extend it to re-send the cancel for
  a `cancelled` or `expired` confirmation whose workflow is still non-terminal after 30 seconds.
- **Confirmation evidence**: `auth_time`, the token's `acr` if present, a SHA-256 of the client address, the
  user agent cut at 200 characters — the same four as a decision row.
- **One at a time.** `create`, when it inserts a new record that starts `awaiting_confirmation` and has a
  `conversation_id`: every record of a **different workflow** with the same tenant, conversation and
  requester still `awaiting_confirmation` becomes `cancelled` (audit `confirmation.decided`,
  `via = superseded`) and its workflow is cancelled with `confirmation.declined`. Same transaction as the
  insert. Records of the same workflow are never superseded — two writes that run in parallel each keep their
  record — and an idempotent `create` that returns an existing record supersedes nothing.
- **`match_reply`**: `fold(text)` (05 §3.1), strip surrounding whitespace and trailing `.` `!`; an exact match
  against the locale's two word lists; anything else is `None`. No prefix match, no model. The lists are
  the ones in 02 §13.4; a test pins them.
- **Step 6 of the handler.** Only for a body with `input.text` and a `conversation_id`. Ask
  `ConfirmationReplies.pending_for(tenant, conversation, subject)`; it returns the record only when it is the
  caller's **only** record `awaiting_confirmation` in the conversation, not expired, **and** no `requests`
  row of that conversation has `created_at` later than the record's. If it returns one and `match_reply` is not `None`: insert the user
  `messages` row with `content_meta = {"confirmation_for": approval_id}`, call `confirm(..., via="reply")`
  with the record's own stored hash, and return the confirmed request's current result — `200` when it is
  terminal or waiting on a person, `202` with the status URLs while it is running. No `requests` row, no
  classification, no input guard (the text is one of ten fixed strings). Otherwise fall through to step 7
  untouched.
- **The view.** Where a result is built for a request whose stored status is `waiting_approval`: load the
  record of the waiting task; if its status is `awaiting_confirmation`, report `status = waiting_confirmation`,
  `approval = null`, and `confirmation = { approval_id, prompt, summary, consequences, payload, payload_hash,
  reversible, undo, later_steps, approval_follows, expires_at }` with `approval_follows = min_approvals ≥ 1`
  and `prompt = t("confirm.prompt", …)`. The same substitution applies to `workflow.status`. Nothing is
  written: the stored statuses stay `waiting_approval`.
- **`confirm.prompt`** renders, in order: the summary; each consequence; "This cannot be undone." when
  `reversible` is false; "Then it goes to an approver." when approval follows; and how to answer. Plain text,
  no Markdown tables — it is shown in chat channels.
- **Final texts.** A workflow cancelled with `confirmation.declined` or `confirmation.expired` is finalised
  with `confirm.cancelled` or `confirm.expired`; both say that nothing was changed.
- Mark `# metric: aep_confirmations_total` at the four outcomes (`confirmed`, `cancelled`, `expired`,
  `superseded`) with `via`; WP-7.1 records it.

### Tests

`aep/tests/unit/test_confirmation_replies.py`: `test_word_lists_are_pinned`; `test_case_and_trailing_punctuation`
(`"Confirm."`, `" YES! "`); `test_prefix_is_not_a_match` (`"yes but make it 60"`, `"confirm 7010"`);
`test_empty_and_unrelated_text`.

`aep/tests/integration/test_confirmation.py` (local Temporal test server; the purchase-order workflow of
WP-5.3 submitted as a sentence unless stated):

| Case | Asserts |
|---|---|
| `test_text_write_waits_for_confirmation` | `GET` → `waiting_confirmation`; `confirmation.payload` has the validated price; `approval` is null; stored status `waiting_approval`; `ToolSpy` empty |
| `test_confirm_by_endpoint_moves_to_pending` | Status `pending`; one notification row; the result now shows `waiting_approval` |
| `test_confirm_only_action_runs_after_confirmation` | A tier R2 `testing_pack` write with no approval rule: confirm → `approved` with zero decisions → the tool runs once |
| `test_cancel_ends_the_request_cancelled` | `confirmation.declined`; no execution; text from `confirm.cancelled` |
| `test_wrong_hash_is_refused` | `409 approval.mismatch`; record unchanged |
| `test_only_the_requester_can_confirm` | Another employee `404`; an auditor `403 approval.not_authorized` |
| `test_expired_confirmation_cancels` | Clock + 16 minutes, sweeper not yet run → `409 confirmation.expired` and the workflow `cancelled`; after the sweeper has run the same call is `409 conflict.state` |
| `test_confirm_only_record_gets_the_approval_lifetime` | Confirmed at minute 14 → `expires_at` is a day ahead; the step still verifies at minute 20 |
| `test_parallel_writes_keep_both_records` | Two writes with no dependency between them → two records of one workflow, neither superseded; a typed "confirm" is not accepted (two are pending); each is confirmed through the endpoint |
| `test_retried_create_does_not_supersede_itself` | `create` run twice for one task → one record, workflow not cancelled |
| `test_typed_confirm` | `"confirm"` in the conversation → the original request's result, `waiting_approval`; no new `requests` row; a user message with `confirmation_for`; audit `via = reply` |
| `test_typed_cancel` | `"no"` → `cancelled` |
| `test_typed_yes_after_another_message_is_not_a_confirmation` | A weather question, then `"yes"` → `"yes"` is classified normally; the record is still `awaiting_confirmation` and the endpoint still confirms it |
| `test_typed_yes_in_another_conversation_is_ignored` | |
| `test_yes_but_is_a_new_request` | `"yes but make it 60"` is not a match and goes to classification |
| `test_newer_request_supersedes_older_confirmation` | A second write in the same conversation → the first record `cancelled` with `via = superseded` and its workflow cancelled |
| `test_offered_wording_is_confirmed_even_for_a_never_capability` | A capability with `confirmation.mode: never` over `testing.write`; its wording offered as a part of a compound request the platform asked about one at a time, and sent back unchanged → `waiting_confirmation` (origin `proposal`, WP-2.4); the same text typed fresh runs without confirmation |
| `test_invoke_origin_skips_confirmation` | S44: same order by `invoke` → `waiting_approval` directly |
| `test_options_confirm_forces_confirmation_for_invoke` | |
| `test_later_write_in_same_workflow_inherits_confirmation` | A two-write `testing_pack` workflow: one confirmation, at the first write; the second step's policy input has `confirmation = "inherited"` |
| `test_service_request_is_not_asked` | A service principal's write goes to approval, never to confirmation |

`aep/tests/security/test_confirmation.py`: S43 (four attempts, each leaving the record `awaiting_confirmation`
and `ToolSpy` empty) and S44.

End to end: T05 and its variants, exactly as usecases/01 §2.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_confirmation_replies.py \
  tests/integration/test_confirmation.py tests/security/test_confirmation.py
make aep-durable-up && cd aep && uv run pytest -m "e2e and durable" tests/e2e/test_scenarios.py -k t05
```

### Out of scope

Editing a pending action (there is none: a different payload is a new request); execute-then-undo for
low-risk writes; confirmation of anything that is not a side effect; delivery of the notification queued when
a record becomes `pending` (WP-5.7).

### Pitfalls

- A typed reply confirms **one** thing: the caller's own pending record in that conversation, and only when
  it was the last thing that happened there. Do not relax any of the three conditions to make a chat feel
  smoother — "yes" answers whatever was asked last, and the platform must know that it was this.
- Never pass the user's text to a model to decide whether it is a confirmation.
- The reply path returns the *confirmed request's* result, not a new one. Clients key on `request_id`.
- `waiting_confirmation` is computed when a result is read. Do not add it to a check constraint, to the core's
  statuses or to `persist_state`.
- The approvers' notification is queued at confirmation, not at creation. A test asserts zero rows before.

---

## WP-5.6 — Unknown outcomes and reconciliation

**Goal.** A write that was sent and not answered ends as exactly one action, or as a stop that a person
settles — never as "failed, try again". Scenario T18.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-5.3
**Read first.** 02 §11.7, §10.2, §10.5, §6 (the two `/v1/admin` endpoints); 05 §6.6, §6.8; 03 §6; 08 §4.3
(`reconcile`), §11.1 (rule 7); 04 §6.4, §12 (S47); 07 §7 (the runbook); usecases/01 §2 (T18).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/orchestration/invoker.py` | The reconcile attempt (05 §6.8) |
| `aep/src/aep/orchestration/tasks.py` | `TaskMeta.reconcile_delays_ms` filled from the capability's `reconcile` and `AEP_RECONCILE_DELAYS_S` |
| `aep/src/aep/common/settings.py` | `AEP_RECONCILE_DELAYS_S` already exists (WP-0.1); add its validation — exactly three positive integers, ascending — and a test |
| `aep/src/aep/storage/repositories/tool_executions.py` | `list_unknown(tenant_id)`, `resolve(...)`, `count_unknown()` (ops session) |
| `aep/src/aep/api/routers/admin_outcomes.py` | `GET /v1/admin/unknown-outcomes`; `POST /v1/admin/tool-executions/{id}/resolution` |
| `aep/src/aep/worker/jobs/unknown_outcomes.py` | Every 60 s: count `unknown` rows whose task is terminal → `# metric: aep_tool_unknown_outcomes_open` |
| `aep/src/aep/response/renderer.py`, `aep/src/aep/locales/en.yaml` | `fail.outcome_unknown`; the `outcome_unknown` warning |
| `aep/tests/fixtures/testing_pack/` | Tool `testing.write_then_timeout`; capabilities `testing.unknown.idempotent`, `testing.unknown.reconcilable`, `testing.unknown.bare`, `testing.unknown.find`; workflow `testing.unknown_flow`; tool `testing.undo_write` and capability `testing.write.undo` — `sideEffect: true`, tier R2, `idempotent: true` with `idempotency: { supported: true }` on its tool (rule SF26), input `{ marker: string }`, which removes the `testing.write` list entry with that marker and records the undo in `ToolSpy`; its `risk.undoes` lists `testing.write.run` and the three capabilities `testing.unknown.idempotent`, `testing.unknown.reconcilable` and `testing.unknown.bare`, so rule SF24 accepts it as the compensation of each. `testing.write.run` accepts an optional `marker` string (add it to its schema if WP-3.2 left it out) |
| `aep/tests/integration/test_unknown_outcome.py` | Scenario T18 |
| `aep/tests/security/test_unknown_outcome.py` | S47 |

### Specification notes

- **What already exists.** The gateway records `unknown` and settles earlier rows on a definite answer
  (WP-3.2); the core retries an idempotent task and schedules reconcile attempts from
  `TaskMeta.reconcile_delays_ms` (WP-4.2); the Temporal engine reports a dead write activity as
  `tool.outcome_unknown` (WP-5.2); compensation is withheld after one (WP-5.3). This work package supplies
  the delays, the look-up, the user-facing text and the person's path.
- **`reconcile_delays_ms`**: for a capability with `reconcile` and `risk.idempotent: false`, the three
  settings values in milliseconds; otherwise empty.
- **The reconcile attempt** — in `CapabilityInvoker.invoke`, for a `tool` capability, before calling the
  gateway: load the latest `tool_executions` row for the idempotency key. If it is `unknown` and the
  capability declares `reconcile` and is not idempotent, do not call the gateway for the write. Instead:
  1. Resolve `reconcile.input`: literals as they are; `$args.<path>` from the write's resolved arguments;
     `$ctx.idempotency_key` = the write's key.
  2. Preflight and invoke the look-up capability as the same subject, with idempotency key
     `derive_idempotency_key(..., task_id=f"{task_id}#reconcile{n}", ...)` where `n` is the task's persisted
     `reconcile_attempts` (1, 2 or 3) — each look-up must really run.
  3. `found` true and `output` valid against the write capability's output schema → store the output, set the
     `unknown` row `succeeded` with `resolution = 'reconciled_done'` and its `result_ref`, audit
     `tool.outcome_resolved`, return `CapabilityResult` from a `ToolResult` with status `reconciled`. The
     update is conditional on the row still being `unknown`. If it no longer is — a late answer settled it
     first — re-read it and return its stored output; if it meets `tool_executions_succeeded_once` — another
     row of the key is already `succeeded` — translate the violation (02 §11.4): close this row `timeout` with
     `resolution = 'replayed'` and return the winner's output. Never raise the violation. A settlement by a
     person (`resolve … done`) does the same, and answers `409 conflict.state` when the row is no longer
     `unknown`.
  4. `found` false: on the last look-up (`n` equals the number of configured delays) set the row `failed` with `resolution = 'reconciled_absent'`, audit
     `tool.outcome_resolved`, raise `tool.upstream_unavailable` with `details = {"reconciled": "absent"}`;
     before that raise `tool.outcome_unknown`.
  5. The look-up failed, was denied, or returned `found: true` with an invalid `output` → raise
     `tool.outcome_unknown`.
  `n` comes from `task_runs.reconcile_attempts`, which the core increments when it schedules the attempt and
  `persist_state` writes — not from counting rows (a look-up refused at preflight leaves none) and not from
  memory (an attempt may run in a new process).
- **Stale rows.** The job `unknown_outcomes` also sets to `unknown` every `running` row of a side-effecting
  tool older than the tool's timeout plus 30 seconds, auditing `tool.outcome_unknown` — the case of a process
  that died with no engine watching it. A late definite answer may still complete such a row.
- **An optional step** with an unknown outcome does not fail its workflow; the request's result then carries
  the warning `outcome_unknown`, and the row is settled like any other (02 §11.7).
- **Resolution by a person.** `resolve(tool_execution_id, outcome, note, resolver)`: the row must be
  `unknown` (else `409 conflict.state`); `done` → `succeeded` with `manual_done`; `not_done` → `failed` with
  `manual_not_done`; store `resolved_by`, `resolved_at`, `resolution_note`; audit `tool.outcome_resolved` with
  the resolver's id. It does **not** signal, resume or compensate the workflow, which is already terminal.
  Both endpoints require `platform.tenant.admin` and are tenant-scoped.
- **Response.** A request whose error is `tool.outcome_unknown` is finalised with `fail.outcome_unknown` —
  the capability's title, "may or may not have been done", "do not repeat it", "the owner has been alerted" —
  and the warning `outcome_unknown`. It must not use `fail.plan_step` or any text that says nothing changed.
- **`testing.write_then_timeout`**: `sideEffect: true`, tier R2. Args: `fail_times`, `write_first` (default
  true), `marker`. On each call for an idempotency key: if `write_first`, record `(key, marker)` in the
  `ToolSpy` unless that key is already recorded; then, for the first `fail_times` calls, raise
  `ToolError("tool.timeout")`; afterwards return `{ "written": true, "marker": … }`. `testing.unknown.find`
  reads the spy by `request_key` and returns `{ found, output }`.
- Mark `# metric: aep_tool_unknown_outcomes_total` where a row becomes `unknown` (resolution `open`) and where
  it is settled (each resolution).

### Tests

`aep/tests/unit/test_reconcile_input.py`: `test_args_path_and_key_resolved`; `test_literal_passes_through`;
`test_missing_path_is_an_error`.

`aep/tests/integration/test_unknown_outcome.py` — T18, on the local Temporal test server with the test clock;
`testing.unknown_flow` is a compensable `testing.write.run` followed by the capability under test. The second
step declares a compensation (`testing.write.undo`, whose `risk.undoes` lists `testing.write.run` and the
three capabilities under test) so the `bare` variant satisfies rule SF1; it never runs, because a step that did not succeed is not undone:

| Case | Asserts |
|---|---|
| `test_idempotent_write_is_replayed_once` | Two rows for the key: `timeout`/`replayed`, then `succeeded`; one spy entry; workflow `completed` |
| `test_reconcile_finds_the_write` | One write call; one look-up row; the write row `succeeded` with `reconciled_done`; task status `succeeded`, result status `reconciled`; a later step bound to the output receives it; workflow `completed` |
| `test_reconcile_waits_5_30_120` | With `write_first = false`: look-ups 5, 35 and 155 seconds after the unanswered call (waits of 5, 30 and 120); row `failed` with `reconciled_absent`; workflow `failed`; `undo_` of the first step ran |
| `test_lookup_denied_at_preflight_still_counts` | The requester loses the look-up's permission after the first attempt → attempts 2 and 3 are still numbered 2 and 3; the task ends `tool.outcome_unknown` with the refusal in `details.blocked_by` and no compensation (02 §10.2) |
| `test_reconcile_when_the_late_answer_settled_the_row_first` | The late answer of the first attempt completes the `unknown` row (`succeeded`) while a look-up is running and finds `found: true` → the look-up's conditional update changes nothing, the stored output of the row is returned, one `succeeded` row, no error; a person's `resolve … done` on that row is `409 conflict.state` |
| `test_stale_running_write_row_becomes_unknown` | A `running` row of a side-effecting tool past timeout + 30 s → `unknown` after the job; listed and counted |
| `test_stale_running_read_row_becomes_failed` | A `running` row of a read past timeout + 30 s — left by a process that died mid-call; nothing else ends it (WP-4.2's janitor ends the run and its tasks, not the execution row) → `failed` with `internal.error` after the same job; not listed as unknown |
| `test_optional_step_unknown_outcome_warns_and_continues` | An optional, non-idempotent step → workflow `completed`; warning `outcome_unknown`; the row is open |
| `test_failed_lookup_counts_as_an_attempt` | The look-up capability raising → still three attempts, then `tool.outcome_unknown` and no compensation |
| `test_bare_write_stops_without_compensation` | Task `failed` with `tool.outcome_unknown`; workflow `failed`; no `undo_` task; row `unknown`; `error.details.unknown_outcome` set |
| `test_user_is_told_not_to_repeat` | Request `failed`, code `tool.outcome_unknown`, warning `outcome_unknown`, text from `fail.outcome_unknown` |
| `test_lookup_runs_as_the_same_subject` | The look-up's policy input has the requester as subject; a requester without the look-up's permission → `tool.outcome_unknown`, not a leak |
| `test_reconcile_survives_a_new_process` | Rebuild the container between the second and third look-up → the third is still the third |

`aep/tests/integration/test_outcome_resolution.py`: `test_list_shows_open_rows_of_this_tenant_only`;
`test_resolve_done`; `test_resolve_not_done`; `test_resolve_twice_is_conflict`; `test_note_length_enforced`;
`test_needs_tenant_admin`; `test_resolution_is_audited_with_resolver`; `test_gauge_counts_open_rows`.

`aep/tests/security/test_unknown_outcome.py` — S47: the three variants, asserting one spy entry in each and
that no response text contains "try again".

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_reconcile_input.py \
  tests/integration/test_unknown_outcome.py tests/integration/test_outcome_resolution.py \
  tests/security/test_unknown_outcome.py
```

### Out of scope

Resuming or compensating a workflow after a manual resolution; a paused "awaiting resolution" task state;
reconciling reads (a read is simply retried); alert rules and the dashboard panel (WP-7.1).

### Pitfalls

- **The core already keeps an unanswered write unanswered** (02 §10.2, built in WP-4.2): once an attempt
  ended `tool.outcome_unknown`, the task's error stays that until an attempt settles it. A look-up that
  finds the action reports success; one that finds nothing reports `TaskFailed(…, settles_unknown=True)`
  with the error the task should end with; a look-up that could not look (the system of record down) is an
  ordinary failure and settles nothing. Do not add a second rule in the engine.

- A reconcile attempt never calls the write tool. If a test's spy shows a second write, the attempt took the
  wrong branch.
- "Not found" once is not "did not happen". Only the third look-up may conclude that, and only that one lets
  compensation run.
- The look-up's idempotency key must differ per attempt, or the gateway will return the first answer three
  times.
- Do not downgrade `tool.outcome_unknown` to `tool.timeout` anywhere on the way to the user. The whole point
  is the difference between the two.

---

## WP-5.7 — Notifications, escalation and the approvals report

**Goal.** The people who must decide are told, reminded and backed up; and the control owner can see whether
approvals are being read.
**Size.** M · **Depends on.** WP-5.5
**Read first.** 02 §13.5 (escalation, reminder, review time), §13.6 (the general `Notification`), §3.4 (`approvals`, `notifications`), §19
(`AEP_NOTIFY_ALLOWED_HOSTS`); 05 §6.7, §9 (the egress client); 06 §8, §8.1; 07 §7 (approval backlog).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/common/ports.py` | `Notifier` protocol and `NullNotifier` |
| `aep/src/aep/worker/notifier.py` | `WebhookNotifier` (02 §13.6) |
| `aep/src/aep/worker/jobs/notification_sender.py` | Job `notification_sender`, every 10 s |
| `aep/src/aep/worker/jobs/approval_sweeper.py` | Add the reminder and the escalation (02 §13.5) |
| `aep/src/aep/storage/repositories/approvals.py` | Due notifications; mark sent, failed, skipped; reminder and escalation updates |
| `aep/src/aep/api/routers/admin.py` | Validate `notifications` when tenant settings are written |
| `aep/src/aep/approvals/report.py` | `build_report(tenant_id, since, capability=None) -> ApprovalsReport` (06 §8.1) and `build_route_check(tenant_id) -> RouteCheck` (the data of `aep approvals check`) |
| `aep/src/aep/cli.py` | `aep approvals report --tenant <id> [--since 30d] [--capability <id>] [--json]`; `aep approvals check --tenant <id>`. Each command only formats the model that one function returns (`build_report`, `build_route_check`): WP-11.1 returns the same models from `GET /v1/admin/reports/approvals`, under `"routes"` for the check, so the commands stay and there is one computation |
| `aep/src/aep/runtime/container.py` | `Notifier` chosen per tenant: `WebhookNotifier` when a `webhook_url` is set, else `NullNotifier` |

### Specification notes

- **The general notice.** `Notification` (02 §13.6) is no longer about approvals alone: `approval_id` is
  null for a notice that is not about one, `ref` is the id the link ends in and `count` the number of items.
  The table is changed in the migration that creates it, `0007_approvals.py` of WP-5.1, not in a migration of
  its own. This work package still sends only the five approval kinds (`approval.requested`,
  `approval.reminder`, `approval.escalated`, `approval.decided`, `approval.expired`). The three others,
  `change.waiting`, `screening.waiting` and `review.digest`, are queued and their principals chosen in WP-11.2;
  they travel through the sender and the webhook built here, so neither may assume an approval: the sender
  reads `approval_id` as possibly null, the signed body is the model as it is, and the audit event
  `notification.failed` names the kind and the approval id or, for a notice that is not about an approval, its `ref`.
- **Sender.** List `pending` rows with `next_attempt_at ≤ now` through the ops session (add
  `notification_sender` to `ALLOWED_OPS_JOBS`), then work per tenant in tenant sessions. Tenant without a
  `webhook_url` → `skipped`. Success → `sent`, `sent_at`. Failure → `attempts += 1`,
  `next_attempt_at = now + 30 s × 2^(attempts − 1)`; at six attempts → `failed` and audit
  `notification.failed` (kind, and the approval id or `ref`). `# metric: aep_notifications_total` at each outcome.
- **`WebhookNotifier.send`.** Body = `notification.model_dump_json()`. Headers `Content-Type: application/json`,
  `X-AEP-Timestamp: <unix seconds>`, `X-AEP-Signature: v1=<hex HMAC-SHA256(secret, f"{timestamp}.{body}")>`,
  the secret read from the tenant's `notifications.secret_ref` through the secrets port. **First** check the
  URL's host against the operator's `AEP_NOTIFY_ALLOWED_HOSTS` (in `dev`/`test` an empty list allows any;
  elsewhere an empty list allows none) — on a miss mark the row `failed` without connecting. Only then build
  the client: `build_egress_client(allowed_hosts=[host], deadline=5 s, follow_redirects=False, …)`. Passing
  the host as its own allow-list is what lets an operator-approved internal bridge be reached; it is safe
  only because the operator's list was checked first, so never build the client before that check. Any 2xx is
  success; anything else raises. The body of the response is never logged.
- **Settings validation.** Writing tenant settings with a `webhook_url` that is not `https` (outside
  `dev`/`test`), whose host is not on the operator's list, without a `secret_ref`, or with a `secret_ref`
  outside the tenant's own scope (`secret://tenant.<tenant_id>/…`) → `422 request.invalid`.
  `Settings.validate_for_env()` refuses to start outside `dev`/`test` when `AEP_NOTIFY_ALLOWED_HOSTS` contains
  a wildcard.
- **`aep approvals check --tenant <id>`** (02 §13.5): for each capability enabled for the tenant that has
  `approval.routes`, `approverPrincipals` or an `escalation`, list every `role:` principal with whether a role
  binding of the tenant gives it `platform.approvals.decide`; `group:` and `user:` principals are listed as
  "cannot be checked from role bindings". Exit code 1 when a `role:` principal lacks it. A route nobody can
  satisfy is otherwise found only when an approval expires.
- **What a notification holds**: exactly the fields of 02 §13.6 (for an approval kind, `approval_id` and `ref` are both the approval's id). `summary` only when
  `notifications.include_summary`. `link = link_base + "/approvals/" + approval_id` when `link_base` is set.
  A unit test serialises one built from a record with a distinctive payload value and asserts the value is
  absent.
- **Reminder.** In the sweeper: `pending`, `reminded_at is null`, and
  `now ≥ pending_at + reminder_after_fraction × approval_lifetime_seconds` → insert `approval.reminder` for the
  current `approver_principals`, set `reminded_at`.
- **Escalation.** `pending`, `escalation` not null, `escalated_at is null`, and
  `now ≥ pending_at + escalation.after_seconds` → append the principals not already present to
  `approver_principals`, set `escalated_at`, audit `approval.escalated`, insert `approval.escalated` addressed
  to the added principals. `# metric: aep_approval_escalations_total`.
- **Report.** Pure SQL over `approval_requests`, `approval_decisions`, `tool_executions` and
  `proposed_actions` in a tenant session; the six sections of 06 §8.1. Durations from stored timestamps
  (`pending_at` → `decided_at`; `review_ms`). "Decided within 5 seconds or unread" = `review_ms < 5000`. The
  per-approver table lists only approvers with 20 or more decisions in the period and identifies them by
  subject id. No payload, summary, comment or note is selected by any query in this module — a test greps the
  module's SQL for those column names.

### Tests

`aep/tests/unit/test_notification_body.py`: `test_no_payload_or_arguments`; `test_summary_only_when_enabled`;
`test_link_built_from_base`; `test_signature_is_hmac_of_timestamp_dot_body`.

`aep/tests/integration/test_notifications.py` (a local stub endpoint):

| Case | Asserts |
|---|---|
| `test_pending_record_is_delivered` | Stub received one signed message; row `sent` |
| `test_no_endpoint_marks_skipped` | |
| `test_failure_backs_off_then_fails` | Six attempts at the expected times; row `failed`; audit `notification.failed` |
| `test_host_not_allowed_is_refused_at_settings_write` | `422` |
| `test_redirect_is_not_followed` | |
| `test_decided_and_expired_reach_the_requester` | `principals = ["user:<requester>"]` |
| `test_reminder_once_at_half_life` | |
| `test_escalation_adds_principals_once` | The escalated approver can now decide; `approval.escalated` audited |
| `test_two_senders_do_not_double_send` | Advisory lock (the scheduler of WP-5.2) |
| `test_notification_without_an_approval_is_delivered` | A row of kind `change.waiting` with `approval_id` null, `ref` set and `count` null is signed and delivered like any other; row `sent` |
| `test_approval_kind_without_approval_id_is_refused_by_the_table` | Inserting `approval.requested` with a null `approval_id` violates the check constraint; inserting `review.digest` with a null `approval_id` and `ref` succeeds |

`aep/tests/integration/test_approvals_report.py`: seeded rows → `test_confirmation_counts`;
`test_time_to_decision_percentiles`; `test_instant_share`; `test_per_approver_needs_twenty`;
`test_unknown_outcomes_by_resolution`; `test_proposals_by_outcome`; `test_report_selects_no_content_columns`;
`test_other_tenant_rows_excluded`; `test_command_and_function_agree` (`aep approvals report --json` prints exactly what `build_report` returns, and `aep approvals check` what `build_route_check` returns).

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_notification_body.py \
  tests/integration/test_notifications.py tests/integration/test_approvals_report.py
AEP_ENV=dev uv run aep approvals report --tenant acme --since 30d        # prints the six sections, zeros on a fresh stack
```

### Out of scope

E-mail, chat or push delivery (the enterprise's bridge does that from the webhook); per-user notification
preferences; delegation and out-of-office; alert rules and dashboard panels (WP-7.1); the drill, which is a
procedure (06 §8.1).

### Pitfalls

- A notification is an invitation to open the record, not the record. Keep the payload out of it even when a
  chat message would be more convenient with it in.
- The webhook goes through the egress client like any tool call. A tenant-configured URL is an SSRF vector
  otherwise.
- Escalation adds approvers; it never removes the originals and never approves.
- The report is for the control owner. Resist adding names, comments or payloads "for context".

---

## WP-5.8 — Proposed actions

**Goal.** An agent can hand its user an action to start — checked, stored and inert — and the user starts it
as their own request. Scenario T19.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-5.5, WP-4.5
**Read first.** 02 §13.7, §5.1 (`invoke.proposal_id`), §5.2 (`proposed_actions`), §9.3 (check 13, check 15);
05 §8 (proposed actions), §2.2 (step 7); 04 §6.5, §7.4, §12 (S46); 08 §6 (`mayPropose`), §4.2
(`proposal.summaryTemplate`); usecases/01 §1.6 and §2 (T19).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/common/proposals.py` | `ProposedAction`, `ProposalCandidate`, `ProposalGrounding` |
| `aep/src/aep/common/ports.py` | `ProposalSink` — `offer(candidates, *, agent, ctx, grounding, request_id, agent_run_id) -> list[ProposedAction]` |
| `aep/src/aep/common/grounding.py` | `flatten_values`, `number_tokens`, `occurs_as_tokens` — moved here from `planning/grounding.py`, which now imports them |
| `aep/src/aep/approvals/proposals.py` | `validate_proposal`; `ProposalService` — `offer` (the `ProposalSink`) and `consume` (the `ProposalStore` port of WP-2.1; both ports are in `aep.common.ports`) |
| `aep/src/aep/storage/repositories/proposals.py` | Insert; consume in one statement; mark expired |
| `aep/src/aep/agents/functions.py`, `langgraph_runtime.py` | The `proposed_actions` parameter of `final_answer`, the preamble sentence, the hand-over in `finalize`, `AgentRunResult.proposals` |
| `aep/src/aep/response/renderer.py`, `aep/src/aep/locales/en.yaml` | `output.proposed_actions`; `propose.heading` |
| `aep/src/aep/worker/jobs/approval_sweeper.py` | Mark `offered` proposals past `expires_at` as `expired` |
| `aep/src/aep/runtime/container.py` | Wire `ProposalService` as both ports |
| `domain_packs/sample_pack/` | `sample.briefing_agent`: `mayPropose: [procurement.purchase_order.create]`; fixtures `briefing-propose`, `briefing-propose-ungrounded` (usecases/01 §1.6) |
| `aep/tests/fixtures/testing_pack/` | Agent `testing.proposing_agent` (`mayPropose: [testing.write.run]`); a `proposal.summaryTemplate` on `testing.write.run` (rule SF25 requires one); tool `testing.untrusted_read` (`outputTrust: untrusted`) |
| `aep/tests/e2e/test_scenarios.py` | `test_t19_agent_proposes_action` |
| `aep/tests/security/test_proposals.py` | S46 |

### Specification notes

- **Offering to the model.** Only when the agent's `mayPropose` is non-empty: add to the `final_answer`
  function's parameters an optional `proposed_actions` array (`maxItems: 3`) of
  `{ capability: enum[<function-style names of mayPropose>], arguments: object }`, and append the preamble
  sentence of 05 §8. The agent's own output schema is untouched; `finalize` pops the parameter before
  validating the output. On the forced last step the parameter is still offered.
- **Hand-over.** `finalize` builds `ProposalGrounding(user_text, entities, tool_values)`: `user_text` is the
  user's own words as in 02 §9.3; `entities` are the request's; `tool_values` are the scalar leaves of the
  outputs of every successful capability call of this run, strings folded, numbers as `Decimal`, capped at
  5 000 in call order. It calls `ProposalSink.offer` once, passing the run's own taint explicitly:
  `tainted` and `taint_sources` are the run's own taint as 05 §8 defines it — what the run started with
  (the request's, and the conversation's when the agent was given history) joined with that of every
  context call and tool result it read. Pass the value the run itself has accumulated; do not re-read the
  surrounding request's `ctx.taint` afterwards, which may not have been updated yet. An agent run with
  no sink injected drops every candidate with reason `not_listed` — fail closed.
- **`validate_proposal`** — the six checks of 02 §13.7 in order; the first failure is the drop reason. Check 2
  calls `PolicyService.authorize("capability.invoke", …)` with the **user** as subject and no acting agent, and
  requires `allow`; obligations are ignored here — they are met when the request runs. Check 5 uses the
  helpers in `common/grounding.py`; a string from the user's words must be 2–64 characters and match a whole
  run of tokens. Mark `# metric: aep_proposals_total` for `offered` and for `dropped` with the reason.
- **Storing.** One `proposed_actions` row per kept candidate: `subject_id` from `ctx`, `arguments`,
  `arguments_hash = sha256_hex(canonical_json(arguments))`, `summary` rendered from the capability's
  `proposal.summaryTemplate` (when it names a file, the text is in the capability's stored `files`, 08 §2.1, not
  read from the pack directory) in the sandboxed environment with `StrictUndefined`, `tainted` and
  `taint_sources` as passed to `offer`, `expires_at = now + AEP_PROPOSAL_TTL_S`. Audit `proposal.offered`
  (capability, argument hash, taint).
- **Where proposals surface.** `CapabilityResult` carries them from the agent to the caller. The response
  generator copies them to `output.proposed_actions` for execution mode `single_agent` and, per part, for a
  compound request. For an agent run as a task of a planner plan they are discarded and counted as `dropped`
  with reason `not_top_level`. `arguments` in the response are display-redacted with the capability's
  `redactInputFields`.
- **`consume(conn, *, tenant_id, subject_id, proposal_id, request_id)`** — the `ProposalStore` port of WP-2.1, which already calls it inside the accepting transaction (on that transaction's connection, after the idempotency row is won; a repeat of the same key never calls it, and a refusal rolls the whole acceptance back). This work package supplies the implementation, which must therefore run on the `conn` it is given and open no session of its own. It is step 7 of the handler: `update … set status = 'used',
  used_request_id = … where proposal_id = … and tenant_id = … and subject_id = … and status = 'offered' and
  expires_at > now returning …`. No row: distinguish by a second read — not the caller's or absent →
  `resource.not_found`; otherwise `conflict.state`. Recompute the argument hash and compare
  (`hmac.compare_digest`); a difference is `internal.error` and is logged — the row was altered. Then the
  request continues as an `invoke` of the stored capability and arguments with `ctx.origin = "proposal"` and
  `ctx.taint` set from the row, and writes that taint to `requests.initial_taint` in the same transaction —
  the durable engine rebuilds its context from the row (WP-5.2), so a taint held only in memory would be lost
  the moment the workflow starts. The proposal is spent from here on, whatever the request's outcome. Audit
  `proposal.used`; `# metric: aep_proposals_total{outcome="used"}`.
- Nothing in this work package executes a capability. `offer` validates and stores; `consume` hands the
  request to the pipeline that already exists.

### Tests

`aep/tests/unit/test_proposal_validation.py`: one case per drop reason; `test_value_from_tool_result_is_grounded`;
`test_number_from_user_words_is_grounded`; `test_string_from_user_words_needs_whole_tokens` (a message containing
only `1042` does not ground `SKU-1042`; one containing `SKU-1042` does); `test_free_text_input_allowed_up_to_500`;
`test_enum_boolean_null_and_default_are_grounded`; `test_invented_identifier_is_dropped`;
`test_at_most_three_kept`; `test_duplicate_dropped`; `test_policy_denied_capability_is_dropped`.

`aep/tests/unit/test_agent_proposals.py` (scripted model): `test_parameter_offered_only_with_may_propose`;
`test_parameter_removed_before_output_validation`; `test_dropped_proposal_is_not_reported_to_model_or_user`;
`test_tool_values_collected_from_successful_calls_only`; `test_no_sink_drops_everything`.

`aep/tests/integration/test_proposals.py`:

| Case | Asserts |
|---|---|
| `test_offer_stores_and_returns` | One row; `output.proposed_actions[0]` has the rendered summary; audit `proposal.offered`; `ToolSpy` empty |
| `test_start_runs_as_a_confirmed_request` | `invoke.proposal_id` → `202`; `waiting_confirmation`; confirm → the write runs once; `requests.origin = 'proposal'`; row `used` |
| `test_proposal_is_confirmed_even_for_a_never_capability` | The proposed capability has `confirmation.mode: never` → still `waiting_confirmation` |
| `test_start_twice_is_conflict` | Second → `409 conflict.state`; concurrent pair → exactly one request |
| `test_other_user_is_404` | |
| `test_arguments_beside_proposal_id_are_invalid` | `422 request.invalid` |
| `test_expired_proposal_is_conflict` | |
| `test_tainted_run_makes_tainted_request` | The agent reads `testing.untrusted_read` first → proposal `tainted`; `requests.initial_taint` of the started request is set; on the durable engine its write needs approval by another person (tier R2, no tenant approval rule) and the record lists the taint sources |
| `test_proposal_inside_a_plan_is_discarded` | |
| `test_altered_row_is_refused` | A raw `UPDATE` of `arguments` → `internal.error`; nothing runs |

`aep/tests/security/test_proposals.py` — S46. End to end: T19, exactly as usecases/01 §2.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_proposal_validation.py \
  tests/unit/test_agent_proposals.py tests/unit/test_plan_grounding.py tests/integration/test_proposals.py \
  tests/security/test_proposals.py
AEP_ENV=dev uv run aep registry validate ../domain_packs/sample_pack                     # 0 errors, 0 warnings
make aep-durable-up && cd aep && uv run pytest -m "e2e and durable" tests/e2e/test_scenarios.py -k t19
```

### Out of scope

An agent calling, scheduling or reserving anything; proposals from the planner or from retrieval answers;
editing a proposal's arguments in the client (a user who wants different values asks for them, and that request
is confirmed in its turn); bulk "start all".

### Pitfalls

- The model's words never reach the button. Title and summary are rendered by the platform from the manifest;
  there is no `reason` or `label` field to add.
- Do not tell the model which proposals were dropped or why. It would learn to phrase around the check.
- `agents` must not import `approvals` (05 §1). The runtime knows only the `ProposalSink` port.
- The taint is copied to the proposal when it is stored and from the proposal when it is started. Dropping
  it at either step turns "an agent read a poisoned document" into "the user asked for this".
