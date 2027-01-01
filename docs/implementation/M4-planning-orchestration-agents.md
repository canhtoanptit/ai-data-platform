# M4 — Planning, Orchestration and Agents

**Outcome.** A request that needs several capabilities gets a typed plan — written by a model for a declared
plan intent, or built by the platform for a message that holds several requests — the plan is validated
before anything runs, and a deterministic orchestrator executes it in dependency order with bounded concurrency.
An agent is a bounded, read-only tool loop that goes through the same choke point as everything else. What a
model sequences only reads ([ADR-021](../decisions/ADR-021-multi-step-requests.md);
[deep dive 04](../deep-dives/04-planning-and-execution.md) is the background for the whole milestone).

**Exit criteria** (specification, milestone 4):

- A valid multi-step plan runs in dependency order, with independent tasks concurrent — scenario T03.
- A plan naming an unknown capability, or containing a cycle, is rejected and **nothing** executes — T08, T09.
- The orchestrator, not the planner, controls execution — `test_core_is_pure`, `test_core_is_deterministic`.
- Retries are bounded and recorded accurately — T10.
- An agent can call only what its allow-list and the user's rights both permit — S08.
- A model-written plan cannot leave its catalogue, write, or carry a value the request did not contain —
  S39, S40. An agent that repeats itself is stopped — S41.
- A message that holds several requests has every part answered or accounted for, and no write is started
  from it — S38, S42.

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-4.1 — Plan models and the plan validator

