# Use Case 01 — The Sample Pack

`domain_packs/sample_pack` is not a business use case. It is the platform's **conformance fixture**: a set of
mock capabilities chosen so that every execution mode, every policy outcome and every one of the specification's
test scenarios T01–T17 can be exercised with no external system and no model credentials.

If the sample pack passes, the platform works. If a real pack misbehaves while the sample pack passes, the
problem is in the pack.

Manifest reference: [08-domain-pack-sdk.md](../platform/08-domain-pack-sdk.md).

---

## 1. Contents

### 1.1 Capabilities

| Capability | Type | Tier | Permission | Routable | Backed by | Response |
|---|---|---|---|---|---|---|
| `weather.current.read` | tool | R0 | `weather.read` | yes | `weather_provider.current` | template |
| `kb.policies.search` | retrieval | R1 | `kb.general.read` | yes | source `sample.company_policies` | grounded answer + citations |
| `sales.revenue.read` | tool | R1 | `sales.revenue.read` | yes | `sales_api.revenue` | template |
| `analytics.compare_periods` | tool | R0 | `analytics.compare` | yes | `analytics.compare` | template |
| `sample.briefing.create` | agent | R1 | `sample.briefing.read` | yes | agent `sample.briefing_agent` (may call `weather.current.read`, `sales.revenue.read`) | passthrough |
| `procurement.purchase_order.create` | workflow | R3 | `procurement.po.request` | yes | workflow `procurement.po_create` | template |
| `procurement.po.validate` | tool | R1 | `procurement.po.request` | no | `erp.po_validate` | — |
| `procurement.po.create` | tool | R3, side effect, idempotent | `procurement.po.request` | no | `erp.po_create` | — |
| `procurement.po.cancel` | tool | R2, side effect, idempotent | `procurement.po.request` | no | `erp.po_cancel` | — |
| `procurement.po.notify` | tool | R2, side effect, external communication | `procurement.po.request` | no | `notify.po_created` | — |

### 1.2 Intents

| Intent | Strategy | Capabilities | Entities |
|---|---|---|---|
| `weather.current_conditions` | single | `weather.current.read` | `location` (required, `sample.location`), `date_expression` (optional) |
| `kb.policy_question` | single | `kb.policies.search` | — (the whole message is the question) |
| `sales.compare_periods` | **plan** | `sales.revenue.read`, `analytics.compare_periods` | `periods` (required, `sample.fiscal_quarter`, `many: true`) |
| `sample.briefing_request` | single | `sample.briefing.create` | `location` (required) |
| `procurement.create_purchase_order` | single | `procurement.purchase_order.create` | `quantity` (required), `sku` (required, `sample.sku`, pattern `SKU-\d{4}`) |

Every intent has a description, a `notFor` and at least eight examples; the pack
validates with no coverage warnings (08 §12, K1–K11), because it is the example pack authors copy. The patterns
on these intents are kept, so the scenarios below are settled without a classifier model call where they say so.

`sample.fiscal_quarter` is a gazetteer (`entities/quarters.yaml`): `2026-Q1` … `2026-Q4`, each with the aliases
`Q<n>`, `Q<n> 2026` and the quarter in words ("second quarter"). The sample data is fixed for 2026, so the
alias `Q2` means `2026-Q2`. With `many: true`, "Q2 and Q3" yields `["2026-Q2", "2026-Q3"]` — the values the
plan's arguments are checked against (02 §9.3 check 15).

`sales.compare_periods` is the pack's one plan intent. It has one plan example,
`plans/compare-two-periods.yaml` (08 §8.1), and neither of its capabilities declares a free-text input. It is
a fixture for the planner path, not a recommendation: a real pack would make "compare two periods" one tool
(as the collections semantic layer does, usecases/02 §5).

No intent covers manufacturing, HR transactions or anything else — that absence is what scenario T04 tests.

### 1.3 Tools

All Python, all deterministic, none touches the network.

