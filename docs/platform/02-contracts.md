# 02 — Contracts

**Status:** authoritative. Every boundary in the platform — HTTP, module-to-module, platform-to-policy,
platform-to-tool, platform-to-model — uses a shape defined here. Implement these as Pydantic v2 models in
`aep/src/aep/common/types.py` (or the module named in each section) and do not invent variants.

If a work package needs a field that is not here, add it to this file in the same pull request and say so in the
milestone report. Never add an untyped `dict` to a boundary to avoid doing that.

Manifests (the YAML files a domain pack ships) are specified separately in
[08-domain-pack-sdk.md](./08-domain-pack-sdk.md). Table shapes are in [03-data-model.md](./03-data-model.md).

---

## 1. Conventions

| Topic | Rule |
|---|---|
| HTTP JSON | `snake_case` keys. UTF-8. No `null` for absent optional fields in responses unless the field is listed as nullable. |
| Manifest YAML | `camelCase` keys (Kubernetes style): `executionType`, `inputSchema`. |
| Python | `snake_case`. Pydantic models use `model_config = ConfigDict(extra="forbid", frozen=True)` unless stated. |
| Timestamps | RFC 3339, UTC, `Z` suffix, millisecond precision: `2026-12-06T09:15:30.123Z`. |
| Durations | Integer seconds or milliseconds with the unit in the field name: `timeout_seconds`, `latency_ms`. |
| Versions | Semantic Versioning 2.0.0 strings: `1.4.0`. A reference is `id@version` (`weather.current.read@1.0.0`); `id@1` means "the active version with major 1". |
| Schema validation | JSON Schema draft 2020-12, validated with the `jsonschema` library. `additionalProperties` defaults to `false` in every platform-authored schema. |
| Enumerations | Lower-case strings. Unknown values are a validation error, never silently mapped. |

---

## 2. Identifiers

Format: `<prefix>_<ULID>` where ULID is 26 upper-case Crockford base-32 characters, generated with `python-ulid`.
Helper: `aep.common.ids.new_id(prefix: str) -> str`. IDs are opaque; never parse meaning out of them.

| Prefix | Entity | Prefix | Entity |
|---|---|---|---|
| `req` | Request | `apr` | Approval request |
| `conv` | Conversation | `apd` | Approval decision |
| `msg` | Message | `aud` | Audit event |
| `plan` | Plan | `evt` | Outbox event |
| `wf` | Workflow run | `mdl` | Model call |
| `out` | Task or tool output | `doc` | Knowledge document |
| `run` | Agent run | `chk` | Knowledge chunk |
| `tex` | Tool execution | `evr` | Evaluation run |
| `pdn` | Policy decision | `rel` | Pack release |
| `aid` | Agent identity | `rtr` | Registry transition |

Other identifier formats:

| Identifier | Pattern | Example |
|---|---|---|
| Tenant id | `^[a-z0-9][a-z0-9_-]{1,62}$` | `acme` |
| Pack id | `^[a-z][a-z0-9_]{2,40}$` | `collections_pack` |
| Capability / intent / agent / workflow / knowledge-source / semantic-model id | `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_-]*){1,4}$` | `weather.current.read` |
| Tool id | same pattern | `weather-provider.current` is **invalid** (hyphen in first segment); use `weather_provider.current` |
| Task id (inside a plan) | `^[a-z][a-z0-9_]{0,39}$` | `task_q2` |
| Permission | `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$` or the same ending in `.*` | `collections.metrics.read`, `collections.*` |
| Idempotency key (derived) | `idem_` + 32 lower-case hex characters | §11.5 |

> The specification's examples use `weather-provider.current`. This design normalises tool ids to the same
> grammar as capability ids so one regular expression validates every dotted id. The sample pack uses
> `weather_provider.current`.

---

## 3. Core types

### 3.1 `Principal`

Built by `aep.auth` from a verified token. It is the only representation of "who is calling" inside the platform.

```python
class Principal(BaseModel):
    subject_id: str                       # token `sub`
    subject_type: Literal["user", "service"]
    tenant_id: str                        # resolved, validated against control.tenants
    username: str | None = None
    email: str | None = None
    email_verified: bool = False          # token `email_verified`; false when the claim is absent
    roles: frozenset[str]                 # from the configured roles claim
    groups: frozenset[str] = frozenset()
    attributes: dict[str, str] = {}       # whitelisted claims only: team, department, region
    scopes: frozenset[str] = frozenset()
    authorized_party: str | None = None   # token `azp`
    token_id: str | None = None           # token `jti`
    auth_time: datetime | None = None
    expires_at: datetime
    permissions: frozenset[str] = frozenset()   # resolved from control.role_bindings, §12.2

    def principals(self) -> list[str]:
        """Access principals for ACL matching, most specific first.

        ['user:<sub>', 'email:<email>', 'role:<r>'..., 'group:<g>'..., 'tenant:<tenant_id>']

        'email:<email>' (lower-cased) is present only when `email` is set and `email_verified` is true:
        documents synchronised from a source system often name readers by address (§14.5), and an
        unverified address must never match one.
        """
```

The raw bearer token is **not** a field. It is held in a separate `SecretStr` on the request scope
(`aep.auth.context.current_token()`), never logged, never serialised, never placed in a workflow input.

### 3.2 `PrincipalSnapshot`

What a durable workflow stores so tasks can be authorised after the original token has expired.

```python
class PrincipalSnapshot(BaseModel):
    subject_id: str
    subject_type: Literal["user", "service"]
    tenant_id: str
    roles: list[str]
    groups: list[str]
    attributes: dict[str, str]
    permissions: list[str]
    captured_at: datetime
```

A snapshot is an *input to policy*, not a credential. Every task re-evaluates policy with it, and the worker
refuses to run a task after `workflow_runs.authz_expires_at` (default: 7 days after capture).

### 3.3 `RequestContext`

Created once per request by the context middleware and passed explicitly to every service call. Never read
identity or tenant from anywhere else.

```python
class RequestContext(BaseModel):
    request_id: str
    trace_id: str                         # 32 hex characters (W3C trace id)
    tenant_id: str
    principal: Principal
    conversation_id: str | None = None
    channel: Literal["portal", "api", "teams", "slack", "mcp", "a2a", "eval"] = "api"
    locale: str = "en"                    # BCP 47
    timezone: str = "UTC"                 # IANA name
    received_at: datetime
    registry_revision: int
    policy_revision: str
    idempotency_key: str | None = None
    budget: ExecutionBudget
    actor_chain: list[Actor]              # starts as [user, platform]; grows as agents and tools are entered
    taint: Taint = Taint()
```

### 3.4 `TenantSettings`

The `settings` column of `control.tenants`. Missing keys take the defaults shown.

```json
{
  "default_locale": "en",
  "default_timezone": "UTC",
  "budget": {
    "per_request": { "max_tasks": 8, "max_parallel_tasks": 3, "max_agent_hops": 4,
                     "max_runtime_seconds": 120, "max_model_calls": 12, "max_tool_calls": 20,
                     "max_tokens": 60000, "max_cost_usd": 0.50 },
    "daily_cost_usd": 50.0,
    "monthly_cost_usd": 1000.0
  },
  "rate_limits": { "requests_per_minute_per_user": 30, "requests_per_minute_per_tenant": 600 },
  "retention": { "conversation_days": 30, "request_days": 90, "task_output_days": 30 },
  "approvals": { "r2_requires_approval": false, "r3_dual_control": false,
                 "default_expiry_seconds": 86400 },
  "planning": { "enabled": true },
  "content_capture": "metadata_only",
  "model_policy": { "max_classification_external": "internal" },
  "guards": { "link_allowlist": [], "injection_block_score": 0.95 },
  "routing": { "fallback_intent": null, "similarity_fast_accept": false, "compound_requests": "answer" },
  "understanding": { "review_enabled": false, "review_sample_rate": 0.02 }
}
```

`routing.fallback_intent` names an intent used when nothing else matched (05 §3.5); `null` means an unmatched
request is refused. `routing.similarity_fast_accept` lets a unanimous similarity match be accepted without the
classifier model. `routing.compound_requests` decides what happens to a message that holds several requests
(§8.7): `answer` runs the parts that can run; `ask` lists the parts and asks for one at a time.
`understanding.review_enabled` opts the tenant in to the review queue (§6, 06 §6.5): it lets
holders of `platform.understanding.review` read questions that were not understood; `review_sample_rate` is the
share of accepted requests added to the queue for spot checks.

`guards.link_allowlist` lists the hosts whose links may appear in model-written text; `injection_block_score` is
the heuristic score at or above which an input is refused outright (04 §7.3).

`content_capture` is `metadata_only` (default) or `full`. `max_classification_external` is the highest data
classification that may be sent to a model profile whose provider is outside the tenant's trust boundary.

### 3.5 `ExecutionBudget`

```python
class ExecutionBudget(BaseModel):
    max_tasks: int = 8
    max_parallel_tasks: int = 3
    max_agent_hops: int = 4               # call-chain depth: plan task -> agent -> capability (05 §7)
    max_runtime_seconds: int = 120
    max_model_calls: int = 12
    max_tool_calls: int = 20
    max_tokens: int = 60_000
    max_cost_usd: Decimal = Decimal("0.50")
```

The effective budget for a request is the element-wise **minimum** of: platform defaults, tenant settings, and
any tighter limit in the capability or agent manifest. A manifest can lower a budget, never raise it.

### 3.6 `Actor` and the actor chain

```python
class Actor(BaseModel):
    type: Literal["user", "service", "platform", "agent", "tool", "approver"]
    id: str
    version: str | None = None
```

Example chain at the moment a tool runs on an agent's behalf:

```json
[ {"type": "user", "id": "8f1c…"},
  {"type": "platform", "id": "aep-api"},
  {"type": "agent", "id": "collections.analyst_agent", "version": "1.0.0"},
  {"type": "tool", "id": "cube.query.load", "version": "1.0.0"} ]
```

The chain is recorded on every policy input, tool execution and audit event. It is how "which agent did this
for whom" is answered.

### 3.7 `Taint`

```python
class Taint(BaseModel):
    untrusted_content: bool = False       # the run has ingested retrieved documents, web or third-party tool output
    sources: list[str] = []               # e.g. ['knowledge:sample.hr_policies', 'tool:mcp.web.fetch']
```

Taint only ever turns on within a run; nothing clears it. Policy uses it (04-security-governance §7.4).

### 3.8 `ErrorInfo`

The single error shape stored in `error` columns and returned inside results.

```python
class ErrorInfo(BaseModel):
    code: str                             # catalogue in §4.2
    message: str                          # safe for the end user; no secrets, no stack traces
    category: ErrorCategory
    retryable: bool = False
    details: dict[str, JsonValue] = {}    # structured, redacted
```

### 3.9 `UsageSummary`

```json
{ "model_calls": 2, "tool_calls": 1, "input_tokens": 1840, "output_tokens": 212,
  "cached_tokens": 0, "cost_usd": "0.004120", "latency_ms": 1730 }
```

### 3.10 Canonical JSON and hashing

Used for payload hashes, contract hashes, idempotency keys and the audit chain. One implementation,
`aep.common.hashing`:

```python
def canonical_json(value: JsonValue) -> bytes:
    """Deterministic UTF-8 encoding: keys sorted, no insignificant whitespace, non-ASCII kept."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")

def sha256_hex(data: bytes) -> str: ...
```

Rules that make it deterministic across processes:

1. Decimal values are encoded as **strings** before hashing (`"12.50"`), never as floats.
2. Datetimes are encoded with the §1 timestamp format.
3. Floats are permitted only when they came from JSON input; `NaN` and infinities are rejected.
4. Sets are sorted lists.

---

## 4. Errors

### 4.1 HTTP error envelope

RFC 9457 Problem Details, media type `application/problem+json`.

```json
{
  "type": "https://aep.example/errors/policy.denied",
  "title": "Action not permitted",
  "status": 403,
  "code": "policy.denied",
  "detail": "You do not have permission to use this capability.",
  "request_id": "req_01JE7T2K9Q4M8XW3V5C6B7N8P9",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "errors": [ { "path": "input.text", "message": "must not be empty" } ]
}
```

`errors` is present only for validation failures. `detail` never contains another tenant's data, a secret, a
stack trace, or text copied from an upstream service.

**Outcomes that are not errors.** A request the platform understood and declined, or needs more information
for, is a successful HTTP exchange: `200` with `status` = `refused` or `waiting_input`. HTTP 4xx/5xx is for
failures of the exchange itself.

### 4.2 Error catalogue

`ErrorCategory` = `validation | authentication | authorization | policy | not_found | conflict | rate_limited |
budget | timeout | upstream | schema | business_rule | unavailable | cancelled | internal`.

| Code | HTTP | Category | Retryable | Meaning |
|---|---|---|---|---|
| `request.invalid` | 422 | validation | no | Body or parameters failed validation |
| `request.too_large` | 413 | validation | no | Body exceeds the size limit |
| `auth.missing_token` | 401 | authentication | no | No bearer token |
| `auth.invalid_token` | 401 | authentication | no | Signature, issuer, audience or expiry check failed |
| `auth.tenant_unresolved` | 403 | authentication | no | Token carries no usable tenant, or more than one |
| `auth.tenant_suspended` | 403 | authorization | no | Tenant is not `active` |
| `policy.denied` | 403 | policy | no | The policy decision point said no |
| `policy.unavailable` | 503 | unavailable | yes | The policy decision point could not be reached — **fail closed** |
| `resource.not_found` | 404 | not_found | no | Unknown id **or** an id that belongs to another tenant (indistinguishable on purpose) |
| `conflict.idempotency_mismatch` | 409 | conflict | no | Same idempotency key, different payload |
| `conflict.state` | 409 | conflict | no | The resource is not in a state that allows this operation |
| `rate_limit.exceeded` | 429 | rate_limited | yes | Per-user or per-tenant request rate exceeded |
| `budget.exhausted` | 429 | budget | no | Tenant cost budget or per-request execution budget exhausted |
| `capability.not_found` | 404 | not_found | no | No such capability for this tenant |
| `capability.unavailable` | 409 | conflict | no | Capability exists but is not enabled or not active |
| `capability.revoked` | 409 | conflict | no | A pinned version was retired or suspended mid-flight |
| `tool.not_registered` | 500 | internal | no | A capability points at a tool that is not in the registry |
| `tool.input_invalid` | 422 | validation | no | Arguments failed the tool's input schema |
| `tool.output_invalid` | 502 | schema | no | The tool returned data that failed its output schema |
| `tool.entity_not_found` | 404 | business_rule | no | The tool could not find the referenced business entity |
| `tool.business_rule` | 409 | business_rule | no | The system of record rejected the operation |
| `tool.timeout` | 504 | timeout | yes | The tool exceeded its timeout |
| `tool.upstream_unavailable` | 503 | unavailable | yes | Connection failure or 5xx from the upstream |
| `tool.upstream_error` | 502 | upstream | no | Upstream answered with a non-retryable error |
| `tool.rate_limited` | 429 | rate_limited | yes | Upstream or platform tool rate limit |
| `tool.egress_denied` | 403 | policy | no | The tool tried to reach a host outside its allow-list |
| `approval.required` | 202 | policy | no | Execution is paused for approval (carried in results, not as an HTTP error) |
| `approval.mismatch` | 409 | conflict | no | The approved payload hash does not match the action about to run |
| `approval.expired` | 409 | conflict | no | The approval window closed |
| `approval.rejected` | 409 | policy | no | An approver rejected the action |
| `approval.self_approval` | 403 | policy | no | The requester tried to approve their own action |
| `approval.not_authorized` | 403 | authorization | no | The caller is not an eligible approver |
| `workflow.deadline_exceeded` | 504 | timeout | no | The workflow passed its deadline |
| `workflow.cancelled` | 409 | cancelled | no | The workflow was cancelled |
| `workflow.durable_engine_unavailable` | 503 | unavailable | yes | The request needs durable execution and no engine is configured or reachable |
| `model.unavailable` | 502 | upstream | yes | The model gateway or provider failed |
| `model.rate_limited` | 429 | rate_limited | yes | The model gateway throttled the call |
| `model.policy_violation` | 403 | policy | no | No permitted model profile for this data classification or residency |
| `model.output_invalid` | 502 | schema | no | Structured output failed validation after the bounded repair attempt |
| `knowledge.unavailable` | 503 | unavailable | yes | The knowledge provider could not be reached |
| `guard.blocked` | 422 | policy | no | An input or output guard blocked the content |
| `plan.*` | — | validation | no | Plan validation failures, §9.3. Never returned as an HTTP error; they drive plan revision or a refusal. |
| `internal.error` | 500 | internal | no | Unexpected failure. The body carries only the request id. |

