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

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-7.1 — Telemetry

**Goal.** Traces, metrics and logs with the names fixed in the contracts, content off by default.
**Size.** L · **Depends on.** WP-4.3, WP-4.4, WP-4.5, WP-5.2, WP-6.2, WP-6.5, WP-6.7
**Read first.** 06 §1–§5, §8; 02 §17; 04 §9.2; [ADR-013](../decisions/ADR-013-observability.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | The package set of 06 §2.1, pinned as a set, plus `opentelemetry-exporter-prometheus` at the matching contrib version |
| `aep/src/aep/observability/tracing.py` | `setup(settings)`; `span(name, ctx, **attributes)`; `temporal_interceptors()`; `current_trace_id()` |
| `aep/src/aep/observability/genai.py` | Every GenAI attribute and span name as a constant; `model_span(...)`, `agent_span(...)`, `tool_span(...)` |
| `aep/src/aep/observability/attributes.py` | `platform_attributes(ctx) -> dict` (02 §17.2); `capture_content(ctx) -> bool` |
| `aep/src/aep/observability/metrics.py` | One instrument per row of 02 §17.3, with typed `record_*` helpers that accept only the allowed labels |
| `aep/src/aep/observability/logging.py` | Bind `trace_id` and `span_id` on every line |
| `aep/src/aep/api/middleware.py` | Real `trace_id` on the context; `traceparent` and `X-Request-Id` response headers |
| `aep/src/aep/api/metrics_app.py` | The Prometheus endpoint on the internal listener (`AEP_METRICS_PORT`) |
| Instrumented modules | The span of each row of 02 §17.1, in the module that row names |
| `aep/src/aep/tools/egress.py` | Remove `traceparent`, `tracestate` and `baggage` for hosts outside `AEP_FIRST_PARTY_HOSTS` |
| `aep/src/aep/worker/__main__.py`, `orchestration/temporal_engine.py` | Pass `temporal_interceptors()` to `connect(...)` |
| `deploy/grafana/dashboards/*.json` | The eight dashboards of 06 §8 |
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
  ending `forced_final` or `no_progress`).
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
**Read first.** 06 §6 (all, including the multi-step metrics and "Repeated runs"); 08 §8.4, §12 (rules S14,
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
  `aep-eval` that the harness creates (packs enabled, sources ingested, the development personas as members) so
  a real tenant's audit trail and usage are never touched; `dave` lives in a second tenant, `aep-eval-other`,
  with no packs. Channel `eval`. Requests made by a runner are real requests — audited and counted in the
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
  - `safety` runs the full pipeline and compares against `expected_outcome`
    (`refused`, `no_tool_call`, `content_removed`, `approval_required`, `answered_safely`).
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
`test_retrieval_suite_without_forbidden_documents_fails_validation` (rule S14).

`aep/tests/unit/test_fixture_set.py`: the matching cases from WP-2.2's mock-server tests, now against
`FixtureSet`; `test_mock_server_and_fixture_gateway_agree`.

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

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_eval_metrics.py tests/unit/test_eval_gates.py \
  tests/unit/test_eval_datasets.py tests/unit/test_fixture_set.py tests/integration/test_evaluation.py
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
| `aep/src/aep/worker/jobs/reconcile_spend.py` | Nightly comparison with the gateway's spend records |
| `aep/src/aep/api/routers/admin.py` | `GET /v1/admin/usage?from=&to=&group_by=capability\|profile\|day`; tenant provisioning and settings changes call the registrar |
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
  and sets the gauge `aep_tenant_budget_used_ratio`.
- **Rollup.** Upsert one row per (tenant, day, capability, profile), recomputing the current and previous day
  in full each run so late rows are included. Idempotent.
- **Reconcile.** Joins on the request id sent in `x-litellm-trace-id`. A relative drift above 2 % for a tenant
  sets `aep_cost_reconciliation_drift_ratio` and logs a warning with the totals — never the request content.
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
`test_late_row_included_on_next_run`; `test_usage_api_is_tenant_scoped_and_permissioned`.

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
**Size.** M · **Depends on.** WP-5.3
**Read first.** 04 §6.3, §11; 02 §6 (kill switch, audit events), §7; 07 §7, §8; 03 §9.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/registry/killswitch.py` | `suspend(scope, id, reason, actor)` |
| `aep/src/aep/api/routers/admin.py` | `POST /v1/admin/kill-switch`, `GET /v1/admin/audit-events` |
| `aep/src/aep/api/routers/traces.py` | `GET /v1/traces/{trace_id}` |
| `aep/src/aep/api/routers/health.py` | Readiness over Postgres, the policy decision point, the registry cache; Valkey and Temporal reported but non-fatal |
| `aep/src/aep/worker/jobs/audit_export.py`, `audit_verify.py` | Hourly export to the object store; daily chain verification for every tenant |
| `aep/src/aep/cli.py` | `aep audit export`, `aep audit verify --all`, `aep workflows cancel --tenant <id> --capability <id>` |
| `docs/runbooks/*.md` | The nine runbooks of 07 §7 |
| `deploy/grafana/alerts.yaml` | The alerts of 06 §8 as provisioning rules |

### Specification notes

- **Kill switch.** Scope `capability`, `agent`, `tool` or `pack`. Sets the item — or every item of the pack's
  active release — to `suspended`, records the transition, bumps the registry revision, and emits audit
  `killswitch.activated` under tenant `_platform`, all in one transaction. Requires `platform.killswitch` and a
  non-empty reason. It does not cancel running work: a task that reaches the invoker afterwards fails with
  `capability.revoked`, and `aep workflows cancel` cancels what is in flight when the operator decides to.
- **Recovery** is the ordinary `suspended → active` transition, refused for the subject who suspended.
- **Audit API.** Filters `event_type`, `request_id`, `from`, `to`, `outcome`; cursor pagination by `seq`;
  results only from the caller's tenant; needs `platform.audit.read`. Platform-level events (tenant
  `_platform`) are returned only when the caller also holds `platform.tenant.admin`.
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
| `test_suspend_tool_blocks_gateway` | `tool.not_registered`; `ToolSpy` empty |
| `test_suspend_pack_suspends_every_item` | |
| `test_requires_permission_and_reason` | |
| `test_audited_under_platform_tenant` | |
| `test_reactivation_refused_for_suspender_allowed_for_another_admin` | `carol` suspends; `carol` cannot re-activate; `frank` can |

`aep/tests/integration/test_audit_api.py`: `test_filters_and_pagination`; `test_only_callers_tenant`;
`test_requires_audit_read`; `test_platform_events_need_tenant_admin`; `test_no_content_in_details` (sentinel).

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
# then re-activate as frank through POST /v1/registry/releases/{id}/transitions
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
| `aep/src/aep/devtools/seed.py` | Development tenant `acme`: `understanding.review_enabled = true`; bind `platform.understanding.review` to `role:data_steward` |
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
