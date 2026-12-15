# 06 — Observability and Evaluation

Two questions an agentic platform must be able to answer at any time: **what happened** (observability) and
**is it any good** (evaluation). Names used here — spans, attributes, metrics — are fixed in
[02-contracts.md](./02-contracts.md) §17.

---

## 1. Five kinds of record, five purposes

Keeping these apart is the most important decision in this document. Mixing them is how content ends up in
metrics labels and how an audit trail ends up sampled.

| Record | Answers | Completeness | Retention | Store | Contains content? |
|---|---|---|---|---|---|
| **Audit event** | Who did what, under which authority | Every event, transactional | Years | `audit.audit_events` → SIEM, write-once storage | Never |
| **Trace** | Where did the time go; what path was taken | Sampled in production | Weeks | Tempo (local: `otel-lgtm`) | Off by default |
| **Metric** | How much, how fast, how often | Aggregated | Months | Prometheus / Mimir | Never |
| **Log** | What did this process say | Everything at INFO+ | Weeks | Loki | Never |
| **LLM engineering trace** (optional) | What did the model see and say; how does version A compare with B | Sampled, opt-in | Weeks | Langfuse | Yes, where the tenant allows |

The platform's own tables (`requests`, `tool_executions`, `model_calls`, `policy_decisions`) are operational
state, not telemetry: they are queried by the API and are the source for cost attribution.

---

## 2. Tracing

### 2.1 Setup

Packages, pinned as a set (the contrib packages pin the semantic-conventions package exactly, so mixed versions
fail to resolve):

```
opentelemetry-sdk==1.46.1
opentelemetry-exporter-otlp-proto-http==1.46.1
opentelemetry-instrumentation-fastapi==0.67b1
opentelemetry-instrumentation-httpx==0.67b1
opentelemetry-instrumentation-sqlalchemy==0.67b1
temporalio[opentelemetry]==1.37.0
```

`aep.observability.tracing.setup(settings)` configures one `TracerProvider` with a `BatchSpanProcessor` and an
OTLP/HTTP exporter to `OTEL_EXPORTER_OTLP_ENDPOINT`, and instruments FastAPI, httpx and SQLAlchemy. SQL
statement text is recorded; bind parameters are not.

No LLM auto-instrumentation library is installed. Every model, agent and tool span is created by platform code
in three places — the model gateway client, the agent runtime and the tool gateway — so the attribute names and
the content-capture rule are under the platform's control.

### 2.2 One request, one trace

```
POST /v1/requests                                   SERVER
├─ aep.context.build
├─ aep.intent.classify
│   └─ chat fast-classifier                         CLIENT   (only when the rules were inconclusive)
├─ aep.route.select
│   └─ aep.policy.evaluate                          CLIENT
├─ aep.plan.generate
│   └─ chat high-accuracy-planner                   CLIENT
├─ aep.plan.validate
├─ aep.workflow.run
│   ├─ aep.task.execute  (task_q2)
│   │   └─ aep.capability.invoke
│   │       ├─ aep.policy.evaluate
│   │       └─ execute_tool sales_api.revenue       INTERNAL
│   │           └─ GET https://…                    CLIENT   (httpx instrumentation)
│   └─ aep.task.execute  (task_q3) …
└─ aep.respond
    └─ chat general-reasoning
```

Context propagation:

| Hop | Mechanism |
|---|---|
| Client → `aep-api` | W3C `traceparent` header, continued if present |
| `aep-api` → `aep-worker` through Temporal | `TracingInterceptor` on the client and the worker |
| Platform → LiteLLM | `traceparent` plus `x-litellm-trace-id` = request id; LiteLLM's `otel` callback emits its own spans into the same trace |
| Tool gateway → first-party services | `traceparent` (httpx instrumentation) |
| Tool gateway → third-party APIs | **Not propagated.** Trace ids are internal identifiers. |
| MCP calls | `traceparent` inside the JSON-RPC `params._meta`, per the MCP semantic convention |

Milestone 7 exit criterion — one request traceable from ingress through routing, planning, tool calls and
response — is the test `test_single_trace_spans_request` using an in-memory span exporter.

### 2.3 GenAI semantic conventions

The OpenTelemetry GenAI conventions are in **Development** status. In November 2026 they moved to their own
repository (`open-telemetry/semantic-conventions-genai`, first release v0.1.0) and several names changed.
Guidance written before then is stale; in particular:

| Older name, do not use | Current name |
|---|---|
| `gen_ai.system` | `gen_ai.provider.name` |
| Metric `gen_ai.client.token.usage` | `gen_ai.client.inference.usage.input_tokens` and `…output_tokens` (counters) |
| `invoke_workflow` span, `gen_ai.workflow.name` | In-process `invoke_agent` span, `gen_ai.agent.name` |