**Goal.** The `Plan` contract and the fifteen checks that stand between a model's proposal and execution.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-3.3
**Read first.** 02 §9 (all); 05 §5.2; 04 §7.2; [ADR-016](../decisions/ADR-016-one-execution-model.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/common/plan.py` | `InputBinding`, `Condition`, `PollSpec`, `CompensationSpec`, `EvidenceRef`, `PlanTask`, `Plan`, `PlanSource` (`planner`, `workflow_manifest`, `direct`, `compound`), `PlanIssue`, `PlanValidationReport`, `PlanGrounding` (02 §9.2–§9.3) |
| `aep/src/aep/planning/models.py` | `PlannerCapability`, `PlannerConstraints`, `PlanExample`, `PlannerInput`, `PlanDraft` (a `Plan` without `plan_id`); re-exports the shared types |
| `aep/src/aep/planning/grounding.py` | `flatten_values(entities) -> GroundValues`; `ungrounded_arguments(task, capability, grounding) -> list[str]` — check 15, pure (05 §5.2) |
| `aep/src/aep/common/paths.py` | `parse_path(text) -> tuple[Segment, ...]`; `extract(value, path)`; `resolve_in_schema(schema, path) -> Resolved` |
| `aep/src/aep/planning/graph.py` | `levels(tasks) -> tuple[list[list[str]], list[str]]` — Kahn's algorithm; the second value is the nodes left in a cycle |
| `aep/src/aep/planning/content_rules.py` | The forbidden-content patterns of 05 §5.2 and `scan(value, schema) -> list[Finding]` |
| `aep/src/aep/planning/validator.py` | `PlanValidator.validate(plan, ctx, *, source, grounding=None)`; `PlanValidator.normalise(plan, report) -> Plan`; `ExampleChecker` — the `PlanExampleChecker` port of `aep.common.ports` (WP-1.2): checks 1–3, the type part of 4, and 6–15 for a plan example, with no caller and no tenant, resolving capabilities from the **bundle being validated** and its declared dependencies (the pack is not installed yet) |
| `aep/src/aep/cli.py`, `aep/src/aep/runtime/container.py` | The composition root passes `ExampleChecker` to the pack validator as `env.plan_checker`, so `aep registry validate` and `POST /v1/registry/validate` run rule C10 in full. `aep.registry` still imports nothing from `aep.planning` |

### Specification notes

- **Where the types live.** `planning` and `orchestration` are sibling modules and must not import each other.
  Everything both need is in `aep.common.plan`; `runtime` composes them.
- **Order and collection.** Run the checks in the order of 02 §9.3. Check 1 failing returns immediately;
  otherwise collect every issue from every check. Checks that depend on an earlier one for a given task skip
  that task silently (do not report `plan.input_invalid` for a task whose capability is unknown).
- **Check 3.** For `source = planner`, a capability that exists but is not in `grounding.offered` is
  `plan.unknown_capability` with `details.reason = "not_offered"`. `validate` raises `ValueError` if called
  for a planner plan without `grounding` — that is a programming error, not a plan issue.
- **Check 4** also rejects a `workflow`-type capability used as a task, with `details.reason =
  "nested_workflow_unsupported"`.
- **Check 5** calls `PolicyService.authorize("capability.invoke", …)` per distinct capability, with
  `execution_mode` set from the plan. A decision with an approval obligation adds the task to
  `approvals_required`, one with a confirmation obligation to `confirmations_required`; neither is an issue.
  Evaluate tasks in topological order with `confirmation="none"` until a side-effecting task has carried the
  confirmation obligation, and `confirmation="inherited"` for the tasks after it (02 §9.3) — the report then
  names the one task at which the requester will be asked.
- **Check 8.** Copy the input schema, remove bound argument names from `required`, validate `task.input`.
  A name present in both `input` and `input_bindings` is `plan.input_invalid`.
- **Check 9.** `resolve_in_schema` walks `properties` for `.name` and `items` for `[n]`. Results: `found`,
  `unknown_allowed` (the path enters an object with `additionalProperties: true`), `invalid`. Only `invalid` is
  an issue. Applies to input bindings, `output_bindings`, `when`, `poll.until`, compensation bindings and
  `approval_evidence`; an evidence binding must also end at a scalar or an array of scalars. A
  binding to an `optional` task is invalid.
- **Check 10.** `estimated = {"tasks": n, "depth": longest path, "max_parallel": widest level}`.
- **Check 8** treats an argument as present when it is bound or when the capability's `inputDefaults` cover
  it (the invoker fills those at preflight, 05 §7).
- **Check 12** depends on `source`: for `planner` and `compound`, any `when`, `poll`, `compensation`,
  `approval_evidence` or `output_bindings` is an issue, and so is any task whose capability has `sideEffect: true`
  (`details.reason = "side_effect_in_model_plan"`); for `planner` only, so is a tier above R1. A compound
  plan may hold a tier R2 **read**: it is the task the direct path would have run for that part. For every source: no R4 task; a polling task's capability
  has no side effect; a poll allows at most 500 iterations.
- **Check 15** (planner only) — the five rules of 02 §9.3, in `grounding.py`. Walk each top-level argument's
  value; for every leaf find its schema node the way check 13 does. `flatten_values` produces a set of folded
  strings and a set of numbers from the entity values: a scalar, each item of a list, each scalar field of an
  object (a date range contributes its `start` and `end`). Numbers in `grounding.user_text` (the user's own words — never the reworded goal):
  `(?<![\w.])\d+(?:\.\d+)?(?![\w.])`. Compare numbers as `Decimal`. One issue per ungrounded argument, with
  `details = {"argument": name}`; do not put the value in the message. Free-text inputs come from one helper,
  `free_text_inputs(capability)`: the manifest's `planning.freeTextInputs`, plus `question` when the
  capability is a retrieval. The default rule accepts the schema `default` and a **literal** `inputDefaults`
  value only; a `$ctx.…` default is never a value a planner may write, which keeps the function pure.
- **Declining.** A planner plan with an empty `tasks` list yields exactly one issue, `plan.not_possible`, and
  no other check runs. For every other source an empty task list is `plan.schema_invalid`.
- **Check 13** scans every string in `input`, recursively, and looks up the schema node for each to honour
  `format: uri`.
- **Check 14.** Order `public < internal < confidential < restricted`. For each binding: the producer
  capability's `data.classification` must be ≤ the consumer's `data.maxInputClassification`.
- **`normalise`** returns the plan that will be stored and executed: versions pinned from
  `report.resolved_versions`, implied dependencies added to `depends_on`, tasks in a stable topological order
  (ties broken by original position).
- The validator makes **no model call** and performs no write.

### Tests

`aep/tests/unit/test_paths.py`: `test_parse_valid_paths`; `test_reject_wildcards_filters_and_expressions`;
`test_extract_nested_and_indexed`; `test_resolve_found_unknown_allowed_invalid`.

`aep/tests/unit/test_plan_graph.py`: `test_levels_of_diamond`; `test_cycle_nodes_reported`;
`test_self_dependency`; Hypothesis: `test_random_dag_has_no_cycle_nodes`, `test_adding_back_edge_creates_cycle`.

`aep/tests/unit/test_plan_grounding.py`: `test_flatten_scalar_list_and_object_values`;
`test_number_tokens_ignore_digits_inside_words` (`Q2`, `SKU-1042`, `v1.2` contribute nothing);
`test_nested_argument_leaves_are_each_checked`; `test_function_is_pure`.

`aep/tests/unit/test_plan_validator.py` (a registry from `testing_pack` and `routing_pack`, with `pack_builder`
for the cases that need an unusual manifest; `StaticPolicyDecisionPoint`):

| Case | Issue expected |
|---|---|
| `test_valid_three_task_plan` | none; versions resolved; `estimated` correct |
| `test_duplicate_task_ids` · `test_bad_task_id` · `test_reserved_undo_prefix` | `plan.schema_invalid` — the last for a task id `undo_x` in a plan of any source |
| `test_unknown_capability` | `plan.unknown_capability` (T08) |
| `test_planner_capability_not_offered` | A registered, authorised capability outside `grounding.offered` → `plan.unknown_capability`, `details.reason == "not_offered"` (S39); the same plan with `source = workflow_manifest` is accepted |
| `test_planner_plan_with_side_effecting_task` · `test_planner_plan_with_r2_read` · `test_compound_plan_with_side_effecting_task` | `plan.forbidden_content`, `side_effect_in_model_plan` (S39) |
| `test_compound_plan_with_r2_read_is_allowed` · `test_argument_covered_by_input_default_may_be_absent` | none |
| `test_retrieval_question_is_free_text_without_declaration` | none |
| `test_ctx_input_default_written_as_literal_is_ungrounded` · `test_number_only_in_reworded_goal_is_ungrounded` (the number is absent from `user_text`) | `plan.ungrounded_argument` |
| `test_literal_from_entity_value` · `…_from_item_of_list_entity` · `…_from_date_range_field` · `…_from_enum` · `…_boolean` · `…_from_schema_default` · `…_from_input_default` · `…_number_in_goal` · `…_free_text_input` | none |
| `test_invented_identifier` · `test_period_of_another_year` · `test_number_not_in_goal` (`2` with the goal "compare Q2 and Q3") · `test_free_text_over_500_characters` · `test_string_in_non_free_text_input` | `plan.ungrounded_argument` naming the argument (S40) |
| `test_grounding_compares_folded_strings_and_decimal_numbers` | `"Hanoi"` grounds `"hanoi"`; `5` grounds `5.0` |
| `test_grounding_not_applied_to_workflow_or_compound_plans` | none |
| `test_empty_planner_plan_is_not_possible` · `test_empty_workflow_plan_is_schema_invalid` | `plan.not_possible` alone; `plan.schema_invalid` |
| `test_planner_plan_without_grounding_raises` | `ValueError` |
| `test_example_checker_runs_without_a_caller_or_tenant` | Against a bundle that is not installed: the sample-shaped example passes; one with a period that is not among its `entities` → `plan.ungrounded_argument`; no policy call and no registry lookup of tenant enablement is made |
| `test_rule_c10_uses_the_checker` | `aep registry validate` on a pack whose plan example has an invented argument reports C10 |
| `test_capability_not_enabled_for_tenant` · `test_workflow_capability_as_task` | `plan.capability_not_available` |
| `test_unauthorised_task` | `plan.unauthorized_task` |
| `test_unknown_dependency` · `test_unknown_binding_task` | `plan.unknown_task_ref` |
| `test_two_task_cycle` | `plan.cycle` with both ids in `details.cycle` (T09) |
| `test_literal_input_invalid` · `test_name_in_both_input_and_binding` | `plan.input_invalid` |
| `test_bound_argument_need_not_be_literal` | none |
| `test_binding_to_missing_property` · `test_binding_to_optional_task` | `plan.binding_invalid` |
| `test_binding_into_open_object_allowed` | none |
| `test_too_many_tasks` · `test_too_deep` · `test_too_wide` | `plan.budget_exceeded` |
| `test_side_effect_without_idempotency_or_compensation` | `plan.side_effect_without_idempotency`; the same task is accepted when its capability declares `reconcile` |
| `test_compensation_bound_to_another_task` | A compensation whose binding names a task other than the one it compensates → `plan.binding_invalid` |
| `test_planner_plan_with_when` · `…_with_poll` · `…_with_compensation` · `…_with_output_bindings` · `…_with_approval_evidence` | `plan.forbidden_content` |
| `test_evidence_binding_must_be_scalar` | An `approval_evidence` binding ending at an object → `plan.binding_invalid` |
| `test_r4_task` · `test_poll_on_side_effecting_capability` · `test_poll_iteration_cap` | `plan.forbidden_content` |
| `test_sql_in_argument` · `test_shell_sequence_in_argument` · `test_script_tag_in_argument` | `plan.forbidden_content` (S12) |
| `test_url_rejected_unless_format_uri` | one rejected, one accepted |
| `test_confidential_output_into_internal_only_input` | `plan.data_policy_violation` |
| `test_all_issues_collected` | three independent faults → three issues |
| `test_approvals_required_listed` | task id listed; plan still valid |
| `test_confirmation_listed_once_for_the_first_write` | A workflow-manifest plan with two side-effecting tasks, origin `text` → `confirmations_required` holds the first only; with origin `invoke` it is empty |
| `test_normalise_pins_versions_and_adds_implied_dependencies` | |
| `test_validator_makes_no_model_call_and_no_write` | `FakeModelGateway` with an empty script; row counts unchanged |

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_paths.py tests/unit/test_plan_graph.py tests/unit/test_plan_validator.py \
  tests/unit/test_plan_grounding.py
uv run lint-imports
```

### Out of scope

Calling a model, storing plans, executing anything, compiling workflow manifests (WP-5.3).

### Pitfalls

- A path is data, not an expression: no `eval`, no JSONPath library. The grammar is three token kinds.
- The policy pre-check here does not replace the check at execution time. Both exist on purpose.
- Checks 3, 12 and 15 repeat what the JSON-Schema `enum` and pack rule SF19 already promise. Keep them: a
  provider may not enforce the `enum`, and a manifest can change after an intent was reviewed.
- Do not make grounding "smart" — no fuzzy match, no date arithmetic, no unit conversion. A value is in the
  request or it is not; the planner is told to copy.

---

## WP-4.2 — Orchestration core, the inline engine, persistence and the progress stream

**Goal.** A pure, deterministic state machine that decides what runs next; an in-process engine that performs its
effects; durable records of every transition; and a stream of progress events.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.1
**Read first.** 02 §10 (all), §5.4, §5.6, §9.2 (plan result), §16.1; 05 §6.1–§6.3, §6.5, §14; 03 §7, §11 (outbox);
[ADR-002](../decisions/ADR-002-orchestration-engines.md), [ADR-008](../decisions/ADR-008-event-bus.md).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0006_orchestration.py` | `plans` (source includes `compound`), `workflow_runs` (with `cancel_requested_at`), `task_runs` (with `defaults_at`), `agent_runs` (with `stop_reason`), `outbox` with both indexes (03 §7, §11). Use `rls()` for each table, add each to `TENANT_DATA_MAP` (WP-0.3's `tenant_data.py`), end with `apply_grants()`; none of them is granted to the export role, so no `auditor_read` |
| `aep/src/aep/orchestration/state.py` | `TaskState`, `ExecutionState`, `TaskMeta`, every event and effect class, `IllegalTransition` |
| `aep/src/aep/orchestration/core.py` | `initial_state`, `apply` |
| `aep/src/aep/orchestration/conditions.py` | `evaluate(condition, load_output) -> bool` (I/O side; used by engines, not the core) |
| `aep/src/aep/orchestration/select.py` | `select_engine(plan, report, caps, requested_mode) -> Literal["inline", "temporal"]` (05 §6.5) — no budget argument and no time criterion: a read that outlasts the caller's wait is answered `202` and finishes inline (02 §5.1) |
| `aep/src/aep/orchestration/ports.py` | `ExecutionEngine`, `WorkflowHandle`, `WorkflowView` (02 §10.6) |
| `aep/src/aep/orchestration/tasks.py` | `TaskRunner` — the engine-independent bodies of *preflight a task* and *execute a task*, built on the invoker |
| `aep/src/aep/orchestration/inline.py` | `InlineEngine` (05 §6.3) |
| `aep/src/aep/orchestration/service.py` | `ExecutionService.start(plan, report, ctx, *, source, requested_mode)`; `plan_result(state, plan)` |
| `aep/src/aep/storage/repositories/workflows.py` | `PlanRepository`; `WorkflowRepository.save(state)`, `.view(workflow_id, tenant_id)` |
| `aep/src/aep/storage/outbox.py` | `Outbox.add(conn, envelope)`; `read_for_request(tenant_id, request_id, after_event_id)` |
| `aep/src/aep/runtime/finalize.py` | `finalize_request(workflow_id, tenant_id)` — result, response, request row, assistant message, `request.completed` |
| `aep/src/aep/api/sse.py`, `routers/requests.py` | `GET /v1/requests/{id}/events` |
| `aep/src/aep/api/routers/workflows.py` | `GET /v1/workflows/{id}`, `POST /v1/workflows/{id}/cancel` |
| `aep/src/aep/worker/jobs/__init__.py` | `JOBS: dict[str, JobSpec]` (`fn`, `interval_seconds`, `ops_session`) |
| `aep/src/aep/worker/jobs/janitor.py`, `outbox_relay.py` | 05 §14 (stale inline runs); marks outbox rows published (log sink until an event bus exists) |
| `aep/src/aep/cli.py` | `aep jobs list`, `aep jobs run <name>` |

### Specification notes

**Core**

- `ExecutionState` (immutable): `workflow_id`, `status`, `tasks` (ordered mapping of `TaskState`), `budget`,
  `deadline_at`, `counters` (a `UsageSummary`), `taint`, `in_preflight` (set of task ids), `cancel_requested`,
  `completion_seq`, `error`. `TaskState`: `task_id`, `status`, `attempt`, `poll_iteration`, `first_started_at`,
  `depends_on`, `optional`, `poll`, `idempotency_key`, `approval_id`, `output_ref`, `error`, `completed_seq`,
  `reconcile_attempts`.
- Implement **exactly** the transition tables of 02 §10.2 and §10.3, the row for a refused retry included: a
  task whose last attempt ended `tool.outcome_unknown` (`TaskState.error` keeps that error while the task waits
  in `retry_scheduled` and `ready`) and whose next preflight fails ends `failed` with `tool.outcome_unknown`,
  the refusal in `details.blocked_by` and no compensation — a refusal to look again does not turn "may have
  happened" into "failed". The same holds when that next attempt passes preflight and is refused at the
  gateway before the tool is called (02 §11.4 steps 3–5: a lock or an expiry that landed in between): the
  task runner reports it as `TaskFailed(refused_before_call=True)`, and the core treats that event on a task
  whose previous error is `tool.outcome_unknown` exactly as the refused preflight. The runner does not
  guess: the gateway marks every refusal it raises before inserting the `running` row — steps 1 to 7 of
  02 §11.4 — with `details.stage = "pre_call"` (WP-3.2), and the runner sets the flag from that. Any other (status, event) pair raises
  `IllegalTransition`, except a late event for an already-terminal task or workflow, which is ignored and
  returns no effects (a cancelled task's result may still arrive).
- After every event, run the scheduling rule of 05 §6.1.
- **Retry.** On `TaskFailed`, call `retry.should_retry(meta.retry, error, attempt, side_effect=…,
  idempotent=…)`. Yes → `retry_scheduled` and `ScheduleRetry(task_id, delay_ms(policy, attempt, jitter_u))`.
- **A write that may have happened** (02 §10.5). `tool.outcome_unknown` is in the `transient-only` list, so an
  idempotent task is retried by the rule above, with its unchanged key. For a task that is not idempotent and
  whose `meta.reconcile_delays_ms` still has an unused entry: `retry_scheduled`, `reconcile_attempts += 1`,
  `ScheduleRetry` with that entry, `attempt` not consumed. Otherwise the task fails with the code. In this
  work package every `TaskMeta` has an empty `reconcile_delays_ms`; WP-5.6 fills it and makes the next attempt
  a look-up. `reconcile_attempts` is persisted on `task_runs` with the rest of the task state — the look-up
  reads it there. A non-optional task that fails with this code fails the workflow like any other failure
  (withholding compensation is WP-5.3); an optional one does not.
- **Starting taint.** `initial_state(..., taint=…)` seeds `state.taint`; the engines pass the request's
  `initial_taint` (03 §5), which is empty until WP-5.8. `test_initial_taint_reaches_first_preflight`.
- **Polling.** `TaskSucceeded(poll_satisfied=False)`: if `now + interval ≤ first_started_at + timeout` →
  `retry_scheduled`, `poll_iteration += 1`, `ScheduleRetry(interval × 1000)`; else `failed` with `tool.timeout`.
  `attempt` is not consumed.
- **Budget.** Add each event's `usage` to `counters`. When a counter passes its limit, tasks that would be
  released are failed with `budget.exhausted` instead.
- **Taint.** `TaskSucceeded(tainted=True)` sets `state.taint`; nothing clears it. In a compound plan
  (`source = compound`) the parts are separate requests that share a message, so the task runner hands a
  `part_<n>` task only its own part's taint, never `state.taint` as a sibling left it (02 §10.4); the result
  does not depend on which part finished first.
- **Cancellation and deadline.** `CancelRequested`: non-running tasks → `cancelled` at once; running tasks get a
  `CancelTask` effect and become `cancelled` on `TaskCancelled`; then the workflow is `cancelled`.
  `DeadlineReached` does the same and ends `expired`.
- The core never reads an output, the clock, a random source or an id generator. `now` and `jitter_u` arrive as
  arguments; conditions are evaluated by the engine and reported as events.

**Task runner** (`tasks.py`) — shared by both engines so they cannot diverge:

- `preflight(task, state, ctx) -> Event`: if the task has `when`, evaluate it against stored outputs and answer
  `PreflightSkipped` when false; build the `CapabilityCall` (scope = workflow id; `message` = `requests.input_text` of the workflow's request, for `$ctx.message` — for a `part_<n>` task of a compound plan, the text of part n from the stored routing decision instead (WP-4.5); for a polling task the key's
  task component is `"<task_id>#<poll_iteration>"`, so each poll is a fresh read while a retry of one poll is
  still deduplicated); merge `state.taint` into the context; call `invoker.preflight(call, ctx, defaults_at=...)`; at the task's **first** preflight the runner reads the
  clock once and stores that instant in `task_runs.defaults_at` (03 §7); every later preflight of that task —
  after an approval, on a retry or a look-up — passes the stored instant, so `$ctx.today` and `$ctx.now`
  resolve to the same values, and locale, timezone and message come from the request's row, which does not
  change (05 §7 step 2). The idempotency key and the approved payload hash therefore cannot drift.
  `task_runs.input` is the redacted copy for display and is never read back as arguments; map the result to `PreflightPassed`, `PreflightNeedsApproval` or
  `PreflightFailed`.
- `execute(task, state, ctx) -> Event`: `invoker.preflight` **again** (authorization is re-checked at the moment
  of execution), then `invoker.invoke`; for a polling task evaluate `until`; answer `TaskSucceeded` or
  `TaskFailed` with the attempt's usage.

**Inline engine** — the loop of 05 §6.3 over a `TaskGroup`. `RequestApproval` raises `EngineMismatch`
(a plan needing approval must never have been given to it).

**Execution service**

1. Store the plan (`validated`), then mark it `executed` when a run starts.
2. Build the `PrincipalSnapshot`; `deadline_at` by the plan's source (the table after 02 §10.3): `planner` and
   `compound` → `now + budget.max_runtime_seconds`; `direct` → `now + AEP_CONFIRMATION_TTL_S` + the approval's
   lifetime (`expirySeconds` of the capability, else the tenant's `approvals.default_expiry_seconds`; 0 when no
   approval can be required) + 1 hour; `workflow_manifest` → `now + deadlineSeconds`. This work package
   implements the table as `deadline_for(source, plan, ctx, caps)` and uses it for the sources it runs; WP-5.3
   passes the other two. `authz_expires_at = now + ctx.tenant_settings.approvals.authz_window_seconds`
   (default 7 days; 03 §7, 04 §3.5).
3. `select_engine`. `temporal` with `AEP_DURABLE_ENGINE=none` → `workflow.durable_engine_unavailable`.
4. Insert `workflow_runs` and `task_runs`; audit `workflow.started`; start the engine.

`plan_result` implements the precedence in 02 §9.2.

**Persistence.** `WorkflowRepository.save(state)` writes, in one transaction: the workflow row, each changed
task row, one outbox event `task.status_changed` per changed task, and — on a terminal workflow status —
`workflow.completed` or `workflow.cancelled` in audit.

**Progress stream.** Owner-checked like `GET /v1/requests/{id}`. Poll `read_for_request` every 250 ms; send a
comment line (`: keep-alive`) every 15 s; honour `Last-Event-ID`; close after `request.completed` or
`request.failed`. A stream opened on a finished request replays its events and closes. Emitters: the request
service (`request.accepted`, `routing.decided`, `output.delta` once, `request.completed` / `request.failed`),
the planner path (`plan.validated`), the repository (`task.status_changed`).

**Cancel endpoint.** Terminal → `409 conflict.state`. An inline execution is not tied to the HTTP call that
started it (05 §2.2 step 9, §6.3): a client that disconnects cancels nothing. The endpoint sets
`workflow_runs.cancel_requested_at`; the inline engine's `_next_event` reads that column at least once a
second and feeds `CancelRequested` to the core, so the request reaches the run on whichever replica holds it.
Durable executions are signalled in WP-5.2.

**Jobs.** `janitor` (ops session `janitor`): requests still `running` more than 60 s after their
`run_deadline_at` (WP-3.3 writes it for every request served in the API process, with or without a plan) →
`failed` with `internal.error` (02 §5.1), and the inline `workflow_runs` row of each, if it has one, likewise. `outbox_relay`: mark
rows published in batches; add `outbox_relay` to `ALLOWED_OPS_JOBS` and its test.

### Tests

`aep/tests/unit/test_core_transitions.py`: one parametrised case per row of 02 §10.2 and §10.3;
`test_unlisted_transition_raises`; `test_late_event_for_terminal_task_is_ignored`.

`aep/tests/unit/test_core_scheduling.py`: `test_dependencies_respected`; `test_parallel_limit_respected`;
`test_optional_failure_does_not_fail_workflow`; `test_failure_skips_dependents_and_fails_workflow`;
`test_preflight_skipped_skips_dependents`; `test_retry_then_ready`; `test_retry_exhausted`;
`test_poll_reschedules_without_consuming_attempt`; `test_poll_timeout_fails_with_tool_timeout`;
`test_cancel_mixed_statuses`; `test_deadline_expires`; `test_budget_exhaustion_fails_next_release`;
`test_taint_is_sticky`; `test_waiting_approval_then_approved_repreflights`; `test_approval_rejected`;
`test_approval_expired`; `test_unknown_outcome_of_idempotent_task_is_retried`;
`test_unknown_outcome_schedules_reconcile_attempts_with_given_delays` (three entries → three
`ScheduleRetry` effects with those delays, `attempt` unchanged, then `failed` with `tool.outcome_unknown`);
`test_unknown_outcome_without_idempotency_or_reconcile_fails_at_once`;
`test_refused_retry_keeps_unknown_outcome` (an idempotent task unknown, then `PreflightFailed(subject.locked)` →
`failed` with `tool.outcome_unknown`, `details.blocked_by == "subject.locked"`, no `undo_` task; the same for a
reconcile attempt refused with `budget.exhausted`, and for `TaskFailed(approval.expired, refused_before_call=True)`
on the attempt after an unknown one);
`test_unknown_outcome_on_optional_task_does_not_fail_workflow`; `test_initial_taint_reaches_first_preflight`.

`aep/tests/unit/test_core_properties.py` (Hypothesis, random acyclic plans driven by a random but valid event
source): a task never runs before its dependencies succeeded; running + in-preflight never exceeds
`max_parallel_tasks`; every run terminates; the terminal workflow status agrees with the task statuses.

`aep/tests/unit/test_core_purity.py`: `test_core_is_pure` (parse `core.py` and `state.py` with `ast`: imports
only from the standard library allow-list, `pydantic` and `aep.common`; no `datetime.now`, `time`, `random`,
`uuid`, `asyncio`); `test_core_is_deterministic` (the same event sequence twice gives byte-identical state JSON).

`aep/tests/unit/test_select_engine.py`: one case per branch of 05 §6.5; `test_default_budget_read_plan_is_inline`
(a read-only plan under the default `max_runtime_seconds = 120` with `AEP_SYNC_TIMEOUT_S = 25` is `inline`);
`test_signature_has_no_budget_argument`.

`aep/tests/integration/test_inline_engine.py`:

| Case | Asserts |
|---|---|
| `test_diamond_plan_runs_in_order` | Two independent `testing.slow` tasks have overlapping intervals; the join starts after both finish |
| `test_binding_carries_output` | |
| `test_every_transition_is_persisted_with_an_outbox_event` | |
| `test_execution_reauthorises` | Permission removed between preflight and execute → task fails `policy.denied`; `ToolSpy` empty |
| `test_plan_needing_approval_is_engine_mismatch` | |
| `test_cancel_endpoint_stops_an_inline_run` | A plan with a slow task, running; `POST …/cancel` → within two seconds tasks `cancelled`, workflow `cancelled`. The run was started through a second engine instance than the one that handles the cancel call (the column carries the request, not a handle) |
| `test_client_disconnect_does_not_cancel` | The client closes the connection while the plan runs → the workflow completes |
| `test_compound_taint_is_per_part` | Two `part_<n>` tasks through the task runner, one of which reads tainted output → the other's preflight context is untainted, whichever finishes first |
| `test_defaults_are_pinned_across_preflights` | A task whose capability has `inputDefaults: { day: $ctx.today }`: first preflight on day 1 of the test clock, second on day 2 → both resolve day 1; `task_runs.defaults_at` is set once; the idempotency key is the same; `task_runs.input` shows a redacted field as redacted while the call carried the real value |
| `test_deadline_expires_workflow` | |
| `test_tainted_output_taints_later_preflight` | |

`aep/tests/integration/test_retry.py` — scenario T10, the three cases of usecases/01 §2, at workflow level.

`aep/tests/integration/test_execution_service.py`: `test_snapshot_and_deadlines_stored`; `test_deadline_follows_the_plan_source` (planner and compound: the request's
`max_runtime_seconds`; direct: confirmation TTL + approval lifetime + 1 h; a tenant `authz_window_seconds` of
3600 sets `authz_expires_at` an hour out); `test_ctx_default_is_resolved_once_per_task` (`$ctx.today` with the
clock moved by a day between the first and second preflight: the stored input and the idempotency key are
unchanged);
`test_durable_needed_but_unconfigured_is_503_and_nothing_runs`; `test_plan_result_single_leaf`;
`test_plan_result_several_leaves`; `test_plan_result_output_bindings`.

`aep/tests/integration/test_progress_stream.py`: `test_events_in_order`; `test_resume_after_last_event_id`;
`test_closes_on_terminal_event`; `test_replay_for_finished_request`; `test_foreign_request_is_404`.

`aep/tests/integration/test_workflows_api.py`: `test_view`; `test_foreign_workflow_is_404`;
`test_cancel_terminal_is_409`.

`aep/tests/integration/test_janitor.py`: `test_stale_inline_run_marked_failed` (more than 60 s past its request's
`run_deadline_at`); `test_stale_direct_request_without_a_run_is_marked_failed`; `test_fresh_run_untouched`; `test_run_past_max_runtime_but_within_the_margin_is_untouched`.

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_core_transitions.py tests/unit/test_core_scheduling.py \
  tests/unit/test_core_properties.py tests/unit/test_core_purity.py tests/unit/test_select_engine.py
uv run pytest -m integration tests/integration/test_inline_engine.py tests/integration/test_retry.py \
  tests/integration/test_execution_service.py tests/integration/test_progress_stream.py \
  tests/integration/test_workflows_api.py tests/integration/test_janitor.py
AEP_ENV=dev uv run aep jobs list
```

### Out of scope

The planner (WP-4.3), agents (WP-4.4), approvals (WP-5.1), Temporal (WP-5.2), compensation (WP-5.3). The core
already carries the approval and polling transitions; nothing produces those events yet.

### Pitfalls

- State is immutable. `apply` returns a new state; never mutate a model in place (`model_copy(update=…)`).
- Use `asyncio.TaskGroup` in the inline engine; a bare `create_task` loses exceptions.
- Do not let the engine make a scheduling decision. If you find yourself writing `if task.status == …` in
  `inline.py`, the logic belongs in the core.
- Time in tests comes from `FixedClock`; the Hypothesis tests must not sleep.

---

## WP-4.3 — The planner and the planned path

**Goal.** For a declared plan intent, a model proposes a read-only `Plan` from the values the platform found;
the platform validates, revises at most twice, executes, answers and shows the steps — scenarios T03, T08, T09,
S39 and S40.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.2
**Read first.** 02 §9.1, §9.3 (checks 3, 12, 15, declining), §5.1 (`plan_only`), §5.2 (`plan`,
`interpretation`), §8.4 (rows 6 and 12); 05 §5.1, §5.4, §13; 04 §7.2; 08 §8.1 (`strategy: plan`,
`planExamples`), §4.2 (`planning.freeTextInputs`); usecases/01 §1.2, §1.3, §1.6, §2 (T03, T08, T09);
[deep dive 04 §3.5–§3.9](../deep-dives/04-planning-and-execution.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/planning/planner.py` | `Planner` protocol; `ModelPlanner.propose(input) -> PlanDraft`; `PlanningService.plan(ctx, decision) -> tuple[Plan, PlanValidationReport]` |
| `aep/src/aep/models/prompt_files/planner.md` | `platform.planner@2` (05 §5.1) |
| `aep/src/aep/planning/interpretation.py` | `render_plan_interpretation(plan, state, outputs, registry) -> str` (05 §5.4) |
| `aep/src/aep/locales/en.yaml` | `refuse.plan_invalid`, `refuse.plan_not_possible`, `fail.plan_step` |
| `aep/src/aep/response/summariser.py` | `llm_summary` response mode |
| `aep/src/aep/models/prompt_files/respond_summary.md` | `platform.respond.summary@1` |
| `aep/src/aep/runtime/service.py` | The `planned_multi_step` path; `options.plan_only` for planned requests (workflows in WP-5.3, compound in WP-4.5) |
| `domain_packs/sample_pack/` | Capabilities `sales.revenue.read` and `analytics.compare_periods`, their tools `sales_api.revenue` and `analytics.compare` with tests, schemas and templates; intent `sales.compare_periods` (`strategy: plan`); permissions and role bindings; fixtures `plan-compare-sales`, `plan-unknown-capability`, `plan-cycle` |
| `aep/tests/e2e/test_scenarios.py` | `test_t03_multi_step`, `test_t08_unknown_capability`, `test_t09_cycle` |

### Specification notes

- **Planner input** is built from the routing decision: the intent's authorised candidates, each with its
  title, description, resolved schemas and `planning.freeTextInputs` (a `retrieval` capability's `question`
  counts as free text without being listed); the goal — `IntentResult.standalone_text` when set (the
  classifier has already passed it through the text guard, WP-2.3), otherwise the normalised user text;
  the entities of the routing decision (for a plan intent routing has already completed them from the user's
  earlier messages, WP-2.4); up to three plan examples from the intent manifest;
  constraints from `ctx.budget`. No conversation history, no subject id, no data. A candidate that is
  side-effecting, above tier R1 or a workflow is left out even if a manifest listed it (rule SF19 should have
  rejected the pack; this is the second line).
- **Prompt.** The seven parts of 05 §5.1 in that order. "Values from the request" is a compact JSON object:
  entity name → `{ "value", "label" }`. Plan examples are rendered as `Request:`, `Values:`, `Plan:` blocks.
- **Grounding.** Build `PlanGrounding(offered, user_text, entities)` once and pass it to every validation of
  every attempt. `user_text` is the message followed by the user messages among the turns the classifier was
  shown — the user's own words. It is **not** `user_goal`: a reworded goal must not be able to ground a
  number.
- **Structured output.** Set `response_schema` to `PlanDraft`'s JSON Schema with `tasks[].capability_id`
  patched to an `enum` of the candidate ids, and with `when`, `poll`, `compensation`, `output_bindings`
  removed from the schema altogether. `ModelGateway.structured` uses a supplied `response_schema` instead of
  generating one.
- **The loop** is 05 §5.1: at most three model calls (one proposal, two revisions). Each attempt is stored in
  `runtime.plans` with its report and `revision_count`; `plan.validated` is audited and put on the stream.
- The platform assigns `plan_id`; `reasoning_summary` is truncated to 500 characters before storage.
- After three invalid plans the request is `refused` with `plan.schema_invalid` and the localised text
  `refuse.plan_invalid`. No task has run.
- **Declined.** A plan with no tasks validates to `plan.not_possible` (WP-4.1): store the attempt as
  `rejected`, make no revision call, and end the request `refused` with `plan.not_possible` and the text
  `refuse.plan_not_possible`, which lists the titles of the intent's capabilities the caller may use.
  Mark the five outcomes of `aep_planner_outcomes_total` (`first_try`, `revised`, `rejected`, `not_possible`,
  `unavailable`) with `# metric:` comments where each is decided; WP-7.1 records them.
- **Required values first.** The planner is reached only through decision-table row 12, and row 6 has already
  asked for any required entity of the intent that has no value (WP-2.4). Do not add a second check here.
- **No replanning.** Once a plan validates it is executed as it is. A failed task fails the request with the
  task's error and the text `fail.plan_step` (the failed step's capability title; "nothing was changed"). The
  planner is never called after a task has run.
- **`plan_only`.** After validation, return `RequestResult.plan` (02 §5.2) and stop: no `workflow_runs` row, no
  task. The stored plan stays `validated`. An invalid or declined plan is returned with its issues and the
  request is `completed`.
- **Interpretation.** `render_plan_interpretation` writes one numbered line per task in plan order (02 §5.2).
  Set it as `output.interpretation`; WP-4.4 stores every interpretation with the assistant message.
- `model.unavailable` during planning fails the request with that error. No partial or default plan.
- **Planned path** in the request service: plan → `ExecutionService.start(…, source="planner")` →
  `finalize_request` → respond. The response uses the final capability's template when it declares one;
  otherwise `llm_summary`.
- **`llm_summary`.** Profile `general-reasoning`, no tools. The plan result is serialised and shortened to
  6 000 characters by dropping whole rows and counting them (the `fit_result` rule of 05 §8 — implement the
  function here as `aep/src/aep/common/fit.py`, with `aep/tests/unit/test_fit_result.py`; WP-4.4 uses it for
  agent tool results), then placed in a marked
  data block (`mark_untrusted`, WP-3.3). Instruction: state figures exactly, add nothing that is not in the
  data, answer in the request locale. Attach the leaf outputs as `output.artifacts`. (The numeric-grounding
  guard that every plan summary runs is added by WP-4.4, which owns `guardrails/numeric.py`.)
- **Sample tools.** Exactly as usecases/01 §1.3. `analytics.compare_periods` takes `current` and `previous`
  (each a revenue result) and returns `absolute_change`, `percent_change` (one decimal), `by_region`.
- **Sample intent.** `sales.compare_periods`: `strategy: plan`, entity `periods` (`sample.fiscal_quarter`,
  `required`, `many`), `planExamples: [plans/compare-two-periods.yaml]`; the gazetteer `entities/quarters.yaml`
  (usecases/01 §1.2).
- **Fixture `plan-compare-sales`** returns: `task_q2` (`sales.revenue.read`, `{"period": "2026-Q2"}`),
  `task_q3` (`{"period": "2026-Q3"}`), `task_compare` (`analytics.compare_periods`, bindings
  `previous ← task_q2 $`, `current ← task_q3 $`).

### Tests

`aep/tests/unit/test_planner.py` (`FakeModelGateway`): `test_prompt_has_goal_entities_catalogue_and_nothing_else`
(asserts the absence of the subject id, the conversation text and any tool output);
`test_goal_is_standalone_text_when_present`; `test_side_effecting_candidate_is_never_offered`;
`test_prompt_lists_values_and_free_text_inputs`; `test_at_most_three_plan_examples_rendered`;
`test_revision_prompt_has_no_task_output`;
`test_schema_restricts_capability_ids`; `test_schema_omits_workflow_only_fields`;
`test_plan_id_assigned_by_platform`; `test_revision_carries_previous_errors`;
`test_stops_after_two_revisions`; `test_reasoning_summary_truncated`.

`aep/tests/integration/test_planned_path.py`:

| Case | Asserts |
|---|---|
| `test_compare_sales_executes` | Three tasks; reads overlap; compare after both; `absolute_change = 160000`, `percent_change = 12.8`; engine `inline` |
| `test_unknown_capability_never_executes` | Three stored attempts, all `rejected`; last `revision_count = 2`; request `refused`; zero `task_runs` and `tool_executions` |
| `test_cycle_never_executes` | `plan.cycle`, both ids in `details.cycle`; zero tasks |
| `test_valid_after_one_revision` | First draft invalid, second valid → executes; two plan rows |
| `test_invented_period_is_rejected_then_refused` | S40: the scripted plan uses `2025-Q2` for the request "Compare sales for Q2 and Q3" on all three attempts → `plan.ungrounded_argument` naming `period`; request `refused`; zero `task_runs` and `tool_executions` |
| `test_ungrounded_then_grounded_revision_executes` | The second attempt copies the entity values → executes |
| `test_plan_naming_unoffered_or_writing_capability_never_executes` | S39: a plan naming `testing.write.run`, and one naming a registered read outside the intent's list → rejected; `ToolSpy` empty |
| `test_planner_declines` | Empty task list → one plan row `rejected` with `plan.not_possible`; **one** model call; request `refused`; text lists the intent's capability titles |
| `test_missing_required_entity_never_reaches_planner` | "Compare sales" → `waiting_input`, `missing = ["periods"]`; `FakeModelGateway` saw no planner call |
| `test_follow_up_goal_is_standalone` | History "Compare sales for Q2 and Q3", message "and against Q1?" with a scripted classifier `standalone` ("Compare sales for Q3 against Q1") → the planner prompt contains the standalone wording and all three quarters as values, and not the conversation; a plan using `2026-Q3` and `2026-Q1` validates and runs |
| `test_reworded_goal_cannot_ground_a_number` | The scripted `standalone` contains "top 7", the user's words do not → a plan with `limit: 7` is `plan.ungrounded_argument` |
| `test_failed_step_fails_request_and_names_the_step` | `sales.revenue.read` fails for good → request `failed`; text is `fail.plan_step` with the capability title; no second planner call |
| `test_plan_only_returns_plan_and_runs_nothing` | `RequestResult.plan` has three tasks; zero `workflow_runs`; plan row `validated` |
| `test_interpretation_lists_executed_steps` | `output.interpretation` has three numbered lines, each beginning with a capability title |
| `test_summary_shortens_by_rows_and_attaches_artifacts` | |
| `test_planner_unavailable_fails_cleanly` | `model.unavailable`; nothing stored as executed |
| `test_planning_disabled_for_tenant_refuses` | Decision-table row 13 |
| `test_template_used_when_final_capability_has_one` | No summary model call |
| `test_llm_summary_marks_data_and_counts_usage` | |
| `test_planner_calls_count_against_budget` | |

`aep/tests/unit/test_fit_result.py`: `test_small_result_unchanged`; `test_rows_dropped_from_the_end_and_counted`
(the shortened text is valid JSON); `test_at_least_one_row_kept`; `test_non_table_is_cut_at_limit`.

`aep/tests/unit/test_plan_interpretation.py`: `test_one_numbered_line_per_task_in_plan_order`;
`test_task_interpretation_preferred_over_arguments`; `test_at_most_three_arguments_each_cut_at_40`;
`test_skipped_task_is_marked`.

`domain_packs/sample_pack/tests/`: `test_revenue.py`, `test_compare.py` (including `assert_tool_contract`).

End to end: T03, T08, T09 as specified in usecases/01 §2.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_planner.py tests/unit/test_fit_result.py \
  tests/unit/test_plan_interpretation.py tests/integration/test_planned_path.py ../domain_packs/sample_pack/tests
AEP_ENV=dev uv run aep registry validate ../domain_packs/sample_pack
make aep-up && make aep-e2e
make aep-ask Q="Compare sales for Q2 and Q3" USER=alice
# execution_mode "planned_multi_step", output.data.percent_change 12.8
```

### Out of scope

Plans with side effects — a model-written plan never has one (ADR-021); plan caching; re-planning after a task
failure; compound requests (WP-4.5); `aep plans report` and `export` (WP-7.5).

### Pitfalls

- The model writes a *proposal*. Never execute a `PlanDraft`; only the normalised, validated `Plan`.
- Do not "repair" a plan in code (dropping an unknown task, breaking a cycle). Report the issue; the model
  revises or the request is refused.
- Changing `planner.md` requires a version bump in its header and in `PROMPT_HASHES.json`.
- The planner arranges values; it never supplies them. If a test needs the model to "work out" a period or an
  id, the test is wrong — add the entity.
- Never pass a task result, an error message from a tool, or conversation text to the planner — not on a
  revision either. `previous_errors` are validator issues only.

---

## WP-4.4 — Agent runtime

**Goal.** A bounded, read-only tool-calling loop on LangGraph that reaches capabilities only through the
invoker, does not repeat itself, and ends with a structured answer — security scenario S41.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.3
**Read first.** 05 §8 (all, including "Repeated calls", "The last step" and "Stop reason"), §1 (the
`CapabilityCaller` port); 08 §6 (including `context`); 04 §3.3, §7.2–§7.3;
[deep dive 04 §3.12](../deep-dives/04-planning-and-execution.md);
02 §12.1 (`acting_agent`), §15, §5.2 (`interpretation`, `artifacts`, `warnings`), §19
(`AEP_AGENT_CONTEXT_MAX_CHARS`); usecases/01 §1.1, §1.6.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | `langgraph==1.2.25`. No LangChain model, tool or agent package. |
| `aep/src/aep/agents/ports.py` | `AgentRuntime` protocol; `AgentRunResult` (`output`, `evidence`, `status`, `stop_reason`, `steps`, `tool_calls`, `usage`, `tainted`) |
| `aep/src/aep/agents/functions.py` | Capability → function-spec projection; `to_function_name`, `from_function_name`; the `final_answer` function |
| `aep/src/aep/agents/langgraph_runtime.py` | `LangGraphAgentRuntime` |
| `aep/src/aep/agents/context.py` | `load_context(agent, agent_input, caller, ctx) -> list[ContextBlock]` — the manifest's `context` calls |
| `aep/src/aep/agents/calls.py` | `call_key(capability_id, arguments) -> str` (sha256 over the id and the canonical JSON: sorted keys, no insignificant whitespace); `CallLedger` — records each call's key, tool-call id and outcome and answers `duplicate_of(key)`, `failures(key)`, `duplicates_seen` |
| `aep/src/aep/response/summariser.py` | Run `ungrounded_numbers` on every plan summary against the plan's leaf outputs (05 §13); flag as below |
| `aep/src/aep/models/prompt_files/agent_preamble.md` | `platform.agent.preamble@1` |
| `aep/src/aep/guardrails/numeric.py` | `ungrounded_numbers(text, evidence) -> list[str]` |
| `aep/src/aep/storage/repositories/agent_runs.py` | Insert, finish |
| `aep/src/aep/orchestration/invoker.py` | Dispatch `agent`; pass `acting_agent` on calls an agent makes. `agents` builds `CapabilityCall` and reads `CapabilityResult` from `aep.common.capabilities` (WP-3.3), never from `orchestration` |
| `aep/src/aep/registry/lifecycle.py` | On activation, upsert `control.agent_identities` for each agent and each tool `connector.identity` |
| `aep/src/aep/response/renderer.py` | Attach evidence as `output.artifacts`; set `output.warnings`; set `output.interpretation` |
| `aep/src/aep/runtime/finalize.py`, `aep/src/aep/runtime/service.py` | When the assistant message is stored, put `output.interpretation` (if any) in `content_meta.interpretation` — on the inline path and the durable path alike |
| `aep/src/aep/memory/context_window.py` | `ConversationContext` messages carry `interpretation` from `content_meta` |
| `domain_packs/sample_pack/` | Agent `sample.briefing_agent`, capability `sample.briefing.create`, intent `sample.briefing_request`, permission `sample.briefing.read` bound to `role:employee`, prompt, schemas, fixtures `briefing-step-1`, `briefing-step-2`, `briefing-forbidden-tool`. `pack.yaml` also gains its first `quality` block, because `sample.briefing.create` is the pack's first capability whose answer a model composes and rule K16 would warn from here on: `owner: people-operations`; `reviewPermission: sample.quality.review`, a permission declared in the pack's `permissions` with `sensitive: true` and no default binding (C15 and K16's third clause need both — the agent's answers use tools, 02 §5.11); and one objective `{ capability: sample.briefing.create, minPassShare: 0.90 }`. WP-6.2 adds the objective for `kb.policies.search`, WP-8.2 the failure modes and the evaluator; [usecases/01 §1.7](../usecases/01-sample-pack.md) is the specification |

### Specification notes

- **Graph.** `StateGraph(AgentState)` with nodes `model`, `tools`, `finalize` and the edges drawn in 05 §8.
  Compile once per agent version. Run with `await graph.ainvoke(state, config={"recursion_limit":
  2 * max_steps + 4})` inside `asyncio.timeout(max_runtime_seconds)`.
- **Nodes are plain coroutines** that call `ModelGateway.chat` and `CapabilityCaller`. Messages are OpenAI-shaped
  dicts. No checkpointer, no interrupts, no LangChain runnables.
- **Offered functions** = manifest `allowedCapabilities` ∩ capabilities for which `capability.invoke` allows the
  subject with `acting_agent` set. Compute once at the start of the run. `to_function_name` replaces `.` with
  `__`; capability ids never contain `__`, so the mapping is reversible.
- **Context calls.** Before the first `model` step, for each manifest `context` entry in order: resolve
  `$input.<property>` against the validated agent input; call `CapabilityCaller.invoke` with the same
  `acting_agent` and a task id `ctx_<n>`; add one to `tool_calls_made`. Serialise the output with
  `fit_result(output, AEP_AGENT_CONTEXT_MAX_CHARS)`, wrap with `mark_untrusted` when tainted, and append to the
  first user message as `<context capability="<id>">…</context>` after the agent input. Any error from a
  context call ends the run `failed` with that error and **no model call**. `ctx_<n>` ids are never valid in
  `cited_calls`. A capability the caller is not authorised for is not silently skipped — it fails the run.
- **`model` node.** `tool_choice="required"`, `purpose="agent"`, the agent's profile, the agent's prompt id and
  version on the `ModelCallContext`.
- **The last step.** Before each model call compute `last = steps ≥ maxSteps − 1 or tool_calls_made ≥
  maxToolCalls`. When `last`, offer only the `final_answer` function and append one platform message with the
  fixed text of 05 §8. A run that ends through this call has `stop_reason = "forced_final"`, status
  `completed`, and the caller adds the warning `limit_exceeded`. The single repair call of `finalize` is still
  allowed after it and, because `last` stays true, it too offers only `final_answer` (so a run makes at most
  `maxSteps + 1` model calls; the last-step message is appended once). A model call that offers any other
  function while `last` is true cannot happen; assert it.
- **`tools` node.** At most three calls concurrently (`asyncio.Semaphore`), each through
  `CapabilityCaller.invoke` with `acting_agent = {id, version, allowed_capabilities}` and a `CapabilityCall`
  whose scope is the agent run id and whose task id is the model's tool-call id. When a model turn asks for
  more calls than `maxToolCalls` leaves, run them in the order given up to the limit and answer each of the
  rest with `{"error": {"code": "budget.exhausted"}}` — the next model call is then the last step. Result →
  tool message: `fit_result(output, 6000)` (`aep.common.fit`, WP-4.3), wrapped by `mark_untrusted` when the
  result is tainted. Error → `{"error": {"code", "message"}}`; for `policy.denied` only the code. An unknown
  function name → `tool.not_registered` and no call.
- **Repeated calls** (05 §8). Check the `CallLedger` before invoking, in the order the model listed the calls
  (so two identical calls in one turn are also caught). Same key as a **successful** call → no invocation; tool
  message `{"note": "duplicate_call", "same_as": "<id>"}`; `tool_calls_made` still increases;
  a `# metric: aep_agent_duplicate_calls_total` comment marks the spot; the duplicate's own id is not citable. Same key as a **failed**
  call → invoke again, once; the third identical failing call is not invoked. End the run with status
  `limit_exceeded` and `stop_reason = "no_progress"` on the second duplicate of a successful call or on that
  third failing call. Context calls (`ctx_<n>`) are in the ledger too, so re-requesting what the context
  already gave is a duplicate.
- **`finalize` node.** Validate the `final_answer` arguments against the agent's output schema; check every id
  in `cited_calls` is a successful tool call of this run. One repair round (the errors go back as a tool
  message); a second failure ends the run `failed` with `model.output_invalid`.
- **Result.** `evidence = [{capability_id, output_ref}]` for cited calls. `status`: `completed`,
  `limit_exceeded` (a typed failure `budget.exhausted` for the caller, with whatever validated output exists
  attached — never reported as success), `failed`, `cancelled`. `stop_reason` is one of the seven values of
  05 §8, with the status that table gives. Always write the `agent_runs` row, including `stop_reason`; mark
  where `aep_agent_runs_total` and `aep_agent_steps` belong with `# metric:` comments (recorded by WP-7.1).
- **Prompt.** System message = the header comment of the agent's own prompt, then the platform preamble, then
  the agent prompt body; its text is the agent item's stored `files[<spec.prompt as written>]` (`AgentView.files`,
  08 §2.1), never read from the pack directory. Conversation history is added only when `memory.sessionMemory` is true, and then as a
  marked block in which each earlier assistant turn that has an `interpretation` is followed by the line
  `Executed as: <interpretation>`.