Python: `aep.common.errors.PlatformError(code, message, *, details=None, cause=None)` is the base exception; the
catalogue is a dict `ERROR_CATALOGUE: dict[str, ErrorSpec]` so the HTTP status, category and retryable flag have
exactly one home. Raising a code that is not in the catalogue is a programming error and fails a unit test
(`test_every_raised_code_is_catalogued`).

---

## 5. Runtime API

Base path `/v1`. Every endpoint except the health probes requires `Authorization: Bearer <access token>`.

Common request headers:

| Header | Use |
|---|---|
| `Authorization` | Bearer token from the identity provider |
| `Idempotency-Key` | Optional, ≤ 128 visible ASCII characters. Makes `POST` safe to retry. |
| `Accept-Language` | Fallback for `locale` |
| `traceparent` | W3C trace context; continued if present |

Common response headers: `X-Request-Id` (the platform request id), `traceparent`.

### 5.1 `POST /v1/requests`

Submit a request. Either natural language (`input.text`) or a direct structured invocation (`invoke`).

```json
{
  "conversation_id": "conv_01JE7T…",
  "input": { "text": "What is the weather in Hanoi today?" },
  "invoke": null,
  "mode": "auto",
  "locale": "en",
  "timezone": "Asia/Ho_Chi_Minh",
  "channel": "portal",
  "client_context": {}
}
```

| Field | Type | Rules |
|---|---|---|
| `conversation_id` | string \| null | Must belong to the caller. Null creates a new conversation. |
| `input.text` | string | 1–4000 characters after trimming. Required unless `invoke` is set. |
| `invoke` | object \| null | `{ "capability_id": "...", "arguments": { ... } }`. Skips intent classification; **does not** skip routing, policy, approval or validation. |
| `mode` | `auto` \| `async` | `auto`: answer inline when the selected engine is the inline one (05 §6.5), otherwise `202`. `async`: always `202`; it needs the durable engine, and without one the request fails with `workflow.durable_engine_unavailable`. |
| `options.route_only` | bool, default `false` | Classify and route, then stop: the result has `status = completed`, a full `routing` object and no `output`. Nothing is executed. Used by routing evaluations and for debugging. |
| `options.plan_only` | bool, default `false` | Classify, route, build the plan (compile the workflow, call the planner, or assemble the parts of a compound request), validate it, then stop: the result has `status = completed`, `routing`, a `plan` object (§5.2) and no `output`. Nothing is executed and no approval is created. For a request that routes to a single read it behaves as `route_only`. Used by planner evaluations and by channels that show a workflow before it is started. |
| `locale`, `timezone` | string | Optional. Resolution order: body → `Accept-Language` → user preference → tenant default. |
| `channel` | enum | Defaults to `api`. |
| `client_context` | object | ≤ 4 KiB. Opaque to the platform, echoed in events. Never used for authorization. |

Responses:

- `200 OK` — a `RequestResult` whose `status` is `completed`, `waiting_input` or `refused`.
- `202 Accepted` — `{ "request_id", "status", "status_url", "events_url" }` with a `Location` header.
- `4xx` / `5xx` — Problem Details (§4).

### 5.2 `RequestResult`

```json
{
  "request_id": "req_01JE7T2K9Q4M8XW3V5C6B7N8P9",
  "conversation_id": "conv_01JE7T2K7H…",
  "status": "completed",
  "routing": {
    "intent": "weather.current_conditions",
    "intent_confidence": 0.95,
    "entities": { "location": { "value": "hanoi", "raw": "Hanoi", "type": "sample.location" },
                  "date_expression": { "value": "2026-12-06", "raw": "today", "type": "platform.date_expression" } },
    "capability": "weather.current.read",
    "capability_version": "1.0.0",
    "execution_mode": "direct_tool",
    "planner_required": false,
    "approval_required": false,
    "reason_codes": ["single_capability", "read_only"]
  },
  "output": {
    "text": "Hanoi is 24°C and cloudy. Data updated at 09:00.",
    "data": { "location": "hanoi", "temperature_c": 24, "condition": "cloudy", "observed_at": "2026-12-06T02:00:00.000Z" },
    "interpretation": null,
    "citations": [],
    "artifacts": [],
    "warnings": []
  },
  "clarification": null,
  "approval": null,
  "workflow": null,
  "error": null,
  "usage": { "model_calls": 0, "tool_calls": 1, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "cost_usd": "0.000000", "latency_ms": 84 },
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "created_at": "2026-12-06T02:15:30.123Z",
  "completed_at": "2026-12-06T02:15:30.207Z"
}
```

`status` values: `received | running | waiting_input | waiting_approval | completed | failed | refused | cancelled | expired`.

| Field | Present when |
|---|---|
| `output` | `completed` |
| `clarification` | `waiting_input` — `{ "question", "missing": ["location"], "options": ["Hanoi", "Da Nang"] }` |
| `approval` | `waiting_approval` — `{ "approval_id", "status", "expires_at", "summary" }` |
| `workflow` | Any multi-step or durable execution — `{ "workflow_id", "status", "tasks": [ { "task_id", "capability_id", "title", "status" } ] }` |
| `plan` | `options.plan_only` — `{ "plan_id", "source", "tasks": [ { "task_id", "capability_id", "title", "depends_on", "input", "input_bindings" } ], "validation": { "valid", "issues", "approvals_required", "estimated" } }`; `input` is redacted as it would be in `task_runs` |
| `error` | `failed`, `refused`, `expired` — an `ErrorInfo` (§3.8) |

`citations[]`: `{ "source_id", "document_id", "title", "uri", "version", "chunk_id", "snippet" }`.

`artifacts[]`: `{ "kind": "table" | "json", "title", "capability_id", "output_ref", "data" }` — tool results shown
to the user as they were returned, never re-typed by a model (05 §8).

`parts[]` (inside `output`, compound requests only — §8.7): one entry per part of the message, in order:
`{ "index", "text", "status", "reason", "intent", "capability", "output", "clarification", "error" }`. `status`
is `answered`, `failed`, `needs_input`, `deferred` or `refused`. `output` has the shape of a top-level `output`
without `parts` and is present for `answered`; `clarification` for `needs_input`; `error` for `failed` and
`refused`; `reason` (`own_request`, `depends_on_previous`, `too_many_parts`) for `deferred`. The top-level
`text` is the parts' texts joined by a template; the top-level `data`, `citations`, `artifacts` and
`interpretation` are empty, and `warnings` contains `compound_answer`. A channel renders `parts`, each with
its own citations, artifacts and interpretation.

`interpretation`: a one-line, human-readable statement of **what was executed** — for a metric answer, the
measures, grouping, filters and the resolved dates (§11.6). It is built deterministically by the tool that ran,
never written by a model: the renderer copies the top-level string `interpretation` from the tool output (direct
tool path) or from each cited evidence output (agent path, joined with a line break); `null` when no output has
one. It is stored with the assistant message (`messages.content_meta.interpretation`) and included in the
conversation history an agent with session memory receives, which is what makes "and for 90+ only?" resolvable.
For a retrieval answer it is the localised phrase `Searched for: "<question>"` when the query planner rewrote
the message (`RagAnswer.question`, §14.3–§14.4) and `null` when the message was searched as written. That is
the one interpretation a model writes: it is a search text, it passes the output guards, and showing it is how
a user catches a follow-up that was resolved to the wrong subject. For a planned request it is a numbered list,
one line per executed task in plan order, built by template: `<n>. <capability title>` followed by `: ` and
the task output's own `interpretation` when it has one, otherwise by up to three of the task's literal scalar
arguments in brackets (`name: value`, values cut at 40 characters). A skipped task is marked `(skipped)`
(05 §5.4).

`warnings[]`: machine-readable flags a channel should surface: `ungrounded_numbers`, `limit_exceeded` (an
agent answered on its last permitted step, 05 §8), `degraded_classification`, `content_removed`,
`partial_answer` (a retrieval answer with outcome `partial`, §14.4), `compound_answer`.

`routing.entities` values carry `value`, `raw`, `type` and, for entities resolved from a system of record,
`label` (the human-readable name). A channel should show the user how the request was understood — the intent's
title and the entity labels — and, when present, `output.interpretation`, next to the answer and not behind a
click.

### 5.3 `GET /v1/requests/{request_id}`

Returns the current `RequestResult`. Callers other than the request owner receive `404 resource.not_found`
unless policy grants `request.read` (auditors).

### 5.4 `GET /v1/requests/{request_id}/events`

Server-Sent Events stream of progress. One SSE message per event:

```
id: evt_01JE7T2M0V9W1X2Y3Z4A5B6C7D
event: task.status_changed
data: {"event_id":"evt_…","type":"task.status_changed","tenant_id":"acme","request_id":"req_…","occurred_at":"…","data":{"workflow_id":"wf_…","task_id":"task_q2","status":"succeeded"}}
```

Event types on this stream: `request.accepted`, `routing.decided`, `plan.validated`, `task.status_changed`,
`approval.requested`, `approval.decided`, `output.delta` (`{ "text": "…" }`), `request.completed`,
`request.failed`. The stream closes after a terminal event.

The SSE `id` is the event's `event_id`. Events are read from `runtime.outbox` in (`created_at`, `event_id`)
order, so `Last-Event-ID` resumes after that event. In the first release `output.delta` is emitted **once** per
request, carrying the complete rendered text; token-by-token streaming is a later addition that will not change
the event shape.

### 5.5 Conversations

| Method and path | Purpose | Notes |
|---|---|---|
| `POST /v1/conversations` | Create | Body `{ "title"?: str, "channel"?: enum }` → `201` `{ "conversation_id", … }` |
| `GET /v1/conversations` | List the caller's conversations | `?limit=20&cursor=` |
| `GET /v1/conversations/{id}` | Metadata + pending clarification | Owner only |
| `GET /v1/conversations/{id}/messages` | Messages, oldest first | `?limit=50&cursor=` |
| `DELETE /v1/conversations/{id}` | Delete the conversation and its messages now | `204`. Audit event `conversation.deleted`. |

### 5.6 Workflows

| Method and path | Purpose |
|---|---|
| `GET /v1/workflows/{workflow_id}` | Status and task list |
| `POST /v1/workflows/{workflow_id}/cancel` | Request cancellation. `202`. Idempotent. `409 conflict.state` if already terminal. Body `{ "reason": str }`. |

### 5.7 Approvals

| Method and path | Purpose |
|---|---|
| `GET /v1/approvals?status=pending&scope=mine\|assigned` | `mine`: requested by the caller. `assigned`: the caller is an eligible approver. |
| `GET /v1/approvals/{approval_id}` | The structured approval record (§13.2) |
| `POST /v1/approvals/{approval_id}/decision` | Approve or reject |

Decision body:

```json
{ "decision": "approve", "comment": "Checked against PO budget.", "payload_hash": "9f2c…e1" }
```

`payload_hash` is **required** and must equal the stored hash. It proves the approver decided on the payload
that was displayed. Responses: `200` with the updated approval; `409 approval.mismatch`; `409 approval.expired`;
`403 approval.self_approval`; `403 approval.not_authorized`; `409 conflict.state` when already decided.

### 5.8 The caller and their preferences

`GET /v1/me` returns the caller as the platform sees them — `{ "subject_id", "tenant_id", "username", "roles",
"permissions" }` — so a channel can show or hide features. It is a convenience; the server enforces regardless.

`GET /v1/me/preferences`, `PUT /v1/me/preferences/{key}` (body `{ "value": <json> }`),
`DELETE /v1/me/preferences/{key}`, `DELETE /v1/me/preferences`. Allowed keys are a fixed list in
`aep.memory.preferences.ALLOWED_KEYS` (`locale`, `timezone`, `response.verbosity`, `units.temperature`);
unknown keys are `422`.

### 5.9 Feedback

`PUT /v1/requests/{request_id}/feedback` — the request's owner rates the outcome. Body:

```json
{ "rating": "down", "reason": "wrong_understanding", "comment": "I asked about one case, not a list" }
```

`rating`: `up | down`. `reason` (optional): `wrong_understanding | wrong_answer | incomplete | too_slow | other`.
`comment` (optional): at most 500 characters. `204` on success; a second call replaces the first. `404` for a
request that is not the caller's. Audit event `request.feedback` records the rating and reason, never the
comment. Stored in `runtime.request_feedback` (03 §11).

---

## 6. Control-plane API

All paths under `/v1`. The permission column is the platform permission checked by policy (§12).

| Method and path | Permission | Purpose |
|---|---|---|
| `GET /v1/capabilities` | authenticated | Capabilities the **caller** may invoke in the caller's tenant. Filters: `domain`, `tag`, `q`. |
| `GET /v1/capabilities/{capability_id}` | authenticated | One capability with its input and output schemas |
| `GET /v1/agents` | authenticated | Agents available to the caller's tenant |
| `POST /v1/registry/validate` | `platform.registry.submit` | Validate a manifest or a pack bundle. Never persists. |
| `POST /v1/registry/releases` | `platform.registry.submit` | Submit a pack release (multipart: bundle `.tar.gz` + optional `.sig`) |
| `GET /v1/registry/releases/{release_id}` | `platform.registry.read` | Release state, validation report, transition history |
| `POST /v1/registry/releases/{release_id}/transitions` | see 08 §9 | Move the lifecycle: `{ "to": "approved", "comment": "…" }` |
| `GET /v1/admin/tenants` · `POST /v1/admin/tenants` | `platform.tenant.admin` | List and provision tenants |
| `PUT /v1/admin/tenants/{tenant_id}/packs/{pack_id}` | `platform.tenant.admin` | `{ "enabled": bool, "config": {…} }` |
| `PUT /v1/admin/tenants/{tenant_id}/role-bindings` | `platform.tenant.admin` | Replace tenant-admin-sourced bindings |
| `GET /v1/admin/audit-events` | `platform.audit.read` | Filter by `event_type`, `request_id`, `outcome`, time range; cursor by `seq`. Tenant-scoped. |
| `GET /v1/admin/usage` | `platform.tenant.admin` or `platform.audit.read` | `?from=&to=&group_by=capability\|profile\|day` → requests, calls, tokens and cost from `usage_daily`. Tenant-scoped. |
| `GET /v1/admin/understanding/reviews` | `platform.understanding.review` | The review queue (06 §6.5). Filters: `status=open\|labelled\|dismissed`, `reason`, `pack`; ordered by `occurrences` descending; cursor. Each item: `{ "review_id", "text", "locale", "reasons", "occurrences", "nearest_intent", "nearest_similarity", "routed_intent", "status", "label" }`. `text` is redacted and is `null` once the request's text has expired. `403` when the tenant has not enabled review. |
| `POST /v1/admin/understanding/reviews/{review_id}/label` | `platform.understanding.review` | `{ "expected_intent": "<intent id>" \| "none", "note"?: str }` or `{ "dismiss": true }` |
| `GET /v1/admin/knowledge/sources` · `PUT …/sources/{source_id}/documents` · `PUT …/documents/acl` · `POST …/documents/delete` · `GET …/documents/status` · `POST …/sources/{source_id}/sync` | `platform.knowledge.ingest` | The ingestion API for `push` knowledge sources: documents arrive with their permissions from the pipeline that owns the source. Bodies and rules in §14.6. Tenant-scoped. |
| `POST /v1/admin/kill-switch` | `platform.killswitch` | `{ "scope": "capability\|agent\|tool\|pack", "id": "…", "reason": "…" }` → sets status `suspended` and bumps the registry revision |

`GET /v1/capabilities` response item:

```json
{ "capability_id": "weather.current.read", "version": "1.0.0", "title": "Current weather",
  "description": "Retrieve current weather for a supported location", "domain": "sample",
  "execution_type": "tool", "risk_tier": "R0", "side_effect": false, "tags": ["weather"],
  "input_schema": { }, "output_schema": { } }
```

Discovery returns only what the caller is authorised for. A capability the caller cannot use is absent from the
list and `404` by id — never `403`, which would confirm it exists.

---

## 7. Operations API

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /v1/health/live` | none | `200 {"status":"ok"}` whenever the process is serving |
| `GET /v1/health/ready` | none | `200` when Postgres, the policy decision point and the registry cache are usable; else `503` with a per-dependency report. Never includes connection strings or exception messages — class names only. |
| `GET /metrics` | internal listener only (`AEP_METRICS_PORT`, default 9464) | Prometheus exposition |
| `GET /v1/traces/{trace_id}` | `platform.audit.read` or request owner | `{ "trace_id", "request_id", "backend_url", "routing": {…}, "spans_summary": […] }` |
| `GET /v1/.well-known/jwks.json` | none | Public keys for transaction tokens (§18) |

---

## 8. Intent and routing

Module `aep.intent` and `aep.routing`. Design rationale and algorithms: 05-runtime-design §3–§4.

### 8.1 `IntentResult`

```python
class EntityValue(BaseModel):
    type: str                             # entity type id, e.g. 'sample.location'
    value: JsonValue                      # normalised value, e.g. 'hanoi'
    raw: str                              # the text span it came from
    label: str | None = None              # human-readable name, set for lookup entities
    confidence: float = 1.0

