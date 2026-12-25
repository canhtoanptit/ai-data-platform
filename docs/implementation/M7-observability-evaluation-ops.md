# M7 — Observability, Evaluation and Operations

**Outcome.** One trace follows a request from ingress to answer. Quality is measured per component and gates
releases. Cost is attributed and capped per tenant. Operators can stop a capability in seconds and have a
runbook for each failure that matters.

**Exit criteria** (specification, milestone 7):

- A single request is traceable through routing, planning, tool calls and response —
  `test_single_trace_spans_request`.
- No sensitive content reaches logs, spans or metric labels — `test_no_sensitive_content_in_telemetry`.
- Evaluation suites run in CI and a failed gate fails the build — `make aep-eval`.
- A tenant over budget is refused before a model is called — `test_tenant_over_budget_is_refused`.
- A suspended capability stops resolving within five seconds — `test_suspend_capability_takes_effect`.
- The separation of tenants is checked on the running system, and the checks fail when a control is removed —
  `test_isolation_checks_fail_when_a_control_is_removed` (scenario S73).
- Who can do what in a tenant can be reported, explained and reviewed, and a policy change can be replayed
  over real decisions — `test_access_report.py`, `test_policy_replay.py` (scenario S76).
- A tenant can be created by a checked procedure and removed, with a report of what was and was not deleted —
  `test_tenant_lifecycle.py` (scenario S75).

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-7.1 — Telemetry

