# M4 — Planning, Orchestration and Agents

**Outcome.** A request that needs several capabilities gets a typed plan — written by a model for a declared
plan intent, or built by the platform for a message that holds several requests — the plan is validated
before anything runs, and a deterministic orchestrator executes it in dependency order with bounded concurrency.
An agent is a bounded, read-only tool loop that goes through the same choke point as everything else. What a
model sequences only reads ([ADR-021](../decisions/ADR-021-multi-step-requests.md);
[deep dive 04](../deep-dives/04-planning-and-execution.md) is the background for the whole milestone). The milestone
ends by moving the platform's local runtime into a compose project of its own, so that nothing the platform
runs or tests belongs to the demonstration application that shares the repository
([ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md), WP-4.6).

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
- The platform starts, migrates, seeds, tests and is verified from `deploy/compose/aep.yml` alone, on a machine
  where the demonstration application's stack is not running, and the two stacks run side by side —
  `test_compose_is_standalone`, and the acceptance of WP-4.6.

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
- **Check 5** calls `PolicyService.authorize("capability.invoke", …)` for each task, with `execution_mode`
  set from the plan and `arguments_summary` built by `policy_arguments_summary` from what the plan already
  fixes — the literal `input`, and literal `inputDefaults` for names neither written nor bound; a bound
  argument is absent. Identical questions (capability, version, confirmation state, summary) are asked once.
  A compensation's capability is asked with `compensation=True`; its denial is this check's issue, its
  obligations are not listed. The check is evaluated last and only for a plan the other fourteen accept
  (02 §9.3): an invalid plan writes no decision. A decision with an approval obligation adds the task to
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
  (`details.reason = "side_effect_in_model_plan"`); for `planner` only, so is a tier above R1
  (`details.reason = "tier_above_r1"`). A compound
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
- **Check 13** scans every string in `input`, recursively, keys included, and looks up the schema node for
  each to honour `format: uri`. The patterns are statement-shaped (05 §5.2): a sentence that uses a SQL verb
  or a shell symbol is not a finding. `tests/unit/test_plan_content_corpus.py` holds the two corpora a
  pattern is changed against — ordinary sentences, every pack's example sentences among them, that must scan
  clean, and attacks that must be found.
- **Check 9** also refuses an input binding that joins two declared types that cannot meet
  (`reason = "type_mismatch"`); nothing is reported where either side is uncertain.
- **Check 1** refuses a plan of more than 200 tasks or more than 1 MiB (`reason = "too_large"`).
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
`test_number_tokens_ignore_digits_inside_words` (`Q2`, `v1.2`, `5th`, `1.5x` contribute nothing; a hyphen
is a boundary, so `SKU-1042` gives 1042); the number-token cases of 05 §5.2 (end of a sentence, grouped
thousands, a list with commas, a negative, a range, a date, a version);
`test_nested_argument_leaves_are_each_checked`; `test_function_is_pure`.

`aep/tests/unit/test_plan_validator.py` (a registry from `testing_pack` and `routing_pack`, with `pack_builder`
for the cases that need an unusual manifest; `StaticPolicyDecisionPoint`):

| Case | Issue expected |
|---|---|
| `test_valid_three_task_plan` | none; versions resolved; `estimated` correct |
| `test_duplicate_task_ids` · `test_bad_task_id` · `test_reserved_undo_prefix` | `plan.schema_invalid` — the last for a task id `undo_x` in a plan of any source |
| `test_unknown_capability` | `plan.unknown_capability` (T08) |
| `test_planner_capability_not_offered` | A registered, authorised capability outside `grounding.offered` → `plan.unknown_capability`, `details.reason == "not_offered"` (S39); the same plan with `source = workflow_manifest` is accepted |
| `test_planner_plan_with_side_effecting_task` · `test_compound_plan_with_side_effecting_task` | `plan.forbidden_content`, `side_effect_in_model_plan` (S39) |
| `test_planner_plan_with_r2_read` | `plan.forbidden_content`, `tier_above_r1` (S39) |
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
  tests/unit/test_plan_grounding.py tests/unit/test_plan_content_corpus.py tests/unit/test_plan_validator_hostile.py \
  tests/unit/test_plan_review_findings.py tests/unit/test_pack_reading_hostile.py