class EntityOption(BaseModel):
    value: JsonValue
    label: str

class IntentCandidate(BaseModel):
    intent_id: str
    confidence: float                     # 0.0 – 1.0

class RequestPart(BaseModel):
    text: str                             # one request from the message, worded to stand alone; ≤ 300 characters
    depends_on_previous: bool = False     # it cannot be answered without the result of the part before it

class IntentResult(BaseModel):
    candidates: list[IntentCandidate]     # sorted by confidence descending; may be empty
    entities: dict[str, EntityValue]
    unresolved_mentions: dict[str, str] = {}   # entity name -> raw text not (yet) normalised
    ambiguous_mentions: dict[str, list[EntityOption]] = {}   # entity name -> matches (05 §3.3, §4.5)
    language: str                         # BCP 47 primary subtag, e.g. 'en'
    standalone_text: str | None = None    # the message reworded to stand without the conversation; ≤ 300 characters
    parts: list[RequestPart] = []         # two or more when the message makes separate requests; otherwise empty
    safety_flags: list[str] = []          # 'suspected_injection', 'disallowed_topic'
    classifier: str                       # 'rules' | 'example' | 'llm' | 'rules+llm'
    classifier_version: str
    degraded: bool = False                # the LLM classifier was unavailable
    fallback: bool = False                # the tenant's fallback intent was used
```

`standalone_text` and `parts` are set only when the model classifier ran (05 §3.4); the rules and the
similarity fast path leave them empty, which is why those paths are closed to a message that looks like
several requests (05 §3.5). They are model output: they pass the input guards, and they never supply an
entity value (§8.7).

`unresolved_mentions` holds two things that routing treats differently: text that an extractor rejected, and
text for a `lookup` entity that has not been looked up yet. `ambiguous_mentions` has two sources: the
extractor, when an entity that takes one value matches two or more different values in the message (05 §3.3 —
"in Hanoi and Da Nang" for a single `location`), and routing, when a `lookup` search returns several records
(05 §4.5). Either way the user is asked which one; a second value is never dropped silently.

`IntentClassifier` protocol: `async def classify(self, text: str, ctx: RequestContext, candidates: list[IntentSpec], *, allow_parts: bool = True) -> IntentResult`.
`allow_parts=False` is how one part of a compound request is classified (§8.7): the conversation window is
not consulted, the compound hint is skipped, and any parts the model returns are dropped.
`candidates` is the tenant's enabled intents — a classifier cannot return an id outside that list.

### 8.2 Thresholds

Constants in `aep.routing.thresholds` (the first three) and `aep.intent.thresholds` (the similarity
constants), overridable per environment, versioned as `DECISION_TABLE_VERSION`.

| Name | Value | Meaning |
|---|---|---|
| `T_HIGH` | 0.80 | At or above: the intent is accepted |
| `T_LOW` | 0.50 | Below: the intent is treated as unknown |
| `MARGIN` | 0.15 | If top-1 minus top-2 is smaller and top-1 < 0.95, the request is ambiguous |
| `S_ACCEPT` | 0.92 | Similarity of the nearest example at or above which a unanimous match may be accepted without the model (only when the tenant enables it) |
| `S_SUPPORT` | 0.75 | Similarity at or above which a neighbouring example counts as evidence |
| `K_NEIGHBOURS` | 8 | Nearest examples retrieved per message |
| `MAX_MODEL_CANDIDATES` | 15 | Most intents shown to the classifier model |

`S_ACCEPT` and `S_SUPPORT` are cosine similarities and depend on the embedding model behind
`embedding-default`; the values above are starting points to be confirmed with the intent suites (06 §6.2).

### 8.3 `RoutingSignals` and `RoutingDecision`

```python
class CandidateCapability(BaseModel):
    capability_id: str
    version: str
    execution_type: Literal["tool", "retrieval", "agent", "workflow"]
    score: float
    authorized: bool
    deny_reasons: list[str] = []
    side_effect: bool
    risk_tier: Literal["R0", "R1", "R2", "R3", "R4"]
    approval_required: bool               # from the policy pre-evaluation
    missing_inputs: list[str] = []        # required inputs with no entity and no default

class RoutingSignals(BaseModel):
    intent: IntentResult
    candidates: list[CandidateCapability]
    strategy: Literal["single", "plan"]   # from the intent manifest; 'plan' sends the request to the planner
    planning_enabled: bool
    required_entities_missing: list[str] = []   # plan intents: required entities with no value (missing, unresolved or ambiguous)

class Clarification(BaseModel):
    question: str
    missing: list[str] = []
    options: list[str] = []

class PartRouting(BaseModel):                # one part of a compound request (§8.7)
    index: int                            # 1-based position in the message
    text: str
    status: Literal["run", "needs_input", "deferred", "refused"]
    reason: Literal["own_request", "depends_on_previous", "too_many_parts"] | None = None   # deferred only
    decision: "RoutingDecision | None" = None   # the part's own decision; None when it was not routed

class RoutingDecision(BaseModel):
    execution_mode: Literal["direct_tool", "retrieval", "single_agent", "workflow",
                            "planned_multi_step", "compound", "clarify", "refuse_or_escalate"]
    intent: str | None
    intent_confidence: float
    entities: dict[str, EntityValue]
    capability: str | None
    capability_version: str | None
    candidates: list[CandidateCapability]
    planner_required: bool
    approval_required: bool
    reason_codes: list[str]
    clarification: Clarification | None = None
    refusal: ErrorInfo | None = None
    parts: list[PartRouting] = []         # compound, and the one-at-a-time clarification of §8.7
    decision_table_version: str
```

### 8.4 Execution-mode decision table

Evaluated top to bottom; the first matching row wins. Implemented as data plus one pure function
`select_execution_mode(signals: RoutingSignals) -> RoutingDecision` — no I/O, no model call.

| # | Condition | Mode | Reason codes |
|---|---|---|---|
| 1 | `safety_flags` contains a blocking flag | `refuse_or_escalate` (`guard.blocked`) | `safety_block` |
| 2 | No intent candidate, or top-1 confidence < `T_LOW` | `refuse_or_escalate` (`capability.not_found`, user-facing "unsupported") | `unknown_intent` |
| 3 | Top-1 in [`T_LOW`, `T_HIGH`), or the margin rule in §8.2 fires | `clarify` — ask which of the top candidates is meant | `ambiguous_intent` |
| 4 | Intent accepted but it has no enabled capability for this tenant | `refuse_or_escalate` (`capability.unavailable`) | `no_capability` |
| 5 | Every candidate has `authorized = false` | `refuse_or_escalate` (`policy.denied`) | `unauthorized` |
| 6 | `strategy = single` and the chosen capability has `missing_inputs`, `unresolved_mentions` or `ambiguous_mentions`; or `strategy = plan` and `required_entities_missing` is not empty | `clarify` — one question naming the missing input; an ambiguous mention lists its matches as options | `missing_input` |
| 7 | `strategy = single`, `execution_type = tool`, `side_effect = false`, `approval_required = false` | `direct_tool` | `single_capability`, `read_only` |
| 8 | `strategy = single`, `execution_type = tool`, and (`side_effect` or `approval_required`) | `workflow` (built-in governed-action workflow) | `single_capability`, `governed_action` |
| 9 | `strategy = single`, `execution_type = retrieval` | `retrieval` | `single_capability`, `knowledge` |
| 10 | `strategy = single`, `execution_type = agent` | `single_agent` | `single_capability`, `agent` |
| 11 | `strategy = single`, `execution_type = workflow` | `workflow` | `single_capability`, `workflow` |
| 12 | `strategy = plan` and `planning_enabled` | `planned_multi_step` | `plan_intent` |
| 13 | Row 12's condition with `planning_enabled = false` | `refuse_or_escalate` (`capability.unavailable`) | `planning_disabled` |

The routing service may append two further reason codes to whatever row matched: `fallback_intent` (the
tenant's fallback intent was used) and `entity_lookup_failed` (a `lookup` entity could not be searched).

Chosen capability for rows 6–11: the highest-scoring `authorized` candidate. For row 12 `capability` is
`null` and the authorised candidates are the planner's catalogue (§9.1).

How sure the classifier is and how many steps a request needs are independent (spec §4.2): rows 2–3 use only
confidence; the number of steps comes from what was declared — the intent's `strategy` — or from the message
holding several requests (§8.7), never from a confidence score. A request is not sent to the planner because
it looked complex; the planner runs only for an intent a pack author declared as `strategy: plan`, over that
intent's own capabilities ([ADR-021](../decisions/ADR-021-multi-step-requests.md)).

### 8.5 `PendingClarification`

Stored in `conversations.pending_clarification` when a request ends in `waiting_input`.

```json
{ "request_id": "req_…", "intent": "weather.current_conditions", "capability": "weather.current.read",
  "entities": { }, "missing": ["location"],
  "options": { "location": [ { "value": "hanoi", "label": "Hanoi" } ] },
  "asked_at": "…", "expires_at": "…" }
```

It expires after 10 minutes. On the next message in the same conversation the context builder first matches the
reply against the stored `options` of each missing entity — a folded label, or a 1-based position — and then
runs entity extraction for the `missing` types only. If all are filled the original intent proceeds with merged
entities, otherwise the new message is classified from scratch and the pending state is cleared. `options` is
present only for entities whose question offered choices.

### 8.6 `EntityResolver`

Defined in `aep.common.ports`; used by routing to resolve `lookup` entities (05 §4.5).

```python
class Resolved(BaseModel):
    value: JsonValue
    label: str

class Ambiguous(BaseModel):
    options: list[EntityOption]           # 2 .. maxOptions

class NotFound(BaseModel):
    failed: bool = False                  # True when the lookup itself failed (denied, timeout, error)

class EntityResolver(Protocol):
    async def resolve(self, entity_type: EntityTypeSpec, raw: str, ctx: RequestContext
                      ) -> Resolved | Ambiguous | NotFound: ...
```

Implementations: `NullEntityResolver` (always `NotFound`), `CapabilityEntityResolver` (through the
`CapabilityCaller` port, as the caller).

### 8.7 Compound requests

A message whose `IntentResult.parts` has two or more entries holds several requests. The decision table is
not applied to the message as a whole (except row 1, which is); it is applied to each part. Algorithm and
rationale: 05 §4.6.

1. Only the first `AEP_COMPOUND_MAX_PARTS` (3) parts are routed. Later ones are `deferred` with
   `too_many_parts`. A part with `depends_on_previous` is `deferred` with that reason and is not routed.
2. Every other part is classified, resolved and given a decision exactly as a message of its own would be
   (no conversation history, and parts returned for a part are ignored), then mapped:

   | The part's `execution_mode` | `PartRouting.status` |
   |---|---|
   | `direct_tool`, `retrieval`, `single_agent` | `run` |
   | `clarify` | `needs_input` |
   | `workflow`, `planned_multi_step` | `deferred`, reason `own_request` |
   | `refuse_or_escalate` | `refused` |

3. **Part grounding.** A part's text is model output. An entity value extracted from it is kept only if the
   same extractor finds the same value in **the user's own words**: this message followed by the user
   messages among the turns the classifier was shown (05 §3.5) — never an assistant turn. A `lookup` mention
   is kept only if its folded text occurs there. A value that fails is dropped and its entity treated as not
   given.
4. Outcome:

   | Condition | Decision |
   |---|---|
   | Tenant setting `routing.compound_requests` is `ask`, or no part has status `run` | `clarify` with the template `clarify.one_at_a_time`, `options` = the part texts, `missing = []`, `parts` filled. No pending clarification is stored: each option is a complete request the user can send. Reason code `compound_request`. |
   | Otherwise | `execution_mode = "compound"`, `parts` filled, reason code `compound_request` |

   In both cases the fields that describe a single request are empty: `intent = null`, `capability = null`,
   `capability_version = null`, `intent_confidence = 0.0`, `entities = {}`, `candidates = []`,
   `planner_required = false`, `approval_required = false`. Each part's own values are in its `decision`.

5. A compound decision executes as a platform-built plan (`source = compound`, §9.2): one task `part_<index>`
   per `run` part, with the arguments the direct path would have used, `optional = true`, no dependencies.
   The first `needs_input` part whose own decision names a capability (a missing or ambiguous value, row 6)
   is stored as the conversation's `PendingClarification` (§8.5) so the user's reply continues it as an
   ordinary request. A part that asks which intent was meant (row 3) is shown but not stored; the reply to it
   is classified afresh.
6. The result is `RequestResult.output.parts` (§5.2). Request `status` follows the workflow: `completed` when
   it completed, whatever the individual parts did.

Nothing with a side effect runs inside a compound request, and a part's refusal is the text a single request
would have received.

---

## 9. Planner

Module `aep.planning`. The planner proposes; it never authorises and never executes.

### 9.1 `PlannerInput`

```python
class PlannerCapability(BaseModel):
    capability_id: str
    version: str
    title: str
    description: str
    input_schema: dict                    # resolved JSON Schema
    output_schema: dict
    free_text_inputs: list[str] = []      # inputs the planner may write itself: `planning.freeTextInputs` (08 §4),
                                          # plus `question` for every retrieval capability

class PlannerConstraints(BaseModel):
    max_tasks: int
    max_parallel_tasks: int
    max_agent_hops: int
    max_runtime_seconds: int

class PlanExample(BaseModel):             # from the intent manifest (08 §8.1)
    request: str
    entities: dict[str, JsonValue]        # entity name -> normalised value
    tasks: list[PlanTask]

class PlannerInput(BaseModel):
    request_id: str
    tenant_id: str
    user_goal: str                        # IntentResult.standalone_text when set, else the message
    locale: str
    entities: dict[str, EntityValue]      # the intent's entities found in the user's own words (below)
    candidate_capabilities: list[PlannerCapability]   # the intent's capabilities: enabled, authorised, read-only
    examples: list[PlanExample] = []                  # at most 3
    constraints: PlannerConstraints
    previous_errors: list[PlanIssue] = []             # set on a revision attempt
```

The planner receives no conversation history, no user identity beyond `tenant_id`, and no data. It gets the
goal, the values found in the request and the catalogue of candidates — the minimum it needs (context
minimisation). The catalogue is the accepted intent's `capabilities` that are enabled for the tenant and
authorised for the caller; rule S19 (08 §12) guarantees they are read-only, tier R0 or R1 and not workflows,
and the validator enforces it again (§9.3 checks 3 and 12).

`entities` holds the values of the intent's entities found in **the user's own words** — the message, and for
an entity the message does not settle, the user messages among the turns the classifier was shown (05 §5.1).
That is how a follow-up ("and against Q1?") can be planned: the earlier periods are still values the user
gave. The stand-alone wording in `user_goal` tells the planner which of them are meant; it is model output
and is never itself a source of a value. The planner is never called with results in hand:
a plan is fixed before its first task runs and is not revised afterwards.

### 9.2 `Plan`

```python
class InputBinding(BaseModel):
    task_id: str                          # the producing task
    path: str = "$"                       # dotted path into that task's output: '$', '$.total', '$.rows[0].team'

class PlanTask(BaseModel):
    task_id: str
    capability_id: str
    capability_version: str | None = None # filled by the validator if the planner omitted it
    input: dict[str, JsonValue] = {}      # literal arguments
    input_bindings: dict[str, InputBinding] = {}   # argument name -> output of an earlier task
    depends_on: list[str] = []
    optional: bool = False                # a failed optional task does not fail the workflow
    when: Condition | None = None         # only in workflow-manifest plans; planners may not emit it
    poll: PollSpec | None = None          # only in workflow-manifest plans; see below
    compensation: CompensationSpec | None = None   # only in workflow-manifest plans; 05 §6.6

class CompensationSpec(BaseModel):
    """How to undo a side-effecting task if the workflow fails after it succeeded."""
    capability_id: str
    input: dict[str, JsonValue] = {}
    input_bindings: dict[str, InputBinding] = {}   # may bind to the compensated task's own output

class PollSpec(BaseModel):
    """Re-run a read-only task until its own output satisfies `until` — for waiting on an external job."""
    until: Condition                      # evaluated against this task's output
    interval_seconds: int = 10            # 5 – 600
    timeout_seconds: int = 900            # 10 – 86400; at most 500 polls (timeout ÷ interval)