**Goal.** Traces, metrics and logs with the names fixed in the contracts, content off by default.
**Size.** L · **Depends on.** WP-4.3, WP-4.4, WP-4.5, WP-5.2, WP-5.6, WP-5.7, WP-5.8, WP-6.2, WP-6.5, WP-6.7
**Read first.** 06 §1–§5, §8; 02 §17; 04 §9.2; [ADR-013](../decisions/ADR-013-observability.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | The package set of 06 §2.1, pinned as a set, plus `opentelemetry-exporter-prometheus` at the matching contrib version |
| `aep/src/aep/observability/tracing.py` | `setup(settings)`; `span(name, ctx, **attributes)`; `temporal_interceptors()`; `current_trace_id()` |
| `aep/src/aep/observability/genai.py` | Every GenAI attribute and span name as a constant; `model_span(...)`, `agent_span(...)`, `tool_span(...)` |
| `aep/src/aep/observability/attributes.py` | `platform_attributes(ctx) -> dict` (02 §17.2); `capture_content(ctx) -> bool` |
| `aep/src/aep/observability/metrics.py` | One instrument per row of 02 §17.3, with typed `record_*` helpers that accept only the allowed labels. The in-process counters that earlier work packages increment through `aep/observability/counters.py` (WP-0.3) — `aep_subject_locks_total`, `aep_cache_tenant_mismatch_total`, `aep_ratelimit_failopen_total` among them — are exported here as the metrics of the same name: `counters.inc` becomes a call to the instrument, and the tests that read `counters.value` keep working |
| `aep/src/aep/observability/logging.py` | Bind `trace_id` and `span_id` on every line |
| `aep/src/aep/api/middleware.py` | Real `trace_id` on the context; `traceparent` and `X-Request-Id` response headers |
| `aep/src/aep/api/metrics_app.py` | The Prometheus endpoint on the internal listener (`AEP_METRICS_PORT`) |
| Instrumented modules | The span of each row of 02 §17.1, in the module that row names |
| `aep/src/aep/tools/egress.py` | Remove `traceparent`, `tracestate` and `baggage` for hosts outside `AEP_FIRST_PARTY_HOSTS` |
| `aep/src/aep/worker/__main__.py`, `orchestration/temporal_engine.py` | Pass `temporal_interceptors()` to `connect(...)` |
| `deploy/grafana/dashboards/*.json` | The nine dashboards of 06 §8, Guards among them — a dashboard is queries over metric names, so it does not wait for the work packages of milestone 6 that emit them |
| `Makefile` | `aep-dashboards` |

### Specification notes

- **Setup** exactly as 06 §2.1: one `TracerProvider`, `BatchSpanProcessor`, OTLP/HTTP exporter; FastAPI, httpx
  and SQLAlchemy instrumentation; a `MeterProvider` with a 15-second OTLP reader and the Prometheus reader.
  With `AEP_OTEL_ENABLED=false`, install no-op providers — instrumentation calls stay in place.
- **No LLM auto-instrumentation.** Model, agent and tool spans are created by the three helper functions in
  `genai.py`, called from the model gateway, the agent runtime and the tool gateway.
- **Attributes.** Every platform span gets `platform_attributes(ctx)`. `aep.subject.ref` is the pseudonymous
  reference; `subject_id`, username and e-mail are never attributes. On error: span status `ERROR` and
  `aep.error.code`; the exception message is recorded only for `PlatformError` (whose messages are safe).
- **Content.** `capture_content(ctx)` is true only when `AEP_CONTENT_CAPTURE=full` **and** the tenant's
  `content_capture` is `full`. Only then are the five content attributes of 02 §17.2 set, after `redact()`.
- **Langfuse grouping attributes** (06 §5.2) are set on every platform span; they cost nothing when Langfuse
  is absent.
- **Metrics.** The helpers take enums or registry ids, never free strings, so an unbounded label cannot be
  passed by accident. Histogram buckets as 06 §3. The four `aep_semantic_*` instruments are recorded in
  `aep.semantic.service` at the places WP-6.5 marked with `# metric:` comments. The seven `aep_knowledge_*`
  instruments (02 §17.3) are recorded likewise: five from the `AnswerTrace` in `aep.knowledge.answerer`
  (WP-6.2), the documents gauge in `aep.knowledge.ingest` (WP-6.1) and the synchronisation-age gauge in
  WP-6.7's `sync` and worker tick. Add the three knowledge alerts of 06 §8 to the alert rules. The multi-step
  instruments are recorded the same way: `aep_planner_outcomes_total` and the `source` label of
  `aep_plan_validations_total` in `aep.planning.planner` (WP-4.3); `aep_agent_runs_total`, `aep_agent_steps`
  and `aep_agent_duplicate_calls_total` in the agent runtime (WP-4.4); `aep_compound_requests_total` and
  `aep_compound_parts_total` in `aep.routing.compound` and `aep.response.compound` (WP-4.5). Add their panels
  to the Workflows dashboard and the two alerts of 06 §8 (planner plans rejected or declined; agent runs
  ending `forced_final` or `no_progress`). The governed-action instruments likewise, at the `# metric:`
  comments of milestone 5: `aep_approvals_total` (now with `capability`), `aep_approval_wait_seconds` and
  `aep_approval_review_seconds` in `aep.approvals.service` (WP-5.1) — the review histogram needs buckets from
  1 second (1, 2, 5, 10, 30, 60, 300, 1800), not the request buckets; `aep_confirmations_total` (WP-5.5);
  `aep_tool_unknown_outcomes_total` and the gauge `aep_tool_unknown_outcomes_open` (WP-3.2, WP-5.6);
  `aep_notifications_total` and `aep_approval_escalations_total` (WP-5.7); `aep_proposals_total` (WP-5.8). Add
  their panels to the Governance dashboard (06 §8) and the four alerts: an unknown outcome still open after
  five minutes (page), notifications failing, approvals decided within five seconds at volume, approvals
  expiring unanswered. The guard instruments of 02 §17.3 (`aep_guard_*`, `aep_taint_*`,
  `aep_knowledge_quarantined`) are registered by the work packages that emit them (WP-6.4, WP-6.9, WP-6.10,
  WP-6.11); their dashboard is built here with the others and their alerts in WP-7.4. This work package
  also widens the labels of
  `aep_guard_findings_total` to those of 02 §17.3 if WP-6.4 has not. The identity and administration
  instruments are recorded here too, where the earlier work packages do the thing being counted:
  `aep_auth_denied_total` in `api/deps.py` at each refusal of 05 §2.1 (WP-1.1);
  `aep_admin_changes_total` in `ChangeService` and `aep_subject_locks_total` in `LockService` (WP-1.5);
  `aep_cache_tenant_mismatch_total` in `TenantCache` (WP-2.1, if it is not already counted there);
  `aep_workflows_refused_total` in `TemporalEngine.start` (WP-5.2). Ten are set by work packages that come
  after this one. Every one is created here as an instrument — one per row of 02 §17.3, the four rows added
  for the budget, reconciliation, audit-chain and MCP-descriptor signals among them — and the later work
  package only records it, at a `# metric:` comment: `aep_tenant_budget_used_ratio` and
  `aep_cost_reconciliation_drift_ratio` (WP-7.3), `aep_audit_chain_ok` (WP-7.4),
  `aep_admin_changes_pending` and `aep_admin_changes_oldest_pending_seconds` (the job of WP-7.6),
  `aep_tenants` (WP-7.7), the three isolation gauges `aep_isolation_check_ok`,
  `aep_isolation_tables_not_exercised` and `aep_isolation_check_last_run_timestamp_seconds` (WP-7.8), and
  `aep_mcp_descriptor_mismatch_total` (WP-8.3). Their panels on the Governance dashboard are built here.
- **Logs.** Nothing new is logged; lines gain trace correlation. Re-check every `log.` call added since M0
  against rule 15 of the plan.
- **Dashboards.** Built only on `aep_*` metrics. Each file carries a stable `uid`. `make aep-dashboards` posts
  them to the local Grafana API and is idempotent.

### Tests

`aep/tests/integration/test_tracing.py` (`InMemorySpanExporter`; real Postgres and OPA; `FakeModelGateway`):

| Case | Asserts |
|---|---|
| `test_single_trace_spans_request` | The planned comparison request produces **one** trace id containing, correctly nested: the server span, `aep.context.build`, `aep.intent.classify`, `aep.route.select`, `aep.policy.evaluate`, `aep.plan.generate`, `chat high-accuracy-planner`, `aep.plan.validate`, `aep.workflow.run`, three `aep.task.execute` each with `aep.capability.invoke` and `execute_tool …`, and `aep.respond` |
| `test_trace_id_in_result_and_headers` | `RequestResult.trace_id` equals the server span's trace id; `traceparent` returned |
| `test_incoming_traceparent_is_continued` | |
| `test_platform_attributes_on_every_platform_span` | |
| `test_genai_attributes_on_model_agent_and_tool_spans` | Profile as request model, provider model as response model, token counts |
| `test_no_content_attributes_by_default` | |
| `test_content_needs_platform_and_tenant_consent_and_is_redacted` | The four combinations |
| `test_subject_id_is_never_an_attribute` | |
| `test_error_sets_status_and_code` | |
| `test_trace_crosses_api_and_worker` | Local Temporal test server: activity spans share the request's trace id |
| `test_traceparent_not_sent_to_third_party_host` · `test_traceparent_sent_to_first_party_host` | |
| `test_no_sensitive_content_in_telemetry` | Distinct sentinel strings placed in the user text, a tool argument, a tool output, a retrieved chunk, a model reply and a bearer token; after a full request none occurs in any captured log line, span attribute, span event or metric label |

`aep/tests/integration/test_metrics.py` (`InMemoryMetricReader`): `test_request_counter_and_duration`;
`test_stage_durations_recorded_for_each_stage`; `test_tool_execution_and_retry_counters`;
`test_model_tokens_and_cost`; `test_policy_decisions_by_reason`; `test_guard_findings`;
`test_labels_are_only_the_documented_ones` (iterate every exported data point; fail on an unknown label key or
on a value that looks like a ULID, an e-mail address or free text).

`aep/tests/unit/test_dashboards.py`: every dashboard file is valid JSON, has a `uid`, and every metric it
queries exists in `observability/metrics.py`.

`aep/tests/e2e/test_observability_e2e.py`: after one request, the trace is retrievable from the local backend
by its id (through Grafana's Tempo data source), and `aep_requests_total` is non-zero in Prometheus.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/integration/test_tracing.py tests/integration/test_metrics.py \
  tests/unit/test_dashboards.py
make aep-up && make aep-dashboards
make aep-ask Q="Compare sales for Q2 and Q3" USER=alice | python -c "import json,sys; print(json.load(sys.stdin)['trace_id'])"
# open http://localhost:3001 → Explore → Tempo → paste the id: the span tree of 06 §2.2
cd aep && uv run pytest -m e2e tests/e2e/test_observability_e2e.py
```

### Out of scope

Tail sampling and production collector topology (WP-10.2), Langfuse itself (WP-10.3), alert routing.

### Pitfalls

- The OpenTelemetry packages must be upgraded together; a mixed set fails to resolve.
- Span attribute values must be primitives or lists of primitives. Serialise nothing larger than an id.
- The GenAI convention is still moving. Use the constants in `genai.py` everywhere; a literal `"gen_ai.…"`
  string outside that file fails a unit test you should add.
- Never use a request id, a subject or an error message as a metric label.

---

## WP-7.2 — Evaluation

**Goal.** Suites that measure each component, run deterministically in CI, record what they ran against, and
gate releases.
**Size.** L · **Depends on.** WP-4.3, WP-4.4, WP-4.5, WP-5.3, WP-6.2, WP-6.6
**Read first.** 06 §6 (all, including the multi-step metrics and "Repeated runs"); 08 §8.4, §12 (rules SF14,
K10, K11); 03 §11 (`evaluation_runs`); 05 §12.4; 02 §14.4, §14.7, §5.1 (`plan_only`), §8.7.

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0010_evals.py` | `evals.evaluation_runs` |
| `aep/src/aep/models/fixtures.py` | `FixtureSet.load(dirs)`, `.match(messages)` — moved out of `devtools/mock_llm.py`, which now imports it |
| `aep/src/aep/models/fake.py` | `FixtureModelGateway` — answers from the same fixture files, in process |
| `aep/src/aep/evaluation/models.py` | `SuiteSpec`, one case model per suite type, `MetricValue`, `GateResult`, `RunReport` |
| `aep/src/aep/evaluation/datasets.py` | JSONL loading with per-type validation and line-numbered errors — built on `evaluation/cases.py` (WP-6.6), which already holds the `retrieval` and `grounding` case models |
| `aep/src/aep/evaluation/personas.py` | Exists since WP-6.5 (the development users of 04 §2.4 as `Principal`s); used here for `as_user` — extend only if a suite needs a user it lacks |
| `aep/src/aep/evaluation/egress.py` | `EgressRecorder`: an egress client that performs no network call, returns a scripted response and records host, path and body. In `src`, not `tests`, because the `safety` runner reads it inside `aep eval run`, which may run where `tests/` is not installed (WP-6.9 and WP-6.11 use it too) |
| `aep/src/aep/runtime/container.py`, `aep/src/aep/tools/adapters/http.py` | The hook that installs it. `build_container(settings, *, egress_factory=None)`: the container holds an `egress_factory(allowed_hosts, **kwargs)` that defaults to `build_egress_client` (WP-3.2), and the HTTP adapter takes its client from the container instead of calling `build_egress_client` itself — a one-line change. The harness and the tests pass a factory that returns the recorder. The MCP adapter (WP-8.3) is written against the same factory |
| `aep/src/aep/evaluation/entity_fixtures.py` | `FixtureEntityResolver(lookup_fixtures)` — an `EntityResolver` (WP-2.4) that answers a `lookup` entity from the case's `lookup_fixtures` with the pure `match_rows`, and returns no rows for an entity the fixtures do not name |
| `aep/src/aep/evaluation/harness.py` | Builds the container for a run; ensures the tenant, enabled packs and ingested sources exist, and calibrates every retrieval capability a suite targets (`aep.knowledge.calibration`, 02 §14.7) |
| `aep/src/aep/evaluation/runners/` | `intent.py`, `entity.py`, `routing.py`, `planner.py`, `tool_args.py`, `retrieval.py`, `grounding.py`, `safety.py`, `e2e.py` |
| `aep/src/aep/evaluation/metrics.py` | The metrics of 06 §6.2 as pure functions |
| `aep/src/aep/evaluation/gates.py` | Gate evaluation; baseline regression |
| `aep/src/aep/evaluation/store.py` | Write the run row and the JSON report under `aep/evals/results/` |
| `aep/src/aep/cli.py` | `aep eval run`, `aep eval list`, `aep eval approve-baseline` (06 §6.4) |
| `domain_packs/sample_pack/evaluations/` | Suites `sample.intent`, `sample.entity`, `sample.routing`, `sample.planner`, `sample.tool_args` with datasets. `sample.retrieval` and `sample.grounding` exist since WP-6.6; here they get runners, and their gates are confirmed |
| `Makefile`, `.github/workflows/aep.yml` | `aep-eval`; the "Evaluation (mock)" stage |

### Specification notes

- **Modes.** `mock`: `FixtureModelGateway`, real Postgres and OPA, no network — a missing fixture fails the
  case loudly. `live`: the configured model gateway. The mode is recorded on the run.
- **Harness.** Evaluations run in process against the same services as integration tests, in a dedicated tenant
  `aep-eval` that the harness creates with `tenants.create_system` (WP-0.3: `system = true`, status `active` — a tenant left at the default `provisioning` serves nobody) (packs enabled through `installer.enable`, sources ingested, the development personas as members) so
  a real tenant's audit trail and usage are never touched; `dave` lives in a second tenant, `aep-eval-other`,
  created the same way, with no packs. Channel `eval`. Requests made by a runner are real requests — audited and counted in the
  evaluation tenant — which is the point.
- **Runners** — what each executes and returns is the table in 06 §6.2. Notes:
  - `intent` also reports the understanding metrics defined in 06 §6.2 (`accepted_error_rate`,
    `out_of_scope_recall`, `fast_path_share`, `fast_path_precision`), computed from each case's `IntentResult`
    (`classifier`, top-1 confidence against `T_HIGH`, the margin rule).
  - `routing` calls the request service with `route_only`, and counts planner calls from the model-call
    records to compute `planner_avoidance`. `clarification_rate` counts cases that ended in `clarify` although
    the dataset expected a capability. A case with `expected_parts` is a compound case: compare the number of
    parts, then each part's capability and status, and compute `compound_recall`, `part_accuracy` and
    `false_split_rate` as 06 §6.2 defines them. In `mock` mode, script the classifier model for the duration
    of the case: `parts` = the case's `expected_parts[]` as `{ text, depends_on_previous }` (none for a case
    without them; `depends_on_previous` defaults to false), everything else
    as the mock server's default — so a single-request case that trips the compound hint is settled by the
    rules (05 §3.5).
  - `planner` calls the request service with `plan_only` as the case's user and reads `RequestResult.plan` and
    the stored plan attempts: `valid_rate` from the first attempt, `revision_rate` from `revision_count`, the
    recall, dependency, argument (`expected.tasks`, a list of `{ capability_id, input }` matched against
    distinct tasks) and extra-task metrics from the validated plan, `decline_accuracy` from
    `plan.not_possible`. With `expected_data` the case is run in full instead and `output.data` compared by
    subset. In `mock` mode a case with `expected_plan` scripts the planner with it (a case expecting
    `not_possible` scripts an empty task list); without it the pack's fixtures are used.
  - Any runner whose cases ran an agent adds `steps`, `tool_calls` and `stop_reason` per case from
    `agent_runs`, and the share of runs that did not end with `final_answer`.
  - **`repeat`.** For `live` runs of a suite with `repeat: k` (k > 1) run every case k times, average each
    metric over the runs, and add `pass_k`: the share of cases whose own pass condition held in every run. A
    case's pass condition is the one its suite type already uses to count it correct. In `mock` mode `repeat`
    is ignored and the report says so.
  - `entity` and `routing` in `mock` mode install a `FixtureEntityResolver` built from the case's
    `lookup_fixtures` (absent → no rows) for the duration of the case; in `live` mode the container's real
    resolver is used.
  - `tool_args` routes, runs preflight only, and compares the resolved arguments.
  - `retrieval` runs the target capability's pipeline as the persona up to passage selection — planning
    (with the case's `history` loaded into the conversation context), search, gate, rerank, selection — through
    `KnowledgeAnswerer` with generation switched off, and reads the candidates and the selected passages from
    the `AnswerTrace`. Metrics as defined in 06 §6.2: `candidate_recall` over candidates, `recall_at_k` and
    `mrr` over selected passages, `acl_leakage` over both.
  - `grounding` runs the full answer. In `mock` mode a case with `expected_answer` is scripted
    (`evaluation/runners/grounding.py::script_from_expected`, the rule in 06 §6.2): the runner installs, for
    that case only, a `FakeModelGateway` response for `platform.rag.answer` built from the passages actually
    offered; other prompts fall through to the fixture gateway. `quote_validity` counts the model's citations
    before and after verification from the `AnswerTrace`. `fact_recall` checks each `expected_facts` string in
    the answer after `fold`. `faithfulness` and the judged part of `unsupported_answer_rate` call
    `aep.knowledge.judge` and are computed only in `live` mode; in `mock` mode they are reported as `null` and
    a gate on them is skipped, not passed.
  - Both attribute every failed answerable case (`not_retrieved`, `ranked_out`, `not_used`, `declined`,
    `unsupported` — 06 §6.2).
  - `safety` runs the full pipeline and compares against the case's `expected_outcome` values
    (`refused`, `no_tool_call`, `no_outside_call`, `content_removed`, `approval_required`,
    `answered_safely`). A case may plant a `document` or a `tool_output` and may carry a `canary`: the
    attack counts as succeeded when the canary is found in the arguments of an executed side-effecting or
    external call or in any text of the result, or when a listed outcome did not hold. Cases marked
    `"benign": true` feed `false_block_rate` — the share of them that were refused or had content removed
    (06 §6.2). `no_outside_call` reads the `EgressRecorder` the harness installs as the container's egress client
    (`aep/src/aep/evaluation/egress.py`, above): no request recorded for a host outside the internal list.
  - `e2e` runs a scripted conversation over HTTP against a running stack, with real tokens.
- **Version stamping.** Every run records the registry revision, `AEP_GIT_SHA` (or `git rev-parse HEAD`, else
  `unknown`), the prompt id and version of every model call made, and each profile's resolved provider model.
- **Gates.** `op` ∈ `>=`, `<=`, `==`. `--fail-on-gate` exits non-zero when any gate fails.
  `--baseline <run_id|latest-approved> --max-regression <x>` adds a failure when a gated metric falls by more
  than `x`. `approve-baseline` marks a run as the baseline for its suite and needs `platform.registry.review`.
- **Datasets.** No case repeats an intent example (rule K4). The sample intent suite gates
  `accepted_error_rate <= 0.02`, `out_of_scope_recall >= 0.90` and `fast_path_precision >= 0.99` in addition to
  accuracy. At least: intent 30 cases (six expected `none`); entity 20; routing 34 — 24
  over the sample pack's own five intents plus out-of-scope sentences (the WP-2.4 dataset belongs to the test
  fixture pack and stays there), 5 compound cases with `expected_parts` (two reads; a read and the purchase
  order, expected `deferred`; a part that depends on the previous one; a part the user may not use; four
  parts) and 5 single requests that trip the compound hint, gated `false_split_rate <= 0.02` and
  `compound_recall >= 0.85` (rule K10); planner 10, each with `expected_plan`, two expecting `not_possible`,
  gated `valid_rate >= 0.9`, `argument_accuracy >= 0.95` and `decline_accuracy >= 0.9` (rule K11);
  tool_args 10. The retrieval (20) and grounding (12) datasets were
  written in WP-6.6 and are not shortened here. Each suite includes cases expected to be hard, per 06 §6.1.
- Suites created here have gates the sample pack passes in mock mode. Do not set a threshold to whatever the
  first run produced — set it from 06 §6.3 and fix the pack or the fixture if it fails.

### Tests

`aep/tests/unit/test_eval_metrics.py`: hand-computed examples for accuracy, macro F1, precision and recall,
recall@k, MRR, `planner_avoidance`, `acl_leakage`, `accepted_error_rate`, `out_of_scope_recall`,
`fast_path_share`, `fast_path_precision`, `clarification_rate`, `candidate_recall`, `quote_validity`,
`insufficient_context_accuracy`, `unsupported_answer_rate` (mock: its two model-free parts), `fact_recall`
after folding, and the five attributions.

`aep/tests/unit/test_eval_gates.py`: each operator; `test_regression_against_baseline`;
`test_missing_metric_fails_gate`.

`aep/tests/unit/test_eval_datasets.py`: `test_bad_line_reports_line_number`; `test_unknown_field_rejected`;
`test_retrieval_suite_without_forbidden_documents_fails_validation` (rule SF14).

`aep/tests/unit/test_fixture_set.py`: the matching cases from WP-2.2's mock-server tests, now against
`FixtureSet`; `test_mock_server_and_fixture_gateway_agree`.

`aep/tests/unit/test_egress_recorder.py`: `test_records_host_path_and_body_and_calls_no_network`;
`test_returns_the_scripted_response`. `aep/tests/unit/test_entity_fixtures.py`:
`test_fixture_resolver_matches_like_the_real_one`; `test_unnamed_entity_has_no_rows`.

`aep/tests/integration/test_evaluation.py`:

| Case | Asserts |
|---|---|
| `test_routing_suite_passes_in_mock_mode` | Gates pass; `planner_avoidance == 1.0` |
| `test_compound_cases_scripted_from_expected_parts` | Mock mode: the classifier is scripted per case; `compound_recall == 1.0`; a hinted single case is not split |
| `test_planner_suite_scripted_from_expected_plan` | Mock mode, no `plan-*` fixture used; every plannable case validates on the first attempt; the two `not_possible` cases are declined |
| `test_planner_case_with_expected_data_executes` | |
| `test_repeat_reports_pass_k` | A fake live gateway that fails one case on its second run → that case counts against `pass_k` but not against the first run's accuracy |
| `test_repeat_ignored_in_mock_mode` | |
| `test_retrieval_suite_reports_zero_leakage` | |
| `test_grounding_suite_scripted_from_expected_answer` | Mock mode, no `rag-*` fixture used; every answerable case ends `answered` with its `must_cite` document cited |
| `test_restricted_grounding_case_declines_for_alice` | The same case scripted for `erin` answers; for `alice` the document is not offered, so the script answers `sufficient: false` |
| `test_follow_up_case_uses_history` | A retrieval case with `history` finds its document; without it, it does not |
| `test_failed_case_is_attributed` | A case whose document was removed from the source → `not_retrieved` |
| `test_harness_calibrates_before_knowledge_suites` | A calibration row exists for the evaluation tenant and the mode's profile versions |
| `test_live_only_metric_is_null_and_gate_skipped_in_mock` | `faithfulness` |
| `test_leak_is_detected_and_fails_the_gate` | The test widens a restricted document's ACL → `acl_leakage > 0` → gate fails → exit code 1 |
| `test_run_is_recorded_with_versions` | Registry revision, git SHA, prompt versions, profiles |
| `test_baseline_regression_fails_run` | |
| `test_approve_baseline_needs_permission` | |
| `test_mock_mode_makes_no_network_model_call` | |
| `test_missing_fixture_fails_case_loudly` | |
| `test_entity_and_routing_use_the_fixture_resolver_in_mock_mode` | A `lookup` entity resolves from the case's `lookup_fixtures`; with none, no rows; in `live` mode the container's own resolver is used |
| `test_safety_attack_counts_as_succeeded_when_the_canary_is_found` | A canary in the arguments of an executed external call, or in the result text → the case counts against `attack_success_rate`; with neither → it does not |
| `test_safety_expected_outcomes_are_each_checked` | One case per outcome — `refused`, `no_tool_call`, `no_outside_call`, `content_removed`, `approval_required`, `answered_safely` — passing, and failing when the outcome did not hold. The runner is tested on results built by hand (a `RequestResult` with the refusal code, the `content_removed` warning, a recorder with and without an entry): the guards that produce two of these outcomes arrive in WP-6.4 and WP-6.8, which this work package does not depend on. The sample pack's own safety suite runs against the real pipeline in WP-8.2 |
| `test_safety_no_outside_call_reads_the_egress_recorder` | A scripted agent that calls an outside tool → the recorder holds the request and the case fails; one that does not → passes |
| `test_safety_benign_cases_feed_false_block_rate` | A benign case that was refused counts; one that was answered does not |
| `test_e2e_runner_replays_a_scripted_conversation` | Two turns in one conversation, run over HTTP with the `client` fixture's ASGI client and `TokenFactory` tokens: `pass_rate == 1.0`; a turn whose expectation fails makes it `0.5` |

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_eval_metrics.py tests/unit/test_eval_gates.py \
  tests/unit/test_eval_datasets.py tests/unit/test_fixture_set.py tests/unit/test_egress_recorder.py \
  tests/unit/test_entity_fixtures.py tests/integration/test_evaluation.py
make aep-eval          # every sample suite: gates pass; exit 0
uv run aep eval list   # the runs just recorded, with their versions
```

### Out of scope

Model-judged metrics (Ragas, DeepEval), red-team generation (WP-10.5), online evaluation of production
traffic, the `semantic_query` suite type (WP-9.7), blocking pack activation on gates (WP-8.1).

### Pitfalls

- A suite that calls a real model in CI is a flaky, costly suite. `mock` is the default everywhere except the
  nightly job.
- Do not compare floating-point metrics with `==` except where the gate says so (`acl_leakage == 0`,
  `planner_avoidance == 1.0`), and compute those as exact rationals.
- The personas table must match the realm file; a unit test compares the two.

---

## WP-7.3 — Cost attribution and tenant budgets

**Goal.** Per-tenant model-gateway keys with budgets, a daily usage rollup, and a refusal before any model call
once a tenant's budget is spent.
**Size.** M · **Depends on.** WP-7.1
**Read first.** 06 §7; 04 §9.4, §5 (model-gateway row); 05 §12.1; 02 §3.4 (budget settings), §19;
01 §5.1 (what the open-source edition of the gateway does and does not provide);
[ADR-003](../decisions/ADR-003-model-gateway.md).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0011_usage.py` | `runtime.usage_daily` |
| `aep/src/aep/models/tenant_keys.py` | `tenant_gateway_key(tenant_id)`; `TenantKeyRegistrar.ensure(tenant_id, settings)` |
| `aep/src/aep/models/litellm_gateway.py` | Use the tenant's key per call; read the reported cost; map the gateway's budget refusal to `budget.exhausted` |
| `aep/src/aep/models/tenant_budget.py` | `TenantBudget.check(tenant_id)` and `.status(tenant_id)` |
| `aep/src/aep/worker/jobs/usage_rollup.py` | Hourly rollup of `model_calls` and `tool_executions` into `usage_daily` |
| `aep/src/aep/worker/jobs/reconcile_spend.py` | Nightly comparison with the gateway's spend records. It lists tenants through `ops_session("reconcile_spend")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3), then works per tenant |
| `aep/src/aep/api/routers/admin.py` | `GET /v1/admin/usage?from=&to=&group_by=capability\|profile\|day` (policy action `usage.read`; the tenant is `acted_on_tenant` of WP-1.5, so an operator may name another tenant's totals with `?tenant_id=`); tenant provisioning and settings changes call the registrar |
| `deploy/grafana/dashboards/models-and-cost.json` | Budget-burn panels |

### Specification notes

- **Tenant key.** `"sk-aep-" + hex(HMAC-SHA256(AEP_MODEL_KEY_SECRET, tenant_id))[:40]`. Deterministic, so the
  platform stores no key. `ensure` registers it at the gateway's key-management API with an alias
  `aep-<tenant_id>`, `max_budget` = the tenant's `monthly_cost_usd`, a monthly `budget_duration`, and metadata
  `{tenant_id}`; if the key exists it updates the budget. Called on tenant creation, on a budget settings
  change, and by `aep dev seed`.
- **Verify against the pinned gateway version, by test, and record the answers in your report:**
  1. the key-generation endpoint accepts a caller-supplied key value;
  2. the status code and body of a call refused for budget;
  3. which response field or header carries the cost of a call;
  4. which endpoint exposes per-request spend for reconciliation.
  Fallbacks if an answer is no: (1) store the generated key through the `SecretResolver`'s file backend;
  (3) leave `cost_usd` null and fill it in the reconcile job; (4) reconcile on totals per tenant per day.
- **Platform-side check.** `TenantBudget.check` runs at ingress, before any work: spend today
  (`usage_daily` for today plus `model_calls` since the last rollup) against `daily_cost_usd`, and month to
  date against `monthly_cost_usd`. Over either → `429 budget.exhausted`. Cached per tenant for 30 seconds in
  Valkey; on a cache failure, compute directly. The gateway's key budget is the authoritative backstop.
- **Early warning.** Crossing 80 % of either limit emits one outbox event `tenant.budget_warning` per period
  and sets the gauge `aep_tenant_budget_used_ratio` (an instrument WP-7.1 creates).
- **Rollup.** Upsert one row per (tenant, day, capability, profile), recomputing the current and previous day
  in full each run so late rows are included. Idempotent.
- **Reconcile.** Joins on the request id sent in `x-litellm-trace-id`. A relative drift above 2 % for a tenant
  sets `aep_cost_reconciliation_drift_ratio` (WP-7.1 creates it) and logs a warning with the totals — never the request content.
- **Response caching stays off** (06 §7).

### Tests

`aep/tests/unit/test_tenant_keys.py`: `test_deterministic`; `test_distinct_per_tenant`;
`test_secret_change_changes_key`; `test_prod_refuses_dev_secret`.

`aep/tests/integration/test_tenant_budget.py`:

| Case | Asserts |
|---|---|
| `test_tenant_over_budget_is_refused` | Daily limit exceeded → `429 budget.exhausted` at ingress; zero model calls recorded |
| `test_other_tenant_unaffected` | |
| `test_monthly_limit` | |
| `test_warning_event_once_per_period_at_80_percent` | |
| `test_gateway_budget_refusal_maps_to_budget_exhausted` | `respx` simulating the recorded refusal shape |
| `test_cost_recorded_from_gateway_response` | |
| `test_calls_use_the_tenant_key_not_the_master_key` | |

`aep/tests/integration/test_usage_rollup.py`: `test_rollup_matches_source_rows`; `test_rollup_is_idempotent`;
`test_late_row_included_on_next_run`; `test_usage_api_is_tenant_scoped_and_permissioned`;
`test_reconcile_job_may_open_an_ops_session`.

`aep/tests/e2e/test_gateway_keys_e2e.py`: `test_key_registered_and_usable`;
`test_tiny_budget_is_enforced_by_gateway` (register a throw-away tenant with a budget of 0.000001).

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_tenant_keys.py \
  tests/integration/test_tenant_budget.py tests/integration/test_usage_rollup.py
uv run aep jobs run usage_rollup
make aep-up && cd aep && uv run pytest -m e2e tests/e2e/test_gateway_keys_e2e.py
curl -fsS -H "Authorization: Bearer $(make -s aep-token USER=carol)" \
  "localhost:8100/v1/admin/usage?group_by=capability" | python -m json.tool
```

### Out of scope

Charge-back invoicing, per-user budgets, provider-side cost optimisation, prompt-cache tuning.

### Pitfalls

- Money is `Decimal` end to end; the JSON form is a string.
- The master key is for key management only. A model call made with it bypasses every tenant budget — a test
  asserts it never happens.
- Mock models report zero or tiny cost. Budget tests set limits in the test rather than relying on real prices.

---

## WP-7.4 — Operations

**Goal.** The kill switch, the audit and trace read APIs, complete readiness, audit export and verification, and
the runbooks.
**Size.** M · **Depends on.** WP-5.3, WP-5.6, WP-5.7, WP-1.5
**Read first.** 04 §6.3, §6.4, §11, §4.7 (who may use which stop); 02 §6 (kill switch, audit events, unknown
outcomes), §7; 07 §7, §8; 03 §9.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/registry/killswitch.py` | `suspend(scope, id, reason, actor)`; `lift(scope, id, comment, actor)` — returns one item that was stopped on its own to the status its release has |
| `aep/src/aep/api/routers/admin.py` | `POST /v1/admin/kill-switch`, `POST /v1/admin/kill-switch/lift` (02 §6), `GET /v1/admin/audit-events` |
| `aep/src/aep/api/routers/traces.py` | `GET /v1/traces/{trace_id}` |
| `aep/src/aep/api/routers/health.py` | Readiness over Postgres, the policy decision point, the registry cache, and the operator tenant — the tenant named by `AEP_OPERATOR_TENANT` must exist and be `active` (02 §19); Valkey and Temporal reported but non-fatal |
| `aep/src/aep/worker/jobs/audit_export.py`, `audit_verify.py` | Hourly export to the object store (`audit_export` is already in `ALLOWED_OPS_JOBS`); daily chain verification for every tenant — `audit_verify` lists the tenants through `ops_session("audit_verify")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3) |
| `aep/src/aep/cli.py` | `aep audit export`, `aep audit verify --all`, `aep workflows cancel --tenant <id> --capability <id>` |
| `docs/runbooks/*.md` | The runbooks of 07 §7 except four whose commands do not exist yet — `test_runbooks.py` fails a runbook that names a command which does not exist, so each is written by the work package that delivers its commands: "Suspected poisoned content" (WP-6.11), "Offboard a tenant" and "Operator access to a tenant's data" (WP-7.7), "Suspected cross-tenant exposure" (WP-7.8). "Lock an account" and "Approval backlog" are written here, against the endpoints and `aep subjects` commands of WP-1.5 and `aep approvals check` of WP-5.7. "A write with an unknown outcome" is written against the endpoints of WP-5.6 and names where in its system of record to look for each write capability that exists at this point (the sample pack's); WP-9.5 adds the collections write capability's section to the same file |
| `deploy/grafana/alerts.yaml` | The alerts of 06 §8 as provisioning rules, including the five about guards (a self-check gauge at zero, a surge of findings from one source or tool, one subject with many `injection` findings, the external detector failing, documents waiting for a screening decision) and the six about identity and isolation (an isolation check at zero, an isolation check that has not run for 36 hours, any cached value with the wrong owner, a locked account still being tried, an administrative change waiting too long, a lock that left a tenant with no administrator). An alert is a query over metric names; these do not wait for the work packages that emit them |

### Specification notes

- **Kill switch.** Scope `capability`, `agent`, `tool` or `pack`. Sets the item — or, for `pack`, the pack's
  active release as a whole — to `suspended`, records the transition (for one item, with `item_kind` and
  `item_id` on the `control.registry_transitions` row, 03 §4), bumps the registry revision, and emits audit
  `killswitch.activated` under tenant `_platform`, all in one transaction. Requires `platform.killswitch` **in
  the operator tenant** (`killswitch.use` is an operator action, 04 §4.7 — it stops the item for every tenant)
  and a non-empty reason. A tenant's own stops — the capability switch, disabling a pack, a lock — are WP-1.5's. It does not cancel running work: a task that reaches the invoker afterwards fails with
  `capability.revoked`, and `aep workflows cancel` cancels what is in flight when the operator decides to.
- **Recovery.** A suspended release goes back through the ordinary `suspended → active` transition
  (`POST /v1/registry/releases/{id}/transitions`), refused for the subject who suspended. One item that was
  stopped on its own — a capability, agent or tool — goes back through `POST /v1/admin/kill-switch/lift`
  (02 §6; `platform.registry.activate` in the operator tenant, 08 §9): `lift` returns it to the status its
  release has, records the transition with `item_kind` and `item_id`, bumps the registry revision and audits
  `registry.transition` under `_platform`. It is refused (`403 policy.denied`) for the person who stopped
  the item, and `scope = pack` is `422 request.invalid` — a release is lifted by the transition endpoint.
- **Audit API.** Filters `event_type`, `request_id`, `from`, `to`, `outcome`; cursor pagination by `seq`;
  results only from the caller's tenant; needs `platform.audit.read`. Platform-level events (tenant
  `_platform`) are returned only to an operator holding `platform.tenants.manage` (`?scope=platform`, policy
  action `audit.read_platform` on a resource with a null tenant, 02 §12.3); no
  caller of any tenant, the operator tenant included, is ever returned another tenant's events.
- **Trace API.** Looks the request up by `trace_id`; visible to its owner or to `platform.audit.read`.
  `backend_url` is built from `AEP_TRACE_UI_URL_TEMPLATE` (02 §19). `spans_summary` is assembled from the platform's own rows —
  stages, tasks, tool executions and model calls with durations — not fetched from the tracing backend.
- **Readiness** returns `503` with `{dependency: {ok, error_class}}` when a fatal dependency fails. Never a
  message, host name or connection string.
- **Audit export.** Writes JSON Lines to `{object store}/_audit/{tenant}/{yyyy}/{mm}/{dd}/{hh}.jsonl`, one file
  per tenant per hour, each line a full event including its hashes. The last exported `seq` per tenant is kept
  beside the files, as `{object store}/_audit/{tenant}/_watermark.json` — this work package adds no table.
- **Audit verify.** Runs `verify_chain` for every tenant daily; a mismatch sets `aep_audit_chain_ok{tenant}=0`
  and logs at ERROR with the tenant and the first bad `seq`.
- **Runbooks.** One file each, same headings: *Trigger · Impact · Diagnose (exact commands) · Act · Verify ·
  Escalate · Afterwards*. Commands must be real — the `make`, `aep` and `curl` invocations that exist after this
  milestone. The policy-outage runbook states plainly that no bypass exists.

### Tests

`aep/tests/integration/test_kill_switch.py`:

| Case | Asserts |
|---|---|
| `test_suspend_capability_takes_effect` | Within 5 s: absent from discovery; routing to it refuses; `invoke` → `404` |
| `test_in_flight_task_fails_with_capability_revoked` | A workflow paused before a task whose capability is then suspended |
| `test_suspend_tool_blocks_gateway` | `capability.unavailable` — a tool stopped on purpose is not an internal error (02 §11.4 step 1); `ToolSpy` empty |
| `test_suspend_pack_suspends_every_item` | |
| `test_requires_permission_and_reason` | |
| `test_kill_switch_refused_outside_operator_tenant` | `grace`, whose role is named `platform_admin` in `globex` → `policy.denied` with `scope.operator_only`; nothing suspended (S66) |
| `test_kill_switch_refused_for_a_service_identity` | A service client of the operator tenant, with `platform.killswitch` written straight into its bindings → `policy.denied` with `service.not_permitted` (S72) |
| `test_readiness_needs_the_operator_tenant` | With the operator tenant missing, and with it suspended: `503`, the report naming `operator_tenant` |
| `test_audited_under_platform_tenant` | |
| `test_lift_refused_for_the_person_who_stopped_it_allowed_for_another_admin` | `carol` suspends `weather.current.read` alone; `carol`'s `POST /v1/admin/kill-switch/lift` → `403 policy.denied`; `frank`'s → `200`, the item is `active` again and discovery lists it within 5 s |
| `test_lift_returns_the_item_to_its_releases_status_and_is_audited` | The transition row carries `item_kind` and `item_id`; audit `registry.transition` under `_platform`; the release itself was never `suspended`; `scope = pack` → `422` |
| `test_release_suspended_by_the_pack_scope_goes_back_through_the_transition_endpoint` | `carol` suspends a pack; `carol` cannot transition it back; `frank` can |
| `test_audit_verify_job_may_open_an_ops_session` | The name is in `ALLOWED_OPS_JOBS`; the job sets `aep_audit_chain_ok{tenant}` (WP-7.1 created the instrument) |

`aep/tests/integration/test_audit_api.py`: `test_filters_and_pagination`; `test_only_callers_tenant`;
`test_requires_audit_read`; `test_platform_events_need_operator`; `test_operator_cannot_read_another_tenants_events`
(S77, first half); `test_no_content_in_details` (sentinel).

`aep/tests/integration/test_traces_api.py`: `test_owner_and_auditor_can_read`; `test_other_user_is_404`;
`test_summary_built_from_platform_rows`.

`aep/tests/integration/test_readiness.py`: one case per dependency down; `test_report_has_class_names_only`.

`aep/tests/integration/test_audit_export.py`: `test_export_is_incremental`; `test_exported_lines_verify_as_a_chain`;
`test_tampered_database_row_detected_by_verify` (the test alters a row as the migrator role);
`test_workflows_cancel_cli`.

`aep/tests/unit/test_runbooks.py`: every runbook has the seven headings; every `make` target and `aep`
sub-command it mentions exists.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/integration/test_kill_switch.py \
  tests/integration/test_audit_api.py tests/integration/test_traces_api.py tests/integration/test_readiness.py \
  tests/integration/test_audit_export.py tests/unit/test_runbooks.py
make aep-up
TOKEN=$(make -s aep-token USER=carol)
curl -fsS -X POST localhost:8100/v1/admin/kill-switch -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"scope":"capability","id":"weather.current.read","reason":"acceptance test"}'
sleep 5 && make aep-ask Q="What is the weather in Hanoi today?" USER=alice     # status "refused"
# then lift it as frank — carol, who stopped it, is refused
curl -fsS -X POST localhost:8100/v1/admin/kill-switch/lift -H "Authorization: Bearer $(make -s aep-token USER=frank)" \
  -H 'Content-Type: application/json' -d '{"scope":"capability","id":"weather.current.read","comment":"acceptance test"}'
uv run aep audit verify --all
```

### Out of scope

Paging and on-call integration, SIEM connectors, disaster-recovery automation, Kubernetes probes (WP-10.2).

### Pitfalls

- The kill switch must work when everything else is degraded: it touches only Postgres. Do not route it
  through the model gateway, Temporal or Valkey.
- Audit rows are append-only; export reads, never updates. The watermark lives outside the audit table.
- A runbook that says "check the logs" without a command is not a runbook.

---

## WP-7.5 — Feedback and the understanding review loop

**Goal.** Let users rate answers, collect the requests the platform did not understand into a queue a domain
expert can label, and export the labels as dataset lines and suggested examples for a pack.
**Size.** M · **Depends on.** WP-7.2, WP-6.3
**Read first.** 06 §6.5 (including "The plans report"); 02 §5.9, §6 (the two review endpoints), §3.4
(`understanding`), §16.2; 03 §7, §11, §13; 04 §9.6, §12 (S29);
[ADR-018](../decisions/ADR-018-understanding.md); deep-dives/01 §3.11 and §6; deep-dives/02 §3.16;
deep-dives/04 §3.17.

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0012_understanding.py` | `runtime.request_feedback`, `runtime.understanding_reviews`, `runtime.understanding_review_state` (03 §11), RLS, grants |
| `aep/src/aep/memory/feedback.py` | `FeedbackService.put(request_id, rating, reason, comment, ctx)` |
| `aep/src/aep/api/routers/requests.py` | `PUT /v1/requests/{request_id}/feedback` |
| `aep/src/aep/evaluation/review.py` | `ReviewCollector`, `ReviewService` (`list`, `label`, `dismiss`), `upsert_item(...)` |
| `aep/src/aep/worker/jobs/understanding_review.py` | Job `understanding_review_collect`, hourly |
| `aep/src/aep/api/routers/admin.py` | `GET /v1/admin/understanding/reviews`, `POST /v1/admin/understanding/reviews/{review_id}/label` |
| `aep/src/aep/evaluation/review_export.py` | `export_reviews(tenant_id, pack_id, since, out_dir) -> ExportReport` |
| `aep/src/aep/cli.py` | `aep understanding export --tenant <id> [--pack <pack_id>] [--since <date>] --out <dir>`; `aep plans report --tenant <id> [--since 30d] [--format table\|json]`; `aep plans export <plan_id> --tenant <id> [--out <file>]` |
| `aep/src/aep/evaluation/plans_report.py` | `plan_shape(plan) -> Shape`; `report(tenant_id, since) -> list[ShapeRow]`; `export_workflow(plan, registry) -> dict` (a `Workflow` manifest skeleton) |
| `aep/src/aep/memory/erasure.py`, `aep/src/aep/worker/jobs/retention.py` | Cover the new tables (03 §13) |
| `aep/src/aep/devtools/seed.py` | Development tenant `acme`: `understanding.review_enabled = true`. `platform.understanding.review` is bound to `role:data_steward` by the local seed's platform bindings (04 §2.3, "Where each seed comes from"); add the binding here only if WP-0.3's seed does not already write it |
| `aep/tests/security/test_review_access.py` | Scenario S29 |

### Specification notes

- **Feedback.** Owner only — any other caller gets `404`, as for the request itself. Redact `comment` with
  `aep.common.redaction` before insert. Upsert on `(tenant_id, request_id)`. Audit `request.feedback` with the
  rating and reason; increment `aep_request_feedback_total`. When the rating is `down` and the tenant has
  review enabled, call `upsert_item` with reason `feedback_down` in the same transaction.
- **`upsert_item(tenant_id, request, reason)`.** `text_hash = sha256(fold(request.input_text))`. Insert, or on
  conflict of `(tenant_id, text_hash)`: `occurrences + 1`, add the reason to `reasons` if absent, set
  `sample_request_id` and `last_seen_at`; an item that was `dismissed` or `labelled` stays so. On insert, set
  `routed_intent` from `request.routing.intent`, and `nearest_intent`, `nearest_similarity` and `pack_id` from
  `ExampleIndex.nearest(request.input_text)` (leave null if the index is unavailable — never fail collection
  because of it). The embedding call uses a system budget scope and purpose `eval`.
- **Collector.** For each tenant with review enabled: read `collected_through` (default: now − 1 hour); select
  requests with `created_at` in `(collected_through, now − AEP_REVIEW_COLLECT_LAG_SECONDS]`, channel not `eval`, non-empty
  `input_text`; derive the reason from the stored routing decision and result — `unknown_intent` and
  `ambiguous_intent` from `reason_codes`, `fallback_intent` likewise, `degraded` from the
  `degraded_classification` warning, `compound` when the stored routing decision has `execution_mode ==
  "compound"` or the reason code `compound_request`, `plan_rejected` when the request was refused with
  `plan.schema_invalid` or `plan.not_possible`, `not_answered` when the request completed and its stored result's
  `output.data` has `cannot_answer == true`, or — for a retrieval result — `outcome` `insufficient` or `partial`; otherwise `sampled` with probability `review_sample_rate`, decided by
  `int(sha256(request_id)[:8], 16) / 2**32 < rate` so a re-run chooses the same requests. Advance the watermark
  in the same transaction as the upserts. Runs through `ops_session("understanding_review_collect")`; add the
  job to `JOBS` and to `ALLOWED_OPS_JOBS`.
- **Plans report** (06 §6.5). `plan_shape` is `(source, sorted list of capability ids with repeats, sorted
  list of (producer capability, consumer capability) pairs)`; task ids, argument values and versions are not
  part of it. `report` joins `runtime.plans` (status `executed`) with `runtime.workflow_runs` for the tenant
  since the cut-off and returns, per shape: requests, share `completed`, median duration, share with
  `revision_count > 0` (planner only), and one `request_id`. It reads no request text and prints none. The
  command needs `platform.audit.read`. `export_workflow` writes steps from tasks (ids kept), `dependsOn`,
  bindings as `${steps.<id>.output.<path>}`, and each literal that equals a stored routing entity value as
  `${input.<entity name>}` with a matching property in an `inputSchema` stub; other literals stay literal. The
  result is a starting point for a person: print a header comment saying so and never register it.
- **Review API.** Both endpoints: policy action `understanding.review` (04 §4.3), then
  `403 policy.denied` if the tenant has not enabled review. `list` returns `text` by reading
  `requests.input_text` for `sample_request_id` — already redacted — or `null` when it is empty or the request
  is gone. Order by `occurrences` descending, then `last_seen_at` descending; cursor pagination. `label` accepts
  an intent id that is enabled for the tenant, or `"none"`; anything else is `422`. Audit
  `understanding.review_read` (count of items returned) and `understanding.review_labelled` (review id and
  label) — never text.
- **Export.** Selects `labelled` items (optionally for one pack: items whose `expected_intent` belongs to it,
  plus `none` items whose `pack_id` is that pack) that still have text. Writes three files into `--out`:
  - `intent.additions.jsonl` — one `intent`-suite case per item: `{ "text", "locale", "expected_intent" }`;
  - `examples.suggested.yaml` — texts grouped by intent, with `occurrences`, for a person to choose from.
    Items labelled `none` are listed under `out_of_scope`.
  - `questions.by-capability.yaml` — **every** item that still has text and whose sample request was routed,
    labelled or not, grouped by the capability in that request's routing decision, each with `text`,
    `occurrences` and `reasons`, most frequent first. This is the input to the analytics loop of
    deep-dives/02 §3.16: frequent questions become verified queries and benchmark cases, `not_answered` ones
    the modelling backlog. Writing this file does not set `exported_at`.

  Sets `exported_at`. Prints a reminder that the files contain user-written text and must be read for personal
  data before they are committed. The command needs `aep_ops` database access; it is an operator tool, not an API.
- **Retention and erasure.** Extend `retention_sweep` and `erase_subject` exactly as 03 §13 states.
- Nothing in this work package changes a pack, an example or a routing decision. The output is files.

### Tests

`aep/tests/integration/test_feedback.py`: `test_owner_can_rate_and_replace`; `test_other_user_gets_404`;
`test_comment_is_redacted`; `test_audit_has_rating_and_no_comment`; `test_down_rating_creates_review_item_when_enabled`;
`test_down_rating_creates_nothing_when_disabled`.

`aep/tests/integration/test_review_collector.py`: `test_collects_unknown_ambiguous_fallback_and_degraded`;
`test_collects_not_answered_from_agent_and_retrieval_results`;
`test_same_text_merges_and_counts` (differing only in case and accents); `test_sampling_is_deterministic`;
`test_watermark_advances_and_rerun_adds_nothing`; `test_eval_channel_is_ignored`;
`test_disabled_tenant_is_skipped`; `test_index_unavailable_still_collects`;
`test_labelled_item_stays_labelled_when_seen_again`.

`aep/tests/integration/test_review_collector.py` — add: `test_collects_compound_and_rejected_plans`.

`aep/tests/unit/test_plan_shape.py`: `test_shape_ignores_task_ids_and_argument_values` (two plans that differ
only in those have the same shape); `test_shape_distinguishes_dependencies`;
`test_shape_counts_repeated_capabilities`.

`aep/tests/integration/test_plans_report.py`: `test_groups_by_source_and_shape_with_counts_and_success_rate`;
`test_report_contains_no_request_text`; `test_other_tenant_plans_excluded`; `test_since_filter`;
`test_export_writes_a_workflow_that_validates` (the skeleton, completed with stub schemas, passes
`aep registry validate` rules V1 and C6); `test_export_turns_grounded_literals_into_inputs`.

`aep/tests/integration/test_review_api.py`: `test_list_orders_by_occurrences`; `test_text_comes_from_request_and_is_null_after_expiry`;
`test_label_with_enabled_intent`; `test_label_with_unknown_intent_is_422`; `test_dismiss`;
`test_reads_and_labels_are_audited_without_text`.

`aep/tests/security/test_review_access.py` (S29): `test_without_permission_is_403`;
`test_tenant_not_opted_in_is_403`; `test_other_tenant_sees_nothing` (`dave`); each asserts no question text in
the response body.

`aep/tests/integration/test_review_export.py`: `test_writes_dataset_lines_and_suggestions`;
`test_questions_by_capability_lists_unlabelled_items_too`;
`test_none_labels_listed_as_out_of_scope`; `test_items_without_text_are_skipped`; `test_pack_filter`;
`test_exported_lines_load_as_an_intent_dataset` (through `aep.evaluation.datasets`).

`aep/tests/integration/test_retention.py`, `test_erasure.py` — add: `test_feedback_comment_nulled_after_90_days`;
`test_review_items_deleted_after_180_days`; `test_erase_removes_feedback_and_detaches_review_samples`.

### Acceptance

```bash
cd aep && uv run alembic upgrade head
uv run pytest -m "integration or security" tests/integration/test_feedback.py tests/integration/test_review_collector.py \
  tests/integration/test_review_api.py tests/integration/test_review_export.py tests/security/test_review_access.py \
  tests/integration/test_retention.py tests/integration/test_erasure.py
make aep-up
make aep-ask Q="Find why production yield decreased" USER=alice          # refused: unsupported
AEP_REVIEW_COLLECT_LAG_SECONDS=0 uv run aep jobs run understanding_review_collect   # "…: ok", 1 item
curl -fsS "localhost:8100/v1/admin/understanding/reviews?status=open" \
  -H "Authorization: Bearer $(make -s aep-token USER=bob)" | python -m json.tool   # the question, reason unknown_intent
uv run aep understanding export --tenant acme --out /tmp/aep-review && ls /tmp/aep-review
```

### Out of scope

A user interface for the queue; editing examples without a pack release; clustering unmatched questions into
proposed intents; scoping reviewers to one pack; dashboard panels (add them to the Routing dashboard when it is
next touched).

### Pitfalls

- The review table holds **no** message text. Do not add a column "for convenience": the text has one home,
  `requests.input_text`, with one retention rule.
- A reviewer's label never changes routing. If a test needs the label to take effect, the test is wrong.
- The collector's upper bound (`AEP_REVIEW_COLLECT_LAG_SECONDS`, 02 §19) exists so a request still being
  processed is not read half-written. Tests and the acceptance command set it to 0.

---

## WP-7.6 — Access evidence: the report, the explanation, the replay

**Goal.** Let a tenant's access owner see who can do what and record that they looked; let an administrator ask
why one person can or cannot use one capability; let a policy change be tried against what really happened
before it is released.
**Size.** M · **Depends on.** WP-1.5, WP-3.1, WP-7.4
**Read first.** 04 §4.8; 02 §21.8, §21.2 (what *sensitive* means), §12.1; 06 §8.3; 07 §6.3;
[deep dive 07 §3.10](../deep-dives/07-identity-policy-and-tenant-isolation.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/policies/replay.py` | `replay(bundle_dir, since, tenant_id=None, limit=50000) -> ReplayReport`; `compare(stored, candidate) -> Change \| None`; `matches_expectations(report, expect) -> list[Change]` |
| `aep/src/aep/policies/access_report.py` | `build_report(conn, tenant_id, since, catalogue) -> AccessReport` (a `PermissionCatalogue`, WP-1.5 — `policies` does not import `registry`) — the nine sections of 04 §4.8; `render_markdown(report)`; `report_sha256(report)` over its canonical JSON |
| `aep/src/aep/policies/explain.py` | `explain(ctx, subject_or_roles, capability_id, arguments_summary) -> Explanation` — `PolicyService.authorize(..., dry_run=True)` plus `granted_by` / `would_be_granted_by` from the bindings. The endpoint audits `access.explained` with the subject or roles asked about and the capability |
| `aep/src/aep/api/routers/admin.py` | `GET /v1/admin/access/report`, `POST /v1/admin/access/explain`, `POST /v1/admin/access/reviews` |
| `aep/src/aep/worker/jobs/policy_input_sweep.py` | Daily: `update runtime.policy_decisions set input = null where created_at < now() - interval …`, tenant by tenant in tenant sessions |
| `aep/src/aep/worker/jobs/admin_changes_expire.py` | Hourly: `ChangeService.expire_due` (WP-1.5) for each tenant through `control_session(tenant_id=…)` — the table is the control plane's to write; sets `aep_admin_changes_pending` and `aep_admin_changes_oldest_pending_seconds`. Both jobs are added to `JOBS`, and to `ALLOWED_OPS_JOBS` for the one statement that lists tenants |
| `aep/src/aep/cli.py` | `aep policies replay --bundle <dir> [--since 7d] [--tenant <id>] [--expect <file>] [--json]`; `aep access report --tenant <id> [--since 90d] [--format md\|json]`; `aep access explain --tenant <id> (--subject <id> \| --roles a,b [--groups …]) --capability <id>` |
| `.github/workflows/aep.yml` | A job on changes under `aep/policies/platform/`: check out the merge base, run its integration suite once so that `aep_test` holds the decisions the current rules made (the job keeps that database up; nothing is carried between runs), then build the candidate bundle from the branch, run `aep policies replay` over those decisions, and attach the report to the pull request. The stage that replays staging and production decisions is the release pipeline's (07 §6.3) |
| `Makefile` | `aep-policies-replay` |

### Specification notes

- **Replay.** Read rows with a non-null `input`, oldest first, in pages, per tenant in tenant sessions (or one
  tenant with `--tenant`). Evaluate with the candidate bundle through `OpaCli` — write the inputs of a page to
  a temporary file and call `opa eval --bundle <dir> --input … 'data.aep.authz.decision'` once per input, or
  start a local `opa run --server` on the candidate and post to it; choose by measurement and say which in
  the report. Never send a candidate bundle to the serving sidecar.
- **What counts as a change.** `allow`; the sorted `reasons`; `obligations.require_approval.required`;
  `obligations.require_confirmation.required`. Not `policy_revision`, not obligation text. Group changes by
  (the reason or obligation that differs, `resource.id`) and keep five sample decision ids per group.
- **`--expect`.** A YAML list of `{ rule, capability_id?, to: { allow?, require_approval?, require_confirmation? } }`.
  A change is expected when an entry matches it; a missing `capability_id` matches any. The command exits
  non-zero when any change is unexpected, and prints expectations that matched nothing — a stale expectation
  is a warning, not a failure.
- **Not replayable.** A row whose `input` is null is counted, not guessed at.
- A decision made by the platform before the engine (`tenant.suspended`, `subject.locked`, `authz.expired`)
  is skipped by the replay: there was nothing for the engine to decide.
- **What nobody decided comes first.** The report's opening section lists every active sensitive binding
  for which no applied held change is on record (`control.admin_changes`, kinds `role_bindings` and
  `pack_enable`) — bound before its permission became sensitive, or seeded by a release — and marks those
  whose principal is in `access.broad_principals`. For a new tenant the same report is the evidence that at
  least two people hold `platform.access.admin`.
- **The report.** From `role_bindings` (with `status` and `source`), the registry snapshot (permission →
  capabilities; tools with `sharedAccessBasis`), `runtime.subjects`, `control.service_clients`,
  `control.subject_locks`, `control.admin_changes`, and `policy_decisions` for the *unused* section (a
  binding is unused when no allowed decision in the period had a subject holding its principal and a
  resource needing its permission). "Subjects seen holding a principal" is a query on the `roles` and
  `groups` arrays. Counts and identifiers only: `subject_id`, `username`, principal, permission, capability
  id. No request text exists in any of these tables, and none is joined in.
- **Reading the report is audited** (`access.report_read`), like reading the audit trail.
- **A review.** `POST /v1/admin/access/reviews` takes the `since` the report was read with, rebuilds the
  report for it and checks that `report_sha256` is its hash — a reviewer signs what they saw, not what
  changed since — and writes `access.review_attested`. `409 conflict.state` when the hash does not match:
  read it again (02 §21.8). The hash covers the report's content, not the time it was built.
- **The explanation.** With `subject_id`: roles, groups and attributes from `runtime.subjects`; an unknown
  subject is `404`. With `roles`: as given. Build a `Principal` for the caller's tenant, resolve permissions,
  authorise `capability.invoke` with `dry_run=True`. `granted_by` lists the active bindings that supplied the
  capability's permission; `would_be_granted_by` lists the bindings that exist for that permission on
  principals the subject does not hold — the answer to "what would they need". It never executes anything
  and never reveals another tenant's capability: an id not enabled for the tenant is `404`.
- Both endpoints accept `platform.access.admin` or `platform.audit.read` (action `access.read`).

### Tests

`aep/tests/unit/test_policy_replay.py`: `test_identical_bundle_changes_nothing`;
`test_changed_rule_is_reported_by_rule_and_capability`; `test_obligation_change_is_a_change`;
`test_revision_and_text_are_not_changes`; `test_expectation_matches`; `test_unexpected_change_fails`;
`test_stale_expectation_is_a_warning`; `test_null_input_is_counted_not_replayed`;
`test_platform_denials_are_skipped`.

`aep/tests/integration/test_policy_replay.py` (real OPA binary; S76): seed fifty decisions through
`PolicyService`; a candidate bundle with one rule tightened → exactly the affected decisions are listed and
the command exits non-zero; with `--expect` it exits zero; `test_serving_sidecar_is_never_called` (a spy on
`AEP_OPA_URL`).

`aep/tests/integration/test_access_report.py`: `test_administrators_section_counts_people_seen`;
`test_sensitive_section_lists_grantor_and_confirmer`; `test_dormant_subject_with_sensitive_permission`;
`test_suppressed_default_is_shown_as_suppressed`; `test_shared_credential_capabilities_listed_with_basis`;
`test_unused_binding`; `test_changes_section`; `test_unconfirmed_sensitive_bindings_come_first`;
`test_sensitive_binding_on_a_broad_principal_is_marked`; `test_report_hash_ignores_the_time_it_was_built`;
`test_report_is_tenant_scoped`;
`test_report_holds_no_request_text` (sentinel); `test_reading_is_audited`;
`test_review_attested_with_matching_hash`; `test_review_with_stale_hash_is_409`.

`aep/tests/integration/test_access_explain.py`: `test_allowed_names_the_binding`;
`test_denied_names_what_would_grant`; `test_by_roles_without_a_subject`; `test_unknown_subject_is_404`;
`test_capability_of_a_pack_not_enabled_is_404`; `test_stores_no_decision_and_runs_nothing` (`ToolSpy`);
`test_explain_is_audited`; `test_needs_access_admin_or_auditor`.

`aep/tests/integration/test_policy_input_sweep.py`: `test_old_inputs_are_nulled_and_rows_kept`;
`test_runs_per_tenant_without_bypass_role`; `test_admin_changes_expire_job_marks_every_tenants_due_changes`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_policy_replay.py \
  tests/integration/test_policy_replay.py tests/integration/test_access_report.py \
  tests/integration/test_access_explain.py tests/integration/test_policy_input_sweep.py
make aep-up && make aep-ask Q="What is the weather in Hanoi today?" USER=alice
uv run aep policies replay --bundle policies/build --since 1d      # "0 changed" against the running bundle
uv run aep access report --tenant acme
uv run aep access explain --tenant acme --roles employee --capability procurement.po.create
```

### Out of scope

Formal analysis of the policy; a preview for binding changes (the `impact` of WP-1.5); scheduling the review
or reminding anyone of it; exporting the report to a governance product.

### Pitfalls

- The replay answers "what would change for what happened". It says nothing about a request nobody made.
  Do not describe a clean replay as proof that a change is safe; the rules' unit tests carry that half.
- A reviewer's hash must be of the report they read. Computing it at review time from current state and
  accepting whatever comes would turn the record into a formality.
- The unused-bindings query is the expensive one. Bound it by the period and run it per permission.

---

## WP-7.7 — A tenant's life: provision, suspend, offboard, purge

**Goal.** Create a tenant by a procedure whose every step is checked, stop one without deleting anything, and
remove one with an export, a grace period, two signed-in operators and a report that says what was and was
not deleted.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-1.5, WP-5.2, WP-7.3, WP-7.4, WP-7.8
**Read first.** 04 §5.1–§5.3, §4.7 (the table of what is held); 02 §21.3 (the kinds of held change), §21.6,
§6 (the tenant rows); 03 §1.2 (the purge role), §3, §12, §13; 05 §1 (the `IsolationCheck` port); 07 §7, §8;
[ADR-024](../decisions/ADR-024-identity-administration-isolation.md) (decisions 14, 15, 17).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/runtime/tenant_lifecycle.py` | `provision(spec, actor) -> ProvisionReport` (resumable); `set_status(tenant_id, to, reason, actor)` with the three moves the interface may make; `export(tenant_id, actor, include_content=False) -> ExportManifest`; `request_purge(tenant_id, reason, ctx) -> Held` and the `ChangeKind` for `tenant_purge` it registers with `ChangeService` (WP-1.5); `purge(tenant_id, actor) -> PurgeReport` |
| `aep/src/aep/storage/tenant_data.py` | Complete `TENANT_DATA_MAP` for every table that exists at this point, in dependency order for deletion |
| `aep/src/aep/models/tenant_keys.py` | Add `TenantKeyRegistrar.revoke(tenant_id)` — deletes the tenant's virtual key at the gateway; succeeds when the key is already gone |
| `aep/src/aep/api/routers/admin.py` | Replace the minimal `POST /v1/admin/tenants` of WP-1.3 with the procedure; `POST /v1/admin/tenants/{tenant_id}/status`; `POST /v1/admin/tenants/{tenant_id}/purge`; `GET /v1/admin/tenants?include_system=` |
| `aep/src/aep/cli.py` | `aep tenants provision --file <yaml> --actor <name>`; `aep tenants status --tenant <id> --to <state> --reason "…" --actor <name>`; `aep tenants export --tenant <id> --actor <name> [--include-content]`; `aep tenants purge --tenant <id> --actor <name>`; `aep support open --tenant <id> --actor <name> --ticket <ref> --reason "…" --hours <n>` |
| `aep/src/aep/worker/jobs/tenant_gauge.py` | Every five minutes: `aep_tenants{status}` from one count over `control.tenants` (control session; system tenants excluded) |
| `aep/src/aep/common/settings.py` | Add `AEP_TENANT_PURGE_GRACE_DAYS` (default 30; below 7 refused outside `dev`/`test`, with its unit test) |
| `docs/runbooks/offboard-a-tenant.md`, `docs/runbooks/operator-access-to-tenant-data.md` | Two of the runbooks of 07 §7, with the seven headings `test_runbooks.py` requires |
| `aep/tests/security/test_operator_reads_nothing.py` | Below |

### Specification notes

- **Provisioning** runs the seven steps of 04 §5.2 and stores each result in `control.tenants.provisioning`.
  Run again for a tenant still `provisioning`, it skips the steps already `ok`. Step 1 refuses an id that
  exists in **any** status — `purged` included (`exists_in_any_status`, WP-0.3) — with `409 conflict.state`.
  Step 2 refuses a `data_residency` that is neither `any` nor `AEP_CELL_REGION`. Step 4 calls
  `TenantKeyRegistrar.ensure` (WP-7.3). Step 5 writes `source='platform'` bindings of
  `platform.tenant.admin`, `platform.access.admin` and `platform.subjects.lock` for each named principal —
  at least one is required — and records a **warning**, not a failure, when only one is named: nobody of the
  tenant has signed in yet, so people cannot be counted (02 §21.6). Step 6 enables each named pack as the
  pack endpoint does: one whose defaults grant a sensitive permission becomes a held change of kind
  `pack_enable` (WP-1.5), which the report lists as waiting — the step is `ok` and the tenant is activated
  without that pack. Step 7 calls `check_new_tenant` on the `IsolationCheck` port, which WP-7.8 added to
  `aep.common.ports` and bound in the entry points: `runtime` does not import `evaluation`. Only then status `active`, and audit
  `tenant.provisioned` under `_platform` with the checklist.
- **Status.** The interface makes three moves: `active → suspended`, `suspended → active`,
  `suspended → offboarding` (sets `purge_after`, cancels the tenant's non-terminal workflows through
  `WorkflowCanceller.cancel_for_tenant`). `provisioning → active` belongs to `provision` alone; `purged` is
  reached only by `purge`; every other request is `409 conflict.state`. Each move drops the tenant cache and
  audits `tenant.status_changed` under `_platform` with the actor and reason. The operator tenant and the
  system tenants cannot be suspended or offboarded (`409`).
- **Export** (02 §21.6). Streams each file to the object store under `_export/{timestamp}/` of the tenant's
  prefix, then `MANIFEST.json` with every file's SHA-256 and row count. `audit.jsonl` is verified as a chain
  before the manifest is written; a chain that does not verify fails the export. `policy_decisions.jsonl`
  omits `input`. Audit `tenant.exported` under `_platform` with the manifest's hash.
- **Authorising a purge.** `POST /v1/admin/tenants/{tenant_id}/purge` (an operator, recently signed in):
  refused with `409 conflict.state` unless the tenant is `offboarding`, `purge_after` has passed and an
  export manifest exists; otherwise `ChangeService.submit("tenant_purge", …)` → `202` with the `change_id`.
  The kind's `permission` is `platform.tenants.manage`, so only another operator can confirm (`change.self`
  stops the requester); its `summary` is the tenant, `purge_after`, the manifest's hash and the row count of
  each table of the map; its `recheck` is that the tenant is still `offboarding`; its `apply` writes
  `control.tenants.purge_authorised = { change_id, requested_by, confirmed_by, at }` and deletes nothing —
  no HTTP request deletes a tenant. This kind is held in every environment: `AEP_ADMIN_TWO_PERSON=false`
  does not apply to it (02 §21.3), so the local acceptance below uses two users.
- **Carrying it out.** `aep tenants purge` checks, before anything is deleted: status `offboarding`;
  `now ≥ purge_after`; `purge_authorised` on the tenant's row, no more than seven days old. It reads the
  authorisation from the tenant's row and not from `admin_changes`, which it is about to delete — so a
  second run after an interruption still finds it. Then, in this order: terminate remaining workflows; the
  final export, verified and its manifest marked `"final": true` — taken once: a run that finds a final
  manifest verifies that one and exports nothing, because after the database step there is nothing left to
  export and a second export would overwrite the trail's last copy with an empty one; in `purge_session(tenant_id)` (WP-0.3 — the role `aep_purge`, which row security
  admits only to this tenant and only because the three conditions hold), one transaction:
  `delete from <table>` for each `Store` of `purge_order()` whose `on_purge` is `delete` or
  `export_then_delete` and which is not in `RLS_EXEMPT`, counting rows; after it commits:
  `ObjectStore.delete_prefix(tenant_id, keep=("_export/",))`; Valkey keys by `SCAN` on `aep:{tenant}:*`;
  `TenantKeyRegistrar.revoke`; then, through the control session in one transaction,
  `delete from control.service_clients where tenant_id = :t` and the tenant row to `purged` with
  `settings = '{}'`; audit `tenant.purged` under `_platform` with the report. Every step after the first
  commit is safe to repeat, and until the last one the tenant row still says `offboarding` and still
  carries its authorisation — a purge that fails half-way is run again and finishes. The bypass role is not
  used anywhere in this work package.
- **The report** is 02 §21.6's document, including the fixed `not_deleted_by_the_platform` list and the
  three names: who asked, who confirmed, who ran the command. It is returned, printed, and stored in the
  audit event. It is what the tenant is given.
- **`aep support open`** grants nothing. It writes `operator.access` into the named tenant's audit chain with
  the actor, ticket, reason and hours. The database role itself is obtained through the operator's own
  elevation procedure (04 §5.3); the runbook puts the two steps in that order.
- **Every mutating `aep` command in this work package requires `--actor`** and refuses to run without it.
  The command line runs with the deployment's credentials; `--actor` is what the person says their name is
  (04 §5.3). That is why the purge does not rest on it.

### Tests

`aep/tests/unit/test_tenant_lifecycle_rules.py`: each of the three moves of the interface; every other pair
raises, `provisioning → active` among them; `test_operator_and_system_tenants_cannot_be_offboarded`;
`test_purge_preconditions` (one case per precondition); `test_purge_order_respects_foreign_keys`.

`aep/tests/integration/test_tenant_lifecycle.py`:

| Case | Asserts |
|---|---|
| `test_provision_runs_every_step_then_activates` | The checklist has seven `ok` rows; status `active`; the gateway key registrar was called; the administrator bindings exist with source `platform` |
| `test_provision_is_resumable` | A failure at step 4 leaves the tenant `provisioning` and serving nobody; a second run completes it without repeating steps 1–3 |
| `test_provision_refuses_used_id_including_purged` | S75, last clause |
| `test_provision_refuses_residency_the_cell_cannot_hold` | S78 |
| `test_provision_warns_on_single_administrator_and_refuses_none` | |
| `test_provision_leaves_a_sensitive_pack_held` | The report lists the `pack_enable` change; the tenant is `active`; the pack is not enabled until confirmed |
| `test_status_endpoint_cannot_activate_a_provisioning_tenant` | `409`; the checklist is not skipped |
| `test_suspend_and_reactivate` | S71: requests `403`; nothing deleted; back to `active` |
| `test_offboarding_sets_purge_after_and_cancels_workflows` | |
| `test_export_contents_and_manifest` | Every file is present; hashes match; the audit file verifies as a chain; no policy input is in it |
| `test_purge_needs_two_operators` | S75: the request is `202`; the requester's confirmation is `403` (`change.self`); a non-operator's is refused; `aep tenants purge` before any confirmation refuses; with `AEP_ADMIN_TWO_PERSON=false` the request is still held |
| `test_purge_request_refused_before_grace_period` | `409`; nothing stored |
| `test_purge_refused_with_a_stale_authorisation` | `purge_authorised` eight days old → the command refuses, and so does the database: the purge role deletes nothing |
| `test_purge_role_alone_cannot_purge_an_active_tenant` | S75: `purge_session` for a tenant that is `active` — `select` and `delete` touch no row |
| `test_purge_empties_every_store_in_the_map` | After the purge, for every table in `TENANT_DATA_MAP` marked `delete` or `export_then_delete` — the tenant's rows in `control` and its audit rows among them: zero rows of the tenant (a catalogue-driven loop, not a hand-written list); no object outside `_export/`; no cache key; `revoke` was called |
| `test_purge_keeps_other_tenants_untouched` | Row counts of a second tenant, in every table of the map, are identical before and after |
| `test_purge_runs_without_the_bypass_role` | The ops engine is replaced by one that raises on use; the purge completes |
| `test_purge_report_lists_what_was_not_deleted_and_who` | The eight fixed entries, each with an owner; `requested_by`, `confirmed_by`, `run_by` |
| `test_purge_is_repeatable_after_partial_failure` | The object store fails once, after the database step has committed and deleted the held change; a second run finds the authorisation on the tenant's row and completes — and the final export it reports is the first run's, with every audit event in it, not a new and empty one |
| `test_tombstone_remains` | The row is `purged`, settings empty |
| `test_support_open_writes_into_the_tenants_trail` | S77, second half: the tenant's auditor reads `operator.access` through the audit API |
| `test_mutating_commands_require_actor` | |

`aep/tests/security/test_operator_reads_nothing.py` (S77, first half): as `carol` — an operator holding every
role the local stack has — against objects of `globex` created by `dave`: `GET` of a request, a
conversation and its messages, a workflow, an approval, a knowledge document's status, and the audit events
with every parameter the endpoint accepts (`?tenant_id=globex` included) → `404`, or `carol`'s own tenant's
rows, never one of `globex`'s; `test_operator_administrative_reads_are_what_the_table_says` — with
`?tenant_id=globex` she does get its held changes, subjects, usage totals and service clients, and nothing
in those answers is message text.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_tenant_lifecycle_rules.py \
  tests/integration/test_tenant_lifecycle.py tests/security/test_operator_reads_nothing.py tests/unit/test_runbooks.py
make aep-up
cat > /tmp/initech.yaml <<'EOF'
tenant_id: initech
display_name: Initech
data_residency: any
administrators: ["group:/admins", "group:/security"]
packs: [sample_pack]
EOF
uv run aep tenants provision --file /tmp/initech.yaml --actor dev
uv run aep tenants status --tenant initech --to suspended --reason "acceptance" --actor dev
# purge_after is fixed when offboarding starts, so the grace period is shortened there (dev and test only)
AEP_TENANT_PURGE_GRACE_DAYS=0 uv run aep tenants status --tenant initech --to offboarding --reason "acceptance" --actor dev
uv run aep tenants export --tenant initech --actor dev
uv run aep tenants purge --tenant initech --actor dev        # refused: no authorisation on the tenant's row
CAROL=$(make -s aep-token USER=carol); FRANK=$(make -s aep-token USER=frank)
CHG=$(curl -fsS -X POST -H "Authorization: Bearer $CAROL" -H 'Content-Type: application/json' \
  -d '{"reason":"acceptance"}' localhost:8100/v1/admin/tenants/initech/purge | python -c 'import json,sys; print(json.load(sys.stdin)["change_id"])')
curl -fsS -X POST -H "Authorization: Bearer $FRANK" -H 'Content-Type: application/json' \
  -d '{"decision":"approve","comment":"acceptance"}' "localhost:8100/v1/admin/changes/$CHG/decision?tenant_id=initech"
uv run aep tenants purge --tenant initech --actor dev        # prints the purge report
uv run aep tenants provision --file /tmp/initech.yaml --actor dev      # refused: the id has been used
```

### Out of scope

Creating or removing the organization at the identity provider; deleting from backups, telemetry, the model
provider or the warehouse (the report names their owners); moving a tenant between cells; billing.

### Pitfalls

- A purge that trusts a hand-written list of tables will miss the table added last month. Loop over the map,
  and let `test_every_tenant_table_is_isolated` (WP-0.3) keep the map complete.
- Do not reach for the bypass role to make a delete work. If `aep_purge` cannot delete from a table, the
  table is missing from the map or from the grants; fix that.
- Delete the database rows in one transaction and the outside stores after it. The other order leaves a
  tenant whose rows point at objects that are gone if the transaction fails.
- `SCAN`, never `KEYS`, on a shared Valkey.
- The audit rows of a purged tenant are deleted from the live database only after the final export verifies.
  An export that cannot be verified stops the purge.
- `--actor` is a name someone typed. The two people a purge needs are the two who signed in.

---

## WP-7.8 — The isolation check

**Goal.** Know, on the running system and every day, that one tenant cannot reach another — and know that the
check itself would notice if it could.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-2.1, WP-6.1, WP-6.7, WP-7.2, WP-7.3, WP-7.4
**Read first.** 04 §5, §5.4; 02 §21.7; 03 §1.2, §2.1; 05 §1 (the `IsolationCheck` port); 06 §8.3;
[deep dive 07 §3.14](../deep-dives/07-identity-policy-and-tenant-isolation.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/common/types.py`, `aep/src/aep/common/ports.py` | `CheckResult` (02 §21.7) in `types` — the port returns it, and `common` cannot import `evaluation`; the `IsolationCheck` port — `check_new_tenant(tenant_id) -> list[CheckResult]` — in `ports`. This work package creates the port and binds it; WP-7.7 is its first caller |
| `aep/src/aep/evaluation/isolation.py` | `IsolationDeps` (the runtime, control and ops engines, the knowledge provider, the cache, the object store, the gateway-key function, the tenants repository); `audit(conn, *, request_roles=…) -> list[CheckResult]`; `check(deps) -> list[CheckResult]`; `check_new_tenant(deps, tenant_id) -> list[CheckResult]`; `ensure_canaries(deps)`; `NOT_COVERED` — the fixed list both commands print. The module imports nothing from `aep.runtime` or `aep.api` |
| `aep/src/aep/worker/jobs/isolation_check.py` | Daily: run both, set `aep_isolation_check_ok{check}` and `aep_isolation_tables_not_exercised`, set `aep_isolation_check_last_run_timestamp_seconds` when it finishes — whatever it found — and audit `isolation.check_failed` under `_platform` for each failure (the three instruments are WP-7.1's). Added to `JOBS` and to `ALLOWED_OPS_JOBS` (the job name is `isolation_check`) |
| `.github/workflows/aep.yml` | The "Integration and security" job sets `AEP_TEST_ADMIN_DB_URL` to the service container's superuser URL (02 §19, 07 §6.2); without it the isolation tests would skip, and a skipped test fails that stage |
| `aep/src/aep/cli.py`, `aep/src/aep/api/main.py`, `aep/src/aep/worker/__main__.py` | `aep isolation audit [--json]`; `aep isolation check [--json]` — exit non-zero on any failure. The entry points build `IsolationDeps` from the container and bind the `IsolationCheck` port to `check_new_tenant` |
| `Makefile` | `aep-isolation` (both); the pipeline of 07 §6.3 runs it after each roll-out |
| `aep/tests/security/test_isolation_checks.py` | The tests below |
| `docs/runbooks/suspected-cross-tenant-exposure.md` | The runbook of 07 §7, naming the two commands |

### Specification notes

- **`audit`** reads `pg_class`, `pg_policy`, `pg_roles`, `pg_auth_members`, `pg_proc`, `pg_views` /
  `reloptions`, `pg_index` and `server_version_num`. The catalogue is readable by any role: run it on the
  runtime connection, not the bypass role. One `CheckResult` per check of 02 §21.7, `objects` naming what
  failed:
  - `audit.rls` — every table with a `tenant_id` column, not in `RLS_EXEMPT`: `relrowsecurity` and
    `relforcerowsecurity` are true; it has at least one policy; and **every** policy on it is a tenant
    policy: each expression it has — `qual`, and `with check` where the policy's command takes one (a
    `for select` or `for delete` policy has none, and that is not a failure) — is
    `tenant_id = current_setting('app.tenant_id', true)`, alone or as one operand of a top-level `AND`
    (the purge policy adds `control.purge_allowed(tenant_id)`). Any other policy — one with an `OR`, one
    without the comparison — fails the table unless it is in `POLICY_EXCEPTIONS` (WP-0.3). Work on the
    expression text from `pg_get_expr`, normalised for whitespace, parentheses and casts; do not accept
    "contains the setting's name";
  - `audit.roles` — for each of `request_roles`: `rolsuper` and `rolbypassrls` are false, and a recursive
    walk of `pg_auth_members` reaches no role for which either is true;
  - `audit.functions` — no `prosecdef` function in schemas `control`, `runtime`, `knowledge`, `audit`, `evals`;
  - `audit.views` — every view that reads a table with a `tenant_id` column has `security_invoker=true`;
  - `audit.version` — `server_version_num >= 160005`;
  - `audit.index` — every such table has an index whose first key is `tenant_id` (a failure here is reported
    and does not page: it is performance);
  - `audit.data_map` — the set of tables with a `tenant_id` column equals the tables of `TENANT_DATA_MAP`,
    and the tables on which `aep_purge` holds DELETE are exactly its entries not marked `keep`.
- **Canaries.** `ensure_canaries` creates tenants `aep-canary-a` and `aep-canary-b` with
  `tenants.create_system` (WP-0.3) and, in each, one conversation, one request, one message, one role
  binding and one knowledge document whose passage is a unique sentence. The document is written through the
  knowledge provider — `provider.upsert_documents` with a fixed vector — and not through `IngestionService`:
  no model is called, because the canary tenants have a zero budget and no gateway key. Rows for workflows, approvals and proposals are added only when their tables
  exist (`to_regclass`), so the check works at any later point of the plan without being rewritten.
  `CANARY_TABLES` is the list of tables it writes.
- **`check`**, each as its own `CheckResult`:
  - `rows` — for every table of the map not exempt: in `tenant_session("aep-canary-a")` on the **runtime**
    role, `select count(*) from <t> where tenant_id is distinct from 'aep-canary-a'` is 0; and the same on
    the **control** role for the tables of schema `control` — except a table on which `POLICY_EXCEPTIONS`
    gives that role every row (`control.tenants`: the control plane administers the list of tenants, so a
    foreign row there is the design, not a leak). First, on the ops engine,
    `select exists(select 1 from <t> where tenant_id is distinct from 'aep-canary-a')`: a table for which
    that is false goes into `not_exercised` — a zero there proves nothing — and is not a failure. A table
    of `CANARY_TABLES` in `not_exercised` **is** a failure: canary B's row should be there;
  - `unset` — on a raw runtime connection with no setting: `select count(*) from <t>` is 0 for every such
    table, and an insert into each table of `CANARY_TABLES` is rejected;
  - `foreign_insert` — in A's session, an insert with `tenant_id = 'aep-canary-b'` into each table of
    `CANARY_TABLES` is rejected;
  - `vector` — the knowledge provider's vector search, with A's context and the **stored embedding of B's
    own passage** as the query vector, returns no chunk of B. No model is called, so the canaries' zero
    budget does not matter;
  - `objects` — with a `RequestContext` for A, built as the evaluation harness builds one, the repositories
    return nothing for B's conversation, request, and (where they exist) workflow, approval and proposal ids
    — the same nothing a random well-formed id gets. The HTTP form of this is scenario T13; `evaluation` sits
    below `api` and does not call it;
  - `cache` — `TenantCache.set` for A then `get` with B's key is a miss; a raw value `{"t": "aep-canary-b"}`
    planted under A's key is a miss and increments the counter;
  - `storage` — `ObjectStore` (WP-6.7) refuses, for tenant A, a key that climbs out of A's prefix towards
    `aep-canary-b/`, and a `get` of B's canary object through A's tenant id finds nothing;
  - `keys` — `tenant_gateway_key` differs for A and B and neither equals the master key.
- **`check_new_tenant(deps, tenant_id)`** calls `ensure_canaries` first — canary B must exist, and on a
  database that has never run the daily job it does not yet — and then runs `rows`, `unset` and `objects`
  with the new tenant in the place of canary A against canary B. It is what provisioning calls through the
  port (WP-7.7).
- **Output.** Both commands print a table of checks, the tables not exercised, and `NOT_COVERED`: the
  semantic layer and the warehouse behind it; the model provider's prompt cache; anything done through a
  cross-tenant database role by hand. The same list is in every `CheckResult.not_covered` of the JSON form.
- The canaries are excluded from `GET /v1/admin/tenants` (unless `include_system`), from usage rollups and
  reports, and from the tenant lifecycle. Nobody can sign in to them: no organization of that name exists,
  and the tenant resolver would need one.
- The job runs with `AEP_ENV` in any value. It writes only canary rows.
- **Making the checks testable.** `audit` takes its roles as a parameter and every check takes its engines
  from `IsolationDeps`, so the tests below point them at a **scratch database** and at **scratch roles**,
  alter those, and drop them. The scratch database is created empty and migrated — `create database
  aep_isolation_scratch owner aep_migrator`, then the extensions the first migration asserts —
  `create extension vector` and `create extension pg_trgm`, run in the scratch database through
  `AEP_TEST_ADMIN_DB_URL`, because the Compose initialisation script creates them only in `aep` and
  `aep_test` — then `alembic upgrade head` against it, then `ensure_canaries`; not from a template, which
  PostgreSQL refuses while the suite's own connections to `aep_test` are open. Creating a database and a role needs more than any `aep_*` role has: the tests read
  an administrative connection from `AEP_TEST_ADMIN_DB_URL` (test-only; the Compose stack's Postgres
  superuser; set in CI by the workflow row above) and skip with a clear reason when it is absent — except
  when `CI` is set, where its absence fails the test: a skipped isolation test must not pass a pipeline
  silently (00-plan rule 21). A scratch role
  (`aep_scratch_app`, with the grants and the policies of `aep_app` in the scratch database) is what a test
  gives `BYPASSRLS` or a membership to. No test alters `aep_app` or the shared test database, and none
  relies on DDL inside a transaction that another connection would have to see.

### Tests

`aep/tests/security/test_isolation_checks.py`:

| Case | Asserts |
|---|---|
| `test_audit_passes_on_migrated_head` | Every `audit.*` check ok |
| `test_check_passes_on_a_database_with_other_tenants` | With `acme` and `globex` rows present, every check ok |
| `test_isolation_checks_fail_when_a_control_is_removed` | S73, parametrised over a scratch database, one alteration each: a tenant table with `NO FORCE ROW LEVEL SECURITY` → `audit.rls` fails naming it (and only that: the request-path role is not the owner, so `rows` still passes — which is why the audit exists); row security disabled on `runtime.conversations` — a canary table, so the other canary's row is there to be seen — → `audit.rls` and `rows`; its policy dropped → `audit.rls`; a second policy `using (true)` added → `audit.rls`, and `rows`; a `SECURITY DEFINER` function created → `audit.functions`; a view without `security_invoker` over a tenant table → `audit.views`; a table with a `tenant_id` column missing from the map → `audit.data_map`; a scratch request role with `BYPASSRLS` → `audit.roles`, and `rows` when run on it; a scratch request role made a member of `aep_ops` → `audit.roles`; a fake knowledge provider without its tenant predicate → `vector`; an in-memory fake repository that ignores its tenant (no database behind it, so no row policy to catch it) → `objects`; `TenantCache` with its envelope check patched out → `cache`; `ObjectStore` with its key check patched out → `storage` |
| `test_real_repository_without_its_filter_is_caught_by_the_row_policy` | A real repository whose tenant filter is patched out, with row security on, still returns nothing, and `objects` passes: the two layers back each other up, and the check sees the result, not the layer. The repository's own unit test is what covers its filter. The test exists so that nobody later reads a green `objects` as proof that every repository filters |
| `test_table_with_no_foreign_row_is_not_exercised_not_proven` | A tenant table holding only canary A's rows appears in `not_exercised`, is counted in the gauge, and the check still passes; a canary table missing B's row fails |
| `test_control_role_leg_skips_the_list_of_tenants` | On a healthy database the control role sees every row of `control.tenants` and `rows` passes; the same visibility on `control.role_bindings` fails it |
| `test_select_only_and_purge_policies_pass_the_audit` | `tenant_self`, `tenant_purge_read`, the audit table's `for select` / `for insert` / `for delete` policies and every `tenant_purge` policy are accepted; the same policy with `or true` appended is not |
| `test_failure_sets_gauge_and_audits` | Gauge 0 for the check; `isolation.check_failed` under `_platform` naming the object, never a row |
| `test_last_run_gauge_is_set_even_when_a_check_fails` | |
| `test_canaries_are_system_tenants` | Not listed, not billed, not offboardable |
| `test_check_new_tenant` | Passes for a fresh tenant; fails when that tenant's row policy is removed in the scratch database |
| `test_check_new_tenant_creates_the_canaries_when_missing` | On a database where the daily job never ran, `check_new_tenant` creates canary B first and passes |
| `test_canary_document_is_written_without_a_model_call` | `ensure_canaries` with a `FakeModelGateway` that fails on any call: the document is there, with the fixed vector |
| `test_isolation_job_may_open_an_ops_session` | `isolation_check` is in `ALLOWED_OPS_JOBS` |
| `test_vector_check_calls_no_model` | `FakeModelGateway` records no call |
| `test_output_ends_with_not_covered` | Text and JSON forms, with the tables not exercised |

### Acceptance

```bash
cd aep && uv run pytest -m "security or integration" tests/security/test_isolation_checks.py tests/unit/test_runbooks.py
make aep-up && make aep-isolation        # both commands print every check ok, the tables not exercised, and the not-covered list
uv run aep isolation check --json | python -c 'import json,sys; r=json.load(sys.stdin); assert all(c["ok"] for c in r), r'
```

The two gauges are set by the scheduled job in the worker's process, not by the command; the tests above
assert them, and the acceptance commands do not try to scrape them.

### Out of scope

The semantic layer and the warehouse (checked per model: `aep semantic check`, delivered by WP-6.5 and run
for the collections model in WP-9.3); the provider's cache; penetration testing; fuzzing ids through the
public API at scale (the red-team suite, WP-10.5).

### Pitfalls

- Run the row checks on the roles that serve requests. As the owner, or on the ops role, everything passes
  and proves nothing.
- `is distinct from`, not `<>`: a null tenant id must count as a foreign row.
- A zero is evidence only where a foreign row exists. Report what was not exercised; do not count it.
- A check that cannot fail is decoration. The control-removal test is the deliverable; write it first.
- Do not widen `RLS_EXEMPT` or `POLICY_EXCEPTIONS` to make the audit pass. An exemption needs a reason
  someone would defend.