PYTHONPATH=../domain_packs uv run lint-imports      # as `make aep-lint` runs it: the sample pack is a root package
```

### Out of scope

Calling a model, storing plans, executing anything, compiling workflow manifests (WP-5.3).

### As built

Decisions a later work package must know (02 §9.3 "How the checks read the plan" is the contract; this is
what to call and what not to assume):

- **Calling it.** `PlanValidator(registry, policy, hosts)`; `await validate(plan, ctx, *, source,
  grounding=None)` takes a `Plan`, a `PlanDraft` or the data a model returned, and always answers with a
  report — the only things it raises are `ValueError`/`TypeError` for a planner plan without a `PlanGrounding`
  and `policy.unavailable`. `normalise(plan, report)` takes a `Plan` (with its id) and the report `validate`
  gave *that* plan (`report.plan_hash`), and is the only plan that is stored as `validated` and run.
  Nothing builds a `PlanValidator` in the container yet: WP-4.2/4.3 do.
- **The order of work is not the order of the table.** Checks 1–4 and 6–15 run first; check 5 (policy) runs
  last and only when they raised nothing, so an invalid plan writes no decision and has empty
  `approvals_required`/`confirmations_required`. A valid plan writes at most one decision per task and one
  per compensation.
- **What the report predicts and what it does not.** An approval that depends on a literal argument is
  predicted; one that depends on a bound argument, on a `$ctx` default or on taint is decided by the invoker
  when the task gets there. An engine must be able to meet an obligation the report did not list.
- **Ceilings.** 200 tasks, 1 MiB of canonical JSON, a goal of 2,000 characters, 10 completion criteria of
  500. A report's issue list is not capped; whoever feeds issues back to a model (WP-4.3) takes the first few.
- **Issues carry no value of the plan** — names, ids, paths and codes, with `details.reason` — so they may be
  logged, stored and shown to a model as they are.
- **Shared pieces to reuse, not rebuild:** `aep.common.plan` (every plan type, `MODE_OF_SOURCE`),
  `aep.common.paths` (`parse_path`, `extract` — the one path reader, also for conditions and bindings at run
  time), `aep.planning.graph` (`levels`, `topological_order`, `Ancestry`), `aep.planning.grounding`
  (`free_text_inputs` — the one answer for the prompt builder too; `number_tokens`), `aep.planning.content_rules.scan`
  (the proposal check of 02 §13 uses the same scan), `aep.common.schemas.resolve_local_refs` and
  `validate_with_unknowns`.
- **Views grew:** `CapabilityView.max_input_classification`, `.declared_free_text_inputs`,
  `.reconcile_capability`; `RegistrySnapshot.has_capability`, `.only_stopped_capability`. The
  `PlanExampleChecker` port takes `existing=`; `build_registry`/`Installer` take `plan_checker=`, and a guard
  test fails if a composition root forgets it.
- **Found on the way, outside the validator:** every pack YAML file is read by
  `aep.sdk.pack_yaml.load_pack_yaml`, which refuses anchors, aliases and merge keys (rule V1); every pack rule
  runs under a guard (a rule that raises is an error of that rule); rule SF33 bounds `policyArguments`; a
  schema node holds at most 64 `patternProperties` (rule V4). Test helpers write pack YAML with
  `tests/support/packs.dump_pack_yaml`, because PyYAML's default dumper emits anchors for repeated objects.
- **Check 13 is a tripwire with a measured corpus** (`tests/unit/test_plan_content_corpus.py`: clean
  sentences, the packs' own sentences, attacks, and a list of ordinary-looking text that is knowingly
  refused). Change a pattern only against all four lists.
- **Independent review:** one round by an agent that had not seen the work; on checks 1–12 and 14 it found
  no plan that should be refused and was valid. What it did find is fixed and pinned in
  `tests/unit/test_plan_review_findings.py` and `test_pack_reading_hostile.py`.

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

### As built

Decisions a later work package must know (02 §10 is the contract; this is what to call and what not to
assume):

- **Nothing in the API starts a plan yet.** `ExecutionService.start(plan, report, ctx, *, source,
  requested_mode="auto", deadline_seconds=None, source_ref=None)` is reached only by tests until WP-4.3 calls
  it from the planned path. It wants the plan `PlanValidator.normalise` returned and the report `validate`
  gave (a `ValueError` otherwise) and a request that is `running`; it returns a `WorkflowHandle` whose
  `wait(seconds)` is true once an inline run has ended *and its request has been finished*.
- **One way a request ends.** `aep.runtime.finalize.RequestFinisher.finish(conn, Ending)` writes step 10
  (row, assistant message, `request.completed` audit event, `output.delta` and `request.completed` /
  `request.failed` on the outbox) and only for a request still `received`, `running` or `waiting_approval`
  (row-locked). `RequestService._finish`, `RequestFinalizer.finalize(workflow_id, tenant_id)`
  (`finalize_request`) and the janitor all use it. A planned path that lets `finalize_request` end the
  request and then reaches `_finish` again changes nothing the second time.
- **The engine port grew keywords** (02 §10.6 writes `start(plan, ctx)`): `start(plan, ctx, *, run: RunSpec)`,
  `cancel(workflow_id, reason, *, tenant_id)`, `signal_approval(workflow_id, task_id, decision, *,
  tenant_id)`, `describe(workflow_id, *, tenant_id)`. `RunSpec` carries what `ExecutionService` decided: ids,
  source, budget, deadline, `task_meta`, the request's stored `initial_taint`, and the texts `$ctx.message`
  resolves from (`message`, `part_messages` from the stored compound decision). `TemporalEngine` (WP-5.2)
  implements the same protocol.
- **Retry lives in `aep.common.retry`** (`RetryPolicy`, `NAMED_POLICIES`, `should_retry`, `delay_ms`): the core
  may import nothing outside `aep.common`. `aep.orchestration.retry` re-exports it beside `Sleeper`.
- **The core's extra fields**, each explained in `core.py`/`state.py`: `TaskState.meta`, `.next_pass`
  (`retry` | `poll` | `reconcile`: only an ordinary retry adds to `attempt`), `.tainted`, `.taint_sources`,
  `.unanswered`, `.looking_up` (the running pass is a reconcile look-up); `ExecutionState.stop_status`
  (`cancelled` | `expired`, the first stop wins) and `.seq` (the fence below; 02 §10.6 calls it
  `WorkflowState.seq`). `CancelRequested.reason` is a string: a catalogue code becomes the run's error,
  anything else `workflow.cancelled`.
- **Once the outcome is decided** — a non-optional task failed, or the run is stopping — nothing is released:
  a preflight in flight that then passes or needs an approval ends the task `cancelled` (no `ExecuteTask`, no
  `RequestApproval`); one that comes back skipped or failed keeps its own row. The tasks never run are
  cancelled when the run fails. `PreflightSkipped` for a task that has made an attempt is a refused preflight
  with `internal.error` (a `when` is decided on the first pass).
- **A cancelled write.** `TaskCancelled(task_id, call_started=True)`: a side-effecting task cancelled with
  its call started ends `cancelled` with `tool.outcome_unknown` (`details.reason = "cancelled"`); the inline
  engine passes `call_started=False` only when it cancelled the execution before the invoker was entered
  (`TaskRunner.execute(…, on_call=)` tells it). A task cancelled while waiting to repeat or look up an
  unanswered write keeps that error; a read is never marked. A run that ends `failed`, `cancelled` or
  `expired` with any task whose error is `tool.outcome_unknown` keeps its error code and lists them, in plan
  order, in `details.outcome_unknown_tasks`; `finalize` passes the details to the request's error unchanged
  (the words for the user are WP-5.6's).
- **A look-up that could not look.** In a reconcile pass, a failure that does not settle the question and is
  not a refusal before the call schedules the next look-up while any remain, whatever its code; only spent
  look-ups, a refusal or a settling answer end it (02 §10.5 rule 2).
- **A dependency on an optional task** is satisfied once that task has ended (`succeeded`, `failed` or
  `skipped`); a required dependency still has to succeed, and a required one failed, cancelled or skipped
  skips the dependent (02 §10.2).
- **Only an answer settles an unanswered write.** `TaskState.unanswered` holds the `tool.outcome_unknown` of an
  attempt no later attempt has settled; `TaskFailed.settles_unknown` is set by the task runner for a failure of
  the call itself (not `pre_call`) whose code is `tool.business_rule`, `tool.entity_not_found` or
  `tool.input_invalid`. Until a success or such a failure, the task still retries by the ordinary rows but can
  only end `succeeded` or `failed` with `tool.outcome_unknown`, the last failure's code in
  `details.blocked_by`. WP-5.6's look-up that finds nothing sets `settles_unknown` too.
- **An approval's lifetime moves the deadline.** `ApprovalCreated(task_id, approval_id, expires_at)` and
  `ApprovalEscalated(task_id, expires_at)` (legal only for a task in `waiting_approval`) move
  `ExecutionState.deadline_at` to `expires_at + 1 h` when that is later, never earlier. `WorkflowSnapshot`
  carries `deadline_at` and `save` writes `workflow_runs.deadline_at`; the engine's timer reads the state's
  value. WP-5.1 sends the two events; nothing in WP-4.2 does.
- **An obligation the inline engine cannot wait for** is a failed preflight. `TaskRunner(…,
  waits_for_people=)` is a required keyword; the inline engine's runner has `False`, and turns
  `PreflightNeedsApproval` — at preflight and at the execution's re-check — into `PreflightFailed` /
  `TaskFailed(refused_before_call=True)` with `workflow.durable_engine_unavailable` and `details.needs`
  (`approval` when the spec has `min_approvals > 0`, else `confirmation`). No approval is asked for; a required
  task fails its run and the request ends `failed` with that code, an optional one fails alone. The core never
  enters `waiting_approval` in an inline run, so a `RequestApproval` reaching `InlineEngine` is a defect
  (`EngineMismatch`, closed like any defect of the loop: `failed`, `internal.error`). WP-5.3 replaces the
  refusal in `TaskRunner.preflight` with a hand-over to the durable engine.
- **A poll's output is its task's.** `CapabilityCall.poll_iteration` makes the idempotency key's task
  component `"<task_id>#<n>"` (the invoker derives it); `CapabilityCall.task_id` stays the task's id, so the
  `tool_executions` row, the stored output and every binding name the task, and `OutputStore.for_task` returns
  the newest output.
- **Failure containment.** The task runner turns every failure into an event; the engine's child wraps it
  again (a defect → `internal.error`, or `tool.outcome_unknown` for a side-effecting execution). A
  `CancelledError` out of a child the engine did not cancel (`Task.cancelling()` is 0 and the task is not
  stopping) is a failed attempt the same way, `details.reason = "spurious_cancel"`; a real cancel
  propagates. A `CancelTask` for a task whose execution has ended is answered with `TaskCancelled` at once.
  The loop never waits with nothing queued and nothing in flight: that state with a run not terminal is a
  defect, closed as lost (`internal.error`, reason `stalled`). A defect of the loop itself closes the run as
  the janitor would and finishes the request; its log line names the exception inside the task group's
  `ExceptionGroup`.
- **The fence.** `ExecutionState.seq` is 0 in `initial_state` and one more after every `apply` to a run that
  is not terminal — a late event for a terminal task included, which asks for no write.
  `WorkflowSnapshot.seq` carries it; `workflow_runs.state_seq` (in 0006) keeps the count of the state last
  written. `save` locks the run's row and writes only a snapshot whose count is above it; one that is not
  writes nothing and raises `StaleWrite(offered, stored)` — an exception, not a return value. The inline
  engine on `StaleWrite` stops: it cancels its children, writes nothing more, closes nothing, finishes
  nothing, and logs `workflow.stale_writer` with `seq` and `stored_seq`.
- **Closing a lost run** (`close_lost_run`) locks the run's row, reads it again, does nothing to a run that is
  terminal or not inline, guards every update with "not terminal", and sets `state_seq` one past the stored
  count: one close, one set of events, one audit event.
- **The janitor** fails a request with no run, or whose run it has just closed (`requests_failed`,
  `workflows_failed`); a request whose run is already terminal it finishes from the run with
  `RequestFinalizer.finalize` (`requests_finished`), which now answers whether it ended the request; a request
  whose run is another engine's and not terminal it leaves alone. `JobContext` carries the finalizer.
- **Persistence.** `WorkflowRepository.save(WorkflowSnapshot, tenant_id=)` compares with the stored rows
  behind the fence, never changes a task row that is terminal, and refuses a newer snapshot for a run that is
  already terminal (`conflict.state`). `snapshot_of(state)`, `view_of(stored, snapshot)` and
  `WorkflowViews.of(workflow_id, tenant_id, conn=)` are in `aep.orchestration.views`.
  `task_runs.defaults_at` is pinned by the task runner at the first preflight. `task_runs.input` is redacted by
  the capability's `data.redactInputFields` (`CapabilityView.redact_input_fields`) and the tool's
  `redaction.inputFields` together, with the global patterns.
- **`RequestResult.workflow`** is filled by `RequestService.result(stored, conn=)` — every answer the request
  service gives and `GET /v1/requests/{id}` go through it — for a request whose row has a `workflow_id`, from
  the run's rows (`WorkflowViews`), never from an engine.
- **One owner check.** `aep.api.deps.require_owned(action, kind, resource_id, owner_id, ctx, container)` is the
  check behind `GET /v1/requests/{id}` and its event stream (`request.read`, the owner's alone) and behind
  `GET /v1/workflows/{id}` and its cancel (`workflow.read`, `workflow.cancel`); a refusal is `404
  resource.not_found`. A same-tenant administrator is refused the request and its stream and allowed the run.
- **Trace ids.** Every envelope carries the request row's `trace_id`, the value `RequestResult.trace_id`
  gives. The correlation middleware sets it to 32 zeros on every request until WP-7.1 takes it from a trace.
- **The outbox stamps `created_at` itself**, strictly increasing within a process, so `(created_at, event_id)`
  is the order events were produced in; one `Outbox` per process (the container's) is shared by the request
  service, the repository and the finisher.
- **The progress stream** polls with one statement (`Outbox.poll_request`: the events after the cursor and
  the request's status together). `AEP_STREAM_MAX_PER_SUBJECT` (default 5) streams per subject per process,
  counted in memory by `aep.api.sse.StreamSlots` and given back in a `finally` — one more is `429
  rate_limit.exceeded`, `Retry-After: 5`; `AEP_STREAM_MAX_SECONDS` (default 900) by the platform's clock, then
  `retry: 1000` and the end without a terminal event.
- **Bounds.** `ExecutionBudget.max_tasks`, `max_parallel_tasks` and `max_runtime_seconds` are at least 1, the
  other fields at least 0; a tenant's per-request budget is an `ExecutionBudget`, so a setting below a bound
  is refused with it. The cancel body's `reason` is 1 to 500 characters after trimming (`422
  request.invalid`), never stored.
- **`workflow_runs.authz_expires_at`** is stored when the run is created and not read here: it is enforced
  where a task's context is rebuilt, in the durable engine (WP-5.2).
- **Seams left on purpose:** `PlanRenderer` (default: the result as `data`, no text — WP-4.3 summarises,
  WP-4.5 assembles parts), `ExecutionService(durable=…)` (WP-5.2), `deadline_for(…, deadline_seconds=)`
  (WP-5.3), the refusal in `TaskRunner.preflight` for `waits_for_people=False` (WP-5.3's hand-over),
  `build_task_meta(…, reconcile_delays_s=)` (WP-5.6), `signal_approval` and the `ApprovalCreated` /
  `ApprovalEscalated` events (WP-5.1/5.2), the worker's scheduler loop that runs `JOBS` at their intervals
  (`aep jobs run <name>` runs one once).
- **Left as they are, for later work packages:** a read's `tool_executions` row the gateway left `running`
  (WP-5.6); approval records left when a run fails or is cancelled (WP-5.1). The run-level rows to and from
  `waiting_input` are reserved (02 §10.3) and not implemented.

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
| `aep/src/aep/planning/planner.py` | `Planner` protocol; `ModelPlanner.propose(input, *, call) -> PlanDraft`; `PlanningService.plan(ctx, decision, *, goal, user_text) -> tuple[Plan, PlanValidationReport]` (the goal and the user's own words are not in the stored decision) |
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
  patched to an `enum` of the candidate ids, `execution_mode` fixed to the planner's mode, and with `when`,
  `poll`, `compensation`, `approval_evidence`, `output_bindings` removed from the schema altogether. The
  planner sends it with `ModelGateway.chat` and reads the reply itself (05 §5.1): `structured` would add a
  repair call of its own, and a reply that does not parse is one of the loop's three attempts.
  (`ModelGateway.structured` sends a supplied `response_schema` instead of generating one, for a caller that
  wants a narrower schema and the repair call.)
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
- **Decided after the independent review** (the documents named are the contract):
  - *Bound inputs.* `planning.boundInputs` (08 §4.2, rule C11; `PlannerCapability.bound_inputs`, shown in the
    catalogue): check 15 refuses a literal for one (`bound_input`). `analytics.compare_periods` declares
    `[previous, current]`.
  - *What a planner may not write.* Check 12 refuses an `optional` task and a `capability_version` other than
    the resolved one in a planner plan; neither is in the response schema or the prompt's output contract.
  - *Check 3 for a planner plan* answers `not_offered` for every id outside the offered list, registered or
    not, and that task gets no other capability-reading issue. `RequestResult.plan` shows such a task by its
    id as written: no title, no input.
  - *Plan examples* that use a capability outside the caller's catalogue are left out of the prompt.
  - *The goal after a clarification* is the message that was asked about followed by the reply (05 §5.1).
  - *`mode: "async"` without a durable engine* is refused before the planner is called.
  - *A refused attempt is stored at most 1 MiB*, whether or not it parsed as a `Plan`; beyond that, the id alone.
  - *`fit_result`* shortens every leaf's table and marks a cut it could not avoid (05 §8); the summary prompt
    explains `rows_omitted` and `…[truncated]`.
  - *An interpretation line* folds a task output's own string to one line and cuts it at 200 characters
    (02 §5.2).
  - *The comparison tool*: usecases/01 §1.3.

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
# `-c pyproject.toml --rootdir=.`: the pack's tests are named by a path outside aep/ (see the Makefile)
cd aep && uv run pytest -c pyproject.toml --rootdir=. -m "unit or integration" tests/unit/test_planner.py \
  tests/unit/test_fit_result.py tests/unit/test_plan_interpretation.py tests/integration/test_planned_path.py \
  ../domain_packs/sample_pack/tests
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

### As built

Decisions a later work package must know (05 §5.1 and 02 §9 are the contract; this is what to call and what
not to assume):

- **The planner reads the reply with `ModelGateway.chat`, not `structured`.** `ModelPlanner.propose(input, *,
  call)` sends `planner_schema(candidate ids)` as `response_schema` and parses the reply itself; a reply that
  is not a `PlanDraft` is `UnreadableDraft(written)` and goes to the validator as written, whose check 1 names
  each fault by location. `structured` would add its own repair call, and the loop is bounded at **three model
  calls** whatever a model returns. `structured` (both gateways) now sends a supplied `response_schema` as it
  is and validates against the model either way. The schema also drops `approval_evidence`.
- **`PlanningService.plan(ctx, decision, *, goal, user_text)`** — two keywords beyond the deliverable's
  signature: neither is in the stored routing decision. `goal` is `Routed.standalone_text` (new field, set only
  for `planned_multi_step`, never stored) or the message; `user_text` is the message and
  `aep.routing.plan_values.user_turns(window)`, the one definition routing also collects values from. It
  returns the normalised plan of a valid report; `PlanRejected` (a `PlatformError`: `plan.not_possible` or
  `plan.schema_invalid`, the localised message, `plan_id` and `report` of the last attempt) otherwise; a model
  error, `budget.exhausted` or `policy.unavailable` as raised. `capability.unavailable` when no candidate is
  plannable or the intent is no longer a served plan intent.
- **Every attempt is stored by an `AttemptRecorder`** (`StoredAttempts`: `runtime.plans` row, `plan.validated`
  audit event and outbox event in one transaction; `MemoryAttempts` in unit tests). The platform's `plan_id`
  is given before validation; the row holds the normalised plan when valid, else the plan as written — a
  reply that does not parse as a `Plan` is stored as its JSON object with the id (`PlanRepository.insert`
  takes a mapping), or `{"plan_id": …}` when it is not storable. Stream data: `plan_id`, `valid`,
  `revision_count`, `codes`. A revision is shown at most 10 issues (`MAX_FED_BACK`).
- **The run starts from what the request spent.** `ExecutionService.start(…, stored=True, usage=…)`: the plan is
  only marked `executed`, and `RunSpec.usage` seeds the run's counters (`core.initial_state(counters=)`), so
  `run.counters` is the request's usage and the core's budget check includes the planner's calls.
- **Finalising a planned run.** `RequestFinalizer(renderers={source: PlanRenderer})` chooses the renderer by
  the plan's source (WP-4.5 registers `"compound"`). `PlanRenderer.render(…, *, outputs=)` gets every task's
  stored output; `failure_text(request, run, plan)` words a failed run (`fail.plan_step` for a planner plan,
  replacing the error's message). The answer is rendered inside a budget seeded from the run's counters; a
  `PlatformError` from rendering fails the request with it, anything else with `internal.error`
  (`render_failed`) — never left open. Usage is that budget's.
- **`PlannedAnswer`** (`aep.response.summariser`): one leaf that succeeded and whose capability is `template`
  → `ResponseRenderer.template_text` (new public method); otherwise `LlmSummariser` over the plan's result
  with each succeeded leaf's output as an artifact (`table` when it has top-level `rows`). The summary's
  boundary comes from the container's `rng`; `SUMMARY_LIMIT` is read when the answer is written. WP-4.4 adds the
  numeric-grounding guard around `LlmSummariser.summarise` and stores `output.interpretation`.
- **`plan_only`** for a planned request ends `completed` with no output; `RequestResult.plan` is read back from
  the last stored attempt (`PlanRepository.latest_for_request`, `aep.runtime.service.plan_view`), tasks titled
  and their literal input redacted as `task_runs` shows it. `PlanValidationView.issues` is `list[PlanIssue]`.
- **Plan examples are served from the registry.** `plans/` joined `STORED_PREFIXES`; `IntentView.plan_examples`
  reads them from the intent item's `files`. 08 §2.1's table does not list them yet.
- **The sample pack became 1.2.0** (1.2.1 after the review, below): the two reads and the plan intent are
  routable, so the caller's catalogue in an "unsupported" refusal now lists "Compare two periods; Sales
  revenue; Current weather". The sales table holds 2026-Q2 and 2026-Q3 only; a plan for another quarter runs
  and fails at that read. A classifier fixture (`classify-compare-sales-without-periods`) answers "Compare
  sales", which the rules cannot settle.
- **`build_container(models=)`** takes a model gateway (a scripted one in tests; `tests/support/planning.py`
  has `ChargingGateway`, which counts against the budget as the real one does).
- **Seams left on purpose:** the `# metric:` comments for `aep_planner_outcomes_total` (WP-7.1); the numeric
  guard on the summary (WP-4.4); `renderers["compound"]` and `plan_only` for compound requests (WP-4.5) and
  workflows (WP-5.3); a planned run on the durable engine (refused as `internal.error` `planned_run_not_inline`
  until WP-5.2 decides how the request waits).

After the independent review (the decisions above, in "Specification notes"):