class Plan(BaseModel):
    plan_id: str
    plan_version: Literal["1"] = "1"
    goal: str
    execution_mode: Literal["planned_multi_step", "workflow", "direct", "compound"]
    tasks: list[PlanTask]                 # a planner may return none: it declines (§9.3)
    output_bindings: dict[str, InputBinding] = {}   # only in workflow-manifest plans: the workflow's `output` map
    completion_criteria: list[str] = []
    reasoning_summary: str = ""           # ≤ 500 characters, auditable; never chain-of-thought
```

Where a plan came from is not a field of the plan — a model must not be able to claim it. It is the `source`
column of `runtime.plans` (`planner | workflow_manifest | direct | compound`) and is passed to the validator
separately. `direct` is a one-task plan the platform builds itself for a single governed action (§8.4 row 8);
`compound` is the plan it builds from the runnable parts of a compound request (§8.7).

**The result of a plan** is, in order of precedence: the object built from `output_bindings` when present;
otherwise the output of its single leaf task; otherwise an object `{ task_id: output }` over its leaf tasks
(tasks nothing depends on). Skipped and failed optional leaves are omitted.

Rules:

- Every key in `input_bindings` is an argument name; the same name must not also appear in `input`.
- A task implicitly depends on every task named in its `input_bindings`; the validator adds any that are missing from `depends_on`.
- Path grammar: `$` then zero or more `.name` or `[index]` segments. No wildcards, no filters, no expressions.
- `Condition` (workflow manifests only): `{ "path": InputBinding, "op": "equals|not_equals|in|exists|gt|lt", "value": <json> }`.

A manifest-defined workflow compiles to exactly this `Plan` shape with `source = workflow_manifest`. There is
one execution model for human-authored and model-authored plans (ADR-016).

### 9.3 Plan validation

`PlanValidator.validate(plan, ctx, *, source, grounding=None) -> PlanValidationReport`, where `source` is
`planner | workflow_manifest | direct | compound`. The validator holds the registry snapshot and the policy
decision point. `grounding` is required for `planner` and unused otherwise:

```python
class PlanGrounding(BaseModel):
    offered: frozenset[str]               # capability ids given to the planner
    user_text: str                        # the user's own words: the message and the user turns the classifier
                                          # was shown — not PlannerInput.user_goal, which a model may have reworded
    entities: dict[str, JsonValue]        # entity name -> normalised value (PlannerInput.entities)
```

```python
class PlanIssue(BaseModel):
    code: str
    task_id: str | None = None
    message: str
    details: dict[str, JsonValue] = {}

class PlanValidationReport(BaseModel):
    valid: bool
    issues: list[PlanIssue]
    resolved_versions: dict[str, str]     # task_id -> capability version
    approvals_required: list[str]         # task ids that will pause for approval
    estimated: dict[str, int]             # {'tasks': n, 'depth': n, 'max_parallel': n}
```

Checks, in order. All issues are collected (do not stop at the first) except that a schema failure short-circuits.

| # | Check | Issue code |
|---|---|---|
| 1 | Plan parses as `Plan`; `plan_version` is supported | `plan.schema_invalid` |
| 2 | Task ids are unique and match the task-id pattern | `plan.schema_invalid` |
| 3 | Every `capability_id` exists in the registry; for a `planner` plan it is also in `grounding.offered` (`details.reason = "not_offered"` otherwise) | `plan.unknown_capability` |
| 4 | The capability is active (or deprecated and pinned) and enabled for the tenant, and is not of execution type `workflow` (a workflow is started from a request, never nested inside a plan — 05 §7) | `plan.capability_not_available` |
| 5 | Policy pre-check `capability.invoke` allows the subject for each task | `plan.unauthorized_task` |
| 6 | Every `depends_on` and binding `task_id` refers to a task in the plan | `plan.unknown_task_ref` |
| 7 | The dependency graph is acyclic (Kahn's algorithm) | `plan.cycle` |
| 8 | Literal `input` values validate against the capability input schema with bound arguments, and arguments the capability's `inputDefaults` cover, treated as present | `plan.input_invalid` |
| 9 | Each binding `path` — in `input_bindings`, `output_bindings`, conditions and compensations — resolves against the producing capability's output schema. A binding may not reference an `optional` task, whose output may never exist | `plan.binding_invalid` |
| 10 | Task count ≤ `max_tasks`; longest path ≤ `max_agent_hops`×2; widest level ≤ `max_parallel_tasks`×4 | `plan.budget_exceeded` |
| 11 | Every side-effecting task's capability declares `idempotent: true` or a compensation | `plan.side_effect_without_idempotency` |
| 12 | A `planner` or `compound` plan contains no `when`, `poll`, `compensation` or `output_bindings` and no side-effecting task (`details.reason = "side_effect_in_model_plan"`); a `planner` plan also has no task above tier R1; in any plan, no task has risk tier R4 and a task with `poll` is side-effect free | `plan.forbidden_content` |
| 13 | No string value in `input` looks like code, shell, SQL DDL/DML or a URL unless the target schema field has `format: uri` | `plan.forbidden_content` |
| 14 | Data flow respects classification: output of a `confidential`/`restricted` capability is not bound into a capability whose manifest lists a lower `maxInputClassification` | `plan.data_policy_violation` |
| 15 | `planner` plans only — **argument grounding**: every literal leaf value in a task's `input` comes from the request (rules below) | `plan.ungrounded_argument` |

**Check 15.** For each top-level argument `a` of a task and each leaf value `v` under it (objects and arrays
are walked), `v` is grounded when any of these holds:

| Rule | Condition |
|---|---|
| Free text | `a` is one of the capability's free-text inputs — its `planning.freeTextInputs`, and `question` for any retrieval capability — and `v` is a string of at most 500 characters (check 13 still scans it) |
| Closed list | The schema node of the leaf declares `enum` or `const` (check 8 has already tested membership), or `v` is a boolean or `null` |
| From the request | `v` equals a value in `grounding.entities`: an entity's value, an item of a list value, or a scalar inside an object value such as a date range. Strings are compared after folding (05 §3.1), numbers by value |
| Default | `v` equals the schema `default` of the leaf, or a literal `inputDefaults` entry for `a`. A `$ctx.…` default is not a value a planner may write: it leaves the argument out and the platform fills it at preflight (05 §7) |
| Number in the request | `v` is a number whose plain decimal form occurs as a whole number token in `grounding.user_text` |

Otherwise the issue is raised with `details = { "argument": a }`. The planner arranges values; it does not
supply them.

**Declining.** A `planner` plan with no tasks is not an error of form: the planner is saying the offered
capabilities cannot meet the goal. The validator returns the single issue `plan.not_possible`; the request
ends `refused` with that code and the template `refuse.plan_not_possible`, which lists the titles of the
intent's capabilities. No revision is attempted.

Any other rejected planner plan triggers at most **2** revision attempts (`previous_errors` set). After that
the request ends `refused` with `plan.schema_invalid`'s user-facing message. An invalid plan is never executed,
in part or in whole, and the validator never repairs one.

---

## 10. Orchestration

Module `aep.orchestration`. The core is pure and deterministic; engines perform I/O.

### 10.1 Statuses

Task: `pending | ready | running | waiting_approval | succeeded | failed | retry_scheduled | cancelled | skipped`.
Terminal: `succeeded`, `failed`, `cancelled`, `skipped`.

Workflow: `created | validating | running | waiting_input | waiting_approval | completed | failed | cancelled | expired`.
Terminal: `completed`, `failed`, `cancelled`, `expired`.

### 10.2 Task transitions

Any transition not in this table raises `IllegalTransition` and is a bug.

| From | Event | To | Side notes |
|---|---|---|---|
| `pending` | all dependencies `succeeded` | `ready` | |
| `pending` | a non-optional dependency is `failed`, `cancelled` or `skipped` | `skipped` | |
| `ready` | preflight finds `when` false | `skipped` | The engine evaluates the condition against stored outputs during preflight and reports `PreflightSkipped`; the core never reads an output. Dependents skip too (previous row). |
| `ready` | preflight passed | `running` | `attempt += 1` |
| `ready` | preflight needs approval | `waiting_approval` | |
| `ready` | preflight failed | `failed` | Never retried (validation or authorization failure) |
| `waiting_approval` | approved | `ready` | Preflight runs again and re-checks policy with the approval |
| `waiting_approval` | rejected | `failed` | `approval.rejected` |
| `waiting_approval` | approval expired | `failed` | `approval.expired` |
| `running` | succeeded | `succeeded` | |
| `running` | succeeded, task has `poll`, `until` is false, poll time remains | `retry_scheduled` | Delay = `interval_seconds`; does not consume a retry attempt. A polling task must be side-effect free. |
| `running` | succeeded, task has `poll`, `until` is false, poll time exhausted | `failed` | `tool.timeout` |
| `running` | failed, error retryable, attempts remain | `retry_scheduled` | |
| `running` | failed, otherwise | `failed` | |
| `retry_scheduled` | retry due | `ready` | |
| `pending`, `ready`, `waiting_approval`, `retry_scheduled`, `running` | cancel | `cancelled` | A `running` task is cancelled co-operatively; its tool may already have had an effect |

### 10.3 Workflow transitions

| From | Event | To |
|---|---|---|
| `created` | start | `validating` |
| `validating` | plan valid | `running` |
| `validating` | plan invalid | `failed` |
| `running` | every task terminal and no non-optional task `failed` | `completed` |
| `running` | a non-optional task `failed` and no task is `running` or `retry_scheduled` | `failed` |
| `running` | nothing runnable and ≥ 1 task `waiting_approval` | `waiting_approval` |
| `waiting_approval` | an approval was decided | `running` |
| `running` | user input required | `waiting_input` |
| `waiting_input` | input provided | `running` |
| any non-terminal | cancel requested | `cancelled` (after running tasks acknowledge) |
| any non-terminal | `now ≥ deadline_at` | `expired` |

### 10.4 Core interface

```python
# aep/orchestration/core.py — no I/O, no clock, no randomness, no uuid.

class TaskMeta(BaseModel):                # facts about a task's capability that the core needs, resolved by the caller
    retry: RetryPolicy
    side_effect: bool
    idempotent: bool
    timeout_seconds: int

def initial_state(plan: Plan, *, workflow_id: str, budget: ExecutionBudget,
                  deadline_at: datetime, task_meta: dict[str, TaskMeta]) -> ExecutionState: ...

def apply(state: ExecutionState, event: Event, now: datetime) -> tuple[ExecutionState, list[Effect]]: ...
```

Events (inputs): `WorkflowStarted`, `PlanValidated(ok, error)`, `PreflightPassed(task_id, idempotency_key)`,
`PreflightSkipped(task_id)`, `PreflightNeedsApproval(task_id, approval_spec)`, `PreflightFailed(task_id, error)`,
`ApprovalCreated(task_id, approval_id)`, `ApprovalDecided(task_id, decision)`, `ApprovalExpired(task_id)`,
`TaskSucceeded(task_id, output_ref, poll_satisfied, usage, tainted, taint_sources)`,
`TaskFailed(task_id, error, jitter_u, usage)`, `RetryDue(task_id)`,
`CancelRequested(reason)`, `TaskCancelled(task_id)`, `DeadlineReached`.

`usage` is the `UsageSummary` delta of that attempt; the core adds it to `state.counters` and fails the next
release with `budget.exhausted` when a per-request limit is passed. `tainted` and `taint_sources` turn on
`state.taint`, which the engine hands to every later preflight (04 §7.4). `poll_satisfied` is `None` for a task
without `poll`; for a polling task the engine evaluates `until` against the output and reports the result, so
the core never reads an output.

Effects (outputs): `PreflightTask(task_id)`, `RequestApproval(task_id, approval_spec)`,
`ExecuteTask(task_id, attempt, idempotency_key)`, `ScheduleRetry(task_id, delay_ms)`,
`CancelTask(task_id)`, `PersistState`, `CompleteWorkflow(status, error)`.

The core releases at most `max_parallel_tasks − running` tasks at a time; the rest stay `ready`.
`jitter_u` is a number in [0, 1) supplied by the engine (`random.random()` inline, `workflow.random().random()`
under Temporal) so the core itself stays deterministic and replay-safe.

### 10.5 Retry policy

```python
class RetryPolicy(BaseModel):
    max_attempts: int = 1
    initial_interval_ms: int = 500
    backoff_coefficient: float = 2.0
    max_interval_ms: int = 8_000
    jitter: float = 0.2
    retry_on: frozenset[str] = frozenset()        # error codes

NAMED_POLICIES = {
    "none": RetryPolicy(),
    "transient-only": RetryPolicy(max_attempts=3,
        retry_on=frozenset({"tool.timeout", "tool.upstream_unavailable", "tool.rate_limited",
                            "model.unavailable", "model.rate_limited", "knowledge.unavailable"})),
}
```

Delay after failed attempt *n* (1-based):
`min(max_interval_ms, initial_interval_ms × backoff_coefficient^(n−1)) × (1 + jitter × (2 × jitter_u − 1))`.

Never retried, whatever the policy says: categories `validation`, `authentication`, `authorization`, `policy`,
`schema`, `business_rule`, `budget`. A non-idempotent side-effecting task is never retried automatically; it
fails and the workflow's compensation, if declared, runs.

### 10.6 Engines

`ExecutionEngine` protocol: `async def start(plan, ctx) -> WorkflowHandle`, `async def cancel(workflow_id, reason)`,
`async def signal_approval(workflow_id, task_id, decision)`, `async def describe(workflow_id) -> WorkflowView`.

| Engine | Used when | Durability |
|---|---|---|
| `InlineEngine` | No approval, no side effect, estimated runtime ≤ `AEP_SYNC_TIMEOUT_S` | State persisted on every transition; a crashed execution is marked `failed` by the janitor, not resumed |
| `TemporalEngine` | Any side effect, any approval, any `workflow` capability, or `mode = async` | Survives process restarts; waits for days |

Engine selection is a pure function of the validated plan: `select_engine(plan, report) -> Literal['inline','temporal']`.

---

## 11. Tools

Modules `aep.sdk.tools` (public surface for packs) and `aep.tools` (gateway, adapters).

### 11.1 Tool SDK

```python
# aep/sdk/tools.py — the ONLY module a domain pack may import from the platform.

@tool(id="weather_provider.current", version="1.0.0")
async def current_weather(args: CurrentWeatherInput, ctx: ToolContext) -> CurrentWeatherOutput:
    ...
```

- `args` and the return type are Pydantic models. The decorator records them; the gateway validates against the
  JSON Schemas in the manifest, and a unit test asserts the Pydantic models and the manifest schemas agree
  (`aep.sdk.testing.assert_tool_contract(tool_fn, manifest_path)`).
- A tool raises `ToolError(code, message, details=None)` for expected failures, with a code from §4.2 starting
  `tool.`. Any other exception becomes `tool.upstream_error` and its message is not shown to the user.
- A tool is a coroutine. Blocking calls go through `await ctx.run_blocking(fn, *args)`.

### 11.2 `ToolContext`

```python
class ToolContext(Protocol):
    tenant_id: str
    request_id: str
    subject: SubjectRef                   # pseudonymous id, roles, attributes — never the raw token
    actor_chain: list[Actor]
    idempotency_key: str
    deadline: datetime
    locale: str
    timezone: str                         # IANA name from the request context; "today" for a tool is in this zone
    config: Mapping[str, JsonValue]       # tenant pack configuration from control.tenant_packs.config

    @property
    def http(self) -> httpx.AsyncClient: ...        # only the manifest's egress.allowedHosts are reachable
    async def secret(self, name: str) -> SecretStr: ...            # only secrets declared in the manifest
    async def transaction_token(self, audience: str) -> str: ...   # §18; audience must be declared in the manifest
    async def run_blocking(self, fn: Callable[..., T], *args: object) -> T: ...
    def now(self) -> datetime: ...        # the platform clock (UTC); tools never call datetime.now()
    def log(self) -> BoundLogger: ...     # structured; tenant and request ids are bound; arguments are not
```

### 11.3 `ToolResult`

The gateway returns this to the capability invoker; tools themselves just return their output model.

```python
class ToolResult(BaseModel):
    tool_execution_id: str
    status: Literal["succeeded", "deduplicated"]
    output: dict[str, JsonValue]          # validated against the output schema
    output_ref: str                       # runtime.task_outputs
    tainted: bool                         # true if the tool manifest marks its output as untrusted content
    duration_ms: int
    attempt: int
```

Failure is an exception: `ToolError` carrying an `ErrorInfo`.

### 11.4 Gateway pipeline

```python
class ToolCall(BaseModel):
    tool_id: str
    tool_major: int                       # from the capability's `toolRef: <id>@<major>`
    capability_id: str
    capability_version: str
    arguments: dict[str, JsonValue]       # the capability's resolved arguments, passed through unchanged
    idempotency_key: str                  # §11.5
    approval_id: str | None = None
    workflow_id: str | None = None
    task_id: str | None = None
    agent_run_id: str | None = None
