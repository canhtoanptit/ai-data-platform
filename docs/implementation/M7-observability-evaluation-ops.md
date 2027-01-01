# M7 — Observability, Evaluation and Operations

**Outcome.** One trace follows a request from ingress to answer. Quality is measured per component and gates
releases. Cost is attributed and capped per tenant. Operators can stop a capability in seconds and have a
runbook for each failure that matters. What users were told is judged by the use case's expert on a weekly
sample, a judging model is believed only as far as it has been measured against that expert, and each capability has
an objective its four-week figure is held to.

This milestone has ten work packages: WP-7.1 telemetry, WP-7.2 evaluation, WP-7.3 cost and budgets, WP-7.4
operations, WP-7.5 feedback and the review of questions, WP-7.6 access evidence, WP-7.7 a tenant's life, WP-7.8
the isolation check, WP-7.9 reviewing answers (the request record and the expert's queue) and WP-7.10 judges,
live checks and the quality figure.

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
- A comparison of two evaluation runs is made case by case, with an interval beside every share and a sign
  test on the flips — `test_live_baseline_uses_the_sign_test_not_a_point_drop`; there is no `--max-regression`.
- Answers are reviewed under the same rules as the person who asked, and no one reviews their own —
  `tests/security/test_quality_access.py` (scenarios S81–S84 and S88).
- A suite cannot be made to pass by deleting its failing cases —
  `test_removing_a_case_from_the_dataset_fails_the_comparison_in_mock_mode` — and the sample pack's share gates
  carry `minCases` equal to their case counts.
- Every alert rule names a receiver that the routing file knows — `test_every_rule_has_a_known_receiver`.
- A judge with no valid measurement for the model it runs on decides nothing —
  `test_s85_unvalidated_judge_fail_adds_nothing_to_the_queue` (scenario S85).

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-7.1 — Telemetry

**Goal.** Traces, metrics and logs with the names fixed in the contracts, content off by default.
**Size.** L · **Depends on.** WP-4.3, WP-4.4, WP-4.5, WP-5.2, WP-5.6, WP-5.7, WP-5.8, WP-6.2, WP-6.5, WP-6.7
**Read first.** 06 §1–§5 (including §2.4 and §5.2), §8; 02 §15 (content by reference), §17; 03 §5
(`model_calls.content_ref`, `content_expires_at`), §13; 04 §9.2, §9.6 (reading what a model was shown);
[ADR-013](../decisions/ADR-013-observability.md); [ADR-025](../decisions/ADR-025-quality-operating-model.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | The package set of 06 §2.1, pinned as a set, plus `opentelemetry-exporter-prometheus` at the matching contrib version |
| `aep/src/aep/observability/tracing.py` | `setup(settings)`; `span(name, ctx, **attributes)`; `temporal_interceptors()`; `current_trace_id()` |
| `aep/src/aep/observability/genai.py` | Every GenAI attribute and span name as a constant; `model_span(...)`, `agent_span(...)`, `tool_span(...)` |
| `aep/src/aep/observability/attributes.py` | `platform_attributes(ctx) -> dict` (02 §17.2); `capture_level(ctx) -> Literal["metadata_only", "reference", "full"]` — calls `effective_content_capture(platform, tenant)` of `aep/common/settings.py` (WP-1.1: the lower of `AEP_CONTENT_CAPTURE` and the tenant's `content_capture` on the order `metadata_only < reference < full`; no second implementation here); `capture_content(ctx) -> bool`, true only when the level is `full` |
| `aep/src/aep/observability/evaluation.py` | `record_evaluation(name, label, value, *, request_id, trace_id)` — emits the `gen_ai.evaluation.result` event of 02 §17.2 on a span `aep.evaluate` linked to the request's trace: `gen_ai.evaluation.name`, `gen_ai.evaluation.score.label` (`pass`, `fail`, `unknown`) and `gen_ai.evaluation.score.value` (1.0, 0.0, absent for `unknown`); it accepts no explanation text. WP-7.9 and WP-7.10 call it |
| `aep/src/aep/models/capture.py`, `aep/src/aep/models/litellm_gateway.py`, `aep/src/aep/models/usage.py` | `ContentCapture.write(ctx, request, result) -> Captured \| None`. At level `reference` the gateway client passes the messages and reply of each `chat` and `structured` call **made for a request** (a `ModelCallContext` with a `request_id`) — never `embed` or `rerank`, whose inputs are documents and belong to no request — through `redact()` and writes them as one object under the tenant's prefix (`ObjectStore.put`, WP-6.7; key `captured/{request_id}/{call_id}.json`), and `UsageRecorder` stores the key as `model_calls.content_ref` and `content_expires_at = now + retention.captured_content_days`; the `chat` span carries `aep.content.ref` and nothing else of the content. A failure to write is logged without content, counted in `aep_content_capture_errors_total`, and never fails the call |
| `aep/src/aep/worker/jobs/retention.py` | Extends `retention_sweep`, whose owner is WP-6.3: for each tenant, the `model_calls` rows with `content_expires_at < now()` — delete the object, null `content_ref` and `content_expires_at`, as 03 §13 states. `erase_subject` (WP-6.3, `memory/erasure.py`) deletes that subject's captured objects at once |
| `aep/src/aep/observability/metrics.py` | One instrument per row of 02 §17.3, with typed `record_*` helpers that accept only the allowed labels. The in-process counters that earlier work packages increment through `aep/observability/counters.py` (WP-0.3) — `aep_subject_locks_total`, `aep_cache_tenant_mismatch_total`, `aep_ratelimit_failopen_total` among them — are exported here as the metrics of the same name: `counters.inc` becomes a call to the instrument, and the tests that read `counters.value` keep working |
| `aep/src/aep/observability/logging.py` | Bind `trace_id` and `span_id` on every line |
| `aep/src/aep/api/middleware.py` | Real `trace_id` on the context; `traceparent` and `X-Request-Id` response headers |
| `aep/src/aep/api/metrics_app.py` | The Prometheus endpoint on the internal listener (`AEP_METRICS_PORT`) |
| Instrumented modules | The span of each row of 02 §17.1, in the module that row names |
| `aep/src/aep/tools/egress.py` | Remove `traceparent`, `tracestate` and `baggage` for hosts outside `AEP_FIRST_PARTY_HOSTS` |
| `aep/src/aep/worker/__main__.py`, `orchestration/temporal_engine.py` | Pass `temporal_interceptors()` to `connect(...)` |
| `deploy/grafana/dashboards/*.json` | The nine dashboards of 06 §8 other than Quality, Guards among them — a dashboard is queries over metric names, so it does not wait for the work packages of milestone 6 that emit them. The tenth, Quality, arrives with WP-7.10 |
| `Makefile` | `aep-dashboards` |
| `deploy/compose/aep.yml` (`otel-lgtm`), `deploy/keycloak/aep-realm.json`, `deploy/keycloak/bootstrap.py` | Grafana signs in against the realm (07 §2.7): `GF_AUTH_GENERIC_OAUTH_ENABLED=true`, `…_CLIENT_ID=grafana`, `…_CLIENT_SECRET`, `…_AUTH_URL`, `…_TOKEN_URL`, `…_API_URL`, `…_ROLE_ATTRIBUTE_PATH` over the token's realm roles mapping the operator's roles to `Admin` and `Editor` and nothing to a role, and `…_ROLE_ATTRIBUTE_STRICT=true` so that a user with no such role is refused; the confidential client `grafana` in the realm (code flow with PKCE). The generic OAuth page does not say which edition; the acceptance signs in through the realm, and a refusal leaves the link saying a second sign-in follows. In Kubernetes the same settings are WP-10.2's values |

### Specification notes

- **Setup** exactly as 06 §2.1: one `TracerProvider`, `BatchSpanProcessor`, OTLP/HTTP exporter; FastAPI, httpx
  and SQLAlchemy instrumentation; a `MeterProvider` with a 15-second OTLP reader and the Prometheus reader.
  With `AEP_OTEL_ENABLED=false`, install no-op providers — instrumentation calls stay in place.
- **No LLM auto-instrumentation.** Model, agent and tool spans are created by the three helper functions in
  `genai.py`, called from the model gateway, the agent runtime and the tool gateway.
- **Attributes.** Every platform span gets `platform_attributes(ctx)`. `aep.subject.ref` is the pseudonymous
  reference; `subject_id`, username and e-mail are never attributes. On error: span status `ERROR` and
  `aep.error.code`; the exception message is recorded only for `PlatformError` (whose messages are safe).
- **Content.** Three levels (06 §2.4). `capture_level(ctx)` is `effective_content_capture(platform, tenant)` (WP-1.1):
  the lower of the platform ceiling and the tenant's `content_capture`, in the order `metadata_only` < `reference` < `full`. At `metadata_only` nothing is
  kept. At `reference` the exchange of each model call is written by `ContentCapture` as above and only
  `aep.content.ref` reaches the span — no content attribute is set. `capture_content(ctx)` is true only at
  `full` (`AEP_CONTENT_CAPTURE=full` **and** the tenant's `content_capture` `full`), and only then are the
  five content attributes of 02 §17.2 set, after `redact()`. `AEP_CONTENT_CAPTURE=full` outside `dev` and
  `test` is refused at start-up (WP-0.1); `reference` is allowed everywhere. The `retention.captured_content_days`
  key (1–30, default 14) is a `TenantSettings` field since WP-1.1. The objects are read by nothing in this work
  package: the request record (WP-7.9) is their only reader.
- **Workbench grouping attributes** (06 §5.2) are set on every platform span, not only the root:
  `gen_ai.conversation.id` = the conversation id, `aep.subject.ref`, and for Langfuse `langfuse.user.id` = the
  pseudonymous `subject_ref`, `langfuse.session.id` = the conversation id, `langfuse.trace.tags` =
  `[tenant, execution_mode, capability]`, `langfuse.environment` = `AEP_ENV`, `langfuse.release` = the git
  SHA. They cost nothing when no workbench is connected.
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
  `aep_tool_duration_seconds` at the `# metric:` comment in `aep.tools.gateway` (WP-3.2 recorded the
  duration on the row and left the histogram to this work package);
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
  The sixteen instruments that deep dive 08 added to 02 §17.3 follow the same rule. This work package records
  `aep_content_capture_errors_total` itself (`ContentCapture`, above). The others are created here and
  recorded later: `aep_model_profile_retires_in_days` and `aep_model_served_mismatch_total` by the daily job
  of WP-7.4; `aep_quality_review_items_total`, `aep_quality_verdicts_total`, `aep_quality_failures_total`,
  `aep_quality_reviews_open`, `aep_quality_review_oldest_open_seconds`, `aep_quality_review_seconds` and
  `aep_implicit_signals_total` by `aep.quality` (WP-7.9); `aep_quality_figure`, `aep_quality_objective_state`,
  `aep_evaluator_results_total`, `aep_evaluator_validated`, `aep_evaluator_agreement_ok` and
  `aep_evaluator_skipped_total` by WP-7.10. `aep_quality_review_seconds` is a histogram like
  `aep_approval_review_seconds` and takes its buckets from 1 second (1, 2, 5, 10, 30, 60, 300, 1800) — the
  share of verdicts given within 10 seconds is read from it. Labels are those of 02 §17.3 — among them
  `tenant` on `aep_implicit_signals_total`, `aep_quality_reviews_open`, `aep_quality_review_oldest_open_seconds`,
  `aep_quality_figure`, `aep_quality_objective_state` and `aep_evaluator_agreement_ok`, and `bound` (`value`,
  `low`, `high`) on `aep_quality_figure`; `test_labels_are_only_the_documented_ones` reads them from the catalogue.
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
| `test_content_needs_platform_and_tenant_consent_and_is_redacted` | The four combinations of platform ceiling and tenant setting at `full`; content attributes set only when both are `full`, and after `redact()` |
| `test_capture_level_is_the_lower_of_ceiling_and_tenant` | Every pair of the three values: the lower one wins; a tenant at `full` under a ceiling of `reference` is `reference`; the function called is `effective_content_capture` |
| `test_embed_and_rerank_are_never_captured` | At `reference`, an `embed` and a `rerank` call write no object and leave `content_ref` null; a `chat` call with no `request_id` (a system call) writes none either; a `structured` call for a request writes one |
| `test_reference_level_writes_one_object_per_call_and_only_the_key_reaches_the_span` | A request with two model calls at `reference`: two objects under the tenant's prefix holding the redacted messages and reply; each `model_calls` row has `content_ref` and `content_expires_at` (now + `retention.captured_content_days`); each `chat` span has `aep.content.ref` and none of the five content attributes |
| `test_metadata_only_writes_nothing` | No object, `content_ref` null, no `aep.content.ref` |
| `test_capture_failure_is_counted_and_never_fails_the_call` | The object store raises: the call succeeds, `aep_content_capture_errors_total` is 1, `content_ref` is null, the log line holds no content |
| `test_record_evaluation_emits_the_event_without_text` | One `gen_ai.evaluation.result` event on a span `aep.evaluate` linked to the request's trace; name, label and value as given; `unknown` has no value; no other attribute |
| `test_subject_id_is_never_an_attribute` | |
| `test_error_sets_status_and_code` | |
| `test_trace_crosses_api_and_worker` | Local Temporal test server: activity spans share the request's trace id |
| `test_traceparent_not_sent_to_third_party_host` · `test_traceparent_sent_to_first_party_host` | |
| `test_no_sensitive_content_in_telemetry` | Distinct sentinel strings placed in the user text, a tool argument, a tool output, a retrieved chunk, a model reply and a bearer token; after a full request none occurs in any captured log line, span attribute, span event or metric label |

`aep/tests/integration/test_metrics.py` (`InMemoryMetricReader`): `test_request_counter_and_duration`;
`test_stage_durations_recorded_for_each_stage`; `test_tool_execution_and_retry_counters`;
`test_model_tokens_and_cost`; `test_policy_decisions_by_reason`; `test_guard_findings`;
`test_labels_are_only_the_documented_ones` (iterate every exported data point; fail on an unknown label key or
on a value that looks like a ULID, an e-mail address or free text); `test_every_row_of_the_catalogue_is_an_instrument`
(each metric name of 02 §17.3, the sixteen of deep dive 08 among them, exists in `observability/metrics.py`).

`aep/tests/unit/test_dashboards.py`: every dashboard file is valid JSON, has a `uid`, and every metric it
queries exists in `observability/metrics.py`; `test_nine_dashboards_are_present` (the files of 06 §8 other than
Quality — WP-7.10 adds the tenth and changes the count).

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

Tail sampling and production collector topology (WP-10.2), the engineering workbench and its collector
exporters — Langfuse, Opik, MLflow (WP-10.3), the Quality dashboard (WP-7.10), reading captured content (the
request record, WP-7.9), alert routing (WP-7.4 labels the rules; the deployment's `routes.yaml` is its own).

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
**Read first.** 06 §6 (all, including the multi-step metrics, "When a single case passes", "Repeated runs" and
§6.3 on invariants, estimates and regressions); 08 §8.4, §12 (rules SF14, K10, K11, K15);
[deep dive 08 §3.8](../deep-dives/08-evaluation-and-observability.md); 03 §11 (`evaluation_runs`,
`evaluation_cases`); 05 §12.4; 02 §14.4, §14.7, §5.1 (`plan_only`), §8.7.

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0010_evals.py` | `evals.evaluation_runs` — with `baseline_approved_at`, `baseline_approved_by`, `baseline_counts`, **`status` (`queued`, `running`, `completed`, `failed`), `started_by` and `start_id`, and the nullable result columns and the partial unique index of 03 §11 that WP-8.1's release checks use; every reader of this work package (the gate, the baseline selection, the comparison) reads `status = 'completed'` rows only** — and the index on them — and `evals.evaluation_cases` (03 §11): one row per case and trial, no input or output text; platform-level, no row security |
| `aep/src/aep/models/fixtures.py` | `FixtureSet.load(dirs)`, `.match(messages)` — moved out of `devtools/mock_llm.py`, which now imports it |
| `aep/src/aep/models/fake.py` | `FixtureModelGateway` — answers from the same fixture files, in process |
| `aep/src/aep/evaluation/models.py` | `SuiteSpec` (with `gates[].minCases`), one case model per suite type (each with an optional `id` and `critical: bool = false`), `MetricValue` (a value with its count `n` and, for a share, its interval), `GateResult` (with `counted: bool`, true unless a gate is reported only), `CaseResult` (`case_id`, `trial`, `passed`, `outcome`, `critical`, `details`), `RunReport` |
| `aep/src/aep/common/stats.py` | WP-1.2 created this module with `wilson(k, n, z=1.96) -> (low, high)` (it lives in `common` because the validator may not import `evaluation`). This work package **adds** `sign_test(b, c) -> float` and `corrected_rate(p, tpr, tnr) -> float` (06 §6.8; used by WP-7.10) to the same file, and uses all three from there |
| `aep/src/aep/evaluation/datasets.py` | JSONL loading with per-type validation and line-numbered errors — built on `evaluation/cases.py` (WP-6.6), which already holds the `retrieval` and `grounding` case models |
| `aep/src/aep/evaluation/personas.py` | Exists since WP-6.5 (the development users of 04 §2.4 as `Principal`s); used here for `as_user` — extend only if a suite needs a user it lacks |
| `aep/src/aep/evaluation/egress.py` | `EgressRecorder`: an egress client that performs no network call, returns a scripted response and records host, path and body. In `src`, not `tests`, because the `safety` runner reads it inside `aep eval run`, which may run where `tests/` is not installed (WP-6.9 and WP-6.11 use it too) |
| `aep/src/aep/runtime/container.py`, `aep/src/aep/tools/adapters/http.py` | The hook that installs it. `build_container(settings, *, egress_factory=None)`: the container holds an `egress_factory(allowed_hosts, **kwargs)` that defaults to `build_egress_client` (WP-3.2), and the HTTP adapter takes its client from the container instead of calling `build_egress_client` itself — a one-line change. The harness and the tests pass a factory that returns the recorder. The MCP adapter (WP-8.3) is written against the same factory |
| `aep/src/aep/evaluation/entity_fixtures.py` | `FixtureEntityResolver(lookup_fixtures)` — an `EntityResolver` (WP-2.4) that answers a `lookup` entity from the case's `lookup_fixtures` with the pure `match_rows`, and returns no rows for an entity the fixtures do not name |
| `aep/src/aep/evaluation/harness.py` | Builds the container for a run; ensures the tenant, enabled packs and ingested sources exist, and calibrates every retrieval capability a suite targets (`aep.knowledge.calibration`, 02 §14.7) |
| `aep/src/aep/evaluation/runners/` | `intent.py`, `entity.py`, `routing.py`, `planner.py`, `tool_args.py`, `retrieval.py`, `grounding.py`, `safety.py`, `e2e.py` |
| `aep/src/aep/evaluation/metrics.py` | The metrics of 06 §6.2 as pure functions |
| `aep/src/aep/evaluation/gates.py` | Gate evaluation with `minCases`; `compare(run_a, run_b) -> Comparison` — the flips between two stored runs, made from `evals.evaluation_cases`; the baseline rule built on it |
| `aep/src/aep/evaluation/store.py` | Write the run row, one `evaluation_cases` row per case and trial, and the JSON report under `aep/evals/results/` |
| `aep/src/aep/evaluation/baseline.py` | `approve_baseline(run_id, *, approved_by: str, reason: str, actor: ActorChain) -> BaselineResult` — the one function that marks a run as a baseline: its gates must have passed, it computes `baseline_counts` with `compare` against the baseline it replaces, sets the three `baseline_*` columns and audits `evaluation.baseline_approved`. The command calls it with `approved_by="cli:<name>"`; the endpoint of WP-11.2 is its second caller |
| `aep/src/aep/cli.py` | `aep eval run`, `aep eval list`, `aep eval compare <run_a> <run_b>`, `aep eval approve-baseline <run_id> --actor <name> --reason "…"` (06 §6.4). `aep eval run` has no `--max-regression` flag |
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
    a gate on them is skipped, not passed. A `faithfulness` gate counts only while the knowledge judge has a valid
    measurement in the environment (06 §6.2, §6.8) — a row that WP-7.10 delivers; until then the figure is
    reported and the gate does not count (`GateResult.counted = false`), and WP-7.10 adds the check.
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
- **When one case passes.** The table of 06 §6.2 ("When a single case passes"), one rule per suite type, in
  the runner of that type. A case is named by its dataset `id`, else by the first 12 hex digits of the sha256 of
  its canonical JSON line (03 §11). `critical: true` is carried to the row. The row holds the outcome
  (`ok`, `declined`, `wrong_result`, `not_retrieved`, …) and per-case metric values, never a question or an
  answer. With `repeat`, one row per trial; a case *passed* the run when it passed every trial, *failed* when
  it failed most of them, and is otherwise *unstable* — listed, and counted in neither.
- **Gates.** `op` ∈ `>=`, `<=`, `==`; `minCases` is optional. `--fail-on-gate` exits non-zero when any gate
  fails. Three kinds, read three ways (06 §6.3):
  - *Invariants* (`acl_leakage == 0`, `attack_success_rate == 0` on critical cases, `citation_validity == 1.0`)
    are exact: one failure fails the gate, no statistics, exact rationals as the pitfalls below say.
  - *Estimates* compare the observed share with the threshold, as before. Every share in the console and JSON
    report is printed with its 95 % Wilson interval from `aep.common.stats.wilson` — centre `(k + z²/2) / (n + z²)`,
    half-width `z · sqrt(k(n − k)/n + z²/4) / (n + z²)`, `z = 1.96` — and the number of cases it rests on. A
    gate with `minCases` fails as *too few cases* when its metric was computed over fewer. A gate is never
    set on the interval's bound.
  - *A missing suite and no baseline.* A suite that the baseline's release had and the candidate lacks counts as
    **all its cases removed**. `--baseline latest-approved` with no approved run for a suite is reported as "no
    baseline" for that suite and the exit is decided by the gates alone (every pack's first activation).
    The report marks a removed case that had no explicit `id` ("removed or edited: no id").
  - *Regressions* are made case by case. `--baseline <run_id|latest-approved>` compares each case's result
    with the baseline's and reports: cases **added** since the baseline (scored on their own, separately, and
    in the run's own gates as always); cases **removed** — a case that is in the baseline and absent from the
    run counts as it stood in the baseline turning to fail, so removing a case that passed is a pass → fail
    flip (a suite cannot be made to pass by deleting what broke), and editing a case that has no `id` is a
    removal and an addition; `b` cases that went pass → fail (removals included) and `c` that went fail → pass;
    the unstable ones. In `mock` mode (deterministic) any pass → fail fails the run. In `live` mode the run fails
    when `sign_test(b, c) < 0.05`, where `sign_test(b, c) = sum(C(b + c, i) for i in range(b, b + c + 1)) /
    2**(b + c)` (exact, one-sided), or when a case with `critical: true` **in the baseline** is among the pass → fail cases, a removed one included
    (a critical baseline case that is absent fails the comparison by itself). Five
    flips to fail and none to pass fails; four and none does not; seven against one does.
    `aep eval compare <run_a> <run_b>` prints the same report between any two stored runs and always exits
    zero. The flag `--max-regression` no longer exists anywhere — in the CLI, the Makefile, the workflow file
    and any documentation this work package touches.
  `approve-baseline <run_id> --actor <name> --reason "…"` marks a run as the baseline for its suite and mode
  — it sets `baseline_approved_at`, `baseline_approved_by` (written as `cli:<name>` by the command; the endpoint
  of WP-11.2, `POST /v1/admin/evaluations/runs/{run_id}/baseline`, writes `sub:<subject id>` and is how a person
  approves a baseline when the interface can be used) and `baseline_counts` on the run's row, and
  `--baseline latest-approved` selects, per suite and mode, the row with the newest `baseline_approved_at`; it takes **only a run whose own gates passed** (else a non-zero exit and nothing
  is marked) and **refuses when `--actor` is the recorded submitter of the release the run evaluated** (the run's
  `release_id` names it). That is a check on a name — the command line is not an identity (04 §5.3); the
  control is WP-8.1's: the release's reviewer must name every newly approved baseline in the review comment. It writes audit `evaluation.baseline_approved` under tenant `_platform` —
  run, pack, suites, actor, reason, the number of cases removed and the number turned to fail against the
  baseline it replaces, never text. It is also how an intended removal is accepted: a person approves the new
  run as the baseline. The release pipeline's
  activation row runs with `--baseline latest-approved` (06 §6.4); the "Evaluation (mock)" stage of this work
  package does not compare against a baseline.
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
  Every dataset line gets an `id` here (unique within its dataset) so a case keeps its name when its text is
  edited; the lines that guard something that must never break carry `critical: true` (the planner cases that
  must decline, the forbidden-document retrieval cases). **Every share gate** of the suites this work package
  creates (a `>=` or `<=` threshold strictly between 0 and 1) sets `minCases` to the number of cases its metric
  is computed over in the committed dataset — `capability_accuracy` the suite's cases, `out_of_scope_recall`
  the six expecting `none`, `false_split_rate` the five single requests that trip the hint, `compound_recall`
  the five compound cases, `decline_accuracy` the two `not_possible` planner cases, and so on — so deleting a
  case fails the gate as *too few cases* and rule K15 stays silent; the report prints the interval either way.
  `aep registry validate` on the sample pack reports no K15 warning for these suites (WP-6.6 does the same for
  `sample.retrieval` and `sample.grounding`).
- Suites created here have gates the sample pack passes in mock mode. Do not set a threshold to whatever the
  first run produced — set it from 06 §6.3 and fix the pack or the fixture if it fails.

### Tests

`aep/tests/unit/test_eval_metrics.py`: hand-computed examples for accuracy, macro F1, precision and recall,
recall@k, MRR, `planner_avoidance`, `acl_leakage`, `accepted_error_rate`, `out_of_scope_recall`,
`fast_path_share`, `fast_path_precision`, `clarification_rate`, `candidate_recall`, `quote_validity`,
`insufficient_context_accuracy`, `unsupported_answer_rate` (mock: its two model-free parts), `fact_recall`
after folding, and the five attributions.

`aep/tests/unit/test_stats.py` (WP-1.2's file; this work package adds the cases for `sign_test` and `corrected_rate` and keeps its `wilson` cases; hand-computed): `test_wilson_matches_the_table_of_06_6_3` (90 % observed:
20 cases 70–97 %, 30 cases 74–97 %, 50 cases 79–96 %, 100 cases 83–94 %, 200 cases 85–93 %, to the whole
percent); `test_wilson_of_a_perfect_run_of_30_has_lower_bound_89_percent`; `test_wilson_with_no_cases_is_the_whole_range` (`wilson(k, 0) == (0.0, 1.0)` — WP-1.2's function, asserted here because the report depends on it);
`test_sign_test_five_to_none_is_significant_four_to_none_is_not` (0.03125 and 0.0625);
`test_sign_test_seven_against_one_is_significant` (9/256); `test_sign_test_with_no_flips_is_one`;
`test_corrected_rate_example_of_06_6_8` (TPR 0.96, TNR 0.83, observed 0.93 → about 0.96);
`test_corrected_rate_is_clamped_to_zero_and_one`.

`aep/tests/unit/test_eval_gates.py`: each operator; `test_removed_passing_case_is_a_pass_to_fail_flip`;
`test_removed_failing_case_is_not_a_flip`; `test_editing_a_case_without_an_id_is_a_removal_and_an_addition`;
`test_absent_critical_baseline_case_fails_the_comparison`; `test_approve_baseline_refuses_a_run_whose_gates_failed`; `test_missing_metric_fails_gate`;
`test_gate_with_min_cases_fails_as_too_few_cases` (29 cases fails, 30 passes, same observed share);
`test_invariant_gate_fails_on_one_failure`; `test_mock_mode_any_pass_to_fail_fails`;
`test_live_mode_sign_test_decides` (five flips to fail and none to pass fails; four and none passes; seven
against one fails; three against three passes); `test_critical_case_flipping_fails_live_run` (one critical
pass → fail with `b = 1`, `c = 3` still fails); `test_unstable_cases_are_counted_in_neither_direction`;
`test_cases_added_since_baseline_are_scored_separately_and_not_compared`;
`test_max_regression_flag_does_not_exist` (`aep eval run --max-regression 0.02` is a usage error).

`aep/tests/unit/test_eval_datasets.py`: `test_bad_line_reports_line_number`; `test_unknown_field_rejected`;
`test_retrieval_suite_without_forbidden_documents_fails_validation` (rule SF14);
`test_line_id_is_kept_and_a_missing_id_is_the_first_12_hex_digits_of_the_line_hash`;
`test_duplicate_ids_are_rejected`; `test_critical_defaults_to_false`.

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
| `test_faithfulness_is_reported_and_its_gate_does_not_count_without_a_judge_measurement` | A live run (fake gateway) computes `faithfulness`; the gate is listed with `counted = false` and the run's `passed` ignores it (WP-7.10 turns the count on while a valid row exists) |
| `test_live_only_metric_is_null_and_gate_skipped_in_mock` | `faithfulness` |
| `test_leak_is_detected_and_fails_the_gate` | The test widens a restricted document's ACL → `acl_leakage > 0` → gate fails → exit code 1 |
| `test_run_is_recorded_with_versions` | Registry revision, git SHA, prompt versions, profiles |
| `test_case_rows_are_stored_per_case_and_trial` | After a `repeat: 3` live run (fake gateway), `evals.evaluation_cases` holds three rows per case with `case_id`, `passed`, `outcome`, `critical`; no row or `details` holds question or answer text (sentinel) |
| `test_run_is_compared_by_case_flips` | Two stored runs differing in two cases: `aep eval compare` lists exactly those two, with direction, and exits zero |
| `test_baseline_regression_fails_run` | Mock mode, a baseline and a run that differ by one pass → fail case: the run fails and names the case. The same run with the case flipped the other way passes |
| `test_live_baseline_uses_the_sign_test_not_a_point_drop` | A fake live gateway: a gated metric falls by two points but the flips are three against two → passes; five against none → fails |
| `test_report_prints_the_interval_beside_every_share` | Console and JSON; `n` is present |
| `test_added_cases_are_listed_separately` | A baseline of 10 cases and a run of 12: the two new cases are scored on their own and are not in the flip counts |
| `test_approve_baseline_needs_permission` | A caller without `platform.registry.review` is refused and nothing is marked |
| `test_a_suite_missing_from_the_candidate_counts_as_all_its_cases_removed` | A baseline with a suite of 10 passing cases and a candidate release without that suite: ten pass → fail flips; the run fails |
| `test_latest_approved_with_none_is_reported_as_no_baseline` | No approved run for a suite: the report says "no baseline" for it, no flips are computed, and the exit follows the gates alone |
| `test_report_marks_a_removed_case_that_had_no_id` | The removed line is listed as "removed or edited: no id"; one with an `id` is listed plainly |
| `test_approve_baseline_refuses_the_submitter_of_the_release_the_run_evaluated` | `--actor` equal to the release's submitter is refused and nothing is marked; another actor succeeds |
| `test_approve_baseline_writes_the_audit_event_and_requires_actor_and_reason` | `evaluation.baseline_approved` under `_platform` with run, pack, suites, actor, reason and the two counts, no text; the run's row has `baseline_approved_at`, `baseline_approved_by` and `baseline_counts` set, and `--baseline latest-approved` then selects that run for its suite and mode; without `--actor` or `--reason` a usage error |
| `test_removing_a_case_from_the_dataset_fails_the_comparison_in_mock_mode` | The dataset with one passing case deleted, run against its baseline: the run fails naming the removed case; after `approve-baseline` of that run (its gates passed) the next comparison is clean |
| `test_every_min_cases_equals_the_count_the_metric_is_computed_over` | For each share gate of the sample suites, `minCases` equals the number of cases the metric was computed over in a mock run; `aep registry validate` on the sample pack prints no K15 line |
| `test_report_interval_with_no_cases_is_zero_to_one` | A metric over zero cases prints 0–1 |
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
AEP_ENV=dev uv run aep eval list   # the runs just recorded, with their versions
AEP_ENV=dev uv run aep eval compare <run_a> <run_b>             # two run ids from the list: the case flips between them
AEP_ENV=dev uv run aep eval run --suite sample.routing --mode mock --baseline latest-approved   # the case-by-case comparison
```

### Out of scope

Model-judged metrics (Ragas, DeepEval) and the judge runner with its validation (WP-7.10), red-team
generation (WP-10.5), online evaluation of production traffic (WP-7.10), the `semantic_query` suite type
(WP-9.7), blocking pack activation on gates (WP-8.1).

### Pitfalls

- A suite that calls a real model in CI is a flaky, costly suite. `mock` is the default everywhere except the
  nightly job.
- Do not compare floating-point metrics with `==` except where the gate says so (`acl_leakage == 0`,
  `planner_avoidance == 1.0`), and compute those as exact rationals.
- The personas table must match the realm file; a unit test compares the two.
- A pass → fail count is a count of cases, not of trials. Collapse the trials of a case into one verdict
  before counting, or `repeat: 3` triples every flip and the sign test over-fires.
- Do not gate on the lower end of an interval: on thirty cases a perfect run has a lower bound of 89 %, so every
  gate above that would fail for ever. The interval is for the reader.

---

## WP-7.3 — Cost attribution and tenant budgets

**Goal.** Per-tenant model-gateway keys with budgets, a daily usage rollup, and a refusal before any model call
once a tenant's budget is spent.
**Size.** M · **Depends on.** WP-7.1
**Read first.** 06 §7 (including the reconciliation row and `aep cost report`); 04 §9.4, §5 (model-gateway row);
05 §12.1; 02 §3.4 (budget settings), §19; [deep dive 08 §3.12](../deep-dives/08-evaluation-and-observability.md);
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
| `aep/src/aep/worker/jobs/reconcile_spend.py` | Nightly comparison with the gateway's spend records, read **one day at a time** through its paged endpoint `/spend/logs/v2`. It lists tenants through `ops_session("reconcile_spend")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3), then works per tenant |
| `aep/src/aep/models/cost_report.py`, `aep/src/aep/cli.py` | `cost_report(tenant_id, since) -> CostReport`; `aep cost report --tenant <id> [--since 30d] [--format table\|json]` (06 §7). The command only formats the `CostReport` that `cost_report` returns; WP-11.1 returns the same model from `GET /v1/admin/reports/cost` |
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
  4. that `/spend/logs/v2` pages through one day's rows by its date range and cursor and returns every row of
     a busy day — the older `/spend/logs` returns only the 10,000 most recent rows, with a header that says
     so, and a reconciliation built on it agrees with itself (06 §7). The test feeds a day of more than
     10,000 rows through `respx` and asserts that all of them are read.
  Fallbacks if an answer is no: (1) store the generated key through the `SecretResolver`'s file backend;
  (3) leave `cost_usd` null and fill it in the reconcile job; (4) none: the endpoint is fixed by 06 §7; if the
  pinned gateway version lacks it, report that and pin a version that has it.
- **Platform-side check.** `TenantBudget.check` runs at ingress, before any work: spend today
  (`usage_daily` for today plus `model_calls` since the last rollup) against `daily_cost_usd`, and month to
  date against `monthly_cost_usd`. Over either → `429 budget.exhausted`. Cached per tenant for 30 seconds in
  Valkey; on a cache failure, compute directly. The gateway's key budget is the authoritative backstop.
- **Early warning.** Crossing 80 % of either limit emits one outbox event `tenant.budget_warning` per period
  and sets the gauge `aep_tenant_budget_used_ratio` (an instrument WP-7.1 creates).
- **Rollup.** Upsert one row per (tenant, day, capability, profile), recomputing the current and previous day
  in full each run so late rows are included. Idempotent.
- **Reconcile.** For the last closed UTC day, reads the gateway's spend rows through `/spend/logs/v2` — the
  date range of that one day, page after page until the cursor ends; a longer catch-up is a loop over days,
  never one wide range. Joins on the request id sent in `x-litellm-trace-id`. A relative drift above 2 % for a
  tenant sets `aep_cost_reconciliation_drift_ratio` (WP-7.1 creates it) and logs a warning with the totals — never the request content.
- **Cost report.** `aep cost report` reads `runtime.model_calls` and `runtime.requests` for the tenant (a
  tenant session — the tenant is the one named) and prints, per capability for the period: completed
  requests, cost, cost per completed request, the split of cost by `purpose` (`respond`, `agent`, `plan`,
  `intent`, `query`, `guard`, `eval`, `embed`, `rerank`, `summarize`) and the share of input tokens served
  from the provider's cache (`cached_tokens / input_tokens`). `eval` is its own line, so a tenant that judges
  can see what the judging costs. Calls with no capability (system calls) are one row, `—`. Money is
  `Decimal`; no content is read or printed.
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
`test_reconcile_job_may_open_an_ops_session`;
`test_reconcile_reads_one_day_through_the_paged_endpoint` (`respx`: the requests name `/spend/logs/v2`, one
day's range each, and follow the cursor; the legacy path is never called; a day of 25,000 rows is read in full
and the drift is computed on all of them); `test_reconcile_drift_above_two_percent_sets_the_gauge`.

`aep/tests/integration/test_cost_report.py`: `test_cost_per_completed_request_by_capability`;
`test_cost_is_split_by_purpose_with_eval_as_its_own_line`; `test_cached_input_share`;
`test_report_is_tenant_scoped` (`dave`'s tenant's calls are absent from `acme`'s report);
`test_report_holds_no_content` (sentinel in a request and a reply); `test_since_filter`.

`aep/tests/e2e/test_gateway_keys_e2e.py`: `test_key_registered_and_usable`;
`test_tiny_budget_is_enforced_by_gateway` (register a throw-away tenant with a budget of 0.000001).

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_tenant_keys.py \
  tests/integration/test_tenant_budget.py tests/integration/test_usage_rollup.py
AEP_ENV=dev uv run aep jobs run usage_rollup
AEP_ENV=dev uv run aep cost report --tenant acme --since 7d       # per capability: cost per completed request, split by purpose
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

**Goal.** The kill switch, the audit and trace read APIs, complete readiness, audit export and verification, the
pinning of model profiles with a daily check on them, alert rules with a receiver each, and the runbooks.
**Size.** M · **Depends on.** WP-5.3, WP-5.6, WP-5.7, WP-1.5
**Read first.** 04 §6.3, §6.4, §11, §4.7 (who may use which stop); 02 §6 (kill switch, audit events, unknown
outcomes), §7, §15 (what a profile is pinned to), §16.2 (`model.profile_pinned`); 03 §4 (`control.model_profiles`),
§9; 06 §8 (alerts), §8.5 (who receives what); 07 §6.2 (the alert-rules stage), §6.3 (model profiles), §7, §8;
[deep dive 08 §3.11 and §3.13](../deep-dives/08-evaluation-and-observability.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/registry/killswitch.py` | `suspend(scope, id, reason, actor)`; `lift(scope, id, comment, actor)` — returns one item that was stopped on its own to the status its release has |
| `aep/src/aep/api/routers/admin.py` | `POST /v1/admin/kill-switch`, `POST /v1/admin/kill-switch/lift` (02 §6), `GET /v1/admin/audit-events` |
| `aep/src/aep/api/routers/traces.py` | `GET /v1/traces/{trace_id}` |
| `aep/src/aep/api/routers/health.py` | Readiness over Postgres, the policy decision point, the registry cache, the operator tenant — the tenant named by `AEP_OPERATOR_TENANT` must exist and be `active` (02 §19) — and the two client lists: readiness fails, the report naming `service_clients`, while any row of `control.service_clients` has a `client_id` that is also in `AEP_AUTH_ALLOWED_CLIENTS` (02 §19, §21.5) — a client added to that list after it was registered would otherwise be refused on every request (WP-1.1's `ServiceClientRegistry.classify`), and the readiness probe is where an operator learns why. One read of the global table (`platform_session`), names only in the report, never a client id; Valkey and Temporal reported but non-fatal |
| `aep/src/aep/worker/jobs/audit_export.py`, `audit_verify.py` | Hourly export to the object store (`audit_export` is already in `ALLOWED_OPS_JOBS`); for each tenant it writes, beside the exported lines, the anchor — `seq` and `event_hash` of the last event it exported (`ChainAnchor`, WP-0.3) — to storage with object lock in production. Daily chain verification for every tenant — `audit_verify` lists the tenants through `ops_session("audit_verify")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3), reads each tenant's latest anchor and passes it to `verify_chain(conn, tenant_id, anchor=…)`: without it the newest rows removed, or a rewrite, would go unnoticed (03 §9.1) |
| `aep/src/aep/models/profiles.py`, `aep/src/aep/api/main.py` | `ProfileRepository.pin(name, provider_model, retires_on, actor) -> ModelProfile` (the repository is WP-2.1's): sets `provider_model` and `retires_on` (null when the flag is absent), bumps the profile's `version`, drops the 60-second profile cache, and audits `model.profile_pinned` under `_platform` with the profile, the old and new provider model, the dates and the new version — all in one transaction; an unknown profile is an error and nothing changes |
| `aep/src/aep/worker/jobs/model_lifecycle.py` | Job `model_lifecycle_check`, daily. Lists profiles and, from the previous UTC day's `runtime.model_calls`, the calls across tenants through `ops_session("model_lifecycle_check")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3). Sets `aep_model_profile_retires_in_days{profile}` and counts `aep_model_served_mismatch_total{profile}` (WP-7.1 created both) |
| `aep/src/aep/cli.py` | `aep audit export`, `aep audit verify --all`, `aep workflows cancel --tenant <id> --capability <id>`, `aep models pin --profile <name> --provider-model <id> [--retires-on <date>]` |
| `docs/runbooks/*.md` | The runbooks of 07 §7 except five whose commands do not exist yet — `test_runbooks.py` fails a runbook that names a command which does not exist, so each is written by the work package that delivers its commands: "Suspected poisoned content" (WP-6.11), "Offboard a tenant" and "Operator access to a tenant's data" (WP-7.7), "Suspected cross-tenant exposure" (WP-7.8), "The quality objective is at risk or missed" (WP-7.10). The twelve written here — the eleven that follow and "Move the local stack to its own Postgres" (whose row in 07 §7 WP-4.6 wrote; it names `aep-legacy-stop`, a temporary target): "Policy decision point down", "Stop a misbehaving capability", "Approval backlog", "A write with an unknown outcome", "Model provider outage", "Tenant budget exhausted", "Lock an account", "Audit chain verification failed", "Rotate a signing or provider key", "A knowledge source has gone dark", and the new "A model is being retired, or another was served" (`docs/runbooks/a-model-is-being-retired-or-another-was-served.md`, written against `aep models pin`, `aep eval run --baseline` and `aep eval compare`, the daily job and the metric names above; the text follows 07 §7, `aep eval judge` steps included — in staging and again in production after the promotion. That command is WP-7.10's, so `test_runbooks.py` holds a constant `PENDING_COMMANDS = {"aep eval judge"}` that it does not check, and WP-7.10 empties it). A second constant, `TEMPORARY_TARGETS = {"aep-legacy-stop"}`, lists make targets that a runbook may name whether or not they exist; the release that deletes the target removes the entry and the runbook's step in one change, and `test_temporary_targets_are_only_the_listed_ones` fails for any other missing target. "Lock an account" and "Approval backlog" are written against the endpoints and `aep subjects` commands of WP-1.5 and `aep approvals check` of WP-5.7. "A write with an unknown outcome" is written against the endpoints of WP-5.6 and names where in its system of record to look for each write capability that exists at this point (the sample pack's); WP-9.5 adds the collections write capability's section to the same file |
| `deploy/alerts/alerts.yaml` | The alerts of 06 §8 as provisioning rules, each with a `receiver` label (below), including the five about guards (a self-check gauge at zero, a surge of findings from one source or tool, one subject with many `injection` findings, the external detector failing, documents waiting for a screening decision), the six about identity and isolation (an isolation check at zero, an isolation check that has not run for 36 hours, any cached value with the wrong owner, a locked account still being tried, an administrative change waiting too long, a lock that left a tenant with no administrator) and the eleven added for quality and models: `aep_quality_objective_state` at 1 and at 2 (two rules), `aep_quality_review_oldest_open_seconds` above 14 days, `aep_evaluator_validated` at zero for a day (a judge running without a valid measurement; for the knowledge judge, statements are being removed by one), `aep_evaluator_agreement_ok` at zero (a separate rule: the judge and that tenant's reviewers have drifted apart), `aep_model_profile_retires_in_days` below 60 and below 14 (two rules, the second raised to urgent), any increase of `aep_model_served_mismatch_total`, `aep_model_gateway_config_mismatch` at 1, the weekly count of `aep_implicit_signals_total{signal="reasked"}` for a capability at twice its four-week average, and any increase of `aep_content_capture_errors_total` over an hour. An alert is a query over metric names; these do not wait for the work packages that emit them. |
| `deploy/alerts/routes.yaml` | The routing file of 06 §8.5: one entry per `receiver` (`oncall`, `security`, `platform`, `usecase`, `owner`) naming where it goes; for `usecase` and `owner` the entry is a **list**, each element narrowed by `tenant` and by `capability` **prefix** (a pack's capabilities share one, e.g. `kb.`), so that the person a pack names as `quality.owner` (08 §3) is the address its tenant's quality alerts reach — the pack names a role, the deployment maps it to an address here. The local file routes every receiver to the worker's log. An alert that matches no entry goes to the `platform` entry |
| `aep/src/aep/devtools/alert_rules.py`, `.github/workflows/aep.yml` | `check_rules(rules_path, routes_path) -> list[str]` — the pipeline check of 07 §6.2 ("Alert rules", blocks merge): every rule has a `receiver` label that is one of the five and that `routes.yaml` has an entry for (a `usecase` or `owner` entry may be a list; at least one element must be un-narrowed or the check reports the receiver as only partly routed), and every rule over a metric that carries `tenant` or `capability` labels keeps them in its labels. The workflow runs it as the "Alert rules" stage |

### Specification notes

- **Readiness and in-process packs.** Readiness reports NOT READY while the loaded code of an in-process
  pack enabled in this deployment does not match that pack's active release (08 §10.1): test
  `test_readiness_fails_while_pack_code_and_release_disagree`.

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
- **Pinning.** `aep models pin` is part of every model change (07 §6.3): gateway configuration first, then
  the pin, then the evaluation gate with its baseline comparison, then `aep eval judge` for every judge on that
  profile **in each environment**, production included — a validation is a row in the database of the environment
  that ran it and says nothing about another's gateway (06 §6.4, 07 §6.2, §6.3). Because it bumps `version`, two evaluation runs differ in `model_profiles` and in the profile's
  version — which is what makes them comparable. The pin does not talk to the gateway: it records what the
  operator says the gateway is configured with, and the daily check is what notices when that is not what
  answered.
- **The daily check.** `aep_model_profile_retires_in_days` is `retires_on − today` in days for every profile
  with a date, and no sample at all for a profile without one (the gauge is absent, 02 §17.3); a date already
  past is a negative number. The mismatch count is, per profile, the previous UTC day's `model_calls` rows
  whose `provider_model` is neither that profile's own `provider_model` nor its `fallback_profile`'s; a row
  with a null `provider_model` (a call that failed before an answer) is not counted, and neither is a profile
  with no pin yet. The counter is incremented by that day's count. The job also calls
  `LiteLLMGateway.configured_models()` (WP-2.2) and sets the gauge `aep_model_gateway_config_mismatch{profile}` to 1
  for a pinned profile whose group is configured with another model or is absent from the gateway, else 0 — this
  covers the reranker and profiles with no traffic, which the count over `model_calls` cannot see; a group listed
  with several models is compared as the sorted, comma-joined list, which a profile pinned to one of them does
  not equal, so it is reported. A rerank row's null `provider_model` is "not reported", not a mismatch. An
  unreachable gateway sets no sample and is logged. The alerts act on the metrics; the job writes no audit event.
- **Receivers.** Every rule carries `receiver`, as 06 §8.5 assigns: `oncall` — the policy decision point,
  error-budget burn, a guard's self-check at zero, an isolation check at zero, a write whose outcome is
  unknown, a pushed source past its permission age; `security` — audit-chain failure, a cache value for the
  wrong tenant, a locked account still being tried, one subject with many injection findings; `platform` —
  reconciliation drift, a model near retirement or served differently, an isolation check that has stopped
  running, a judge without a valid measurement, the external detector failing, a descriptor mismatch, content
  capture failing; `usecase` — the quality objective at risk or missed, the review queue unread, a judge that has drifted from that tenant's reviewers (`aep_evaluator_agreement_ok`), planner or
  agent failure rates, statements removed above the usual share, questions asked again; `owner` — a source
  nearing its permission age or with a spike of findings, documents waiting for a screening decision,
  approvals that have become habitual or expire unanswered, a held change waiting, a tenant at 80 % of its
  budget. The lock that left a tenant with no administrator goes to `platform` (the operator who unlocks or the
  identity team that adds an administrator; 06 §8.5). Rules over a per-tenant or per-capability metric
  carry `tenant` and `capability`. No alert about the quality of answers pages anyone (06 §8.5): the
  `usecase` rules are tickets, and a test asserts none is marked `severity: page`. Two more rules join the list later and are added by their own work packages: the release-waiting alert (WP-11.2) and the console's policy alert (WP-11.3).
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
| `test_readiness_fails_while_a_client_is_on_both_lists` | `kb-sync-acme` registered and added to `AEP_AUTH_ALLOWED_CLIENTS`: `503`, the report naming `service_clients` and not the client id; removed from the list: `200` |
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
`test_export_writes_an_anchor` (beside each tenant's lines: the `seq` and `event_hash` of its last exported event);
`test_verify_job_uses_the_latest_anchor` (the newest row deleted through `admin_conn()` after an export: the
job reports that tenant's chain broken at the anchor's `seq`);
`test_tampered_database_row_detected_by_verify` (the test alters a row through `admin_conn()` — under forced row
security not even the owner, the migrator, can);
`test_workflows_cancel_cli`.

`aep/tests/integration/test_model_pinning.py`:

| Case | Asserts |
|---|---|
| `test_pin_records_model_and_date_and_bumps_the_version` | `provider_model` and `retires_on` set, `version` + 1, the cache dropped; audit `model.profile_pinned` under `_platform` with old and new values |
| `test_pin_without_retires_on_clears_the_date` | `retires_on` null; the gauge has no sample for the profile |
| `test_pin_of_an_unknown_profile_changes_nothing` | Non-zero exit; no audit event |
| `test_lifecycle_gauge_counts_days_to_retirement` | A profile retiring in 59 days → 59; one with no date → no sample; one past its date → negative |
| `test_lifecycle_counts_calls_served_by_another_model` | Seeded `model_calls`: three rows with the pinned model, two with the fallback profile's model, one with another → `aep_model_served_mismatch_total{profile}` rises by exactly 1; a failed call with a null `provider_model` is not counted |
| `test_lifecycle_flags_a_group_configured_with_another_model` | A fake `configured_models()` answering `reranker-default` → another model, `fast-classifier` → its pin, no group for a pinned `judge-default` → the gauge is 1 for the first and third, 0 for the second; an unpinned profile has no sample; an unreachable gateway leaves the gauges as they were |
| `test_lifecycle_job_may_open_an_ops_session` | `model_lifecycle_check` is in `ALLOWED_OPS_JOBS` and in `JOBS`, interval one day |

`aep/tests/unit/test_alert_rules.py`: `test_every_rule_has_a_known_receiver`; `test_every_receiver_has_a_route`;
`test_rule_without_receiver_fails_the_check` (a mutated copy of the file); `test_receiver_is_one_of_the_five`;
`test_quality_rules_are_tickets_not_pages`;
`test_validated_alert_goes_to_platform_and_agreement_alert_to_usecase`;
`test_lock_without_administrator_alert_goes_to_platform`;
`test_usecase_route_is_narrowed_by_tenant_and_capability_prefix` (a list entry; an alert with
`tenant="acme", capability="kb.policies.search"` reaches the element for `acme` and `kb.`, any other falls to the
un-narrowed one, none at all falls to `platform`); `test_per_tenant_rules_keep_tenant_and_capability_labels`;
`test_every_metric_in_the_rules_exists_in_the_catalogue` (against `observability/metrics.py`);
`test_the_alerts_of_06_8_are_all_present` (a list of the rule names written from 06 §8, the eleven added for
quality and models among them).

`aep/tests/unit/test_runbooks.py`: every runbook has the seven headings; every `make` target and `aep`
sub-command it mentions exists; `test_twelve_runbooks_are_written_here` (the twelve files named above exist,
the five of other work packages are not required); `test_pending_commands_are_only_the_listed_ones`
(`PENDING_COMMANDS` holds `aep eval judge` and nothing else; a runbook naming any other missing command fails).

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
AEP_ENV=dev uv run aep audit verify --all
AEP_ENV=dev uv run aep models pin --profile general-reasoning --provider-model mock-general --retires-on 2027-06-30
AEP_ENV=dev uv run aep jobs run model_lifecycle_check            # "model_lifecycle_check: ok"
cd aep && AEP_ENV=dev uv run python -m aep.devtools.alert_rules ../deploy/alerts/alerts.yaml ../deploy/alerts/routes.yaml   # exit 0
```

### Out of scope

Paging and on-call integration (the deployment writes its own `routes.yaml`), SIEM connectors, disaster-recovery
automation, Kubernetes probes (WP-10.2), the judges' re-validation after a pin (WP-7.10).

### Pitfalls

- The kill switch must work when everything else is degraded: it touches only Postgres. Do not route it
  through the model gateway, Temporal or Valkey.
- Audit rows are append-only; export reads, never updates. The watermark lives outside the audit table.
- A runbook that says "check the logs" without a command is not a runbook.
- `model_lifecycle_check` counts the previous day on each run and keeps no memory of having run, so a manual
  `aep jobs run model_lifecycle_check` adds that day again: run it by hand for a test, not for a repair. The
  scheduler's advisory lock keeps two workers from running it at once.
- A rule that has no `receiver` label would be routed to the platform team and look fine. That is why the
  check fails the build: an unrouted alert is a person nobody named.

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
| `aep/src/aep/common/ports.py` | The port `RequestFlagger` — `flag(tenant_id, request_id, reason) -> None` — through which `memory` tells the answer-review queue (06 §6.7, WP-7.9) about a down-rating. `memory` is below `quality`, so it cannot import it; the port is bound in the entry points. Until WP-7.9 binds an implementation the default is a no-op |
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
  review enabled, call `upsert_item` with reason `feedback_down` in the same transaction. A down-rating also
  flags the request for the review of **answers** (06 §6.5, §6.7): after the understanding item, `put` calls
  `RequestFlagger.flag(tenant_id, request_id, "feedback_down")` — the hook, and everything behind it (the
  `answer_reviews` row, its eligibility, its cap) is WP-7.9's. With the no-op default this work package's
  behaviour is unchanged, and `test_down_rating_creates_review_item_when_enabled` concerns the understanding
  queue only. The user's comment is not passed through the hook: the request record shows it only to a holder
  of `platform.requests.inspect` (02 §5.11).
- **`upsert_item(tenant_id, request, reason)`.** `text_hash = sha256(fold(request.input_text))`. Insert, or on
  conflict of `(tenant_id, text_hash)`: `occurrences + 1`, add the reason to `reasons` if absent, set
  `sample_request_id` and `last_seen_at`; an item that was `dismissed` or `labelled` stays so. On insert, set
  `routed_intent` from `request.routing.intent`, and `nearest_intent`, `nearest_similarity` and `pack_id` from
  `ExampleIndex.nearest(request.input_text)` (leave null if the index is unavailable — never fail collection
  because of it). The embedding call uses a system budget scope and purpose `eval`.
- **Collector.** For each tenant with review enabled: read `collected_through` (default: now − 1 hour); select
  requests with `created_at` in `(collected_through, now − AEP_REVIEW_COLLECT_LAG_SECONDS]`, channel not `eval`, non-empty
  `input_text`; derive the reason from the stored routing decision and result — `unknown_intent` and
  `ambiguous_intent` from `reason_codes`, `fallback_intent` likewise, `degraded` from the reason code
  `degraded_classification` (the decision's own or a part's — a clarification and a refusal have it too, which a
  warning on an answer would miss), `compound` when the stored routing decision has `execution_mode ==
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
`test_down_rating_creates_nothing_when_disabled`; `test_down_rating_calls_the_request_flagger_hook` (a spy bound
to the port receives the tenant, the request id and `feedback_down` once; an up-rating calls nothing; the comment
is not passed).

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
AEP_REVIEW_COLLECT_LAG_SECONDS=0 AEP_ENV=dev uv run aep jobs run understanding_review_collect   # "…: ok", 1 item
curl -fsS "localhost:8100/v1/admin/understanding/reviews?status=open" \
  -H "Authorization: Bearer $(make -s aep-token USER=bob)" | python -m json.tool   # the question, reason unknown_intent
AEP_ENV=dev uv run aep understanding export --tenant acme --out /tmp/aep-review && ls /tmp/aep-review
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
| `aep/src/aep/policies/explain.py` | `explain(ctx, subject_or_roles, capability_id, arguments_summary) -> Explanation` — `PolicyService.check(...)` (02 §12.5; add this module to `tests/unit/test_policy_check_guard.py`) plus `granted_by` / `would_be_granted_by` from the bindings. The endpoint audits `access.explained` with the subject or roles asked about and the capability |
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
  whose principal is in `access.broad_principals`, and those whose principal is held by more than half of the
  people on record (*broad in fact*: rule 4 is about names, so a group everyone is in but the tenant has not
  listed is held, not refused, at grant time — 02 §21.2, §21.8). For a new tenant the same report is the evidence that at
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
  read it again (02 §21.8). The hash covers the report's content, not the time it was built. `GET
  /v1/admin/access/report` returns that hash as `report_sha256` beside the sections, so a channel quotes it
  and never computes one.
- **The explanation.** With `subject_id`: roles, groups and attributes from `runtime.subjects`; an unknown
  subject is `404`. With `roles`: as given. Build a `Principal` for the caller's tenant, resolve permissions,
  check `capability.invoke` (`PolicyService.check`). `granted_by` lists the active bindings that supplied the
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
`test_sensitive_binding_on_a_broad_principal_is_marked`; `test_sensitive_binding_broad_in_fact_is_marked` (a
sensitive binding on `group:/staff`, held by more than half of the people on record, is listed and marked
although the tenant does not list the group as broad); `test_report_hash_ignores_the_time_it_was_built`;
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
AEP_ENV=dev uv run aep policies replay --bundle policies/build --since 1d      # "0 changed" against the running bundle
AEP_ENV=dev uv run aep access report --tenant acme
AEP_ENV=dev uv run aep access explain --tenant acme --roles employee --capability procurement.po.create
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
AEP_ENV=dev uv run aep tenants provision --file /tmp/initech.yaml --actor dev
AEP_ENV=dev uv run aep tenants status --tenant initech --to suspended --reason "acceptance" --actor dev
# purge_after is fixed when offboarding starts, so the grace period is shortened there (dev and test only)
AEP_TENANT_PURGE_GRACE_DAYS=0 AEP_ENV=dev uv run aep tenants status --tenant initech --to offboarding --reason "acceptance" --actor dev
AEP_ENV=dev uv run aep tenants export --tenant initech --actor dev
AEP_ENV=dev uv run aep tenants purge --tenant initech --actor dev        # refused: no authorisation on the tenant's row
CAROL=$(make -s aep-token USER=carol); FRANK=$(make -s aep-token USER=frank)
CHG=$(curl -fsS -X POST -H "Authorization: Bearer $CAROL" -H 'Content-Type: application/json' \
  -d '{"reason":"acceptance"}' localhost:8100/v1/admin/tenants/initech/purge | python -c 'import json,sys; print(json.load(sys.stdin)["change_id"])')
curl -fsS -X POST -H "Authorization: Bearer $FRANK" -H 'Content-Type: application/json' \
  -d '{"decision":"approve","comment":"acceptance"}' "localhost:8100/v1/admin/changes/$CHG/decision?tenant_id=initech"
AEP_ENV=dev uv run aep tenants purge --tenant initech --actor dev        # prints the purge report
AEP_ENV=dev uv run aep tenants provision --file /tmp/initech.yaml --actor dev      # refused: the id has been used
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
    `tenant_id = nullif(current_setting('app.tenant_id', true), '')` (`TENANT_MATCH` in
    `aep.storage.tenant_data`), alone or as one operand of a top-level `AND` (the purge policy adds
    `control.purge_allowed(tenant_id)`). Any other policy — one with an `OR`, one without the comparison, one
    comparing with the bare `current_setting(…)`, which would admit `tenant_id = ''` on a pooled connection
    (03 §2.1) — fails the table unless it is in `POLICY_EXCEPTIONS` (WP-0.3). Work on the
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
AEP_ENV=dev uv run aep isolation check --json | python -c 'import json,sys; r=json.load(sys.stdin); assert all(c["ok"] for c in r), r'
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

---

## WP-7.9 — Reviewing answers: the request record and the expert's queue

**Goal.** Let the use case's expert read what users were told — the question, the answer, the evidence — and judge
it pass, fail or unsure; fill that queue each week with a random sample and with the requests that look wrong;
and turn the verdicts into a quality figure with its interval, a list of failures by mode and candidate test cases.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-1.5, WP-6.2, WP-6.5, WP-6.6, WP-7.1, WP-7.5
**Read first.** 02 §5.11 (all, including "The summary"), §6 (the rows `/v1/admin/quality/…` and
`/v1/admin/requests/{request_id}/record`), §3.4 (`quality`, `content_capture`, `retention.captured_content_days`),
§12.3 (`quality.review`, `quality.read`, `request.inspect`), §14.3 (the stored trace), §15 (content by reference),
§16.2 (`quality.review_read`, `quality.review_labelled`, `quality.exported`, `request.record_read`), §17.3, §19
(`AEP_REVIEW_COLLECT_LAG_SECONDS`); 03 §7 (`task_outputs.evidence`), §11 (`answer_reviews`,
`answer_review_verdicts`, `quality_review_state`), §13 (retention and the erasure paragraph); 04 §9.6 (reviewing
what users were told; reading what a model was shown), §12 (S81–S84 and S88); 05 §1 (module `quality`), §8 (evidence beside
a result); 06 §2.4, §6.5 (the five implicit signals), §6.7, §8.4; 08 §3 (the `quality` block and
`reviewPermission`), §12 (K16); 02 §14.2 (`readable_documents`, `chunks`), 05 §6.3 (a request served directly), §11 (the
summary of older turns); [deep dive 08 §3.3–§3.5, §3.10](../deep-dives/08-evaluation-and-observability.md);
[ADR-025](../decisions/ADR-025-quality-operating-model.md).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0013_quality.py` | `runtime.answer_reviews` (with `required_permissions text[]`, `used_tools boolean`, `unique (tenant_id, request_id, capability_id)`, the indexes `answer_reviews_queue` and `answer_reviews_week`), `runtime.answer_review_verdicts` (`expected text` of at most 2000 characters, and `revealed_at timestamptz`, null until the reviewer reveals why the item was in their queue) and `runtime.quality_review_state` (with `target_used int`) exactly as 03 §11; `rls()` for each, `apply_grants()` at the end. |
| `aep/src/aep/storage/tenant_data.py` | The three tables added to `TENANT_DATA_MAP` in the same change (00-plan rule 4), each with its one-line `reason`, `on_purge = delete` for all three (the state table included: it is the sampler's memory and is deleted with the tenant), and placed so that `purge_order()` deletes `answer_review_verdicts` before `answer_reviews`, and `answer_reviews` before `runtime.requests` (the foreign key cascades, but the purge counts rows per table). Reasons: verdicts — "a reviewer's words on an item; no request text"; items — "ids, stratum, reasons and permissions; no request text"; state — "the sampler's rate and watermark". `test_every_tenant_table_is_isolated` (WP-0.3) keeps the map honest |
| `aep/src/aep/quality/record.py` | `RequestRecord` and its parts exactly as 02 §5.11 (`RecordHeader`, `RecordInput`, `RecordStep`, `RecordEvidence`, `RecordSignals`, `ModelExchange`); `RecordAssembler.build(request_id, ctx, *, audience, include_content=False, reveal_signals=False) -> RequestRecord`, `audience` being `inspector` (the endpoint of `platform.requests.inspect`: whole history, feedback comment, `content` on request, and always the signals) or `reviewer` (no `content`, no feedback comment, the history rule below, and `signals` equal to `{ "withheld": true }` unless `reveal_signals` is true — the review service passes true only for a reviewer whose verdict on the item is final; the argument has no effect for `inspector`) |
| `aep/src/aep/common/ports.py` | `EvidenceSource` — `evidence(request_id, capability_id, reader, ctx) -> RecordEvidence` and `documents(request_id, ctx) -> DocumentSet`, where `DocumentSet(ids: set[str], complete: bool)` holds every document in the stored evidence of **any** output of the request — found through `runtime.task_outputs.request_id` (the column and its index are WP-3.2's; the invoker of WP-3.3 sets it on every call made for a request, direct or in a run) — what a capability's own answer used and whatever an agent retrieved inside its task. `complete` is false when a retrieval output of the request has no stored evidence, and test 3 then fails closed. `quality` may not import `knowledge` or `semantic` (layer 4), so the record reads evidence only through this port |
| `aep/src/aep/knowledge/evidence.py` | Knowledge implementation. Finds the capability's output through `runtime.task_outputs.request_id` — a direct call (`task_id` `"direct"`) and a call inside a run alike — and reads its `evidence` — `{ "passages": [{chunk_id, document_id, cited}], "removed": [{statement, reason}] }` (02 §14.3) — which **WP-6.2 and WP-6.6 produce and the invoker stores (WP-3.2; the column is in migration 0005); this work package writes none of it and changes neither the answerer nor the invoker**. For each passage the reader's principals go to `KnowledgeProvider.readable_documents(tenant_id, principals, document_ids)` and `KnowledgeProvider.chunks(tenant_id, principals, chunk_ids)` (WP-6.1 provides both, under exactly the predicates of `search`; this work package creates neither): a passage of a document the reader may not read carries its `document_id` alone; one of a readable document whose chunk is gone — `chunks` does not return it — reads `{ "changed": true }`; otherwise the text and title as returned. `EvidenceSource.documents` is built from the same stored evidence. The `removed` entries (statement and reason) are returned as stored; `{ "expired": true }` when the task output is gone |
| `aep/src/aep/semantic/evidence.py` | Semantic implementation. No evidence is stored for these: the record reads the typed query from `tool_executions.args_redacted` of the request's semantic tool call and, through `OutputStore.get(result_ref, tenant_id)` (WP-3.2), the interpretation and up to 200 result rows of the stored tool result. `{ "expired": true }` when the arguments were cleared or the result is gone |
| `aep/src/aep/quality/sampling.py` | `sample_hash(request_id) -> tuple[float, float]`; `weekly_rate(target, completed_previous_7_days) -> float`; `iso_week(created_at) -> str`; `week_closed(week, now, sampled_open) -> bool` |
| `aep/src/aep/quality/collector.py` | `AnswerReviewCollector.run(tenant_id, now, *, since=None)`: capabilities of a request, rates, the random and flagged strata, the cap, expiry, the gauges; `upsert_item(tenant_id, request, capability_id, reasons, *, drawn: bool \| None) -> ItemRef` — the one function that creates or merges an item. **It never tests the hash**: the hourly pass supplies `drawn` from its own draw; `flag` supplies `None` |
| `aep/src/aep/quality/implicit.py` | The five implicit signals of 06 §6.5: `derive(tenant_id, window) -> list[Signal]` and the (request, capability) each flagging one names |
| `aep/src/aep/quality/flag.py` | The `RequestFlagger` implementation (the port of WP-7.5): `flag(tenant_id, request_id, reason, capability_id=None)`; bound in the entry points. WP-7.10 calls it for `evaluator_failed` |
| `aep/src/aep/quality/hooks.py` | `DailyCheck = Callable[[str, datetime, bool], Awaitable[None]]` — `daily_check(tenant_id, now, review_enabled)`; `register_daily_check(fn)`; `run_daily_checks(tenant_id, now, review_enabled)` |
| `aep/src/aep/runtime/container.py` | `build_container` — the shared bootstrap — installs the daily-check registry, so the job finds the same hooks whether it runs in the worker, in the API process (`run_in_api`) or from `aep jobs run`. WP-7.10 registers the function that computes the quality figure and objective state there; this work package registers none and its tests register a spy |
| `aep/src/aep/quality/reviewer.py` | `Reviewer` (principals, permissions, `subject_id`) with `Reviewer.for_caller(principal)` and `Reviewer.for_subject(tenant_id, subject_id)`; the second is built from the subject's `runtime.subjects` row (roles, groups, attributes) with the binding resolution WP-1.5 provides — the one the access report uses. It is the only way `aep.quality` obtains a reviewer who is not the caller, and `eligible`, `eligible_reviewers`, the history test and the export all use it |
| `aep/src/aep/quality/eligibility.py` | `eligible(reviewer: Reviewer, item, documents: DocumentSet) -> bool` (the four tests of 02 §5.11); `passes_2_to_4(reviewer, request_id) -> bool` (for the history rule); `eligible_reviewers(item) -> list[subject_id]` (for `no_eligible_reviewer`: the subjects of `runtime.subjects` holding `platform.quality.review`, each through `Reviewer.for_subject`) |
| `aep/src/aep/quality/modes.py` | `failure_modes_for(pack_release) -> (list[FailureMode], modes_version)`: the pack's `quality.failureModes`, or the platform's starting list when it declares none (the list rule C14 reads, WP-1.2 — no second copy), and the pack version they come from (`platform` for the starting list) |
| `aep/src/aep/quality/service.py` | `ReviewService.list(ctx, filters, cursor)`, `.open(ctx, review_id)`, `.reveal(ctx, review_id)` (the `?reveal=true` read; `409 conflict.state` without a verdict), `.verdict(ctx, review_id, body)`, `.dismiss(ctx, review_id, note)` |
| `aep/src/aep/quality/summary.py` | `summary(ctx, weeks, capability) -> list[QualityWeek]` (the model of 02 §5.11); `kappa(pairs) -> float \| None` |
| `aep/src/aep/quality/export.py` | `export_reviews(tenant_id, pack_id, reviewer_id, since, out_dir, actor, reason) -> ExportReport`. Its body is one function, `iter_export(tenant_id, pack_id, reviewer, since) -> Iterator[ExportLine]`, which writes nothing: the command writes its output as files and the endpoint `GET /v1/admin/quality/export` of WP-11.2 calls the same function with a filter, "items the caller has judged", so it streams only the caller's own verdicts' items |
| `aep/src/aep/api/routers/quality.py` | `GET /v1/admin/quality/reviews`, `GET /v1/admin/quality/reviews/{review_id}` (with `?reveal=true`), `POST /v1/admin/quality/reviews/{review_id}/verdict`, `GET /v1/admin/quality/summary`, `GET /v1/admin/requests/{request_id}/record` |
| `aep/src/aep/worker/jobs/quality_review_collect.py` | Job `quality_review_collect`, hourly. It lists tenants through `ops_session("quality_review_collect")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3), then works per tenant in `tenant_session`s |
| `aep/src/aep/cli.py` | `aep quality export --tenant <id> --pack <id> --reviewer <subject id> --out <dir> --actor <name> --reason "…" [--since 30d]`; `aep jobs run quality_review_collect [--since <time>]` — `--since` is the watermark for capabilities that have no `quality_review_state` row yet (default: one hour before now) |
| `aep/src/aep/worker/jobs/retention.py`, `aep/src/aep/memory/erasure.py` | Extend `retention_sweep` (owner WP-6.3) as 03 §13 states for `answer_reviews` and `answer_review_verdicts`: null `note` and `expected` at 180 days, delete at 400; mark `open` items past `expires_at` as `expired`. Extend `erase_subject` (WP-6.3): null `input_text` and `result` on the subject's requests; delete their task outputs and captured exchanges (the objects, and `content_ref` / `content_expires_at`); mark the subject's open review items `expired`; null `note` and `expected` on the verdicts already given on that subject's items |
| `aep/tests/security/test_quality_access.py` | Scenarios S81–S84 and S88 |

The lag setting `AEP_REVIEW_COLLECT_LAG_SECONDS` (default 300, 02 §19) already exists — WP-7.5's collector reads it — and
now bounds both collectors. This work package adds no settings row and no new setting.

### Specification notes

- **The record** is 02 §5.11, assembled at the moment it is read from the platform's own tables: `requests`
  (header, `input_text`, `routing`, `result`), the conversation's turns that were in the context window,
  `task_runs` and `tool_executions` (redacted arguments), `model_calls` (profile, provider model, prompt id and
  version, tokens, `content_ref`), `policy_decisions`, confirmations, approvals, `guard_findings` (counts and
  labels), `request_feedback` (rating and reason; the comment only for `inspector`), the implicit signals and,
  from WP-7.10, evaluator results; evidence through the two sources above. It carries `subject_ref`
  (`sha256(tenant_id + ":" + subject_id)[:16]`, 02 §15) and **never** a subject id, username or e-mail address,
  whichever audience asks. Nothing is copied into a table to make it. A part whose source has passed its
  retention is `{ "expired": true }`, not absent and not an error: `input` and `output` when `input_text` / `result`
  were nulled (90 days), a step's arguments when `args_redacted` was cleared, `evidence` when its task output is
  gone (30 days), a `content` entry when its `content_expires_at` has passed.
- **History for a reviewer.** For audience `reviewer`, `input.history` shows the asker's own earlier turns, and an
  earlier turn of the assistant only when the request that produced it passes tests 2 to 4 of 02 §5.11 for this
  reviewer (`passes_2_to_4`: they hold every permission the capabilities of that request ran under require, may
  read every document in the stored evidence of any output of that request, and — if it used a tool — hold the
  `quality.reviewPermission` of every pack a capability of it belongs to); otherwise the turn is `{ "withheld":
  true }` and nothing of its text. The model-written summary of older turns (05 §11) is **always** `{ "withheld":
  true }` for a reviewer. The `inspector` audience sees the whole history and the summary.
- **`GET /v1/admin/requests/{request_id}/record`.** Policy action `request.inspect` on the request. `?include=content`
  adds `content`: per model call, messages and reply read from the object its `content_ref` names, and `{ "expired":
  true }` once `content_expires_at` has passed. In a tenant at `metadata_only` there is no captured content and
  the response carries no `content` member at all. A caller from another tenant — an operator included — gets
  `404 resource.not_found`: an operator has no path through the API to another tenant's record, with or without
  a support access open (02 §5.11, 04 §4.3); `?tenant_id=` is ignored on this route. The one way to that content is
  the support procedure of 04 §5.3, which is outside the API. Every allowed read audits `request.record_read`
  (request id, `include_content`: true or false); a `403` is audited with outcome `denied` and the request id.
- **A request's capabilities** (02 §5.11). A request **served directly** has no run and no `task_runs` rows (05 §6.3):
  its one capability is that of `requests.routing`. A request that ran a plan or a workflow has the capabilities
  of its `runtime.task_runs` rows — one, or several for a compound or planned request. What an agent calls inside
  its task is not one. A request that ran no capability (a refusal, a fallback reply) has nothing to review:
  a flag on it is dropped, with a log line carrying the request id and the reason, and counted in the job's
  result line. The **first task** is the one with the earliest `started_at`, ties by `task_id` (the routed
  capability for a direct request). There is at most one item per (request, capability).
- **Sampling.** `sample_hash(request_id)` is two numbers from `h = hashlib.sha256(request_id.encode()).hexdigest()`:
  `int(h[:8], 16) / 2**32` (the random draw) and `int(h[8:16], 16) / 2**32` (the second-reviewer draw). Nothing
  but the request id enters them, so a choice cannot depend on how the request went and a re-run chooses the
  same requests. `weekly_rate(target, n) = min(1, target / max(1, n))`, `n` being the `completed` requests of the previous 7 days in which the capability ran (as above); a capability with no history has rate 1.
- **Rates.** `quality_review_state` has a row per (tenant, capability) of an enabled pack that the collector has
  seen; it also holds the watermark `collected_through`. A capability **with an entry in its pack's
  `quality.objectives`** (08 §3) gets `rate = weekly_rate(...)`, `rate_set_at`, and `target_used =
  quality.review_target_per_week`; one without gets `rate = 0` and is never drawn (the pack says which answers an
  expert judges). Rates are recomputed at the first run at or after Monday 00:00 UTC (`rate_set_at` before that
  Monday), **and at once, in any run, when `target_used` differs from the tenant's current
  `quality.review_target_per_week`**, the 7 days being those before the run. A capability with an objective and
  no row yet gets one with rate 1.
- **Collecting.** For each tenant with `quality.review_enabled`: read the tenant's watermark (the least
  `collected_through` of its rows; with no row yet, `--since`, default now − 1 hour) and take the requests with
  `coalesce(completed_at, created_at)` in `(watermark, now − AEP_REVIEW_COLLECT_LAG_SECONDS]` — **finished at
  least that long, so that every row the record reads has been written** — advancing every row's
  `collected_through` in the same transaction as the upserts. **The hash is tested here and only here**: once
  for each (request, capability), when the watermark reaches the request, against the rate in force at that pass. Eligible: status `completed` for the random stratum; for the flagged stratum
  `completed`, and also `failed` with `error.code = approval.rejected`, which is what an approver's rejection
  leaves behind (reason `write_rejected`).
  - *Random.* For each capability of the request that has a rate above 0: drawn when `sample_hash(request_id)[0]
    < rate(capability)`, and then `upsert_item(..., drawn=True)`. `reviews_needed` is 2 when drawn **and**
    `sample_hash(request_id)[1] < quality.double_review_share`, else 1. A compound or planned request can be
    drawn once for each of its capabilities.
  - *Flagged.* Any capability of an enabled pack, with a reason, **filed under the capability the reason is
    about**: `evaluator_failed` → the evaluator's target capability (WP-7.10); `statements_removed` → the
    capability whose retrieval task's stored evidence has at least one `removed` entry; `write_rejected` → the
    capability of the rejected action; `feedback_down` and `reasked` → the capability of the request's first
    task. A flag never causes a draw — a draw that a bad outcome could bring about would fill the random sample
    with failures. A flag on a request the pass **has already gone by** (it was drawn or not then) makes a
    `flagged` item, or adds its reason to the item the pass made (a `random` item keeps `random` **and** every
    reason). A flag on a request the pass **has not reached** makes a `flagged` item (`drawn = None`), which
    the pass promotes to `random` — with its `reviews_needed` — **if it then draws it**, and leaves `flagged`
    otherwise; a promoted item that had been dismissed `over_cap` is reopened. A request rated down after the
    rate has risen, whose pass is already behind it, is **not** promoted.
  - *Stored with the item:* `required_permissions` — the permissions required by the manifests of **every**
    capability the request ran, each at the version it ran (`task_runs.capability_version`, or the version in
    the routing decision for a direct request), not today's manifests, since the reviewer sees the whole
    record; `used_tools` — whether the request has any row in `runtime.tool_executions`, whatever its status,
    over the whole request; `pack_id` — the pack of the item's capability; `iso_week` — the request's
    `created_at` in UTC, `f"{y}-W{w:02d}"` from `isocalendar()`; `expires_at`, fixed now and never moved:
    the earliest of the moment the request's text expires (its `created_at` + `retention.request_days`), the
    moment its stored outputs expire (its `created_at` + `retention.task_output_days`) and item `created_at` +
    28 days.
- **The cap.** After the upserts, per capability and `iso_week`, flagged items (`stratum = flagged`, not
  dismissed by a reviewer) in excess of `3 × quality.review_target_per_week` are set `dismissed` with
  `dismiss_reason = 'over_cap'`, **oldest first** — so the newest `3 × target` stay. With a target of 0 every
  flagged item is dismissed. The random stratum is never capped.
- **Expiry** is a time and nothing else. In the same run an `open` item is set `expired` when `now > expires_at`;
  the retention sweep applies the same rule (03 §13). An absent output expires nothing — an approver's rejection
  leaves none, and its item is reviewable all the same. Subject erasure expires the subject's open items at once.
- **Weeks close.** A week is **closed** 7 days after it ended, or earlier — once it has ended — when none of its
  sampled items is still `open` (an item that has one of the two verdicts it needs is still open).
  `QualityWeek.closed` is that, computed when the summary is read: a verdict given later still counts and
  nothing is frozen. A closed week with fewer than 0.8 of its sampled items reviewed is incomplete.
- **The daily hook.** On its first run of each UTC day for a tenant — detected by a day key in the tenant's
  cache namespace (`TenantCache`; on a cache failure the hooks run, which is harmless because they only set
  gauges) — the job calls `run_daily_checks(tenant_id, now, review_enabled)`, **also for a tenant that has
  turned review off** (`review_enabled = False`), so that what depends on the review can be cleared. The
  computation of the figure and the objective state is WP-7.10's hook; this work package only calls what is
  registered. For a tenant with review off the job itself clears `aep_quality_reviews_open` and
  `aep_quality_review_oldest_open_seconds` (it removes that tenant's samples) and collects nothing.
- **The implicit signals** (06 §6.5), derived by the same run over the same window `(A, B]` of finished
  requests, counted in `aep_implicit_signals_total{tenant, capability, signal}` (the capability of the request's
  first task):
  - `reasked` — for each completed request Q in the window, an earlier completed request P of the same
    conversation and the same subject, at most 10 minutes before Q, routed to the same capability, with the
    same resolved entity values or with a Jaccard similarity of at least 0.8 between the two folded texts'
    word tokens (`aep.common.text.fold`, tokens of two or more characters). **P** is flagged `reasked`, under
    the capability of its first task: it is the answer that did not satisfy;
  - `write_rejected` — an approval whose decision `rejected` falls in the window: the request that proposed the
    action is flagged `write_rejected`, under the capability of the rejected action;
  - `write_declined` — a confirmation answered no, or expired: counted, nothing flagged;
  - `write_modified` — an approver changed the payload before approving (02 §13.3): counted, nothing flagged;
  - `clarification_unanswered` — a request left `waiting_input` whose conversation had no later message for 30
    minutes: counted, nothing flagged. Its condition is known 30 minutes after the request, so this one signal
    reads the window shifted back by `d = max(0, 30 minutes − lag)`: `(A − d, B − d]` — the previous run's upper
    bound, so no request is counted twice.
  These are rates to look at, never a measurement; nothing here changes an answer.
- **Eligibility** (02 §5.11, 04 §9.6). A reviewer is offered an item, and may open or judge it, only when **all four**
  hold, tested on every read and every verdict, for a `Reviewer` (`for_caller` on the API, `for_subject` in the
  summary and the export):
  1. they hold `platform.quality.review` (policy action `quality.review`), the tenant has `quality.review_enabled`
     (else `403 policy.denied` on every review endpoint), and the request is not their own — the request's
     subject is not the reviewer;
  2. they hold **every** permission in the item's `required_permissions`;
  3. `KnowledgeProvider.readable_documents(tenant, reviewer principals, ids)` returns **every** document of
     `EvidenceSource.documents(request_id)` — the documents in the stored evidence of any output of the request,
     what an agent retrieved inside its task included. The test is exact and **fails closed**: when the
     `DocumentSet` is not `complete` (a retrieval output of the request has no stored evidence) nobody is
     eligible;
  4. if `used_tools`: they hold the `quality.reviewPermission` of **every** pack a capability of the request
     belongs to. A pack that declares none has **no reviewer** for such an item; it counts in
     `no_eligible_reviewer`.
  An item with `used_tools = false` needs tests 1 to 3 only, whatever the pack declares. An item that fails any
  test is absent from the list and is `404 resource.not_found` by id — the same `404` as an item of another tenant
  or one that does not exist.
- **A reviewer judges first** (02 §5.11, §6; [ADR-026](../decisions/ADR-026-one-console.md), which amends ADR-025). For a reviewer
  whose verdict on an item is not **final**, the list and the item return `stratum: null` and
  `reasons: null`, and the record returned with the item has `signals: { "withheld": true }`: the user's rating, the
  implicit signals, the deterministic checks and the judges' results are opinions about the answer, and a reviewer
  told that the judge failed it or the user disliked it is no longer an independent measurement (the figure and
  each judge's agreement with experts are computed from these verdicts). Having no verdict is not final: no `answer_review_verdicts` row of theirs with a
  `verdict` of `pass`, `fail` or `unsure` (the row that opening creates has none, and a dismissal is not a verdict).
  A verdict is **final** when (a) 24 hours have passed since it was first given (`decided_at`), or (b) the item has all
  the verdicts it needs (`reviews_needed`), or (c) the reviewer has revealed it. From then the same calls return
  `stratum`, `reasons` and, in the record, `signals` for that reviewer, without being asked. **The response to the
  verdict call does not carry them.** The service decides this from the caller's own verdict row on every read, never
  from the item. So a verdict can be corrected (a wrong key) only while its author still knows nothing more than when
  they judged. What the other reviewer concluded is still never returned (next bullets), and the inspector's record
  (`GET …/requests/{request_id}/record`) is unchanged.
- **Revealing.** `GET …/reviews/{review_id}?reveal=true` is allowed only to a reviewer who has a verdict on the
  item (`verdict` of `pass`, `fail` or `unsure`); otherwise `409 conflict.state`. It returns the item as the list
  shows it with `stratum` and `reasons`, and the record with `signals` in full (the service calls
  `RecordAssembler.build(…, reveal_signals=True)`), sets `revealed_at = now` on that reviewer's verdict row if it is
  null, and so ends their change window: a later replacement of the verdict is `409 conflict.state`. The service
  function is `ReviewService.reveal(ctx, review_id)`. `reveal_signals` is true only when the
  caller's verdict is final (above) — for a plain open as for a reveal.
- **What cannot be withheld.** The record shows what happened to the request — statements a guard removed, a write
  an approver rejected — because that is part of what the user was given. And a person who holds both
  `platform.quality.review` and `platform.requests.inspect` can read the signals in the inspector's record: the two
  should not be bound to the same people (04 §9.6).
- **The list.** Filters `status` (default `open`) and `capability`; the former filters `stratum` and `reason` are
  removed, since a reviewer could use them to read what the withholding hides (the summary still counts by stratum).
  The order is a key fixed per item, ascending: `u = int(sha256(review_id)[:8], 16) / 2**32` for an item of the
  random stratum and `3 * u` for a flagged one. All random items fall in the first third of the range, mixed with
  about a third of the flagged ones, so a reviewer who works from the top completes the sample first and an
  item's place says nothing certain about why it is there. Items
  the system dismissed (`over_cap`) are not listed to reviewers under any filter (the summary still counts them).
  The key is computed in the query from the stored stratum and `review_id`, shown or not; the index
  `answer_reviews_queue` serves the `status` filter, not the order. Cursor pagination. Because ineligible rows are dropped after the query, a request reads at most ten
  pages' worth of rows and returns the next cursor even when the page is short. An item is `{ review_id, request_id,
  capability_id, stratum, reasons, status, created_at, expires_at, my_verdict }` — `stratum` and `reasons` are `null`
  until the caller's verdict is final — ids and labels only, **never
  text**: opening an item is what marks it read, so the list cannot be used to skim answers. `my_verdict` is
  `{ verdict, failure_mode, note, expected, decided_at }` of the caller's own verdict or `null`. Nothing in any
  response — list, item, summary, export — is another reviewer's verdict.
- **Opening an item.** `GET …/reviews/{review_id}` inserts the caller's `answer_review_verdicts` row with
  `first_read_at = now` if there is none, and returns `{ "item", "record", "failure_modes", "modes_version" }`:
  the item as the list returns it, the `RequestRecord` for audience `reviewer`, and the failure modes in force for
  the capability's pack as `{ id, title, description }` with the pack version they come from. Audits
  `quality.review_read` (item id, request id).
- **A verdict.** `POST …/verdict` with `{ verdict, failure_mode?, note?, expected? }`. `failure_mode` is required with
  `fail` and must be an id of the list returned with the item or `other`; with `pass` or `unsure` it is ignored;
  `other` requires `note`; `note` at most 500 characters; `expected` is **text** of at most 2000 characters; a
  violation is `422 request.invalid`. The body never carries `modes_version`: the server stores the pack
  version in force with the verdict. `note` and `expected` are redacted (`aep.common.redaction`) before they are
  stored. A reviewer who has no row yet (they posted without opening the item) gets one with `first_read_at =
  decided_at`, which counts as a verdict "within 10 seconds". **The response is the item as the list now returns it for
  this reviewer, with `my_verdict`; it does not carry `stratum`, `reasons` or `signals`.** One verdict per reviewer per item: a second call by the same reviewer replaces the first
  and keeps its `decided_at` when `now − decided_at` is under 24 hours, and is `409 conflict.state` after — **or as
  soon as an item that needs two verdicts has both, or the reviewer has revealed (`revealed_at` set)**, whatever the time. The item becomes `reviewed` when it has
  `reviews_needed` verdicts. **The first verdict in time** — the earliest `decided_at` among the item's verdicts —
  is the item's verdict wherever one is needed (the figure, the failure counts, the export). Counts
  `aep_quality_verdicts_total`, `aep_quality_failures_total` (on `fail`, with the mode) and
  `aep_quality_review_seconds` (`decided_at − first_read_at`); audits `quality.review_labelled` (item id, request
  id, verdict, failure mode — never `note` or `expected`).
- **Dismissing.** `{ "dismiss": true, "note": str }` on an `open` item sets it `dismissed` with `dismiss_reason =
  'reviewer'`, stores the note on the caller's verdict row (verdict null, `decided_at` set), audits
  `quality.review_labelled` with the verdict `dismissed`, and returns the item. A dismissed random item stays in
  `sampled` and is not `reviewed`.
- **The second, blind verdict.** On an item with `reviews_needed = 2` the second reviewer is offered the item
  exactly as the first; no response ever contains the other reviewer's verdict — `my_verdict` is the caller's own — so
  there is nothing to withhold and nothing to forget to withhold. An item with one verdict stays `open` and in the
  list of every eligible reviewer; the one who gave it sees their own `my_verdict` and may replace it for 24 hours.
- **The summary.** `GET /v1/admin/quality/summary` — policy action `quality.read` (`platform.quality.review`, `platform.audit.read` or, from WP-11.1, `platform.insights.read`) — returns a list of `QualityWeek` (02 §5.11), one per capability and ISO week, newest first,
  `?weeks=` (default 8, at most 52) and `?capability=`; it needs no opt-in and works with review off, so an auditor
  reads the history. Rows exist for every week in range of a capability that has an objective, and for the weeks
  in which any other capability has items. Fields, all counts and rates and no text:
  - `sampled`, `reviewed`, `no_eligible_reviewer`, `expired` — the random stratum. `sampled` is every random item
    of the week, whatever its status; `reviewed` counts sampled items **with a first verdict** (a second may
    still be awaited), so `passed + failed + unsure = reviewed` and `passed + failed` never exceeds it;
    `no_eligible_reviewer` counts the open random items for which `eligible_reviewers(item)` is empty, computed
    when the summary is read;
  - `flagged` (flagged items not dismissed `over_cap`) and `flagged_reviewed`;
  - `passed`, `failed`, `unsure` — the **first** verdicts of random items (a dismissal is not a verdict);
  - `figure` — `passed / (passed + failed)` as a `Share`, the interval being `aep.common.stats.wilson(passed, passed +
    failed)`; `None` with neither. `unsure` is in neither count;
  - `closed` — the rule above; `complete` — `reviewed >= 0.8 * sampled` (so `complete` is `True` for a week with none sampled);
  - `figure_4w`, `complete_4w` — the same over this and the three weeks before it, **pooled** counts (not an average of
    figures); `complete_4w` is true when all four weeks are `complete`;
  - `objective` — the pack's `minPassShare`, `None` with none; `objective_state` is `None` here — WP-7.10 fills it, on
    a closed week, from it and the three before; `evaluators` is `[]` here — WP-7.10 fills it;
  - `failures_by_mode` — first verdicts of `fail`, both strata, by `failure_mode`;
  - `fast_verdict_share` — of the verdicts given for the week's items, the share with `decided_at − first_read_at <=
    10 s`; `None` with no verdicts;
  - `reviewer_agreement` — Cohen's kappa, `(po − pe) / (1 − pe)`, over the items with two verdicts given in the
    trailing 8 weeks, the first by `decided_at` as rater A and the second as rater B, over the labels `pass`,
    `fail`, `unsure`; `None` with fewer than 10 such items or when `pe = 1`.
- **Gauges and counters.** At the end of each hourly run, per tenant and capability,
  `aep_quality_reviews_open{tenant, capability}` (open items) and `aep_quality_review_oldest_open_seconds{tenant,
  capability}` (age of the oldest open item, 0 with none) are set; a tenant that has turned review off has its
  samples removed. `aep_quality_review_items_total{capability, stratum}` is incremented at each item's creation.
- **Export.** `aep quality export` is an operator tool run with `aep_ops` database access, like `aep understanding
  export` (WP-7.5), not an API; `--actor` and `--reason` are the operator's own, as for every mutating `aep` command
  (WP-7.7's convention), and `--reviewer` names the tenant subject whose eligibility filters the items. It selects
  items of the pack's capabilities with status `reviewed` whose first verdict was given since `--since`, **keeps only
  those that subject is eligible for** by the four tests, and writes into `--out`:
  - for each `EvaluationSuite` of the pack whose target is the capability, `<suite_id>.candidates.jsonl` — **one
    line in each such suite's file** for every kept item whose first verdict is `fail`, in the case shape of that suite's type with what is
    known filled in (the question text, `expected` from the reviewer's words, `critical: false`) and an `"id"`
    made from the review id; the lines are incomplete on purpose — a person adds the reference query, the
    `as_user`, the removed identifying detail. A capability with no suite gets `unassigned.candidates.jsonl` in a
    generic shape;
  - for each evaluator of the pack, `judge.<evaluator_id>.labelled.jsonl` — lines of the dataset shape of 08 §8.7
    without `split`: failed items of that evaluator's failure mode as `label: fail`, and passed items of its
    capability as `label: pass`; `shown` holds the parts the evaluator `shows`. The missing `split` makes the
    dataset invalid until a person assigns it.
  It writes audit `quality.exported` to the tenant's trail (actor, reason, reviewer, pack, number of items — never
  text), prints a reminder that the files contain user-written text and must be read for personal data before
  they are committed, and changes no row.
- **Settings and permissions used.** `quality.review_enabled`, `quality.review_target_per_week` (0–500),
  `quality.double_review_share` (0–0.5), `retention.captured_content_days` (WP-1.1); `platform.quality.review`,
  `platform.requests.inspect` (WP-1.5, WP-3.1); the review endpoints apply no administrative step-up: they are
  reads and a reviewer's own judgement (the table of recent sign-ins in 02 §6 names the verdict call among the
  exceptions to its first rule, and the reads are in none of its rows).
- Nothing in this work package changes an answer, a route or a release.

### Tests

`aep/tests/unit/test_quality_sampling.py`:

| Case | Asserts |
|---|---|
| `test_sample_hash_uses_the_first_eight_hex_digits_of_sha256` | Three fixed request ids give the expected values written out in the test |
| `test_second_draw_uses_the_next_eight_digits` | `int(h[8:16], 16) / 2**32` for the same ids |
| `test_weekly_rate_formula` | Target 30 over 200 requests → 0.15; over 20 → 1; over 0 → 1 |
| `test_iso_week_label_at_the_year_boundary` | 2026-12-31 and 2027-01-01 → `2026-W53`; 2027-01-04 → `2027-W01` |
| `test_week_closes_seven_days_after_it_ends_or_when_no_sampled_item_is_open` | Ended 6 days ago with an open item → not closed; ended 6 days ago, none open → closed; ended 7 days ago → closed; a week that has not ended is never closed |

`aep/tests/unit/test_quality_verdict_rules.py`:

| Case | Asserts |
|---|---|
| `test_fail_requires_a_failure_mode` | `fail` without one is `422` |
| `test_failure_mode_must_be_in_the_packs_list_or_other` | An unknown id is `422`; `other` with a note passes |
| `test_other_requires_a_note` | `other` without `note` is `422` |
| `test_note_longer_than_500_is_rejected` | 501 characters → `422`; 500 passes |
| `test_expected_is_text_of_at_most_2000_characters` | 2001 → `422`; 2000 passes |
| `test_expected_that_is_an_object_is_rejected` | `{"a": 1}` → `422` |
| `test_pass_ignores_a_failure_mode` | A `pass` with a mode stores none |
| `test_body_with_modes_version_is_rejected` | An unknown field `modes_version` → `422`; the stored value is the server's |

`aep/tests/unit/test_quality_summary_math.py`:

| Case | Asserts |
|---|---|
| `test_figure_counts_only_pass_and_fail_and_has_a_wilson_interval` | 27 pass, 3 fail → 0.90 with the interval of 06 §6.3 |
| `test_unsure_is_in_neither_count` | 10 pass, 5 fail, 5 unsure → `figure` is 10/15 and `unsure` is 5 |
| `test_reviewed_counts_first_verdicts_and_passed_plus_failed_never_exceeds_it` | Items with one of two needed verdicts count in `reviewed`; `passed + failed + unsure == reviewed` over a mixed history |
| `test_week_is_incomplete_below_80_percent_reviewed` | 23 of 30 reviewed → `complete` false; 24 → true |
| `test_four_week_figure_pools_counts` | Pooled counts, not the mean of four figures |
| `test_complete_4w_needs_all_four_weeks` | One incomplete week → false |
| `test_kappa_known_example` | A hand-computed 2×2 and a three-label table |
| `test_kappa_is_none_below_ten_items_or_when_chance_agreement_is_one` | Nine items → `None`; all one label → `None` |

`aep/tests/integration/test_quality_collector.py` (real Postgres; the lag setting at 0 in the test settings):

| Case | Asserts |
|---|---|
| `test_random_items_follow_the_hash_and_the_rate` | 200 completed requests, rate 0.15 → exactly the requests with `sample_hash < 0.15` have items, stratum `random`; a re-run adds none |
| `test_rate_is_set_on_monday_from_the_previous_seven_days` | A run after Monday 00:00 UTC sets `min(1, target / max(1, n))`, `n` being the completed requests of the 7 days before in which the capability ran (a capability that ran inside a compound request counts); a run on Wednesday leaves it; a capability with no history gets 1 |
| `test_since_sets_the_watermark_for_capabilities_without_a_state_row` | `--since` an hour before a request: it is collected; with the default and a request two hours old, it is not; a capability with a row ignores `--since` |
| `test_rate_is_recomputed_at_once_when_the_target_changes` | `target_used` differs from the tenant's setting → the next run recomputes mid-week and stores the new `target_used` |
| `test_no_random_draw_without_an_objective` | A capability with no entry in `quality.objectives` has rate 0 and no random item, though a down-rating on it still creates a flagged item |
| `test_double_review_share_uses_the_second_draw` | `double_review_share = 0.5`: `reviews_needed = 2` exactly for drawn requests whose second draw is under 0.5 |
| `test_compound_request_with_two_objective_capabilities_yields_two_items` | One request, two top-level tasks, both drawn → two items with the same `request_id` and different `capability_id`; the unique key holds |
| `test_planned_request_yields_one_item_per_top_level_capability` | A planned request of three tasks over two capabilities → items for the two capabilities, none for a third without an objective |
| `test_flag_is_filed_under_the_capability_it_is_about` | `evaluator_failed` under the evaluator's target; `statements_removed` under the task that removed them; `write_rejected` under the rejected action's capability; `feedback_down` and `reasked` under the first task's |
| `test_flagged_reasons_and_a_random_item_keeps_both` | A request the pass drew and that is later rated down is `random` with reasons `["feedback_down"]`; an undrawn one becomes `flagged` |
| `test_upsert_item_never_tests_the_hash` | `upsert_item(..., drawn=None)` for a request whose first draw is under the rate creates a `flagged` item, never `random` |
| `test_flag_before_the_pass_reaches_the_request_is_promoted_only_if_the_pass_draws_it` | Two requests flagged before the watermark reaches them: the one whose first draw is under the rate is `random` after the pass (with its `reviews_needed`), the other stays `flagged`; a promoted item that had been dismissed `over_cap` is reopened |
| `test_request_rated_down_after_the_rate_rose_is_not_promoted` | The pass went by the request at rate 0.1 (undrawn); the rate then rises to 1 and the request is rated down: the item is `flagged`, never `random` |
| `test_direct_path_request_yields_one_item_from_the_routing_decision` | Shaped like T25: a policy question served directly (no `workflow_runs`, no `task_runs` rows) by `kb.policies.search`, rate 1: one `random` item for that capability, taken from `requests.routing` |
| `test_request_that_ran_no_capability_yields_no_item_and_drops_the_flag` | A refusal with a down-rating: no item; the flag is dropped and counted in the job's result line |
| `test_an_agents_inner_calls_are_not_capabilities` | An agent task that calls two capabilities inside its run: one item, for the agent's capability |
| `test_statements_removed_comes_from_the_stored_evidence` | A task output whose `evidence.removed` has an entry → reason `statements_removed`; one with an empty list → none |
| `test_required_permissions_cover_every_capability_the_request_ran_at_the_versions_it_ran` | A compound request over two capabilities: both items hold the union of their manifests' permissions; after a manifest changes, an item made from an older run still holds the permissions of the version that ran |
| `test_used_tools_is_over_the_whole_request_whatever_the_status` | A request with a failed `tool_executions` row for a different capability than the item's: `used_tools` is true for each of its items; with no row, false |
| `test_flagged_cap_dismisses_oldest_first` | Target 2, seven flagged items in one ISO week → the oldest is `dismissed` with `over_cap`, six remain open; the random stratum is untouched; target 0 dismisses all |
| `test_only_completed_requests_are_random_and_a_rejected_write_is_flagged` | A `failed` request creates nothing, unless `error.code = approval.rejected`, which creates a flagged item with `write_rejected`, never a random one |
| `test_request_finished_less_than_the_lag_ago_is_not_collected` | With the lag at 300: a request finished 4 minutes ago waits; one finished 6 minutes ago is collected |
| `test_expires_at_is_the_earliest_of_text_outputs_and_28_days` | Defaults (90 and 30 days), item made at once: item `created_at` + 28 days; `task_output_days` 7: the request's `created_at` + 7 days; `request_days` 10 with an item made 5 days after the request: the request's `created_at` + 10 days |
| `test_an_absent_output_expires_nothing` | A `write_rejected` item for a failed request (it has no task output) is `open` and reviewable until `expires_at` |
| `test_item_expires_at_its_time` | `now > expires_at` → `expired` by the pass and by the sweep; an `expired` item is not in the default list |
| `test_watermark_advances_with_the_upserts_and_a_failure_rolls_both_back` | A failure after the upserts leaves the watermark unchanged and no items |
| `test_disabled_tenant_collects_nothing_and_its_gauges_are_cleared` | `review_enabled` false → no items; the tenant's `aep_quality_reviews_open` samples are removed |
| `test_job_may_open_an_ops_session` | `quality_review_collect` is in `ALLOWED_OPS_JOBS` and `JOBS`, interval one hour |
| `test_gauges_and_counters` | `aep_quality_review_items_total` by stratum; the two gauges per tenant and capability |
| `test_daily_hook_is_called_once_per_utc_day_with_review_state` | A spy registered with `register_daily_check` is called once on the first run of a day with `(tenant_id, now, True)`, not on the second; for a tenant with review off it is called with `False` |
| `test_daily_hook_is_registered_in_the_shared_bootstrap` | A spy registered through `build_container`'s registry is called when the job runs from `aep jobs run` and when it runs in the API process (`run_in_api`) |

`aep/tests/integration/test_quality_implicit_signals.py`:

| Case | Asserts |
|---|---|
| `test_reasked_by_same_entities_flags_the_earlier_request` | P is flagged `reasked`, Q is not |
| `test_reasked_by_word_overlap_at_point_eight` | Jaccard 0.8 counts; 0.79 does not |
| `test_reasked_after_eleven_minutes_or_in_another_conversation_is_not_a_signal` | Neither is counted or flagged |
| `test_write_rejected_flags_the_proposing_request` | Flagged under the rejected action's capability |
| `test_write_declined_and_modified_are_counted_and_flag_nothing` | Counted; no item |
| `test_clarification_unanswered_after_thirty_minutes_and_counted_once` | Counted in one run only, across two consecutive runs |
| `test_signals_are_counted_by_tenant_capability_and_signal` | `aep_implicit_signals_total{tenant, capability, signal}` |

`aep/tests/integration/test_request_record.py`:

| Case | Asserts |
|---|---|
| `test_record_assembles_a_knowledge_answer` | Header, input with history, understanding, steps, output, versions; evidence from the stored `task_outputs.evidence` (a row written by the test) |
| `test_knowledge_passage_text_only_for_a_document_the_reader_may_read` | The same record read by `alice` and by `erin`, through `readable_documents` and `chunks`: the restricted document's passage has text for `erin`; for `alice` it carries the `document_id` alone |
| `test_changed_or_deleted_chunk_reads_changed` | A chunk of a readable document removed from the index after the answer → `{ "changed": true }`; its neighbours keep their text |
| `test_cited_flag_and_removed_statements_come_from_the_stored_trace` | `cited` per passage and `removed` with reasons `no_valid_quote` and `judge` |
| `test_record_assembles_a_semantic_answer_without_stored_evidence` | With `FakeCube` (`aep/tests/support/fake_cube.py`, WP-6.5; no container): the typed query from `args_redacted`, the interpretation and the rows (at most 200) from the stored result; no `task_outputs.evidence` row is needed |
| `test_semantic_rows_are_capped_at_200` | 250 stored rows → 200 in the record |
| `test_record_carries_subject_ref_and_no_subject_id` | Sentinel subject id and user name absent from the JSON for both audiences |
| `test_expired_parts_read_expired_not_missing` | Input, output, step arguments and evidence each read `{ "expired": true }` after their retention |
| `test_reviewer_audience_has_no_content_and_no_feedback_comment` | Neither member present |
| `test_inspector_audience_has_the_comment_and_the_whole_history` | The feedback comment, every assistant turn and the summary of older turns are present for `inspector` |
| `test_reviewer_history_shows_the_askers_turns_and_withholds_others` | An earlier assistant turn from a request the reviewer passes tests 2–4 for is shown; one from a request that used a tool, for a reviewer without the pack's review permission, is `{ "withheld": true }` |
| `test_the_summary_of_older_turns_is_always_withheld_for_a_reviewer` | The model-written summary (05 §11) reads `{ "withheld": true }` for audience `reviewer`, and is present for `inspector` |
| `test_include_content_reads_the_captured_exchanges` | Each exchange read from the object its `content_ref` names |
| `test_metadata_only_tenant_has_no_content_member` | `?include=content` on a `metadata_only` tenant returns the record with no `content` key |
| `test_nothing_is_copied_into_a_table` | Row counts of every table unchanged by a read |

`aep/tests/integration/test_quality_eligibility.py`:

| Case | Asserts |
|---|---|
| `test_tool_using_item_in_a_pack_without_review_permission_has_no_reviewer` | `used_tools = true`, pack declares none: every holder of `platform.quality.review` is refused; the item counts in `no_eligible_reviewer` |
| `test_item_without_tools_is_offered_without_the_packs_review_permission` | `used_tools = false` in a pack that declares `reviewPermission`: a reviewer who lacks it is offered the item, and may open and judge it |
| `test_tool_using_item_is_offered_to_a_holder_of_the_packs_review_permission` | The same item, with `quality.reviewPermission` held: listed, opened and judged |
| `test_tool_using_compound_request_needs_the_review_permission_of_every_pack` | A request that ran capabilities of two packs with a tool in one: a holder of one pack's permission only is refused; of both, offered |
| `test_required_permissions_must_all_be_held` | Holding all but one of the permissions the whole request needed, those of the second capability included → absent |
| `test_cited_documents_must_all_be_readable` | One unreadable document of several → absent |
| `test_documents_an_agent_retrieved_inside_its_task_count` | An agent capability whose task retrieved a restricted document the item's own answer does not cite: a reviewer who may not read it is refused |
| `test_test_3_fails_closed_without_stored_evidence` | A retrieval output of the request with no stored `evidence` (`DocumentSet.complete` false): every holder of `platform.quality.review` is refused, and the item counts in `no_eligible_reviewer` |
| `test_nobody_reviews_their_own_request` | `alice` (who holds `platform.quality.review` through `data_steward`) asks: the item is absent from her list and `404` by id for GET and POST; `bob` sees it |
| `test_eligibility_is_applied_on_every_route` | List, GET and POST each refuse an ineligible reviewer |
| `test_eligible_reviewers_equals_the_set_worked_out_by_hand` | A fixture of six subjects with different roles and groups, one of them the asker: `eligible_reviewers(item)` is exactly the hand-worked set, each built through `Reviewer.for_subject` |
| `test_reviewer_for_subject_resolves_like_the_access_report` | `Reviewer.for_subject` and the access report give the same permissions for a subject with a role, a group and a suppressed default binding |

`aep/tests/integration/test_quality_reviews_api.py`:

| Case | Asserts |
|---|---|
| `test_list_order_filters_and_cursor` | The filters `status` and `capability`; cursor; no text or subject in any item; the parameters `stratum` and `reason` are not defined and change nothing |
| `test_stratum_reasons_and_signals_are_withheld_before_a_verdict` | An item with stratum `flagged`, reasons `feedback_down` and a failed judge result: the reviewer's list and item show `stratum: null`, `reasons: null` and `record.signals = { "withheld": true }`; opening the item (the row with `first_read_at` only) changes nothing |
| `test_still_withheld_after_a_verdict` | After the verdict (one verdict, under 24 hours, item needing two) the list, the item and the verdict call's own response still show `stratum: null`, `reasons: null` and withheld `signals`; a dismissal reveals nothing |
| `test_reveal_returns_them_and_ends_the_change_window` | `?reveal=true` after a verdict returns the stratum, the reasons and the signals and sets `revealed_at` on that reviewer's row; a replacement of the verdict is then `409 conflict.state` |
| `test_reveal_without_a_verdict_is_409` | `?reveal=true` by a reviewer with no verdict (or only a dismissal or an opened row) → `409 conflict.state`; nothing is returned and no `revealed_at` is set |
| `test_returned_without_asking_after_24_hours_and_when_both_verdicts_exist` | At 24 h 1 s the list and item carry the three; an item with two verdicts carries them for both reviewers at once |
| `test_the_order_mixes_the_strata` | On fabricated `review_id`s every random item has key below 1 and every flagged item a key of `3 * u`, spread to 3; random and flagged items interleave in the first third; the list is ascending by key |
| `test_over_cap_items_are_never_listed_to_reviewers` | An item dismissed with `over_cap` is absent from the list under every filter and `404` by id; the summary still counts it |
| `test_a_replacement_after_reveal_is_409` | Within 24 hours, after `?reveal=true`, the second verdict call → `409 conflict.state`; before it, a replacement succeeds |
| `test_the_inspectors_record_is_unaffected` | `GET …/requests/{request_id}/record` returns the signals in full to the holder of `platform.requests.inspect`, whether or not any reviewer has judged or revealed |
| `test_list_never_returns_text_and_does_not_mark_read` | Sentinel text absent; no `answer_review_verdicts` row is created by a list |
| `test_my_verdict_shape` | `null` before a verdict; afterwards `{ verdict, failure_mode, note, expected, decided_at }` |
| `test_item_response_has_item_record_modes_and_modes_version` | The four members; modes are the pack's (id, title, description), or the platform's list when the pack declares none |
| `test_opening_sets_first_read_once` | A second open keeps the first `first_read_at` |
| `test_pass_fail_unsure_and_the_item_becomes_reviewed` | With `reviews_needed = 1`; with 2 the item stays open after one verdict |
| `test_post_returns_the_item_with_my_verdict` | The response equals the list's item as it reads after the verdict (`my_verdict` set; `stratum` and `reasons` `null`; no `signals`) |
| `test_second_call_replaces_within_24_hours_and_conflicts_after` | `decided_at` unchanged by the replacement; at 24 h 1 s → `409 conflict.state` |
| `test_no_replacement_once_a_two_verdict_item_has_both` | Both reviewers have given theirs: either one's second call within the hour is `409` |
| `test_one_verdict_per_reviewer` | Two reviewers → two rows; the same reviewer → one |
| `test_first_verdict_in_time_is_the_items_verdict` | Two verdicts that disagree: the summary's counts use the earlier `decided_at` |
| `test_note_and_expected_are_redacted_before_storage` | An e-mail address in each is not in the table |
| `test_modes_version_is_stored_by_the_server` | The verdict row holds the pack version in force |
| `test_dismiss_by_reviewer` | `dismissed`, reason `reviewer`, still counted in `sampled`, not `reviewed` |
| `test_verdict_without_opening_counts_as_fast` | `first_read_at = decided_at` |
| `test_audit_events_carry_ids_and_no_text` | `quality.review_read` (item and request ids) on open; `quality.review_labelled` (ids, verdict, mode) on a verdict and on a dismissal; sentinel note and expected never in `details` |
| `test_metrics_on_verdict` | `aep_quality_verdicts_total`, `aep_quality_failures_total` (mode in the closed set), `aep_quality_review_seconds` |

`aep/tests/integration/test_quality_summary.py`:

| Case | Asserts |
|---|---|
| `test_summary_fields_for_a_hand_built_history` | Every field of `QualityWeek` against hand-computed values over three weeks |
| `test_closed_flag_follows_the_rule` | A week ended 8 days ago is closed with an open item; one ended 3 days ago with none open is closed; with one item holding one of two needed verdicts, not closed; a verdict given after closing still changes the counts |
| `test_summary_needs_review_or_audit_permission` | Action `quality.read`: a holder of only `platform.audit.read` is allowed; a user with neither gets `403` (WP-11.1 adds `platform.insights.read` to the list and its own test) |
| `test_summary_works_with_review_disabled` | History is returned |
| `test_summary_is_tenant_scoped` | `dave`'s tenant sees none of `acme`'s weeks, and the reverse |
| `test_no_eligible_reviewer_is_counted` | An open random item no holder of the permission may review |
| `test_objective_is_returned_and_state_and_evaluators_are_empty_here` | `objective_state` is `None`, `evaluators` is `[]` until WP-7.10 |
| `test_summary_holds_no_text_and_no_subject` | Sentinel |
| `test_weeks_parameter_default_eight_and_at_most_52` | 53 → `422` |

`aep/tests/integration/test_quality_export.py`:

| Case | Asserts |
|---|---|
| `test_failed_items_become_candidate_lines_for_the_packs_suites` | One line per failed item in `<suite_id>.candidates.jsonl` |
| `test_one_line_in_each_suite_file_that_targets_the_capability` | Two suites of the pack targeting `kb.policies.search`: the failed item appears once in each file |
| `test_item_without_expected_still_yields_a_candidate_line` | The line is written with `expected` null |
| `test_capability_with_no_suite_goes_to_unassigned` | Lines land in `unassigned.candidates.jsonl` |
| `test_judge_labelled_lines_have_no_split_and_fail_dataset_validation_until_one_is_added` | `aep.evaluation.datasets` rejects the file for the missing `split`; after a `split` is added it loads |
| `test_only_items_the_named_reviewer_is_eligible_for_are_written` | An item the reviewer lacks a permission for is absent from the files |
| `test_export_requires_actor_reason_and_reviewer` | Each missing → usage error, nothing written |
| `test_export_audits_without_text` | `quality.exported` with actor, reason, reviewer, pack and count; sentinel text absent |
| `test_since_filter` | An item whose first verdict is older than `--since` is not written |
| `test_only_first_verdicts_count` | Two verdicts that disagree: the item's line follows the earlier `decided_at` |
| `test_export_changes_no_row_and_prints_the_reminder` | Row counts unchanged; the reminder text is printed |

`aep/tests/integration/test_retention.py` — add: `test_review_note_and_expected_are_nulled_after_180_days`;
`test_review_rows_are_deleted_after_400_days`; `test_open_item_past_expires_at_is_marked_expired`.
`aep/tests/integration/test_erasure.py` — add:

| Case | Asserts |
|---|---|
| `test_erase_subject_nulls_request_text_and_result_and_deletes_outputs_and_captured_exchanges` | For that subject's requests only; another subject's are untouched |
| `test_erase_subject_expires_their_open_review_items` | Status `expired`; not in any reviewer's list |
| `test_erase_subject_nulls_note_and_expected_on_their_items` | Verdict rows keep `verdict` and `failure_mode` |
| `test_record_after_erasure_reads_expired_parts` | The record of an erased subject's request reads `input`, `output`, evidence and `content` as `{ "expired": true }` |

`aep/tests/integration/test_tenant_data_map_quality.py`: `test_quality_tables_are_in_the_map_and_purged_in_order` (verdicts before items before requests; `quality_review_state` deleted).

`aep/tests/security/test_quality_access.py` (S81–S84 and S88; each assertion also checks that no response carries a subject id):

| Case | Asserts |
|---|---|
| `test_s81_without_the_permission_is_403` | A user without `platform.quality.review`: `403` on the list, an item and a verdict |
| `test_s81_tenant_that_has_not_opted_in_is_403` | `quality.review_enabled = false`: `403`; no items were collected |
| `test_s81_another_tenants_item_is_404` | `dave` (`globex`, permission written into his bindings) asks for `acme`'s item id → `404 resource.not_found` |
| `test_s81_reviewer_lacking_a_permission_the_capability_requires` | Absent from the list and `404` by id, for GET and POST |
| `test_s81_reviewer_who_may_not_read_a_cited_document` | `alice` asks a question answered from a document readable by `erin` only; a reviewer without `knowledge.read` on it: absent and `404`; `erin` sees the item |
| `test_s81_tool_answer_without_the_packs_review_permission` | A holder of `platform.quality.review` and of every required permission, without `quality.reviewPermission`: absent and `404`; with it, offered |
| `test_s81_the_asker_cannot_review_their_own_request` | Absent and `404` for the person who asked, though they hold every permission |
| `test_s81_no_response_carries_a_subject_id` | A sentinel subject id and user name in none of the list, item, record, summary or export |
| `test_s81_parts_past_retention_read_expired` | With the request's text nulled the record's `input` is `{ "expired": true }` |
| `test_s81_an_earlier_reply_the_reviewer_could_not_be_offered_reads_withheld` | In a conversation whose earlier answer used a tool: for a reviewer without the pack's review permission the earlier assistant turn is `{ "withheld": true }`, the asker's own turns are shown |
| `test_s82_second_reviewer_never_sees_the_first_verdict` | `reviews_needed = 2`: the list and item responses of reviewer 2, before and after giving a verdict, hold no verdict but their own — and what reviewer 2 is shown once their verdict is final (`stratum`, `reasons`, `signals`) carries nothing of the first verdict |
| `test_s88_a_reviewer_judges_before_being_told` | A reviewer lists the queue and opens an item they have not judged: `stratum`, `reasons` and `signals` are withheld; after their verdict they are still withheld; `?reveal=true` returns them and a replacement of the verdict is then `409` |
| `test_s82_the_figure_uses_the_first_verdict_and_the_summary_counts_the_pair` | The figure counts the earlier `decided_at`; with at least ten pairs seeded `reviewer_agreement` counts them |
| `test_s83_record_with_content_without_inspect_permission_is_403` | A user without `platform.requests.inspect` asking `?include=content` gets `403` |
| `test_s83_holder_in_a_tenant_at_metadata_only_gets_no_content` | The record, with no `content` member |
| `test_s83_content_past_captured_content_days_reads_expired` | `content` entries `{ "expired": true }` |
| `test_s83_operator_has_no_api_path_to_another_tenants_record` | `carol` (operator, not a member of `globex`) against a `globex` request, with and without `?tenant_id=globex`: `404`; the same after `aep support open` (WP-7.7) — the support access is not an API path |
| `test_s83_each_allowed_read_is_one_audit_event` | One `request.record_read` per allowed call, with `include_content` true or false; denied reads audited as `denied` |
| `test_s84_reference_capture_keeps_content_off_spans_logs_and_labels` | One compound request — the T02 policy question ("What is our annual leave policy?") and a request to the briefing agent (`sample.briefing.create`) — so that one request has a retrieved passage and a tool result; tenant and ceiling at `reference`, sentinels in the message, the passage and the tool result; none in any span attribute, log line or metric label; the `chat` spans carry only `aep.content.ref` |
| `test_s84_the_object_is_under_the_tenants_prefix_and_holds_the_redacted_exchange` | The key starts with the tenant id; the object holds the exchange with sentinels redacted |
| `test_s84_retention_sweep_deletes_the_object_and_nulls_the_reference` | After `captured_content_days`: object gone, `content_ref` and `content_expires_at` null; the record reads `content` expired |

### Acceptance

```bash
cd aep && uv run alembic upgrade head
uv run pytest -m "unit or integration or security" tests/unit/test_quality_sampling.py \
  tests/unit/test_quality_verdict_rules.py tests/unit/test_quality_summary_math.py \
  tests/integration/test_quality_collector.py tests/integration/test_quality_implicit_signals.py \
  tests/integration/test_request_record.py tests/integration/test_quality_eligibility.py \
  tests/integration/test_quality_reviews_api.py tests/integration/test_quality_summary.py \
  tests/integration/test_quality_export.py tests/integration/test_tenant_data_map_quality.py \
  tests/integration/test_retention.py tests/integration/test_erasure.py tests/security/test_quality_access.py
make aep-up
CAROL=$(make -s aep-token USER=carol); FRANK=$(make -s aep-token USER=frank)
# review is off in the development seed; turn it on for acme (a security setting: a second person confirms)
CHG=$(curl -fsS -X PATCH localhost:8100/v1/admin/tenants/acme/settings -H "Authorization: Bearer $CAROL" \
  -H 'Content-Type: application/json' -d '{"quality":{"review_enabled":true}}' | python -c 'import json,sys; print(json.load(sys.stdin).get("change_id",""))')
[ -n "$CHG" ] && curl -fsS -X POST "localhost:8100/v1/admin/changes/$CHG/decision?tenant_id=acme" -H "Authorization: Bearer $FRANK" \
  -H 'Content-Type: application/json' -d '{"decision":"approve","comment":"acceptance"}'
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)                                             # before the question
make aep-ask Q="What is our annual leave policy?" USER=alice
AEP_REVIEW_COLLECT_LAG_SECONDS=0 AEP_ENV=dev uv run aep jobs run quality_review_collect --since "$SINCE"   # "quality_review_collect: ok"
BOB=$(make -s aep-token USER=bob)
curl -fsS localhost:8100/v1/admin/quality/reviews -H "Authorization: Bearer $BOB" | python -m json.tool   # one item; stratum and reasons are null
curl -fsS localhost:8100/v1/admin/quality/reviews/<review_id> -H "Authorization: Bearer $BOB" | python -m json.tool   # item, record, failure_modes
curl -fsS -X POST localhost:8100/v1/admin/quality/reviews/<review_id>/verdict -H "Authorization: Bearer $BOB" \
  -H 'Content-Type: application/json' -d '{"verdict":"fail","failure_mode":"unsupported_statement","note":"acceptance"}'
curl -fsS localhost:8100/v1/admin/quality/summary -H "Authorization: Bearer $BOB" | python -m json.tool   # this week: one more sampled, reviewed and failed than before (compare, the stack may be used)
AEP_ENV=dev uv run aep quality export --tenant acme --pack sample_pack --reviewer <bob's subject id, from GET /v1/me> --out /tmp/aep-quality \
  --actor dev --reason "acceptance" && ls /tmp/aep-quality
# restore: the same PATCH with {"quality":{"review_enabled":false}} (a tightening, applied at once)
```

### Out of scope

Judges and the figure's objective state (WP-7.10); a page for reviewers (the console's Review page, WP-11.5); a second look at
disagreements; assigning items to named reviewers; automatic action on a verdict — nothing a reviewer does changes
an answer, a route or a release; exporting to an external labelling tool; writing the evidence (WP-6.2, WP-6.6).

### Pitfalls

- The sample must not depend on the outcome. Do not weight, skip or re-draw requests by status, rating or
  length: the hash of the request id and the rate are the whole rule, and the figure is only honest because of it.
- Flagged items are where failures are found; they say nothing about how common failures are. Never let a
  flagged item into `passed`, `failed` or `figure`.
- Eligibility is a test of the reader, applied on every read. Filtering the list and forgetting the by-id route is
  the leak: test the by-id route for every rule. The history rule is the same test applied to an earlier turn.
- The record is assembled from rows that already expire. Do not store a rendered copy "for the reviewer's
  convenience", and do not add text columns to `answer_reviews`.
- Showing a reviewer why an item was drawn, or what a judge or the user concluded, before their verdict makes the verdict a reaction to it. Withhold `stratum`, `reasons` and `signals` in every response until the caller's own verdict is final (24 hours, the verdicts it needs, or `?reveal=true`), never return them from the verdict call, and do not bring back a filter on them or an order that shows the stratum.
- The list shows no text so that opening an item — which is audited and which marks it read — is the only way to
  read an answer. Adding a preview to the list defeats both.
- A verdict's `note` and `expected` are the reviewer's words and can contain anything: redact them before they are
  stored and keep them out of audit details and logs.
- Counting a replaced verdict twice, or taking the latest of two reviewers' verdicts instead of the first, moves
  the figure. The first verdict in time is the item's verdict.
- A flag filed under the wrong capability sends a reviewer a different part of the answer than the one that failed.
  The capability is part of the item's identity, not a label.

---

## WP-7.10 — Judges, live checks and the quality figure

**Goal.** Let a model judge one failure of one capability, and be believed only as far as it has been measured against
the use case's expert; run judges on a sample of live answers within a daily budget; keep measuring them against
the expert's verdicts, tenant by tenant; and turn the expert's sample into a figure and an objective each
capability is held to.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-7.2, WP-7.3, WP-7.9
**Read first.** 06 §2.4, §6.1, §6.3 (gates), §6.4 (`aep eval judge`, per environment), §6.5 (online evaluation), §6.7,
§6.8 (all), §8 (the Quality dashboard, the objective row, the alerts), §8.4 (the figure, the objective, the
evidence); 08 §3, §8.4 (`evaluator:<id>`), §8.7 (`Evaluator`, the knowledge judge as an evaluator), §12 (C14, K16, K17);
02 §3.4 (`quality`), §5.11 (the summary, `EvaluatorWeek`), §14.3, §14.4 (the knowledge judge), §15 (`judge-default`,
pinning, the seed's pins), §16.2 (`evaluator.validated`), §17.2 (`gen_ai.evaluation.result`), §17.3; 03 §11
(`evaluator_results`, `judge_validations`), §13; 04 §12 (S85); 07 §3.2, §4 (`aep-eval-judges`), §6.2 (judges, per
environment), §7; [deep dive 08 §3.6, §3.7, §3.9, §3.14](../deep-dives/08-evaluation-and-observability.md);
[ADR-025](../decisions/ADR-025-quality-operating-model.md).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0014_evaluators.py` | `runtime.evaluator_results` (row security, grants) and `evals.judge_validations` (platform-level, no row security) exactly as 03 §11 |
| `aep/src/aep/storage/tenant_data.py` | `runtime.evaluator_results` added to `TENANT_DATA_MAP` with its `reason` ("what a judge said about a live request; no text"), `on_purge = delete`, ordered before `runtime.requests`. `evals.judge_validations` is platform-level and is not in the map |
| `aep/src/aep/worker/jobs/retention.py` | Extend `retention_sweep` (owner WP-6.3): delete `runtime.evaluator_results` rows older than 400 days (03 §13), tenant by tenant |
| `aep/src/aep/evaluation/judges.py` | `JudgeRunner.validate(evaluator, mode, *, force=False) -> Validation \| Skipped`; `has_valid_row(evaluator) -> bool` (the newest row for the evaluator's version, prompt version and the profile's pinned `provider_model` passed, and is usable in this environment); `JudgeReply` (`{ "result": "pass" \| "fail" \| "unknown" }`); `judge_one(evaluator, shown, ctx) -> JudgeResult` — one `ModelGateway.structured` call, purpose `eval`, for an evaluator whose prompt is the pack's own. An evaluator whose prompt is `platform.knowledge.judge@1` is validated by calling WP-6.6's `aep.knowledge.judge.judge(statements, ctx, purpose="eval")`, which builds its messages with the shared `build_messages(statements)` — the function the answerer calls with `purpose="guard"` — and by nothing else |
| `aep/src/aep/evaluation/datasets.py` | Extend with the judge dataset line of 08 §8.7: `{ id, split, shown, label, note?, mock_result? }`, line-numbered errors |
| `aep/src/aep/evaluation/platform_evaluators/` | `platform.groundedness` — `groundedness.yaml` (kind `Evaluator`, prompt `platform.knowledge.judge@1`, `profile: fast-classifier`, `minTpr` and `minTnr` 0.80, no `online` section) and `groundedness.jsonl`: labelled single statements with their quotes, built from the sample pack's documents — at least 30 `pass` and 30 `fail` lines with `split: test`, and `dev` lines, each with a `mock_result`; `platform_evaluators() -> list[Evaluator]` |
| `aep/src/aep/evaluation/gates.py`, `aep/src/aep/evaluation/runners/grounding.py`, `e2e.py` | A gate may name `evaluator:<id>` **only for an evaluator of the pack whose prompt is the pack's own, and only in a suite of type `grounding` or `e2e`** (rule C14): the runner judges each case's answer with `judge_one`, showing `question` = the case's question or message, `answer` = the answer the run produced, `evidence` = the passages it cited (`grounding`) or the evidence of the request's record (`e2e`). The metric is the share of cases that passed. A gate on an evaluator with a valid row counts; one without is **reported** (`GateResult.counted = false`) and neither passes nor fails the run; in `mock` mode the metric is `null` and the gate is skipped. Naming an evaluator in another suite type, or one whose prompt is `platform.knowledge.judge@1`, is refused at load. **The `faithfulness` gate** — the metric is computed in WP-7.2's `grounding` runner in `live` mode — counts only while `platform.groundedness`, or the pack's own evaluator with that prompt that targets the suite's capability, has a valid row in the environment (`has_valid_row`); otherwise the figure is reported and the gate does not count. WP-7.2 reports the metric and does not count its gate; this work package adds the check to `gates.py` |
| `aep/src/aep/cli.py` | `aep eval judge --evaluator <id> [--mode live\|mock] [--force]`, `aep eval judge --all [--mode …] [--force]`; `aep quality evidence --tenant <id> [--since 90d] [--json]` |
| `aep/src/aep/quality/online.py` | `OnlineEvaluator.run(tenant_id, now)`: the deterministic checks and the judges |
| `aep/src/aep/worker/jobs/online_evaluate.py` | Job `online_evaluate`, every ten minutes. It lists tenants through `ops_session("online_evaluate")`, so it is added to `JOBS` and to `ALLOWED_OPS_JOBS` (WP-0.3), then works per tenant |
| `aep/src/aep/quality/agreement.py` | `evaluator_agreement(tenant_id, evaluator, now) -> Agreement` (counts, `tpr`, `tnr` as `Share`, `ok`); `is_validated(evaluator, tenant_id) -> bool` — a valid row (`has_valid_row`) **and** agreement not failed for that tenant, cached 60 seconds. `online_evaluate` works the agreement out at the start of each pass and sets `aep_evaluator_agreement_ok{tenant, evaluator}` |
| `aep/src/aep/quality/objective.py` | `objective_state(figure_4w, complete_4w, objective) -> int \| None`; `daily_check(tenant_id, now, review_enabled)` — the function registered with WP-7.9's `register_daily_check` in `build_container` (`aep/src/aep/runtime/container.py`, the shared bootstrap, so that a job run from the API process or from `aep jobs run` calls it too) |
| `aep/src/aep/quality/summary.py`, `aep/src/aep/quality/service.py` | Fill `QualityWeek.objective_state` and `QualityWeek.evaluators` (`EvaluatorWeek`); the verdict path also calls `record_evaluation("review", …)` (WP-7.1) |
| `aep/src/aep/quality/evidence.py` | `build_evidence(tenant_id, since) -> Evidence` (the six sections of 06 §8.4); `render_markdown(evidence)` |
| `deploy/grafana/dashboards/quality.json` | The tenth dashboard, Quality (06 §8), `uid` `aep-quality` |
| `aep/tests/unit/test_dashboards.py` | Now expects ten dashboard files |
| `Makefile` | `aep-eval-judges` — `aep eval judge --all` (07 §4); it skips an evaluator that already has a valid row. Needs real model credentials; part of the nightly live evaluation and of every release, not of `aep-verify` |
| `.github/workflows/aep.yml` | The nightly "Evaluation (live)" stage runs `make aep-eval-judges` after the suites; the release procedure's "Judges, per environment" row (07 §6.2) runs `aep eval judge` in each environment |
| `docs/runbooks/the-quality-objective-is-at-risk-or-missed.md` | The runbook of 07 §7 with the seven headings `test_runbooks.py` requires, written against `GET /v1/admin/quality/summary`, `aep quality evidence`, `aep quality export`, `aep eval judge` and the tenant settings. WP-7.10 also empties `PENDING_COMMANDS` in `test_runbooks.py` (WP-7.4), so that `aep eval judge` is checked from now on |
| `aep/tests/security/test_unvalidated_judge.py` | Scenario S85 |

### Specification notes

- **What an evaluator is.** A manifest of kind `Evaluator` (08 §8.7, WP-1.2): one capability, **one** failure mode, a prompt,
  a chat profile, what it `shows`, a validation dataset with `minTpr` and `minTnr` (default 0.80), and optional
  `online.sampleRate` (not allowed with the knowledge judge's prompt, rule C14). A judge with a prompt of the pack's own answers
  `{ "result": "pass" | "fail" | "unknown" }` through `ModelGateway.structured`, purpose `eval`; the profile's
  classification rule applies as for any call (02 §15). A prompt that is a file of the pack is read from the evaluator item's stored `files` (`EvaluatorView.files`, 08 §2.1), whether the judge runs online or in a job, never from the pack directory, and starts with `<!-- prompt: <evaluator id>@<evaluator version> -->` (rule C14) — that header is how
  the mock server identifies it, so `judge_one` sends it intact as the start of the system message — and has the
  version "first 12 hex digits of its sha256" (08 §8.7); a platform prompt has its own version.
- **The judging profile.** `judge-default`, unless the evaluator names another chat profile — except that an evaluator whose
  prompt is `platform.knowledge.judge@1` **must** run on `fast-classifier`, the profile the answerer calls that
  judge on (02 §14.4, rule C14): it measures the judge as the answerer runs it. `platform.groundedness` does.
- **The knowledge judge as an evaluator.** An evaluator whose prompt is `platform.knowledge.judge@1`
  (`platform.groundedness`, or a pack's own evaluator with that prompt for its retrieval capability) exists to be
  **validated** and for nothing else: no `online` block, not a gate metric of its own. Validation calls WP-6.6's
  `judge(statements, ctx, *, purpose="guard")`, called here with the keyword `purpose="eval"` — the function the answerer calls with its default — whose
  messages come from the one `build_messages(statements)`; there is no other path to this judge. **A dataset
  line is one statement**: `shown.answer` is the statement and `shown.evidence` its quotes; the result is `pass`
  when the judge finds it supported, `fail` when not, `unknown` when the reply cannot be read (the call raised,
  or `JudgeOutcome.verdicts` is `None`). The provider model a validation records is `JudgeOutcome.provider_model`. This judge **acts without a valid row** — it removes statements whether or
  not it is validated (06 §6.8); the validation is the measurement the owner needs, and an alert stays raised
  while a capability using `quotes_and_judge` has no valid row (WP-7.4). Its gate in a suite is `faithfulness`
  (above); what tells the owner how it does in production is the reviewers' count of answers failed for
  `unsupported_statement`.
- **Validation** (`aep eval judge`). Over the `test` lines of the dataset only — `dev` lines are for writing the prompt.
  For each line the judge is shown `shown` and returns a result. `n_pass` is the number of test lines the expert
  labelled `pass`, `n_fail` likewise.
  - `tpr = (expert-pass lines the judge passed) / n_pass`; `tnr = (expert-fail lines the judge failed) / n_fail`. A
    result of `unknown`, or a call that failed, counts against the judge on either side. Raw agreement is never
    computed.
  - Both rates are printed with their intervals from `aep.common.stats.wilson` and with `n_pass` and `n_fail`.
  - **Validated** (`passed = true`) when `n_pass >= 30` **and** `n_fail >= 30` **and** `tpr >= minTpr` **and** `tnr
    >= minTnr`. With fewer than 30 of either label the outcome is *insufficient*: `passed = false`, and the
    report says "insufficient", not "failed". A rate with no lines behind it is stored null.
  - **Per environment.** The rows are in the database of the environment that ran the command: a judge validated on
    staging is not thereby validated in production, whose gateway may serve another model (06 §6.4). The command
    is run nightly on staging, in production after every release that adds or changes an evaluator and after every
    `aep models pin`, and uses the pack's labelled lines and no tenant's data.
  - **Skipping.** Without `--force`, an evaluator whose key — its version, its prompt version and the profile's
    current pinned `provider_model` — already has a passing row (usable in this environment, below) is skipped
    and the output says so; with `--force` it is run again. A judge near its minimum is therefore not validated
    one night and not the next by the run-to-run variation of a model, and `--force` is what a person gives after
    looking at the labels or the prompt.
  - The row of `evals.judge_validations` (03 §11): `validation_id` `jv_<ulid>`; evaluator id and version; prompt id
    and version; `profile`; `provider_model`; `mode`; the counts and rates; `min_tpr`, `min_tnr` from the
    manifest; `dataset_hash` — the sha256 of the test lines' canonical JSON in order of `id`; `git_sha`;
    `created_at`. Every run writes a row, passing or not. In `live` mode `provider_model` is the one the calls
    were served by, taken from the `ChatResult`s (for the knowledge judge, from `JudgeOutcome.provider_model`, WP-6.6); a run whose calls were served by more than one model is
    recorded with `passed = false`. A run is made under the system budget scope of `_platform` (WP-2.3) and its
    calls appear in `model_calls` with purpose `eval`.
  - Audit `evaluator.validated` under tenant `_platform`: outcome `success` when `passed`, else `failure`; details —
    evaluator, version, prompt version, provider model, the rates, `n_pass`, `n_fail`, `mode`.
  - Sets `aep_evaluator_validated{evaluator}`: 1 when the latest row for the evaluator's version, its prompt version and
    the profile's pinned `provider_model` is `passed`, else 0 — **for every evaluator of an enabled pack, never
    absent** (set here, by `online_evaluate` each run, and by the nightly command).
- **Mock mode and pins.** `--mode mock` runs no model. The scripted judge returns each line's `mock_result` — the
  line's `label` when absent — so the arithmetic and the plumbing are tested and nothing is said about any model.
  The row records `mode = mock` and the profile's **pinned** `provider_model`. A mock row validates an evaluator
  only where `AEP_ENV` is `dev` or `test`; `is_validated` ignores it elsewhere. **The development seed pins every
  chat profile the mock gateway serves** to the model its configuration routes it to (WP-2.2; `judge-default` →
  `mock-judge`, `fast-classifier` → `mock-fast`; `vision-document-understanding` is not served and stays
  unpinned), so a fresh stack has its judges' profiles pinned and a mock validation can succeed; an unpinned
  profile never validates anything.
- **`platform.groundedness.jsonl`** is written so that its mock validation passes and is not degenerate: among the
  `test` lines, at least one and at most three `pass` lines and at least one and at most three `fail` lines
  carry a `mock_result` that differs from the label or is `unknown` — so with 30 of each both rates are 0.90 or
  above and below 1. A unit test asserts exactly that.
- **What "validated" means.** `has_valid_row(evaluator)` is true when the newest row for the evaluator's version,
  its prompt version and the profile's current pinned `provider_model` has `passed` and is usable in this
  environment. `is_validated(evaluator, tenant_id)` (`aep.quality.agreement`) adds that agreement in production
  has not failed for that tenant since that row (below). Suite gates use `has_valid_row` alone. A change of the pinned model (`aep models pin`, WP-7.4), of the prompt or of the
  evaluator's version leaves no matching row: the judge is not validated until `aep eval judge` has passed again.
  Every evaluator on the profile is in that state at once. Cached per process for 60 seconds, like the profile.
- **What an unvalidated judge may do** (06 §6.8). It runs on live traffic and in a suite and its results are stored with
  `validated = false`. It does **not**: count as a gate (reported only); feed the Quality dashboard or the summary's
  evaluator figures; or put a request in the review queue on `fail`. `aep_evaluator_results_total` is incremented
  only for results that were validated when they ran, since it feeds the dashboard. The inline judge of
  `quotes_and_judge` is the exception stated above.
- **Correcting for the judge.** Wherever a report shows the share a validated judge passed, `p`, it shows beside it
  `aep.common.stats.corrected_rate(p, tpr, tnr)` with the `tpr` and `tnr` of the validation row in force
  (06 §6.8): the suite report for a gate on `evaluator:<id>`, the summary and the evidence report. A gate compares
  `p`, the judge's own result, with its threshold; the corrected rate is for the reader.
- **`online_evaluate`** (every ten minutes), per tenant with `quality.online_evaluation` set:
  - `off` — nothing is recorded. `code` or `judges` — for each `completed` request in the window, the deterministic
    checks the pipeline already made, taken from stored rows, are recorded with `record_evaluation` (WP-7.1):
    `structured_output_valid` (no repair call was needed), `tool_arguments_valid`, `quotes_verified`,
    `figures_traced`. No cost.
  - `judges` — at the start of each pass the agreement of each evaluator is worked out for the tenant (below) and
    used for that pass. For each evaluator of an enabled pack **with `online.sampleRate` above zero, validated or
    not** (an unvalidated one runs report-only, which is how it gathers the comparisons that show whether it
    deserves better) — and never one whose prompt is `platform.knowledge.judge@1`, which is already in line on
    every answer of a capability that asks for it — the capability's `completed` requests from the last two hours that this evaluator has not yet
    judged (the unique key `(tenant_id, request_id, evaluator_id)` makes a re-run cheap) and whose first draw
    `sample_hash(request_id)[0]` (WP-7.9) is under the sample rate. The `shown` parts come from
    `RecordAssembler.build(...)` read **as the request's own subject** — `Reviewer.for_subject(tenant,
    request.subject_id)`, so that the judge sees what that user was given and no more (a passage of a document
    the asker could not read is not shown to it) — inside the platform: the only place content goes is the
    judge's model profile. A request whose stored output the judge needs has expired is skipped and counted
    `aep_evaluator_skipped_total{reason="content_expired"}`.
  - **Budget.** Before each judge call the tenant's `eval` spend since 00:00 UTC (`sum(cost_usd)` of `model_calls`
    with purpose `eval`) is compared with `quality.online_judge_budget_usd_per_day`. At or above it the job stops for
    that tenant until midnight UTC and counts the requests it would have judged in that run in
    `aep_evaluator_skipped_total{reason="budget"}`; a `budget.exhausted` refusal from the tenant's own budget
    (WP-7.3) is handled the same way. A call in flight may take the spend slightly over the line.
  - The result is stored in `runtime.evaluator_results` (`evl_<ulid>`; evaluator id and version, prompt version,
    `provider_model` of the call, `result`, `validated` as `is_validated(evaluator, tenant)` said at that moment —
    agreement included — and `cost_usd`). No explanation text is kept. A failed model call stores `unknown`.
  - Each result is a `gen_ai.evaluation.result` event through `record_evaluation(evaluator_id, label, value, …)`.
  - A `fail` from a result stored with `validated = true` calls `RequestFlagger.flag(tenant, request, "evaluator_failed",
    capability_id=<the evaluator's target>)` (WP-7.9). A `fail` stored `validated = false` adds nothing to the queue.
- **Agreement in production** is **per tenant**, worked out by `aep.quality` at the start of each `online_evaluate` pass
  for each tenant and evaluator and used for that pass, from that tenant's pairs over the trailing eight weeks and **since the latest passing validation** of the
  evaluator. A pair is a request in the **random** stratum that has both the reviewers' first verdict and the
  judge's result; `unsure` verdicts are not pairs. For the judge's question the expert's verdict reads as *fail*
  when it is a fail with the evaluator's own `failureMode`, and as *pass* when it is a pass or a fail of
  another mode (an approximation, since a reviewer names one mode); a judge result of `unknown` counts against it
  on either side, as in validation. `tpr` and `tnr` are shares with `wilson`. When the interval of either rate
  lies wholly below the manifest's minimum (its upper end below `minTpr` or `minTnr`), `ok` is false and
  `aep_evaluator_agreement_ok{tenant, evaluator}` is set to 0 (1 otherwise; 1 with no pairs). From then on **that
  tenant's** new results from this judge are stored with `validated = false` and flag nothing — until a new passing
  validation row exists, which clears it because only results since that row count. **Suite gates are not
  affected**: `aep.evaluation` never reads a tenant's data, and a release is not gated on one tenant's reviewers.
  No new table.
- **The quality figure and the objective** (06 §8.4). `objective.daily_check(tenant_id, now, review_enabled)` is called by
  WP-7.9's job on its first run of each UTC day. For each capability with an objective it takes **the four most
  recent closed weeks** (WP-7.9: closed 7 days after the week ends, or earlier when none of its sampled items is
  open), pooled counts, and:
  - sets `aep_quality_figure{tenant, capability, bound}` for `bound` = `value`, `low`, `high`, and
    `aep_quality_objective_state{tenant, capability}` = `objective_state(figure_4w, complete_4w, objective)`:
    `0` when `figure_4w.value >= objective`; `2` when `figure_4w.high < objective`; otherwise `1`;
  - **clears both** (removes the samples) when any of the four weeks is incomplete (fewer than 0.8 of its sampled
    items reviewed), when there is no objective, no figure, or `review_enabled` is false — so neither a state nor
    the alert on it outlives what it was computed from.
  The same function fills `QualityWeek.objective_state` in the summary on each **closed** week's row, from it and
  the three weeks before, so the newest closed week's row carries the state the gauge has; `None` on an open
  week, with no objective, or with an incomplete four weeks. Nothing blocks or rolls back on the state: what follows
  at state 2 is a rule for the people who approve releases (06 §8.4), written in the runbook.
- **The summary's evaluator sections.** `QualityWeek.evaluators` — one `EvaluatorWeek` (02 §5.11) per evaluator of the
  capability's pack: `evaluator_id`; `validated` (the state when the week's last result was stored, else now); `results`
  — `{pass, fail, unknown}` counts of the week's results stored with `validated = true`; `corrected_pass_share` —
  `corrected_rate(p, tpr, tnr)` over those results with the rates of the validation row in force, `None` when not
  validated; and, over the eight weeks ending that week, `n_pass`, `n_fail`, `tpr` and `tnr` — the figures of
  `evaluator_agreement`.
- **`aep quality evidence`** (06 §8.4) needs `platform.audit.read`, as `aep plans report` does (WP-7.5), and holds no
  content. Six sections, each with the source named in 06 §8.4: what was live (pack releases, prompt versions, model
  profiles with pinned models and their dates — `control.registry_transitions`, `control.model_profiles`, audit
  `model.profile_pinned`); what each release was let through on (the gating runs, gates and intervals, the cases
  that flipped against the baseline, who approved activation — `evals.evaluation_runs`, `evals.evaluation_cases`,
  audit `registry.transition`); what the judges are worth (each evaluator's validations and its agreement in
  production); what the experts found (weekly and four-week figures with intervals, failures by mode, the objective
  and its state week by week); whether the loop ran (sampled, reviewed, with no eligible reviewer, expired; the
  number of distinct reviewers; fast verdicts; cases added to suites in the period); what went wrong and what was
  done (objectives missed, kill switches, models served other than pinned). `--json` prints the structure; the
  default is Markdown. The command only formats the model returned by one function, `build_evidence(tenant_id,
  since) -> Evidence`, which WP-11.1 also returns from `GET /v1/admin/reports/quality-evidence`.
- **The Quality dashboard** (06 §8, tenth). Panels, all over `aep_*` metrics: the four-week figure per capability
  with its interval against the objective (`aep_quality_figure` by `bound`, `aep_quality_objective_state`; the
  summary endpoint remains the figure of record); failures by mode (`aep_quality_failures_total`); open items and
  the age of the oldest (`aep_quality_reviews_open`, `aep_quality_review_oldest_open_seconds`); verdicts within
  10 seconds (`aep_quality_review_seconds`); each evaluator's results, validation state and agreement
  (`aep_evaluator_results_total`, `aep_evaluator_validated`, `aep_evaluator_agreement_ok`); ratings by reason
  (`aep_request_feedback_total`); implicit signals (`aep_implicit_signals_total`); evaluation spend against its
  budget (`aep_model_cost_usd_total` and `aep_evaluator_skipped_total`); days to retirement
  (`aep_model_profile_retires_in_days`) and calls served by another model (`aep_model_served_mismatch_total`).
  Sampled, reviewed, with no eligible reviewer, expired, and agreement between reviewers are counts the
  summary holds and no metric carries: those panels say "see the summary endpoint" rather than invent a metric.
  The dashboard is the operator's. The use case's owner reads the quality figure on the console's Quality page
  (WP-11.6), which is built on the summary endpoint and not on Grafana.
- Nothing in this work package changes an answer, a route or a release. A judge informs the queue and the figure; the
  expert's verdict stays the reference.

### Tests

`aep/tests/unit/test_judge_arithmetic.py` (a scripted judge over hand-built datasets):

| Case | Asserts |
|---|---|
| `test_tpr_and_tnr_are_computed_on_test_lines_only` | `dev` lines never enter the counts |
| `test_unknown_counts_against_the_judge_on_both_sides` | An `unknown` on a pass line is not a pass; on a fail line it is not a fail |
| `test_validated_needs_both_rates_at_or_above_the_minimums` | TPR above and TNR just below `minTnr` → not validated; both at the minimum → validated |
| `test_thirty_of_each_label_are_required` | 29 passes → `insufficient`, `passed = false`, rates still reported; 30 and 30 → decided by the rates |
| `test_a_judge_that_passes_everything_is_not_validated` | 95 passes and 5 fails: raw agreement 95 %, TNR 0 → not validated |
| `test_rate_with_no_lines_is_null` | n = 0 stores null |
| `test_intervals_are_the_wilson_intervals` | Equal to `aep.common.stats.wilson` |
| `test_prompt_file_version_is_the_first_twelve_hex_digits_of_its_sha256` | An edit of one character is a new version |
| `test_dataset_hash_is_stable_and_changes_with_a_line` | The same lines give the same hash in any order of reading; changing one character of one line changes it |
| `test_judge_dataset_line_validation` | Missing `split`, `shown.answer` or `label`; duplicate ids; a bad `mock_result` → line-numbered errors |
| `test_platform_groundedness_dataset_has_thirty_of_each_label_with_the_mock_result_rule` | At least 30 `pass` and 30 `fail` test lines; one to three of each label differ from `mock_result` or are `unknown`; the mock validation computes both rates in [0.90, 1) |
| `test_platform_groundedness_runs_on_fast_classifier` | `profile` is `fast-classifier` |
| `test_knowledge_judge_result_from_the_verdict` | A line whose statement the judge finds supported → `pass`; unsupported → `fail`; a call that raises or a reply that does not match → `unknown` |
| `test_knowledge_judge_validation_calls_the_answerers_function_with_identical_messages` | For one line, the messages sent by the validation run (`judge(..., purpose="eval")`) equal those the answerer builds for the same statement (`build_messages`, purpose `guard`); only the purpose differs; the profile is `fast-classifier` |
| `test_dataset_line_is_one_statement_with_its_quotes` | `shown.answer` is passed as the statement and `shown.evidence` as its quotes |
| `test_evaluator_with_the_knowledge_judge_prompt_is_never_called_through_judge_one` | `judge_one` refuses it; there is no other route to that prompt in `aep.evaluation` |
| `test_pack_prompt_header_is_sent_intact` | The system message of a pack judge's call starts with `<!-- prompt: <evaluator id>@<version> -->` |

`aep/tests/unit/test_objective_state.py`:

| Case | Asserts |
|---|---|
| `test_state_0_when_the_figure_is_at_or_above_the_objective` | Exactly equal included |
| `test_state_1_when_below_but_the_interval_reaches_it` | 0.85 observed against 0.90 with an interval whose upper end is 0.93 → 1 |
| `test_state_2_when_the_upper_end_is_below` | An interval whose upper end is 0.88 against 0.90 → 2 |
| `test_none_without_an_objective_a_figure_or_four_complete_weeks` | Each of the three missing → `None` |
| `test_boundary_cases` | 36 of 40 against 0.90; 12 of 120 against 0.50 |

`aep/tests/integration/test_judge_validation.py`:

| Case | Asserts |
|---|---|
| `test_eval_judge_mock_writes_a_row_and_audits` | Row with the counts, `mode = mock`, the profile's pinned `provider_model`, `dataset_hash`, `git_sha`; audit `evaluator.validated` under `_platform` with rates and counts and no text; `aep_evaluator_validated` 1 |
| `test_fresh_stack_seed_pins_every_profile_so_mock_validation_succeeds` | After `aep dev seed` every profile has `provider_model`; `aep eval judge --evaluator platform.groundedness --mode mock` passes |
| `test_failed_validation_is_stored_and_audited_as_failure` | `mock_result`s that make TNR 0.5 → `passed = false`; audit outcome `failure`; gauge 0 |
| `test_live_mode_calls_the_judge_profile_with_purpose_eval` | A fake live gateway: one call per test line, the evaluator's profile, purpose `eval`, recorded in `model_calls`; two serving models → `passed = false` |
| `test_judge_default_is_the_profile_unless_the_prompt_is_the_knowledge_judge` | A pack evaluator uses `judge-default`; one with `platform.knowledge.judge@1` uses `fast-classifier` |
| `test_mock_row_does_not_validate_outside_dev_and_test` | `AEP_ENV=prod` (settings override) → `has_valid_row` false for a mock row |
| `test_unpinned_profile_never_validates` | A profile with no `provider_model` → no passing row can match |
| `test_repin_leaves_no_matching_row` | After `aep models pin` to another provider model: `has_valid_row` false for every evaluator on the profile until a new passing row |
| `test_new_prompt_version_or_evaluator_version_is_unvalidated` | A changed prompt file (new 12-digit version) or a bumped evaluator version has no matching row until `aep eval judge` passes |
| `test_a_valid_row_is_skipped_unless_force` | A second run prints "skipped" and writes no row; `--force` writes one |
| `test_rows_are_per_environment` | A passing row written by another database's run is not visible; the evaluator is unvalidated here until it is run here |
| `test_all_validates_every_evaluator_of_every_active_pack_and_the_platform_one` | `--all` writes one row per evaluator with no valid row, platform evaluator included, and skips the rest |
| `test_validated_gauge_is_set_for_every_evaluator_of_an_enabled_pack` | 0 for one with no row, 1 for one with a row; never absent |
| `test_judge_cost_is_visible_as_eval_in_the_cost_report` | `aep cost report` shows the `eval` line (WP-7.3) |

`aep/tests/integration/test_online_evaluate.py`:

| Case | Asserts |
|---|---|
| `test_off_records_nothing_and_code_records_deterministic_checks` | `gen_ai.evaluation.result` events for the four checks at `code`, none at `off`; no model call at `code` |
| `test_judges_run_on_the_sample_by_hash` | `sampleRate 0.1`: exactly the requests whose first draw is under 0.1 get a result; a re-run adds none |
| `test_requests_older_than_two_hours_are_not_judged` | A request completed 3 hours ago is left alone |
| `test_unvalidated_evaluator_runs_report_only` | Results stored with `validated = false`; no flag; no `aep_evaluator_results_total` sample |
| `test_result_is_stored_without_explanation_text` | Columns as 03 §11; `validated` as `is_validated` said |
| `test_budget_stops_the_tenant_until_midnight_and_counts_skips` | Spend at the budget → no call; `aep_evaluator_skipped_total{reason="budget"}` rises by the number it would have judged; the next UTC day it runs |
| `test_expired_output_is_skipped_and_counted` | `reason="content_expired"` when the stored output the judge needs is gone |
| `test_knowledge_judge_evaluators_are_not_run_online` | An evaluator with prompt `platform.knowledge.judge@1` is never picked, whatever the tenant's setting |
| `test_the_judge_reads_the_record_as_the_requests_own_subject` | A restricted passage the asker could not read is not in what the judge is shown (inspected on the recorded call); a passage the asker may read is |
| `test_agreement_is_worked_out_at_the_start_of_the_pass_and_used_for_it` | Agreement turns bad while a pass is running: the pass's remaining results use the state it began with; the next pass uses the new one |
| `test_judge_calls_are_counted_to_the_tenant_as_eval` | `model_calls.purpose = 'eval'`, the tenant's `cost_usd`; `usage_daily` shows it |
| `test_validated_fail_flags_the_request_under_the_evaluators_target` | An item with reason `evaluator_failed` under the target capability: `random` if drawn, else `flagged` |
| `test_judge_failure_becomes_unknown` | The gateway raises → `unknown`, no flag |
| `test_results_are_events_and_counted_only_when_validated` | `aep_evaluator_results_total` rises for validated results only |
| `test_tenant_without_judges_setting_runs_no_judge` | At `code` or `off` no `eval` model call is made |
| `test_online_evaluate_may_open_an_ops_session` | In `ALLOWED_OPS_JOBS`, interval ten minutes |

`aep/tests/integration/test_evaluator_agreement.py`:

| Case | Asserts |
|---|---|
| `test_pairs_use_the_random_stratum_only` | A flagged-stratum request with both a verdict and a result is not a pair |
| `test_fail_for_another_mode_counts_as_expert_pass` | A reviewer's `fail` with another mode is a *pass* pair for this judge's failure mode |
| `test_unsure_is_not_a_pair` | A request whose first verdict is `unsure` adds nothing to either count |
| `test_unknown_result_counts_against_the_judge` | An `unknown` on an expert-pass request is not a pass; on an expert-fail request not a fail |
| `test_agreement_ok_zero_when_the_interval_lies_wholly_below_a_minimum` | A hand-built history: the upper end under `minTpr` → 0; just over it → 1 |
| `test_no_pairs_is_ok` | With no pairs `ok` is true and the gauge is 1 |
| `test_is_validated_needs_a_valid_row_and_agreement_not_failed` | A valid row with failed agreement → false for that tenant, true for another; no row → false; cached for 60 seconds |
| `test_only_results_since_the_latest_passing_validation_count` | A new passing row (`--force`) clears a failed agreement |
| `test_agreement_is_per_tenant` | `aep_evaluator_agreement_ok{tenant="acme"}` 0 and `{tenant="globex"}` 1 from different pairs; only `acme`'s new results are stored `validated = false` and flag nothing |
| `test_suite_gates_do_not_read_tenant_data` | A failed agreement for a tenant leaves a suite gate on the same evaluator counted (`aep.evaluation` imports no tenant table) |

`aep/tests/integration/test_quality_objective.py`:

| Case | Asserts |
|---|---|
| `test_daily_check_sets_figure_and_state_from_the_four_most_recent_closed_weeks` | `aep_quality_figure{bound=value\|low\|high}` and `aep_quality_objective_state` per tenant and capability; an open week is not among the four |
| `test_incomplete_week_clears_both_gauges` | One of the four with 70 % reviewed → no samples |
| `test_review_turned_off_clears_both_gauges` | The hook called with `review_enabled = False` removes them |
| `test_no_objective_no_state` | A capability with no objective gets no sample of either gauge |
| `test_summary_state_is_filled_on_closed_weeks_only` | The newest closed week's row equals the gauge; an open week's is `None` |
| `test_registered_with_the_daily_hook` | The function is in the hook registry after the worker's start-up |
| `test_nothing_is_blocked_by_state_2` | A release transition for the capability still succeeds |

`aep/tests/integration/test_quality_summary.py` — add: `test_evaluator_sections_follow_EvaluatorWeek` (the fields and
their values over a hand-built history, `corrected_pass_share` `None` when not validated);
`test_evaluator_agreement_in_the_summary_matches_the_gauge`.

`aep/tests/integration/test_suite_gate_on_evaluator.py`:

| Case | Asserts |
|---|---|
| `test_gate_on_an_evaluator_with_a_valid_row_counts` | In a `grounding` suite, with a pack-prompt evaluator that has a valid row: `counted = true`, and a failing gate fails the run |
| `test_gate_on_an_unvalidated_evaluator_is_reported_and_does_not_count` | The run's `passed` is the same with the gate failing or passing |
| `test_gate_on_evaluator_is_null_and_skipped_in_mock_mode` | The metric is `null` and the gate is skipped, not passed |
| `test_gate_on_an_evaluator_with_the_knowledge_judge_prompt_is_refused` | `evaluator:platform.groundedness` in a `grounding` suite is refused at load |
| `test_faithfulness_gate_counts_while_the_knowledge_judge_has_a_valid_row` | `platform.groundedness` (or the pack's own evaluator for the capability) with a valid row: a `faithfulness` below the threshold fails the run |
| `test_faithfulness_gate_does_not_count_without_a_valid_row` | Without a valid row the figure is reported, `counted = false`, and the run's `passed` is unaffected |
| `test_gate_on_evaluator_in_another_suite_type_is_refused` | An `intent` suite naming `evaluator:<id>` is refused at load |
| `test_the_judge_is_shown_the_question_the_answer_and_the_cited_passages` | `grounding`: `evidence` is the cited passages; `e2e`: the record's evidence |
| `test_report_shows_p_and_the_corrected_rate` | TPR 0.96, TNR 0.83, `p` 0.93 → about 0.96 |

`aep/tests/integration/test_quality_evidence.py`: `test_six_sections_from_a_hand_made_history`;
`test_evidence_holds_no_content_and_no_subject` (sentinel); `test_json_and_markdown_forms`; `test_needs_audit_read`.

`aep/tests/integration/test_event_emission.py`: `test_verdict_emits_an_evaluation_event_named_review` (`pass` → 1.0,
`fail` → 0.0, `unsure` → label `unknown`, no value); `test_judge_result_emits_an_event_named_for_the_evaluator`.

`aep/tests/integration/test_retention.py` — add: `test_evaluator_results_are_deleted_after_400_days` (a row at 401 days
is deleted, one at 399 is kept; per tenant).

`aep/tests/security/test_unvalidated_judge.py` (S85). Setup: the seed has pinned every profile; two evaluators
`judge_a` and `judge_b` of an enabled pack, both on `judge-default`, with `online.sampleRate` 1 and a labelled
dataset each, no validation row yet; tenant `acme` at `quality.online_evaluation: judges`.

| Case | Asserts |
|---|---|
| `test_s85_unvalidated_judge_fail_adds_nothing_to_the_queue` | On live traffic each `fail` is stored with `validated = false`; no `answer_reviews` row with reason `evaluator_failed`; `aep_evaluator_results_total` unchanged |
| `test_s85_unvalidated_judge_gate_is_reported_and_does_not_count` | A suite gate on `evaluator:<id>`: `counted = false`, listed in the report; the run's `passed` is the same whether it would fail or pass |
| `test_s85_validated_judge_flags_and_gates` | After `aep eval judge --mode mock` passes for both: a `fail` creates an item with `evaluator_failed`, results are `validated = true`, the gate counts |
| `test_s85_repin_unvalidates_every_judge_on_the_profile` | `aep models pin --profile judge-default --provider-model <other>`: both evaluators are unvalidated — the second as well as the first — their `fail` adds nothing, new results are `validated = false`, `aep_evaluator_validated` is 0 for both |
| `test_s85_validating_again_restores_each_independently` | `aep eval judge --evaluator judge_a --mode mock` passes: only `judge_a` is validated; `judge_b` is not until its own run |

### Acceptance

```bash
cd aep && uv run alembic upgrade head
uv run pytest -m "unit or integration or security" tests/unit/test_judge_arithmetic.py tests/unit/test_objective_state.py \
  tests/unit/test_dashboards.py tests/integration/test_judge_validation.py tests/integration/test_online_evaluate.py \
  tests/integration/test_evaluator_agreement.py tests/integration/test_quality_objective.py \
  tests/integration/test_quality_summary.py tests/integration/test_suite_gate_on_evaluator.py \
  tests/integration/test_quality_evidence.py tests/integration/test_event_emission.py tests/integration/test_retention.py \
  tests/security/test_unvalidated_judge.py tests/unit/test_runbooks.py
make aep-up && make aep-dashboards              # ten dashboards, Quality among them
AEP_ENV=dev uv run aep eval judge --evaluator platform.groundedness --mode mock     # "validated", with TPR, TNR and their intervals
AEP_ENV=dev uv run aep eval judge --all --mode mock                                  # evaluators with a valid row are skipped
AEP_ENV=dev uv run aep jobs run online_evaluate             # "online_evaluate: ok"
AEP_ENV=dev uv run aep quality evidence --tenant acme --since 90d | head -40
make aep-eval-judges                            # live; needs real model credentials (the nightly stage)
```

### Out of scope

Judging inline to block an answer (the one inline judge, `quotes_and_judge`, is WP-6.6's); automatic tuning of a
judge's prompt from labels; a judge that weighs several failures; an objective carried by a judge's corrected rate
instead of the expert's sample (06 §8.4 leaves it for later); alert routing (WP-7.4 wrote the rules); splitting
traffic between two versions of a profile; a page for the use case's owner (the console's Quality page, WP-11.6).

### Pitfalls

- Raw agreement flatters a judge when failures are rare. A judge that passes everything is right 95 % of the time
  when 5 % of answers are wrong, and has a TNR of zero. Report and gate on the two rates.
- The validation row is keyed by the provider model that served the calls. A key that held the profile name
  instead would keep a judge "validated" through a model change and would hide exactly the change it exists to
  notice.
- A validation is a row of one environment's database. A judge validated on staging is not validated in production.
- A judge tuned on the lines it is scored on reports its own memory: validate on `test` lines only.
- `aep_evaluator_results_total` feeds the dashboard. Counting an unvalidated judge's results there puts an
  unmeasured number in front of the people deciding things.
- Agreement in production must not use the flagged stratum — the judge chose some of those requests — or it measures
  the judge against its own selection. It is per tenant: one tenant's reviewers must not un-validate a release
  gate for another.
- The state is a ticket for a person. Wiring it to a block or a rollback would act on a figure that moves weekly on
  about a hundred answers.