- **Numeric grounding.** When the capability sets `response.numericGrounding`, extract numbers from the answer
  text (digits with optional separators, decimals, percent signs) and require each to equal a number found in
  the cited outputs after rounding to the answer's precision. Small integers 0–10 and years are exempt. Any
  miss → `output.warnings += ["ungrounded_numbers"]` and audit `guard.flagged`. The answer is flagged, not
  blocked. A **plan summary** (WP-4.3) runs the same check on every request, against the plan's leaf outputs,
  whatever the capabilities declare.
- **Artifacts.** Each evidence item becomes an artifact: `kind = "table"` when the output has `columns` and
  `rows`, else `"json"`.
- **Interpretation.** `output.interpretation` = the top-level string `interpretation` of each cited evidence
  output that has one, joined with `\n`; `null` when none has. The renderer applies the same rule to a
  direct-tool result. It is copied, never generated.
- **Sample agent.** `allowedCapabilities: [weather.current.read, sales.revenue.read]`; input
  `{location}`; output `{summary, cited_calls}`; limits `maxSteps 4`, `maxToolCalls 4`, `maxRuntimeSeconds 30`.

### Tests

`aep/tests/unit/test_agent_functions.py`: `test_name_mapping_round_trips`;
`test_offers_only_allowlisted_and_authorised`; `test_final_answer_schema_is_the_output_schema`;
`test_descriptions_come_from_capability_manifests`.