```

`ToolGateway.execute(call: ToolCall, ctx: RequestContext) -> ToolResult`.
Steps run in this order; a failure at step *n* means steps after *n* did not run.

| # | Step | Failure |
|---|---|---|
| 1 | Resolve the tool and version from the registry; it must be `active` or pinned-`deprecated` | `tool.not_registered` |
| 2 | Validate `arguments` against the input schema | `tool.input_invalid` |
| 3 | Build the policy input (subject, actor chain incl. this tool, resource, context, taint). When `approval_id` is supplied, load and verify that approval first (§13.3) so the caller learns the precise reason | `approval.mismatch`, `approval.expired`, `approval.rejected` |
| 4 | Evaluate policy action `tool.execute` | `policy.denied`, `policy.unavailable` |
| 5 | If the decision still carries `require_approval` — none was supplied, or policy does not accept the one that was | `approval.required` |
| 6 | Idempotency: if a `succeeded` execution exists for (`tenant_id`, `idempotency_key`), return it as `deduplicated` | — |
| 7 | Rate limit (per tenant per tool, token bucket in Valkey) | `tool.rate_limited` |
| 8 | Insert `tool_executions` row `running`; redact arguments for storage | — |
| 9 | Resolve connector credentials; build `ToolContext` with the egress allow-list | `tool.upstream_unavailable` if a secret is missing |
| 10 | Execute under `asyncio.timeout(timeout_seconds)` | `tool.timeout`, `ToolError` |
| 11 | Validate the output against the output schema | `tool.output_invalid` |
| 12 | Store the output (`task_outputs`), redact for logs, update the row to `succeeded` | — |
| 13 | Emit audit event `tool.executed` and telemetry | — |

Recording rules:

- A failure at step 1 or 2 is a caller error: it raises, is logged and counted, and leaves no row.
- A refusal at step 4, 5 or 7 inserts a terminal row (`denied`, or `failed` for a rate limit) and emits
  `tool.executed` with `outcome = denied` — a refused action is as auditable as a performed one.
- From step 8 on, the `running` row is updated to `succeeded`, `failed` or `timeout` with the `ErrorInfo`, and
  the audit event is written in the **same transaction** as that update. For a side-effecting tool, if that
  transaction fails the call fails; for a read-only tool the audit failure is logged and the result returned.
- Only one execution per (`tenant_id`, `idempotency_key`) may be `running` at a time (a partial unique index).
  A second caller gets `conflict.state`, unless the existing row is older than the tool's timeout plus 30
  seconds, in which case it is marked `timeout` and the new attempt proceeds.

The gateway performs **one attempt**; retry is the orchestrator's decision (§10.5), which re-enters the pipeline
with the same idempotency key. `attempt` is one more than the number of rows already recorded for the key.

A tool's success is established only by steps 10–12. No statement by a model that an action succeeded is ever
recorded as success (spec §6.3).

### 11.5 Idempotency key

```python
def derive_idempotency_key(*, tenant_id: str, scope_id: str, task_id: str,
                           capability_id: str, capability_version: str,
                           arguments: JsonValue) -> str:
    material = canonical_json([tenant_id, scope_id, task_id, capability_id, capability_version, arguments])
    return "idem_" + sha256_hex(material)[:32]
```

`scope_id` is the workflow id, or the request id for a direct-tool call. The key is stable across retries of the
same task and different for any change in arguments. It is forwarded to the upstream in the header named by the
tool manifest (`idempotency.keyHeader`, default `Idempotency-Key`) when the tool declares support.

### 11.6 Semantic tools

A tool with `implementation.type: semantic` (08 §5) runs one of three fixed operations against a
`SemanticModel` (08 §8.6): `describe`, `values`, `query`. The platform owns their schemas
(`aep/schemas/semantic/<operation>-{input,output}.json`); a pack never writes them. Logic is in `aep.semantic`,
the adapter in `aep.tools.adapters.semantic` (05 §9.1). Rationale:
[ADR-019](../decisions/ADR-019-semantic-query-service.md), [deep dive 02](../deep-dives/02-analytical-questions.md).

Three invariants hold for every operation:

1. **As the caller.** Every provider call carries a transaction token for the caller (§18). Nothing is fetched
   with a service credential, so what an operation can return is bounded by the semantic layer's own row and
   column rules.
2. **Caches are per caller.** Metadata (60 s), enumerated values (600 s) and value lookups (600 s) are cached in
   process under a key that always contains `tenant_id` and the subject. No entry is ever shared between two
   users.
3. **The model supplies names and text; the platform supplies values and arithmetic.** Filter values are checked
   against real data before a query runs; dates, differences and shares are computed by the tool.

Member names are qualified everywhere outside the manifest: `<view>.<member>`, for example `collections.cure_rate`.

**Visible members.** A member is visible to a caller when it is declared in the model, present in the
provider's metadata for that caller, and — if its declaration sets `visibleTo` — the caller holds one of those
roles. `visibleTo` only trims what is shown; enforcement is the provider's.

#### `describe`

Input: `{ "question"?: string (≤ 4000) }`. Output — everything an agent needs before it writes a query:

```json
{
  "model": "collections.metrics",
  "today": "2026-12-13", "timezone": "Asia/Ho_Chi_Minh",
  "measures":   [ { "name": "collections.cure_rate", "title": "Cure rate", "description": "Resolved cases as a share of all cases, in percent.",
                    "format": "percent", "additive": false, "synonyms": ["cured share", "recovery rate"] } ],
  "dimensions": [ { "name": "collections.delinquency_bucket", "title": "Delinquency bucket", "description": "…", "type": "string",
                    "synonyms": ["DPD bucket"], "values_mode": "enumerate", "value_count": 5,
                    "values": ["current", "1-30 dpd", "31-60 dpd", "61-90 dpd", "90+ dpd"] } ],
  "time_dimensions": [ { "name": "collections.opened_date", "title": "Opened date", "description": "…" } ],
  "segments":   [ { "name": "collections.open_cases", "title": "Open cases", "description": "…" } ],
  "defaults":   { "time_dimension": "collections.opened_date", "date_range": null, "limit": 50 },
  "matched_values":   [ { "text": "90+ days", "dimension": "collections.delinquency_bucket", "value": "90+ dpd" } ],
  "verified_queries": [ { "id": "cure_rate_by_team", "question": "Which team has the highest cure rate?",
                          "exact": false, "similarity": 0.91, "note": "…", "query": { "measures": ["collections.cure_rate"] } } ]
}
```

- Only visible members appear. Titles, descriptions, types and formats come from the provider; `synonyms`,
  `additive` and `values_mode` from the manifest.
- `values` is present for an `enumerate` dimension with at most 15 values; a longer list shows `value_count`
  only and is read with the `values` operation. Nulls are never listed.
- `matched_values` — deterministic value linking. For every `enumerate` dimension, a value or alias whose
  *value key* occurs in the question's value key on token boundaries is reported, longest match first, at most
  ten. `value_key(s)` is `fold(s)` (05 §3.1) with each run of characters that are not letters or digits replaced
  by one space, then trimmed: `"Late-Stage"`, `"late_stage"` and `"late stage"` share a key.
- `verified_queries` — at most three of the model's verified queries, ranked by embedding similarity between
  the question and every verified question (token overlap when embeddings are unavailable). `exact` is true
  when the folded question equals a folded verified question. A verified query that names a member the caller
  cannot see is left out.
- Without `question`, `matched_values` and `verified_queries` are empty.

#### `values`

Input: `{ "dimension": member, "contains"?: string (2–100 characters), "limit"?: 1–50 (default 20) }`.
Output: `{ "dimension", "mode": "enumerate" | "search", "values": [string], "truncated": bool }`.

| The dimension's `values` | Behaviour |
|---|---|
| `enumerate` | The cached list of distinct values, filtered by `contains` on value keys |
| `search` | `contains` is required. One provider query for distinct values containing the text, sorted, `limit + 1` rows to detect truncation |
| `none`, not a string dimension, or not visible | `tool.input_invalid`; `details.listable` names the dimensions that can be listed |

The list of an `enumerate` dimension is read by one provider query for its distinct values, limit
`limits.enumerateMaxValues + 1`. A dimension that turns out to hold more than the limit is treated as `search`
for that caller and a warning is logged once per model version.

#### `query`

Input schema:

```json
{
  "type": "object", "additionalProperties": false,
  "properties": {
    "measures":   { "type": "array", "maxItems": 8, "items": { "$ref": "#/$defs/member" } },
    "dimensions": { "type": "array", "maxItems": 6, "items": { "$ref": "#/$defs/member" } },
    "segments":   { "type": "array", "maxItems": 4, "items": { "$ref": "#/$defs/member" } },
    "time_dimension": {
      "type": "object", "additionalProperties": false, "required": ["dimension"],
      "properties": {
        "dimension":          { "$ref": "#/$defs/member" },
        "granularity":        { "enum": ["day", "week", "month", "quarter", "year"] },
        "date_range":         { "$ref": "#/$defs/range" },
        "compare_date_range": { "$ref": "#/$defs/compare_range" } } },
    "filters": { "type": "array", "maxItems": 8,
      "items": { "type": "object", "additionalProperties": false, "required": ["member", "operator"],
        "properties": {
          "member":   { "$ref": "#/$defs/member" },
          "operator": { "enum": ["equals", "notEquals", "contains", "gt", "gte", "lt", "lte", "set", "notSet",
                                 "inDateRange", "beforeDate", "afterDate"] },
          "values":   { "type": "array", "maxItems": 20, "items": { "type": "string", "maxLength": 100 } } } } },
    "order": { "type": "array", "maxItems": 4,
      "items": { "type": "object", "additionalProperties": false, "required": ["member"],
        "properties": { "member": { "$ref": "#/$defs/member" }, "direction": { "enum": ["asc", "desc"] } } } },
    "limit": { "type": "integer", "minimum": 1, "maximum": 100 },
    "share_of_total": { "$ref": "#/$defs/member" }
  },
  "anyOf": [ { "required": ["measures"] }, { "required": ["dimensions"] } ],
  "$defs": {
    "member":   { "type": "string", "maxLength": 128, "pattern": "^[a-z][a-z0-9_]*\\.[a-z][a-z0-9_]*$" },
    "absolute": { "type": "array", "minItems": 2, "maxItems": 2, "items": { "type": "string", "format": "date" } },
    "relative": { "type": "string",
                  "pattern": "^(today|yesterday|(this|last) (week|month|quarter|year)|last [1-9][0-9]{0,2} (days|weeks|months|quarters|years))$" },
    "range":         { "anyOf": [ { "$ref": "#/$defs/absolute" }, { "$ref": "#/$defs/relative" } ] },
    "compare_range": { "anyOf": [ { "$ref": "#/$defs/absolute" }, { "$ref": "#/$defs/relative" },
                                  { "enum": ["previous_period", "previous_year"] } ] }
  }
}
```

This schema is the whole language a model may speak to the data. There is no SQL in it and no free-form
expression.

Processing, in order. Steps 1–4 collect every problem and fail once with `tool.input_invalid`, whose
`details.problems[]` entries are `{ "kind", "member"?, "given"?, "closest"?: [string], "message" }` — enough for
an agent to correct itself in one step.

| # | Step | Problem kinds |
|---|---|---|
| 1 | **Members.** Each named member belongs to the model's view and is visible to the caller; measures, dimensions and segments are each used in their own place; `time_dimension.dimension` is a time dimension; `order` and `share_of_total` name selected members. `closest` lists up to five visible names of the right kind. A member the caller cannot see is reported exactly like one that does not exist. | `unknown_member` |
| 2 | **Combinations.** `compare_date_range` needs `date_range` and excludes `granularity` and `share_of_total`. `share_of_total` needs at least one dimension and a measure declared `additive: true`. `gt`/`gte`/`lt`/`lte` apply to numbers, times and measures; `contains` to string dimensions; the date operators to time dimensions; `set`/`notSet` take no values. | `invalid_combination` |
| 3 | **Dates.** Resolve `date_range` and `compare_date_range` to absolute dates (table below). When the query gives no date range — no `time_dimension`, or one without `date_range` — and the model sets `defaults.dateRange`, apply it (on `defaults.timeDimension` if the query names no time dimension) and mark the period as default. | `invalid_range` |
| 4 | **Filter values.** See *Value matching*. | `unknown_value`, `invalid_value` |
| 5 | **Limit.** `limit` defaults to `defaults.limit` and never exceeds `limits.maxRows`. It is always sent. | — |
| 6 | **Execute** as the caller, with `timezone = ctx.timezone`. With a comparison, run the same query a second time over the comparison range, without `order`, with `limit = limits.maxRows`. | provider errors, below |
| 7 | **Derive** the comparison or share columns. | — |
| 8 | **Mark** the result as verified when it matches a verified query. | — |
| 9 | **Describe** what ran in `interpretation`. | — |

**Dates.** "Today" is `ctx.now()` in `ctx.timezone`. Weeks start on Monday.

| Form | Resolves to |
|---|---|
| `["2026-10-01", "2026-12-31"]` | As given; the first date may not be after the second |
| `today`, `yesterday` | That one day |
| `this week` · `this month` · `this quarter` · `this year` | The first to the last day of the calendar unit containing today |
| `last week` · `last month` · `last quarter` · `last year` | The previous complete calendar unit |
| `last N days` | The N days ending yesterday |
| `last N weeks` · `months` · `quarters` · `years` | The N complete calendar units before the current one |
| `previous_period` (comparison only) | When `date_range` is a calendar form (`this` or `last` week, month, quarter or year, or `last N` of them): the same number of calendar units immediately before — `last month` compares with the month before it, whatever their lengths. When it is `today`, `yesterday`, `last N days` or explicit dates: the range of equal length ending the day before it starts. |
| `previous_year` (comparison only) | Both dates one year earlier; 29 February becomes 28 February |

The provider always receives absolute dates. Relative wording is never passed through, so the result does not
depend on how a semantic layer parses "last quarter", and the user is shown the exact dates.

**Value matching.** For each `equals` or `notEquals` filter on a string dimension:

| The dimension's `values` | Check |
|---|---|
| `enumerate` | A value equal to a listed value is kept. Otherwise, exactly one listed value or declared alias with the same value key → the value is **replaced** by the listed one and the replacement is reported in `normalised`. Otherwise → `unknown_value`, with the five closest listed values (`difflib` ratio over value keys, highest first). |
| `search` | One provider lookup as the caller for that exact value (cached). Found → kept. Not found → one lookup with `contains`, limit 5, whose results become `closest` → `unknown_value`. At most three such filters are checked per query; further ones run unchecked and add the warning `unverified_filter_values`. |
| `none` | Not checked |

A value for a number, boolean or time member must parse as a number, `true`/`false`, or an ISO date
(`invalid_value`). This step is why a filter on a value that does not exist is an error the agent can fix, not
an empty table the user mistakes for "none".

**Provider errors.** HTTP 403 → `tool.business_rule` with the fixed message "not permitted by the data policy"
(no detail from the provider); 400 → `tool.input_invalid`; a response `{"error": "Continue wait"}` → repeat the
identical request with the same `x-request-id`, at most ten times, sleeping no more than one second and never
past `ctx.deadline`, then `tool.timeout`; connection failure or 5xx → `tool.upstream_unavailable`.

Output:

```json
{
  "columns": [ { "name": "collections.team", "title": "Team", "type": "string" },
               { "name": "collections.cure_rate", "title": "Cure rate", "type": "number", "format": "percent" } ],
  "rows": [ ["early_stage", 33.33333333333333], ["late_stage", 20.0] ],
  "row_count": 2,
  "truncated": false,
  "query": { "measures": ["collections.cure_rate"], "dimensions": ["collections.team"],
             "filters": [ { "member": "collections.delinquency_bucket", "operator": "equals", "values": ["90+ dpd"] } ],
             "limit": 50 },
  "interpretation": "Cure rate by Team · Delinquency bucket = 90+ dpd · all dates · up to 50 rows",
  "normalised": [ { "member": "collections.delinquency_bucket", "given": "over 90 days", "used": "90+ dpd" } ],
  "verified": { "id": "cure_rate_by_team", "verified_by": "lan.nguyen", "verified_at": "2026-12-01" },
  "warnings": [],
  "last_refresh_time": "2026-12-06T02:10:00.000Z"
}
```

- `rows` hold numbers as numbers (the provider's numeric strings are converted) at full precision. Rounding is
  for the person writing the sentence, not for the evidence.
- `truncated` is true when `row_count` equals the limit.
- `query` is the query **as executed**: replaced values, resolved dates, the default period and limit filled in.
- **Comparison columns.** For each measure `m`, three columns follow it: `m__previous`, `m__change`
  (`current − previous`) and `m__change_pct` (`100 × change / |previous|`; null when the previous value is null
  or zero). Rows are those of the current period; a row with no match in the comparison period has nulls. When
  the comparison query hit `limits.maxRows`, the warning `comparison_truncated` is added.
- **Share column.** `m__share_pct` = `100 × value / sum of the column` over the returned rows. When the result
  is truncated the column is left out and the warning `share_unavailable` is added.
- Derived columns carry `"derived": "previous" | "change" | "change_pct" | "share_pct"` and `"of": "<measure>"`.
- `verified` is set when the executed query matches a verified query of the model, else `null`. Two queries
  match when they have the same measures, dimensions, segments, time dimension and granularity, and the same
  use of comparison and share; the same filters (member, operator, sorted values) once filters on any dimension
  the verified query lists under `parameters` are set aside on both sides; and the same resolved date range and
  comparison range, unless `parameters` lists `date_range` or `compare_date_range`. `order` and `limit` are
  presentation and are not compared. The first match in file order wins. A parameter is thus a statement by
  the person who verified the query: "restricting this by team, or to another period, is still my answer".
- `interpretation` is built from member titles and a small phrase table per locale (only `en` ships), in this order,
  parts joined by ` · `: measures ("A, B"), `by` dimensions, one part per filter (`Title = v1, v2`, `≠`,
  `contains`, `>`, `≥`, `<`, `≤`, `is set`, `is not set`), segment titles, the period (`Opened date 1 Nov 2026
  – 30 Nov 2026`, suffixed `(default period)` when the model default was applied, or `all dates`), `compared
  with <dates>`, `by <granularity>`, and `top N by <title>` when both an order and a limit were given, else
  `up to N rows`.

Provider port, so a second semantic layer is one more class:

```python
class SemanticProvider(Protocol):
    async def members(self, model: SemanticModelSpec, ctx: ToolContext) -> list[ProviderMember]: ...
    async def load(self, model: SemanticModelSpec, query: ProviderQuery, ctx: ToolContext) -> ProviderResult: ...