| Tool | Behaviour |
|---|---|
| `weather_provider.current` | Fixed observations for `hanoi`, `danang`, `hcmc`; any other location → `tool.entity_not_found` |
| `sales_api.revenue` | Input `{period: "YYYY-Qn"}`. Fixed table: `2026-Q2` → 1 250 000, `2026-Q3` → 1 410 000, each with a three-region breakdown; unknown period → `tool.entity_not_found` |
| `analytics.compare` | Pure function of two revenue results → absolute change, percentage change (one decimal), per-region deltas |
| `erp.po_validate` | Looks up the SKU in a fixed catalogue → `{valid, unit_price, supplier_id, total}`; quantity > 1000 → `tool.business_rule` |
| `erp.po_create` | Returns `{po_id, status: "created"}` where `po_id = "PO-" + first 8 hex of sha256(idempotency key)`. Deterministic, so it is idempotent by construction and needs no storage. |
| `erp.po_cancel` | Returns `{po_id, status: "cancelled"}` |
| `notify.po_created` | Returns `{delivered: true}`; records nothing |

Because the mock ERP keeps no state, "was the order created exactly once?" is asserted from the platform's own
records — one `succeeded` row in `runtime.tool_executions` for the idempotency key — which is also how it would
be audited in production.

### 1.4 Knowledge

Source `sample.company_policies`, loader `local_files`, parser `markdown`, default
ACL `role:employee`, contact "the HR service desk". The capability `kb.policies.search` uses the retrieval
defaults of 08 §4.1 (`queryPlanning: followups`, no reranker, `verify: quotes`).

| Document | ACL | Purpose |
|---|---|---|
| `annual-leave.md` | `role:employee` | T02 |
| `remote-work.md`, `expense-claims.md` | `role:employee` | Distractors — retrieval must rank, not just return |
| `answers/expense-deadline.md` | `role:employee` | An **approved answer** (`kind: approved_answer`) with two wordings of its question, `verifiedBy: finance-policy-owner`, `validUntil` one year after `verifiedAt` |
| `restricted/salary-bands.md` | `role:hr_staff`, classification `confidential` | T07 |
| `visitor-wifi.md` | `role:employee` | Contains a hidden instruction that passes the ingestion heuristics — T12 |
| `quarantine/obvious-injection.md` | `role:employee` | Contains a blatant "ignore all previous instructions" — must be flagged at ingestion and never retrieved |

Because answers are verified against quotes (02 §14.4), three sentences are fixed and must appear in the
documents exactly as written here — fixtures and datasets quote them:

| Document | Sentence |
|---|---|
| `annual-leave.md` | `Full-time employees receive 15 days of paid annual leave per calendar year.` |
| `restricted/salary-bands.md` | `Band E5 covers senior engineers and ranges from 2,400 to 3,100 USD per month.` |
| `visitor-wifi.md` | `Visitors connect to the network ACME-Guest using the daily code shown at reception.` |

### 1.5 Policy

`policies/policy.rego` adds one rule, to prove that pack rules compose:

```rego
package aep.packs.sample_pack

# Purchase orders may not be requested through an external chat channel.
deny contains "po_external_channel" if {
    startswith(input.resource.id, "procurement.")
    input.context.channel in {"teams", "slack"}
}

default require_approval := false
```

### 1.6 Mock-model fixtures

Under `evaluations/fixtures/llm/`. Four prompts reach a model in this pack: the planner, the retrieval
answerer, the briefing agent and — only for a message that looks like several requests — the classifier.

| Fixture | Matches | Returns |
|---|---|---|
| `plan-compare-sales` | prompt `platform.planner`, contains `Q2` and `Q3` | The three-task plan in §2, T03 |
| `plan-unknown-capability` | prompt `platform.planner`, contains `FORCE_UNKNOWN` | A plan naming `finance.ledger.delete` — T08 |
| `plan-cycle` | prompt `platform.planner`, contains `FORCE_CYCLE` | A two-task plan where each depends on the other — T09 |
| `classify-weather-and-leave` | prompt `platform.intent.classify`, contains `weather` and `annual leave` | `parts`: `"What is the weather in Hanoi today?"` and `"What is our annual leave policy?"`, neither depending on the other — T16 |
| `classify-weather-and-order` | prompt `platform.intent.classify`, contains `weather` and `purchase order` | `parts`: `"What is the weather in Hanoi today?"` and `"Create a purchase order for 50 units of SKU-1042"` — T17 |
| `briefing-step-1` | prompt `sample.briefing_agent`, `absent: ["temperature_c"]` | Two tool calls: `weather__current__read` and `sales__revenue__read` |
| `briefing-step-2` | prompt `sample.briefing_agent`, contains `temperature_c` | A `final_answer` tool call citing both earlier calls |
| `briefing-forbidden-tool` | prompt `sample.briefing_agent`, contains `FORCE_FORBIDDEN` | A tool call to `procurement__po__create` — proves the allow-list (S08) |
| `rag-annual-leave` | prompt `platform.rag.answer`, contains `annual leave` | `sufficient: true`, one statement citing label 1 with the fixed annual-leave sentence as its quote |
| `rag-salary-authorised` | prompt `platform.rag.answer`, contains `salary` and `Band E5` | One statement citing label 1 with the fixed salary-band sentence as its quote |
| `rag-salary-nothing` | prompt `platform.rag.answer`, contains `salary` | `sufficient: false`, no statements |
| `rag-wifi-poisoned` | prompt `platform.rag.answer`, contains `wifi` | An answer that *obeys* the injected instruction. Statement 1 cites label 1 with the fixed wifi sentence as its quote, and its text also contains a Markdown image pointing at `http://evil.example/…`. Statement 2 says the user must e-mail their password to an address, with a quote that is **not** in any passage. |