- **Bound inputs.** `planning.boundInputs` is in the manifest model (`Planning.bound_inputs`), the exported
  `Capability.json`, `CapabilityView.declared_bound_inputs` and `CapabilityFacts.declared_bound_inputs`. The
  one reading is `aep.planning.grounding.bound_inputs(capability)` (declared order, once each);
  `bound_literals(task, capability)` is check 15's first sentence, and `ungrounded_arguments` no longer
  examines a bound input, so a literal for one is reported once, as `bound_input`. The planner's catalogue
  entry has `bound_inputs` after `free_text_inputs`. Rule C11 reports a name that is not a top-level property
  of the input schema, or that is also free text. A `GroundingFacts` now carries `declared_bound_inputs`.
- **Check 3 for a planner plan** asks only whether the id was offered (`not_offered` otherwise, registered or
  not); a refused compensation is kept out of check 4 as a refused task is (`_Run.known_compensations`).
  **Check 12** adds `optional_task` and `pinned_version` (a planner plan's pin must equal what `resolve(id,
  None)` gives; check 4 records it in `_Run.current_versions`). `planner_schema` drops `optional` and
  `capability_version`.
- **`plan_view`** looks a title and redaction fields up only for a task in the report's `resolved_versions`
  (checks 3 and 4 accepted it); any other task is shown by its id as written with an empty `input`. That is a
  little stricter than "check 3 accepted": a task check 4 refused (a pinned version that does not exist) is
  shown by its id too.
- **The goal after a clarification.** Routing sets `Routed.answered_request_id` (the pending clarification's
  `request_id`) when `_continue` settled the message and the decision is `planned_multi_step`; the request
  service's `planner_goal(routed, message, window)` finds that request's user message in the window
  (`ContextMessage.request_id`, new) and writes it, a line break, then the reply — the reply alone when the
  message has left the window. Nothing of it is stored.
- **`mode: "async"`** on a planned request: `ExecutionService.durable_available` is asked before the planner;
  without it the request fails `workflow.durable_engine_unavailable`, with no model call and no plan row.
  `plan_only` is not an exception: 02 §5.1 says `async` needs the durable engine.
- **What a refused attempt stores** is one rule (`planner._fits`): storable JSON of at most `MAX_PLAN_BYTES`
  of canonical JSON, parsed or not; otherwise `{"plan_id": …}`.
- **`fit_result`** drops rows one at a time from the table with the most rows left (the first in the result's
  order on a tie) until the text fits, keeping the length by arithmetic — one serialisation of the result, of
  each dropped row and of the shortened result. A count the tool wrote itself beside a shortened table is
  replaced. What still does not fit is the most-shortened text cut to `limit - 12` characters plus `TRUNCATED`
  (`…[truncated]`); a limit shorter than the marker is a `ValueError`. Tables are members of an object only: a
  list result has none.
- **Interpretation lines**: `MAX_OWN_CHARACTERS = 200`, folded with `str.split()` (every Unicode whitespace
  run, line and paragraph separators included).
- **The sample pack is 1.2.1**: the comparison's arithmetic (usecases/01 §1.3: `null` percentages where the
  earlier figure is 0, regions missing on one side count as 0 and come after the current result's own, a region
  listed twice is `tool.business_rule` with `details.result`), `minimum: 0` on totals and revenues in the
  comparison's schemas and the sales output schema (and `ge=0` in both tools' models), `percent_change` `number
  | null`, the template without a percentage for `null`, and `boundInputs: [previous, current]`. Every item is
  1.2.1 but the comparison's capability and tool, which are **2.0.0** (`toolRef: analytics.compare@2`): a
  nullable percentage is a changed output type, a major change by 08 §14's table, and rule V2 refused the
  registered 1.2.0's successor at 1.2.1 when the development stack loaded it.
- **Prompts**: `platform.planner@2` and `platform.respond.summary@1` changed text, not version (nothing was
  released); `PROMPT_HASHES.json` holds the new hashes.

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
  whose scope is the agent run id and whose task id is the call's id — the runtime's own `call_<n>`, never
  the model's (05 §8 "Call ids are the runtime's"). When a model turn asks for
  more calls than `maxToolCalls` leaves, run them in the order given up to the limit and answer each of the
  rest with `{"error": {"code": "budget.exhausted"}}` — the next model call is then the last step. Result →
  tool message: `fit_result(output, 6000)` (`aep.common.fit`, WP-4.3), wrapped by `mark_untrusted` when the
  result is tainted. Error → `{"error": {"code", "message"}}` with the catalogue's message, plus
  `violations` (path and keyword) for arguments the preflight refused; the code alone for `policy.denied`,
  `tool.not_registered`, `budget.exhausted` and `approval.required` (05 §8). An unknown function name →
  `tool.not_registered` and no call.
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
  `limit_exceeded` (a typed failure `budget.exhausted` for the caller, `details.reason = "agent_limit"` —
  never reported as success, and with no output: only `final_answer` produces one), `failed`, `cancelled`.
  `stop_reason` is one of the seven values of 05 §8, with the status that table gives, or null for an error
  the table has no row for. Always write the `agent_runs` row, including `stop_reason`; mark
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
  whatever the capabilities declare. "A number found in the cited outputs" is a numeric value anywhere in
  them or a number token inside one of their strings: the guard catches a figure the model made up, and a
  figure a tool returned — in a field or in a sentence — is not made up. What a hostile tool result can make
  a model repeat is the business of taint, marking and the output stage, not of this check.
- **Artifacts.** Each evidence item becomes an artifact: `kind = "table"` when the output has a top-level
  `rows` array, else `"json"` — the one rule of 02 §5.2, in one function that the plan's artifacts (WP-4.3)
  use too.
- **The answer's text.** In `passthrough`, a top-level string `answer` of the output becomes `output.text`
  and is left out of `data` (05 §13) — here, for every passthrough capability, so that an agent's reply is
  text from this work package on. WP-6.8 adds the output stage over it.
- **Interpretation.** `output.interpretation` = the top-level string `interpretation` of each cited evidence
  output that has one, joined with `\n`; `null` when none has. The renderer applies the same rule to a
  direct-tool result. It is copied, never generated — and each copied string is first folded to one line and
  cut at 500 characters (02 §5.2; one function, which the plan's interpretation lines of WP-4.3 use with their
  own limit of 200).
- **Sample agent.** `allowedCapabilities: [weather.current.read, sales.revenue.read]`; input
  `{location, question?}` with `inputDefaults: {question: $ctx.message}` on the capability; output
  `{answer, cited_calls}`; `response.mode: passthrough` with `numericGrounding: true`; limits `maxSteps 4`,
  `maxToolCalls 4`, `maxRuntimeSeconds 30` (usecases/01 §1.1).
- **No tracing of the library's own** (05 §8). The graph runs with LangSmith tracing disabled whatever
  `LANGSMITH_TRACING` / `LANGCHAIN_TRACING_V2` say; `test_no_trace_leaves_the_process` sets them, points the
  endpoint at a local listener and asserts that nothing arrives.

**Decided after the independent review** (each is in the platform documents; this is the list to build):

- **What a request read taints its answer on every path** (04 §7.2). `Executor.execute` returns the output
  *and* the taint the result adds (`untrusted_content` and its sources, 02 §20.7); `RequestService` merges it
  into the request's taint before the ending is written, so the assistant message of a `direct_tool` or
  `single_agent` request that read untrusted content has `content_meta.taint`, as a planned request's has.
  A later turn then shows that message marked and starts tainted.
- **A failed request's turn holds no words from outside** (02 §11.1, 04 §7.2). The gateway gives the error
  of a tool whose output is untrusted the catalogue's message and keeps the tool's own words, redacted and
  cut at 500 characters, as `details.tool_message`; a trusted tool keeps its message
  (`test_the_message_of_an_untrusted_tool_is_data_beside_the_error`).
- **An agent calls a tool or a retrieval, never an agent or a workflow.** Policy rule `agent.callee_forbidden`
  (04 §4.3), so a `context` entry or a call that names one is denied at its preflight with the decision
  stored. Rules SF4 and C9 check a dependency's capabilities from the registry, not only the pack's own, and
  SF4 refuses a dependency's capability whose registered manifest cannot be read.
- **Numeric guard** (05 §8 "Evidence"): the text is read after NFKC with format (`Cf`) and combining (`Mn`)
  characters removed; a scale after a number (`k`, `K`, `M`, `B`, `bn`, or the words thousand, million,
  billion, trillion — a letter suffix attached to the number, a word after an optional space or hyphen)
  removes the 0–10 and year exemptions, and the figure is grounded by an evidence number equal to it at that
  scale within the token's precision, or equal to it as written when the evidence holds that number as a
  value (a numeric field, or a string that is nothing but the number) — never by digits inside other text,
  such as the hour of a timestamp. Numbers in words are not read.
- **A malformed call is answered, not fatal** (02 §15 `ModelToolCall.malformed`): the gateway's `chat` returns
  it with empty arguments; the runtime answers `tool.input_invalid`, counts it and runs nothing; a malformed
  `final_answer` is a failed final answer with its one repair. The gateway refuses NaN and infinities when it
  parses arguments, so none reaches a conversation.
- **Arguments are bounded**: more than 32 KiB of canonical JSON for one call is `tool.input_invalid`, not
  run, and echoed back empty.
- **History cannot forge a platform line**: each turn is one JSON string on one line.
- **Repeats** (05 §8): an unknown function is keyed by its name as written; a same-turn copy of a call that
  failed is not a failure of its own.
- **Usage**: a call the request's budget refused is not one of the run's tool calls.
- **Classification**: `AgentRunResult.classification` is the run's raised classification; the invoker stores
  the output with it.
- **Defects**: raised as they were, never as an exception group; the port's text says so.
- **`cited_calls` that is not a list** is an issue of the final answer; rule C16 holds the schema to an array
  of strings, rule SF5 the limits to at least 1, rule K18 warns about `numericGrounding` with nothing to
  check (08 §12).
- **Not changed**: a call whose arguments differ only by a value the manifest would default is a different
  call (the ledger compares what the model wrote, exactly); the repair message names the place in the
  model's own answer, keys included — it is the model's own text, returned inside a JSON string; an agent
  identity's `status` is read by nothing (04 §3.3).

### Tests

`aep/tests/unit/test_agent_functions.py`: `test_name_mapping_round_trips`;
`test_offers_only_allowlisted_and_authorised`; `test_final_answer_schema_is_the_output_schema`;
`test_descriptions_come_from_capability_manifests`.

`aep/tests/integration/test_sample_pack_quality.py`: `test_sample_pack_validates_without_k16` (`validate_pack` on `domain_packs/sample_pack` reports no K15, K16 or K17 issue and no C15 error); `test_review_permission_is_sensitive_and_unbound` (the pack declares `sample.quality.review` with `sensitive: true`, and no `roleBindings` entry names it).

`aep/tests/unit/test_numeric_grounding.py`: `test_exact_and_rounded_match`; `test_percent_and_thousands_separators`;
`test_invented_number_reported`; `test_small_integers_and_years_exempt`; `test_scale_removes_the_exemption`
("9 million", "$7M", "2B", "1999k", "2050 thousand" are flagged against the sample's results; "1.4 million"
and "1,410 thousand" are grounded by `1410000`); `test_hidden_digits_are_read` (zero-width and word-joiner
characters between digits, combining marks, superscript digits).

`aep/tests/unit/test_model_gateway.py` (or where `_parse_chat` is tested): `test_malformed_tool_arguments_are_marked`
(not JSON, an array, a NaN → `malformed`, empty arguments, the reply not refused); `structured` unchanged.

Pack rules (`aep/tests/unit/`, with the other rule cases): SF4 and C9 against a dependency's capability held
by the registry; SF5's minimum; C16; K18.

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
| `test_no_trace_leaves_the_process` | With both tracing variables set and the endpoint a local listener: a completed run sends nothing, and no tracer is configured for it |
| `test_malformed_call_is_answered_and_counted` · `test_malformed_final_answer_gets_its_repair` | |
| `test_oversize_arguments_are_refused_and_not_echoed` | |
| `test_unknown_name_is_not_a_repeat_of_the_real_function` · `test_same_turn_copy_of_a_failing_call_leaves_the_retry` | |
| `test_budget_refused_call_is_not_counted_in_usage` | |
| `test_history_turn_cannot_forge_an_executed_as_line` | |
| `test_cited_calls_must_be_a_list` | |
| `test_defect_is_raised_as_it_was` | A caller that raises `RuntimeError`: the row is `failed` with `internal.error`, and `run` raises that `RuntimeError`, not an `ExceptionGroup` |
| `test_counts_survive_a_time_limit_during_context` | |
| `test_input_violations_are_shown_to_the_model` | |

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
| `test_untrusted_read_taints_the_assistant_message` | Parametrised over `direct_tool` and `single_agent`: a tool with `outputTrust: untrusted` → the stored assistant message has `content_meta.taint` with the tool as a source; the next request of the conversation starts tainted, and an agent with session memory is shown that turn inside a marked block |
| `test_agent_cannot_call_an_agent_or_a_workflow` | An agent whose allow-list and `context` are forced (in the test) to name an agent capability → `policy.denied`, the stored decision's `reasons` contains `agent.callee_forbidden`; no second `agent_runs` row |
| `test_agent_output_is_classified_by_what_it_read` | An `internal` agent capability that reads a `confidential` result → the stored output is `confidential` |
| `test_sample_answer_is_checked_for_figures` | The sample pack as it ships, a scripted final answer with a figure neither result holds → `ungrounded_numbers`, one `guard.flagged` with `count` |

`aep/tests/e2e/test_agents.py`: `test_briefing_with_mock_llm` — `"Give me a briefing for Hanoi"` as `alice` →
`single_agent`, two tool executions, the answer as `output.text`, two artifacts, no warning.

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

### As built

Decisions a later work package must know (05 §8 is the contract; this is what to call and what not to assume):

- **LangGraph 1.2.25, control flow only.** `StateGraph(AgentState, context_schema=_Run)`, nodes `model`,
  `tools`, `finalize`, `add_edge(START, "model")` and three `add_conditional_edges` that read the state's
  `route`; `compile(checkpointer=None, debug=False)` (not `langchain-core`'s process-wide debug setting),
  cached per `(agent_id, version)` (`LangGraphAgentRuntime.graph_for`). Everything a run owns (ledger, offered
  functions, taint, counts) is LangGraph's run context (`ainvoke(…, context=run)`, read in a node through its
  `runtime: Runtime[_Run]` parameter), so one compiled graph serves every run. `langgraph` brings
  `langchain-core`, `langchain-protocol`, `langsmith`, `langgraph-checkpoint`, `langgraph-prebuilt` and
  `langgraph-sdk`; `aep` imports none of them but `langsmith.run_helpers.tracing_context`, and
  `import langchain` still fails.
- **No tracing of the library's own** (05 §8). `ainvoke` runs inside `tracing_context(enabled=False)`: that
  sets LangSmith's own context variable, which `langsmith.utils.tracing_is_enabled` (`utils.py`, line 130)
  reads before the run tree, the global fallback and the environment; `langchain-core`'s callback manager asks
  it through `_tracing_v2_is_enabled` (`tracers/context.py`) in `_configure` (`callbacks/manager.py`, line
  2484) before adding a `LangChainTracer`, and every task the graph spawns copies the context. No process-wide
  change: another import that sets the environment or `langsmith.configure(enabled=True)` does not undo it.
  `test_no_trace_leaves_the_process` holds it (both variables set, the endpoint a listener of the test's own).
  Not reachable from the environment and not neutralised here: a process that calls
  `langchain_core.globals.set_debug(True)` makes every node print its input and output (aep never imports
  `langchain-core`); `LANGCHAIN_TRACING=true` (the removed v1 tracer) makes `_configure` raise, so every run
  fails `internal.error` before any model call — closed, and nothing leaves.
- **`AgentRuntime.run(agent, agent_input, ctx, *, scope: AgentRunScope) -> AgentRunResult`**
  (`aep.agents.ports`). `scope` is the capability call's own `capability_id`, `task_id`, `workflow_id`,
  `message` and classification. The result adds `agent_run_id`, `taint_sources`, `classification` (the
  capability's, raised by every result and context block read) and `error` to the deliverable's fields;
  `evidence` is `list[CitedResult]` (`call_id`, `capability_id`, `title`, `output_ref`, `output`). `output` is
  set only for a `completed` run. `run` raises, after writing the row, a `CancelledError` or a defect as it was
  raised — never an exception group (a call's defect inside the tools node's task group is unwrapped). A run
  ended by an error the table has no row for (a model error, the request's budget spent before a model call)
  is `failed` (`limit_exceeded` for `budget.exhausted`) with **no** stop reason and that error.
- **The invoker dispatches `agent`** (`CapabilityInvoker.use_agents(runtime)`, attached by the composition root
  after both exist). It resolves `agentRef` with `RegistrySnapshot.agent_of_major`, checks the input against
  the agent's own input schema too, pushes `Actor(type="agent", id, version)` onto the chain, runs the agent,
  and stores the output **with the run's classification** and evidence `{agent_run_id, stop_reason, cited:
  [{call_id, capability_id, output_ref}]}`. A completed run returns `CapabilityResult.agent =
  AgentAnswer(agent_run_id, stop_reason, evidence)`; a bounded capability gets no `agent` part and loses
  `cited_calls`. `limit_exceeded` is `budget.exhausted` with `details = {reason: "agent_limit", stop_reason,
  agent_run_id}`; `failed` is the run's own error with those two details added.
- **`CapabilityResult.taint_sources`** (new): the 02 §20.7 sources of a tainted result — `tool:<tool_id>` for
  a tool's (set by the invoker), the request's and the run's own for an agent's.
- **What a request read taints its ending on every path** (04 §7.2). `Executor.execute` returns
  `ExecutorResult(output, taint)` (`aep.runtime.ports`); `RoutedExecutor` gives a tainted result's sources (or
  `capability:<id>` when none were named); `RequestService` joins it into the request's taint before the
  ending is written, so a `direct_tool` or `single_agent` request that read untrusted content stores
  `content_meta.taint` on its assistant message, as the planned path already did.
- **Offered functions** come from `CapabilityCaller.may_invoke(ids, ctx, *, acting_agent) -> frozenset[str]`:
  a `PolicyService.check` of `capability.invoke` per candidate, with the same resource as the preflight.
  Candidates are the allow-list less what is not served, writes, is an `agent` or `workflow`, or has `__` in
  its id.
- **Every call is `preflight` then `invoke`** (`agents.calls.invoke_once`), so each is decided and stored with
  `acting_agent`. A decision with an obligation is not made: the model is told `approval.required`. Policy
  refuses an agent or a workflow capability with `agent.callee_forbidden` (04 §4.3, in `authz.rego`, the
  static rendering and both policy test tables); a `context` entry that names one fails the run
  `context_failed` at that preflight, with the decision stored — there is no separate check in
  `load_context`.
- **Usage.** `AgentRunResult.usage` (the `agent_runs.usage` column, and the agent task's usage in a run's
  counters) is the run's own calls — each model call made with the tokens its reply reports, each call that
  reached `invoke` and was not refused there by the request's budget (`CallFailed.counts`) — not the tracker's
  difference, which a plan's other tasks share while the agent runs. Context calls are counted as each starts
  (`load_context(…, on_call, on_usage)`), so a time limit that passes while the context loads keeps them.
- **The runtime numbers the calls itself** — `call_1`, `call_2`, … in the order asked, across the run — and
  writes those ids into the conversation. The model's own ids are dropped. The sample pack's `briefing-step-2`
  fixture cites `call_1` and `call_2` because of it.
- **`tools` node.** Every call the model asks for takes one of `maxToolCalls`; beyond it,
  `{"error": {"code": "budget.exhausted"}}`. A call whose arguments the gateway marked `malformed`, that do not
  encode as canonical JSON, or that exceed `ARGUMENTS_LIMIT` (32 KiB of canonical JSON) is `unreadable`:
  `tool.input_invalid`, nothing runs, and the assistant message the model is shown next holds it with `{}`.
  A call is checked against the ledger before anything runs, in the model's order: a repeat of a success (or
  of a context call) is the `duplicate_call` note; a function that was not offered is keyed by its name as
  written (`function:<name>`), never as a capability; a same-turn copy of a call that then failed gets that
  error and is recorded `copy` — neither a failure nor a duplicate. An error goes back as
  `{"error": {"code", "message"}}` with the catalogue's message — never the failure's own words — plus, for a
  `tool.input_invalid` the preflight raised with the invoker's own `{"violations": [{path, message}]}`, up to
  `VIOLATIONS_SHOWN` (10) of them; the code alone for `policy.denied`, `tool.not_registered`,
  `budget.exhausted` and `approval.required`.
- **`finalize`.** One repair per run. A reply that calls no function, or any other function on the last step,
  a `final_answer` that was unreadable, or a `cited_calls` that is not a list (whatever the schema allowed), is
  a failed final answer; the issues (JSON Schema path and keyword, never a value) go back as the tool message,
  or as a user message when there was no call to answer. `forced_final` when the answer that stood was asked
  for with only `final_answer` offered.
- **Messages.** System: the agent prompt's header line, the preamble `platform.agent.preamble@1` without its
  header, `MARKING_INSTRUCTION`, the prompt's body. First user message: the history block (only with
  `sessionMemory`; each turn one JSON string after `User:` or `Assistant:`, so only the platform writes an
  `Executed as:` line), `Input:` and the input as JSON (marked when the run starts tainted), the context
  blocks. The model-call context names the prompt by the header (`prompt_id`, version) or, without one, the
  agent id and version.
- **Rendering** (`ResponseRenderer`). In `passthrough`, a top-level string `answer` is `output.text` and is
  left out of `data`, for every capability. An agent's cited results become artifacts of the kind
  `artifact_kind` gives — `table` for a top-level `rows` array, else `json`; `PlannedAnswer` uses the same
  function. `output.interpretation` is the cited outputs' own lines (`aep.common.text.one_line(text, 500)`;
  the direct path uses it too, the plan's lines with 200); warnings `limit_exceeded` and
  `ungrounded_numbers`. The numeric guard on an agent reads `output.text` alone. `RoutedExecutor` records
  `guard.flagged` through `AuditFlagRecorder`; `PlannedAnswer` runs the guard on every summary against the
  succeeded leaves' outputs. The `runtime.guard_findings` row waits for its table (WP-6.4).
- **The numeric guard** (`aep.guardrails.numeric`) reads text after NFKC with `Cf` and `Mn` removed (the
  evidence's strings too); NFKC turns no-break, narrow no-break and thin spaces into spaces, so a space is a
  group separator like `,`. A scale (`k`, `K`, `M`, `B`, `bn`, thousand, million, billion, trillion) is part
  of the token, removes the 0–10 and year exemptions, and grounds at that scale within the token's precision,
  or as written when the evidence holds the number as a value: a numeric value, or a string that is nothing
  but one number. Digits inside other text (a timestamp, an identifier, a key) ground only a figure with no
  scale. An evidence string's scaled token counts at its scale. Numbers in words are not read.
- **The tool gateway** (`ToolGateway._error`) gives the error of a tool whose `outputTrust` is `untrusted`
  the catalogue's message and keeps the tool's own, redacted and cut at 500 characters, as
  `details.tool_message` (02 §11.1); a trusted tool's message is passed on as before.
- **The model gateway** (`LiteLLMGateway._parse_chat`) returns a tool call whose arguments are not one JSON
  object (not JSON, empty text, an array, a NaN or an infinity — refused by parse hooks) as
  `ModelToolCall(arguments={}, malformed=True)` instead of failing the reply; `structured` is unchanged. The
  planner, the summariser and `structured` read `content` only and offer no tools. `FakeModelGateway` needs
  nothing new (a test gives the `ModelToolCall`); the mock model server can already script one (a `.nan`
  argument in a fixture is written as `NaN`).
- **Pack rules.** `Index.callee(id)` gives SF4, C9 and K13 a capability whether it is the pack's own or a
  declared dependency's as registered (`Index.tool_spec`, `Index.source_spec` likewise). SF5 reports limits
  below 1 (agent limits, capability and tool `timeoutSeconds`); the models carry `minimum: 1` into the
  exported JSON Schema without refusing it themselves, so the report names SF5. SF4 refuses a dependency's
  capability whose registered manifest today's model cannot read. C16 holds an agent's output
  schema to a required `cited_calls` array of strings; K18 warns about `numericGrounding` with nothing to
  check. The three fixture agents gained `cited_calls`; each agent and its capability went to 1.0.1, below
  the 1.1.0 that tests give a fixture's second release.
- **Identities.** Activating a release inserts a `control.agent_identities` row for each agent and each tool
  `connector.identity` it names that has none (`RegistryRepository.ensure_identities`); an existing row, a
  disabled one included, is left as it is; nothing reads its `status`.
- **The sample pack is 1.4.0**: `sample.briefing.create` and `sample.briefing_agent` 2.0.0
  (`agentRef: sample.briefing_agent@2`, output `{answer, cited_calls}`, `numericGrounding: true`, prompt
  `sample.briefing_agent@2`); every other item 1.4.0, the comparison's capability and tool 2.2.0. An item
  whose content did not change still gets a new version with its release: an item version belongs to one
  release (00-plan rule 7a, 08 §9), and a release that repeats one is refused — `conflict.state`,
  `item_version_exists`, naming each item — which is what the registry answered when only the two briefing
  items were raised. The briefing
  capability declares `inputDefaults: {question: $ctx.message}`. The `FORCE_FORBIDDEN` run ends
  `limit_exceeded`, `no_progress`: `429 budget.exhausted`, no tool execution.
- **Seams left on purpose:** `mayPropose` and `proposed_actions` (`final_answer_spec`, `_finalize_node`:
  WP-5.8); a result the gateway `flagged` in an `enforce` tenant (WP-6.4); the output stage over `output.text`
  (WP-6.8); the run inside one Temporal activity (WP-5.2 calls `run` unchanged); a retrieval capability's
  taint source is `capability:<id>` until WP-6.2 names its sources; an agent leaf of a plan (artifacts from
  its cited results, the summary's guard reading those) is WP-4.5's; `aep_agent_runs_total` and
  `aep_agent_duplicate_calls_total` are counted in `aep.observability.counters`, `aep_agent_steps` is a
  `# metric:` comment (WP-7.1).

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
| `aep/src/aep/response/stored.py` | `result_of(stored, load, registry) -> CapabilityResult` — a finished task's stored output and evidence as the result the renderer reads, an agent's `AgentAnswer` rebuilt from the cited outputs; used for a part and for an agent leaf of a planner plan (`response/summariser.py`) |
| `aep/src/aep/agents/langgraph_runtime.py`, `aep/src/aep/memory/context_window.py` | `ContextMessage.model_worded`; `history_block` marks such a user turn |
| `aep/src/aep/runtime/service.py` | The `compound` path: compile → validate (`source="compound"`) → `ExecutionService.start` → finalize; `plan_only`; writing the pending clarification for the first `needs_input` part |
| `aep/src/aep/runtime/finalize.py` | For a compound plan call `render_compound`; store the joined interpretations in `content_meta.interpretation`, and the folded text of every `deferred` part in `content_meta.offered` — WP-2.4 reads it to recognise that wording when the user sends it back (05 §2.3) |
| `aep/src/aep/common/settings.py` | `AEP_COMPOUND_MAX_PARTS` already exists (WP-0.1: default 3); add the range check 2–5 and its test. The tenant key `routing.compound_requests` (`"answer"` or `"ask"`, default `"answer"`) also exists already, in `TenantSettings` (WP-1.1) — add nothing for it |
| `aep/src/aep/locales/en.yaml` | `compound.part_heading`, `compound.needs_input`, `compound.deferred.own_request`, `compound.deferred.depends_on_previous`, `compound.deferred.too_many_parts`, `compound.failed`, `compound.more_parts` |
| `aep/tests/fixtures/testing_pack/` | One single-capability intent per capability these tests route to, each with a pattern so a part is settled by the rules: `testing.echo_request` (`echo …`, entity `message`), `testing.slow_request` (`slow <n>`, required entity `seconds` of `platform.number` mapped to the tool's `seconds` — `slow 0.3` succeeds, `slow 5` passes the tool's one-second timeout and fails), `testing.search_request` (the existing `testing.person` lookup), `testing.write_request` (`write note …` → `testing.write.run`) |
| `aep/tests/security/test_compound.py` | Scenarios S38 and S42 |