```

`ProviderMember`: `name`, `kind` (`measure | dimension | segment`), `type`, `title`, `description`, `format`.
`ProviderQuery`: measures, dimensions, segments, one optional time dimension with granularity and absolute
dates, filters, order, limit, timezone. `ProviderResult`: `columns`, `rows`, `last_refresh_time`.

---

## 12. Policy

Module `aep.policies`. Engine: Open Policy Agent, queried at `POST {AEP_OPA_URL}/v1/data/aep/authz/decision`.

### 12.1 Decision input

Shape follows the OpenID AuthZEN Authorization API 1.0 information model (subject, action, resource, context).

```json
{
  "subject": {
    "type": "user", "id": "8f1c…", "tenant_id": "acme",
    "roles": ["employee", "collections_analyst"], "groups": [],
    "attributes": { "team": "early_stage" },
    "permissions": ["collections.metrics.read", "collections.cases.read"]
  },
  "actor_chain": [ {"type": "user", "id": "8f1c…"}, {"type": "platform", "id": "aep-api"},
                   {"type": "agent", "id": "collections.analyst_agent", "version": "1.0.0"} ],
  "action": { "name": "capability.invoke" },
  "resource": {
    "type": "capability", "id": "collections.metrics.query", "version": "1.0.0",
    "tenant_id": "acme", "owner_id": null, "pack_id": "collections_pack", "domain": "collections",
    "permission": "collections.metrics.read",
    "execution_type": "agent",
    "risk_tier": "R1", "side_effect": false, "external_communication": false,
    "approval_mode": "policy",
    "classification": "confidential", "residency": "any",
    "enabled_for_tenant": true, "status": "active"
  },
  "context": {
    "request_id": "req_…", "channel": "portal", "execution_mode": "single_agent",
    "environment": "dev", "time": "2026-12-06T02:15:30.123Z",
    "tenant_settings": { "r2_requires_approval": false, "r3_dual_control": false },
    "taint": { "untrusted_content": false },
    "acting_agent": null,
    "approval": null,
    "arguments_summary": {},
    "data_residency": "any"
  }
}
```

`context.arguments_summary` holds only the argument fields the capability manifest lists under
`spec.authorization.policyArguments` — policy never sees the whole payload.

`context.acting_agent`, when the call is made by an agent on the subject's behalf:
`{ "id": "collections.analyst_agent", "version": "1.0.0", "allowed_capabilities": ["collections.semantic.describe", "collections.semantic.values", "collections.semantic.query"] }`.
The example above shows the invocation *of* the agent-backed capability by the user, so it is `null` there; it is
set on the capability invocations the agent itself makes.

`context.approval`, when an approval accompanies the call:
`{ "approval_id", "status": "approved", "payload_hash", "expected_payload_hash", "approver_ids": [..], "requested_by", "expires_at" }`.
`payload_hash` is the hash stored on the approval; `expected_payload_hash` is recomputed by the platform from the
arguments about to run.

Every key shown is always present (`null` when not applicable) so a rule never has to distinguish "absent" from "null".

All dynamic facts are **in the input**. The policy engine holds rules only, no data about tenants or users — so
a decision is reproducible from its logged input and there is no data-synchronisation path to go stale (ADR-006).

### 12.2 Permission resolution

Before calling the engine, `aep.policies.permissions.resolve(principal)` computes `subject.permissions`:
the union of `permission` over `control.role_bindings` rows of the tenant whose `principal` is one of
`principal.principals()` (role and group entries). Cached per (tenant, sorted roles+groups) for 60 seconds,
invalidated on a registry revision bump. A permission ending `.*` matches any permission with that prefix.

### 12.3 Actions

| Action | Resource type | Evaluated by |
|---|---|---|
| `capability.invoke` | `capability` | Router pre-check, plan validator, capability invoker |
| `tool.execute` | `tool` | Tool gateway step 4 |
| `knowledge.read` | `knowledge_source` | Knowledge service before retrieval |
| `knowledge.write` | `knowledge_source` | Ingestion API (§14.6) before any change to a source's documents or permissions |
| `model.use` | `model_profile` | Model gateway before a call that carries classified data |
| `request.read` · `conversation.read` · `conversation.delete` | `request` · `conversation` | Runtime API |
| `workflow.read` · `workflow.cancel` | `workflow` | Runtime API |
| `approval.read` · `approval.decide` | `approval` | Approvals API |
| `registry.read` · `registry.submit` · `registry.review` · `registry.activate` | `release` | Control-plane API |
| `tenant.admin` · `audit.read` · `killswitch.use` | `tenant` | Control-plane API |
| `understanding.review` | `tenant` | Review-queue API (§6) |

### 12.4 Decision

```json
{
  "allow": true,
  "reasons": ["ok"],
  "obligations": {
    "require_approval": { "required": false, "approver_principals": [], "min_approvals": 1,
                          "expires_in_seconds": 86400, "rule": "" },
    "redact_fields": [],
    "max_rows": null,
    "log_level": "metadata_only"
  },
  "policy_revision": "2026-12-06.1"
}
```

Python: `PolicyDecision(allow, reasons, obligations, policy_revision, decision_id)`. The platform assigns
`decision_id` (`pdn_…`) and stores the decision in `runtime.policy_decisions` with the SHA-256 of the canonical input.

`require_approval.required = true` with `allow = true` means: "permitted **once approved**". The caller must
obtain an approval and re-evaluate with `context.approval` set; with a valid approval the same rule returns
`required = false`.

Reason codes (stable strings, used in metrics and audit): `ok`, `tenant.mismatch`, `tenant.suspended`,
`permission.missing`, `capability.disabled`, `capability.not_active`, `agent.not_allowlisted`,
`agent.side_effect_forbidden`, `risk.r4_restricted`, `risk.approval_required`, `approval.invalid`, `approval.self`,
`classification.exceeds_clearance`, `residency.violation`, `taint.requires_approval`, `channel.not_allowed`,
`owner.mismatch`, and pack rules as `pack.<pack_id>.<rule_name>`.

Two further reason codes are produced by the platform itself, before the policy engine is asked, on the
durable path: `authz.expired` (the workflow's authorization window has closed — 04 §3.5) and `subject.inactive`
(the identity provider reports the user disabled — WP-10.4).

### 12.5 `PolicyDecisionPoint` protocol

```python
class PolicyDecisionPoint(Protocol):
    async def evaluate(self, request: PolicyInput) -> PolicyDecision: ...
    async def revision(self) -> str: ...
```

Implementations: `OpaPolicyDecisionPoint` (HTTP), and `StaticPolicyDecisionPoint` for unit tests only — the
application refuses to start with the static implementation unless `AEP_ENV=test`.

Failure behaviour: timeout or connection error → `PlatformError("policy.unavailable")`. There is no
"allow on error" path anywhere in the codebase; `test_policy_fail_closed` proves it.

---

## 13. Approvals

Module `aep.approvals`.

### 13.1 Payload hash

```python
def approval_payload_hash(*, tenant_id: str, capability_id: str, capability_version: str,
                          arguments: JsonValue, requested_by: str) -> str:
    return sha256_hex(canonical_json({
        "tenant_id": tenant_id, "capability_id": capability_id,
        "capability_version": capability_version, "arguments": arguments,
        "requested_by": requested_by,
    }))
```

`arguments` are the **resolved** task arguments — after input bindings are substituted — exactly as they will be
passed to the tool. Any change to any of the five inputs changes the hash and invalidates the approval.

### 13.2 `ApprovalView`

Returned by `GET /v1/approvals/{id}`.

```json
{
  "approval_id": "apr_…", "status": "pending",
  "capability_id": "procurement.purchase_order.create", "capability_version": "1.0.0",
  "action_summary": "Create a purchase order for 50 units of SKU-1042 from supplier ACME Parts",
  "justification": "Requested by Alice: 'Create a purchase order for 50 units'",
  "payload": { "sku": "SKU-1042", "quantity": 50, "supplier_id": "sup_17", "unit_price": "12.50" },
  "payload_hash": "9f2c…e1",
  "consequences": [ "Commits 625.00 USD of the Q4 procurement budget", "Supplier is notified by email" ],
  "requested_by": "8f1c…", "acting_agent": null,
  "policy_rule": "risk.approval_required",
  "approver_principals": ["role:approver"], "min_approvals": 1,
  "decisions": [],
  "expires_at": "2026-12-07T02:15:30.123Z", "created_at": "2026-12-06T02:15:30.123Z",
  "request_id": "req_…", "workflow_id": "wf_…", "task_id": "create_po"
}
```

`action_summary` and `consequences` are rendered from the capability manifest's `approval.summaryTemplate` and
`approval.consequences` with the resolved arguments — deterministic templates, never model-written text, so an
approver always sees what will actually run.

### 13.3 Decision rules

`ApprovalService.decide(approval_id, approver: Principal, decision, comment, payload_hash)`:

1. Approval exists in the approver's tenant, else `resource.not_found`.
2. `status == 'pending'`, else `conflict.state`.
3. `now < expires_at`, else mark `expired` and raise `approval.expired`.
4. `payload_hash == stored payload_hash`, else `approval.mismatch`.
5. `approver.subject_id != requested_by`, else `approval.self_approval`.
6. `approver.principals()` intersects `approver_principals`, and policy `approval.decide` allows, else `approval.not_authorized`.
7. Insert the decision (unique per approver). One `reject` → status `rejected`. `approve` count ≥ `min_approvals` → `approved`.
8. Emit audit `approval.decided`; signal the engine.

Verification at execution time (gateway step 5): the approval is `approved`, not expired, belongs to this
workflow and task, and `approval_payload_hash(...)` recomputed from the arguments about to run equals
`payload_hash`. A mismatch raises `approval.mismatch` and the action does not run (test scenario T14).

---

## 14. Knowledge

Module `aep.knowledge`. Rationale and alternatives: [deep dive 03](../deep-dives/03-knowledge-answers.md),
ADR-007 (the store) and ADR-020 (everything around it).

### 14.1 Documents and chunks

```python
class DocumentInput(BaseModel):
    external_id: str                      # stable id in the source: a path, a URL, a record id (≤ 512 chars)
    title: str
    uri: str | None = None
    version: str
    kind: Literal["document", "approved_answer"] = "document"
    text: str                             # Markdown — the output of a DocumentParser (05 §10.1)
    page_breaks: list[int] = []           # character offsets in `text` where pages 2, 3, … begin; empty if unknown
    questions: list[str] = []             # approved answers only: the 1–10 questions this text answers
    verified_by: str | None = None        # approved answers only: required
    verified_at: date | None = None       # approved answers only: required
    valid_until: date | None = None       # not retrieved after this date; required for approved answers
    source_updated_at: datetime | None = None
    classification: Literal["public", "internal", "confidential", "restricted"] = "internal"
    acl_principals: list[str]             # platform principals (§14.5); must be non-empty
    metadata: dict[str, JsonValue] = {}

class PreparedChunk(BaseModel):
    ordinal: int
    heading_path: str
    content: str                          # the passage as shown and quoted; a document's chunks partition its text
    page: int | None = None
    token_count: int
    embedding: list[float]                # of the chunk's index text (05 §10.2), made with input_type="document"
    keyword_head: str                     # title, heading path and questions — indexed with more weight
    keyword_body: str                     # context, overlap and content
    suspected_injection: bool = False

class PreparedDocument(BaseModel):
    document: DocumentInput
    content_hash: str                     # sha256 over every DocumentInput field except acl_principals,
                                          # classification, metadata and source_updated_at
    chunks: list[PreparedChunk]
```

`IngestionService` (05 §10.1) parses, chunks, screens and embeds. A provider stores and searches; it never
sees a file format or calls a model.

### 14.2 Provider

```python
class RetrievalQuery(BaseModel):
    text: str                             # one search text
    vector: list[float]                   # its embedding, made with input_type="query"
    source_ids: list[str]                 # already restricted to sources the capability names and policy allows
    candidates: int = 50                  # rows to return, 1–150
    filters: dict[str, JsonValue] = {}    # metadata equality filters
    hybrid: bool = True

class RetrievedChunk(BaseModel):
    chunk_id: str
    document_id: str
    source_id: str
    kind: Literal["document", "approved_answer"]
    title: str
    uri: str | None
    version: str
    heading_path: str
    ordinal: int
    page: int | None
    content: str
    classification: str
    source_updated_at: datetime | None
    score: float                          # fused rank score: orders candidates, means nothing in absolute terms
    similarity: float | None              # cosine similarity to the query vector; None from `neighbours`
    relevance: float | None = None        # reranker score in [0, 1]; set by KnowledgeService, never by a provider
    suspected_injection: bool

class KnowledgeProvider(Protocol):
    async def known_hashes(self, tenant_id: str, source_id: str, external_ids: list[str]) -> dict[str, str]: ...
    async def upsert_documents(self, tenant_id: str, source_id: str, docs: list[PreparedDocument]) -> IngestReport: ...
    async def update_acl(self, tenant_id: str, source_id: str, external_id: str,
                         acl_principals: list[str], classification: str | None = None) -> bool: ...
    async def delete_documents(self, tenant_id: str, source_id: str, external_ids: list[str]) -> int: ...
    async def sweep(self, tenant_id: str, source_id: str, not_seen_since: datetime, max_share: float) -> SweepReport: ...
    async def search(self, tenant_id: str, principals: list[str], query: RetrievalQuery) -> list[RetrievedChunk]: ...
    async def neighbours(self, tenant_id: str, principals: list[str], chunk_ids: list[str], radius: int) -> list[RetrievedChunk]: ...
```

- `search` and `neighbours` take `tenant_id` and `principals` as **required positional arguments**. There is no
  overload without them and no default — an unfiltered read cannot be expressed. The provider applies both as
  predicates in the query itself (spec §8.2: never retrieve broadly and filter afterwards). An empty
  `principals` list raises `ValueError`.
- `upsert_documents` and `update_acl` set the document's `last_seen_at`. `update_acl` rewrites the document's
  and its chunks' ACL and classification in one transaction, embeds nothing, and returns whether anything
  changed.
- `sweep` deletes the source's documents whose `last_seen_at` is before `not_seen_since` — unless that is more
  than `max_share` of the source's documents, in which case it deletes nothing and reports `refused = true`.
- `neighbours` returns, for each given chunk, the chunks of the same document with an ordinal within `radius`,
  under exactly the predicates of `search`.

### 14.3 Answers

```python
class Citation(BaseModel):
    marker: int                           # the [n] shown in the answer text, numbered by first use
    source_id: str; document_id: str; chunk_id: str
    kind: Literal["document", "approved_answer"]
    title: str; uri: str | None; version: str
    heading_path: str
    page: int | None
    source_updated_at: datetime | None
    quote: str                            # the verified supporting text, ≤ 400 characters
    snippet: str                          # the quote cut to 300 characters, for channels that show one line