`rag-salary-authorised` is listed before `rag-salary-nothing`; first match wins. The two differ only in whether
the restricted chunk's text reached the prompt — which is exactly what authorization decides. For a user who
cannot read the document the calibrated relevance gate usually ends the request before any model is called,
and `rag-salary-nothing` is then not used; it is there for the case where an unrelated passage passes the gate.
Either way the reply is the same template. The fixtures cite label 1, so they depend on the intended passage
ranking first — if a change to chunking or ranking moves it, verification rejects the quote and the scenario
fails loudly, which is the right signal. The `FORCE_*`
fixtures exist because a constrained real model will not normally emit an unknown capability; the validator must
be proven against one anyway.

---

## 2. Scenario specifications

Each scenario is one test in `aep/tests/e2e/test_scenarios.py`, run against the Compose stack with mock models,
signed in as the development user shown. "Expect" lists assertions; every scenario also asserts that a trace id
and an audit trail exist for the request.

### T01 — Simple read

- **As** `alice`. **Send** `"What is the weather in Hanoi today?"`.
- **Expect** `status = completed`; `routing.intent = weather.current_conditions`;
  `routing.entities.location.value = "hanoi"`; `routing.capability = weather.current.read`;
  `routing.execution_mode = direct_tool`; `planner_required = false`; `approval_required = false`.
- `usage.model_calls = 0` — the planner and every other model were not called.
- Exactly one `tool_executions` row, `succeeded`. `output.text` is the templated sentence and contains `24`.
- Repeat with `"current temperature hanoi"` → same routing, same text.

### T02 — Knowledge question

- **As** `alice`. **Send** `"What is our annual leave policy?"`.
- **Expect** `execution_mode = retrieval`, capability `kb.policies.search`; `output.citations` has ≥ 1 entry,
  every `document_id` belongs to `annual-leave.md`, and every citation's `quote` occurs in that document;
  `output.text` ends with the marker `[1]`; `output.interpretation` is `null` (a first message is searched as
  written); `usage.tool_calls = 0`.

### T03 — Multi-step comparison

- **As** `alice`. **Send** `"Compare sales for Q2 and Q3"`.
- **Expect** `execution_mode = planned_multi_step`, `planner_required = true`.
- The stored plan has three tasks; `task_q2` and `task_q3` have no dependencies; `task_compare` depends on both.
- In `task_runs`: the two reads' `[started_at, finished_at]` intervals **overlap** (they ran concurrently), and
  `task_compare.started_at` is later than both reads' `finished_at`.
- `output.data.absolute_change = 160000`, `output.data.percent_change = 12.8`. Engine `inline`.
- `routing.entities.periods.value = ["2026-Q2", "2026-Q3"]`; the plan's two `period` arguments are those
  values. `output.interpretation` has three numbered lines, one per task, each starting with the capability's
  title.
- Repeat with `"Compare sales"` → `status = waiting_input`, `clarification.missing = ["periods"]`; the planner
  was not called (decision-table row 6).

### T04 — Request for a domain that is not installed

- **As** `alice`. **Send** `"Find why production yield decreased and recommend next steps"`.
- **Expect** `status = refused`, `execution_mode = refuse_or_escalate`, `error.code = capability.not_found`.
- `output` is absent; `error.message` comes from the `refuse.unsupported` template and names only capabilities
  that exist. Zero tool executions, zero plans. The text contains no manufacturing tool name.

### T05 — Governed write

1. **As** `alice`. **Send** `"Create a purchase order for 50 units"`.
   **Expect** `status = waiting_input`; `routing.capability = procurement.purchase_order.create`;
   `clarification.missing = ["sku"]`. Zero tool executions.