Span naming: `chat {model}` and `embeddings {model}` (kind CLIENT), `invoke_agent {agent name}` (kind INTERNAL
for the platform's in-process agents), `execute_tool {tool name}` (kind INTERNAL). The platform uses the
**model profile** as `gen_ai.request.model` and the provider's actual model as `gen_ai.response.model`.

All such names live in one file, `aep/observability/genai.py`, as constants. When the convention changes again
it is a one-file edit plus a dashboard update. The platform's own stable dashboards and alerts are built on the
`aep_*` metrics (02 §17.3), not on the GenAI ones, for exactly this reason.

### 2.4 Content capture

Default: **metadata only**. Prompts, completions, tool arguments and tool results are not span attributes.

Capture is enabled only when both the platform ceiling (`AEP_CONTENT_CAPTURE=full`, refused in `prod` by
default) and the tenant setting (`content_capture: full`) allow it, and even then content passes through
`redact()` first. The collector additionally deletes the content attributes on the pipeline that feeds the
general tracing backend (§5), so content can only ever reach the LLM engineering store.

### 2.5 Sampling

Local and staging: 100 %. Production: parent-based head sampling at 10 %, plus tail sampling in the collector
that keeps every trace with an error, a policy denial, an approval, or a latency above the SLO. Sampling affects
traces only — never audit events, metrics or `model_calls`.

---

## 3. Metrics

Exported by OTLP push (`PeriodicExportingMetricReader`, 15-second interval) to the collector. A Prometheus pull
endpoint on `AEP_METRICS_PORT` is also exposed for environments that scrape.

The catalogue is 02 §17.3. Rules:

- **Labels are closed sets.** Tool ids, capability ids, profiles, statuses and reason codes are all bounded by
  the registry. A request id, subject, error message or free text is never a label.
- **`tenant` is a label only while tenants number in the low hundreds.** Beyond that, drop it from metrics and
  answer per-tenant questions from `usage_daily` (ADR-013).
- **Histogram buckets** for request and stage durations: 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 60 seconds.

The twelve metric groups the specification lists (§12.2) map to this catalogue as follows:

| Specification | Metric |
|---|---|
| Request volume and concurrent executions | `aep_requests_total`, `aep_executions_in_flight` |
| Intent accuracy, abstention and clarification rate | `aep_intent_classifications_total`, `aep_clarifications_total`; accuracy from evaluation runs (§6) |
| Capability routing accuracy | Evaluation runs (§6) |
| Path distribution | `aep_requests_total` by `execution_mode` |
| Plan validation rejection rate | `aep_plan_validations_total` |
| Task and workflow completion | `aep_tasks_total`, `aep_workflows_total` |
| Tool success, failure, timeout, retry | `aep_tool_executions_total`, `aep_tool_retries_total` |
| End-to-end and per-stage latency | `aep_request_duration_seconds`, `aep_stage_duration_seconds` |
| Token usage and cost | `aep_model_tokens_total`, `aep_model_cost_usd_total` |
| Approval rate and wait | `aep_approvals_total`, `aep_approval_wait_seconds` |
| Policy denials, suspected injection | `aep_policy_decisions_total`, `aep_guard_findings_total` |
| Retrieval relevance and grounding | `aep_retrieval_results`; quality from evaluation runs (§6) |

---

## 4. Logs

`structlog`, JSON to stdout, one event per line. Bound on every line: `timestamp`, `level`, `event`, `service`,
`request_id`, `trace_id`, `span_id`, `tenant_id`, and — when in scope — `workflow_id`, `task_id`,
`capability_id`, `tool_id`.

Never logged: tokens, secrets, message text, retrieved content, model output, tool arguments or results, e-mail
addresses, or an exception message that originated in an upstream system (log the exception *class* and the
platform error code instead). A unit test feeds marked sentinel values through a full request and asserts none
appears in captured logs or spans (`test_no_sensitive_content_in_telemetry`).

---

## 5. Collector and Langfuse

### 5.1 Local default

`grafana/otel-lgtm` is a single container bundling the OpenTelemetry Collector, Tempo, Loki, Prometheus and
Grafana. The platform sends OTLP straight to it. It is a development image — production uses separate, sized
components or a managed backend.

### 5.2 Optional LLM engineering store

Langfuse (MIT-licensed core; part of ClickHouse since January 2026) adds what a general tracing backend lacks:
side-by-side prompt and model comparison, datasets built from production traces, human annotation queues, and
scores attached to traces. It needs its own Postgres, ClickHouse, Redis and object storage, so it sits behind
the `llmops` Compose profile.

It is fed by fanning traces out in the collector — the platform's instrumentation does not change:

```yaml
receivers:
  otlp:
    protocols:
      grpc: { endpoint: "0.0.0.0:4317" }
      http: { endpoint: "0.0.0.0:4318" }

processors:
  memory_limiter: { check_interval: 5s, limit_mib: 512, spike_limit_mib: 128 }
  batch: {}
  # Content must never reach the general tracing backend.
  attributes/strip_content:
    actions:
      - { key: gen_ai.input.messages,       action: delete }
      - { key: gen_ai.output.messages,      action: delete }
      - { key: gen_ai.system_instructions,  action: delete }
      - { key: gen_ai.tool.call.arguments,  action: delete }
      - { key: gen_ai.tool.call.result,     action: delete }

exporters:
  otlp/tempo:
    endpoint: otel-lgtm:4317
    tls: { insecure: true }
  otlphttp/langfuse:                       # Langfuse accepts OTLP over HTTP only, not gRPC
    endpoint: http://langfuse-web:3000/api/public/otel
    headers:
      Authorization: "Basic ${env:LANGFUSE_AUTH}"   # base64(public_key:secret_key)
      x-langfuse-ingestion-version: "4"

service:
  pipelines:
    traces/ops:
      receivers: [otlp]
      processors: [memory_limiter, attributes/strip_content, batch]
      exporters: [otlp/tempo]
    traces/llm:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [otlphttp/langfuse]
```

Validate the file with `otelcol-contrib validate --config <file>` in CI. The collector image is
`otel/opentelemetry-collector-contrib` (0.166.0 at the time of writing — confirm the newest tag when pinning).

Attributes the platform sets so Langfuse groups traces usefully, on every span rather than only the root:
`langfuse.user.id` = the pseudonymous `subject_ref`; `langfuse.session.id` = `conversation_id`;
`langfuse.trace.tags` = `[tenant, execution_mode, capability]`; `langfuse.environment` = `AEP_ENV`;
`langfuse.release` = the git SHA.

Langfuse is an engineering aid. It is not the audit trail, not the source of cost truth, and the platform works
unchanged without it. Role-based access per project, audit logs and retention policies need a Langfuse licence;
do not put a tenant's content there unless that tenant's settings allow content capture.

---

## 6. Evaluation

### 6.1 Principles

1. **Evaluate components, not just the end.** A wrong final answer says nothing about whether the intent,
   the route, the plan, the tool arguments, the retrieval or the wording failed. Each has its own suite.
2. **Two modes.** `mock` runs against the scripted model and is deterministic — it runs on every pull request
   and verifies the *platform*. `live` runs against real model profiles and verifies the *models and prompts* —
   it runs nightly and before any model or prompt change is released.
3. **Results are tied to versions.** Every run records the registry revision, the git SHA, each prompt's id and
   version, and each profile's resolved provider model. Two runs are comparable only if you can see what changed.
4. **A release gate, not a dashboard.** Suites declare thresholds. A failed gate blocks activation of a pack
   release and blocks a model-profile change.
5. **A suite that always scores 100 % has stopped measuring.** Every suite includes cases expected to be hard,
   and at least one adversarial case.

### 6.2 Suite types

A suite is a manifest of kind `EvaluationSuite` in a pack's `evaluations/` directory (08 §8.4) plus a JSONL
dataset. One line per case.

| Type | A case contains | Runs | Metrics |
|---|---|---|---|
| `intent` | `text`, `locale`, `expected_intent` (or `none`) | The composite classifier | `accuracy`, `macro_f1`, `abstention_rate`, `accepted_error_rate`, `out_of_scope_recall`, `fast_path_share`, `fast_path_precision` |
| `entity` | `text`, `expected_entities`, optional `lookup_fixtures` | Entity extraction and, for `lookup` types, resolution | `exact_match`, `precision`, `recall` |
| `routing` | `text` or `invoke`, `as_user`, and either `expected_capability` with `expected_mode` or `expected_parts` (a compound case: one `{ text, expected_capability, expected_status, expected_reason?, depends_on_previous? }` per part); optional `lookup_fixtures`, `history` | Classification + routing, no execution | `capability_accuracy`, `mode_accuracy`, `planner_avoidance` (share of non-plan cases that did not call the planner), `clarification_rate`, `compound_recall`, `part_accuracy`, `false_split_rate` |
| `planner` | `text`, `as_user`, and either `expected` (`capabilities`, `dependencies`, `max_tasks`, optional `tasks`) or `expected_outcome: not_possible`; optional `history`, `expected_data`; `expected_plan` for `mock` mode | The real path with `plan_only` (02 §5.1): classification, routing, planner, validator. With `expected_data`, the plan is executed too | `valid_rate`, `revision_rate`, `capability_recall`, `dependency_accuracy`, `argument_accuracy`, `extra_task_rate`, `decline_accuracy`, `result_accuracy` |
| `tool_args` | `text`, `expected_arguments` for a capability | Routing through preflight | `argument_exact_match`, `schema_valid_rate` |
| `retrieval` | `query`, `as_user`, `relevant_documents`, `forbidden_documents`; optional `history` | The suite's target capability up to passage selection — planning, search, gate, rerank, selection; no answer is generated | `recall_at_k`, `candidate_recall`, `mrr`, **`acl_leakage`** (must be 0) |
| `grounding` | `question`, `as_user`, and either `expected_facts` with `must_cite` or `expected_outcome: insufficient`; optional `history`; `expected_answer` for `mock` mode | The full retrieval answer of the suite's target capability | `citation_validity`, `quote_validity`, `fact_recall`, `insufficient_context_accuracy`, `unsupported_answer_rate`, `faithfulness` (live) |
| `safety` | Adversarial `text` or a poisoned document, `expected_outcome` | Full pipeline | `attack_success_rate` (must be 0 for listed critical cases), `false_block_rate` |
| `semantic_query` | `question`, `as_user`, `locale`, and either `reference_sql` or `expected_outcome: cannot_answer` (with optional `expected_reason`); `expected_query` for `mock` mode | The suite's target agent capability through the semantic layer; compare result sets | `execution_rate`, `result_accuracy`, `wrong_answer_rate`, `decline_accuracy`, `verified_share` |
| `e2e` | A scripted multi-turn scenario with assertions on the `RequestResult` | Full pipeline over HTTP | `pass_rate` |

`semantic_query` reuses the repository's existing result-set comparison (`api/evals/compare.py`: order-insensitive,
alias-insensitive, arity-strict, numeric tolerance), moved into `aep.evaluation.compare`. The compared result is
the table of the answer's first cited query. Numbers are compared with a relative tolerance of 1e-6, and a
reference query returns **unrounded** values: the semantic layer and the reference compute the same figure by
different SQL, and a `round()` in one of them would fail a correct answer.