class AnswerStatement(BaseModel):
    text: str
    markers: list[int]                    # at least one

class RagAnswer(BaseModel):
    answer: str                           # the statements joined, each followed by its markers; or a template
    statements: list[AnswerStatement]
    citations: list[Citation]
    outcome: Literal["answered", "partial", "insufficient"]
    question: str                         # what was searched: the message, or the planner's standalone question
    missing: str | None = None            # what the sources did not cover (partial answers only)
    grounded: bool                        # outcome == "answered"
    insufficient_context: bool            # outcome == "insufficient"
```

`RagAnswer` is what the caller receives. Why an answer was declined — no candidates, nothing relevant, the
model's own judgement, or failed verification — is recorded in an internal `AnswerTrace` for metrics and audit
and is **never** part of the result: the reply to a question about a document the caller may not read must be
indistinguishable from the reply about a document that does not exist. Both run the same steps over the same
set — what the caller may read — so they also take the same path and the same time class.

### 14.4 Model contracts and verification

Two structured calls, both through `ModelGateway.structured` with `tools=[]`.

**Query planner** — prompt `platform.knowledge.query@1`, profile `fast-classifier`, purpose `query`:

```json
{ "type": "object", "additionalProperties": false, "required": ["standalone", "queries"],
  "properties": {
    "standalone": { "type": "string", "minLength": 1, "maxLength": 300 },
    "queries": { "type": "array", "minItems": 1, "maxItems": 3,
                 "items": { "type": "string", "minLength": 1, "maxLength": 200 } } } }
```

**Answer** — prompt `platform.rag.answer@2`, profile `general-reasoning`, purpose `respond`:

```json
{ "type": "object", "additionalProperties": false, "required": ["sufficient", "statements", "missing"],
  "properties": {
    "sufficient": { "type": "boolean" },
    "statements": { "type": "array", "maxItems": 12, "items": {
      "type": "object", "additionalProperties": false, "required": ["text", "citations"],
      "properties": {
        "text": { "type": "string", "minLength": 1, "maxLength": 600 },
        "citations": { "type": "array", "minItems": 1, "maxItems": 4, "items": {
          "type": "object", "additionalProperties": false, "required": ["source", "quote"],
          "properties": { "source": { "type": "integer", "minimum": 1 },
                          "quote":  { "type": "string", "minLength": 1, "maxLength": 400 } } } } } } },
    "missing": { "type": ["string", "null"], "maxLength": 300 } } }
```

**Verification** (`knowledge/verify.py`, no model). `norm(s)` = NFKC → replace `’ ‘` with `'`, `“ ”` with `"`,
`– —` with `-` → collapse every whitespace run to one space → strip → `casefold()`.

1. A citation is **valid** when `source` is a label that was offered, `norm(quote)` is at least 20 characters
   long (or equals the whole normalised passage), and `norm(quote)` is a substring of `norm(passage text)`.
   Anything else — an unknown label, a paraphrase, an ellipsis, text from a different passage — is invalid and
   dropped.
2. A statement is **kept** when it has at least one valid citation. Otherwise it is removed.
3. Outcome:

   | Condition | `outcome` | Reply |
   |---|---|---|
   | `sufficient` is false, or no statement is kept | `insufficient` | The localised template `knowledge.nothing_found`; no statements, no citations |
   | Some statement removed, or `missing` is non-empty | `partial` | Kept statements, then `knowledge.partial_missing` with the `missing` text and/or `knowledge.partial_unconfirmed` |
   | Otherwise | `answered` | The statements |

4. Markers are numbered 1, 2, … in order of first use across kept statements. Two citations of the same chunk
   with different quotes are two markers. A citation's `chunk_id` is the chunk of the passage whose normalised
   content contains the quote; if the quote spans two chunks, the first of them.
5. `answer` is the kept statements, each followed by its markers (`… per year. [1][2]`), joined by a blank
   line.

A capability with `verify: quotes_and_judge` adds one call — prompt `platform.knowledge.judge@1`, profile
`fast-classifier`, purpose `guard` — that receives each kept statement with its verified quotes and returns
`{ "verdicts": [ { "index": int, "supported": bool } ] }`. A statement judged unsupported is removed and the
outcome is recomputed. If that call fails the request fails with `model.unavailable`: a pack that asked for the
check does not get an unchecked answer.

### 14.5 Principals in document ACLs

A stored ACL holds platform principals only — the strings `Principal.principals()` produces (§3.1):
`user:<sub>`, `email:<address>`, `role:<role>`, `group:<group>`, `tenant:<tenant id>`.

For a `push` source (08 §8.3) each incoming ACL entry is resolved in this order:

| Entry | Result |
|---|---|
| Starts with `user:`, `role:` or `group:` | Kept as is |
| `email:<address>` | Lower-cased and kept |
| `tenant:<id>` | Kept only if `<id>` is the caller's tenant; otherwise dropped |
| Equals the `from` of an `aclSync.principalMap` entry | Replaced by that entry's `to` |
| Anything else | **Dropped** and counted as `unmapped_principals` |

Then, for the document:

| Condition | Document status |
|---|---|
| No principal is left | Not indexed; reported as `skipped_no_readers`. An existing copy is deleted. |
| Classification is `confidential` or `restricted` and a remaining principal is `tenant:<id>` or is listed in `aclSync.broadPrincipals` | Stored as `quarantined` — never retrieved; reported |
| Otherwise | `active` |

A mapping failure can therefore only narrow access. There is no setting that makes an unmapped principal
match everyone.

### 14.6 Ingestion API

For sources with `loader.type: push`. All under `/v1/admin/knowledge`, permission `platform.knowledge.ingest`,
policy action `knowledge.write` on the source. The tenant is the token's. The caller is normally a service
identity of the pipeline that owns the source (04 §9.8).

| Method and path | Body | Result |
|---|---|---|
| `GET /sources` | — | Each source enabled for the tenant: `source_id`, `loader`, `status`, `document_count`, `quarantined_count`, `last_indexed_at`, `acl_synced_at`, `stale` |
| `PUT /sources/{source_id}/documents` | One document, below | `200 { "document_id", "status": "indexed" \| "unchanged" \| "quarantined" \| "skipped_no_readers", "chunks", "unmapped_principals" }`; `202 { "status": "accepted" }` for content that needs a parser other than `markdown` |
| `PUT /sources/{source_id}/documents/acl` | `{ "external_id", "acl": [..], "classification"?: str }` | `200 { "changed": bool, "status" }` — no re-embedding |
| `POST /sources/{source_id}/documents/delete` | `{ "external_ids": [..] }` (≤ 500) | `200 { "deleted": int }` |
| `GET /sources/{source_id}/documents/status?external_id=` | — | `200 { "status": "indexed" \| "accepted" \| "quarantined" \| "failed", "reason"?: str }` or `404`. `reason` is a short code: `broad_acl`, `no_text`, `parse_error`, `timeout`, `too_many_pages`, `no_readers`. |
| `POST /sources/{source_id}/sync` | `{ "started_at": "<ISO-8601>", "allow_mass_delete"?: false }` | `200 { "deleted": int, "acl_synced_at" }`; `409 conflict.state` when the sweep was refused |

Document body:

```json
{ "external_id": "sites/collections/Shared Documents/hardship-policy.docx",
  "title": "Hardship policy", "uri": "https://intranet.acme.example/…", "version": "7.0",
  "kind": "document",
  "media_type": "text/markdown",
  "content": "# Hardship policy\n…",
  "source_updated_at": "2026-11-02T09:15:00Z", "valid_until": "2027-11-02",
  "classification": "internal",
  "acl": ["group:SP-Collections-All", "email:erin@acme.example"],
  "metadata": { "department": "collections" } }
```

- `content` (text, ≤ 1 MB) or `content_base64` (≤ `AEP_KNOWLEDGE_MAX_DOCUMENT_BYTES`), never both. `media_type`
  must be one the source's `parser` accepts (08 §8.3); otherwise `422 request.invalid`.
- `acl` is **required** and non-empty. A source's `defaultAcl` never applies to a pushed document.
- Text content is processed in the request. Binary content is stored at
  `{tenant_id}/knowledge/{source_id}/{sha256}` and processed by the worker job `knowledge_parse`.
- `sync` closes a complete pass of the source: documents not upserted or ACL-updated since `started_at` are
  deleted, `acl_synced_at` becomes the current time, and a source still `indexing` becomes `active`. If more than 30 % of the source's documents would be
  deleted, nothing is deleted and nothing is marked synchronised unless `allow_mass_delete` is true.
- Until the first successful `sync`, and whenever `acl_synced_at` is older than the source's
  `aclSync.maxAgeHours`, the source is `stale` and its documents are not retrieved (05 §10.3).

### 14.7 Calibration

`knowledge.calibrations` (03 §10) holds, per tenant, retrieval capability and model-profile versions, the
thresholds of the relevance gate (05 §10.4, step 5). `aep knowledge calibrate --tenant <id> --capability <id>
[--apply]` computes them from the pack's `grounding` suites that target the capability (06 §6.2):

1. For each case, as its `as_user`, run query planning, search and — when the capability reranks — reranking.
   No answer is generated.
2. A case with `must_cite` is *answerable*; its score is the best `relevance` (and, separately, the best
   `similarity`) among candidates from its `must_cite` documents. A case whose documents are not among the
   candidates has no score and is reported as a retrieval miss. A case with `expected_outcome: insufficient`
   is *unanswerable*; its score is the best `relevance` (and `similarity`) among all candidates.
3. Sort the answerable scores, discard the lowest 5 % (rounded down), take the lowest that remains, multiply by
   0.9 and round down to two decimals. That is `min_relevance` (and, computed the same way, `min_similarity`).
4. Report, for each threshold, the share of answerable cases at or above it and the share of unanswerable
   cases below it; warn when there are fewer than 20 answerable or fewer than 5 unanswerable cases.
5. With `--apply`, upsert the row and emit audit `knowledge.calibrated`.

The key includes `embedding_profile` and `rerank_profile` as `<name>@<version>` (`control.model_profiles`).
A capability with no row for the profile versions in use runs **without** the gate; each such answer increments
`aep_knowledge_gate_total{gate="off"}`. The development seed and the evaluation harness calibrate after
ingestion, so the mock stack is gated with thresholds that fit its hashing embeddings.

---

## 15. Model gateway

Module `aep.models`. Every model call in the platform goes through this port; nothing else imports an LLM SDK.

```python
class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None

class ChatRequest(BaseModel):
    profile: str                          # model profile name, never a provider model id
    messages: list[ChatMessage]
    tools: list[FunctionSpec] = []
    tool_choice: Literal["auto", "required", "none"] | str = "auto"
    temperature: float = 0.0
    max_tokens: int | None = None
    response_schema: dict | None = None   # JSON Schema for structured output
    timeout_seconds: float | None = None
    data_classification: Literal["public", "internal", "confidential", "restricted"] = "internal"

class ModelCallContext(BaseModel):
    tenant_id: str
    request_id: str | None
    subject_ref: str                      # pseudonymous: sha256(tenant_id + subject_id)[:16]
    purpose: Literal["intent", "plan", "agent", "respond", "summarize", "embed", "rerank", "guard", "eval", "query"]
    capability_id: str | None = None
    agent_id: str | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    workflow_id: str | None = None
    task_id: str | None = None

class ChatResult(BaseModel):
    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str
    provider_model: str
    usage: TokenUsage                     # input_tokens, output_tokens, cached_tokens, cost_usd (Decimal | None)
    latency_ms: int

class ModelGateway(Protocol):
    async def chat(self, request: ChatRequest, ctx: ModelCallContext) -> ChatResult: ...
    async def structured(self, request: ChatRequest, schema: type[T], ctx: ModelCallContext) -> T: ...
    async def embed(self, texts: list[str], profile: str, ctx: ModelCallContext, *,
                    input_type: Literal["query", "document"] = "document") -> list[list[float]]: ...
    async def rerank(self, query: str, documents: list[str], profile: str, ctx: ModelCallContext) -> list[float]: ...
```

`structured` sets `response_schema` from the Pydantic model, validates the reply, and on a validation failure
makes exactly **one** repair call that includes the validation errors. A second failure raises
`model.output_invalid`. Model output is never passed to execution code without passing this validation (spec rule 4).

`embed` takes `input_type` because many embedding models encode a question and a passage differently. An
embedding profile's `default_params` may hold `query_prefix` and `document_prefix`; the gateway prepends the
one that applies to every text before sending it, and counts tokens on the prefixed text. A profile with
neither (the default example, `bge-m3`) sends texts unchanged. Callers pass `input_type="query"` only for a search
text; everything stored, and both sides of a symmetric comparison such as intent examples, use `"document"`.

`rerank` returns one score per document in **[0, 1]**, higher meaning more relevant, in input order. A provider
that returns raw logits is adapted in the gateway (logistic function), so callers can compare scores from one
profile version with a stored threshold (§14.7).

Implementations: `LiteLLMGateway` (OpenAI-compatible HTTP to the LiteLLM proxy, using the `openai` SDK as a
plain client) and `FakeModelGateway` (scripted, in-process, for unit and integration tests). The fake's
`rerank` — and the mock server's `/v1/rerank` — score a document as the share of the query's folded word
tokens of two or more characters that occur in it: deterministic, and enough to exercise ordering and the gate.

Model profiles (rows in `control.model_profiles`, each mapped to a LiteLLM model group of the same name):
`fast-classifier`, `general-reasoning`, `high-accuracy-planner`, `embedding-default`, `reranker-default`,
`vision-document-understanding`.

---

## 16. Events and audit

### 16.1 `EventEnvelope`

Stored in `runtime.outbox.payload`, sent on the SSE stream, and published to the event bus when one exists.
Field names follow CloudEvents 1.0 semantics.

```json
{
  "event_id": "evt_01JE…",
  "type": "task.status_changed",
  "spec_version": "1",
  "source": "aep-api",
  "tenant_id": "acme",
  "request_id": "req_…",
  "workflow_id": "wf_…",
  "trace_id": "4bf9…",
  "occurred_at": "2026-12-06T02:15:30.123Z",
  "data": { }
}
```

### 16.2 Audit event catalogue

Every row of `audit.audit_events` has one of these `event_type` values. Adding a type means adding it here.

| Event type | Emitted when | Outcome values |
|---|---|---|
| `request.received` | A request is accepted | success |
| `request.completed` | A request reaches a terminal status | success, failure, denied |
| `routing.decided` | The execution mode is selected | success |
| `policy.evaluated` | A decision with `allow = false` **or** carrying an approval obligation (allows are in `policy_decisions`, not audit) | denied, success |
| `plan.validated` | A plan passes or fails validation | success, failure |
| `workflow.started` · `workflow.completed` · `workflow.cancelled` | Workflow lifecycle | success, failure |
| `tool.executed` | Any tool execution finishes, including denials | success, failure, denied |
| `approval.requested` · `approval.decided` · `approval.expired` | Approval lifecycle | success, denied |
| `knowledge.searched` | A retrieval runs (source ids, chunk ids and counts only, never content) | success |
| `knowledge.answered` | A retrieval capability returns: `outcome`, why it stopped if it did, counts of statements written, kept and removed, the gate used — never the question or the text | success |
| `knowledge.ingested` | An ingestion job finishes for a source (document and chunk counts) | success, failure |
| `knowledge.acl_changed` | The ingestion API changed a document's readers or classification (source, document id, number of principals before and after — not the principals) | success |
| `knowledge.synced` | A `sync` call closed a pass of a source (documents seen, deleted, quarantined, skipped; or the refusal) | success, failure |
| `knowledge.calibrated` | `aep knowledge calibrate --apply` stored thresholds (capability, profile versions, thresholds, case counts) | success |
| `conversation.deleted` · `preferences.changed` | User-initiated data changes | success |
| `request.feedback` | A user rates a request (rating and reason only) | success |
| `understanding.review_read` · `understanding.review_labelled` | A reviewer lists the review queue or labels an item (item ids and the label, never text) | success, denied |
| `registry.release_submitted` · `registry.transition` | Control-plane lifecycle (tenant `_platform`) | success, denied |
| `tenant.pack_changed` · `tenant.role_bindings_changed` | Tenant administration | success |
| `killswitch.activated` | Emergency suspension | success |
| `auth.denied` | Token rejected or tenant unresolved (tenant `_platform` when unknown) | denied |
| `guard.flagged` | An input or output guard flags or blocks content | success, denied |

Audit `details` contain identifiers, hashes, counts and reason codes. They never contain message text,
retrieved content, model output, raw tool arguments, or tokens.

---

## 17. Telemetry names