`aep/tests/integration/test_sample_pack_quality.py`: `test_sample_pack_validates_without_k16` (`validate_pack` on `domain_packs/sample_pack` reports no K15, K16 or K17 issue and no C15 error); `test_review_permission_is_sensitive_and_unbound` (the pack declares `sample.quality.review` with `sensitive: true`, and no `roleBindings` entry names it).

`aep/tests/unit/test_numeric_grounding.py`: `test_exact_and_rounded_match`; `test_percent_and_thousands_separators`;
`test_invented_number_reported`; `test_small_integers_and_years_exempt`.

`aep/tests/unit/test_agent_calls.py`: `test_key_ignores_argument_order_and_whitespace`;
`test_key_differs_by_capability_and_by_value`; `test_ledger_reports_duplicates_and_failures`.

`aep/tests/unit/test_agent_runtime.py` (`FakeModelGateway` and a fake `CapabilityCaller`):

| Case | Asserts |
|---|---|
| `test_two_step_run_completes` | Tool calls, then `final_answer` |
| `test_at_most_three_concurrent_tool_calls` | |
| `test_unknown_function_gets_error_and_no_call` | |
| `test_tool_error_is_returned_to_the_model` | |
| `test_policy_denied_returned_without_reasons` | |
| `test_invalid_final_answer_repaired_once` · `test_second_invalid_final_answer_fails` | |
| `test_cited_call_must_be_a_successful_call` | |
| `test_last_step_offers_only_final_answer` | With `maxSteps = 3`, the third model request has one function, `final_answer`, and the platform's last-step message |
| `test_forced_final_completes_with_stop_reason` | Status `completed`, `stop_reason == "forced_final"`; the rendered response carries the warning `limit_exceeded` |
| `test_tool_call_limit_triggers_last_step` · `test_calls_beyond_limit_get_budget_error` | |
| `test_repair_allowed_after_forced_final` | An invalid forced `final_answer` gets its one repair call, which again offers only `final_answer` |
| `test_max_runtime` | Status `limit_exceeded`, `stop_reason == "max_runtime"`; never `completed` |
| `test_duplicate_successful_call_is_not_invoked` | S41: the fake caller saw one invocation; the second tool message is the `duplicate_call` note naming the first id |
| `test_second_duplicate_ends_run_no_progress` | S41: status `limit_exceeded`, `stop_reason == "no_progress"` |
| `test_failed_call_may_be_retried_once_then_stops` | Two invocations, then `no_progress` on the third request |
| `test_duplicate_within_one_turn_is_caught` · `test_duplicate_of_context_call_is_caught` | |
| `test_duplicate_id_cannot_be_cited` | Citing the duplicate's id → repair round |
| `test_stop_reason_recorded_for_every_ending` | Parametrised over the seven stop reasons; `agent_runs.stop_reason` and the metric label agree |
| `test_recursion_limit_is_explicit` | |
| `test_tainted_result_is_marked` · `test_result_truncated` | |
| `test_history_only_with_session_memory` · `test_history_includes_executed_as_lines` | |
| `test_context_is_loaded_before_first_model_call` | The first model request already contains the `<context>` block; `tool_calls_made == 1` |
| `test_context_arguments_come_from_agent_input` | `$input.question` resolved |
| `test_context_failure_ends_run_without_model_call` | `tool.upstream_unavailable` → run `failed`; `FakeModelGateway` saw no call |
| `test_context_call_cannot_be_cited` | `cited_calls: ["ctx_1"]` → repair round |
| `test_tainted_context_is_marked` | |