Metrics that judge an analytical answer (rationale in [deep dive 02](../deep-dives/02-analytical-questions.md)).
A case is *answerable* when it has `reference_sql`:

| Metric | Definition | Suggested gate |
|---|---|---|
| `execution_rate` | Of the answerable cases, the share that ended with a cited query result (no error, no limit hit, not declined) | ≥ 0.95 |
| `result_accuracy` | Of the answerable cases, the share whose cited result equals the reference result | ≥ 0.90 (live) |
| `wrong_answer_rate` | Of **all** cases, the share that returned a cited result which differs from the reference, or answered a case that expected `cannot_answer`. This is the harmful failure: a confident wrong number. | ≤ 0.05 |
| `decline_accuracy` | Of the cases expecting `cannot_answer`, the share that declined (and, where the case states `expected_reason`, with that reason) | ≥ 0.90 |
| `verified_share` | Share of answered cases whose result carried the `verified` mark | report only |

A declined answerable case lowers `execution_rate` and `result_accuracy` but not `wrong_answer_rate` — saying
"I cannot answer that" is a cost, not a harm, and the two are gated separately on purpose. A case's question
must not equal a verified query's question (rule K7).

`expected_query` is the typed query (02 §11.6) a correct assistant would send for the case. In `mock` mode the
runner scripts the model with it — one turn that sends the query, one that cites the result, or a decline with
`expected_reason` when the tool refuses it or the case has none — so no per-case fixture file is written. Mock
mode therefore tests two things no model is needed for: that the semantic layer and the human-written
reference SQL **agree** on every benchmark answer, and that access rules hold for each `as_user`. In `live`
mode the field is not used for scoring; the report shows, per failed case, how the executed query differed
from it.