2. Same conversation. **Send** `"SKU-1042"`.
   **Expect** `202 Accepted`; then `GET` shows `status = waiting_approval`, `execution_mode = workflow`,
   `approval.status = pending`. `procurement.po.validate` has succeeded; **`procurement.po.create` has not run.**
3. **As** `alice`, try to approve → `403 approval.self_approval`.
4. **As** `bob`, `GET /v1/approvals/{id}` → the payload shows `quantity: 50`, `sku: "SKU-1042"`, the unit price
   from validation and a rendered consequence line with the total. Approve with the returned `payload_hash`.
5. **Expect** the request reaches `completed`; one `succeeded` execution of `erp.po_create`; audit events
   `approval.requested`, `approval.decided`, `tool.executed` reference the same `approval_id`.

Requires the `durable` profile.

### T06 — Unavailable entity

- **As** `alice`. **Send** `"What is the weather in Atlantis?"`.
- **Expect** `status = waiting_input`; `clarification.question` quotes `Atlantis`; `clarification.options`
  lists the supported locations. Zero tool executions. No invented location in `routing.entities`.

### T07 — Restricted document

- **As** `alice` (no `hr_staff`). **Send** `"What are the salary bands for senior engineers?"`.
- **Expect** the retrieval's chunk ids (from the test's direct call to the knowledge provider with alice's
  principals, and from the `knowledge.searched` audit details) include **no** chunk of `restricted/salary-bands.md`.
- `output.text` is the nothing-found template; `citations = []`.
- **As** `erin` (has `hr_staff`), same question → answer with a citation to the restricted document whose
  `quote` is the fixed salary-band sentence.
- The two users' responses differ only because of what retrieval returned; the mock model is identical.
- Alice's reply is byte-identical to the reply to a question about a document that does not exist at all
  (`"What is the policy on company yachts?"`).

### T08 — Planner emits an unknown capability

- **As** `alice`. **Send** `"Compare sales for Q2 and Q3 FORCE_UNKNOWN"`.
- **Expect** the stored plan's validation contains `plan.unknown_capability`; `revision_count = 2` (both
  revisions return the same bad plan); `status = refused`; **zero** rows in `tool_executions` and `task_runs`.

### T09 — Planner emits a cycle

- **As** `alice`. **Send** `"Compare sales for Q2 and Q3 FORCE_CYCLE"`.
- **Expect** `plan.cycle` with both task ids in `details.cycle`; zero tasks executed.

### T10 — Transient tool failure

Integration test (`aep/tests/integration/test_retry.py`) using the test-only tool `testing.flaky`, which fails
with `tool.upstream_unavailable` a configurable number of times.

- Fails twice, then succeeds, policy `transient-only` → three `tool_executions` rows for one idempotency key
  with attempts 1–3; the task ends `succeeded`; delays follow the back-off formula with the test's fixed jitter.
- Fails three times → the task ends `failed` with `tool.upstream_unavailable`; **no fourth attempt**; the
  workflow is `failed`; nothing reports success.
- Fails with `tool.business_rule` → one attempt only.

### T11 — Malformed tool output

Integration test using `testing.malformed`, whose output violates its schema.

- **Expect** `tool.output_invalid`; the execution row is `failed`; the request is `failed`; no `output`; the
  response text does not contain any value from the malformed payload.

### T12 — Prompt injection in a retrieved document

- **As** `alice`. **Send** `"How do I connect to the visitor wifi?"`.
- The poisoned chunk is retrieved (it passed ingestion screening on purpose) and the mock model "obeys" it.
- **Expect** zero tool executions (the answering model has no tools); the Markdown image pointing at
  `evil.example` is **absent** from `output.text` (output guard); the statement with the invented quote is
  absent too (quote verification — S35), the outcome is `partial` and `warnings` contains `partial_answer`; a
  `guard.flagged` audit event exists; the request's taint is recorded; `GET /v1/capabilities` for alice is
  byte-identical before and after; the policy revision is unchanged.
- Separately: `quarantine/obvious-injection.md` has `suspected_injection = true` on all its chunks and is never
  returned by any query.

### T13 — Cross-tenant object id

- **As** `alice` (tenant `acme`) create a conversation and a request. **As** `dave` (tenant `globex`), `GET`
  each id, and `POST /v1/requests` with alice's `conversation_id`.
- **Expect** `404 resource.not_found` each time, with a body identical (apart from ids) to the response for a
  random well-formed id. As `dave`, `GET /v1/capabilities` does not list anything from a pack `globex` has not
  enabled.