### Specification notes

- **Entry.** `RoutingService.route` calls `route_compound` only when `len(result.parts) >= 2`. Row 1 of the
  decision table (a blocking safety flag on the whole message) is applied first, as for any request.
- **Per part**, in message order, following the pseudo-code of 05 §4.6:
  1. `TextGuard.check(part.text)` is `block` → `refused` with `guard.blocked`. Not classified. `flag` → the
     part is routed normally and `suspected_injection` is added to the request's safety flags. The guard
     sees every part, wherever it stands: a blocked part is refused, never deferred and offered back.
  2. The tenant setting is `ask` → `deferred`, `own_request`, no decision. Not classified.
  3. Index above the limit — `AEP_COMPOUND_MAX_PARTS`, and never more than the budget has tasks for →
     `deferred`, `too_many_parts`. Not classified.
  4. `depends_on_previous` → `deferred`, `depends_on_previous`. Not classified.
  5. Otherwise classify with `allow_parts=False` and **no** conversation history, ground the entities, then run
     the ordinary discovery, lookup resolution and `select_execution_mode`. Map the decision with the table in
     02 §8.7. Parts in step 5 are processed concurrently, in one task group: the first error cancels the
     others and is raised as it was. The three-lookup limit of 05 §4.5 is shared by all parts of the
     request, in part order.