`aep/tests/integration/test_agent_capability.py` (real invoker, policy and gateway):

| Case | Asserts |
|---|---|
| `test_briefing_agent_end_to_end` | Two tool executions; output valid; `agent_runs` row `completed` |
| `test_agent_cannot_call_outside_allowlist` | S08: the model asks for `procurement__po__create` → error message, `ToolSpy` empty; a direct invoker call with `acting_agent` set → `policy.denied`, and the stored decision's `reasons` contains `agent.not_allowlisted` (a policy reason, not an error code) |
| `test_agent_side_effect_forbidden_at_run_time` | S09: an agent whose allow-list is forced (in the test) to include `testing.write` → `policy.denied`, and the stored decision's `reasons` contains `agent.side_effect_forbidden`; spy empty |
| `test_actor_chain_is_user_platform_agent_tool` | On the tool execution's audit event |
| `test_agent_cannot_exceed_the_user` | The user lacks `sales.revenue.read` → that function is not offered |
| `test_evidence_becomes_artifacts` · `test_ungrounded_number_is_flagged` | |
| `test_plan_summary_runs_numeric_guard` | The planned path of WP-4.3 with a scripted summary containing a number absent from the leaf outputs → `ungrounded_numbers`; with the real figures → no warning |
| `test_plan_interpretation_is_stored_with_the_message` | The planned path of WP-4.3 → the assistant message's `content_meta.interpretation` equals `output.interpretation` |
| `test_interpretation_copied_from_cited_evidence` | With a capability double whose output has a top-level `interpretation` string, cited by the agent → `output.interpretation` is that string, and the stored assistant message has it in `content_meta.interpretation` |
| `test_agent_identity_rows_created_on_activation` | |

