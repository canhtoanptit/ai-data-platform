# M5 — Durable Workflows and Human Approval

**Outcome.** A write pauses for a structured, payload-bound approval and cannot run without it. Workflows survive
process restarts, wait for days, and never perform a side effect twice. Tools can carry the user's identity to
first-party services without holding the user's token.

**Exit criteria** (specification, milestone 5):

- A side-effecting request cannot execute before approval — scenario T05.
- An approval for one payload does not authorise another — scenario T14.
- A workflow waiting for approval survives a worker restart and completes —
  `test_workflow_survives_worker_restart`.
- A retried or redelivered side effect executes exactly once — `test_redelivery_does_not_repeat_side_effect`.

WP-5.4 is independent of the other three and may run in parallel once WP-3.2 has merged.
Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-5.1 — Approvals

**Goal.** Approval records, the decision rules, the API, and verification at the tool gateway.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.2
**Read first.** 02 §13 (all), §5.7, §11.4 (steps 3–5), §12.1 (`context.approval`); 04 §6.1–§6.2, §4.3 (the approval
rules); 03 §8; 08 §4.2 (the `approval.*` fields); usecases/01 §2 (T14).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0007_approvals.py` | `approval_requests`, `approval_decisions` (03 §8) |
| `aep/src/aep/approvals/models.py` | `ApprovalView`, `ApprovalDecisionInput`, `ApprovalStatus` |
| `aep/src/aep/approvals/rendering.py` | `render_summary(capability, arguments)`, `render_consequences(...)`, `display_payload(...)` |
| `aep/src/aep/approvals/service.py` | `ApprovalService`: `create`, `get`, `list`, `decide`, `expire_due`, `resignal_stuck` |
| `aep/src/aep/approvals/verifier.py` | `StoredApprovalVerifier` — the real `ApprovalVerifier` |
| `aep/src/aep/storage/repositories/approvals.py` | Insert request, insert decision, set status. **No method updates `payload` or `payload_hash`.** |
| `aep/src/aep/api/routers/approvals.py` | The three endpoints of 02 §5.7 |
| `aep/src/aep/worker/jobs/approval_sweeper.py` | Expires overdue approvals; re-signals decided approvals whose task is still waiting |
| `aep/src/aep/runtime/container.py` | Wire the verifier into the gateway and the invoker, replacing `NoApprovalsVerifier` |
| `aep/src/aep/locales/*.yaml` | `approval.pending_notice`, `approval.rejected`, `approval.expired` |

### Specification notes

- **`create(spec, ctx, *, workflow_id, task_id)`** is idempotent: a `pending` approval for the same
  (workflow, task, payload hash) is returned instead of a second one being inserted. A pending approval for the
  same task with a **different** hash is set to `cancelled` first — the payload changed, so the old request is
  void. Stores: the rendered summary and consequences, the display-redacted payload, the hash from the spec,
  `requested_by` = the subject id, the acting agent if any, the policy rule, approver principals,
  `min_approvals`, `expires_at = now + min(spec.expires_in_seconds, 7 days)`. Emits audit `approval.requested`
  and the stream event of the same name.
- **Rendering** uses the capability's `approval.summaryTemplate` (a file) and `approval.consequences`
  (template strings) in a `SandboxedEnvironment` with `StrictUndefined`, variables = the resolved arguments.
  No model is involved. `display_payload` applies the capability's `redactInputFields`; the **hash is over the
  unredacted arguments** and was computed by the invoker.
- **`decide`** implements the eight rules of 02 §13.3 in that order, in one transaction with
  `select … for update` on the approval row. The decision row records `payload_hash` as submitted and
  `evidence` (`auth_time`, the token's `acr` if present, a SHA-256 of the client address, the user agent
  truncated to 200 characters).
- After commit, call `engine.signal_approval(workflow_id, task_id, decision)` once the approval has reached
  `approved` or `rejected`. A failed signal does not undo the decision: `resignal_stuck` (run by the sweeper)
  re-sends for decided approvals whose `task_runs.status` is still `waiting_approval` after 30 seconds.
- **Visibility.** `GET /v1/approvals/{id}` returns the record to its requester, to an eligible approver
  (`principals() ∩ approver_principals ≠ ∅`), or to a holder of `platform.audit.read`; anyone else gets `404`.
  `scope=mine` lists what the caller requested; `scope=assigned` lists pending approvals the caller is eligible
  for and did not request.
- **Verifier.** `verify(approval_id, call, ctx) -> ApprovalContext`:
  1. Load in the tenant; missing → `approval.mismatch` (an id from another tenant is indistinguishable).
  2. `workflow_id` and `task_id` equal the call's, and the capability id and version match → else `approval.mismatch`.
  3. Status `rejected` → `approval.rejected`; `expired` or past `expires_at` → `approval.expired`; `pending` or
     `cancelled` → `approval.required`.
  4. Recompute `approval_payload_hash` from the call's arguments and `requested_by`; differs from the stored
     hash → `approval.mismatch`.
  5. Return the `ApprovalContext` (stored hash, recomputed hash, approver ids, requester, expiry) for the
     policy input.
- **Where it runs.** The invoker's preflight and the gateway's step 3 both call the verifier when an approval id
  is present; policy then evaluates the same facts independently (rule `approval.invalid` is the backstop). A
  decision that still carries the obligation at gateway step 5 is `approval.required`.
- **Sweeper.** `expire_due`: `pending` approvals past `expires_at` → `expired`, audit `approval.expired`, signal
  the engine. Register as job `approval_sweeper`, interval 30 s; it works per tenant through tenant sessions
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

`aep/tests/integration/test_approval_binding.py` — scenario T14, at the gateway, with `ToolSpy`:
`test_modified_payload_is_refused` (`quantity: 500` → `approval.mismatch`; spy empty; audit `tool.executed`
outcome `denied`); `test_original_payload_runs`; `test_approval_for_other_task_refused`;
`test_expired_approval_refused`; `test_rejected_approval_refused`; `test_pending_approval_is_required`;
`test_policy_backstop_denies_if_verifier_is_bypassed` (call policy directly with a mismatching
`ApprovalContext` → `approval.invalid`).

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_approval_rendering.py \
  tests/integration/test_approvals.py tests/integration/test_approval_binding.py
```

### Out of scope

Pausing and resuming a workflow (WP-5.2), the procurement sample (WP-5.3), notifying approvers by e-mail or chat.

### Pitfalls

- The summary an approver reads must come from the template and the stored arguments — never from the request
  text, the plan's `reasoning_summary` or a model.
- Compare hashes with `hmac.compare_digest`.
- `requested_by` is part of the hash. An approval obtained by one user cannot be replayed by another.

---

## WP-5.2 — The Temporal engine and the worker

**Goal.** Run any validated plan durably: pause for approval, wait on timers, survive restarts, cancel cleanly.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-5.1
**Read first.** 05 §6.4–§6.5, §14; 02 §10.4, §10.6, §3.2; 04 §3.5; 07 §2.1 (the `temporal` and `aep-worker` rows);
[ADR-002](../decisions/ADR-002-orchestration-engines.md). Then the Temporal Python SDK documentation for the
pinned version — workflows, activities, updates, signals, testing.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | `temporalio==1.37.0`; pytest marker `durable` (needs the Compose `durable` profile) |
| `aep/src/aep/orchestration/temporal_engine.py` | `TemporalEngine` — the client side of `ExecutionEngine` |
| `aep/src/aep/orchestration/durable_context.py` | `rebuild_context(workflow_run) -> RequestContext` (04 §3.5) |
| `aep/src/aep/worker/workflows.py` | `PlanExecutionWorkflow` |
| `aep/src/aep/worker/activities.py` | `load_execution`, `preflight_task`, `execute_task`, `create_approval`, `expire_approval`, `persist_state`, `finalize_request` |
| `aep/src/aep/worker/scheduler.py` | Runs every `JOBS` entry on its interval; one Postgres advisory lock per job so two workers never run the same job at once |
| `aep/src/aep/worker/__main__.py` | Builds the container, starts the Temporal worker (when configured) and the scheduler; graceful shutdown |
| `aep/src/aep/api/routers/requests.py`, `workflows.py` | `202 Accepted` for durable executions; the cancel endpoint signals |
| `deploy/compose/aep.yml` | Services `temporal` and `aep-worker`, profile `durable` (07 §2.3) |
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
  | `RequestApproval` | Activity `create_approval` → `ApprovalCreated`; then wait for the update or `workflow.sleep(expiry)` → activity `expire_approval` → `ApprovalExpired` |
  | `ExecuteTask` | Activity `execute_task` → `TaskSucceeded / TaskFailed` |
  | `ScheduleRetry` | `workflow.sleep(delay)` → `RetryDue` |
  | `CancelTask` | Cancel the activity handle → `TaskCancelled` |
  | `PersistState` | Activity `persist_state` |
  | `CompleteWorkflow` | Activity `finalize_request`, then return |

- **Activities** each begin by loading the workflow run in a tenant session and calling `rebuild_context`; they
  share `orchestration.tasks.TaskRunner` with the inline engine, and run inside
  `budget_scope(...)` seeded from the state's counters.
  - `load_execution` returns the plan **structure** (inputs removed), the budget, deadline and `TaskMeta` map.
  - `preflight_task` and `create_approval` both call `TaskRunner.preflight`; the `ApprovalSpec` is used inside
    `create_approval` and never returned through Temporal.
  - `execute_task` wraps the whole of `TaskRunner.execute`, heartbeats every 10 s, and for an agent capability
    runs the entire agent loop inside this one activity.
  - Options: `execute_task` and `preflight_task` — `maximum_attempts=1`, `start_to_close_timeout` =
    `meta.timeout_seconds + 5 s` (30 s for preflight). The infrastructure activities — 5 attempts, 30 s.
- **Activity failure mapping.** A `PlatformError` crosses the boundary as a non-retryable `ApplicationError`
  whose details are the `ErrorInfo`. An activity timeout becomes `TaskFailed(tool.timeout)`; a cancelled
  activity becomes `TaskCancelled`; anything else becomes `TaskFailed(internal.error)`.
- **`rebuild_context`.** Refuse when `now ≥ authz_expires_at` (`policy.denied`, reason `authz.expired`).
  Otherwise build a `Principal` from the stored snapshot with permissions **re-resolved from current role
  bindings**, the stored locale and channel, the current registry and policy revisions, and
  `actor_chain = [user, platform(aep-worker)]`. There is no bearer token on this path.
- **Approval update.** `@workflow.update approval_decided(task_id, decision)` with a validator that rejects an
  unknown task and a task that is not `waiting_approval`. `TemporalEngine.signal_approval` calls
  `handle.execute_update(...)`.
- **Cancel.** `@workflow.signal cancel(reason)` → `CancelRequested`.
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

`aep/tests/unit/test_durable_context.py`: `test_permissions_are_reresolved`; `test_authz_expired_is_denied`;
`test_no_token_available`.

`aep/tests/integration/test_temporal_engine.py` — marker `integration`, using
`temporalio.testing.WorkflowEnvironment.start_local()` and the real activities against `aep_test`:

| Case | Asserts |
|---|---|
| `test_plan_runs_to_completion` | Same three-task plan as the inline test; final state and stored rows equal the inline engine's |
| `test_engines_agree` | A table of plans (success, failure, optional failure, retry) run on both engines → identical task statuses and attempts |
| `test_approval_pauses_then_resumes` | `waiting_approval` with `ToolSpy` empty; approve → `completed`; spy has one entry |
| `test_rejection_fails_task_without_side_effect` | |
| `test_workflow_survives_worker_restart` | Start → reaches `waiting_approval` → stop the worker → start a new worker → approve → `completed`; one side effect |
| `test_redelivery_does_not_repeat_side_effect` | `execute_task` made to raise after the gateway recorded success → the core retries → gateway answers `deduplicated`; spy has one entry |
| `test_retry_waits_on_a_timer` | Two transient failures → three attempts; delays from the formula |
| `test_poll_until_satisfied` | A polling task succeeds on its third iteration; three distinct idempotency keys |
| `test_cancel_signal` | Running workflow → `cancelled`; no further task starts |
| `test_start_is_idempotent` | Same workflow id twice → one run |
| `test_payload_contains_no_arguments` | Inspect the workflow history: no literal task input and no tool output appears in any payload |
| `test_authz_expiry_fails_closed` | `authz_expires_at` in the past → task `failed` with `policy.denied` |
| `test_approval_expiry` | Marker `needs_time_skipping`; uses `start_time_skipping()`; skipped where the binary is unavailable |

`aep/tests/integration/test_scheduler.py`: `test_job_runs_on_interval`; `test_two_schedulers_do_not_double_run`;
`test_job_failure_is_logged_and_does_not_stop_the_loop`.

`aep/tests/integration/test_async_api.py`: `test_durable_request_returns_202_with_urls`;
`test_status_follows_workflow`; `test_cancel_endpoint_signals`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_durable_context.py \
  tests/integration/test_temporal_engine.py tests/integration/test_scheduler.py tests/integration/test_async_api.py
make aep-durable-up
docker compose -f docker-compose.yml -f deploy/compose/aep.yml --profile aep --profile durable ps   # temporal, aep-worker running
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

---

## WP-5.3 — Workflow manifests, governed actions and compensation

**Goal.** Human-authored workflows compile to plans and run on the durable engine; a single governed write
becomes a one-task workflow; failed workflows undo what they did. Scenario T05 passes end to end.
**Size.** L · **Depends on.** WP-5.2
**Read first.** 08 §7, §4.2; 05 §5.3, §6.6; 02 §8.4 (rows 8, 11), §9.2; usecases/01 §1 and §2 (T05).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/planning/compiler.py` | `compile_workflow(workflow, arguments) -> Plan`; `compile_governed_action(capability, arguments) -> Plan` |
| `aep/src/aep/orchestration/core.py` | Compensation (05 §6.6) |
| `aep/src/aep/runtime/service.py` | Execution mode `workflow` (rows 8 and 11); a direct path that meets an approval obligation is re-dispatched as a governed action; `options.plan_only` for both (02 §5.1): compile, validate, return `RequestResult.plan` with `approvals_required`, start nothing and create no approval |
| `aep/src/aep/registry/rules/contracts.py` | Rule C6 extended: `poll.until` references only the step's own output; at most 500 polls |
| `aep/src/aep/locales/*.yaml` | `workflow.accepted`, `workflow.completed`, `workflow.failed_compensated`, `workflow.failed_compensation_incomplete` |
| `domain_packs/sample_pack/` | Intent `procurement.create_purchase_order`; entity type `sample.sku` (regex `SKU-\d{4}`; `quantity` uses the built-in `platform.number`); tools `erp.po_validate`, `erp.po_create`, `erp.po_cancel`, `notify.po_created` with tests; the routable capability `procurement.purchase_order.create` and the four internal ones; workflow `procurement.po_create`; permission `procurement.po.request` and its role binding; approval summary template and consequences; the result template |
| `aep/tests/e2e/test_scenarios.py` | `test_t05_governed_write` (marker `durable`) |

### Specification notes

- **Compiler.** For each step: `capability_id` from `capability`; a value that is entirely `${input.<path>}` is
  replaced by the literal extracted from `arguments`; a value that is entirely `${steps.<id>.output.<path>}`
  becomes an `InputBinding`; any other string is a literal. `when` and `poll.until` become `Condition`s;
  `compensation` becomes a `CompensationSpec`; the manifest's `output` map becomes `output_bindings`.
  `execution_mode = "workflow"`. The compiled plan is validated with `source="workflow_manifest"` like any
  other, then started with the manifest's `deadlineSeconds` as the deadline.
- **Governed action.** `compile_governed_action` builds a one-task plan (`task_id = "action"`,
  `execution_mode = "direct"`), validated and stored with `source="direct"`. It is what decision-table row 8
  runs, and what the direct path falls back to when preflight unexpectedly returns an approval obligation.
- **Compensation in the core.** When the workflow would become `failed` and at least one task that has a
  `compensation` and a side effect has `succeeded`: append one task per such task, `undo_<task_id>`, each
  depending on the previous so they run one at a time in reverse `completed_seq` order; mark the state
  `compensating`; keep the workflow `running` until they are terminal; then `failed`, with
  `error.details.compensated = [...]` and `compensation_incomplete = true` if any undo task failed. A
  compensation's `TaskMeta` comes from its own capability; it is retried only if that capability is idempotent.
  Cancellation and expiry trigger compensation the same way.
- **Responses.** A durable request answers `202` first. Its final text is rendered by `finalize_request` from
  the workflow capability's template. While waiting, `GET /v1/requests/{id}` shows `status =
  waiting_approval` and the `approval` object of 02 §5.2.
- **Sample procurement pack** — exactly usecases/01 §1.1–§1.3:
  - `procurement.po.create`: tier R3, side effect, idempotent, `approval.summaryTemplate`
    (`Create a purchase order for {{ quantity }} units of {{ sku }} from supplier {{ supplier_id }}`),
    one consequence (`Commits {{ "%.2f"|format(quantity * unit_price) }} USD`).
  - `procurement.po.notify`: tier R2, side effect, `externalCommunication: true`, `idempotent: true`; the step
    is `optional`.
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
`test_no_compensation_declared_means_none_runs`.

`aep/tests/integration/test_workflows.py` (local Temporal test server):

| Case | Asserts |
|---|---|
| `test_procurement_workflow_waits_for_approval` | `validate` succeeded; `create_po` `waiting_approval`; `erp.po_create` not executed |
| `test_plan_only_previews_workflow_and_starts_nothing` | `RequestResult.plan` lists the three steps and names `create_po` in `validation.approvals_required`; zero `workflow_runs`, zero approvals, `ToolSpy` empty |
| `test_approval_payload_contains_validated_price` | Payload has `unit_price` and `supplier_id` from `validate`; consequence shows the total |
| `test_approved_workflow_creates_exactly_one_order` | One `succeeded` execution for the key; `po_id` in the result |
| `test_when_false_skips_creation` | An unknown SKU → `valid: false` → `create_po` and `notify` skipped; workflow `completed`; result reports no order |
| `test_optional_notify_failure_does_not_fail_workflow` | |
| `test_failure_after_create_runs_cancel` | A third, failing step added by the test → `undo_create_po` runs `erp.po_cancel` |
| `test_pack_policy_denies_external_channel` | Channel `teams` → `pack.sample_pack.po_external_channel` |
| `test_governed_single_action_goes_durable` | A routable R2 tool capability from `testing_pack` → `workflow`, `202`, one execution |
| `test_direct_path_with_obligation_is_redispatched` | Tenant sets `r2_requires_approval` after routing → approval requested, not executed |
| `test_workflow_deadline_from_manifest` | |

End to end: T05, all five steps of usecases/01 §2, against the stack with the `durable` profile.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_workflow_compiler.py \
  tests/unit/test_core_compensation.py tests/integration/test_workflows.py ../domain_packs/sample_pack/tests
uv run aep registry validate ../domain_packs/sample_pack
make aep-durable-up && cd aep && uv run pytest -m "e2e and durable" tests/e2e/test_scenarios.py -k t05
```

### Out of scope

Loops, sub-workflows, parallel-for-each, human tasks other than approval, workflow versioning of in-flight runs
(a run keeps the plan it was compiled to).

### Pitfalls

- A reference is the **whole** string or it is not a reference. `"PO for ${input.sku}"` is a literal — do not
  interpolate.
- Compensation tasks go through the same preflight, policy and audit as any task. They are not a back door.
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
| `aep/src/aep/devtools/keys.py`, `cli.py` | `aep dev keys` — generate an RSA 2048 key at `AEP_TXN_SIGNING_KEY_FILE` if absent (mode `0600`) |
| `Makefile` | `aep-dev-keys` calls it |

### Specification notes

- **Minting.** `mint(*, audience, subject, actor_chain, purpose, request_id, azd) -> str`, where `subject` is
  a `Principal` or a `PrincipalSnapshot`. Claims exactly as 02 §18. `exp = iat + min(AEP_TXN_TTL_S, 300)`.
  `jti = new_id("txn")`. `act` = the last agent and the last tool in the actor chain (either may be absent).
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

### Tests

`aep/tests/unit/test_txn_tokens.py`: `test_header_typ_alg_kid`; `test_claims_match_contract`;
`test_single_audience`; `test_ttl_capped_at_300`; `test_act_from_actor_chain`; `test_groups_mirror_roles`;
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
| `test_minting_needs_no_bearer_token` | A context with no user token on the request scope (as on the durable path) still yields a valid token from the principal's stored facts |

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
  of rule S8 in this work package.