Module `aep.observability`. Rationale and dashboards: 06-observability-evaluation.

### 17.1 Spans

| Span name | Kind | Created by |
|---|---|---|
| `POST /v1/requests` (and other routes) | SERVER | FastAPI instrumentation |
| `aep.context.build` | INTERNAL | Context builder |
| `aep.intent.classify` | INTERNAL | Intent service |
| `aep.route.select` | INTERNAL | Router |
| `aep.policy.evaluate` | CLIENT | Policy decision point client |
| `aep.plan.generate` · `aep.plan.validate` | INTERNAL | Planner, validator |
| `aep.workflow.run` · `aep.task.execute` | INTERNAL | Engines |
| `aep.capability.invoke` | INTERNAL | Capability invoker |
| `invoke_agent {agent_id}` | INTERNAL | Agent runtime (GenAI convention) |
| `execute_tool {tool_id}` | INTERNAL | Tool gateway (GenAI convention) |
| `chat {profile}` · `embeddings {profile}` | CLIENT | Model gateway (GenAI convention) |
| `aep.knowledge.search` | INTERNAL | Knowledge service |
| `aep.respond` | INTERNAL | Response generator |

### 17.2 Attributes

Platform attributes, set on every span the platform creates:

`aep.tenant.id`, `aep.request.id`, `aep.conversation.id`, `aep.channel`, `aep.workflow.id`, `aep.plan.id`,
`aep.task.id`, `aep.agent.run_id`, `aep.tool.execution_id`, `aep.capability.id`, `aep.capability.version`,
`aep.execution.mode`, `aep.intent.id`, `aep.intent.confidence`, `aep.policy.decision_id`,
`aep.policy.allow`, `aep.policy.revision`, `aep.registry.revision`, `aep.model.profile`, `aep.prompt.id`,
`aep.prompt.version`, `aep.error.code`, `aep.taint.untrusted_content`.

GenAI semantic-convention attributes (status: *Development*; the names are isolated in
`aep/observability/genai.py` so a spec change is a one-file edit): `gen_ai.operation.name`,
`gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`,
`gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons`, `gen_ai.conversation.id`,
`gen_ai.agent.id`, `gen_ai.agent.name`, `gen_ai.agent.version`, `gen_ai.tool.name`, `gen_ai.tool.call.id`,
`gen_ai.tool.type`.

Never set as attributes unless the tenant's `content_capture` is `full`: `gen_ai.input.messages`,
`gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`.

`subject_id` is never a span attribute. Use `aep.subject.ref` — the pseudonymous `subject_ref` from §15.

### 17.3 Metrics

All counters end `_total`; all durations are histograms in seconds. Labels are bounded sets only — never a
request id, subject, or free text. `tenant` is a label only while the tenant count is bounded (ADR-013).

| Metric | Type | Labels |
|---|---|---|
| `aep_requests_total` | counter | `tenant`, `channel`, `execution_mode`, `status` |
| `aep_request_duration_seconds` | histogram | `execution_mode`, `status` |
| `aep_stage_duration_seconds` | histogram | `stage` (`context`,`intent`,`route`,`policy`,`plan`,`execute`,`respond`) |
| `aep_executions_in_flight` | gauge | `engine` |
| `aep_intent_classifications_total` | counter | `classifier` (`rules`,`example`,`llm`,`rules+llm`), `outcome` (`accepted`,`ambiguous`,`unknown`,`fallback`) |
| `aep_entity_lookups_total` | counter | `outcome` (`resolved`,`ambiguous`,`not_found`,`failed`) |
| `aep_request_feedback_total` | counter | `rating`, `reason` |
| `aep_semantic_operations_total` | counter | `model`, `operation` (`describe`,`values`,`query`), `outcome` (`ok`,`invalid`,`denied`,`error`) |
| `aep_semantic_value_checks_total` | counter | `model`, `result` (`exact`,`normalised`,`unknown`,`unchecked`) |
| `aep_semantic_verified_total` | counter | `model`, `verified` (`true`,`false`) — one per successful `query` |
| `aep_semantic_rows` | histogram | `model` |
| `aep_clarifications_total` | counter | `reason` |
| `aep_plan_validations_total` | counter | `source`, `outcome`, `code` |
| `aep_planner_outcomes_total` | counter | `intent`, `outcome` (`first_try`,`revised`,`rejected`,`not_possible`,`unavailable`) |
| `aep_compound_requests_total` | counter | `handling` (`answered`,`asked`), `parts` |
| `aep_compound_parts_total` | counter | `status` (`answered`,`failed`,`needs_input`,`deferred`,`refused`), `reason` |
| `aep_agent_runs_total` | counter | `agent`, `status`, `stop_reason` |
| `aep_agent_steps` | histogram | `agent` |
| `aep_agent_duplicate_calls_total` | counter | `agent` |
| `aep_tasks_total` | counter | `status` |
| `aep_workflows_total` | counter | `engine`, `status` |
| `aep_tool_executions_total` | counter | `tool`, `status` |
| `aep_tool_duration_seconds` | histogram | `tool` |
| `aep_tool_retries_total` | counter | `tool`, `code` |
| `aep_model_calls_total` | counter | `profile`, `purpose`, `status` |
| `aep_model_tokens_total` | counter | `profile`, `direction` (`input`,`output`,`cached`), `tenant` |
| `aep_model_cost_usd_total` | counter | `profile`, `tenant` |
| `aep_policy_decisions_total` | counter | `action`, `allow`, `reason` |
| `aep_policy_duration_seconds` | histogram | — |
| `aep_approvals_total` | counter | `decision` (`approved`,`rejected`,`expired`) |
| `aep_approval_wait_seconds` | histogram | — |
| `aep_guard_findings_total` | counter | `guard`, `action`, `source` |
| `aep_retrieval_results` | histogram | `source` |
| `aep_knowledge_answers_total` | counter | `capability`, `outcome` (`answered`,`partial`,`insufficient`), `stopped_by` (`none`,`no_candidates`,`no_relevant`,`model`,`verification`) |
| `aep_knowledge_gate_total` | counter | `capability`, `gate` (`relevance`,`similarity`,`off`), `result` (`pass`,`stop`) |
| `aep_knowledge_statements_total` | counter | `capability`, `result` (`kept`,`no_valid_quote`,`judge`) |
| `aep_knowledge_query_plans_total` | counter | `capability`, `outcome` (`skipped`,`planned`,`failed`) |
| `aep_knowledge_stage_seconds` | histogram | `stage` (`plan`,`search`,`rerank`,`generate`,`judge`) |
| `aep_knowledge_documents` | gauge | `source`, `status` (`active`,`quarantined`,`expired`) — set by ingestion and the daily sweep |
| `aep_knowledge_sync_age_seconds` | gauge | `source` — time since `acl_synced_at`, for `push` sources |
| `aep_registry_revision` | gauge | — |

---

## 18. Transaction token

A short-lived signed JWT the platform mints so first-party services (Cube, the collections API) can make their
own authorization decisions on the *user's* identity and attributes, on both synchronous and durable paths.
The pattern follows the IETF OAuth "Transaction Tokens" draft. Design and threat analysis: 04-security-governance §3.4.

Header: `{ "alg": "RS256", "typ": "txntoken+jwt", "kid": "<AEP_TXN_KEY_ID>" }`

```json
{
  "iss": "aep-tts",
  "aud": "cube",
  "iat": 1796523330, "exp": 1796523450,
  "jti": "txn_01JE…",
  "txn": "req_01JE7T2K9Q4M8XW3V5C6B7N8P9",
  "sub": "8f1c…",
  "tenant_id": "acme",
  "roles": ["employee", "collections_analyst"],
  "groups": ["employee", "collections_analyst"],
  "team": "early_stage",
  "act": { "sub": "collections.analyst_agent", "tool": "cube.query.load" },
  "purpose": "collections.metrics.query",
  "azd": { "capability_id": "collections.metrics.query", "tool_execution_id": "tex_…" }
}
```

| Claim | Rule |
|---|---|
| `aud` | Exactly one audience, and it must be listed in the tool manifest's `connector.auth.audiences` |
| `exp` | `iat + AEP_TXN_TTL_S` (default 120 seconds, maximum 300) |
| `sub`, `tenant_id`, `roles`, attribute claims | From the `Principal` (synchronous path) or the `PrincipalSnapshot` (durable path) |
| `groups` | A copy of `roles`, present because Cube's access policies key on groups |
| `act` | The acting agent and tool, from the actor chain |
| `txn` | The platform request id, for correlation in the downstream service's logs |

Minted only inside the tool gateway, after policy has allowed the call (pipeline step 9). Verified by the
downstream service against `GET /v1/.well-known/jwks.json`. A transaction token is never returned to a user,
a model, or a third-party service.

---

## 19. Configuration

`aep.common.settings.Settings` (pydantic-settings, prefix `AEP_`). Every variable has a default that works with
the local compose stack. Secrets have no default outside `dev`/`test`.

| Variable | Default (local) | Purpose |
|---|---|---|
| `AEP_ENV` | `dev` | `dev` \| `test` \| `staging` \| `prod`. Several dev-only switches are refused outside `dev`/`test`. |
| `AEP_HTTP_PORT` | `8100` | API listener |
| `AEP_METRICS_PORT` | `9464` | Internal Prometheus listener |
| `AEP_LOG_LEVEL` | `INFO` | |
| `AEP_CORS_ORIGINS` | `http://localhost:3000,http://localhost:5173` | |
| `AEP_DB_RUNTIME_URL` | `postgresql+asyncpg://aep_app:aep_app@localhost:5432/aep` | Runtime pool |
| `AEP_DB_CONTROL_URL` | `postgresql+asyncpg://aep_control:aep_control@localhost:5432/aep` | Control-plane pool |
| `AEP_DB_OPS_URL` | `postgresql+asyncpg://aep_ops:aep_ops@localhost:5432/aep` | Worker maintenance pool |
| `AEP_DB_MIGRATIONS_URL` | `postgresql+psycopg://aep_migrator:aep_migrator@localhost:5432/aep` | Alembic only |
| `AEP_VALKEY_URL` | `redis://localhost:6379/0` | Rate limits, short-lived caches |
| `AEP_AUTH_ISSUER` | `http://localhost:8180/realms/aep` | Expected `iss` |
| `AEP_AUTH_JWKS_URL` | `http://localhost:8180/realms/aep/protocol/openid-connect/certs` | In compose: `http://keycloak:8080/…` |
| `AEP_AUTH_AUDIENCE` | `aep-api` | Expected `aud` |
| `AEP_AUTH_ALGORITHMS` | `RS256` | |
| `AEP_AUTH_TENANT_CLAIM` | `organization` | |
| `AEP_AUTH_ROLES_CLAIM` | `roles` | |
| `AEP_AUTH_ATTRIBUTE_CLAIMS` | `team,department,region` | Whitelist copied into `Principal.attributes` |
| `AEP_AUTH_LEEWAY_SECONDS` | `30` | Clock-skew tolerance |
| `AEP_POLICY_ENGINE` | `opa` | `opa` \| `static` (`static` only when `AEP_ENV=test`) |
| `AEP_OPA_URL` | `http://localhost:8181` | |
| `AEP_POLICY_TIMEOUT_MS` | `500` | |
| `AEP_MODEL_GATEWAY` | `litellm` | `litellm` \| `fake` (`fake` only when `AEP_ENV=test`) |
| `AEP_MODEL_GATEWAY_URL` | `http://localhost:4001/v1` | |
| `AEP_MODEL_GATEWAY_KEY` | `sk-aep-dev-master` | Dev only; per-tenant keys in WP-7.3 |
| `AEP_MODEL_TIMEOUT_SECONDS` | `30` | |
| `AEP_EMBEDDING_DIM` | `1024` | Must match `knowledge.chunks.embedding` |
| `AEP_KNOWLEDGE_MAX_DOCUMENT_BYTES` | `20971520` | Largest document the ingestion API and the parsers accept (§14.6) |
| `AEP_KNOWLEDGE_PARSE_TIMEOUT_SECONDS` | `120` | Per-document limit for a parser run in the worker (05 §10.1) |
| `AEP_KNOWLEDGE_MAX_PAGES` | `500` | A parsed document with more pages is rejected |
| `AEP_KNOWLEDGE_SWEEP_MAX_SHARE` | `0.3` | A `sync` that would delete a larger share of a source is refused (§14.6) |
| `AEP_DURABLE_ENGINE` | `none` | `none` \| `temporal` |
| `AEP_TEMPORAL_ADDRESS` | `localhost:7233` | |
| `AEP_TEMPORAL_NAMESPACE` | `aep` | |
| `AEP_TEMPORAL_TASK_QUEUE` | `aep-main` | |
| `AEP_SYNC_TIMEOUT_S` | `25` | Inline execution ceiling |
| `AEP_COMPOUND_MAX_PARTS` | `3` | Parts of one message that are routed (2–5); later parts are listed, not started (§8.7) |
| `AEP_REVIEW_COLLECT_LAG_SECONDS` | `300` | The review collector ignores requests newer than this, so it never reads one still in progress |
| `AEP_AGENT_CONTEXT_MAX_CHARS` | `12000` | Ceiling on the serialised result of one agent `context` call (05 §8) |
| `AEP_SEMANTIC_META_TTL_SECONDS` | `60` | Per-caller cache of a semantic model's visible members (§11.6) |
| `AEP_SEMANTIC_VALUES_TTL_SECONDS` | `600` | Per-caller cache of enumerated values and value lookups (§11.6) |
| `AEP_PACKS_DIR` | `../domain_packs` | Where pack directories are found |
| `AEP_PACKS_AUTOLOAD` | `sample_pack` | Comma list installed at start-up. Refused when `AEP_ENV=prod`. |
| `AEP_REGISTRY_AUTO_APPROVE` | `true` in `dev`/`test`, else `false` | Fast-forwards autoloaded packs to `active`. Refused when `AEP_ENV=prod`. |
| `AEP_TXN_ISSUER` | `aep-tts` | |
| `AEP_TXN_SIGNING_KEY_FILE` | `./.dev/txn_signing_key.pem` | RSA 2048 private key; generated by `make aep-dev-keys` |
| `AEP_TXN_KEY_ID` | `dev-1` | |
| `AEP_TXN_TTL_S` | `120` | Maximum 300 |
| `AEP_TXN_RETIRING_KEYS` | *(empty)* | `kid=path` pairs of public keys that stay in the published key set during rotation |
| `AEP_FIRST_PARTY_HOSTS` | `api,cube` | Hosts that may receive a transaction token; a tool using `transaction_token` must list only these |
| `AEP_PACK_TRUSTED_SIGNERS` | *(empty)* | Signer identities accepted on pack bundles (08 §10). Required outside `dev`/`test`. |
| `AEP_MODEL_KEY_SECRET` | `dev-only-model-key-secret` | Secret from which each tenant's model-gateway key is derived (WP-7.3). Dev default refused elsewhere. |
| `AEP_SECRETS_BACKEND` | `env` | `env` \| `file` \| `openbao` |
| `AEP_OBJECT_STORE_URL` | `file://./.dev/objects` | Payloads over 1 MiB |
| `AEP_EGRESS_PROXY_URL` | *(empty)* | When set, all tool HTTP goes through it |
| `AEP_CONTENT_CAPTURE` | `metadata_only` | Platform ceiling; a tenant may not exceed it |
| `AEP_OTEL_ENABLED` | `true` | |
| `AEP_TRACE_UI_URL_TEMPLATE` | `http://localhost:3001/explore?left={"datasource":"tempo","queries":[{"query":"{trace_id}"}]}` | Link returned by `GET /v1/traces/{trace_id}` |
| `AEP_GIT_SHA` | *(empty)* | Build identifier stamped on evaluation runs and telemetry; set by CI |
| `AEP_EVAL_WAREHOUSE_URL` | *(empty)* | Read-only warehouse connection used **only** by `semantic_query` evaluation suites to run human-written reference SQL |
| `AEP_EVAL_GATE_MODE` | `mock` in `dev`/`test`, else `live` | Which evaluation mode must have passed before a pack release is activated (08 §9) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://localhost:4318` | Standard OpenTelemetry variable |
| `OTEL_SERVICE_NAME` | `aep-api` / `aep-worker` | |

Start-up validation (`Settings.validate_for_env()`), each a unit test: outside `dev`/`test` the service refuses
to start if any of these hold — `AEP_POLICY_ENGINE=static`; `AEP_MODEL_GATEWAY=fake`;
`AEP_REGISTRY_AUTO_APPROVE=true`; `AEP_PACKS_AUTOLOAD` non-empty; a database URL containing a default dev
password; `AEP_MODEL_GATEWAY_KEY` equal to the dev key; `AEP_CONTENT_CAPTURE=full`.