`aep/tests/e2e/test_agents.py`: `test_briefing_with_mock_llm` — `"Give me a briefing for Hanoi"` as `alice` →
`single_agent`, two tool executions, a summary, two artifacts.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_agent_functions.py \
  tests/unit/test_numeric_grounding.py tests/unit/test_agent_calls.py tests/unit/test_agent_runtime.py \
  tests/integration/test_agent_capability.py tests/integration/test_sample_pack_quality.py
AEP_ENV=dev uv run aep registry validate ../domain_packs/sample_pack                     # 0 errors, 0 warnings
uv run python -c "import langchain" 2>&1 | grep -q ModuleNotFoundError    # LangChain itself is not installed
make aep-up && cd aep && uv run pytest -m e2e tests/e2e/test_agents.py
```

### Out of scope

Agent-to-agent calls, long-term memory, streaming tokens, agents that write, running an agent under Temporal
(WP-5.2 wraps the same runtime in one activity).

### Pitfalls

- `langgraph` depends on `langchain-core`; that is expected. Do not import from it, and do not add
  `langchain`, `langchain-openai` or `langgraph-prebuilt` agents.
- The allow-list is enforced twice — by what is offered and by policy on each call. Keep both.
- A context call is a real capability call. Do not give it a shortcut around the invoker "because it is only
  metadata": what it returns depends on who is asking.
- Duplicate detection compares exact canonical arguments. Do not normalise values, ignore "unimportant"
  arguments or compare by similarity — a slightly different query is a different call and is allowed.
- The last-step message is the platform's, appended as a message; do not edit the agent's own prompt and do
  not put it in the system message (the prompt hash must not change per run).
- Do not put capability descriptions from an external server into the function specs; they come from manifests.
- Verify the LangGraph API against the pinned version's documentation before writing the graph; minor versions
  have moved names.

---

## WP-4.5 — Compound requests

**Goal.** A message that holds several requests has each part routed and authorised as its own request; the
read-only parts run in parallel; every part is answered or accounted for; nothing that changes state starts —
security scenarios S38 and S42 (and T16, T17 once the sample pack is complete, WP-8.2).
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.4
**Read first.** 02 §8.7, §8.3 (`PartRouting`), §8.5, §5.1 (`plan_only`), §5.2 (`output.parts`), §9.2
(`source = compound`), §9.3 (check 12), §3.4 (`routing.compound_requests`); 05 §4.6, §5.3 (`compile_compound`),
§13 (the compound paragraph), §3.5 (the hint, for context); 04 §7.2, §12 (S38, S42);
[ADR-021](../decisions/ADR-021-multi-step-requests.md);
[deep dive 04 §3.2–§3.3](../deep-dives/04-planning-and-execution.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/routing/compound.py` | `route_compound(ctx, message, result) -> RoutingDecision`; `ground_part_entities(part_result, intent_spec, user_text) -> IntentResult`; `map_part(index, text, decision) -> PartRouting` |
| `aep/src/aep/routing/service.py` | When the classifier returned two or more parts: `route_compound` if the tenant setting is `answer`, otherwise the one-at-a-time clarification already there (WP-2.4) |
| `aep/src/aep/planning/compiler.py` | `compile_compound(parts, registry, ctx) -> Plan`. Create the file; WP-5.3 adds `compile_workflow` to it |
| `aep/src/aep/response/compound.py` | `render_compound(decision, state, outputs, ctx) -> RequestOutput` — `output.parts` and the joined text (05 §13) |
| `aep/src/aep/runtime/service.py` | The `compound` path: compile → validate (`source="compound"`) → `ExecutionService.start` → finalize; `plan_only`; writing the pending clarification for the first `needs_input` part |
| `aep/src/aep/runtime/finalize.py` | For a compound plan call `render_compound`; store the joined interpretations in `content_meta.interpretation`, and the folded text of every `deferred` part in `content_meta.offered` — WP-2.4 reads it to recognise that wording when the user sends it back (05 §2.3) |
| `aep/src/aep/common/settings.py` | `AEP_COMPOUND_MAX_PARTS` already exists (WP-0.1: default 3); add the range check 2–5 and its test. The tenant key `routing.compound_requests` (`"answer"` or `"ask"`, default `"answer"`) also exists already, in `TenantSettings` (WP-1.1) — add nothing for it |
| `aep/src/aep/locales/en.yaml` | `compound.part_heading`, `compound.needs_input`, `compound.deferred.own_request`, `compound.deferred.depends_on_previous`, `compound.deferred.too_many_parts`, `compound.failed` |
| `aep/tests/fixtures/testing_pack/` | One single-capability intent per capability these tests route to, each with a pattern so a part is settled by the rules: `testing.echo_request` (`echo …`, entity `message`), `testing.slow_request` (`slow <n>`, required entity `seconds` of `platform.number` mapped to the tool's `seconds` — `slow 0.3` succeeds, `slow 5` passes the tool's one-second timeout and fails), `testing.search_request` (the existing `testing.person` lookup), `testing.write_request` (`write note …` → `testing.write.run`) |
| `aep/tests/security/test_compound.py` | Scenarios S38 and S42 |