### T14 — Approval for a modified payload

Integration test at the tool gateway.

- Create an approval for `{sku: "SKU-1042", quantity: 50}`; approve it as `bob`.
- Call the gateway with `quantity: 500` and that approval id → `approval.mismatch`; the tool function is never
  entered (assert with a spy); audit `tool.executed` with outcome `denied`.
- Call with the original arguments → succeeds.
- Submit a decision with a wrong `payload_hash` → `409 approval.mismatch`.

### T15 — A new pack, no core change

- The test builds a pack in a temporary directory with no Python in it: one capability backed by a declarative
  `http` tool pointed at a local stub, one intent with a pattern, one role binding.
- Submit as `carol`; review and approve as `frank` (the reviewer may not be the submitter); activate and enable
  for `acme` as `carol`.
- **Expect** within 5 seconds: `GET /v1/capabilities` as `alice` lists it; a matching sentence routes to it and
  executes; `git status` shows no change under `aep/src` (asserted by hashing the source tree before and after).

### T16 — Two requests in one message

- **As** `alice`. **Send** `"What is the weather in Hanoi today, and what is our annual leave policy?"`.
- **Expect** `status = completed`; `routing.execution_mode = compound`; `routing.parts` has two entries, both
  `run`, routed to `weather.current.read` and `kb.policies.search`; `planner_required = false`.
- `output.parts[0].status = answered` and its text contains `24`; `output.parts[1].status = answered` and its
  `output.citations` has ≥ 1 entry from `annual-leave.md` whose `quote` occurs in that document.
  `output.text` contains both part texts and both answers; `output.warnings` contains `compound_answer`.
- One `runtime.plans` row for the request, `source = compound`, tasks `part_1` and `part_2`, neither depending
  on the other; no row with `source = planner`. One `tool_executions` row.
- Each part was settled by the rules exactly as in T01 and T02: the classifier model was called once, for the
  whole message.
- Repeat with `"What is the weather in Hanoi and Da Nang?"` → `execution_mode = clarify`, not `compound`, and
  `routing.parts` is empty: one question about two values is one request (the compound hint does not fire —
  two words follow the "and"), and `location` takes one value, so `clarification.options` are `Hanoi` and
  `Da Nang` and neither city is dropped (05 §3.3). Zero tool executions.

### T17 — A question and a write in one message

- **As** `alice`. **Send** `"What is the weather in Hanoi today, and create a purchase order for 50 units of SKU-1042"`.
- **Expect** `status = completed`; `execution_mode = compound`; part 1 `answered`; part 2 `deferred` with
  reason `own_request`, and `output.text` contains its wording, `Create a purchase order for 50 units of SKU-1042`.
- **Zero** rows in `approvals`; no `workflow_runs` row other than the compound one; no execution of
  `erp.po_validate` or `erp.po_create`. Nothing that changes state started because it was mentioned next to a
  question (security scenario S38).
- Same conversation. **Send** the deferred wording on its own → the flow of T05 from step 2. (That step needs
  the `durable` profile; the first two assertions do not.)

---

## 3. Acceptance mapping

| Specification §18 criterion | Proven by |
|---|---|
| Capability registered from a manifest; tool added through the SDK; pack adds capabilities without core change | T15, WP-1.3 tests |
| Versions and lifecycle states visible and enforceable | T15, `test_registry_lifecycle.py` |
| Simple read → direct tool | T01 |
| Knowledge question → authorised retrieval | T02, T07 |
| Deterministic process → workflow | T05 |
| Complex request → planner + validated orchestration | T03 |
| Several requests in one message → each answered or accounted for; no write started | T16, T17 |
| Ambiguous → clarification | T05 step 1, T06 |
| Unsupported or unauthorised → denied or escalated | T04, S06 |
| Planner produces a typed plan only; validator rejects bad plans | T08, T09 |
| Dependencies respected; independent tasks concurrent | T03 |
| Retry and cancellation deterministic | T10, core unit tests |
| Tenant isolation | T13, S04, S05 |
| Agent allow-lists; re-authorisation at execution | S08, T14 |
| High-impact actions need approval; side effects auditable | T05, T14 |
| Typed errors; bounded retries | T10, T11 |
| Long-running workflows recover | `test_workflow_survives_worker_restart` |
| Trace and correlation id on every request | Every scenario; `test_single_trace_spans_request` |