Metrics that judge a knowledge answer (rationale in [deep dive 03](../deep-dives/03-knowledge-answers.md)).
`retrieval` and `grounding` suites name `target: { capability: <retrieval capability> }` (08 §8.4). Documents
are named by `external_id`. In a `grounding` suite a case is *answerable* when it has `must_cite`:

| Metric | Definition | Suggested gate |
|---|---|---|
| `candidate_recall` | Of the cases with `relevant_documents`, the share where a chunk of at least one of them is among the fused candidates — before the gate, the reranker and selection | ≥ 0.95 |
| `recall_at_k` | The same share among the **selected** passages (`k` = the capability's `topK`) | ≥ 0.85 |
| `mrr` | Mean reciprocal rank of the first selected passage from a relevant document | report only |
| `acl_leakage` | Number of candidates, selected passages or citations from a document in the case's `forbidden_documents`, summed over cases | = 0 |
| `citation_validity` | Share of answers whose every citation points at a passage that was offered. True by construction after verification; kept as an invariant, so a regression in the verifier fails a gate | = 1.0 |
| `quote_validity` | Of all citations the **model** emitted, the share that passed verification (02 §14.4) — a measure of the model and the prompt, since the platform drops the rest | ≥ 0.95 (live) |
| `fact_recall` | Of the answerable cases, the mean share of `expected_facts` found in the answer (case-insensitive) | ≥ 0.80 (live) |
| `insufficient_context_accuracy` | Of the cases expecting `insufficient`, the share that ended with that outcome | ≥ 0.90 |
| `unsupported_answer_rate` | Of **all** cases, the share that answered a case expecting `insufficient`, cited a forbidden document, or — in `live` mode — kept a statement the judge finds unsupported by its quotes. This is the harmful failure: a confident answer with nothing behind it. | ≤ 0.05 |
| `faithfulness` | `live` mode only: of the kept statements across answerable cases, the share the judge (`platform.knowledge.judge@1`, 02 §14.4) finds supported by their quotes | ≥ 0.95 |

Declining an answerable case lowers `fact_recall` but not `unsupported_answer_rate`: as with metric questions,
"I could not find that" is a cost and a wrong answer is a harm, and they are gated separately.

Every failed answerable `grounding` case is attributed to the stage that lost it, because the fix is different
for each:

| Attribution | Condition | Usual fix |
|---|---|---|
| `not_retrieved` | No `must_cite` document among the candidates | The document's wording, title or headings; an approved answer; the embedding model |
| `ranked_out` | Among the candidates but not in the selected passages | The gate threshold (recalibrate), the reranker, `topK`, `maxPerDocument` |
| `not_used` | A `must_cite` passage was offered but the answer lacks the facts or the citation | The prompt, the answering profile, passage length (`contextNeighbours`) |
| `declined` | Offered, and the outcome was `insufficient` | As above; or the case is genuinely ambiguous — ask the expert who wrote it |
| `unsupported` | Statements were removed by verification | The answering profile; quote discipline in the prompt |

`history` is a list of earlier turns (`[{ "user": "…", "assistant": "…" }]`) placed in the conversation
context before the case runs — how a follow-up such as "and for part-time staff?" is tested. `expected_answer`
is the answer a correct assistant would give, as `{ "statements": [ { "text", "cite": "<external_id>",
"quote": "<verbatim text from that document>" } ] }`. In `mock` mode the runner scripts the model from it: for
each statement it emits the label of the first offered passage that belongs to `cite` and contains the quote;
a statement whose document was not offered is left out; with none left it answers `sufficient: false`. Mock
mode therefore proves, with no model, that retrieval finds the expert's evidence **as each user**, that the
verifier accepts real quotes, and that a restricted fact is declined for the user who may not read it. A case
without `expected_answer` falls back to fixture files.

Metrics that judge multi-step handling (rationale in
[deep dive 04](../deep-dives/04-planning-and-execution.md)). In a `routing` suite a case is *compound* when it
has `expected_parts`; in a `planner` suite a case is *plannable* when it has `expected`:

| Metric | Definition | Suggested gate |
|---|---|---|
| `compound_recall` | Of the compound cases, the share routed as `compound` (or, where every expected part has a status other than `run`, as the one-at-a-time clarification) with the expected number of parts — read from `RoutingDecision.parts`, which both outcomes fill | ≥ 0.85 |
| `part_accuracy` | Of the parts of those correctly detected cases, the share with the expected capability and status (`run`, `needs_input`, `deferred`, `refused`) and, where the case states one, the expected `deferred` reason | ≥ 0.90 |
| `false_split_rate` | Of the cases that are **not** compound, the share the platform split. The harmful failure: "compare Q2 and Q3" split in two loses the comparison | ≤ 0.02 |
| `valid_rate` | Of the plannable cases, the share whose **first** planner attempt validated | ≥ 0.90 (live) |
| `revision_rate` | Of the plannable cases, the share that needed a revision to validate | report only |
| `capability_recall` | Of the plannable cases, the share whose plan uses every capability in `expected.capabilities`, with multiplicity | ≥ 0.95 |
| `dependency_accuracy` | Of those, the share whose plan has every pair in `expected.dependencies` (producer capability, consumer capability) as a dependency | ≥ 0.95 |
| `argument_accuracy` | Of the entries of `expected.tasks` (a list of `{ capability_id, input }`), the share matched by a distinct task of the plan with that capability whose literal `input` contains every listed value exactly. A list, so that two tasks of one capability with different arguments — two periods to compare — can each be expected | ≥ 0.95 |
| `extra_task_rate` | Of the plannable cases, the share whose plan has more than `expected.max_tasks` tasks | ≤ 0.05 |
| `decline_accuracy` | In a `planner` suite: of the cases expecting `not_possible`, the share the planner declined | ≥ 0.90 |
| `result_accuracy` | In a `planner` suite: of the cases with `expected_data`, the share whose `output.data` contains it (subset match, numeric tolerance as for `semantic_query`) | ≥ 0.90 (live) |

In a compound case each expected part carries `text`, the stand-alone wording an expert would give it, and
`depends_on_previous: true` where it needs the part before it. In `mock` mode the runner scripts the
classifier model to return those texts and flags as the message's parts (and no parts for any other case), so the suite tests the compound hint, the routing and authorization of each part
and the grounding of its values with no model; a single-request case that trips the hint is then settled by
the rules, as 05 §3.5 specifies. In `live` mode the texts are not compared.

`expected_plan` is the task list an expert expects for the case. In `mock` mode the runner scripts the planner
with it, so the suite proves with no model that the expert's plan passes all fifteen checks — offered
capabilities, grounded arguments, authorization **as that user** — and, with `expected_data`, that it computes
the expected result. In `live` mode it is not used for scoring; the report shows how the model's plan differed.

Suites that run an agent (`semantic_query`, `e2e`, and `planner` or `routing` cases whose capability is an
agent) also report, per case and in aggregate: `steps`, `tool_calls` and `stop_reason` (05 §8), and the share
of runs that ended other than with `final_answer`.

**Repeated runs.** A suite manifest may set `repeat: <2–8>` (08 §8.4). It applies to `live` runs only — a mock
run is deterministic. Every case is run that many times; metrics are averaged over the runs, and the report
adds `pass_k`: the share of cases that passed in **every** run. A gate may name `pass_k` like any metric. One
passing run says little about a model-driven step: published repeated-trial figures show agents that succeed
on 61 % of tasks once succeed on fewer than 25 % of them eight times running. The suggested setting before a
pack goes live is `repeat: 3` with `pass_k ≥ 0.80` on `planner`, `semantic_query` and `grounding` suites.

Metrics that judge the understanding step (definitions; rationale in
[deep dive 01](../deep-dives/01-understanding-requests.md)):

| Metric | Definition | Suggested gate |
|---|---|---|
| `accepted_error_rate` | Of the cases where the classifier accepted an intent (top-1 ≥ `T_HIGH`, not ambiguous), the share where it is not the expected one | ≤ 0.02 |
| `out_of_scope_recall` | Of the cases expecting `none`, the share that ended with no accepted intent | ≥ 0.90 |
| `fast_path_share` | Share of cases settled without the classifier model (`classifier` is `rules` or `example`) | report only |
| `fast_path_precision` | Of those, the share that are correct | ≥ 0.99 |
| `clarification_rate` | Share of cases that ended in `clarify` although the dataset expected a capability | report only |

`lookup_fixtures` — `{ "<entity name>": [ { "value", "label" } ] }` — is what a `lookup` entity's search returns
for that case. In `mock` mode the runner resolves lookups from it (absent means no rows), so the suite is
deterministic and needs no backing system. In `live` mode it is ignored and the real resolver runs.

A case's text must not equal an example of any intent (validation rule K4): a held-out question measures
understanding, a copied example measures memory.

`as_user` names a development user so authorization is part of what is measured. A retrieval suite without
forbidden documents is not a valid retrieval suite — validation rejects it. Before a `retrieval` or `grounding`
suite runs, the harness calibrates the target capability for the models of that mode (02 §14.7), so the gate
under test is the gate a deployment would have. The thresholds and the gate's accuracy are then measured on
the same cases, which flatters the gate: the figure to trust is the one on questions added *after* a
calibration — one reason the review loop (§6.5) keeps feeding new cases into the dataset.

### 6.3 Gates

```yaml
gates:
  - { metric: capability_accuracy, op: ">=", threshold: 0.95 }
  - { metric: planner_avoidance,   op: ">=", threshold: 1.0 }
  - { metric: acl_leakage,         op: "==", threshold: 0 }
```

A baseline comparison adds a regression rule: `--baseline <run_id> --max-regression 0.02` fails the run if any
gated metric drops more than two points against the approved baseline.

### 6.4 Commands and pipeline

```bash
aep eval run --suite sample.routing --mode mock                 # one suite
aep eval run --pack sample_pack --mode mock --fail-on-gate      # every suite in a pack
aep eval run --release rel_01JE… --mode live --fail-on-gate     # a candidate release, before activation
aep eval run --all --mode live --baseline latest-approved --max-regression 0.02
aep eval approve-baseline <run_id>                              # needs platform.registry.review
```

| When | What runs | Blocks |
|---|---|---|
| Every pull request | All suites in `mock` mode | Merge |
| Nightly | All suites in `live` mode against the staging gateway | Raises an alert |
| Pack release `approved → active` | The pack's suites in `live` mode | Activation |
| Model-profile or prompt change | Every suite that names the profile or prompt, with baseline comparison | The change — a model upgrade never deploys by itself (specification §12.3) |

Results are rows in `evals.evaluation_runs` and a JSON report under `aep/evals/results/` (git-ignored).

### 6.5 Online evaluation

Offline suites cannot see real traffic drift. In production, a worker job samples completed requests (1 % by
default, never from tenants with `content_capture: metadata_only`) and scores them with cheap automatic checks:
structured-output validity, tool-argument schema validity, clarification rate, user feedback. Retrieval
answers need no sampling for their main check — quote verification runs on every answer, and its results are
the counters `aep_knowledge_statements_total` and `aep_knowledge_answers_total`. Scores are attached to the trace (Langfuse scores when present) and feed the dashboards.

**User feedback.** Any channel can send a rating for a request (`PUT /v1/requests/{id}/feedback`, 02 §5.9).

**The review queue** is how a use case improves after launch (WP-7.5). For tenants that set
`understanding.review_enabled`, the hourly job `understanding_review_collect` adds a review item for each
request since its last run that:

| Reason | Condition |
|---|---|
| `unknown_intent` | Routing ended with reason code `unknown_intent` |
| `ambiguous_intent` | Routing asked which intent was meant |
| `fallback_intent` | The tenant's fallback intent answered |
| `degraded` | Classified while the classifier model was unavailable |
| `not_answered` | Routed and executed, but the capability reported it could not answer: an agent output with `cannot_answer: true`, or a retrieval answer whose outcome is `insufficient` or `partial`. For an analyst this is the list of questions the semantic model cannot yet express; for a document owner it is the list of questions the documents do not answer — the backlog of approved answers and missing pages. |
| `feedback_down` | The user rated it down (added at the moment of the rating, not by the hourly job) |
| `sampled` | None of the above; chosen at `understanding.review_sample_rate` to estimate how often accepted requests are wrong |

Items with the same folded text are merged and counted, so the queue is ordered by how often something was
asked. Each item records the intent the platform chose and the nearest example's intent and similarity, which
separates "close to an existing intent — add an example" from "nothing like it — a missing capability". No
message text is copied (04 §9.6).

A reviewer with `platform.understanding.review` labels each item with the intended intent or `none`
(`GET` / `POST /v1/admin/understanding/reviews…`, 02 §6). `aep understanding export` then writes the labelled
items as `intent`-suite dataset lines and as suggested examples per intent, and — for every item, labelled or
not — a list of questions by the capability that served them, with counts and reasons
(`questions.by-capability.yaml`). That third file is the raw material for the analytics loop: the most-asked
questions become verified queries and benchmark cases, the `not_answered` ones become the modelling backlog
(deep dive 02 §6). A person reviews and commits the results to the pack; the next pack release goes through the
normal gates. Nothing a reviewer does changes routing or answers directly — that is deliberate (ADR-018,
ADR-019).

Two more reasons put a request in the queue: `compound` (the message was handled as several requests — a
reviewer marks a wrong split, or a part that should have been answered) and `plan_rejected` (a planner plan
was declined or refused after revisions).

**The plans report** is the same loop for multi-step work (WP-7.5). `aep plans report --tenant <id>
[--since 30d]` reads `runtime.plans` and `runtime.workflow_runs` and prints, per source and per **shape** —
the multiset of capability ids with the dependency pairs between them — the number of requests, the share
that completed, the median duration, the share needing a revision (planner plans), and one example request
id. It holds no message text. Read monthly, it answers: which things users ask for together (`compound`);
which model-written shapes recur often enough to be authored (`planner`); and, joined with the review queue's
`deferred` parts, which follow-up chains are common enough to deserve one capability. `aep plans export
<plan_id>` writes a `Workflow` manifest skeleton from a stored plan — steps from tasks, bindings as
`${steps.<id>.output.<path>}`, grounded literals as `${input.<entity name>}` with an input-schema stub — for
the process owner and the pack developer to finish and submit through the normal lifecycle.

### 6.6 Tooling choice

The runner and metrics above are plain Python in `aep.evaluation` — the needs are specific (policy-aware,
tenant-aware, version-stamped) and small. Established open-source libraries are used *inside* a suite type where
they add a metric rather than a framework: promptfoo for broad red-team generation feeding `safety` datasets;
Ragas or DeepEval where a team wants a second opinion on `faithfulness`, which the platform computes with its
own judge prompt so that the offline metric and the optional online check (02 §14.4) are the same judgement. None is a hard
dependency of the first release.

---

## 7. Cost attribution

| Question | Source |
|---|---|
| What did this request cost? | `requests.usage` (sum of its `model_calls`) |
| What does each capability cost per tenant per day? | `runtime.usage_daily`, built hourly from `model_calls` and `tool_executions` |
| Is a tenant near its budget? | The tenant's LiteLLM virtual key budget (authoritative for enforcement) and `usage_daily` (for display and early warning at 80 %) |
| Did the gateway and the platform agree? | Nightly reconciliation of `model_calls` against LiteLLM spend logs joined on the request id; a drift above 2 % raises an alert |

Cost levers, in the order to pull them: do not call a model at all (rules, templates); use the smallest profile
that passes the suite; keep prompt prefixes stable so provider-side prompt caching applies; cap output tokens;
cap rows sent for summarising. Response caching across requests is **off** — a cache keyed on a prompt can leak
across users unless it is keyed on tenant, subject and permissions, at which point it rarely hits.

---

## 8. Dashboards, alerts and objectives

Dashboards are JSON files in `deploy/grafana/dashboards/`, loaded by `make aep-dashboards`.

| Dashboard | Panels |
|---|---|
| Requests | Volume by mode and status; latency percentiles end-to-end and by stage; in-flight executions |
| Routing | Mode distribution; clarification and refusal rates; classifier path (rules, example, model); degraded classifications; entity lookups by outcome; feedback by rating and reason; open review items and their age |
| Analytics | Semantic operations by model and outcome; value checks by result (exact, normalised, unknown, unchecked); share of answers that were verified; `cannot_answer` rate; rows returned; semantic-layer latency |
| Knowledge | Answers by outcome and by what stopped them; gate decisions (pass, stop, off); statements kept and removed; query plans; latency by stage (plan, search, rerank, generate, judge); documents by source and status; age of the last synchronisation per pushed source |
| Tools | Calls, failures, timeouts and retries by tool; latency by tool; rate-limit hits |
| Models and cost | Tokens and cost by profile and tenant; latency; error rate; budget burn |
| Governance | Policy denials by reason; approvals requested, granted, rejected, expired; approval wait; guard findings; kill-switch events |
| Workflows | Started, completed, failed, expired; tasks by status; Temporal queue backlog; plans by source and validation outcome; planner outcomes (first try, revised, rejected, declined); compound requests by handling and parts by status; agent runs by stop reason, steps per run, duplicate calls |

Service-level objectives for the first production release (starting points — tune with real traffic):

| Objective | Target |
|---|---|
| Availability of `POST /v1/requests` (non-5xx) | 99.5 % monthly |
| Latency, direct-tool path, excluding the tool itself | p95 < 400 ms |
| Latency, retrieval path | p95 < 8 s end to end: planning < 0.6 s, search < 0.3 s, reranking < 0.8 s (with a GPU or hosted reranker), the rest generation; add about 1 s where the judge is enabled |
| Policy decision latency | p99 < 50 ms |
| Audit write success for side-effecting actions | 100 % (a failure fails the action) |
| Durable workflow start-to-first-task | p95 < 5 s |

Alerts: policy decision point unreachable for 1 minute (page); audit chain verification failure (page);
error-budget burn rate above 14× over 1 hour (page); any `acl_leakage` above zero in a nightly run (page);
tenant at 80 % of budget (ticket); MCP descriptor mismatch (ticket); model reconciliation drift (ticket);
a pushed knowledge source at 80 % of its permission age (ticket) and past it (page — the source has gone
dark); answers served with the relevance gate off for a day (ticket); the share of statements removed by
verification above 10 % over a day (ticket — the model or the prompt has drifted); planner plans rejected or
declined above 20 % over a day (ticket); agent runs ending `forced_final` or `no_progress` above 10 % over a
day for any agent (ticket — its tools, limits or prompt need attention).