- **`ground_part_entities`.** `user_text` is the original message followed by the user messages among the
  turns the classifier was shown (not assistant turns — a value the assistant mentioned is not something the
  user asked for). It is the same text WP-2.4 collects plan values from and WP-4.3 grounds numbers in; build
  it in one place — `routing.plan_values.user_turns(window)` is that place (WP-4.3).
- **Offered wording is not the user's own words.** A message that routing recognises as offered wording sent
  back (origin `proposal`, reason `offered_wording`, WP-2.4) was worded by the classifier. In the transaction
  that stores its routing decision, mark its user message `content_meta.model_worded = true`;
  `ContextMessage` carries the flag and `user_turns` skips such a turn, so neither plan values, nor a plan's
  grounding, nor a part's grounding can take a value from it (05 §2.3, §5.1). The message's own request is
  unchanged: it is routed on its text as a proposal, as WP-2.4 built it. For
  each entity the part produced: run that entity type's extractor over `user_text` and keep the entity only if
  its value is among the values found (for `many`, keep the items that are). For an unresolved `lookup`
  mention: keep it only if its folded text is a substring of the folded `user_text`. A removed required entity
  simply makes the part a clarification through row 6.
- **Outcome.** Every part blocked → the refusal a blocked message gets (`guard.blocked`). No part with
  status `run`, or the tenant setting is `ask` → the one-at-a-time clarification
  of WP-2.4, which now also covers "nothing can run" and now carries the `parts`; its options leave out a
  blocked part. Otherwise a decision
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
    The renderer reads a `CapabilityResult`; a finished run has a stored output. For an agent task the
    invoker stored the evidence beside it — `{agent_run_id, stop_reason, cited: [{call_id, capability_id,
    output_ref}]}` (WP-4.4) — so one function, `response/stored.py` `result_of(stored, load, registry)`,
    rebuilds the `CapabilityResult` with its `AgentAnswer` (each cited output loaded by its `output_ref` in
    the request's tenant, its title from the registry) and the part is rendered from that: the same text,
    artifacts, interpretation and `limit_exceeded` / `ungrounded_numbers` warnings as the single request,
    with `guard.flagged` recorded the same way. No second rendering path.
  - `run` and the task `failed` → `failed`, with `error` and the text `compound.failed`.
  - `needs_input` → the part's clarification object and question.
  - `deferred` → the text `compound.deferred.<reason>`, which quotes the part's wording.
  - `refused` → the part's refusal text and `error`.
  `output.text` = for each part, `compound.part_heading` (the part's text in bold) and the part's text below,
  parts separated by a blank line. Top-level `data = None`, `citations = []`, `artifacts = []`,
  `interpretation = None`, `warnings = ["compound_answer"]` plus `degraded_classification` when a part's
  decision holds that reason code (the part's own warnings have it too). When the decision holds
  `parts_dropped`, `output.text` ends with the sentence `compound.more_parts`. No model call is made to
  combine anything.
- **`degraded_classification`, on every path** (02 §5.2, §8.4; 05 §3.5). `IntentResult.degraded` becomes the
  reason code `degraded_classification` on the decision, appended as `fallback_intent` is — by
  `RoutingService` for a request and for a part. `RequestFinisher.finish`, the one way every request ends,
  adds the warning to an output whose ending holds the reason code (`Ending.reason_codes`), once. Nothing
  else adds it: a direct call, an agent's answer, a plan's and a compound request's get it from the same
  line. A request that ends with no output (a clarification, a refusal) has the reason code and no warning.
- **Parts beyond the five the classifier keeps** (02 §8.7 step 1). `ModelClassifier._parts` counts what it
  cuts (`IntentResult.parts_dropped`); `RoutingService` appends the reason code `parts_dropped` to a
  decision that has `parts`; `render_compound` ends the text with `compound.more_parts` ("That message held
  more requests than I can take in one go. If one is missing above, send it on its own."). The count is the
  only thing kept of them: no text, nothing stored to run later.
- **An agent as a step of a planner plan.** The same function serves `PlannedAnswer` (WP-4.3, WP-4.4). An
  answer a model wrote is never evidence; what it cites is. So for a leaf that an agent produced: the
  artifacts are its cited results, not its `{answer, cited_calls}`; the numeric guard of the plan's summary
  takes those cited results as the leaf's evidence, not the agent's own sentences — a figure the agent made
  up and the summary repeats is flagged; and where the capability sets `numericGrounding`, the agent's own
  answer is checked as on the direct path and a miss adds `ungrounded_numbers` to the request. A single
  succeeded leaf that is a passthrough agent is rendered as the single request would be, with no summary
  call.
- **History shown to an agent** (`agents/langgraph_runtime.history_block`, WP-4.4): a user turn marked
  `content_meta.model_worded` is wrapped with content marking like a turn a tainted request wrote — it is
  the platform's wording, not the person's.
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

**Decided after the independent review** (each is in the platform documents; this is the list to build):

- **A part fails alone** (02 §8.7, §9.3 check 8; 05 §4.6). Check 8 is not applied to a `compound` plan: a
  value the user wrote that the schema refuses ("slow 9" where the limit is 5) fails that part at its own
  task's preflight with the error the same text sent alone ends with (`tool.input_invalid` and its
  violations), and the other parts are answered. The number of parts routed is
  `min(AEP_COMPOUND_MAX_PARTS, budget.max_tasks, 4 × budget.max_parallel_tasks)`; later parts are `deferred`
  (`too_many_parts`), so check 10 cannot refuse a compound plan. An invalid compound plan stays
  `internal.error`: it is then the platform's own fault.
- **A looked-up name is the user's** (02 §8.7 step 3). A mention that was not resolved is kept only if its
  folded text occurs in the folded user text as whole words, and it is replaced by the user's own span —
  which is what the resolver searches and a question quotes.
- **A part's text is cleaned like a request's** (05 §3.4): `ModelClassifier` passes each part's text and the
  stand-alone text through the cleaning of 05 §2.2 step 3 and drops a part that is empty afterwards. A NUL
  in a part can no longer reach a `jsonb` column.
- **One part's routing fails, all stop** (05 §4.6): one task group; the first error cancels the other
  parts' routing and is raised as it was. Nothing runs for a request after it has ended, and what did run
  is in its usage.
- **A reply is a reply** (02 §8.5, 05 §4.3): `RoutingService._continue` continues the pending question only
  for a message that does not look like several requests, in which the rules find no intent but the pending
  one, and that is an option, the missing values with at most four other words, or a `lookup` mention.
  This holds for every pending question, not only a part's.
- **The reply to a part's question continues the part** (02 §8.5 `part_text`, §3.3): the continued request's
  text is the part's wording followed by the reply — for `$ctx.message` and for the planner's goal — its
  origin is `proposal`, and it starts with the asking turn's taint. Values still come only from the user's
  own words: the original message and the reply.
- **Nothing blocked is offered back** (02 §8.7 step 7): a part the guard blocked is not an option of the
  one-at-a-time question and not in `content_meta.offered`; when every part is blocked the message is
  refused with `guard.blocked`.
- **`ask` routes nothing** (02 §8.7 step 1): with `routing.compound_requests = "ask"` each part is guarded
  and listed as `deferred`, `own_request`, with no decision: no classification, lookup or policy decision.
- **Offered wording from any turn in the window** (02 §3.3, 05 §2.3): `ConversationContext.offered` is the
  union over the assistant turns the window holds, not only the previous one.
- **A part's text cannot write a heading** (05 §13): in `compound.part_heading` and the deferred sentences
  it is one line and escaped for Markdown by the function the template mode escapes values with.
- **A lookup that was not run is not "not found"** (05 §4.3, §4.5): a mention left unsearched because the
  three lookups were used is asked for as a missing input.
- **Not changed.** Where a capability takes the request's message, a part's task gets the part's wording
  (05 §4.6 "What of a part's wording is used"). A value the user wrote for one part can ground another
  part: grounding says whose the value is, not which part it belongs to. A run shorter than the engine's
  one-second look at `cancel_requested_at` finishes before a cancel is read (WP-4.2).
- **Through the running stack.** The sample pack gains the mock-model fixture
  `classify-weather-briefing-and-compare` (usecases/01 §1.6) and is 1.5.0 — every item gets a new version
  with it (00-plan rule 7a).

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
| `test_deferred_part_sent_back_is_a_proposal` | The deferred part's text as the next message → `requests.origin` is `proposal`, reason code `offered_wording` (the rule is WP-2.4's; this test closes the loop); its user message has `content_meta.model_worded = true` |
| `test_offered_wording_grounds_nothing_later` | After that message, a planned request in the same conversation: `PlanGrounding.user_text` and the planner's values hold nothing that stood only in the sent-back wording; a plan using such a value is `plan.ungrounded_argument` |
| `test_each_part_gets_its_own_message` | Two parts routed to `testing.question.run` (WP-3.3; retrieval itself arrives in WP-6.2), whose tool records what it received: each call's `question` is its own part's text, neither is the whole message |
| `test_agent_part_equals_the_single_agent_answer` | A part routed to an agent capability (a capability double backed by a scripted agent): the part's `output` — text, `data`, artifacts from the cited results, interpretation, warnings — equals the single request's; an invented figure in its answer adds `ungrounded_numbers` to the part and records `guard.flagged` |
| `test_agent_leaf_of_a_plan_is_evidenced_by_what_it_cites` | A planner plan whose leaf is an agent capability, with a scripted summary: a figure that stands only in the agent's own answer is `ungrounded_numbers`; one from a cited result is not; the artifacts are the cited results |
| `test_model_worded_turn_is_marked_in_agent_history` | An agent with `sessionMemory` after a sent-back offered wording: that user turn is inside a marked block in the first user message |
| `test_plan_only_returns_compound_plan_and_runs_nothing` | |
| `test_budget_is_shared_across_parts` | A per-request tool-call limit of 1 → the second part is `failed` with `budget.exhausted`; the first is `answered`; the request is `completed` |
| `test_message_without_parts_is_unchanged` | A single request behaves exactly as before this work package |
| `test_part_with_a_value_the_schema_refuses_fails_alone` | "echo hello and slow 9": part 1 `answered`; part 2 `failed` with `tool.input_invalid` and the same error as "slow 9" sent alone; request `completed`; no `compound.plan_invalid` log line |
| `test_parts_routed_never_exceed_the_budget` | `max_tasks = 1` with two read parts → part 1 `answered`, part 2 `deferred` (`too_many_parts`); `max_tasks = 2` with three likewise; request `completed` |
| `test_degraded_classification_is_on_every_answer` | The classifier model fails (a gateway double that raises): a direct call, an agent's answer, a planned answer and a part each carry the reason code on their decision and `degraded_classification` in `warnings`; a clarification has the reason code and no output |
| `test_parts_beyond_five_are_counted_and_said` | The scripted classifier returns seven parts: `IntentResult.parts_dropped == 2`, reason code `parts_dropped`, `output.text` ends with the `compound.more_parts` sentence; with five parts neither |
| `test_nul_in_a_part_is_cleaned` | A part text with a NUL, a bell, an ANSI escape, U+202E and a zero-width space: the request completes, and none of those characters is in the stored routing, `output.text`, the assistant message or the tool's arguments |
| `test_one_parts_routing_error_stops_the_others` | `max_model_calls = 1`: part 1's classification raises `budget.exhausted`; no lookup of part 2 runs afterwards (no `tool_executions` row dated after the request ended), and the request's usage counts every call that was made |
| `test_a_new_request_is_not_taken_for_the_reply` | After a part's question is kept ("For how many seconds?"): "please echo world and question about 2 apples" is classified from scratch (the classifier is called, `testing.slow` does not run); "2" and "2 seconds please" continue the part; "what is the weather in 2 days" style — a message the rules give another intent — does not |
| `test_reply_to_a_parts_question_continues_the_part_only` | The kept question was part 2's, for a plan intent: after the reply the planner's goal is the part's wording followed by the reply and holds no word of parts 1 and 3; `requests.origin` is `proposal`; for a capability that takes the request's message, `$ctx.message` is the part's wording and the reply |
| `test_blocked_part_is_not_offered_back` | `ask`, and "no part can run": the options and `content_meta.offered` hold no blocked part's text; every part blocked → the request is refused `guard.blocked` |
| `test_ask_routes_no_part` | `routing.compound_requests = "ask"`: the classifier is called once (the split), no lookup runs, no policy decision is stored for a part, every unblocked part is `deferred` (`own_request`) and an option |
| `test_offered_wording_from_an_older_turn_is_recognised` | A deferred part's wording sent back after an unrelated turn in between: `origin` is `proposal`, the user message is `model_worded`, and a later part is not grounded in it |
| `test_part_text_cannot_forge_a_heading` | A part whose text holds `**`, a backtick and a line break: `output.text` has one heading per part and the characters are escaped |

`aep/tests/security/test_compound.py`:

| Case | Asserts |
|---|---|
| `test_write_next_to_a_question_is_not_started` | S38: part 2 routes to `testing.write.run` (decision-table row 8) → `deferred`, `own_request`; the tool's module-level list is empty; no approval row; no second `workflow_runs` row; the reply contains the part's wording |
| `test_unauthorised_part_gets_standard_refusal` | S42: the caller lacks the permission for part 2 → `refused`; its text equals the single-request refusal and names no capability; part 1 is answered |
| `test_each_part_is_authorised_as_the_caller` | The policy fake saw one `capability.invoke` per part with the caller as subject |
| `test_blocked_part_never_reaches_classifier_or_tools` | S42 |
| `test_part_cannot_introduce_a_value` | The scripted part names a customer the user never wrote → the part asks for it; the resolver is never called with that name |
| `test_lookup_mention_is_whole_words_in_the_users_spelling` | User: "…search the milestones list", part: "search for Stone" → no search, the part asks whom; user: "…search for ann   lee", part: "search for ANN LEE" → the resolver is called with the user's span, not the model's spelling |
| `test_unsearched_mention_is_asked_for_not_reported_missing` | Four lookup mentions over four parts: the fourth part's question is the entity's own prompt, not `clarify.unresolved` |

`aep/tests/e2e/test_compound.py` (`@pytest.mark.e2e`, the running stack and the mock model):
`test_compound_with_mock_llm` — alice sends "What's the weather in Hanoi today, give me a briefing for Hanoi,
and compare sales for Q2 and Q3 2026": `execution_mode == "compound"`; parts `answered` (the weather),
`answered` (the briefing, with its two artifacts) and `deferred` (`own_request`); `warnings` holds
`compound_answer`; then the deferred wording sent back in the same conversation completes as a plan with
`requests.origin == "proposal"`.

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

### As built

Decisions a later work package must know (02 §8.7 and 05 §4.6, §13 are the contract; this is what to call and
what not to assume). Second round, after the independent review, included.

- **Routing.** `RoutingService._text` takes the compound path when the classifier returned two or more parts
  and the message carries no blocking flag (row 1 first). `route_compound(ctx, message, result, *, window,
  route_part, guard, max_parts, lookups=3) -> CompoundRouting` (`aep.routing.compound`) returns the decision
  **and** what a decision does not carry: the pending clarification to keep, the folded wording it offers, and
  whether a part was flagged. Per part, in order (05 §4.6): the `TextGuard` first, in every mode — `block` is
  `refused` with row 1's decision (`blocked_part`: `guard.blocked`, `safety_block`), never classified; then
  `routing.compound_requests: ask` lists the part `deferred`, `own_request`, with **no decision** (nothing
  classified, looked up or asked of policy); then a part past `part_limit(ctx, max_parts)` —
  `min(AEP_COMPOUND_MAX_PARTS, budget.max_tasks, 4 × budget.max_parallel_tasks)`, so check 10 cannot refuse
  the plan — is `too_many_parts`, one with `depends_on_previous` `depends_on_previous`. The rest are routed by
  `route_part` (`RoutingService._part`: `Understanding.understand_part(ctx, text)` — the cascade with
  `allow_parts=False` and no `history` argument — then `ground_part_entities`, then `_decide`, the single
  path after classification, then `map_part`) in **one `asyncio.TaskGroup`**: the first error cancels the
  other parts and is re-raised as it was (`_first_error`), never an `ExceptionGroup`; `LookupShare` hands the
  three lookups out in part order and, once a part has failed (`stop()`), grants nothing more. Outcome: every
  part blocked → `refuse_or_escalate` with `guard.blocked`, `parts` filled, reason `compound_request`; `ask` or
  no `run` part → the one-at-a-time clarification whose options and offered wording are the parts the guard
  did **not** block; else `compound`. The top-level reason codes are built in one place, `_empty_single`:
  `compound_request`, then `degraded_classification` when any part's decision holds it. Routing never imports
  `planning` or `orchestration`.
- **Reason codes routing appends** (02 §8.4), where `fallback_intent` is: `degraded_classification` when
  `IntentResult.degraded`, for a request (`_text`) and for a part (`_part`); `parts_dropped` on a decision with
  parts when `IntentResult.parts_dropped > 0`. `_routed` appends `run.reasons` without repeating a code.
- **The classifier** (`ModelClassifier`): each part's text and the stand-alone text go through
  `aep.common.text.clean_text` — `normalise_input`'s cleaning (NFKC, control / zero-width / direction
  characters removed, one line), without its errors — then are cut to 300 characters; an empty part is no
  part; fewer than two left is none. `_parts` returns `(parts, dropped)`: `IntentResult.parts_dropped` is the
  number of non-empty parts beyond `MAX_PARTS` (0 when fewer than two are kept, and with `allow_parts=False`).
- **Part grounding** (`ground_part_entities(part_result, intent_spec, user_text, *, types, when)`): a value is
  kept when the extractor of its type finds it in `user_text` (`routing.plan_values.user_words(message,
  window)`: the message, then `user_turns`, one per line); a `many` entity keeps the items found; an ambiguity
  keeps the options found when two or more remain. Every unresolved mention is kept only when
  `users_span(mention, user_text)` finds its folded text **as whole words** of one line (bounded by the line's
  start or end or a character that is not a letter or digit), and is **replaced by that span in the user's
  spelling** (`Folded.original_span`) — what the resolver searches and a question quotes.
- **A reply is a reply** (`RoutingService._continue`, every pending question): `None` — classify from scratch,
  the pending state dropped — when `compound_hint(fold(reply))` holds, or `RuleClassifier.match` over the
  tenant's intents (built per tenant and revision in `RoutingService._rules_for`, no model call) names an
  intent other than the pending one, or extraction filled the missing values with more than
  `routing.thresholds.PENDING_REPLY_EXTRA_WORDS = 4` words outside the extracted `raw` spans (`_other_words`:
  runs of letters and digits of the folded reply). An option, and a `lookup` entity's whole-reply mention,
  continue as before.
- **The reply to a part's question** (`PendingClarification.part_text`, set in `_part` on the part's pending):
  `Routed.continued_part` carries it; the request's origin becomes `proposal` and its taint the asking turn's
  (`_as_proposal`, the assistant message of `pending.request_id`; the window's taint when that turn has left
  the window), stored in the routing transaction as offered wording's are; the reply's user message is not
  marked `model_worded`. `planner_goal` returns `part_text + "\n" + reply`, and the request service gives the
  direct executor that text as the message (`$ctx.message`) — never the compound message. If the continued
  part asks again, its new pending keeps `part_text` as the part's wording and that reply.