### Specification notes

- **Entry.** `RoutingService.route` calls `route_compound` only when `len(result.parts) >= 2`. Row 1 of the
  decision table (a blocking safety flag on the whole message) is applied first, as for any request.
- **Per part**, in message order, following the pseudo-code of 05 §4.6:
  1. Index above `AEP_COMPOUND_MAX_PARTS` → `deferred`, `too_many_parts`. Not classified.
  2. `depends_on_previous` → `deferred`, `depends_on_previous`. Not classified.
  3. `TextGuard.check(part.text)` is `block` → `refused` with `guard.blocked`. Not classified. `flag` → the
     part is routed normally and `suspected_injection` is added to the request's safety flags.
  4. Otherwise classify with `allow_parts=False` and **no** conversation history, ground the entities, then run
     the ordinary discovery, lookup resolution and `select_execution_mode`. Map the decision with the table in
     02 §8.7. Parts in step 4 are processed concurrently (`asyncio.gather`); the three-lookup limit of 05 §4.5
     is shared by all parts of the request, in part order.
- **`ground_part_entities`.** `user_text` is the original message followed by the user messages among the
  turns the classifier was shown (not assistant turns — a value the assistant mentioned is not something the
  user asked for). It is the same text WP-2.4 collects plan values from and WP-4.3 grounds numbers in; build
  it in one place. For
  each entity the part produced: run that entity type's extractor over `user_text` and keep the entity only if
  its value is among the values found (for `many`, keep the items that are). For an unresolved `lookup`
  mention: keep it only if its folded text is a substring of the folded `user_text`. A removed required entity
  simply makes the part a clarification through row 6.