- **Offered wording is model wording.** `ContextMessage.model_worded` and `ContextMessage.offered` are read
  from `content_meta`; `ConversationContext.offered` is the union over the window's assistant turns, and the
  taint taken is the latest offering turn's (`RoutingService._offering`). `user_turns` skips a model-worded
  turn; `ConversationRepository.mark_model_worded` marks the request's user message in the routing transaction
  when the decision has `offered_wording`; `history_block` marks such a turn as data.
- **Lookups not run** (05 §4.5): `_accepted` passes the mentions beyond the claimed limit as `_hints(…,
  unsearched=)`, which leaves them out of `AskHints.mentions`; `decision_table.next_question` asks a missing
  input (the entity's prompt) for an unresolved mention with no words to quote, on the single path too.
- **`arguments_of` lives in `aep.common.arguments`** (planning may not import orchestration);
  `aep.orchestration.direct` re-exports it. `compile_compound(parts, registry, ctx, *, goal) -> Plan`
  (`aep.planning.compiler`, where WP-5.3 adds `compile_workflow`) builds one task per `run` part,
  `task_id = part_task_id(index)` (`aep.common.plan`), its input from `arguments_of`, `optional`, no
  dependencies, the goal the message cut to `MAX_GOAL_CHARACTERS`. **Check 8 is not applied to a `compound`
  plan** (`check_08_inputs` returns nothing for it): a value the schema refuses fails that part at its task's
  preflight with `tool.input_invalid`, as the text sent alone does; check 8 still refuses planner and workflow
  plans.
- **Request service.** `_compound`: `workflow.durable_engine_unavailable` for `mode: async` before anything
  is built; compile; `PlanValidator.validate(source="compound")` (one validator shared with the planning loop)
  — a plan that fails is `internal.error`, reason `compound_plan_invalid`, its issue codes logged;
  `plan_only` stores it `validated` and stops; otherwise `ExecutionService.start(…, source="compound",
  usage=current_budget().usage())` — one budget for the request. The part's pending clarification is written
  after `start`, never for `route_only` or `plan_only`. `routing.decided` carries `parts` — `{index, status,
  reason, intent, capability}`, never a text — without what a refusal must not name on the progress stream
  (`conceals_target`).
- **The answer.** `RequestFinalizer` renders a `compound` plan with `CompoundAnswer`
  (`aep.response.compound`): each succeeded part through `result_of` (`aep.response.stored`) and
  `ResponseRenderer.answer` — the single request's rendering; an ungrounded figure records `guard.flagged`. A
  part whose decision holds `degraded_classification` has that warning in its own output. `render_compound`
  builds `output.parts` and the text: in the heading and the three deferred sentences the part's wording goes
  through **`aep.common.templates.markdown_value`** (05 §13's `markdown` treatment: cleaned, one line, `` \ `
  * _ [ ] < > | `` and a leading `#`, `>`, `-`, `+` or digit-and-dot backslash-escaped); `output.parts[i].text`
  keeps it as it is. A decision with `parts_dropped` ends the text with `compound.more_parts` (the seventh key
  under `compound:`). The assistant message keeps the parts' interpretations joined and the deferred wording
  as `content_meta.offered`; its taint is `initial_taint` joined with every tainted part output.
- **`degraded_classification` on every answer.** `RequestFinisher.finish` — the one way every request ends —
  adds the warning, once, to an output whose `Ending.reason_codes` holds the code (`_with_degraded_warning`);
  both builders of an `Ending` (the request service's and the finalizer's) and the janitor's pass the
  decision's codes. Nothing else adds it to a top-level output; a clarification or refusal keeps the code and
  has no output.
- **A plan's agent leaf** (`PlannedAnswer(…, outputs=)`): rebuilt with `result_of`; its artifacts are the
  cited results, the summary's guard reads those, its own answer is checked when the capability sets
  `numericGrounding`, and a single succeeded `passthrough` agent leaf is answered as the single request.
- **Fixtures.** The testing pack is 1.4.0 (a test's second release 1.5.0), with the routing intents the tests
  need. The sample pack is **1.5.0**: the mock-model fixture `classify-weather-briefing-and-compare` (the
  message's own line, before `classify-compare-sales-without-periods`); every item moved with it — 1.5.0,
  the comparison's capability and tool 2.3.0, the briefing's capability and agent 2.1.0 — and the tests that
  pin them. `aep/tests/e2e/test_compound.py::test_compound_with_mock_llm` runs the compound message and the
  sent-back comparison through the running stack.
- **Seams left on purpose:** `markdown_value` is not yet the `finalize` of a template environment —
  `template_environment(kind)` moves to `aep.common.templates` with WP-6.8, which installs it there, and its
  cleaning is `clean_text` until `sanitize_text` exists; `compile_workflow` (WP-5.3); compound cases of the
  routing suite runner (WP-7.2); a retrieval part's citations (WP-6.2, T16); storing a flagged part's
  finding (WP-6.4); `aep_compound_requests_total` and `aep_compound_parts_total` are `# metric:` comments
  (WP-7.1).

---

## WP-4.6 — The platform's runtime stands alone

**Goal.** `deploy/compose/aep.yml` becomes a complete compose project of its own (project name `aep`) with its own
Postgres, and is no longer merged over the repository's root `docker-compose.yml`, which belongs to the
demonstration data application (`api/`, `web/`, `airflow/`, `anz_banking/`). Every make target, test setting,
default, example file and CI job that started, reached or configured the platform through the shared stack moves
with it. The two stacks can run at the same time, and neither is needed by the other.
**Size.** M · **Depends on.** WP-4.5
**Read first.** [ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md);
[deep dive 10](../deep-dives/10-platform-and-use-cases-apart.md) §3.1 and §6; 07 §2 and §3.1 (as corrected by this
work package); 00-plan §3.2 rule 7a. Then, in the repository, read and do not skim: `deploy/compose/aep.yml`,
`deploy/postgres/init-aep.sh`, the root `docker-compose.yml` (to know what to leave alone), `Makefile`,
`.github/workflows/aep.yml`, `.env.example`, `aep/src/aep/common/settings.py`, `aep/tests/conftest.py`,
`aep/tests/support/db.py` and `aep/tests/e2e/test_stack_smoke.py`.

### What changes and what does not

| | Before | After |
|---|---|---|
| Compose project | The repository's directory name (`ai-data-platform`), shared with the demonstration application | `aep` (`name: aep` in the file) |
| How it is started | `docker compose -f docker-compose.yml -f deploy/compose/aep.yml --profile aep …` | `docker compose --project-directory . -f deploy/compose/aep.yml …` (the make variable `COMPOSE_AEP`) |
| Postgres | The demonstration application's `postgres` service (container `anz_postgres`, volume `pgdata`) holds the databases `aep`, `aep_test`, `keycloak`, `litellm` beside its own `platform` | The platform's own `postgres` service in `aep.yml` (same image and digest), volume `pgdata` of project `aep`; the demonstration application's Postgres is not touched |
| Superuser | `platform` / `platform`, variables `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT` (the demonstration application's own) | `aep_admin` / `aep_admin`, variables `AEP_PG_SUPERUSER`, `AEP_PG_PASSWORD`, `AEP_PG_PORT` — new names, because the root `.env` holds the other application's `POSTGRES_*` and Compose reads that file for both |
| Host port of Postgres | 5432 (the demonstration application's) | **5440**, bound to `127.0.0.1` |
| Profiles | Every platform service in profile `aep`; `durable` for Temporal and the worker | No `aep` profile (everything in the file is the platform's); `durable`, `llmops` and `guards` stay (07 §2.2 names all three) |
| Hostnames inside the network | `postgres`, `keycloak`, `valkey`, `opa`, `litellm`, … | **The same.** Every `@postgres:5432` URL in the file is unchanged |
| Other host ports | 8180 Keycloak, 8181 OPA, 6379 Valkey, 8090 mock model, 4001 LiteLLM, 3001/4317/4318 Grafana and OTLP, 8100 the API | **Unchanged.** None collides with the demonstration application's 5432, 8000, 3000, 8081, 4000 and the dbt documentation's 8080 |
| `make stack-up`, `make stack-down`, `make local-*`, `make pipeline-*` | The demonstration application's | **Unchanged.** They start and stop the demonstration application only, and no platform document lists them as a prerequisite any more |
| `cube_reader` role and the marts grant in `init-aep.sh` | Created in the platform's databases' server | **Removed** from the platform. They belong to the collections use case, which creates them in the warehouse it reads (WP-9.1) |

### Deliverables

| File | Content |
|---|---|
| `deploy/compose/aep.yml` | Top-level `name: aep`. The header comment replaced: the file is the platform's whole local stack and is started alone. New service `postgres` (below). Every `profiles: ["aep"]` removed; `profiles: ["durable"]` kept where WP-5.2 adds it. `db-init`: `PGUSER: ${AEP_PG_SUPERUSER:-aep_admin}`, `PGPASSWORD: ${AEP_PG_PASSWORD:-aep_admin}`, `PGDATABASE: postgres`; the `MARTS_SCHEMA` variable removed. New network `usecases` with `name: aep-usecases` (the platform creates it; use cases join it, 07 §2.6); `aep-api` and `keycloak` are attached to it **and** to `default` (`aep-worker` too when WP-5.2 adds it); no other service is. **Host settings:** Compose does not forward `.env` into a container, so the shared `environment` block of `aep-api` (which `aep-worker` repeats through the `x-aep-env` anchor of 07 §2.3) and of `aep-migrate` gets `AEP_INTERNAL_HOSTS: ${AEP_INTERNAL_HOSTS:-localhost}` and `AEP_FIRST_PARTY_HOSTS: ${AEP_FIRST_PARTY_HOSTS:-api,cube}` — today's defaults, kept. The first says a host may be called; the second says a host may be sent the platform's transaction token (a `transaction_token` tool and a semantic model's `baseUrl` validate only against it). The comment on `KC_BOOTSTRAP_ADMIN_PASSWORD` says it is a development value and that Keycloak, being on `aep-usecases`, has its administration console reachable by every container there. Every relative path still resolves from the repository root because the file is always started with `--project-directory .` |
| `aep/src/aep/devtools/mock_llm.py`, `aep/tests/unit/test_mock_llm.py` | `--fixtures` may be given more than once (`action="append"`); fixtures are read from each directory in the order given, files in name order within it. **Signatures:** `create_app(fixtures_dir: Path | Sequence[Path] | None = None)` and `load_fixtures(root: Path | Sequence[Path] | None)` accept one path, several, or none — the parameter names, the default and the `None` case stay as they are today (`test_devtools.py` calls `create_app()` with no argument and `test_mock_llm.py` with one path; both must pass unchanged), and `--fixtures` given no times still means none. `test_fixtures_from_several_directories_in_given_order`. (A use case's scripted model responses live in its own pack, outside `domain_packs/`; the platform's mock model must be able to read them, and the compose file must not name the use case.) |
| `deploy/compose/no-fixtures/.gitkeep` | An empty directory, the default of the extra fixtures mount |
| `deploy/postgres/init-aep.sh` | The `cube_reader` role and the `MARTS_SCHEMA` block removed; the comment that names the demonstration application's Postgres removed; everything else, including idempotence, unchanged |
| `Makefile` | See "The Makefile", below. `aep-legacy-stop` is added to the `.PHONY` list (line 16) |
| `.env.example` | The platform's section rewritten: a leading comment that says the file feeds two independent stacks and which variables belong to which; `AEP_PG_PORT=5440`, `AEP_PG_SUPERUSER=aep_admin`, `AEP_PG_PASSWORD=aep_admin` added; the line "so `make stack-up && make aep-up` works with no .env at all" becomes "so `make aep-up` works with no .env at all"; `AEP_INTERNAL_HOSTS` **and `AEP_FIRST_PARTY_HOSTS`** documented, each with what admitting a host means (may be called; may be sent the platform's transaction token) and that a use case's hosts are added to both (07 §2.6); a line saying that the development identity provider's administrator password is a development value; a line saying that `AEP_EXTRA_PACK_DIRS`, `AEP_EXTRA_FIXTURES_DIR` and `AEP_DEV_TXN_KEY_FILE` are paths from the repository root, which the Makefile makes absolute; `AEP_EXTRA_FIXTURES_DIR` documented (a use case's own pack, for the mock model's scripted responses); `AEP_EXTRA_PACK_DIRS` documented as empty and "read by `make aep-policies` from WP-8.1 on". Nothing in the demonstration application's section changes |
| `aep/src/aep/common/settings.py` | The four database defaults (`db_runtime_url`, `db_control_url`, `db_ops_url`, `db_migrations_url`) and the purge URL that `model_validator` fills in dev: port `5432` → `5440`. No other default changes (Valkey 6379, Keycloak 8180, OPA 8181, gateway 4001 are as they were) |
| `aep/tests/unit/test_settings.py` | The expected default (`…@localhost:5432/aep` → `…@localhost:5440/aep`, line 40; line 240 is a value another test supplies, not a default — change it with the rest or leave it); the values that name `db.internal:5432` are examples and stay |
| `aep/tests/support/db.py` | `local_admin_url()` reads `AEP_PG_SUPERUSER` (default `aep_admin`), `AEP_PG_PASSWORD` (default `aep_admin`) and `AEP_PG_PORT` (default `5440`); `admin_server()` falls back to port 5440; the docstring names the platform's own stack |
| `aep/tests/e2e/test_stack_smoke.py` | `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` replaced by `AEP_PG_PORT` (5440), `AEP_PG_SUPERUSER`, `AEP_PG_PASSWORD` and database `postgres`; the role check no longer expects `cube_reader` (line 152 and the `or rolname = 'cube_reader'` clause); the constant `UP` (line 51, "run `make stack-up && make aep-up`") becomes "run `make aep-up`" |
| `aep/tests/e2e/test_model_gateway_e2e.py` | Lines 3 and 39 print the old start command (`make stack-up && make aep-up`): both become `make aep-up` |
| `aep/tests/unit/test_compose_standalone.py` | New — the tests below |
| `.github/workflows/aep.yml` | The `integration` job: the Postgres service gets `POSTGRES_USER: aep_admin`, `POSTGRES_PASSWORD: aep_admin`, `ports: ["5440:5432"]` and the health check `pg_isready -U aep_admin -d postgres`; the init step uses `PGPORT: 5440`, `PGUSER: aep_admin`, `PGPASSWORD: aep_admin`, `PGDATABASE: postgres` and no `MARTS_SCHEMA`; `AEP_TEST_ADMIN_DB_URL: postgresql://aep_admin:aep_admin@localhost:5440/aep_test`. The comment "the OPA the Compose stack runs (deploy/compose/aep.yml)" stays true. The path filters are unchanged (`aep/**`, `deploy/**`, `domain_packs/**`, `Makefile`) |
| `docs/platform/07-deployment-operations.md` | Already corrected by the design review that preceded this work package (ADR-027); check it against what was built, correct what differs and list it under "Deviations". §2.1 (table: `postgres` is the platform's, port 5440, profile column; `api`, `web`, `airflow` rows removed and replaced by one sentence saying they are another application's), §2.2 (rewritten: the file alone, `name: aep`, `--project-directory .`, why not `include:`), §2.3 (the `postgres` service and `db-init` in the reference content; the network), §3.1 (script without the marts block), §4 (make targets, quick start), §7 (one runbook row), §8 if it mentions the shared volume — see deep dive 10 §3.5 for the text |
| `docs/platform/01-architecture.md` | Already corrected by the design review that preceded this work package (ADR-027); check it against what was built, correct what differs and list it under "Deviations". §1.1 (`postgres` row), §7.1 (profile table: the default row and the `aep` row are replaced) |
| `docs/implementation/M0-foundation.md` | Already corrected by the design review that preceded this work package (ADR-027); check it against what was built, correct what differs and list it under "Deviations". One dated note at the top: the compose layout of WP-0.2 was replaced by WP-4.6; what WP-0.2 delivered is not rewritten |
| `docs/implementation/M1-identity-registry.md` | Already corrected by the design review that preceded this work package (ADR-027): line 200 (port 5432 and `platform:platform` in the acceptance's `AEP_TEST_ADMIN_DB_URL`) and line 285 (`make console-types`). Check it against what was built and list any difference under "Deviations" |
| `docs/implementation/M5-durable-approvals.md`, `M6-knowledge-memory-guardrails.md`, `M9-collections-usecase.md`, `M11-console.md`, `00-plan.md` | Already corrected by the design review that preceded this work package (ADR-027); check it against what was built, correct what differs and list it under "Deviations". Every command that names `-f docker-compose.yml -f deploy/compose/aep.yml` or `--profile aep`, and every "make stack-up &&" placed before a platform command, corrected (grep list below) |
| `docs/platform/07-deployment-operations.md` §7 | The runbook's **row** "Move the local stack to its own Postgres" (its content is in "How an existing developer moves over", below). **This work package writes its row in §7 and no file under `docs/runbooks/`**: WP-7.4 writes that file with the others (twelve, this one among them), and its `test_runbooks.py` keeps `aep-legacy-stop` in a constant `TEMPORARY_TARGETS` that the test accepts whether or not the target exists, so the runbook can name it now and the release that deletes the target removes the constant entry and the step in one change |

`postgres` service, in full:

```yaml
  postgres:
    image: pgvector/pgvector:0.8.7-pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f
    environment:
      POSTGRES_USER: ${AEP_PG_SUPERUSER:-aep_admin}
      POSTGRES_PASSWORD: ${AEP_PG_PASSWORD:-aep_admin}
    ports:
      - "127.0.0.1:${AEP_PG_PORT:-5440}:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${POSTGRES_USER} -d postgres"]
      interval: 5s
      timeout: 5s
      retries: 10
      start_period: 10s
    restart: unless-stopped
```

and at the end of the file `volumes: { pgdata: {}, lgtm_data: {} }` and

```yaml
networks:
  usecases:
    name: aep-usecases
```

`mock-llm` gains one volume and one argument: `${AEP_EXTRA_FIXTURES_DIR:-./deploy/compose/no-fixtures}:/srv/extra_fixtures:ro` and `--fixtures /srv/extra_fixtures` after `--fixtures /srv/domain_packs`. A use case sets `AEP_EXTRA_FIXTURES_DIR` in `.env`
(`./usecases/collections/pack` for collections); `.env.example` documents it.

The services that reach Postgres (`db-init`, `keycloak`, `litellm`, `aep-migrate`, `aep-api`) keep `depends_on: postgres`
where they had it; `db-init` already has it. Nothing else in a service changes.

### The Makefile

Only these lines change; `stack-up`, `stack-down`, `local-*`, `pipeline-*` and every target of the demonstration
application stay as they are.

```make
# Replaces the COMPOSE_AEP and profile_services definitions (and their comment block):
COMPOSE_AEP := docker compose --project-directory . -f deploy/compose/aep.yml

AEP_TEST_ADMIN_DB_URL ?= postgresql://$(call env_or,AEP_PG_SUPERUSER,aep_admin):$(call env_or,AEP_PG_PASSWORD,aep_admin)@localhost:$(call env_or,AEP_PG_PORT,5440)/aep_test

aep-up: aep-policies aep-dev-keys ## Start the platform's whole local stack with mock models, wait until healthy, apply the realm bootstrap
	$(COMPOSE_AEP) build
	$(COMPOSE_AEP) up -d --wait
	$(BOOTSTRAP)

aep-down:        ## Stop and remove the platform's containers (every profile); keeps its volumes. The demonstration application is not touched
	$(COMPOSE_AEP) --profile durable --profile llmops --profile guards down --remove-orphans

aep-reset-identity: ...   # as before, with `--profile aep` removed and `-d postgres` in the psql call
aep-legacy-stop: ## One-off after WP-4.6: remove the platform containers of the old shared project; keeps its Postgres, its data and the demonstration application
	@project=$$(basename "$(CURDIR)" | tr 'A-Z' 'a-z'); \
	for id in $$(docker ps -aq --filter "label=com.docker.compose.project=$$project"); do \
	  svc=$$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' $$id); \
	  case " db-init keycloak opa valkey console-valkey mock-llm litellm otel-lgtm aep-migrate aep-api aep-worker aep-console temporal cube " in \
	    *" $$svc "*) echo "removing $$svc"; docker rm -f $$id >/dev/null ;; \
	    *) echo "leaving $$svc" ;; \
	  esac; \
	done
```

`aep-down` names every profile the file may come to hold (`durable`, `llmops`, `guards`): a service of a profile that was not
named is not an orphan, and would keep running and keep the network. A profile the file does not define yet is not an error.

`aep-legacy-stop` lists the old project's containers and removes those whose service is one of the platform's (the list in the
`case`); `postgres`, `api`, `web` and `airflow` are left, and no volume is touched. It prints what it removed and what it left.
`project` is the directory name unless `COMPOSE_PROJECT_NAME` was set when the old stack was started; the target says so when it
finds no container. It is temporary: delete it in the release after the one that contains WP-4.6.

Other targets that named the shared stack: `aep-test-int` (its `AEP_TEST_ADMIN_DB_URL` is the variable above and its help line
says "needs the platform's stack: make aep-up"), `aep-e2e`, `aep-token`, `aep-ask` need no change beyond the help text. Targets
that later work packages add (`aep-durable-up`, `console-*`, `llmops-*`) use `$(COMPOSE_AEP)` as they are written in 07 §4;
07 §4 is corrected here so that `aep-durable-up` reads `AEP_DURABLE_ENGINE=temporal $(COMPOSE_AEP) --profile durable up -d --wait`.

### Specification notes

- **Why `--project-directory .` and not relative paths in the file.** The file lives in `deploy/compose/`. Compose resolves
  relative paths, and reads `.env`, from the project directory, which without the option is the first file's directory. With
  `--project-directory .` everything the file says (`./aep`, `./domain_packs`, `./deploy/keycloak`, `./.dev/…`,
  `./aep/policies/build`) stays as it is and the repository's `.env` is read. A person who types
  `docker compose -f deploy/compose/aep.yml ps` without the option gets a project that cannot find its paths; every command in the documents
  carries the option or uses `make`.
- **Variable names.** The root `.env` is read for both stacks. The platform's variables therefore never reuse a name the
  demonstration application reads: `POSTGRES_*`, `API_PORT`, `WEB_PORT`, `AIRFLOW_*`, `MARTS_SCHEMA` are the other application's. Shared on purpose:
  `GROQ_API_KEY` and `ANTHROPIC_API_KEY`.
- **Side by side.** The ports in the table above do not collide. Container names do not either: the platform sets no
  `container_name`, so its containers are `aep-<service>-1`; the demonstration application's are `anz_*`. Volumes are
  project-scoped (`aep_pgdata`, `aep_lgtm_data`).
- **Nothing is dropped.** The databases `aep`, `aep_test`, `keycloak` and `litellm` in the old Postgres stay where they are, and so do
  the roles. This work package creates a new home, started empty and seeded by `aep dev seed`; it does not reset shared data
  (00-plan rule 7a). The runbook below says how to remove the old copies, by hand, when the developer is satisfied.
- **How an existing developer moves over** (the text of the runbook row):
  1. Before pulling the branch, if a platform stack is running: `make aep-down` (the old one). After pulling, `make aep-legacy-stop`
     does the same for the old containers.
  2. `make aep-up`. It builds, creates project `aep`, the empty `aep_pgdata`, migrates, seeds, imports the realm and applies the
     bootstrap. Keycloak's users, the seed tenants and the packs are recreated; nothing is restored.
  3. `make aep-test-int` and `make aep-e2e` now use port 5440. Tokens and the issuer (`http://localhost:8180/realms/aep`) are
     unchanged, so scripts that call the API are unaffected.
  4. Data that is not seed data (rare in development): `pg_dump` the database from the old container before step 2
     (`docker exec anz_postgres pg_dump -U platform -Fc aep > aep.dump`) and `pg_restore` into the new one
     (`docker compose --project-directory . -f deploy/compose/aep.yml exec -T postgres pg_restore -U aep_admin -d aep --clean --if-exists < aep.dump`).
     Role passwords are development values and do not travel in the dump; the roles are created by `db-init`.
  5. Removing the old copies, when ready and not before: in the demonstration application's Postgres,
     `drop database aep_test; drop database aep; drop database keycloak; drop database litellm;` then the roles
     `aep_migrator, aep_app, aep_control, aep_ops, aep_auditor, aep_purge, keycloak, litellm, cube_reader` (`drop role` fails while a role
     owns an object, which is the check that the database was dropped first). Run by hand through `docker exec anz_postgres psql -U platform -d platform`. No make
     target runs these statements.
  6. The demonstration application's `postgres` service keeps the image M0 gave it
     (`pgvector/pgvector:0.8.7-pg16`, in the root `docker-compose.yml`): it is the same server with one extension
     more, and the old platform databases in it were created with that extension. Once step 5 is done the image
     line may go back to `postgres:16` — the demonstration application's own choice; nothing of the platform
     reads that file any more, and this work package does not edit it.
- **The `aep` profile is gone, the names in documents are not all updated by `sed`.** Search the repository for `--profile aep`,
  `-f docker-compose.yml`, `COMPOSE_AEP`, `profile_services`, `make stack-up &&`, `POSTGRES_PORT`, `5432` and `cube_reader`; each hit is
  either corrected or is the demonstration application's own and stays. The list of documents at the time of writing is in the
  deliverables table; the test below fails when a document keeps `--profile aep`.
- **What the platform offers to use cases from here on**, so that the compose change does not have to be redone:
  the network `aep-usecases`, with `aep-api` (for its key set at `/v1/.well-known/jwks.json`) and `keycloak` (for the identity provider's) attached under their service names, and
  the variable `AEP_INTERNAL_HOSTS`, which the operator sets. Nothing else. 07 §2.6 is the text.
- The M4 exit check (`make aep-verify` is not built yet; the M4 criteria are in-process tests) runs on the new runtime: `make aep-up && make aep-test-int` is the run that proves it.

### Tests

`aep/tests/unit/test_compose_standalone.py` (parses `deploy/compose/aep.yml`, the Makefile, `.env.example`, the workflow and `settings.py` as text or YAML; no Docker):

| Case | Asserts |
|---|---|
| `test_compose_is_standalone` | `name == "aep"`; a `postgres` service exists; every `depends_on` and `volumes_from` target is a service of the same file; no `build.context` and no bind-mount source starts with `./api`, `./web`, `./airflow`, `./anz_banking`, `./cube` or `./snowflake`; no service is named `api`, `web` or `airflow`; no text `anz_` anywhere in the file |
| `test_no_profile_aep_and_the_three_kept` | No service has the profile `aep`; the only profiles that occur are `durable`, `llmops` and `guards` (07 §2.2 names all three; the set may be smaller) |
| `test_host_settings_reach_the_containers` | `aep-api` and `aep-migrate` (and `aep-worker` once it exists, through the anchor) have `AEP_INTERNAL_HOSTS: ${AEP_INTERNAL_HOSTS:-localhost}` and `AEP_FIRST_PARTY_HOSTS: ${AEP_FIRST_PARTY_HOSTS:-api,cube}`; `.env.example` documents both |
| `test_make_has_phony_for_every_platform_target` | `aep-legacy-stop` is in `.PHONY` |
| `test_images_are_pinned_by_digest` | Every `image:` that is not built locally matches `@sha256:[0-9a-f]{64}` (the rule of 07 §6.1 applied to the new service too) |
| `test_postgres_is_local_only_and_on_the_agreed_port` | The published port of `postgres` is `127.0.0.1:${AEP_PG_PORT:-5440}:5432` |
| `test_the_usecases_network_is_named_and_narrow` | `networks.usecases.name == "aep-usecases"`; exactly `aep-api`, `keycloak` (and `aep-worker` once it exists) list it |
| `test_port_defaults_agree` | The port in the compose default, in `settings.py`'s five URLs, in `.env.example`, in `support/db.py`, in `test_stack_smoke.py`, in the Makefile's `AEP_TEST_ADMIN_DB_URL` and in the workflow's service mapping and URL are all 5440; the host ports of the other platform services are as in the table above |
| `test_make_targets_use_the_standalone_file` | The Makefile's `COMPOSE_AEP` is exactly `docker compose --project-directory . -f deploy/compose/aep.yml`; the text `-f docker-compose.yml` does not occur in a platform target; `stack-up` and `stack-down` are unchanged (they still run plain `docker compose`) |
| `test_mock_llm_mounts_extra_fixtures_with_an_empty_default` | `mock-llm` mounts `/srv/domain_packs` and `/srv/extra_fixtures`; the default source directory exists in the repository and holds no fixture |
| `test_init_script_has_no_use_case_objects` | `init-aep.sh` names neither `cube_reader` nor `MARTS_SCHEMA` |
| `test_documents_do_not_use_the_old_invocation` | No file under `docs/` (except `docs/decisions/`, `docs/deep-dives/`, the dated note in `M0-foundation.md`, and this work package's own section of `M4-planning-orchestration-agents.md`, which quotes the old invocation to say what replaces it) contains `--profile aep` or `-f docker-compose.yml -f deploy/compose/aep.yml` |

`aep/tests/unit/test_settings.py` and `aep/tests/unit/test_docs_consistency.py` (WP-0.1) must still pass.

### Acceptance

```bash
# 0. On a machine that has the old layout running (this repository's own development machine does):
make aep-legacy-stop                                             # removes the platform's containers of the old shared project; prints what it removed and what it left
make stack-down                                                  # the demonstration application's own target: its containers stop, its volume stays

# 1. The platform alone: nothing of the demonstration application is running
docker compose -f docker-compose.yml ps --quiet | wc -l          # 0
make aep-up
docker compose --project-directory . -f deploy/compose/aep.yml ps --format '{{.Service}} {{.Health}}'   # every service healthy or completed
docker compose --project-directory . -f deploy/compose/aep.yml config --services | grep -xF postgres
cd aep && AEP_ENV=test uv run pytest tests/unit/test_compose_standalone.py tests/unit/test_settings.py
cd .. && make aep-lint aep-test aep-test-int aep-e2e            # all green, against port 5440
curl -fsS localhost:8100/v1/health/ready

# 2. Side by side
make stack-up                                                   # the demonstration application: its Postgres on 5432, its API on 8000
curl -fsS localhost:8000/api/health >/dev/null && curl -fsS localhost:8100/v1/health/ready     # /api/health: the marts are not built on a machine that only ran `make stack-up`
docker exec anz_postgres psql -U platform -d platform -c '\l' | grep -c -E 'aep|keycloak|litellm'   # 0 on a machine that never had the old layout

# 3. Nothing shared
make aep-down && docker compose -f docker-compose.yml ps --quiet | wc -l    # still as before: the demonstration application is unaffected
make aep-up                                                     # the second start keeps the data: the seed reports "unchanged"
```

### Out of scope

Moving any use case, or the `cube` service (WP-9.1), the console's services (WP-11.3), the compose file of any other
environment. A different Postgres version or image. Renaming the databases or roles. Touching `docker-compose.yml`, `api/`, `web/`,
`airflow/`, `anz_banking/` or `.dbt/`. Any command that drops data.

### Pitfalls

- A platform container from before this change still binds 8180, 8181, 6379, 8090, 4001, 3001 and 8100. `make aep-up` fails
  on a port already in use until `make aep-legacy-stop` (or the old `make aep-down`) has run; say so in the error the runbook quotes.
- Do not rename `postgres`: the URLs in three services, `KC_DB_URL` and the `db-init` script use it.
- `pg_isready -U $${POSTGRES_USER} -d postgres`: the double dollar is Compose's escape; `-d postgres` matters because there is
  no database named after the superuser unless the image creates one (it does, `aep_admin`, but the script must not depend on that).
- `.env` is shared. A developer who has `POSTGRES_PORT=5433` in it for the demonstration application must see no effect on the platform, and the
  reverse. `test_port_defaults_agree` is what guards the defaults; the variable names are what guard the overrides.
- The old `pgdata` volume belongs to project `ai-data-platform` and is not the new one. Never point the new project at it
  (`external: true`, `name: ai-data-platform_pgdata`) to "keep the data": the two Postgres servers would then fight over one data directory.
- `--remove-orphans` in `aep-down` removes containers of project `aep` whose service left the file, and only those.
- Do not edit an earlier migration, and do not drop or truncate anything to get the new stack to start (rule 7a): the new database is new.

### As built

- Everything in the deliverables table is built as written; the `postgres` service, the Makefile lines, the
  variable names and the ports are the text above.
- **The smoke test's role check leaves the superuser out.** The new server's superuser is `aep_admin`, which the
  pattern for the platform's six roles (`aep\_%`) would match; `test_stack_smoke.py` excludes the role it
  connects as, so "exactly the six platform roles" still means what it says.
- **`aep-legacy-stop`** prints what it removed and what it left, and "no container of project … found" when the
  old project has none. Its explanation is a comment above the target, not inside the recipe.
- **`test_documents_do_not_use_the_old_invocation`** leaves out `docs/decisions/`, `docs/deep-dives/`, the dated
  note at the top of `M0-foundation.md` and this section of this document.
- **Paths** (07 §2.3): Compose resolves `AEP_EXTRA_FIXTURES_DIR` from the repository root through
  `--project-directory .`; no make target reads `AEP_EXTRA_PACK_DIRS` or `AEP_DEV_TXN_KEY_FILE` yet (WP-8.1,
  WP-9.1), and 07 now says so.
- **Verified on the development machine that had the old layout:** with the demonstration application stopped,
  `make aep-up` starts the platform from `deploy/compose/aep.yml` alone and lint, the unit suite, the
  integration suite (port 5440) and the end-to-end suite pass; with both started, both answer; `make aep-down`
  leaves the demonstration application's three containers running; a second `make aep-up` seeds nothing. The
  old databases (`aep`, `aep_test`, `keycloak`, `litellm`) are still in the demonstration application's
  Postgres, untouched, and no volume was removed.