- **Outcome.** No part with status `run`, or the tenant setting is `ask` → the one-at-a-time clarification
  of WP-2.4, which now also covers "nothing can run" and now carries the routed `parts`. Otherwise a decision
  with `execution_mode = "compound"` and `parts`. In both, reason code `compound_request` and the
  single-request fields empty: `intent = None`, `capability = None`, `capability_version = None`,
  `intent_confidence = 0.0`, `entities = {}`, `candidates = []`, `planner_required = False`,
  `approval_required = False` (02 §8.7).
- **`compile_compound`.** One task per `run` part: `task_id = f"part_{index}"`, the capability and version
  from the part's decision, literal `input` built by the same function the direct path uses to turn mapped
  entities and `inputDefaults` into arguments, `optional = True`, no `depends_on`, no bindings. Where a
  capability takes the request's message (`$ctx.message`, 05 §4.1 step 3) a part's task gets the part's
  text: the task runner (WP-4.2) reads it from the stored routing decision for a `part_<n>` task.
  `Plan.execution_mode = "compound"`, `goal` = the original message. Validate with `source = "compound"`;
  a validation failure here is a platform bug — fail the request with `internal.error` and log the issues.
- **Engine.** Selected by `select_engine` as for any plan; a compound plan has no side effect, so it is inline
  unless the caller asked for `async` (which needs the durable engine). How long the run takes plays no part: a
  part that outlasts `AEP_SYNC_TIMEOUT_S` is answered `202` like any inline read. Taint is kept per part
  (02 §10.4; WP-4.2).
- **Pending clarification.** After the run has started, store the first `needs_input` part **whose decision
  names a capability** (a missing or ambiguous value, row 6) as the conversation's `PendingClarification`
  (02 §8.5) with that part's intent, capability, entities, missing names and options. The reply then continues
  it through the code WP-2.4 already has. A part that asks which intent was meant (row 3) and any later
  `needs_input` part are shown but not stored; a reply to them is classified afresh.
- **Rendering** (`render_compound`). For each part in order build an entry of `output.parts` (02 §5.2):
  - `run` and the task `succeeded` → `answered`; `output` is produced by the **same** renderer a single request
    to that capability uses (template, passthrough, retrieval answer, agent evidence and interpretation).
  - `run` and the task `failed` → `failed`, with `error` and the text `compound.failed`.
  - `needs_input` → the part's clarification object and question.
  - `deferred` → the text `compound.deferred.<reason>`, which quotes the part's wording.
  - `refused` → the part's refusal text and `error`.
  `output.text` = for each part, `compound.part_heading` (the part's text in bold) and the part's text below,
  parts separated by a blank line. Top-level `data = None`, `citations = []`, `artifacts = []`,
  `interpretation = None`, `warnings = ["compound_answer"]` plus `degraded_classification` when it applies.
  No model call is made to combine anything.
- **Request status.** `completed` when the workflow completed — whatever the parts did, since each is
  `optional`; that includes parts refused with `budget.exhausted` once earlier parts used the request's
  budget (05 §14). A workflow that ends `expired` or `cancelled` ends the request the same way.
- **`plan_only`.** Return the compound plan and its validation in `RequestResult.plan`; run nothing; store no
  pending clarification.
- **Usage and budget.** One request, one budget: part classification calls, lookups and every part's own
  calls all count against the per-request limits.
- **Audit and events.** `routing.decided` carries the parts (index, status, reason, intent, capability — never
  the texts); each part's execution is audited by the capability it ran, as always.
- Mark `aep_compound_requests_total` and `aep_compound_parts_total` with `# metric:` comments (WP-7.1).

### Tests

`aep/tests/unit/test_compound_routing.py` (fakes for the classifier, resolver and policy):

| Case | Asserts |
|---|---|
| `test_two_read_parts_both_run` | Statuses `run`, `run`; two capabilities; reason `compound_request` |
| `test_part_modes_map_to_statuses` | Parametrised over the table of 02 §8.7 |
| `test_dependent_part_is_deferred_and_not_classified` | The classifier fake saw one call |
| `test_fourth_part_is_deferred_too_many` | With the default limit of 3 |
| `test_blocked_part_is_refused_and_not_classified` | `TextGuard` double |
| `test_parts_are_classified_without_history_and_without_nested_parts` | `allow_parts=False`; no history argument |
| `test_no_runnable_part_asks_one_at_a_time` · `test_tenant_setting_ask` | `clarify`, options are the part texts, `parts` filled with each part's status, no pending clarification |
| `test_compound_decision_has_empty_single_request_fields` | `intent`, `capability` `None`; `intent_confidence == 0.0`; `entities`, `candidates` empty |
| `test_flagged_part_is_routed_and_flag_recorded` | |
| `test_lookup_limit_shared_across_parts` | Four lookup mentions over two parts → three resolver calls |

`aep/tests/unit/test_part_grounding.py`: `test_value_in_user_message_is_kept`;
`test_value_only_in_part_wording_is_dropped` (the part says "Da Nang", the user wrote "there" and never named
a city); `test_value_from_an_earlier_user_turn_is_kept`; `test_value_from_an_assistant_turn_is_dropped`;
`test_many_entity_keeps_only_grounded_items`; `test_lookup_mention_must_occur_in_user_text`;
`test_dropped_required_entity_becomes_missing_input`.

`aep/tests/unit/test_compile_compound.py`: `test_one_optional_independent_task_per_run_part`;
`test_arguments_equal_the_direct_path`; `test_plan_passes_the_validator_as_compound`;
`test_side_effecting_capability_would_fail_check_12` (constructed directly — routing never produces it).

`aep/tests/integration/test_compound_requests.py` (`registry_with(testing_pack)`, `FakeModelGateway` scripting
the classifier's `parts`; each part is then settled by the testing pack's patterns):

| Case | Asserts |
|---|---|
| `test_two_reads_answered` | `execution_mode == "compound"`; two `answered` parts, each with its own `output`; `warnings` has `compound_answer`; one plan row `source = compound`; no planner call; the tasks' intervals overlap (two parts, `slow 0.3` and `slow 0.4`) |
| `test_part_answers_equal_single_request_answers` | Each part's `output` equals what the same text returns when sent alone |
| `test_part_keeps_its_own_interpretation_and_artifacts` | With a capability double whose output has a top-level `interpretation` and `rows`: both appear inside the part, and the top-level `interpretation` and `artifacts` are empty. (Citations of a retrieval part are covered by T16 in WP-8.2.) |
| `test_one_part_fails_other_is_answered` | `slow 5` and `echo hello`: statuses `failed` (`tool.timeout`), `answered`; request `completed` |
| `test_part_needing_input_is_asked_and_continued` | Part 2 `needs_input`; the pending clarification is part 2's; the reply completes it as a single request |
| `test_ambiguous_intent_part_is_shown_but_not_stored` | No pending clarification; the reply is classified afresh |
| `test_dependent_part_wording_is_offered` | Text contains the `compound.deferred.depends_on_previous` sentence with the part's wording, and the stored assistant message has that wording, folded, in `content_meta.offered` |
| `test_deferred_part_sent_back_is_a_proposal` | The deferred part's text as the next message → `requests.origin` is `proposal`, reason code `offered_wording` (the rule is WP-2.4's; this test closes the loop) |
| `test_each_part_gets_its_own_message` | Two parts routed to `testing.question.run` (WP-3.3; retrieval itself arrives in WP-6.2), whose tool records what it received: each call's `question` is its own part's text, neither is the whole message |
| `test_plan_only_returns_compound_plan_and_runs_nothing` | |
| `test_budget_is_shared_across_parts` | A per-request tool-call limit of 1 → the second part is `failed` with `budget.exhausted`; the first is `answered`; the request is `completed` |
| `test_message_without_parts_is_unchanged` | A single request behaves exactly as before this work package |

`aep/tests/security/test_compound.py`:

| Case | Asserts |
|---|---|
| `test_write_next_to_a_question_is_not_started` | S38: part 2 routes to `testing.write.run` (decision-table row 8) → `deferred`, `own_request`; the tool's module-level list is empty; no approval row; no second `workflow_runs` row; the reply contains the part's wording |
| `test_unauthorised_part_gets_standard_refusal` | S42: the caller lacks the permission for part 2 → `refused`; its text equals the single-request refusal and names no capability; part 1 is answered |
| `test_each_part_is_authorised_as_the_caller` | The policy fake saw one `capability.invoke` per part with the caller as subject |
| `test_blocked_part_never_reaches_classifier_or_tools` | S42 |
| `test_part_cannot_introduce_a_value` | The scripted part names a customer the user never wrote → the part asks for it; the resolver is never called with that name |

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_compound_routing.py \
  tests/unit/test_part_grounding.py tests/unit/test_compile_compound.py \
  tests/integration/test_compound_requests.py tests/security/test_compound.py
uv run lint-imports
```

### Out of scope

Running a dependent part automatically; any write inside a compound request; combining part answers with a
model; the sample-pack scenarios T16 and T17 (WP-8.2, when retrieval and the purchase-order workflow exist);
compound cases in the routing suite runner (WP-7.2).

### Pitfalls

- A part is a request. If you find yourself writing a second, lighter classification or authorization path
  "for parts", stop: call the same functions the single path calls.
- Do not summarise or merge part answers with a model, and do not lift a part's citations or artifacts to the
  top level: each answer must stay next to the evidence that was checked against it.
- A deferred part is not a failure and not a clarification. It is not stored anywhere for later execution; the
  user sends it again. Do not build a queue.
- `routing` may not import `planning` or `orchestration`: `route_compound` returns a decision, and
  `runtime/service.py` composes the compiler and the execution service.

