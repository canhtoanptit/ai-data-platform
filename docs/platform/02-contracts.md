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
| Interface description | The OpenAPI 3.1 document of the public interface is a contract (§1.1): committed, versioned, checked for drift and for breaking changes |

### 1.1 The interface description

The platform's HTTP interface is described by one OpenAPI 3.1 document, `aep/openapi/openapi.json`, generated from the application
(`aep openapi export`) in canonical form — sorted keys, two-space indent, one trailing newline — and committed
([ADR-028](../decisions/ADR-028-interface-description-clients-and-command-line.md)). It is the input of the Python and TypeScript clients, of the console and of `aepctl`'s typed layer; a client is never written
against what the code happens to do. Rules:

1. **Every operation** has exactly one tag (the router's name), a summary and an `operationId` of the form `<tag>_<function name>`, unique across the document and matching `^[a-z][a-z0-9_]*$`. An operation id is part of the contract: renaming one changes every
   generated client's method name.
2. **Every 4xx and 5xx response** names the Problem Details schema of §4.1 with media type `application/problem+json`. A `POST` that accepts `Idempotency-Key` (§5) declares it as a header parameter. Every list endpoint answers a `Page` shape (`items`, `next_cursor`).
3. A route that needs a recent sign-in (§6) carries `x-aep-recent-sign-in`; a route that is open to the client command line for a person (`POST` and the other non-`GET` methods; §6, "The command line") carries `x-aep-cli: true`; the security scheme is HTTP bearer, JWT.
4. **`info.version`** is the interface's own version (semantic), not the platform's (`aep.__version__`): an additive change raises the minor, a correction the patch. A change that breaks a client of the last release is not made inside `/v1`; if one
   is ever needed it is a new path prefix and a new major, recorded in an ADR and listed, with its number, in `aep/openapi/acknowledged.yaml`.
5. **Checks** (CI and `make aep-openapi-check`, `aep-openapi-compat`): the committed file equals what the code produces; `oasdiff breaking … --fail-on ERR` between `aep/openapi/released.json` — the description as of the last release, a committed file that the release procedure replaces in the release's own commit (07 §6.3); until the first release there is none, the job says so and passes — and the working copy reports nothing that is not acknowledged (warnings are printed and do not fail); the generated
   clients equal what the generators produce from the file. **What the check sees is the shape of requests and responses.** It does not see behaviour, permissions, the event types of §5.4 or a new refusal; for those a committed snapshot of every operation's permission and marks, and of the event types, is compared in a test (`test_route_rules_snapshot`), so that a change to them shows in review.
6. What the document cannot express is written by hand in the clients: the event stream of §5.4 (`text/event-stream`; the event shapes are §5.4's), the bundle upload as a stream, and the rules stated only in prose.
7. The running platform does not serve the document outside `dev` and `test` (`/openapi.json` and `/docs` are off); it is a release artifact (07 §6.3).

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
| `slk` | Subject lock | `chg` | Administrative change |

Other identifier formats:

| Identifier | Pattern | Example |
|---|---|---|
| Tenant id | `^[a-z0-9][a-z0-9_-]{1,62}$` | `acme` |
| Pack id | `^[a-z][a-z0-9_]{2,40}$` | `collections_pack` |
| Capability / intent / agent / workflow / knowledge-source / semantic-model id | `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_-]*){1,4}$` | `weather.current.read` |
| Tool id | same pattern | `weather-provider.current` is **invalid** (hyphen in first segment); use `weather_provider.current` |
| Task id (inside a plan) | `^[a-z][a-z0-9_]{0,39}$` | `task_q2` |
| Permission | `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$` or the same ending in `.*` | `collections.metrics.read`, `collections.*` |
| Binding principal | `role:<name>`, `group:<path within the organization>` or `service:<client id>` | `role:collections_analyst`, `group:/finance/collections-leads`, `service:kb-sync-acme` |
| Service client id | The identity provider's client id, `^[a-z0-9][a-z0-9_-]{1,62}$` | `kb-sync-acme` |
| Cell id | `^[a-z0-9][a-z0-9-]{1,30}$` | `eu-1` |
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
    roles: frozenset[str]                 # granted in THIS tenant: organization[<tenant>].realm_access.roles
    groups: frozenset[str] = frozenset()  # organization[<tenant>].groups, paths relative to the organization
    attributes: dict[str, str] = {}       # team, department, region — derived from those groups by prefix
    scopes: frozenset[str] = frozenset()
    authorized_party: str | None = None   # token `azp`: an allowed client, or a registered service client
    token_id: str | None = None           # token `jti`
    auth_time: datetime | None = None
    expires_at: datetime
    permissions: frozenset[str] = frozenset()   # resolved from control.role_bindings, §12.2

    def principals(self) -> list[str]:
        """Access principals for ACL matching, most specific first.

        ['user:<sub>', 'email:<email>', 'role:<r>'..., 'group:<g>'..., 'tenant:<tenant_id>']

        For a service subject the list starts with 'service:<client id>' in place of 'user:<sub>'.

        'email:<email>' (lower-cased) is present only when `email` is set and `email_verified` is true:
        documents synchronised from a source system often name readers by address (§14.5), and an
        unverified address must never match one.
        """
```

**Every fact here was granted by the tenant the token is for.** A person can belong to several organizations;
realm roles and user attributes are the same in all of them. `build_principal` therefore reads roles and
groups only from the resolved tenant's entry of the organization claim, derives attributes from those groups
(`AEP_AUTH_GROUP_ATTRIBUTES`: the last segment of the one group directly under the prefix; none or several →
no value), and ignores any role or attribute claim at the top of a person's token (04 §2.2). A service
subject is the exception that is none: its client is registered to exactly one tenant (§21.5), so its
account's roles, read from `AEP_AUTH_ROLES_CLAIM`, cannot be used anywhere else; it has no groups and no
attributes. `AEP_AUTH_ROLES_SOURCE=claim` reads people's roles and attributes from top-level claims, for an
identity provider whose tokens are already scoped to one tenant.

`subject_type` is `service` when the token's `azp` is a registered service client — and the token is then
required to be that client's own — and `user` when `azp` is an application people sign in through (§21.5).
The list decides; the token's shape does not.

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
    client_id: str | None = None          # the registered client of a service subject; a resumed step needs it for
                                          # the `service:<client id>` principal and for policy's `subject.client_id`
    captured_at: datetime
```

A snapshot is an *input to policy*, not a credential. Every task re-evaluates policy with it, and the worker
refuses to run a task after `workflow_runs.authz_expires_at` (default: 7 days after capture) — an undo
excepted (04 §3.5), which reverses what was allowed when it was done.

A snapshot can only lose. Before each task its roles and groups are intersected with those of the subject's
most recent token when one was seen after `captured_at`, and its attributes are replaced by that token's
(`runtime.subjects`, §21.4); a locked subject or a tenant that is not `active` runs nothing (04 §3.5).

### 3.3 `RequestContext`

Created once per request by the context middleware and passed explicitly to every service call. Never read
identity or tenant from anywhere else.

```python
class RequestContext(BaseModel):
    request_id: str
    trace_id: str                         # 32 hex characters (W3C trace id); 32 zeros until tracing is
                                          # built (WP-7.1) — a request's result and every event of it agree
    tenant_id: str
    principal: Principal
    conversation_id: str | None = None
    channel: Literal["portal", "console", "api", "teams", "slack", "mcp", "a2a", "eval"] = "api"
    locale: str = "en"                    # BCP 47
    timezone: str = "UTC"                 # IANA name
    received_at: datetime
    registry_revision: int
    policy_revision: str
    idempotency_key: str | None = None
    budget: ExecutionBudget
    actor_chain: list[Actor]              # starts as [user, platform]; grows as agents and tools are entered
    taint: Taint = Taint()
    origin: Literal["text", "invoke", "proposal", "service"] = "text"
    confirm_requested: bool = False       # body `options.confirm` (§5.1)
    tenant_settings: TenantSettings       # §3.4, as read for this request: from the tenant cache (at most 60 s old,
                                          # dropped in-process by a settings change, §21.3); never from the token
```

`origin` says who chose the values of the request, and is set once by the request handler: `service` when
`principal.subject_type == "service"`; otherwise `proposal` when the body names a `proposal_id`, `invoke` when
it carries `invoke`, and `text` when it carries `input.text`. One `text` request is not the user's wording:
a message equal, after folding, to a part of a compound request that an assistant turn in the conversation
window deferred or asked about — a sentence the classifier wrote (05 §2.3) — and a reply that continues the
question asked for such a part (§8.5 `part_text`): the request it completes is the part, worded by the
classifier. The router changes its origin to `proposal` — a
model worded it, and the policy's rule for model-chosen values is exactly the one wanted — and stores that,
with any taint the wording brings, on the `requests` row in the transaction that stores the routing
decision, before anything runs. `origin`, `confirm_requested` and the taint a
request starts with (a proposal's, §13.7) are stored on the `requests` row and read back from it whenever a
context is rebuilt on the durable path (05 §6.4) — a workflow resumed days later must not fall back to the
defaults. `origin` is given to policy (§12.1): values a person entered in a form have been seen by that person;
values extracted from a sentence or written by a model have not (04 §6.2).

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
    "monthly_cost_usd": 1000.0,
    "max_concurrent_workflows": 20
  },
  "rate_limits": { "requests_per_minute_per_user": 30, "requests_per_minute_per_tenant": 600 },
  "retention": { "conversation_days": 30, "request_days": 90, "task_output_days": 30,
                 "captured_content_days": 14 },
  "approvals": { "r2_requires_approval": false, "r3_dual_control": false,
                 "default_expiry_seconds": 86400, "decision_max_auth_age_seconds": 900,
                 "authz_window_seconds": 604800,
                 "reminder_after_fraction": 0.5 },
  "notifications": { "webhook_url": null, "secret_ref": null, "link_base": null, "include_summary": false },
  "planning": { "enabled": true },
  "content_capture": "metadata_only",
  "model_policy": { "max_classification_external": "internal" },
  "guards": { "link_allowlist": [], "injection_block_score": 0.95,
              "detection": { "user_input": "observe", "content": "observe" },
              "values": { "email": "enforce", "phone": "observe", "identifier": "enforce" },
              "strict_sources": false, "trusted_sources": [], "review_enabled": false },
  "routing": { "fallback_intent": null, "similarity_fast_accept": false, "compound_requests": "answer" },
  "understanding": { "review_enabled": false, "review_sample_rate": 0.02 },
  "quality": { "review_enabled": false, "review_target_per_week": 30, "double_review_share": 0.0,
               "online_evaluation": "code", "online_judge_budget_usd_per_day": 5.0 },
  "access": { "broad_principals": ["role:employee"] }
}
```

Who may change which key, and which changes wait for a second person, is §21.3. `budget` and `rate_limits`
are the operator's; everything else is the tenant's own. `budget.max_concurrent_workflows` caps the durable
workflows a tenant has running at once (1–500); a start beyond it is `429 rate_limit.exceeded`.
`access.broad_principals` lists the principals that mean "nearly everyone" in this tenant; a sensitive
permission cannot be bound to one (§21.2). The default names the role every member holds. A tenant whose
directory has its own all-staff groups lists them here too (`group:/staff`) — the platform cannot tell that
a group is everybody, though the access report shows how many subjects hold each principal, which is how a
reviewer finds one that was missed.

`routing.fallback_intent` names an intent used when nothing else matched (05 §3.5); `null` means an unmatched
request is refused. `routing.similarity_fast_accept` lets a unanimous similarity match be accepted without the
classifier model. `routing.compound_requests` decides what happens to a message that holds several requests
(§8.7): `answer` runs the parts that can run; `ask` lists the parts and asks for one at a time.
`understanding.review_enabled` opts the tenant in to the review queue (§6, 06 §6.5): it lets
holders of `platform.understanding.review` read questions that were not understood; `review_sample_rate` is the
share of accepted requests added to the queue for spot checks.

`guards` configures §20. `link_allowlist` lists the hosts whose links may appear in a result's text (exact
hosts or `*.suffix`; §20.4). `detection` sets, for the user's own message and for content from outside, whether
a detector's finding is only recorded (`observe`) or also acted on (`enforce`); `injection_block_score`
(0.80–1.0 — nothing below 0.80 is a finding) is the score at or above which `enforce` acts (§20.3). `values` does the same for values in a
result's text that cannot be traced to what the run was given (§20.5). `strict_sources` makes every knowledge
source taint a run, whatever the source declares (§20.7). `trusted_sources` lists the ids of sources that
are not shipped inside a pack and whose `trusted` declaration this tenant accepts; for such a source the
declaration has no effect without it (§20.7). `review_enabled` lets holders of
`platform.guards.review` read a short excerpt of what a guard found (§20.6).

`approvals.decision_max_auth_age_seconds` is how recently an approver must have signed in to decide a tier R3
or tainted action (§13.3; 300–86400). `approvals.reminder_after_fraction` is the share of an approval's lifetime
after which its approvers are reminded once (0.1–0.9). `notifications.webhook_url` is write-only: an address
can carry a credential in its path, so outside the tenant's settings it exists only as
`scheme://host sha256:<16 hex>` — in every answer, held-change summary and change view, and in the audit trail
(§21.3); a value with whitespace in it, as that form has, is not an address and does not validate.
`notifications` configures the built-in notifier
(§13.6): the endpoint that receives a signed message when a person is needed, the secret that signs it, the
base of the link it carries (the console's public address), and whether the rendered action summary is included. With no `webhook_url`
nothing is sent and approvers learn of a request only from their inbox (`GET /v1/approvals?scope=assigned`).

`content_capture` is `metadata_only` (default), `reference` or `full`, in that order, and never above the
platform ceiling `AEP_CONTENT_CAPTURE` (§19). With `reference` the messages and reply of each model call are
kept, after redaction, in the platform's own store for `retention.captured_content_days` (1–30) and are read
only through the request record (§5.11). `full` puts content on spans and exists for development and test
(06 §2.4). `max_classification_external` is the highest data
classification that may be sent to a model profile whose provider is outside the tenant's trust boundary.

`quality` configures the review of answers (§5.11; 06 §6.7). `review_enabled` opts the tenant in: it lets
holders of `platform.quality.review` read sampled and flagged requests with their answers.
`review_target_per_week` (0–500) is the number of randomly sampled requests per capability per week;
`double_review_share` (0–0.5) is the share of those given to a second reviewer. `online_evaluation` is `off`,
`code` (the deterministic checks only) or `judges` (validated judging models also score a sample, 06 §6.8),
and `online_judge_budget_usd_per_day` (0–1000) is the most a day's judging may cost the tenant.

### 3.5 `ExecutionBudget`

```python
class ExecutionBudget(BaseModel):
    # Bounds: max_tasks, max_parallel_tasks and max_runtime_seconds are at least 1 (a run that may release
    # nothing would only wait for its deadline); every other field is at least 0.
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
    untrusted_content: bool = False       # a model in this run may have read text an outsider could have written
    sources: list[str] = []               # 'knowledge:<source_id>', 'tool:<tool_id>',
                                          # 'conversation:<conversation_id>', 'contained:<task_id>'
    contained: list[str] = []             # task ids of bounded outputs this step was given; turns taint
                                          # on only when the step goes outside the enterprise (§20.7)
```

Taint only ever turns on within a run; nothing clears it. What turns it on, the one way a step can keep it
from spreading, and what it changes are in §20.7. Policy uses it (04-security-governance §7.4).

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
def canonical_json(value: object) -> bytes:
    """Deterministic UTF-8 encoding: keys sorted, no insignificant whitespace, non-ASCII kept."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")

def sha256_hex(data: bytes) -> str: ...
```

Rules 1, 2 and 4 below are applied by the function's own encoder, so a caller may pass a `Decimal`, a datetime or
a set; anything else that is not JSON raises `TypeError`.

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

`errors` is present only for validation failures. `reason` is present only on `conflict.state`, `policy.denied`
and `request.invalid`, and only when the refusal has a cause a caller can act on — `stale`, `last_admin`,
`needs_second_person`, `separation_of_duties`, `activation_preconditions`, `client.not_permitted`, `client.cannot_decide` — as a short code, never a value or
a name (for `policy.denied`, the short list of §12.4: the policy engine's own reason codes are not sent); every other code keeps its reasons on the server, and an authentication failure's reason is exactly what
must not be said (04 §3.1). Where §6 and §21 write `details.reason` for one of those three codes, this is the
field. On the same three codes the body may carry, besides `reason`, exactly three more members — each about
the caller's own request, and nothing else of the server's `details`: `cause` (a code, on `superseded`, §21.3),
`problems` (on a refused binding change: at most twenty `{ "rule", "reason", "entry" }` in rule order, §21.2)
and `fields` (the field paths of a settings document that does not validate, §21.3). The allow-list is
explicit in `aep.api.errors`; a test checks that no other key of `details` reaches a body. `detail` never contains another tenant's data, a secret, a stack trace, or text copied from an upstream
service.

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
| `request.method_not_allowed` | 405 | validation | no | The path exists and does not take this method |
| `auth.missing_token` | 401 | authentication | no | No bearer token. The response carries `WWW-Authenticate: Bearer` (RFC 6750 §3) |
| `auth.invalid_token` | 401 | authentication | no | A check of 04 §3.1 failed — signature, issuer, audience, time, subject, token type or calling client. The response carries `WWW-Authenticate: Bearer error="invalid_token"`, the same body and the same headers whatever the cause; the audit event's reason code says which |
| `auth.tenant_unresolved` | 403 | authentication | no | Token carries no usable tenant, or more than one |
| `auth.tenant_suspended` | 403 | authorization | no | Tenant is not `active` (§21.6) |
| `auth.subject_locked` | 403 | authorization | no | The caller's account has been locked in the platform, or its service client disabled (§21.4). The body says only that the account cannot be used |
| `auth.step_up_required` | 401 | authentication | no | The operation needs a more recent sign-in. The response carries the RFC 9470 challenge `WWW-Authenticate: Bearer error="insufficient_user_authentication", max_age="<seconds>"` (§13.3) |
| `auth.unavailable` | 503 | unavailable | yes | The platform cannot verify identity right now: a dependency of authentication — the identity provider's key set, the service-client registry, the tenant lookup or the lock set — cannot be reached and nothing usable is cached (04 §3.1, §3.7). Not a denial of the caller: counted as `aep_auth_unavailable_total{dependency}`, logged at ERROR, never audited. The response carries `Retry-After: 5` |
| `policy.denied` | 403 | policy | no | The policy decision point said no |
| `policy.unavailable` | 503 | unavailable | yes | The policy decision point could not be reached — **fail closed** |
| `resource.not_found` | 404 | not_found | no | Unknown id **or** an id that belongs to another tenant (indistinguishable on purpose) |
| `conflict.idempotency_mismatch` | 409 | conflict | no | Same idempotency key, different payload |
| `conflict.state` | 409 | conflict | no | The resource is not in a state that allows this operation |
| `rate_limit.exceeded` | 429 | rate_limited | yes | Per-user or per-tenant request rate exceeded, or the tenant already has `budget.max_concurrent_workflows` durable workflows running |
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
| `tool.outcome_unknown` | 502 | upstream | no | A side-effecting call timed out, lost its connection after the request was sent, or got a 5xx: it may or may not have happened. Never reported as a plain failure; settled by replay, by reconciliation or by a person (§11.7). The flag is for callers — never send the request again; the orchestrator's own replay is decided by §10.5, not by this column |
| `approval.required` | 202 | policy | no | Execution is paused for approval (carried in results, not as an HTTP error) |
| `approval.mismatch` | 409 | conflict | no | The approved payload hash does not match the action about to run |
| `approval.expired` | 409 | conflict | no | The approval window closed |
| `approval.rejected` | 409 | policy | no | An approver rejected the action |
| `approval.self_approval` | 403 | policy | no | The requester tried to approve their own action |
| `approval.not_authorized` | 403 | authorization | no | The caller is not an eligible approver |
| `approval.incomplete` | 422 | validation | no | A rejection without a reason, or an approval without every acknowledgement ticked |
| `confirmation.declined` | 409 | cancelled | no | The requester cancelled the action when asked to confirm it |
| `confirmation.expired` | 409 | cancelled | no | The requester did not confirm in time; nothing was changed |
| `workflow.deadline_exceeded` | 504 | timeout | no | A run passed its deadline, or its request's `max_runtime_seconds` — a workflow, a plan, or a single capability answered on the direct path |
| `workflow.cancelled` | 409 | cancelled | no | The workflow was cancelled |
| `workflow.durable_engine_unavailable` | 503 | unavailable | yes | The request needs durable execution and no engine is configured or reachable |
| `model.unavailable` | 502 | upstream | yes | The model gateway or provider failed |
| `model.rate_limited` | 429 | rate_limited | yes | The model gateway throttled the call |
| `model.policy_violation` | 403 | policy | no | No permitted model profile for this data classification or residency |
| `model.output_invalid` | 502 | schema | no | Structured output failed validation after the bounded repair attempt |
| `knowledge.unavailable` | 503 | unavailable | yes | The knowledge provider could not be reached |
| `guard.blocked` | 422 | policy | no | A detector's finding refused the content — only in a tenant that set `guards.detection` to `enforce` (§20.3) — or a guard rule failed at `input` (§20.1). The `output` stage never blocks: it removes |
| `plan.*` | — | validation | no | Plan validation failures, §9.3. Never returned as an HTTP error; they drive plan revision or a refusal. This row stands for every code of §9.3: `ERROR_CATALOGUE` has one entry per code, not one named `plan.*` |
| `internal.error` | 500 | internal | no | Unexpected failure. The body carries only the request id. |

Python: `aep.common.errors.PlatformError(code, message=None, *, details=None, cause=None)` is the base exception
(`message` defaults to the catalogue's); the catalogue is a dict `ERROR_CATALOGUE: dict[str, ErrorSpec]` so the HTTP
status, category and retryable flag have exactly one home. An `ErrorSpec` also holds the code's `title` (the
problem body's `title`, §4.1) and its default user-facing `message`. The `plan.*` entries carry status `422`, so a
stray raise still maps to a well-formed answer; the table's `—` means they are never returned as an HTTP error. Raising a code that is not in the catalogue is a programming error and fails a unit test
(`test_every_raised_code_is_catalogued`).

---

## 5. Runtime API

**What a request body may contain** — every route, this section's and §6's. JSON is parsed by
`aep.api.body.strict_loads`, in one place for every route (`StrictJsonRoute`): `NaN`, `Infinity`,
`-Infinity`, a literal that overflows to infinity (`1e999`) and an integer outside the signed 64-bit range are
`422 request.invalid`, as any body that is not JSON is. Nothing is coerced: a JSON string is never accepted for
a boolean or a number, nor a number for a boolean (`{"enabled": "yes"}` is `422`); every body model derives
from `aep.api.body.StrictBody`, which validates strictly, and a test walks the routes and fails for a body model with a
lax `bool`, `int` or `float`. A person's sentence — a `reason`, a `comment`, a `purpose` — has its surrounding
whitespace removed first and is then held to its minimum and maximum, and stored so. A version sent in a header
(`If-Match` for settings) is 1 to 18 digits.

Base path `/v1`. Every endpoint except the health probes requires `Authorization: Bearer <access token>`.
A token is accepted only in the `Authorization` header: one sent as a query parameter (`?access_token=`), a
form field or a cookie is not read, and the request is `401 auth.missing_token` (RFC 6750 §2.1 only).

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
| `conversation_id` | string \| null | Must belong to the caller. Null creates a new conversation — except for a machine's request (`origin = service`), which has none and creates none (05 §2.4). |
| `input.text` | string | 1–4000 characters after trimming, and measured again after the cleaning of 05 §2.2 step 3. Required unless `invoke` is set; exactly one of the two. A machine (`origin = service`) sends none: `input.text` from a service principal is `422 request.invalid`, reason `machine_text` (05 §2.4). |
| `invoke` | object \| null | `{ "capability_id": "...", "arguments": { ... } }` (`arguments` may be omitted and is then `{}`), or `{ "proposal_id": "pa_…" }` to start an action an agent proposed (§13.7) — then `capability_id` and `arguments` must be absent: the stored ones are used. Skips intent classification; **does not** skip routing, policy, confirmation, approval or validation. |
| `mode` | `auto` \| `async` | `auto`: when the selected engine is the inline one (05 §6.5), wait for the answer for up to `AEP_SYNC_TIMEOUT_S` and return it; otherwise `202`. `async`: always `202`; it needs the durable engine, and without one the request fails with `workflow.durable_engine_unavailable`. |
| `options.route_only` | bool, default `false` | Classify and route, then stop: the result has `status = completed`, a full `routing` object and no `output`. Nothing is executed. Used by routing evaluations and for debugging. |
| `options.plan_only` | bool, default `false` | Classify, route, build the plan (compile the workflow, call the planner, or assemble the parts of a compound request), validate it, then stop: the result has `status = completed`, `routing`, a `plan` object (§5.2) and no `output`. Nothing is executed and no approval is created. For a request that routes to a single read it behaves as `route_only`. Used by planner evaluations and by channels that show a workflow before it is started. |
| `options.confirm` | bool, default `false` | Ask the requester to confirm the resolved action before the first side-effecting step, whatever the origin — unless the capability's `confirmation.mode` is `never` (§13.4). A channel that fills `invoke.arguments` from anything other than what its user entered or selected — a model, a parsed document — must set it. |
| `locale`, `timezone` | string | Optional. Resolution order: body → `Accept-Language` → user preference → tenant default. |
| `channel` | enum | Defaults to `api`. |
| `client_context` | object | ≤ 4 KiB. Opaque to the platform, echoed in events. Never used for authorization. |

Responses:

- `200 OK` — a `RequestResult` whose `status` is `completed`, `waiting_input` or `refused`.
- `202 Accepted` — `{ "request_id", "status", "status_url", "events_url" }` with a `Location` header.
- `4xx` / `5xx` — Problem Details (§4).

**A repeat of an `Idempotency-Key` whose first request is still running** answers `202` with the same
`request_id` (and `200` with the stored result once it has finished); the first body is what counts — the same key
with another body is `409 conflict.idempotency_mismatch`.

**A read that takes longer than the call waits is not a failure.** `AEP_SYNC_TIMEOUT_S` is how long the
HTTP call waits for an inline run — set below the timeout of whatever stands in front of the API — and not
how long the run may take. An inline run that has not finished by then goes on in the API process, up to
the request's `max_runtime_seconds`, and the call answers `202` exactly as above; the client follows
`events_url` or reads `status_url`, as it already must for an approval. An agent that needs forty seconds
is therefore answered, not timed out. Only reads run inline (§10.6), so a run lost with its process changed
nothing: the janitor marks it `failed` with `internal.error`, which is retryable — with a **new**
`Idempotency-Key`: the old key goes on returning the stored result, failure included. A read that runs past
`max_runtime_seconds` ends `failed` with `workflow.deadline_exceeded`. So that the wait cannot be used to
pile up work, a subject may have at most `AEP_INLINE_DETACHED_MAX_PER_SUBJECT` runs that have outlived the
wait — whether their caller was answered `202` or simply left; the next request is
`429 rate_limit.exceeded`.

### 5.2 `RequestResult`

```json
{
  "request_id": "req_01JE7T2K9Q4M8XW3V5C6B7N8P9",
  "conversation_id": "conv_01JE7T2K7H…",
  "status": "completed",
  "routing": {
    "intent": "weather.current_conditions",
    "intent_title": "Current weather conditions",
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
    "proposed_actions": [],
    "warnings": []
  },
  "clarification": null,
  "confirmation": null,
  "approval": null,
  "workflow": null,
  "error": null,
  "usage": { "model_calls": 0, "tool_calls": 1, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "cost_usd": "0.000000", "latency_ms": 84 },
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "created_at": "2026-12-06T02:15:30.123Z",
  "completed_at": "2026-12-06T02:15:30.207Z"
}
```

`status` values: `received | running | waiting_input | waiting_confirmation | waiting_approval | completed | failed | refused | cancelled | expired`.

`waiting_confirmation` is a view, not a stored state. The stored status of the request, its workflow and its
task is `waiting_approval` whenever a step waits for a decision on its authorization record (§13); the API
reports `waiting_confirmation`, here and in `workflow.status`, while that record's status is
`awaiting_confirmation` — the requester is the one being waited for.

| Field | Present when |
|---|---|
| `output` | `completed` |
| `clarification` | `waiting_input` — `{ "question", "missing": ["location"], "options": ["Hanoi", "Da Nang"] }` |
| `confirmation` | `waiting_confirmation` — `{ "approval_id", "prompt", "summary", "consequences", "payload", "payload_hash", "reversible", "undo", "later_steps", "approval_follows", "expires_at" }` (§13.4). `prompt` is the localised sentence a text channel shows; `approval_follows` says whether someone else must approve after the requester confirms |
| `approval` | `waiting_approval` — `{ "approval_id", "status", "expires_at", "summary" }` |
| `workflow` | Any multi-step or durable execution — `{ "workflow_id", "status", "tasks": [ { "task_id", "capability_id", "title", "status" } ] }` |
| `plan` | `options.plan_only` — `{ "plan_id", "source", "tasks": [ { "task_id", "capability_id", "title", "depends_on", "input", "input_bindings" } ], "validation": { "valid", "issues", "approvals_required", "estimated" } }`; `issues` are the validator's `PlanIssue` objects (§9.3: code, task, message, details — never a value of the plan); `input` is redacted as it would be in `task_runs`. For a planned request it is the last stored attempt, so a plan the planner could not make valid is shown with its issues; a task whose capability the validator did not resolve (check 3 or check 4 refused it) is shown by the id as it was written, with no title looked up and no input |
| `error` | `failed`, `refused`, `expired` — an `ErrorInfo` (§3.8) |

`citations[]`: `{ "source_id", "document_id", "title", "uri", "version", "chunk_id", "snippet" }`.

`artifacts[]`: `{ "kind": "table" | "json", "title", "capability_id", "output_ref", "data" }` — tool results shown
to the user as they were returned, never re-typed by a model (05 §8). `kind` is `table` when `data` has a
top-level `rows` array — the same definition of a table as the one a result is shortened by (05 §8) — and
`json` otherwise; `columns`, when the result has it, names and orders the columns, and without it a channel
takes them from the rows. One rule, whatever made the artifact: an agent's cited result, a plan's leaf
output or a part of a compound request.

`proposed_actions[]`: actions an agent proposes and the user may start (§13.7):
`{ "proposal_id", "capability_id", "title", "summary", "arguments", "tainted", "expires_at" }`. `title` and
`summary` are rendered by the platform from the capability's manifest; `arguments` are display-redacted.
Nothing has been executed, requested or reserved. The user starts one with
`POST /v1/requests { "invoke": { "proposal_id": … } }`.

`parts[]` (inside `output`, compound requests only — §8.7): one entry per part of the message, in order:
`{ "index", "text", "status", "reason", "intent", "capability", "output", "clarification", "error" }`. `status`
is `answered`, `failed`, `needs_input`, `deferred` or `refused`. `output` has the shape of a top-level `output`
without `parts` and is present for `answered`; `clarification` for `needs_input`; `error` for `failed` and
`refused`; `reason` (`own_request`, `depends_on_previous`, `too_many_parts`) for `deferred`. The top-level
`text` is the parts' texts joined by a template; the top-level `data`, `citations`, `artifacts` and
`interpretation` are empty, and `warnings` contains `compound_answer`. A channel renders `parts`, each with
its own citations, artifacts and interpretation. When the decision holds the reason code `parts_dropped` the
message held more requests than the classifier keeps: the top-level `text` ends with the sentence
`compound.more_parts`, because those requests are in no entry of `parts` and the user must not take silence
for an answer.

`interpretation`: a one-line, human-readable statement of **what was executed** — for a metric answer, the
measures, grouping, filters and the resolved dates (§11.6). It is built deterministically by the tool that ran,
never written by a model: the renderer copies the top-level string `interpretation` from the tool output (direct
tool path) or from each cited evidence output (agent path, joined with a line break); `null` when no output has
one. A copied string is folded to one line — every line break and run of whitespace becomes one space — and
cut at 500 characters: what a tool returned is shown as the one line it is meant to be, and cannot add lines
to a list of them. It is stored with the assistant message (`messages.content_meta.interpretation`) and included in the
conversation history an agent with session memory receives, which is what makes "and for 90+ only?" resolvable.
For a retrieval answer it is the localised phrase `Searched for: "<question>"` when the query planner rewrote
the message (`RagAnswer.question`, §14.3–§14.4) and `null` when the message was searched as written. That is
the one interpretation a model writes: it is a search text, it passes the output guards, and showing it is how
a user catches a follow-up that was resolved to the wrong subject. For a planned request it is a numbered list,
one line per executed task in plan order, built by template: `<n>. <capability title>` followed by `: ` and
the task output's own `interpretation` when it has one, otherwise by up to three of the task's literal scalar
arguments in brackets (`name: value`, values cut at 40 characters). A task output's own string is folded to
one line and cut at 200 characters before it is copied, so a tool's text cannot add a line to the list. A task
that did not succeed is marked `(skipped)`, `(failed)` or `(cancelled)` (05 §5.4).

`warnings[]`: machine-readable flags a channel should surface: `ungrounded_numbers`, `limit_exceeded` (an
agent answered on its last permitted step, 05 §8), `degraded_classification` (the request's routing decision
holds the reason code of that name, §8.4 — added where every request ends, so it is on the answer of every
path; in a compound answer on each part whose own decision holds it, and on the top level when any does),
`content_removed`,
`partial_answer` (a retrieval answer with outcome `partial`, §14.4), `compound_answer`, `outcome_unknown` (a
step may or may not have changed the system of record — §11.7; the text tells the user not to repeat it).
`content_removed` means an output guard took something out of the text — an image, a link, a value it could
not trace (§20.4, §20.5); the text says where with `[link removed]` or `[removed]`.

`routing.entities` values carry `value`, `raw`, `type` and, for entities resolved from a system of record,
`label` (the human-readable name). `routing.intent_title` is the title of the intent's manifest, null when no
intent was matched. A channel should show the user how the request was understood — the intent's
title and the entity labels — and, when present, `output.interpretation`, next to the answer and not behind a
click.

### 5.3 `GET /v1/requests/{request_id}`

Returns the current `RequestResult`. Callers other than the request owner receive `404 resource.not_found`,
an auditor too (`request.read` is the owner's, §12.3): another person's request is read as the inspector's
record (§5.11).

### 5.4 `GET /v1/requests/{request_id}/events`

Server-Sent Events stream of progress. One SSE message per event:

```
id: evt_01JE7T2M0V9W1X2Y3Z4A5B6C7D
event: task.status_changed
data: {"event_id":"evt_…","type":"task.status_changed","tenant_id":"acme","request_id":"req_…","occurred_at":"…","data":{"workflow_id":"wf_…","task_id":"task_q2","status":"succeeded"}}
```

Event types on this stream: `request.accepted`, `routing.decided`, `plan.validated`, `task.status_changed`,
`confirmation.requested`, `confirmation.decided`, `approval.requested`, `approval.decided`,
`output.delta` (`{ "text": "…" }`), `request.completed`,
`request.failed`. The stream closes after a terminal event. A stream is also bounded: one subject holds at
most `AEP_STREAM_MAX_PER_SUBJECT` streams open at once in one API process (one more is `429
rate_limit.exceeded` with `Retry-After: 5`), and a stream lives at most `AEP_STREAM_MAX_SECONDS`, after which
the server writes `retry: 1000` and ends it without a terminal event — the client resumes with
`Last-Event-ID`, which is how it must treat any stream that ends without one. One outbox event belongs to no request and is on
no request's stream: `tenant.budget_warning` (`data`: the limit, the period and the share used), written
once per period when a tenant crosses 80 % of a budget, for the event bus and the notification sender.

The SSE `id` is the event's `event_id`. Events are read from `runtime.outbox` in (`created_at`, `event_id`)
order, so `Last-Event-ID` resumes after that event. In the first release `output.delta` is emitted **once** per
request, carrying the complete rendered text; token-by-token streaming is a later addition that will not change
the event shape.

### 5.5 Conversations

| Method and path | Purpose | Notes |
|---|---|---|
| `POST /v1/conversations` | Create | Body `CreateConversation` → `201` `ConversationView`, with `Location: /v1/conversations/{id}`. Counts against the request rate limits (05 §2.1 step 4). A machine has none: `422 request.invalid`, reason `machine_conversation` |
| `GET /v1/conversations` | List the caller's conversations, most recently updated first | `?limit=20&cursor=` → `ConversationPage` |
| `GET /v1/conversations/{id}` | Metadata + pending clarification | Owner only → `ConversationView` |
| `GET /v1/conversations/{id}/messages` | Messages, oldest first | `?limit=50&cursor=` → `MessagePage` |
| `DELETE /v1/conversations/{id}` | Delete the conversation and its messages now | `204`. Audit event `conversation.deleted`. |

A conversation that is not the caller's, is in another tenant or does not exist is `404 resource.not_found` —
one query, one answer. Deleting a conversation keeps its requests, with `conversation_id` null.

```python
class CreateConversation(StrictBody):          # the body of POST
    title: str = ""                            # trimmed, at most 200 characters
    channel: Channel = "api"                   # as RequestBody.channel (§5.1)

class ConversationView(BaseModel):
    conversation_id: str                       # conv_<ulid>
    channel: str
    title: str                                 # "" when none was given
    status: Literal["open", "closed"]
    pending_clarification: PendingClarification | None   # §8.5; null when none, or when it has expired
    created_at: datetime
    updated_at: datetime                       # moved by every message
    expires_at: datetime                       # the retention deadline, moved by every message (03 §13)

class MessageView(BaseModel):
    message_id: str                            # msg_<ulid>
    request_id: str | None                     # the request the message belongs to
    role: Literal["user", "assistant", "system", "tool"]
    content: str                               # as stored: normalised, redacted
    interpretation: str | None                 # §5.2; assistant messages only, otherwise null
    created_at: datetime

class ConversationPage(BaseModel):  items: list[ConversationView]; next_cursor: str | None
class MessagePage(BaseModel):       items: list[MessageView];      next_cursor: str | None
```

Lists answer `{ "items": [...], "next_cursor": "…" | null }`. `limit` is 1–100 for conversations (default 20)
and 1–200 for messages (default 50); another value is `422`. `cursor` is opaque, at most 256 characters: it
names the position of the last item shown (its `updated_at` or `created_at`, and its id), so the next page
continues after it even if conversations are added meanwhile; `next_cursor` is null on the last page. A cursor
the platform did not issue is `422 request.invalid`.

Not exposed, on purpose: the rolling `summary`, `summary_through`, `summary_taint` and a message's `taint`
(`content_meta.taint`) and `offered` — the taint and the wording the platform offered are inputs to the next
request's routing (05 §2.3), not something a channel acts on; `token_count`; and the rest of `content_meta`
(citations and the status are on the request's `RequestResult`, §5.2).

### 5.6 Workflows

| Method and path | Purpose |
|---|---|
| `GET /v1/workflows/{workflow_id}` | Status and task list |
| `POST /v1/workflows/{workflow_id}/cancel` | Request cancellation. `202`. Idempotent. `409 conflict.state` if already terminal. Body `{ "reason": str }` — required, 1–500 characters after trimming (`422 request.invalid` otherwise); read by the person who cancels and never stored as text. |

### 5.7 Confirmations and approvals

| Method and path | Purpose |
|---|---|
| `GET /v1/approvals?status=pending&scope=mine\|assigned` | `mine`: requested by the caller, in any status asked for (`status=awaiting_confirmation` lists what the caller has still to confirm). `assigned`: `pending` records the caller is an eligible approver of and did not request. Each item: `{ "approval_id", "status", "capability_id", "title", "action_summary", "requested_by", "route", "step_up", "created_at", "expires_at", "request_id" }` — the record of §13.2 without its payload, evidence, consequences, acknowledgements and decisions; cursor. Listing is not reading: only `GET /v1/approvals/{approval_id}` records a first view |
| `GET /v1/approvals/{approval_id}` | The structured record (§13.2). The first read by an eligible approver is recorded (§13.5). |
| `POST /v1/approvals/{approval_id}/confirmation` | The requester confirms or cancels their own action (§13.4) |
| `POST /v1/approvals/{approval_id}/decision` | An approver approves or rejects (§13.3) |

Confirmation body:

```json
{ "decision": "confirm", "payload_hash": "9f2c…e1" }
```

`decision` is `confirm` or `cancel`. Responses: `200` with the updated record; `409 approval.mismatch`;
`409 confirmation.expired`; `409 conflict.state` when the record is not awaiting confirmation;
`404 resource.not_found` for anyone but the requester.

Decision body:

```json
{ "decision": "approve", "comment": "Checked against PO budget.", "payload_hash": "9f2c…e1", "acknowledged": [0] }
```

`payload_hash` is **required** in both bodies and must equal the stored hash. It proves the person decided on
the payload that was displayed. `acknowledged` lists the positions of the record's `acknowledgements` the
approver ticked; an approval must list all of them. A rejection must carry a `comment`. Responses: `200` with
the updated record; `409 approval.mismatch`; `409 approval.expired`; `403 approval.self_approval`;
`403 approval.not_authorized`; `422 approval.incomplete`; `401 auth.step_up_required` with the challenge
header when the record needs a recent sign-in; `409 conflict.state` when already decided;
`404 resource.not_found` for an approver while the record still awaits its requester's confirmation — it is
not visible to them yet.

### 5.8 The caller and their preferences

`GET /v1/me` returns the caller as the platform sees them, so a channel can show or hide features and ask for
a fresh sign-in before a form instead of after it:

```json
{ "subject_id": "8f1c…", "tenant_id": "acme", "username": "alice", "roles": ["…"], "permissions": ["…"],
  "tenant": { "tenant_id": "acme", "display_name": "Acme Finance" },
  "plane": "tenant",
  "environment": "dev",
  "auth_time": 1798190000,
  "recent_sign_in": { "admin_max_age_seconds": 900, "approval_max_age_seconds": 900 },
  "features": { "quality_review": true, "guards_review": false, "understanding_review": false } }
```

`environment` is `AEP_ENV` (`dev`, `test`, `staging`, `production`) — the field the development-only release script of WP-9.3 reads, and refuses to run unless it is `dev`; built by WP-8.5 with the command line's other platform-side changes. Any signed-in caller learns which kind of deployment it is talking to and nothing more; that is accepted (a client needs it to label what it shows), and the script's refusal is a courtesy, not the control — the control is that the development sign-in client and the seeded reviewers exist only in a development realm (§19, `AEP_AUTH_ALLOWED_CLIENTS`). `username` is the token's `preferred_username`, `null` when it has none (a machine's token usually has
none). `plane` is `operator` when the caller's effective permissions (§12.2) include an operator's — which they can only
when the subject's tenant is `AEP_OPERATOR_TENANT` (§19) — else `tenant`. In the development stack, where one
tenant is both, a person without an operator permission is therefore on the tenant plane. `auth_time` is
the token's, `null` when it has none. `recent_sign_in` gives `AEP_ADMIN_MAX_AUTH_AGE_S` and the tenant's
`approvals.decision_max_auth_age_seconds`. `features` gives the tenant's `quality.review_enabled`,
`guards.review_enabled` and `understanding.review_enabled`. It is a convenience; the server enforces regardless.

`GET /v1/me/work` returns what waits for the caller, in one call (policy action `me.work`; any signed-in
person):

```json
{ "as_of": "2027-01-12T08:00:00Z",
  "queues": [ { "queue": "approvals", "count": 2, "capped": false, "oldest_at": "2027-01-11T15:02:11Z" },
              { "queue": "answer_reviews", "count": 14, "capped": false, "oldest_at": "2027-01-05T00:10:00Z" } ] }
```

| `queue` | Counts | Present when the caller |
|---|---|---|
| `confirmations` | The caller's own requests in `waiting_confirmation` | is any person |
| `approvals` | Pending records the caller may decide — what `GET /v1/approvals?scope=assigned&status=pending` lists | holds `platform.approvals.decide` |
| `changes` | Held changes the caller could confirm: pending, not requested by the caller, needing a permission the caller holds (§21.3). For an operator holding `platform.tenants.manage`, also the changes of every tenant that wait for an operator (`?scope=operator`, §21.3) | holds `platform.tenant.admin` or `platform.access.admin`, or is an operator with `platform.tenants.manage` |
| `answer_reviews` | Open review items the caller is eligible for (the four tests of §5.11) and has not judged | holds `platform.quality.review` and the tenant has `quality.review_enabled` |
| `question_reviews` | Understanding reviews with status `open` | holds `platform.understanding.review` and the tenant has `understanding.review_enabled` |
| `documents_held` | Documents of the tenant that screening keeps out and nobody has decided on: status `quarantined` with reason `hidden_text` and no `screening_decision`, or holding a chunk marked `suspected_injection` that is not released | holds `platform.knowledge.review` |
| `unknown_outcomes` | Tool executions whose outcome is `unknown` | holds `platform.tenant.admin` |
| `releases_to_review` | Releases in `security_review` that the caller did not submit | is an operator with `platform.registry.review` |
| `releases_to_activate` | Releases in `approved` | is an operator with `platform.registry.activate` |

Each queue is counted by the service function that serves its list, with the same filters, so the count can
show nothing the list would not. A queue the caller cannot use is absent; one they can use and that is empty
has `count` 0 and `oldest_at` null. `count` stops at 200 and `capped` is then true; a count may be up to 60 seconds old. Guard findings are not a
queue: they are a log that is sampled, not emptied. Reading the answer does not open, read or mark anything:
the first-read marks of approvals and review items are untouched.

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

### 5.10 What a channel may do with a result

The platform removes what must not be rendered (§20.4). A channel must not put it back. These rules bind every
channel — the console, a chat bridge, an export — and are part of the API contract. The platform's own
console implements them once, in one renderer that every page uses (04 §9):

1. `output.text`, each part's `text` and `output.interpretation` are CommonMark. Render them with raw HTML
   switched off. Everything else in a result — `data`, the cells of an artifact, a citation's title and quote,
   an evidence value, every field of a confirmation, an approval or a proposed action — is **plain text**:
   show it as characters, never as Markdown or HTML.
2. Never fetch a URL in order to show a result: no images, no link previews, no "unfurling". A fetch the user
   did not ask for is a way to send data out without anyone clicking.
3. A link opens only when the user clicks it, in a new browsing context with `rel="noopener noreferrer"`, and
   the destination host is visible before the click.
4. An export to CSV or a spreadsheet prefixes any cell that begins with `=`, `+`, `-`, `@`, a tab or a carriage
   return with an apostrophe, so no cell is run as a formula.
5. A channel that hands results to another system applies the same rules there. If it cannot switch off that
   system's link previews, it removes the links.

### 5.11 The request record, and reviewing an answer

Module `aep.quality`. Rationale and alternatives:
[deep dive 08](../deep-dives/08-evaluation-and-observability.md). Endpoints: §6.

**The record.** One request, assembled from the platform's tables at the moment it is read. Nothing is
copied to make it and nothing in it outlives the row it came from: a part whose retention has passed is
returned as `{ "expired": true }`.

```python
class RequestRecord(BaseModel):
    request: RecordHeader            # request_id, created_at, channel, locale, origin, status, execution_mode,
                                     # capability_id, capability_version, trace_id, workflow_id (null when the
                                     # request ran no workflow), subject_ref — never a subject id
    input: RecordInput               # text (requests.input_text, already redacted); history: the turns that
                                     # were in the context window, as [{ "role", "text" }]
    understanding: dict              # intent, confidence, classifier path, entities as resolved, clarifications
    steps: list[RecordStep]          # kind: task | tool | model_call | policy | confirmation | approval | guard;
                                     # id, name, status, started_at, duration_ms, error_code;
                                     # for a tool the redacted arguments; for a model call the profile, the
                                     # provider model, the prompt id and version, tokens — and `content_ref`
    output: RequestOutput | None     # what the user was given (§5.2)
    evidence: RecordEvidence         # semantic: the typed query, its interpretation and up to 200 result rows,
                                     # from the stored tool execution and its result; knowledge: the passages
                                     # offered and which were cited (document id, title, text), the statements
                                     # removed and why, from the stored trace (§14.3)
    signals: RecordSignals           # the user's rating and reason; implicit signals (06 §6.5); results of
                                     # deterministic checks; evaluator results (06 §6.8)
    versions: dict                   # pack release, prompt versions, model profile versions and provider models
    content: list[ModelExchange] | None   # only for `?include=content`: per model call, messages and reply
```

`GET /v1/admin/requests/{request_id}/record` returns it to a holder of `platform.requests.inspect`; with
`?include=content` it adds the exchanges kept under `content_capture: reference`, each read from the object
its `content_ref` names. The user's feedback comment is included only here. Every call is audit event
`request.record_read` with the request id and whether content was included. An operator has no path
through the API to another tenant's record — the action is not among those an operator reaches across
tenants (04 §4.3); the support procedure of 04 §5.3 is the only way, and it is recorded in the tenant's
trail. A passage's text is in the record only when the reader may read its document; otherwise the entry
carries the document id alone, and the captured exchange is the only place its text can be read.

**Finding a request.** `GET /v1/admin/requests` (§6; policy action `requests.search`; `platform.requests.inspect`
or `platform.audit.read`) lists requests of the caller's own tenant — an operator has no path to it. `from` and
`to` are required and at most 31 days apart; `capability`, `status`, `conversation_id` and `feedback=up|down`
narrow it; `subject_id` is allowed only with `platform.audit.read` (`403 policy.denied` otherwise); newest
first, `cursor`, `limit` at most 100. Each item:

```json
{ "request_id": "req_…", "created_at": "…", "status": "completed", "execution_mode": "single_tool",
  "capability_ids": ["collections.metrics.query"], "feedback": "down", "duration_ms": 2140,
  "reviewed": false }
```

An item holds no text, no subject id and no username: looking for a request is not a way of reading requests.
A search that names `subject_id` is a question about one person, and is audit event `requests.searched`
(the filters and the number returned — no text). Opening a request found this way is the record above, and
is audited as `request.record_read`.

**A review item** is one capability's part in a request, chosen for an expert to judge (03 §11). A
request's capabilities are: for a request served directly, the one capability of its routing decision
(`requests.routing`) — such a request has no run and no task rows (05 §6.3); for a request that ran a plan
or a workflow, the capabilities of its tasks (`runtime.task_runs`). What an agent calls inside its task is
not one of them. A request that ran no capability — a refusal, a fallback reply — has nothing to review
here. There is at most one item per request and capability:

| Field | Meaning |
|---|---|
| `capability_id` | The capability the verdict is about. The reviewer sees the whole record and judges this capability's part |
| `stratum` | `random` — chosen by `int(sha256(request_id)[:8], 16) / 2**32 < rate`, where `rate` is the capability's rate when the hourly pass reaches the request; or `flagged`. The hash is tested once for each request and capability, by that pass, and never because a flag arrived: a flag on a request the pass has already gone by makes a `flagged` item or adds its reason to the item the pass made; a flag on a request the pass has not reached makes a `flagged` item, which the pass turns to `random` if it then draws it. A draw that a bad outcome could bring about would fill the random sample with failures. A reviewer whose verdict on the item is not yet final is told `null` (below) |
| `reasons` | For a flagged item: `feedback_down`, `evaluator_failed`, `statements_removed`, `write_rejected`, `reasked`. A random item that is also flagged keeps both: `stratum` stays `random`. `null` for a reviewer whose verdict on the item is not yet final (below). A flag is filed under the capability it is about — the judge's target, the capability whose task removed statements, the capability of the rejected action — and a down-rating or a repeated question under the request's first capability: the one it was routed to when served directly, the capability of its first task otherwise |
| `required_permissions` | The permissions required by the manifests of every capability the request ran, at the versions it ran — of the whole request, because the reviewer sees the whole record |
| `used_tools` | Whether the request executed any tool (a row in `runtime.tool_executions`, whatever its outcome): its record then holds data another system returned for this caller |
| `reviews_needed` | 1, or 2 for the share `quality.double_review_share` of random items (chosen by the same hash, next 8 hex digits) |
| `status` | `open`, `reviewed`, `dismissed`, `expired` |

The job `quality_review_collect` (hourly) creates items for tenants with `quality.review_enabled`, from
requests older than `AEP_REVIEW_COLLECT_LAG_SECONDS` (§19) — the setting the review of questions already
uses — so that the rows it reads are all written. Each Monday at 00:00 UTC — and at once when the tenant's `review_target_per_week` is not
the one the rates were computed with — it sets every capability's rate to `min(1, review_target_per_week /
max(1, completed requests of the previous 7 days in which the capability ran))`; a capability with no
history has rate 1. The random
stratum is drawn only for capabilities that have an entry in their pack's `quality.objectives` (08 §3):
the pack says which of its answers an expert judges, and the expert's time is spent there. Requests of any
capability of an enabled pack can be flagged. The random stratum takes requests with status `completed`;
the flagged stratum also takes one that `failed` with `approval.rejected`, which is what an approver's
rejection leaves behind. Flagged items beyond three times the weekly target for a capability are dismissed
with reason `over_cap`, oldest first. An item's `expires_at` is fixed when it is created: the earliest of
the moment the request's text expires, the moment its stored outputs expire (the request's creation plus
`retention.task_output_days`) and 28 days after the item was made. Expiry is by that time alone — a
rejected action leaves no output and is reviewable all the same.

**Who may review.** A reviewer is offered an item when all four hold:

1. They hold `platform.quality.review`, the tenant has opted in, and the request is not their own.
2. They hold every permission in `required_permissions` — they could have asked.
3. They may read every document in the stored evidence of any output of the request (§14.3;
   `KnowledgeProvider.readable_documents`, the same test a search applies) — a capability's own answer and whatever an agent retrieved within its task. For
   documents the platform knows exactly who may read what, so this test is exact; and it fails closed: a
   retrieval output of the request with no stored evidence makes the item nobody's.
4. If `used_tools`: they hold the `quality.reviewPermission` (08 §3) of every pack a capability of the
   request belongs to. What a tool returned was
   decided by another system from the caller's identity — a team's rows, a column of names — and the
   platform cannot tell whether a second person would have been given the same. Such an answer is
   therefore reviewed only under a permission the pack declares for exactly this: its holders may read
   what colleagues were told with data they might not reach themselves, which is why it is sensitive and
   takes two people to grant (§21.2). A pack that declares none has no reviewer for these items.

An item that fails any test is absent from the reviewer's list and is `404 resource.not_found` by id; the
summary counts items no holder of the permission is eligible for. The record a reviewer gets is the one
above without `content` and without the feedback comment, with `signals` withheld until their verdict is final (next
paragraph), and with one change to `input.history`: the
asker's own earlier turns are shown, and an earlier reply of the assistant is shown only when the request
that produced it passes tests 2 to 4 for this reviewer — otherwise the turn reads `{ "withheld": true }`,
as does the summary of older turns a model wrote for the context window (05 §11), always.
With the record come the failure modes in force for the capability's pack — `{ "id", "title",
"description" }` each, and the pack version they are from — so a channel needs no copy of the list.

**A reviewer judges first.** For a reviewer on an item, the list and the item return `stratum: null` and
`reasons: null`, and the record returned with the item has `signals: { "withheld": true }`, **until that
reviewer's verdict on the item is final**: the user's rating, the implicit signals, the results of the
deterministic checks and the judges' results are all opinions about the answer, and a reviewer who has been
told that the judge failed it, or the user disliked it, is no longer an independent measurement — the figure,
and each judge's agreement with experts, are computed from these verdicts. A verdict is final when 24 hours
have passed since it was first given, or the item has all the verdicts it needs, or the reviewer asks to see
why the item was chosen: `GET /v1/admin/quality/reviews/{review_id}?reveal=true`. That is allowed only to a
reviewer who has a verdict on the item (`409 conflict.state` otherwise); it returns `stratum`, `reasons` and
`signals`, records `revealed_at` on that reviewer's verdict (03 §8) and ends their change window, so a later
replacement is `409 conflict.state`. A verdict can therefore be corrected only while its author still knows
nothing more than when they judged. The list has no filter by stratum or reason (the summary still counts by
stratum). Its order is a key fixed per item, ascending: `u = int(sha256(review_id)[:8], 16) / 2**32` for an
item of the random stratum and `3 * u` for a flagged one. Every random item falls in the first third of the
range, mixed with about a third of the flagged ones, so a reviewer who works from the top completes the sample
first and an item's place says nothing certain about why it is there. Items the system dismissed (`over_cap`)
are not listed to reviewers under any filter; the summary counts them. Two limits are stated rather than
hidden. The record shows what happened to the request — statements a guard removed, a write an approver
rejected — because that is part of what the user was given. And a person who holds both
`platform.quality.review` and `platform.requests.inspect` can read the signals in the inspector's record
(`GET /v1/admin/requests/{request_id}/record`, otherwise unchanged); the two permissions should not be bound to
the same people (04 §9.6).

**A verdict.** `{ "verdict": "pass" | "fail" | "unsure", "failure_mode"?, "note"?, "expected"? }`.
`failure_mode` is required with `fail` and is an id from the pack's `quality.failureModes` or `other`;
`other` requires `note` (at most 500 characters). `expected` — what the right answer would have been, in
the reviewer's words — is text of at most 2000 characters. Both are redacted before they are stored. The
server records the pack version whose list the mode came from; the body never carries it. The response is
the item as the list returns it, with `my_verdict`; it does not carry `stratum`, `reasons` or `signals`. One verdict per reviewer per item; a second call
replaces the first within 24 hours of the first — whose time the verdict keeps — and is `409
conflict.state` after, or as soon as an item that needs two verdicts has both. On an item with
`reviews_needed = 2` a reviewer never receives another reviewer's verdict before giving their own. The
item is `reviewed` when it has the verdicts it needs. The first verdict in time is the item's verdict
wherever one is needed (§6 summary; 06 §8.4). Audit events `quality.review_read` and `quality.review_labelled` carry item ids, the
verdict and the failure mode — never text.

**The summary** (`GET /v1/admin/quality/summary`) is a list of these, one per capability and ISO week,
newest first. It holds counts and rates, never text:

```python
class Share(BaseModel):
    value: float; low: float; high: float       # the share and its 95 % Wilson interval (06 §6.3)

class QualityWeek(BaseModel):
    capability_id: str
    iso_week: str                                # "2027-W03"
    sampled: int; reviewed: int; no_eligible_reviewer: int; expired: int     # random stratum; `reviewed`
                                                 # counts items with a first verdict, whether or not a
                                                 # second is still awaited
    flagged: int; flagged_reviewed: int
    passed: int; failed: int; unsure: int        # first verdicts, random stratum
    figure: Share | None                         # passed / (passed + failed); None with neither
    closed: bool                                 # 7 days after the week ended, or earlier when none of its
                                                 # sampled items is still open. A verdict given later still
                                                 # counts: the row is computed when it is read
    complete: bool                               # reviewed >= 0.8 * sampled
    figure_4w: Share | None                      # the same over this and the three weeks before
    complete_4w: bool                            # all four weeks complete
    objective: float | None                      # the pack's minPassShare
    objective_state: int | None                  # 0 met, 1 at risk, 2 missed (06 §8.4), on a closed week from
                                                 # it and the three before; None with no objective, a week
                                                 # still open, or an incomplete four weeks
    failures_by_mode: dict[str, int]             # both strata
    fast_verdict_share: float | None             # verdicts within 10 seconds of first read
    reviewer_agreement: float | None             # Cohen's kappa over items with two verdicts, trailing 8 weeks;
                                                 # None with fewer than 10 such items
    evaluators: list[EvaluatorWeek]

class EvaluatorWeek(BaseModel):
    evaluator_id: str
    validated: bool                              # at the end of the week (06 §6.8)
    results: dict[str, int]                      # this week's results: pass, fail, unknown
    corrected_pass_share: float | None           # the share passed, corrected for the judge's rates; None
                                                 # when not validated
    n_pass: int; n_fail: int                     # trailing 8 weeks: requests with this judge's result and a
                                                 # reviewer's first verdict of pass or fail, by what the
                                                 # reviewer said; `unsure` is not a pair
    tpr: Share | None; tnr: Share | None         # the judge against reviewers over those; None with none
```

Nothing a reviewer does changes an answer, a route or a release. A reviewer takes their own reviewed items
with `GET /v1/admin/quality/export?pack=&since=` (§6; `platform.quality.review`, action `quality.export`):
the items that reviewer has given a verdict on and is still eligible for by the four tests above, as one NDJSON stream of
`{ "kind": "case" | "judge_label", "suite_type", "line": {…} }`, audited as `quality.exported` with the caller
as actor and reviewer. Other reviewers' items are the operator's command's. `aep quality export --tenant <id> --pack
<id> --reviewer <subject id> --out <dir> --actor <name> --reason "…" [--since 30d]` writes reviewed items
as candidate dataset lines per suite type and as labelled lines for a judge (06 §6.8), for a person to
edit — removing anything that identifies an individual — and commit to the pack. It is an operator's
command (04 §5.3) run for a reviewer of the tenant, named by `--reviewer`: only items that subject is
eligible for, by the four tests above, are written, and the audit event `quality.exported` (actor, reason,
reviewer, pack, number of items — no text) goes to the tenant's trail.

---

## 6. Control-plane API

All paths under `/v1`. The permission column is the platform permission checked by policy (§12).

Two rules hold for every path that starts `/v1/admin` (04 §4.7): a `{tenant_id}` in the path must be the
caller's own tenant — any other is `404 resource.not_found` — unless the row says *operator*; and an
*operator* row needs the permission **and** a subject of the operator tenant. A third rule, about a recent
sign-in, covers the calls listed next, wherever their path is.

A call by a person needs a sign-in no older than `AEP_ADMIN_MAX_AUTH_AGE_S` — a token with no `auth_time`
counts as too old; the refusal is `401 auth.step_up_required` with the RFC 9470 challenge — when it is:

1. any call under `/v1/admin` that is not a `GET`, **except** the four that record a reviewer's own judgement
   or ask a question: `POST …/quality/reviews/{review_id}/verdict`, `POST …/understanding/reviews/{review_id}/label`,
   `POST …/guard-findings/{finding_id}/verdict` and `POST /v1/admin/access/explain`;
2. `POST /v1/registry/releases/{release_id}/transitions`;
3. one read: `GET /v1/admin/requests/{request_id}/record?include=content`.

The two exports (`GET /v1/admin/quality/export`, `GET /v1/admin/audit-events/export`) are not on the list: the
same data can be paged through the lists, so a rule on the export alone would be for show; each export is one
audit event.

**The command line.** A person's token whose `azp` is `aepctl` (04 §2.1) is treated differently in three ways, all decided on the server, because the token works with any HTTP tool and a list of commands is not a boundary:

1. **It is accepted only for a person who may use a command line.** A subject without `platform.cli.use` in the tenant the token names is refused: `403 policy.denied`, `reason` `client.not_permitted`. An ordinary business user who was tricked into approving a device code has handed over a token the platform does not accept.
2. **It never satisfies a recent-sign-in requirement**, whatever its `auth_time`: the answer is `401 auth.step_up_required`, and a client says "this needs the console" with the console's address. This holds for the calls above and for §13.3 rule 7.
3. **Every operation that is not a `GET` is refused unless the route is marked `x-aep-cli: true`** — `403 policy.denied`, `reason` `client.cannot_decide`. Marked, and nothing else: `POST /v1/requests`, `POST /v1/workflows/{workflow_id}/cancel`, `POST /v1/registry/validate`, `POST /v1/registry/releases`,
   `POST /v1/registry/releases/{release_id}/evaluations` and `…/containment-checks`. The marks are checked in one dependency next to the recent-sign-in check; a test walks every non-`GET` route and asserts the marked set is exactly this list, so that a new decision endpoint is closed to the command line without anyone remembering.

**In that order.** Rule 1 is decided when the principal is resolved, before anything else. Then rule 3: an operation that is not a `GET` and is not marked is refused with `client.cannot_decide` whether or not it also needs a recent sign-in — a baseline approval, a release transition and every other change under `/v1/admin` answer `403`, not `401`. Rule 2 is therefore what a command-line token meets on the operations that need a recent sign-in and are a `GET` (the reads this section marks so, such as a record read with its content) or are marked `x-aep-cli` (none in this release).

A service client's `azp` is its own: it is bounded by the permissions it was registered with, and through `aepctl api` or any HTTP client it can call what those permissions allow.

Deciding an approval keeps its own rule and its own setting (§13.3 rule 7). Machines are unaffected. In the
table below, a call that needs a recent sign-in although it is a `GET` or lies outside `/v1/admin` says so in
its cell, and the four exceptions say "no recent sign-in needed". The implementation is a declaration on each
route, and one test walks every route and compares it with this list.

An operator administers a tenant without belonging to it. On a row whose path names the tenant, an operator
holding `platform.tenants.manage` may name any tenant. On the rows marked *`?tenant_id=`* — which have no
tenant in their path — an operator passes the tenant as a query parameter; from anyone else the parameter is
ignored. What an operator can read this way is administrative state — status, settings, enabled packs,
service clients, subjects and their locks, held changes, usage totals — and never a request, a conversation,
a document or an audit event of the tenant (04 §5.3).

| Method and path | Permission | Purpose |
|---|---|---|
| `GET /v1/capabilities` | authenticated | Capabilities the **caller** may invoke in the caller's tenant. Filters: `domain`, `tag`, `q`. |
| `GET /v1/capabilities/{capability_id}` | authenticated | One capability with its input and output schemas |
| `GET /v1/agents` | authenticated | Agents available to the caller's tenant |
| `POST /v1/registry/validate` | *operator* · `platform.registry.submit` | Validate a pack bundle with this deployment's own rules and what is registered now. Never persists. Until WP-8.1 builds the signed archive the body is `{ "files": { "<relative path>": "<UTF-8 text>" } }` within the 64 KiB every body is held to; WP-8.1 replaces it with the multipart bundle and its own limit. The answer is the `ValidationReport` |
| `POST /v1/registry/releases` | *operator* · `platform.registry.submit` | Submit a pack release (until WP-8.1: `{ "files": {…}, "signature"?: "…" }` as above; then multipart: bundle `.tar.gz` + optional `.sig`). The bundle is validated again here. `201 { "release_id", "status", "created": true, "validation" }` — `status` is `validated`, or `draft` with the report when a rule failed (nothing of it is routable; a corrected bundle of the same version replaces a draft); `200` with `"created": false` for a bundle already submitted; `409 conflict.state` for the same version with other content (`version_exists`) and for an item version another release holds (`item_version_exists`); `422` when the bundle names no pack the registry can store |
| `GET /v1/registry/releases` | *operator* · `platform.registry.read` | Filters `status`, `pack`; newest first; cursor. Item: `{ "release_id", "pack_id", "version", "status", "trust_tier", "submitted_by", "submitted_at", "status_changed_at" }` |
| `GET /v1/registry/releases/{release_id}` | *operator* · `platform.registry.read` | Release state, validation report, transition history, and `review` (`ReleaseReview`, below) |
| `POST /v1/registry/releases/{release_id}/transitions` | *operator* · see 08 §9; a recent sign-in, although the path is not under `/v1/admin` | Move the lifecycle: `{ "to": "approved", "trust_tier": "trusted_in_process" \| "isolated_remote", "comment": "…" }`. The body of `to: approved` carries `trust_tier` (the tier the review grants; it is stored on the release, 08 §9; default `isolated_remote`). `to` is any move of the table in 08 §9, including `deprecated` → `active` (reinstate: a comment is required, no other release of the pack may be active — `409 conflict.state`, reason `another_release_active` — and the activation checks run again, `activation_preconditions`; a `retired` release is `illegal_transition`). `403 policy.denied`, reason `baseline.self_approval`, for `to: approved` when the caller approved through the interface any baseline the release must name (08 §9): whoever accepted a changed baseline is not the one who signs the release off |
| `POST /v1/registry/releases/{release_id}/evaluations` | *operator* · `platform.registry.submit`; `mode: "live"` also needs `platform.registry.evaluate_live`; no recent sign-in needed (it generates evidence and decides nothing, so that a pipeline's service identity can call it); open to the command line (`x-aep-cli`) | Start the candidate evaluation of 08 §8.7 — what `aep eval run --release <id>` runs. **Who:** the registry is the deployment's, not a tenant's: the caller is a subject of the operator tenant; a use case team's pipeline is a service client registered in the operator tenant with that one permission. Body `{ "mode": "mock" \| "live", "suites"?: [suite id] }` (default: every suite of the release, `mock`; `mock` costs no model call; `live` is charged to the evaluation budget the harness already uses, 06 §6.5). `Idempotency-Key` accepted: the same key returns the same run. **States:** a release waiting for its evidence or its review (08 §9: `validated`, `security_review`, `approved`) — otherwise `409 conflict.state`. **One at a time:** one evaluation run in flight per release, else `409 conflict.state` with the running run's id in `details`. At most `AEP_RELEASE_CHECK_STARTS_PER_DAY` (default 10) starts per release and kind per day, else `429 rate_limit.exceeded`. `202 { "run_ids": [...], "status_url": "/v1/registry/releases/{release_id}/checks" }`: the run rows are written with status `queued` and a job of the job loop runs them (WP-8.1). Audit `evaluation.started` with the caller as actor |
| `POST /v1/registry/releases/{release_id}/containment-checks` | as above, except that `live` does not apply | Start the containment check of 06 §8.2 for the release — what `aep guards containment --release <id>` runs. Same states, `Idempotency-Key`, daily limit and `202` as above (`{ "run_id", "status_url" }`). The check uses one tenant for the whole deployment, so **one containment run in flight in the deployment**: a start while another release's is running answers `409 conflict.state` with `Retry-After`. Without the durable engine: `503 workflow.durable_engine_unavailable` (06 §8.2 needs it). Audit `guards.containment_started` |
| `GET /v1/registry/releases/{release_id}/checks` | *operator* · `platform.registry.submit` or `platform.registry.read` | What a submitter reads instead of the operator's evaluation pages: every run of both kinds for the release — `run_id`, `kind` (`evaluation` \| `containment`), `mode`, `suites`, `started_by` (subject), `status` (`queued`, `running`, `completed`, `failed`), the times, and per suite the counts and the gate's outcome and interval. Ids and numbers, never text. **Which run counts:** activation reads, for each suite the release must pass, the latest completed run for the release's content hash; a run of a subset of suites says nothing about the others; a suite with no completed run blocks activation (08 §9). The release's review bundle (`ReleaseReview`, WP-11.1) lists every run, with who started it |
| `GET /v1/admin/evaluations/runs` | *operator* · `platform.registry.read` (action `evaluations.read`) | Filters `suite`, `release_id`, `mode`, `since`, `approved_baseline=true`; newest first; cursor. The row of `evals.evaluation_runs` without `report_uri` |
| `GET /v1/admin/evaluations/runs/{run_id}` | *operator* · `platform.registry.read` | The run and its `cases`: `[ { "case_id", "trial", "passed", "outcome", "critical", "details" } ]` — ids and outcomes, never a case's text (that is in the pack's repository) |
| `GET /v1/admin/evaluations/runs/{run_id}/compare/{other_run_id}` | *operator* · `platform.registry.read` | What `aep eval compare` computes: `{ "to_fail": [], "to_pass": [], "removed": [], "added": [], "critical_to_fail": [], "sign_test_p": 0.03 }` (`sign_test_p` is null in mock mode) |
| `POST /v1/admin/evaluations/runs/{run_id}/baseline` | *operator* · `platform.registry.review` (action `evaluations.approve_baseline`) | `{ "reason": "…" }` (10–500 characters). Only a run whose own gates passed, else `409 conflict.state`. `403 policy.denied` (reason `baseline.self_approval`) when the run has a `release_id` and the caller submitted that release; values are compared as subject ids, and a release submitted by a pipeline's service identity has no person to compare. Sets the three `baseline_*` columns of the run with `baseline_approved_by = "sub:<subject id>"`; audit `evaluation.baseline_approved` with the caller as actor. This is how a person approves a baseline; `aep eval approve-baseline` remains for when the interface cannot be used and records `cli:<name>` |
| `GET /v1/admin/evaluators` | *operator* · `platform.registry.read` (action `evaluations.read`) | Every evaluator of every active pack with its latest validation for this environment: `{ "evaluator_id", "evaluator_version", "pack_id", "prompt_id", "prompt_version", "profile", "provider_model", "mode", "n_pass", "n_fail", "tpr": Share \| null, "tnr": Share \| null, "min_tpr", "min_tnr", "passed", "valid_now", "validated_at" }`. `valid_now` is false when the profile's pinned model or the prompt version is no longer the one validated (06 §6.8) |
| `GET /v1/admin/models/profiles` | *operator* · `platform.registry.read` (action `models.read`) | `control.model_profiles`: `{ "profile", "version", "provider_model", "retires_on", "retires_in_days", "served_mismatch_yesterday" }` — the last is the number the job `model_lifecycle_check` counted (§15) |
| `GET /v1/admin/tenants` · `POST /v1/admin/tenants` · `POST /v1/admin/tenants/{tenant_id}/status` · `POST /v1/admin/tenants/{tenant_id}/purge` | *operator* · `platform.tenants.manage` | List, provision and move a tenant through its life; ask for its purge, which a second operator must confirm before the command that deletes will run (§21.6). A list item: `{ "tenant_id", "display_name", "status", "status_reason", "status_changed_at", "purge_after", "data_residency", "provisioning" }` — `provisioning` is the checklist of §21.6 |
| `PUT /v1/admin/tenants/{tenant_id}/packs/{pack_id}` | `{ "enabled": true }`: *operator* · `platform.tenants.manage`. `{ "enabled": false }`: that, or `platform.tenant.admin` in the tenant | `{ "enabled": bool, "config": {…} }`. Enabling seeds the pack's role bindings, except those the tenant has suppressed. When any of those defaults grants a sensitive permission, enabling is held: `202` with a `change_id`, confirmed by an access administrator of the tenant or by a second operator (§21.3) |
| `PUT /v1/admin/tenants/{tenant_id}/capabilities/{capability_id}` | `platform.tenant.admin` | `{ "enabled": bool, "reason": "…" }` (reason 10–500 characters) — the tenant's own switch for one capability of an enabled pack; a capability of a pack the tenant has not enabled is `404`. `true` only undoes an earlier `false`: without one it is `409 conflict.state`, reason `not_switched_off`. Audit `tenant.capability_switched` |
| `GET /v1/admin/tenants/{tenant_id}/settings` · `PATCH …/settings` | `platform.tenant.admin`; the operator's keys: *operator* · `platform.tenants.manage` | Read and change `TenantSettings` (§21.3). `200` applied, or `202` with a `change_id` when a second person must confirm |
| `GET /v1/admin/tenants/{tenant_id}/packs` | `platform.tenant.admin` (action `tenant.admin`); or *operator* · `platform.tenants.manage` | The packs enabled for the tenant and the state of each capability's switch, so that what was switched off can be seen and switched on again: `[ { "pack_id", "version", "title", "enabled", "capabilities": [ { "capability_id", "title", "execution_type", "risk_tier", "status", "enabled", "switched_off": { "by", "at", "reason" } \| null } ] } ]`. `enabled` on a capability is the tenant's own switch; `status` is the one its release gives it (08 §9), so a capability stopped for everyone reads `suspended` whatever the tenant's switch says |
| `GET /v1/admin/tenants/{tenant_id}/role-bindings` · `POST …/role-bindings` | `platform.access.admin` | Read the bindings; change them as a set of additions, removals, suppressions and restorations against a version (§21.2). `200` or `202` as above |
| `GET /v1/admin/changes` · `GET /v1/admin/changes/{change_id}` · `POST /v1/admin/changes/{change_id}/decision` | The permission the change itself needed, held by someone **other than its requester**; or *operator* · `platform.tenants.manage`. *`?tenant_id=`* | Held changes of the tenant, one of them by id — each returned only to its requester and to people who could decide it, else absent from the list and `404` by id (§21.3) — and the decision on one: `approve`, `reject`, or — by its requester only — `cancel` (§21.3). `?scope=operator`, for an operator: the changes of every tenant that wait for an operator |
| `GET /v1/admin/subjects` · `POST /v1/admin/subjects/{subject_id}/lock` · `POST …/unlock` | List (`subjects.read`): `platform.access.admin` or `platform.audit.read`. Lock: `platform.subjects.lock`. Unlock: `platform.access.admin`. Nobody locks or unlocks themselves, and the one who locked does not unlock. All three: *operator* for any tenant. *`?tenant_id=`* | Subjects the platform has seen, and the lock (§21.4) |
| `GET /v1/admin/tenants/{tenant_id}/service-clients` · `PUT …/service-clients/{client_id}` | Read: `platform.access.admin`, or *operator*. Write: *operator* · `platform.tenants.manage` | Machine callers of the tenant (§21.5) |
| `GET /v1/admin/access/report` · `POST /v1/admin/access/explain` · `POST /v1/admin/access/reviews` | `platform.access.admin` or `platform.audit.read` — of the tenant itself; not an operator's to read or to attest | Who can do what; why one subject can or cannot use one capability (`explain`: no recent sign-in needed); the record that the report was reviewed (§21.8) |
| `GET /v1/admin/audit-events` | `platform.audit.read`. With `?scope=platform` — the events of the platform itself (tenant `_platform`): *operator* · `platform.tenants.manage` | Filter by `event_type`, `request_id`, `outcome`, `subject_id`, `capability_id`, `approval_id`, and `from` and `to` for the time range; cursor by `seq`. Tenant-scoped: there is no parameter that returns another tenant's events, to anyone. Item: `{ "seq", "event_id", "occurred_at", "event_type", "outcome", "actor", "subject_id", "capability_id", "tool_id", "agent_id", "target", "request_id", "workflow_id", "approval_id", "details" }` |
| `GET /v1/admin/audit-events/export?from=&to=&event_type=` | `platform.audit.read` | NDJSON, one event per line in `seq` order, at most 31 days per call. Audit `audit.exported` (the range and the number of events) |
| `GET /v1/admin/usage` | `platform.tenant.admin`, `platform.audit.read` or `platform.insights.read`; or *operator*. *`?tenant_id=`* | `?from=&to=&group_by=capability\|profile\|day` → requests, calls, tokens and cost from `usage_daily`. Tenant-scoped. |
| `GET /v1/admin/reports/quality-evidence?since=` | `platform.audit.read` (action `audit.read`); `platform.insights.read` does not open it | The data `aep quality evidence --json` prints (06 §8.4). `since` defaults to `90d`. Tenant-scoped; not an operator's to read |
| `GET /v1/admin/reports/approvals?since=&capability=` | `platform.insights.read` or `platform.audit.read` (action `reports.read`) | The data `aep approvals report` prints and, under `"routes"`, `aep approvals check` (06 §8). `since` defaults to `30d`. The per-approver section (`by_approver`) is returned only to a holder of `platform.audit.read`; for anyone else it is `null` |
| `GET /v1/admin/reports/cost?since=` | as the approvals report (action `reports.read`) | The data `aep cost report` prints (06 §7). `since` defaults to `30d` |
| `GET /v1/admin/reports/guards?since=` | as the approvals report (action `reports.read`) | The data `aep guards report` prints (06 §8.2). `since` defaults to `30d` |
| `GET /v1/admin/understanding/reviews` | `platform.understanding.review` | The review queue (06 §6.5). Filters: `status=open\|labelled\|dismissed`, `reason`, `pack`; ordered by `occurrences` descending; cursor. Each item: `{ "review_id", "text", "locale", "reasons", "occurrences", "nearest_intent", "nearest_similarity", "routed_intent", "status", "label" }`. `text` is redacted and is `null` once the request's text has expired. `403` when the tenant has not enabled review. |
| `POST /v1/admin/understanding/reviews/{review_id}/label` | `platform.understanding.review`; no recent sign-in needed | `{ "expected_intent": "<intent id>" \| "none", "note"?: str }` or `{ "dismiss": true }` |
| `GET /v1/admin/understanding/intents` | `platform.understanding.review` (action `understanding.review`) | The intents a question can be labelled with: `[ { "intent_id", "title", "description", "pack_id" } ]`, for the packs enabled for the tenant. A channel offers these, then "none of these" |
| `GET /v1/admin/quality/reviews` | `platform.quality.review` | The answer-review queue (§5.11). Filters: `status`, `capability`; cursor. Each item: `{ "review_id", "request_id", "capability_id", "stratum", "reasons", "status", "created_at", "expires_at", "my_verdict" }` — no text; `stratum` and `reasons` are null until the caller's verdict on the item is final (§5.11); items are ordered by a key fixed per item, ascending, not by stratum; items the system dismissed are not listed; `my_verdict` is `{ "verdict", "failure_mode", "note", "expected", "decided_at" }` or null. Only items the caller is eligible for. Opening an item is what marks it read; the list cannot be used to skim answers. `403` when the tenant has not opted in |
| `GET /v1/admin/quality/reviews/{review_id}` | `platform.quality.review` | `{ "item", "record", "failure_modes", "modes_version" }`: the item (with `stratum` and `reasons` null until the caller's verdict is final), its `RequestRecord` (with `signals` withheld until then) and the pack's failure modes (§5.11). `?reveal=true` is allowed only to a reviewer who has a verdict on the item (`409 conflict.state` otherwise); it returns the three, records `revealed_at` and ends that reviewer's change window. Sets the item's `first_read_at` for this reviewer |
| `POST /v1/admin/quality/reviews/{review_id}/verdict` | `platform.quality.review`; no recent sign-in needed | A verdict (§5.11), or `{ "dismiss": true, "note": str }` for an item that cannot be judged. Returns the item, as the list does, with `my_verdict`; the response does not carry `stratum`, `reasons` or `signals` (§5.11) |
| `GET /v1/admin/quality/summary` | `platform.quality.review`, `platform.audit.read` or `platform.insights.read` (action `quality.read`) | A list of `QualityWeek` (§5.11), per capability and ISO week; `?weeks=` (default 8, at most 52), `?capability=` |
| `GET /v1/admin/quality/failure-modes?capability=` | as the summary (action `quality.read`) | Per capability with a `quality` block: `{ "capability_id", "pack_id", "pack_version", "modes": [ { "id", "title", "description" } ] }`, so the keys of `QualityWeek.failures_by_mode` can be given their titles without opening an item |
| `GET /v1/admin/quality/export?pack=&since=` | `platform.quality.review` (action `quality.export`) | The caller's own export (§5.11): what `aep quality export` writes, for the items the caller has given a verdict on and is still eligible for by the four tests, as one NDJSON stream of `{ "kind": "case" \| "judge_label", "suite_type", "line": {…} }`. Audit `quality.exported` with the caller as actor and reviewer. Other reviewers' items are the operator's command's |
| `GET /v1/admin/requests` | `platform.requests.inspect` or `platform.audit.read` (action `requests.search`) | Finding a request (§5.11). `from` and `to` required, at most 31 days apart; `capability`, `status`, `conversation_id`, `feedback=up\|down`, `subject_id` (only with `platform.audit.read`, else `403 policy.denied`), `cursor`, `limit` (≤ 100); newest first. Item: `{ "request_id", "created_at", "status", "execution_mode", "capability_ids", "feedback", "duration_ms", "reviewed" }` — no text, no subject id, no username. Tenant-scoped; no operator path. A search with `subject_id` is audit `requests.searched` |
| `GET /v1/admin/requests/{request_id}/record` | `platform.requests.inspect` | The `RequestRecord` (§5.11); `?include=content` adds captured exchanges and needs a recent sign-in, although it is a `GET` |
| `GET /v1/admin/knowledge/sources` · `PUT …/sources/{source_id}/documents` · `PUT …/documents/acl` · `POST …/documents/delete` · `GET …/documents/status` · `POST …/sources/{source_id}/sync` | `platform.knowledge.ingest`; the list of sources (`GET /v1/admin/knowledge/sources`) also `platform.knowledge.review`, so a source's owner can list sources | The ingestion API for `push` knowledge sources: documents arrive with their permissions from the pipeline that owns the source. Bodies and rules in §14.6. Tenant-scoped. |
| `GET /v1/admin/knowledge/sources/{source_id}/check` | `platform.knowledge.review` or `platform.knowledge.ingest` | The data `aep knowledge check --tenant --source` prints (05 §10.5), as JSON |
| `GET /v1/admin/knowledge/sources/{source_id}/documents?held=true` | `platform.knowledge.review` | Documents screening keeps out: `{ "document_id", "external_id", "title", "status", "status_reason", "held_chunks", "last_seen_at", "screening_decision" }`; cursor. Titles only — never text |
| `GET /v1/admin/unknown-outcomes` | `platform.tenant.admin` | Tool executions whose outcome is still `unknown` (§11.7): `{ "tool_execution_id", "capability_id", "tool_id", "request_id", "workflow_id", "task_id", "idempotency_key", "args_redacted", "started_at" }`, oldest first. Tenant-scoped. |
| `POST /v1/admin/tool-executions/{tool_execution_id}/resolution` | `platform.tenant.admin` | `{ "outcome": "done" \| "not_done", "note": "…" }` — records what a person found in the system of record. `409 conflict.state` unless the execution is `unknown`; `note` 10–500 characters. Audited as `tool.outcome_resolved`. |
| `GET /v1/admin/guard-findings` | `platform.guards.review`; or `platform.knowledge.review` with `stage=ingest` only | What the guards found (§20.6). Filters: `stage`, `guard`, `label`, `action`, `source`, `verdict=none\|correct\|false_positive`, `since`; newest first; cursor. Each item: `{ "finding_id", "stage", "guard", "label", "action", "mode", "score", "source", "request_id", "document_id", "created_at", "excerpt", "verdict" }`, and, when the finding is about a document, `"source_id"`, `"external_id"`, `"document_title"` and `"heading_path"`, so the finding names the document and the place — `excerpt` is `null` unless the tenant has `guards.review_enabled`, and always `null` at stage `ingest` (§20.6). Tenant-scoped; audit `guard.findings_read` |
| `POST /v1/admin/guard-findings/{finding_id}/verdict` | `platform.guards.review`; no recent sign-in needed | `{ "verdict": "correct" \| "false_positive", "note"?: str }` — what a person concluded. Changes no setting; feeds the report (06 §8.2). Audit `guard.verdict_recorded` |
| `POST /v1/admin/knowledge/sources/{source_id}/documents/screening` | `platform.knowledge.review` | `{ "external_id": "…" \| "document_id": "…", "decision": "release" \| "quarantine", "reason": "…" }` — a source owner's decision on one document (§14.6). `release` applies to the stored content only: a changed document is screened again. `quarantine` holds until a release. Audit `knowledge.screening_decided` |
| `POST /v1/admin/kill-switch` | *operator* · `platform.killswitch` | `{ "scope": "capability\|agent\|tool\|pack", "id": "…", "reason": "…" }` → sets status `suspended` for every tenant and bumps the registry revision. A tenant's own stop is the capability switch above |
| `POST /v1/admin/kill-switch/lift` | *operator* · `platform.registry.activate`; refused for the person who set the stop (`403 policy.denied`) | `{ "scope", "id", "comment" }` → returns one stopped item to the status its release has and bumps the registry revision. A whole release that was suspended goes back through the transition endpoint. Audited as `registry.transition` under `_platform` |

`review` in `GET /v1/registry/releases/{release_id}` (`ReleaseReview`) is computed when the release is read:

```json
"review": {
  "validation": { "errors": [], "warnings": [ { "rule": "K15", "path": "evaluations/routing.yaml", "message": "…" } ] },
  "runs": [ { "run_id": "evr_…", "suite_id": "sample.routing", "mode": "live", "started_by": "sub:3b9e…", "passed": true,
              "gates": [ { "metric": "capability_accuracy", "op": ">=", "threshold": 0.9, "actual": 0.93,
                           "low": 0.79, "high": 0.98, "passed": true } ],
              "case_count": 42, "baseline_run_id": "evr_…",
              "flips": { "to_fail": ["c-017"], "to_pass": ["c-003", "c-021"], "removed": [], "added": ["c-044"],
                         "critical_to_fail": [] } } ],
  "baselines": [ { "run_id": "evr_…", "suite_id": "sample.routing", "mode": "live", "approved_at": "…",
                   "approved_by": "sub:8f1c…", "reason": "…", "counts": { "removed": 1, "turned_to_fail": 0 } } ],
  "containment": { "stored": true, "failed_checks": [] },
  "changes": { "capabilities": { "added": [], "removed": [], "changed": [] },
               "permissions_added": [], "sensitive_permissions_added": [],
               "egress_hosts_added": [], "default_bindings_added": [],
               "trust_tier": { "from": "trusted", "to": "trusted" } },
  "cannot_review": null }
```

`runs` are **every** run recorded for this release (`evals.evaluation_runs.release_id`) — each start, of either kind, with `started_by` — so that a submitter who ran a live evaluation until it passed is visible to the reviewer; activation itself reads, per suite, the latest completed run for the release's content hash (§6, `…/checks`). `baselines` are every
baseline approved for the pack's suites since the pack's last active release — the list the review comment
must name (08 §9). `changes` compares this release's manifests with the pack's release now active (everything
is "added" for a first release): function `aep.registry.diff.release_changes(release_id) -> ReleaseChanges`.
`cannot_review` is `"submitter"` for the submitter of the release, `"approved_a_baseline"` for a reviewer who approved through the interface a baseline listed above, and `null` otherwise. The interval on a gate is the Wilson interval for a share (06 §6.3),
null for other metrics. The transition endpoint's body gains only `trust_tier` and its extra refusal (see its row): a reviewer's acceptance of warnings by rule id
and naming of baselines by run id still travel in `comment`; a channel may compose that comment from what the
reviewer ticked.

`GET /v1/capabilities` response item:

```json
{ "capability_id": "weather.current.read", "version": "1.0.0", "title": "Current weather",
  "description": "Retrieve current weather for a supported location", "domain": "sample",
  "execution_type": "tool", "risk_tier": "R0", "side_effect": false, "tags": ["weather"],
  "input_schema": { }, "output_schema": { } }
```

`GET /v1/capabilities` answers a JSON array of these items, `GET /v1/capabilities/{capability_id}` one item, and
`GET /v1/agents` an array of `{ "agent_id", "version", "title", "description", "purpose" }`.

Discovery returns only what the caller is authorised for, inside two scopes: the caller's tenant — the packs the
tenant has enabled, at their active release, less what the tenant switched off — and the caller's own
permissions. A capability is listed only if its item is `active`, it is `routable`, and the caller holds its
`authorization.permission`. A capability the caller cannot use is absent from the list and `404
resource.not_found` by id — never `403`, which would confirm it exists. An agent is listed when a capability the
caller may discover runs it.

---

## 7. Operations API

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /v1/health/live` | none | `200 {"status":"ok"}` whenever the process is serving |
| `GET /v1/health/ready` | none | `200` when Postgres, the policy decision point and the registry cache are usable; else `503` with a per-dependency report. Never includes connection strings or exception messages — class names only. |
| `GET /metrics` | internal listener only (`AEP_METRICS_PORT`, default 9464) | Prometheus exposition |
| `GET /v1/traces/{trace_id}` | `platform.audit.read` or request owner (action `trace.read`) | `{ "trace_id", "request_id", "backend_url", "routing": {…}, "spans_summary": […] }` |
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
    parts_dropped: int = 0                # parts the model named beyond the five that are kept (05 §3.4)
    safety_flags: list[str] = []          # 'suspected_injection' (§20.3)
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

`IntentClassifier` protocol:

```python
async def classify(self, text: str, ctx: RequestContext, candidates: list[IntentView], *,
                   entity_types: Mapping[str, EntityTypeView] | None = None,
                   capabilities: Mapping[str, CapabilityView] | None = None,
                   history: Sequence[HistoryTurn] = (), allow_parts: bool = True) -> IntentResult
```

`candidates` is the tenant's enabled intents, as the registry's `IntentView` (title, description, `notFor`,
examples, patterns and entities of the manifest) — a classifier cannot return an id outside that list.
`entity_types` are the tenant's `EntityTypeView`s by id; `capabilities` the tenant's enabled capabilities by id,
which the fallback intent's usability check reads. `history` is the last turns of the conversation
(`HistoryTurn(role, text, tainted)`; `aep.intent` may not import `aep.memory`, so the runtime converts its
window); a tainted turn is shown to the model marked as untrusted content.
`allow_parts=False` is how one part of a compound request is classified (§8.7): `history` is not consulted, the
compound hint is skipped, and any parts the model returns are dropped.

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
    hints: AskHints = AskHints()          # plain data the wording of a question or refusal needs (below)

class AskHints(BaseModel):                   # read from the registry before the table runs, so the table stays pure
    locale: str = "en"
    entity_for_input: dict[str, str] = {}     # a capability input -> the intent entity that fills it (`mapsTo`)
    prompts: dict[str, str] = {}              # entity -> the manifest's own question
    labels: dict[str, str] = {}               # entity -> its type's label
    choices: dict[str, list[EntityOption]] = {}   # entity -> the values of an enum or short gazetteer, alphabetical
    mentions: dict[str, str] = {}             # entity -> the words the user wrote for it
    intent_titles: dict[str, str] = {}        # intent id -> title, for "which did you mean?"
    catalogue: list[str] = []                 # up to five titles of what the caller may use: the "unsupported" text

class Routed(BaseModel):                     # what `Router.route` returns: the decision, and what routing decided besides
    decision: RoutingDecision
    origin: Literal["text", "invoke", "proposal", "service"]   # §3.3: the router may change it
    taint: Taint = Taint()                    # §3.7: what the request starts with
    pending: PendingClarification | None = None   # §8.5: to keep for the conversation's next message
    clear_pending: bool = False               # the one the message arrived to was used up
    offered: list[str] = []                   # the parts this answer asked about, folded (05 §2.3)
    standalone_text: str | None = None        # the classifier's stand-alone wording, set only for `planned_multi_step`:
                                              # the planner's goal (05 §5.1). Never stored, never a source of a value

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
| 1 | `safety_flags` contains a blocking flag (`blocked`; `suspected_injection` is advisory and is not one) | `refuse_or_escalate` (`guard.blocked`) | `safety_block` |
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

The routing service may append four further reason codes to whatever row matched: `fallback_intent` (the
tenant's fallback intent was used), `entity_lookup_failed` (a `lookup` entity could not be searched),
`degraded_classification` (`IntentResult.degraded`: the classifier model was unavailable and the rules or the
examples answered, 05 §3.5) and `parts_dropped` (`IntentResult.parts_dropped > 0`, on a decision that has
`parts`). A part's own decision carries its own (`fallback_intent`, `entity_lookup_failed`,
`degraded_classification`).

Chosen capability for rows 6–11: the highest-scoring `authorized` candidate. For row 12 `capability` is
`null` and the authorised candidates are the planner's catalogue (§9.1).

A structured call (`invoke`) skips understanding, and rows 4 and 5 are not its answers. The caller named the
capability, so a refusal would confirm that it exists: a capability that is not enabled for the caller's
tenant, and one the caller may not invoke, are both answered `404 capability.not_found` — the same body as
for an id that names nothing (04 §12, S06). The second is a decision all the same: `capability.invoke` is
asked and its denial stored and audited (§12.5) before the `404` is given; the first, like any id that names
nothing in the tenant, is not a decision and leaves none. A call that passes enters the table at row 6.

A refusal by row 4 or 5 — reached from a sentence —
stores the whole decision but answers without the intent that matched and the values taken for it
(`routing.intent` is null): a caller who may not use what a sentence leads to learns nothing about what it
leads to.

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
  "part_text": null,
  "asked_at": "…", "expires_at": "…" }
```

`part_text` is set when the question was asked for a part of a compound request (§8.7 step 5): the part's
wording. The reply then continues that part and nothing else of the message it came from: wherever the
continued request needs its own text — a capability that takes the request's message, the planner's goal —
it is the part's wording followed by the reply, never the whole compound message; its origin is `proposal`
(§3.3) and it starts with the taint of the turn that asked.

It expires after 10 minutes. The next message in the same conversation continues the pending request only
when it **is an answer to the question**. All of these must hold:

1. it does not look like several requests (the compound hint of 05 §3.5 is false for it);
2. the rules of 05 §3.2 find no intent in it other than the pending one — a message that is a request of
   its own is one, whatever values it happens to hold;
3. it answers: the whole reply is one of the stored `options` of a missing entity — a folded label, or a
   1-based position — or entity extraction for the `missing` types fills every one of them and at most four
   words of the reply lie outside what the extractors took. For a `lookup` entity the whole reply is the
   mention, under 1 and 2.

Then the original intent proceeds with merged entities. Otherwise the new message is classified from scratch
and the pending state is cleared — a long sentence that does answer still reaches the classifier, which is
shown the conversation. `options` is
present only for entities whose question offered choices; the values of an enum or short gazetteer are offered
alphabetically by label, because the stored manifest keeps no author order. An expired pending clarification is
cleared, with the request's own writes, by the next message of the conversation.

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
    async def resolve(self, entity_type: LookupEntitySpec, raw: str, ctx: RequestContext
                      ) -> Resolved | Ambiguous | NotFound: ...
```

`LookupEntitySpec` (`aep.common.entities`) is the `lookup` block of the entity type's manifest — `capability`,
`queryArgument`, `resultsPath`, `valueField`, `labelField`, `maxOptions` — with the type's id and its English
label. It is defined in `common`, not imported from the registry's manifest model, because the resolver that
implements the port (`aep.orchestration`) and the port's other callers sit below `registry`; the registry's
`EntityTypeView` builds one from the stored manifest. `match_rows(rows, raw, spec)` in the same module is the
row-count table of 05 §4.5 as a pure function.

Implementations: `NullEntityResolver` (always `NotFound`), `CapabilityEntityResolver` (through the
`CapabilityCaller` port, as the caller).

### 8.7 Compound requests

A message whose `IntentResult.parts` has two or more entries holds several requests. The decision table is
not applied to the message as a whole (except row 1, which is); it is applied to each part. Algorithm and
rationale: 05 §4.6.

1. Only the first parts are routed: `AEP_COMPOUND_MAX_PARTS` (3) of them, and never more than the request's
   budget has room for — `max_tasks`, and four times `max_parallel_tasks` (check 10 of §9.3), since every
   routed part may become a task. Later ones are `deferred` with
   `too_many_parts`. A part with `depends_on_previous` is `deferred` with that reason and is not routed.
   With the tenant setting `routing.compound_requests = "ask"` no part is routed at all: each is guarded
   (05 §4.6) and listed as `deferred`, `own_request`, with no decision — nothing is classified, looked up or
   asked of policy for a part the user is only told to send on its own.
   The classifier keeps at most five parts; what the model named beyond them is counted in
   `IntentResult.parts_dropped`, the decision gets the reason code `parts_dropped`, and the answer says so
   (§5.2) — every request in the message is answered or accounted for.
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
   messages among the turns the classifier was shown (05 §3.5) — never an assistant turn. A mention that
   was not resolved (a `lookup` mention among them) is kept only if its folded text occurs there **as whole
   words** — bounded on both sides by the start or end of the text or by a character that is neither a
   letter nor a digit — and what is kept, searched and later quoted is the user's own span, not the model's
   spelling of it: "Stone" is not in "milestones". A value that fails is dropped and its entity treated as
   not given.
4. Outcome:

   | Condition | Decision |
   |---|---|
   | Every part was blocked by the text guard | `refuse_or_escalate` with `guard.blocked`, as row 1 of the table refuses a blocked message; `parts` filled. Reason code `compound_request`. |
   | Tenant setting `routing.compound_requests` is `ask`, or no part has status `run` | `clarify` with the template `clarify.one_at_a_time`, `options` = the texts of the parts the guard did not block, `missing = []`, `parts` filled. No pending clarification is stored: each option is a complete request the user can send. Reason code `compound_request`. |
   | Otherwise | `execution_mode = "compound"`, `parts` filled, reason code `compound_request` |

   In both cases the fields that describe a single request are empty: `intent = null`, `capability = null`,
   `capability_version = null`, `intent_confidence = 0.0`, `entities = {}`, `candidates = []`,
   `planner_required = false`, `approval_required = false`. Each part's own values are in its `decision`.

5. A compound decision executes as a platform-built plan (`source = compound`, §9.2): one task `part_<index>`
   per `run` part, with the arguments the direct path would have used — the part's own text where a
   capability takes the request's message (05 §4.1) — `optional = true`, no dependencies.
   The first `needs_input` part whose own decision names a capability (a missing or ambiguous value, row 6)
   is stored as the conversation's `PendingClarification` (§8.5), with the part's wording as `part_text`, so
   the user's reply continues that part — as a request of origin `proposal`, because a model worded it. A part that asks which intent was meant (row 3) is shown but not stored; the reply to it
   is classified afresh.
6. The result is `RequestResult.output.parts` (§5.2). Request `status` follows the workflow: `completed` when
   it completed, whatever the individual parts did.
7. Wording the platform offers back — the options of the one-at-a-time question, the deferred parts'
   sentences (`content_meta.offered`, 05 §2.3) — never includes a part the guard blocked: the platform does
   not hand a refused text back as something to send.

A part's text is model output and is treated as a request's text is before anything reads it: cleaned by the
same function (05 §2.2 step 3 — control, zero-width and bidirectional characters removed, whitespace
collapsed to one line), dropped when nothing is left, and escaped as a template value is wherever an answer
quotes it (05 §13).

**A part fails alone.** Check 8 of §9.3 is not applied to a compound plan: a part's arguments are checked by
its own task's preflight when it is released, exactly as a single request's are, and a part they fail
(`tool.input_invalid`: a value the user wrote that the schema does not take) is `failed` with that error
while the others are answered. What still refuses a compound plan as a whole is a fault of the platform's
own (`internal.error`), never what the user typed or what the tenant's budget is.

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
    bound_inputs: list[str] = []          # inputs a plan fills only through a binding: `planning.boundInputs` (08 §4)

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
authorised for the caller; rule SF19 (08 §12) guarantees they are read-only, tier R0 or R1 and not workflows,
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
    approval_evidence: list[EvidenceRef] = []      # only in workflow-manifest plans; §13.5

class EvidenceRef(BaseModel):
    """A fact from an earlier task shown to whoever confirms or approves this one."""
    label: str                            # ≤ 60 characters
    binding: InputBinding                 # must resolve to a scalar or an array of scalars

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
    goal: str                             # ≤ 2,000 characters
    execution_mode: Literal["planned_multi_step", "workflow", "direct", "compound"]
    tasks: list[PlanTask]                 # a planner may return none: it declines (§9.3)
    output_bindings: dict[str, InputBinding] = {}   # only in workflow-manifest plans: the workflow's `output` map
    completion_criteria: list[str] = []   # ≤ 10 entries of ≤ 500 characters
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
    plan_hash: str                        # SHA-256 of the canonical JSON of the plan as check 1 parsed it
                                          # (present even when check 1 then refused it for size or mode);
                                          # '' when it did not parse. What `normalise` holds the plan to
    issues: list[PlanIssue]
    resolved_versions: dict[str, str]     # task_id -> capability version
    approvals_required: list[str]         # task ids that will pause for approval
    confirmations_required: list[str]     # task ids that will pause for the requester's confirmation (§13.4)
    estimated: dict[str, int]             # {'tasks': n, 'depth': n, 'max_parallel': n}
```

`approvals_required` and `confirmations_required` come from the obligations of the policy pre-check (check 5).
Tasks are evaluated in topological order; once one side-effecting task carries the confirmation obligation,
later tasks are evaluated with `context.confirmation = "inherited"` (§12.1), so normally one task is listed.

Checks, in order. All issues are collected (do not stop at the first) except that a schema failure short-circuits.

| # | Check | Issue code |
|---|---|---|
| 1 | Plan parses as `Plan`; `plan_version` is supported | `plan.schema_invalid` |
| 2 | Task ids are unique and match the task-id pattern; none begins `undo_`, which is reserved for the compensation tasks the core creates (05 §6.6) | `plan.schema_invalid` |
| 3 | Every `capability_id` exists in the registry. For a `planner` plan the question is only whether it is in `grounding.offered`: `details.reason = "not_offered"` otherwise, whether or not the id is registered, and no later check that reads the capability reports on that task — a refused plan never says what exists outside the list the planner was given | `plan.unknown_capability` |
| 4 | The capability is active (or deprecated and pinned) and enabled for the tenant, and is not of execution type `workflow` (a workflow is started from a request, never nested inside a plan — 05 §7) | `plan.capability_not_available` |
| 5 | Policy pre-check `capability.invoke` allows the subject for each task with the arguments the plan already fixes, and for each compensation as an undo | `plan.unauthorized_task` |
| 6 | Every `depends_on` and binding `task_id` refers to a task in the plan | `plan.unknown_task_ref` |
| 7 | The dependency graph is acyclic (Kahn's algorithm) | `plan.cycle` |
| 8 | Literal `input` values validate against the capability input schema with bound arguments, and arguments the capability's `inputDefaults` cover — a retrieval capability's implicit `question` among them — treated as present. Not applied to a `compound` plan, whose tasks are independent requests: each is checked by its own preflight and fails alone (§8.7) | `plan.input_invalid` |
| 9 | Each binding `path` — in `input_bindings`, `output_bindings`, conditions, compensations and approval evidence — resolves against the producing capability's output schema; an evidence binding resolves to a scalar or an array of scalars; a compensation binds only to the output of the task it compensates. A binding may not reference an `optional` task, whose output may never exist, and an input binding may not join two declared types that cannot meet (an object into a number) | `plan.binding_invalid` |
| 10 | Task count ≤ `max_tasks`; longest path ≤ `max_agent_hops`×2; widest level ≤ `max_parallel_tasks`×4 | `plan.budget_exceeded` |
| 11 | Every side-effecting task's capability declares `idempotent: true` or a `reconcile` look-up, or the task has a compensation | `plan.side_effect_without_idempotency` |
| 12 | A `planner` or `compound` plan contains no `when`, `poll`, `compensation`, `approval_evidence` or `output_bindings` and no side-effecting task (`details.reason = "side_effect_in_model_plan"`); a `planner` plan also has no task above tier R1, no `optional` task (`optional_task`: a model does not decide which step an answer can do without — a step that fails fails the request, 05 §13) and no `capability_version` other than the one the platform resolves (`pinned_version`: the planner was shown that version's schemas); in any plan, no task has risk tier R4 and a task with `poll` is side-effect free | `plan.forbidden_content` |
| 13 | No string in `input` is a SQL statement, a shell command, code or an address (the statement-shaped patterns of 05 §5.2); an address is allowed where the target schema field has `format: uri` | `plan.forbidden_content` |
| 14 | Data flow respects classification: output of a `confidential`/`restricted` capability is not bound into a capability whose manifest lists a lower `maxInputClassification` | `plan.data_policy_violation` |
| 15 | `planner` plans only — **argument grounding**: every literal leaf value in a task's `input` comes from the request (rules below) | `plan.ungrounded_argument` |

**Check 15.** An argument the capability declares in `planning.boundInputs` (08 §4.2) takes another task's
result and may not have a literal at all, whatever its value (`details.reason = "bound_input"`): a planner that
could type a result in would not need to read one. For each other top-level argument `a` of a task and each
leaf value `v` under it (objects and arrays are walked), `v` is grounded when any of these holds:

| Rule | Condition |
|---|---|
| Free text | `a` is one of the capability's free-text inputs — its `planning.freeTextInputs`, and `question` for any retrieval capability — and `v` is a string of at most 500 characters (check 13 still scans it) |
| Closed list | The schema node of the leaf declares `enum` or `const` (check 8 has already tested membership), or `v` is a boolean or `null` |
| From the request | `v` equals a value in `grounding.entities`: an entity's value, an item of a list value, or a scalar inside an object value such as a date range. Numbers are compared by value. Strings are equal when they are equal after folding (05 §3.1) **and of the same length** (in NFC characters): case and accents may differ, nothing may be added — folding drops combining marks and collapses whitespace, and a value that is what reaches the tool must not be able to carry ten thousand of either past the check |
| Default | `v` equals the schema `default` of the leaf, or a literal `inputDefaults` entry for `a` (strings as above). A `$ctx.…` default is not a value a planner may write: it leaves the argument out and the platform fills it at preflight (05 §7) |
| Number in the request | `v` is a number that occurs as a number token in `grounding.user_text` — a whole number or a decimal as a person writes one, `1,000` and `-5` included; the digits of `Q2` or `v1.2` are not (05 §5.2). A string of 1 to 32 digits (`"1042"`, an id the schema types as text) is grounded when the same digits stand in the request as a run with no separator |

Otherwise the issue is raised with `details = { "argument": a }`. The planner arranges values; it does not
supply them.

**How the checks read the plan** (WP-4.1, `aep/planning/validator.py`). Every issue carries `details.reason`, a
short code, and names, ids, paths and codes only — never a value of the plan; a task id outside the pattern is
named by `details.index`, an argument key that is not an identifier by `?`. Beyond the table's wording:

- *Check 1* parses strictly (nothing is coerced; a model instance is parsed again from its data), and also
  refuses a plan holding a value JSON cannot store (a NUL or a lone surrogate in a string or key, a number that
  is not finite, an integer of more than 14,000 bits: `reason = "not_storable"`), a plan whose
  `execution_mode` is not the one its source gives (`planner` → `planned_multi_step`, `workflow_manifest` →
  `workflow`, `direct` → `direct`, `compound` → `compound`; `reason = "execution_mode"` — a model must not
  choose the mode policy sees), for a source other than `planner` an empty task list, and a plan of more than
  200 tasks or more than 1 MiB of canonical JSON (`reason = "too_large"`). Budgets have no upper bound in
  this contract; these two ceilings are what bounds the cost of a validation and the size of its report,
  whatever a model returns.
- *Checks 3, 4, 8, 13, 14* apply to a compensation's capability and input as to a task's (`details.field =
  "compensation"`); so does the R4 clause of check 12, since a compensation becomes an `undo_` task.
- *Check 5* is **evaluated last, and only for a plan the other fourteen checks accept**; its issues are
  reported in its place in the order. A plan that is already invalid is not put to policy: nothing of it will
  run, a decision about arguments that have not passed checks 8, 13 and 15 would store text nobody has
  checked, and a model must not be able to write decisions by writing plans. (`approvals_required` and
  `confirmations_required` are therefore empty for an invalid plan, and a planner's revision learns of a
  denial only once the plan is otherwise right — its catalogue is already the capabilities the caller may
  use, §9.1.) It asks for each task, in topological order, with `context.arguments_summary` built as the
  invoker builds it (§12.1) from what the plan already fixes: the task's literal `input`, and the capability's
  literal `inputDefaults` for names the task neither writes nor binds. A bound argument and a `$ctx.…` default
  are absent — unknown until the producer has run — so for those the pre-check is a prediction: the invoker
  asks again with the resolved arguments (05 §7), and nothing is enforced here that is not enforced there.
  The same holds for taint: a task that will read untrusted output is decided with the taint the run has when
  it gets there, not here. This is what lets `approvals_required` name the step of a workflow whose approval
  depends on an amount the request gave (`${input.amount}` compiles to a literal, 05 §5.3). Identical
  questions — the same capability, version, confirmation state and summary — are asked once, so a plan writes
  at most one decision per task and one per compensation. A compensation's capability is asked too, with
  `context.compensation = true` and the compensation's literal input: a denial is this check's issue
  (`details.field = "compensation"`), because a workflow whose undo the caller may not run is refused before
  its first step, not discovered half failed; its obligations are not listed, an undo carrying none (05 §6.6).
- *Check 8* treats what is bound, defaulted or implied as present wherever the schema asks for it — `required`
  at any depth, `minProperties`, `dependentRequired`, a branch of `anyOf` — and does not evaluate a keyword
  that constrains the *value* of such an argument: the invoker validates the resolved arguments (05 §7). Where
  the schema's verdict depends on a value the plan does not have, the plan is not refused.
- *Schemas.* Every check reads a capability's schemas with their in-document references (`#/$defs/…`)
  followed (`aep.common.schemas.resolve_local_refs`: at most 16 references open along a path and 20,000
  nodes in the result); a recursive reference, or one past a bound, is left as written and read as uncertain. An
  enum kept in `$defs` is a closed list to check 15 and a `format: uri` behind a reference is one to check 13.
- *Check 9*: a `when` condition and an evidence binding read a task that runs before this one; a poll reads
  its own task or an earlier one (`reason = "not_an_earlier_task"`). A binding path follows the invoker's
  grammar (names `[A-Za-z_][A-Za-z0-9_]*`, indices of at most 18 digits). An input binding — a task's or a
  compensation's — whose path lands on a schema node that declares `type`, into an argument whose schema
  declares `type`, is refused when the two cannot meet (`reason = "type_mismatch"`, with `expected` and
  `actual`; `integer` meets `number` either way). Nothing is reported where either side is uncertain — an open
  object, a path that went through `anyOf`, `oneOf` or `allOf`, no `type`. A plan is fixed before its first task runs (§9.1), so a mismatch let through
  here is a failure at the third task with no revision possible.
- *Check 10*: the longest path is counted in tasks (a chain of three tasks has length 3), the widest level in
  tasks that share a level of Kahn's algorithm.
- *Check 12*: the tier clause's reason is `tier_above_r1`; `side_effect_in_model_plan` is the side-effect
  clause's.
- *Check 4*: `reason = "revoked"` is a pinned version that was suspended or retired, and also a capability
  whose every version was — it is registered (check 3 passes), it is not available.
- *Check 13* scans the keys of objects as well as the values, each as written and in a second reading: its
  NFKC form with format characters removed, every control or separator character but a line break as a
  space, and a `/* … */` comment as a space. The patterns are 05 §5.2's, in four kinds — `sql`, `shell`, `script`, `url` —
  and `details.kinds` names which were found, never the text.
- *Check 15*: a key of an object that its schema does not declare (a free-form map) — an argument name an open
  input schema does not declare included — is a value the planner wrote, grounded by a `propertyNames` closed
  list or by the request's strings.

**A check that cannot run.** A check that raises has found a defect in the validator, not a fact about the
plan. The plan is then invalid — `plan.schema_invalid` with `reason = "check_failed"` and the check's number
(the dependency graph is check 7's) — and the defect is logged by exception class. A plan is never valid
because a check did not run. `policy.unavailable` is the one failure that is raised instead: without its
decisions no plan has a report.

**The stored plan.** `PlanValidator.normalise(plan, report) -> Plan` returns what is stored and run: each
task's version pinned from `report.resolved_versions`, the producers its input bindings name added to
`depends_on`, the tasks in stable topological order (ties by their original position), nothing else changed.
It takes a valid report that belongs to this plan — `report.plan_hash` equal to the hash of the plan it is
given, so a report of another plan, or of this plan before something changed it, is refused — and treats
anything else as a programming error. A report is made by the validator and never accepted from outside the
process: the hash guards against a mix-up (two attempts of a revision loop, a plan edited after it was
checked), not against a forged report, which nothing can present. It is idempotent, and the normalised plan
validates as the original did.

**Declining.** A `planner` plan with no tasks is not an error of form: the planner is saying the offered
capabilities cannot meet the goal. The validator returns the single issue `plan.not_possible`; the request
ends `refused` with that code and the template `refuse.plan_not_possible`, which lists the titles of the
intent's capabilities. No revision is attempted.

Any other rejected planner plan triggers at most **2** revision attempts (`previous_errors` set). After that
the request ends `refused` with `plan.schema_invalid` and the template `refuse.plan_invalid`; the error's
`details` hold the number of attempts and the issue codes of the last one. An invalid plan is never executed,
in part or in whole, and the validator never repairs one.

---

## 10. Orchestration

Module `aep.orchestration`. The core is pure and deterministic; engines perform I/O.

### 10.1 Statuses

Task: `pending | ready | running | waiting_approval | succeeded | failed | retry_scheduled | cancelled | skipped`.
Terminal: `succeeded`, `failed`, `cancelled`, `skipped`.

Workflow: `created | validating | running | waiting_input | waiting_approval | completed | failed | cancelled | expired`.
Terminal: `completed`, `failed`, `cancelled`, `expired`.

`waiting_approval` means "waiting for a person to decide on this step's authorization record" (§13): the
requester's confirmation, the approval of others, or one after the other. The core does not distinguish them;
the API reports the first as `waiting_confirmation` (§5.2).

### 10.2 Task transitions

Any transition not in this table raises `IllegalTransition` and is a bug.

| From | Event | To | Side notes |
|---|---|---|---|
| `pending` | every dependency has ended: each required one `succeeded`, each optional one `succeeded`, `failed` or `skipped` | `ready` | A dependency on an optional task is an ordering, never a need: nothing may read an optional task's output (§9.3 check 9), so its dependent can only have wanted to run after it |
| `pending` | a non-optional dependency is `failed`, `cancelled` or `skipped` | `skipped` | |
| `ready` | preflight finds `when` false | `skipped` | The engine evaluates the condition against stored outputs during preflight and reports `PreflightSkipped`; the core never reads an output. Dependents skip too (previous row). |
| `ready` | preflight passed | `running` | `attempt += 1` |
| `ready` | preflight needs approval | `waiting_approval` | |
| `ready` | preflight failed | `failed` | Never retried (validation or authorization failure) |
| `ready` | preflight failed, and an earlier attempt of the task ended `tool.outcome_unknown` with none since settling it (the row below the retry row) — it was waiting to repeat the call or to look the outcome up | `failed` | The task's error **stays** `tool.outcome_unknown`, with the refusal in `details.blocked_by` (`subject.locked`, `budget.exhausted`, `approval.expired`, …). No compensation, the execution row stays `unknown`, and the user is told the outcome is not known (§11.7) — a refusal to look again does not turn "may have happened" into "failed" |
| `running` | the attempt was refused before the tool was called — at the gateway's approval and policy steps (§11.4 steps 3–5) — and an earlier attempt of the task ended `tool.outcome_unknown` with none since settling it | `failed` | The same: the error stays `tool.outcome_unknown` with the refusal in `details.blocked_by`, and nothing is compensated. A lock or an expiry that lands between the preflight and the gateway is still a refusal to look again |
| `waiting_approval` | approved | `ready` | Preflight runs again and re-checks policy with the approval |
| `waiting_approval` | rejected | `failed` | `approval.rejected` |
| `waiting_approval` | approval expired | `failed` | `approval.expired` |
| `running` | succeeded | `succeeded` | |
| `running` | succeeded, task has `poll`, `until` is false, poll time remains | `retry_scheduled` | Delay = `interval_seconds`; does not consume a retry attempt. A polling task must be side-effect free. |
| `running` | succeeded, task has `poll`, `until` is false, poll time exhausted | `failed` | `tool.timeout` |
| `running` | failed with `tool.outcome_unknown`, the task is not idempotent, and it has made fewer reconcile attempts than `TaskMeta.reconcile_delays_ms` has entries | `retry_scheduled` | Delay = the next entry (from `AEP_RECONCILE_DELAYS_S`); `reconcile_attempts += 1`; does not consume a retry attempt. The next attempt looks the action up and does not call the write tool (§11.7) |
| `running` | failed, error retryable, attempts remain | `retry_scheduled` | For a side-effecting task, only when it is idempotent (§10.5) |
| `running` | failed, an earlier attempt of the task ended `tool.outcome_unknown`, and this failure does not settle it | as the rows above and below decide | **Once an attempt has ended `tool.outcome_unknown`, the task's error stays `tool.outcome_unknown` until an attempt settles it.** An attempt settles it by succeeding, or by failing with an answer about the action itself — the system of record's own verdict on the repeated call (`tool.business_rule`, `tool.entity_not_found`, `tool.input_invalid` from the upstream: with the same key it answers for the first attempt too), or a look-up that found nothing (`TaskFailed.settles_unknown`). A failure that says only that *this* attempt did not get through — the upstream unreachable, a rate limit, an address refused — may be retried like any other, but whenever the task then ends `failed` its error is `tool.outcome_unknown` with that failure's code in `details.blocked_by`: the first call may still have happened, and nothing is compensated around it |
| `running` | failed, otherwise | `failed` | A non-optional task that ends `failed` with `tool.outcome_unknown` stops the workflow **without compensation** (05 §6.6). An optional one does not fail the workflow, as for any optional failure; its execution row still waits to be settled (§11.7) |
| `retry_scheduled` | retry due | `ready` | |
| `pending`, `ready`, `waiting_approval`, `retry_scheduled`, `running` | cancel | `cancelled` | A `running` task is cancelled co-operatively; its tool may already have had an effect. **A cancelled write is not a write that did not happen:** a side-effecting task cancelled while `running` ends `cancelled` with error `tool.outcome_unknown` (`details.reason = "cancelled"`) unless the engine knows its call was never started (`TaskCancelled.call_started = false`), and a task cancelled while it waited to repeat or look up an unanswered write keeps that error. A run that ends with any such task — cancelled, expired or failed — keeps its own error code and lists them in `details.outcome_unknown_tasks`; the request's error carries the same details, and §11.7 decides what the user is told |
| `ready` | the preflight passed, or needs an approval, after the run's outcome was decided — a non-optional task has failed, or the run is stopping | `cancelled` | Nothing is released and no approval is created once the outcome is decided; a preflight that was already in flight ends here. One that comes back skipped or failed keeps its own row |
| `ready` | the preflight says *skip* for a task that has already made an attempt | `failed` | A `when` is decided on a task's first pass. Later it is a refused preflight with `internal.error` — so an unanswered write stays `tool.outcome_unknown` (the rows above) |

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
| `running` | user input required | `waiting_input` — reserved: no event produces it. A request waits for the user's input before a run exists (§8); nothing in this release makes a run wait for it |
| `waiting_input` | input provided | `running` — reserved, as above |
| any non-terminal | cancel requested | `cancelled` (after running tasks acknowledge) |
| any non-terminal | `now ≥ deadline_at` | `expired` |

`deadline_at` is fixed when the run is created, by where its plan came from:

| Plan source | `deadline_at` |
|---|---|
| An authored workflow (`source = workflow_manifest`) | Now + the manifest's `deadlineSeconds` (08 §7) |
| A single capability run as a plan of one task, a governed action among them (`source = direct`) | Now + `AEP_CONFIRMATION_TTL_S` + the approval's lifetime (its `expirySeconds`, or the tenant's `approvals.default_expiry_seconds`; 0 when no approval can be required) + one hour to execute, look an unanswered write up and undo |
| A model-written or compound plan (`source = planner`, `compound`) | Now + the request's `max_runtime_seconds` — these only read, and nothing in them waits for a person |

A run never expires under an approval it is waiting for: when an approval is created or escalated for one
of its tasks, `deadline_at` is moved to that approval's `expires_at` plus one hour if it was earlier. The
core moves it, on `ApprovalCreated` and `ApprovalEscalated` (§10.4), which carry the `expires_at`: a run's
deadline is decided in one place. The request's own `run_deadline_at` (03 §5) never moves with it: only a durable
run waits for an approval, and the request of a durable run has none. A
tenant that lengthens its approval lifetime therefore cannot make an authored workflow's `deadlineSeconds`
cut its own approvals short.

### 10.4 Core interface

```python
# aep/orchestration/core.py — no I/O, no clock, no randomness, no uuid.

class TaskMeta(BaseModel):                # facts about a task's capability that the core needs, resolved by the caller
    retry: RetryPolicy
    side_effect: bool
    idempotent: bool
    reconcile_delays_ms: tuple[int, ...] = ()   # non-empty when the capability declares `reconcile`:
                                                # the wait before each look-up (§11.7)
    timeout_seconds: int

def initial_state(plan: Plan, *, workflow_id: str, budget: ExecutionBudget,
                  deadline_at: datetime, task_meta: dict[str, TaskMeta],
                  taint: Taint = Taint()) -> ExecutionState: ...   # the request's starting taint (§3.3)

def apply(state: ExecutionState, event: Event, now: datetime) -> tuple[ExecutionState, list[Effect]]: ...
```

Events (inputs): `WorkflowStarted`, `PlanValidated(ok, error)`, `PreflightPassed(task_id, idempotency_key)`,
`PreflightSkipped(task_id)`, `PreflightNeedsApproval(task_id, approval_spec)`, `PreflightFailed(task_id, error)`,
`ApprovalCreated(task_id, approval_id, expires_at)`, `ApprovalEscalated(task_id, expires_at)`,
`ApprovalDecided(task_id, decision)`, `ApprovalExpired(task_id)`,
`TaskSucceeded(task_id, output_ref, poll_satisfied, usage, tainted, taint_sources)`,
`TaskFailed(task_id, error, jitter_u, usage, refused_before_call, settles_unknown)`, `RetryDue(task_id)`,
`TaskCancelled(task_id, call_started)`,
`CancelRequested(reason)`, `DeadlineReached`.

`usage` is the `UsageSummary` delta of that attempt; the core adds it to `state.counters` and fails the next
release with `budget.exhausted` when a per-request limit is passed. The counters of a run do not start at
zero when its request has already spent something — a planned request's classifier and planner calls
(`RunSpec.usage`, 05 §5.1) — so a limit is the request's, whichever stage spent against it, and a run whose
request has a limit already spent releases nothing. `tainted` and `taint_sources` turn on
`state.taint`, which the engine hands to every later preflight (04 §7.4) — except in a compound plan, whose
parts are separate requests that happen to share a message: there the engine keeps taint per part and hands
a task only its own part's, so whether a part starts tainted never depends on which sibling finished first. `poll_satisfied` is `None` for a task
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
                            "tool.outcome_unknown",
                            "model.unavailable", "model.rate_limited", "knowledge.unavailable"})),
}
```

Delay after failed attempt *n* (1-based):
`min(max_interval_ms, initial_interval_ms × backoff_coefficient^(n−1)) × (1 + jitter × (2 × jitter_u − 1))`.

`RetryPolicy`, `NAMED_POLICIES`, `should_retry` and `delay_ms` live in `aep.common.retry`: the core calls
them, and the core imports nothing of the platform but `aep.common`.

Never retried, whatever the policy says: categories `validation`, `authentication`, `authorization`, `policy`,
`schema`, `business_rule`, `budget`. A non-idempotent side-effecting task is never retried automatically; it
fails and the workflow's compensation, if declared, runs.

`tool.outcome_unknown` — a write that may have happened (§11.7) — follows its own rule, in this order:

1. The task is idempotent and its policy retries the code: retried with the **same idempotency key**, like any
   transient failure; the system of record answers with what it did the first time.
2. The task is not idempotent and is reconcilable: up to three further attempts, each of which looks the
   action up and never calls the write tool. The waits are `AEP_RECONCILE_DELAYS_S`: 5 s after the failure,
   30 s after the first look-up, 120 s after the second — so the look-ups fall 5, 35 and 155 seconds after
   the unanswered call. A look-up that could not look — the system of record unreachable, a timeout, any
   failure that does not settle the question and is not a refusal before the call — counts as one of the
   three and the next is scheduled; it does not end the reconciliation.
3. Otherwise, or when 1 or 2 is exhausted — whatever the last attempt's own failure was, unless it settled
   the question (§10.2) — the task ends `failed` with `tool.outcome_unknown`; unless the task
   is optional the workflow ends `failed`; and **no compensation runs** — undoing earlier steps around an
   action that may have happened can make things worse. A person settles it (§11.7).

`should_retry` decides from the error code, the policy's `retry_on` and the task's facts. It does not read
the catalogue's `retryable` column, which is advice to API callers.

### 10.6 Engines

`ExecutionEngine` protocol: `async def start(plan, ctx, *, run: RunSpec) -> WorkflowHandle`,
`async def cancel(workflow_id, reason, *, tenant_id)`, `async def signal_approval(workflow_id, task_id, decision, *, tenant_id)`,
`async def describe(workflow_id, *, tenant_id) -> WorkflowView`. `RunSpec` is what the execution service
fixed when it created the run — its ids, deadline, source, budget, starting taint and, for a compound plan,
each part's text; `WorkflowHandle.wait()` returns when the run has ended and its request is finished.

**One writer, and a fence.** The core counts its steps (`ExecutionState.seq`: one for every event applied to a
run that has not ended, a late answer for a task already ended included — that one asks for no write; a
terminal run's count is final) and the run's row keeps the
count of the state last written (`workflow_runs.state_seq`, 03 §7). A state is written — rows, outbox
events and audit events in one transaction, under a lock on the run's row — only when its count is above
the stored one. A state that is not newer writes nothing: a second engine on the same run, or a save that is
retried and lands late, cannot move a task backwards or put an event on the stream twice. An engine whose
save was refused as stale no longer owns the run: it stops, closes nothing and finishes nothing. Closing a
lost run (05 §14) takes the same lock, does nothing to a run that is already terminal, and moves the count
past the stored one. A request left open beside a terminal run — the process died between the last save and
the request's ending — is finished from the run by the janitor, with the run's own result; it is not failed.

**An obligation an engine cannot wait for.** The validator's pre-check predicts approvals and confirmations
from what a plan already fixes (§9.3 check 5); one that turns on a bound argument, a `$ctx` default or taint
appears only at a task's preflight. The inline engine cannot wait for a person, so there that preflight is a
refusal: `PreflightFailed` with `workflow.durable_engine_unavailable` and `details.needs` (`approval` or
`confirmation`). No record is created and nothing unapproved runs; a required task fails its run and the
request ends `failed` with that code, an optional one — a part of a compound request — fails alone. A task
that needs both is reported with `needs = "approval"`. The gateway's own check at execution (§11.4 steps 3–5)
answers an obligation that appeared since the preflight in the same way. The
durable engine, when there is one, takes such a run over instead (05 §6.5).

| Engine | Used when | Durability |
|---|---|---|
| `InlineEngine` | None of the conditions of the next row: reads only | State persisted on every transition; runs in the API process for at most the request's `max_runtime_seconds`; a crashed execution is marked `failed` by the janitor, not resumed |
| `TemporalEngine` | Any side effect, any approval, any `workflow` capability, any task with `poll`, or `mode = async` | Survives process restarts; waits for days |

Engine selection is a pure function of the validated plan and the requested mode:
`select_engine(plan, report, caps, requested_mode) -> Literal['inline','temporal']` (05 §6.5). The time a
plan is expected to take plays no part in it: how long a call waits is §5.1.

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
  `tool.`; the constructor refuses any other code. Any other exception becomes `tool.upstream_error` with the
  catalogue's fixed message and `details.unexpected = true` (the gateway treats the outcome of a side-effecting
  call as unknown, §11.7), and its own message is never shown. **Whose words the message is:** a tool whose
  output is trusted (`outputTrust: trusted`) keeps the message it raised. The message of a tool whose output
  is untrusted is its output like any other: the error the platform raises carries the catalogue's message
  for the code, and the tool's words — redacted, cut at 500 characters — are `details.tool_message`, data for
  a person's screen. An error's `message` becomes the text of the assistant turn a failed request leaves in
  its conversation, which a later prompt may show to a model; `details` never do (04 §7.2). What a tool returns must be an instance of its
  declared output model and is validated against the manifest's output schema before anything else sees it
  (`tool.output_invalid`); the adapter does both (`aep.tools.adapters.python`).
- A tool is a coroutine. Blocking calls go through `await ctx.run_blocking(fn, *args)`.

### 11.2 `ToolContext`

```python
class ToolContext(Protocol):
    tenant_id: str
    request_id: str
    subject: SubjectRef                   # { id, type, roles, groups, attributes } of the Principal (§3.1):
                                          # the pseudonymous id, never the raw token, never permissions
    actor_chain: Sequence[ActorRef]       # `ActorRef` is the SDK's own copy of `Actor` (§3.6)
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
    def log(self) -> ToolLogger: ...      # structured (a structlog bound logger satisfies it); tenant and request
                                          # ids are bound; arguments are not
```

### 11.3 `ToolResult`

The gateway returns this to the capability invoker; tools themselves just return their output model.

```python
class ToolResult(BaseModel):
    tool_execution_id: str
    status: Literal["succeeded", "deduplicated", "reconciled"]   # reconciled: found in the system of record (§11.7)
    output: dict[str, JsonValue]          # validated against the output schema
    output_ref: str                       # runtime.task_outputs
    tainted: bool                         # the manifest says `outputTrust: untrusted` — unless the adapter can show
                                          # that no untrusted field is in this result (§20.7)
    flagged: bool = False                 # the tool_output stage found hidden text or a likely instruction (§20.3)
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
    compensation: bool = False            # true only for an `undo_` task created by the core (05 §6.6)
```

`ToolGateway.execute(call: ToolCall, ctx: RequestContext) -> ToolResult`.
Steps run in this order; a failure at step *n* means steps after *n* did not run.

| # | Step | Failure |
|---|---|---|
| 1 | Resolve the tool and version from the registry; it must be `active` or pinned-`deprecated` | `tool.not_registered` when it does not exist; `capability.unavailable` when it exists and is `suspended` — stopped on purpose, by the emergency stop or because a pinned description changed, which is not an internal error |
| 2 | Validate `arguments` against the input schema | `tool.input_invalid` |
| 3 | Build the policy input (subject, actor chain incl. this tool, resource, context, taint). The resource is the tool, with `approval_mode` and `confirmation_mode` copied from the calling capability. When `approval_id` is supplied, load and verify that record first (§13.3) so the caller learns the precise reason; `context.approval` and `context.confirmation` are what the `ApprovalVerifier` reports from stored records — never a value the caller passed | `approval.mismatch`, `approval.expired`, `approval.rejected` |
| 4 | Evaluate policy action `tool.execute` | `policy.denied`, `policy.unavailable` |
| 5 | If the decision still carries `require_approval` or `require_confirmation` — no record was supplied, or policy does not accept the one that was | `approval.required` |
| 6 | Idempotency: if a `succeeded` execution exists for (`tenant_id`, `idempotency_key`), return it as `deduplicated` | — |
| 7 | Rate limit: per tenant per tool (token bucket in Valkey), and, when the manifest sets `rateLimit.perSubjectPerHour`, per subject per tool over a sliding hour | `tool.rate_limited` |
| 8 | Insert `tool_executions` row `running`; redact arguments for storage | — |
| 9 | Resolve connector credentials; build `ToolContext` with the egress allow-list | `tool.upstream_unavailable` if a secret is missing |
| 10 | Execute under `asyncio.timeout(timeout_seconds)` | `tool.timeout`, `ToolError`; for a side-effecting tool `tool.outcome_unknown` (§11.7) |
| 11 | Validate the output against the output schema. Then run the `tool_output` stage (§20.1) over every string in it: clean it, redact secrets in free text (§20.5) and — for a tool whose output is untrusted — screen it. Validate again when the stage changed anything: a value that cleaning made invalid is an invalid output, never one bound onward. What is stored, shown to a model or shown to a person is the cleaned output. An output is also refused when its canonical JSON is larger than 4 MiB or holds a number that is not finite | `tool.output_invalid`; for a side-effecting tool `tool.outcome_unknown` (§11.7) |
| 12 | Store the output (`task_outputs`), redact for logs, update the row to `succeeded` | — |
| 13 | Emit audit event `tool.executed` and telemetry | — |

Recording rules:

- Every error raised at steps 1 to 7 carries `details.stage = "pre_call"`: the tool was not called. A
  caller that must tell "refused" from "failed while calling" (§10.2, the unknown-outcome rows) reads that,
  never the error code.
- A failure at step 1 or 2 is a caller error: it raises, is logged and counted, and leaves no row.
- A refusal at step 4, 5 or 7 inserts a terminal row (`denied`, or `failed` for a rate limit) and emits
  `tool.executed` with `outcome = denied` — a refused action is as auditable as a performed one.
- From step 8 on, the `running` row is updated to `succeeded`, `failed`, `timeout` or — for a side-effecting
  tool whose outcome cannot be established — `unknown`, with the `ErrorInfo`, and
  the audit event is written in the **same transaction** as that update. For a side-effecting tool, if that
  transaction fails the call fails; for a read-only tool the audit failure is logged and the result returned.
- A key names one action of one run. A call whose key already has a row for another tool, another capability,
  other arguments (`args_hash`), another run (`workflow_id`) or — outside a run — another request is refused at step 6 with `conflict.state` (`details.reason =
  "idempotency_key_reused"`), before it could be answered with that action's output or run beside it. Like a
  failure at step 1 or 2 it is a caller error: logged and counted, no row. The key is derived (§11.5), so an
  honest caller never meets this; the gateway checks it because it is the last place that can.
- Only one execution per (`tenant_id`, `idempotency_key`) may be `running` at a time (a partial unique index).
  A second caller gets `conflict.state`, unless the existing row is older than the tool's timeout plus 30
  seconds, in which case it is marked `timeout` — `unknown` for a side-effecting tool, whose process may have
  died after sending — and the new attempt proceeds.
- A definite answer to an attempt settles the earlier `unknown` rows of the same key: they become `timeout`
  with `resolution = 'replayed'` (§11.7).
- Nothing a tool does escapes these rules. Whatever it raises — a `BaseException` that is not a cancellation,
  `SystemExit` and `KeyboardInterrupt` included — is a failure of the tool, classified like any other, and never
  reaches the event loop. The transaction that ends a row runs shielded from cancellation: a caller that is
  cancelled twice still leaves its row ended. A tool is given a copy of the arguments, and a context that is
  closed when the call ends: `http`, `secret()` and `transaction_token()` refuse afterwards, so a task the
  tool left running cannot send anything under an execution that is already recorded.
- A side-effecting execution is never left `running` once nobody is waiting for it. An engine that loses the
  activity executing a write — a timeout, a dead worker — sets that task's `running` rows to `unknown`
  before it reports the failure, so the retry of an idempotent task does not meet `conflict.state` and a
  non-idempotent one is visible to whoever must settle it. A worker job does the same for any `running` row
  of a side-effecting tool older than its timeout plus 30 seconds. A late answer from the first attempt may
  still complete an `unknown` row — a definite answer always wins — with one exception that keeps the
  one-`succeeded`-row-per-key guarantee (03 §6): if another row for the key is already `succeeded` (the replay
  got there first), the late row becomes `timeout` with `resolution = 'replayed'` instead. The other order is
  handled the same way: a replay — or a settlement (§11.7) — that finishes after the late answer has made its
  row `succeeded` meets the unique index, closes its own row as `timeout` with `resolution = 'replayed'`, and
  returns the output of the row that succeeded. One `succeeded` row per key, whichever answer arrives first.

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
same task and different for any change in arguments. For an iteration of a polling task (§9.2 `poll`) the
`task_id` given here is `<task id>#<n>`, `n` counted from 0, so each look is a call of its own; nowhere else
does the suffix appear — the execution row, the stored output, bindings and the plan's result name the task
by its own id (`CapabilityCall.task_id`, with the iteration in `CapabilityCall.poll_iteration`). It is forwarded to the upstream in the header named by the
tool manifest (`idempotency.keyHeader`, default `Idempotency-Key`) when the tool declares support.

### 11.6 Semantic tools

A tool with `implementation.type: semantic` (08 §5) runs one of three fixed operations against a
`SemanticModel` (08 §8.6): `describe`, `values`, `query`. The platform owns their schemas
(`aep/src/aep/schemas/semantic/<operation>-{input,output}.json`, package data read with `importlib.resources`); a pack never writes them. Logic is in `aep.semantic`,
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
provider's metadata for that caller, and — if its declaration sets `visibleTo` — the `groups` the caller's
transaction token for this model carries (§18) include one of those names — the model's tools all declare
the same map (08 §12, rule SF16), so there is one answer. `visibleTo` only trims what is shown; enforcement
is the provider's.

#### `describe`

Input: `{ "question"?: string (≤ 4000) }`. Output — everything an agent needs before it writes a query:

```json
{
  "model": "collections.metrics",
  "today": "2026-12-13", "timezone": "Asia/Ho_Chi_Minh",
  "caller": { "team": "early_stage" },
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
- `caller` holds the caller's own values of the attributes the model lists under `callerAttributes`
  (08 §8.6), taken from the principal — so "my team" has an answer the model did not have to guess. An
  attribute the caller does not have is absent, and a question that needs it is declined as ambiguous.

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
| `search` | One provider lookup as the caller for that exact value (cached). Found → kept. Not found → one lookup with `contains`, limit 5, whose results become `closest` → `unknown_value`. For a dimension declared `untrusted` the error carries **no** `closest` — only the count and the advice to use the `values` operation: an error message is not content-marked and does not taint, so it must not carry text an outsider wrote (§20.7). At most three such filters are checked per query; further ones run unchecked and add the warning `unverified_filter_values`. |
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

### 11.7 Unknown outcomes and reconciliation

A call to a tool with `sideEffect: true` that was sent and not answered has an **unknown** outcome: the system
of record may have acted. Recording it as a failure invites the user to ask again, which is how duplicate
orders, payments and messages are made. The platform never does.

**What counts.** At gateway step 10, for a side-effecting tool, each of these ends the execution `unknown`
with error `tool.outcome_unknown`:

- the gateway's own timeout fires;
- the tool raises `ToolError("tool.outcome_unknown")` or `ToolError("tool.timeout")`;
- the tool raises anything else that is not on the list below;
- the tool returns and its output is not accepted — not an object, not valid against the output schema, too
  large, not storable (steps 10 and 11). The action ran; a malformed answer does not say what it did, and a
  plain failure would invite the retry that does it twice.

The list is closed. For a side-effecting tool only these end the row `failed`, because each says the action
did not happen: `tool.entity_not_found`, `tool.business_rule`, `tool.upstream_error` and `tool.rate_limited`
(the system of record answered, and refused); `tool.upstream_unavailable` and `tool.egress_denied` (nothing
was sent — the egress client raises neither once a request has left); `tool.input_invalid` and
`tool.not_registered` (the adapter refused before it built a request). Any other code a tool raises is
recorded `unknown`.

`ctx.http` (05 §9) raises `tool.outcome_unknown` for a side-effecting tool when a request was written and no
definite answer came back — a read timeout, a connection lost after sending, or a 5xx response — and keeps
`tool.upstream_unavailable` for failures before anything was sent (name resolution, connection, TLS), which are
safe to report as failures. A 4xx is an answer: the action did not happen.

**Settling it.** Three ways, tried in this order (the retry rules are §10.5):

| The capability declares | What the platform does | Result |
|---|---|---|
| `risk.idempotent: true` | Re-enters the pipeline with the same idempotency key | The upstream returns what it did the first time; one action |
| `reconcile` (below) | On each later attempt, calls the lookup instead of the tool | Found → the `unknown` row becomes `succeeded` and the task succeeds with status `reconciled` and the output the lookup returned. Not found on the third attempt → the row becomes `failed`, the task fails with `tool.upstream_unavailable` (`details.reconciled = "absent"`), and compensation runs as for any failure |
| Neither, or the above exhausted | Nothing more | The task fails with `tool.outcome_unknown`; the workflow fails without compensation; the row stays `unknown` until a person resolves it |

**`reconcile`** on a capability manifest (08 §4) names a read-only capability that answers "was this done?":

```yaml
reconcile:
  capability: collections.promise.find     # executionType tool, no side effect, tier ≤ R1
  input:
    case_id: $args.case_id                 # $args.<path>: a value of the write's resolved arguments
    request_key: $ctx.idempotency_key      # the key the write was sent with
```

Its output must be `{ "found": bool, "output": object | null }`; when `found` is true, `output` validates
against the write capability's output schema. The invoker calls it through the gateway as the same subject —
its own policy check, its own audit row. A lookup that fails counts as an attempt and leaves the row `unknown`.
Which attempt it is comes from the task's persisted `reconcile_attempts` (1, 2 or 3), never from counting
rows: a lookup refused before it reached the gateway leaves no row and is an attempt all the same.

**An optional step.** An unknown outcome on an optional task does not stop the workflow — an optional failure
never does — but it is settled in the same three ways, its row stays `unknown` until it is, and the request's
result carries the warning `outcome_unknown` with the step's title.

**Resolution by a person.** `GET /v1/admin/unknown-outcomes` lists the open rows; `POST
/v1/admin/tool-executions/{id}/resolution` records `done` (the row becomes `succeeded`, with no output) or
`not_done` (`failed`), with a note and the resolver's id. Recording a resolution does not resume or compensate
the workflow: what happens to its remaining steps is the decision of whoever resolved it, guided by the
runbook (07 §7). The row's `resolution` is one of `replayed`, `reconciled_done`, `reconciled_absent`,
`manual_done`, `manual_not_done`, or null while open.

**What the user is told.** A request that ends on an unsettled write has `status = failed`, error
`tool.outcome_unknown`, the warning `outcome_unknown`, and the template `fail.outcome_unknown`: it says the
action may have happened, that it must not be repeated, and that the owner has been alerted.

---

## 12. Policy

Module `aep.policies`. Engine: Open Policy Agent, queried at `POST {AEP_OPA_URL}/v1/data/aep/authz/decision`.

### 12.1 Decision input

Shape follows the OpenID AuthZEN Authorization API 1.0 information model (subject, action, resource, context).

```json
{
  "subject": {
    "type": "user", "id": "8f1c…", "client_id": null, "tenant_id": "acme", "operator": false,
    "roles": ["employee", "collections_analyst"], "groups": ["/staff", "/collections/analysts", "/teams/early_stage"],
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
    "approval_mode": "policy", "confirmation_mode": "auto",
    "classification": "confidential", "residency": "any",
    "enabled_for_tenant": true, "status": "active"
  },
  "context": {
    "request_id": "req_…", "channel": "portal", "execution_mode": "single_agent",
    "environment": "dev", "time": "2026-12-06T02:15:30.123Z",
    "tenant_settings": { "r2_requires_approval": false, "r3_dual_control": false },
    "taint": { "untrusted_content": false },
    "origin": "text", "confirm_requested": false,
    "compensation": false,
    "confirmation": "none",
    "acting_agent": null,
    "approval": null,
    "arguments_summary": {},
    "data_residency": "any"
  }
}
```

`subject.client_id` is the registered client of a machine (`type: "service"`) and `null` for a person, so a
pack policy can name the one machine that may do something.

`context.arguments_summary` holds only the argument fields the capability manifest lists under
`spec.authorization.policyArguments` — policy never sees the whole payload.

`subject.operator` is true when the subject's tenant is `AEP_OPERATOR_TENANT`. `subject.roles`, `groups` and
`attributes` are the `Principal`'s — granted by this tenant (§3.1). `actor_chain` is in the input as a
record; rules read `context.acting_agent`, the current actor, and nothing further up the chain.

`context.acting_agent`, when the call is made by an agent on the subject's behalf:
`{ "id": "collections.analyst_agent", "version": "1.0.0", "allowed_capabilities": ["collections.semantic.describe", "collections.semantic.values", "collections.semantic.query"] }`.
The example above shows the invocation *of* the agent-backed capability by the user, so it is `null` there; it is
set on the capability invocations the agent itself makes.

`context.approval`, when an approval accompanies the call:
`{ "approval_id", "status": "approved", "payload_hash", "expected_payload_hash", "approver_ids": [..], "requested_by", "expires_at" }`.
`payload_hash` is the hash stored on the approval; `expected_payload_hash` is recomputed by the platform from the
arguments about to run. It is `null` for a record that needed only the requester's confirmation
(`min_approvals = 0`): that record is represented by `context.confirmation` alone.

For `tool.execute` the resource is the tool, with `approval_mode` and `confirmation_mode` copied from the
capability that calls it, so the gateway's decision and the invoker's rest on the same facts.

`resource.external_communication` is true when the capability declares `risk.externalCommunication`, **or**
when the tool behind it can reach a host outside the enterprise (`is_external`, §20.8). The second half is
computed by the platform from the tool's egress list, at the invoker and again at the gateway, so the control
does not rest on an author remembering to set a flag.

`context.origin` and `context.confirm_requested` come from the `RequestContext` (§3.3).
`context.confirmation` says whether the requester has confirmed, and is computed by the platform from stored
records (the `ApprovalVerifier`, §13.3), at the invoker's preflight and again at the gateway:
`"given"` when this task's authorization record was confirmed by the subject and its stored hash equals the
recomputed one; `"inherited"` when an earlier side-effecting task of the same workflow was confirmed;
`"none"` otherwise. `context.compensation` is `true` only for a task the core generated to undo a step that
succeeded (`undo_<task_id>`, 05 §6.6): an undo is authorised by the action it reverses and carries neither
obligation.

Every key shown is always present (`null` when not applicable) so a rule never has to distinguish "absent" from "null".
Two keys of the resource are not `null` when they do not apply, because `null` would mean something to a rule:
`resource.residency` is `"any"` for a resource that is neither a capability nor a tool — `residency.violation`
compares it with `context.data_residency`, and a `null` would differ from every residency and deny everything
in a tenant pinned to one — and `approval_mode` / `confirmation_mode` are `"policy"` / `"auto"`, as said above.
`resource.tenant_id` is `null` for a capability or a tool (a global definition, enabled per tenant through
`enabled_for_tenant`) and a release, and the tenant of the thing otherwise — for an administrative action, the
tenant acted on (05 §2.1), never the caller's by default.

All dynamic facts are **in the input**. The policy engine holds rules only, no data about tenants or users — so
a decision is reproducible from its input and there is no data-synchronisation path to go stale (ADR-006).
The input is stored with the decision for `AEP_POLICY_INPUT_RETENTION_DAYS` so that a candidate bundle can be
replayed over it (§21.8); it holds nothing but what is shown above.

### 12.2 Permission resolution

Before calling the engine, `aep.policies.permissions.resolve(principal)` computes `subject.permissions`:
the union of `permission` over the `active` rows of `control.role_bindings` of the tenant whose `principal`
is one of `principal.principals()` (role, group and service entries) — a `suppressed` row grants nothing,
and neither does a row seeded by a pack that is not currently enabled for the tenant —
**minus every operator permission unless the subject's tenant is the operator tenant** (§21.1), and, for a
service subject, **minus every permission `scopes.machine_may_hold` refuses** (§21.1). Cached per subject type,
(tenant, sorted roles+groups, service id) for 60 seconds, invalidated on a registry revision bump, which
every binding change makes. A permission ending `.*` matches any permission with that prefix.

### 12.3 Actions

| Action | Resource type | Evaluated by |
|---|---|---|
| `capability.invoke` | `capability` | Router pre-check, plan validator, capability invoker |
| `tool.execute` | `tool` | Tool gateway step 4 |
| `knowledge.read` | `knowledge_source` | Knowledge service before retrieval |
| `knowledge.write` | `knowledge_source` | Ingestion API (§14.6) before any change to a source's documents or permissions |
| `knowledge.review` | `knowledge_source` | The screening decision of §14.6 |
| `guards.review` | `tenant` | The findings list and verdicts of §20.6 |
| `model.use` | `model_profile` | Model gateway before a call that carries classified data |
| `request.read` · `conversation.read` · `conversation.delete` | `request` · `conversation`, with `owner_id` = whose it is | Runtime API. The owner's and nobody else's; another person's request is read as the inspector's record (§5.11) |
| `trace.read` | `request`, with `owner_id` = whose it is | `GET /v1/traces/{trace_id}` (§6): the owner or a holder of `platform.audit.read` |
| `workflow.read` · `workflow.cancel` | `workflow`, with `owner_id` = whose it is | Runtime API. `workflow.read`: the owner, `platform.audit.read` or `platform.tenant.admin`; `workflow.cancel`: the owner or `platform.tenant.admin` |
| `approval.read` · `approval.decide` | `approval` | Approvals API |
| `registry.read` · `registry.submit` · `registry.review` · `registry.activate` | `release` | Control-plane API — operator plane. The transition `security_review → approved` is also refused with `baseline.self_approval` for a reviewer who approved a baseline the release must name (§6, 08 §9) |
| `killswitch.use` | `registry_item` | Control-plane API — operator plane |
| `tenants.manage` | `tenant` (the tenant acted on) | Tenant life, pack enabling, operator-owned settings, service clients; and an operator's read of another tenant's settings, enabled packs, service clients and held changes — operator plane |
| `tenant.admin` · `audit.read` · `usage.read` | `tenant` | Control-plane API. `usage.read` is open to `platform.tenant.admin`, `platform.audit.read` or `platform.insights.read` |
| `audit.read_platform` | `tenant` with a null tenant id | The platform's own events (`?scope=platform`) — operator plane, `platform.tenants.manage` |
| `access.admin` · `access.read` · `subjects.read` | `tenant` | Bindings; the access report, its explanation and its review (`access.read`); the list of subjects (`subjects.read`). Both reads are open to `platform.access.admin` or `platform.audit.read`. An operator may read another tenant's subjects — needed to lock one — and not its access report |
| `subjects.lock` · `subjects.unlock` | `subject`, with `id` = the subject and, for an unlock, `owner_id` = who set the lock | The lock (§21.4). Refused with `lock.self` when the caller is the subject, or unlocks a lock they set |
| `admin_change.decide` · `admin_change.cancel` | `admin_change`, with `owner_id` = its requester and `permission` = what the change needed | The decision on a held change, by someone else (`change.self`); its withdrawal, by its requester only (`change.not_requester`) (§21.3) |
| `admin_change.read` | `tenant` (the caller's) | The list of held changes and one held change (§21.3). Open to any signed-in person of the tenant — the service returns only the changes the caller asked for or may decide — and refused to a machine (`service.not_permitted`); it is the action the machine check of those two reads asks. An operator's read of another tenant's held changes is `tenants.manage` |
| `understanding.review` | `tenant` | Review-queue API (§6) |
| `quality.review` · `quality.read` | `tenant` | The answer-review queue (§5.11) · its summary, which holds counts only and is open to `platform.quality.review`, `platform.audit.read` or `platform.insights.read` |
| `quality.export` | `tenant` | The reviewer's own export of items they judged (§5.11): `platform.quality.review` |
| `request.inspect` | `request` | The request record (§5.11) |
| `requests.search` | `tenant` | The search for a request (§5.11): `platform.requests.inspect` or `platform.audit.read` |
| `reports.read` | `tenant` | The approvals, cost and guards reports of §6: `platform.insights.read` or `platform.audit.read`; the per-approver section of the approvals report only with `platform.audit.read`. The quality-evidence report is `audit.read` |
| `me.work` | `tenant` | What waits for the caller (§5.8): any signed-in person |
| `evaluations.read` · `models.read` | `tenant` with a null tenant id | The evaluation runs, judges and model profiles of §6 — operator plane, `platform.registry.read` |
| `evaluations.approve_baseline` | `evaluation_run`, with a null tenant id and `owner_id` = the submitter of the run's release, null when the run has none | Approving a run as a baseline through the interface (§6) — operator plane, `platform.registry.review`. Refused with `baseline.self_approval` when the caller is that submitter |

### 12.4 Decision

```json
{
  "allow": true,
  "reasons": ["ok"],
  "obligations": {
    "require_approval": { "required": false, "approver_principals": [], "min_approvals": 1,
                          "expires_in_seconds": 86400, "rule": "" },
    "require_confirmation": { "required": false, "rule": "" },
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

`require_confirmation.required = true` means: "permitted **once the requester has confirmed the resolved
action**" (§13.4). It is raised for a side-effecting capability called for a user, outside a compensation,
when `context.confirmation` is `"none"` and any of these holds: `context.origin` is `proposal` (values a model
chose are always confirmed, whatever the mode); the capability's `confirmation_mode` is `always`; it is `auto`
and `context.origin` is `text`; it is not `never` and `context.confirm_requested` is true. Both obligations
may be raised by one decision; one authorization record then carries both stages.

Reason codes (stable strings, used in metrics and audit): `ok`, `input.invalid`, `action.unknown`, `tenant.mismatch`,
`permission.missing`, `scope.operator_only`, `service.not_permitted`, `change.self`, `change.not_requester`,
`lock.self`, `baseline.self_approval`, `capability.disabled`,
`capability.not_active`, `agent.not_allowlisted`, `agent.callee_forbidden`,
`agent.side_effect_forbidden`, `agent.external_after_untrusted`, `risk.r4_restricted`, `risk.approval_required`, `confirmation.required`, `approval.invalid`, `approval.self`,
`classification.exceeds_clearance`, `residency.violation`, `taint.requires_approval`,
`owner.mismatch`, and pack rules as `pack.<pack_id>.<rule_name>`.

`input.invalid` and `action.unknown` are the baseline's "deny by default" (04 §4.3): an input that is not the
whole document of §12.1, and an action the baseline has no entry for. A correct build produces neither; one
decision carrying either raises an alert (06 §8), and its caller is told `permission` like any other refusal.

`risk.approval_required` and `taint.requires_approval` are also the two values of an approval obligation's
`rule` — an approval the action needs anyway, or one needed only because of what the run had read — and the
approval record keeps the value as `policy_rule` (03 §8). A channel a capability is not offered on is not a
denial: the capability is simply not discovered there (05 §4.1).

**What a caller is told.** The reasons are the server's: they are stored with the decision and counted, and
never sent. A refusal is `403 policy.denied` (or, for a resource the caller may not know exists, the `404` it
would get for an unknown id — the repository's filters run first, and no decision turns a `404` into a
`403`). Its one public part is `reason` (§4.1), from a fixed list: `service.not_permitted` when that is among
the reasons; else `scope.operator_only`; else `permission` when `permission.missing` is; else `change.self`,
`change.not_requester`, `lock.self`, `baseline.self_approval`, the first present; else `permission`. A route
whose check before the engine was one question — "is this an operator?" (enabling a pack, a machine caller, a
setting of the operator plane, a held change of the operator plane, the operator queue) — answers
`scope.operator_only` for every refusal but a machine's, as it did. `decision_id` is kept with the error on
the server, in the log line, never in the body.

Three further reason codes are produced by the platform itself, before the policy engine is asked:
`tenant.suspended` (the tenant is not `active`), `subject.locked` (the subject is locked, or its service
client disabled — a job that copies "disabled" from the identity provider sets such a lock, WP-10.4) and
`authz.expired` (the workflow's authorization window has closed). All three are decided in this order before
every durable task (04 §3.5); the first two also at ingress, where they are the HTTP errors
`auth.tenant_suspended` and `auth.subject_locked`. Each is stored as a decision and audited like any other
denial.

Two more are produced by the platform before the policy engine is asked, for a person's token whose `azp` is `aepctl` (§6, "The command line"): `client.not_permitted` (the subject does not hold `platform.cli.use` in the tenant the token names) and `client.cannot_decide` (the route is not a `GET` and is not marked `x-aep-cli`). Both are `403 policy.denied`, stored and audited like any other denial.

### 12.5 `PolicyDecisionPoint` protocol

```python
class PolicyDecisionPoint(Protocol):
    async def evaluate(self, request: PolicyInput) -> PolicyDecision: ...
    async def revision(self) -> str: ...
```

Implementations: `OpaPolicyDecisionPoint` (HTTP), and `StaticPolicyDecisionPoint` for unit tests only — the
application refuses to start with the static implementation unless `AEP_ENV=test`.

**Decisions and checks.** `PolicyService` asks the engine in two ways, with the same input and the same rules:

| | `authorize` / `require` — a decision | `check` — a question |
|---|---|---|
| Used when | the answer settles whether something the caller asked for happens: an invocation, a tool call, an administrative call, a read or deletion of a named thing, the refusal of a request | the platform is filtering a list the caller did not name the items of: `GET /v1/capabilities`, `GET /v1/agents`, the router's look at an intent's candidates (05 §4.1), the access explanation (§21.8) |
| Stored | a row of `runtime.policy_decisions` — every allow; a denial unless it repeats one just stored (below) | nothing |
| Audited | `policy.evaluated` for a denial or an obligation; repeats of a denial folded (below) | nothing |
| Counted | `aep_policy_decisions_total` | `aep_policy_checks_total` |

A check never authorises anything: whatever it lets into a list is decided again, and recorded, when the caller
acts on it. A list of two hundred capabilities is two hundred questions and no rows — recording each would
write a denial into the audit trail for every capability a person was never going to use, and hand any caller a
way to fill it. `check` is called from the modules a test names (`tests/unit/test_policy_check_guard.py`) and
from nowhere else.

**A repeated denial is folded.** A caller who is refused can ask again as often as they like, and every
refusal recorded in full would let any signed-in person fill their tenant's decisions table and its audit
trail at will. So a denial is recorded as `auth.denied` is (§16.2): the first denial of a key — tenant,
subject, action, resource type and id, the reasons — is stored and audited in the request, as an allow is.
A denial with the same key within the next 60 seconds writes nothing in the request: it is counted
(`aep_policy_decisions_total`), logged with its request id, and answered exactly as the first — the
`decision_id` kept with the error is the first one's. When the window closes, if there were repeats, one
more `policy.evaluated` event is written to the tenant's trail with `details.decision_id` the first
decision's and `details.repeats` their number; then the key is free again. At most about 1,000 keys are open
in a process at once; beyond that a denial folds into the key of its tenant, action and reasons alone. An
allow is never folded: every allow has its own row.

**Nothing to decide, nothing recorded.** The engine is asked about a thing that exists. A request for an id
that names nothing in the caller's tenant — a conversation, a request, a capability that is not in the
tenant's snapshot — is `404 resource.not_found` with no decision: there is no resource to describe and no
owner to compare. A thing that exists and is not the caller's is a decision (`owner.mismatch`), recorded,
and the same `404` to the caller.

**Every `policy.denied` leaves a record.** A refusal with that code has a stored decision behind it, with
one exception that leaves a record of its own: the registry lifecycle's checks on a move (the submitter,
separation of duties — 08 §9), which need facts the engine is not given and write an audit event for the
refused move. The command line is outside this rule: an `aep` command is run by someone holding the
database's credentials, with no token and so no subject for the engine to decide about; a command that is
refused (`aep subjects lock` on the very subject named as its actor, say) prints why and changes nothing,
and a command that changes something writes its audit event as every change does (04 §5.3). A service that knows a refusal before asking — the requester deciding their own held change,
someone else withdrawing it, a change of an operator permission asked for outside the operator tenant —
still asks the engine first, whose rules say the same (`change.self`, `change.not_requester`,
`scope.operator_only`), so that the attempt is on record; the service's own check stays as the second line.

Failure behaviour: timeout or connection error → `PlatformError("policy.unavailable")`. There is no
"allow on error" path anywhere in the codebase; `test_policy_fail_closed` proves it. The same holds for a
non-200 answer, a body that is not JSON, one without `result` (OPA's answer for an undefined rule — a bundle
not loaded, or a pack rule in error), a `result` that is not a `PolicyDecision` (including an `allow` whose
`reasons` are not exactly `["ok"]`), and a decision that cannot be recorded.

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

### 13.2 The authorization record

One record per side-effecting step that needs a person: the requester's confirmation, the approval of others,
or one after the other. `ApprovalView` is returned by `GET /v1/approvals/{id}`.

```json
{
  "approval_id": "apr_…", "status": "pending",
  "confirmation": { "required": true, "confirmed_at": "2026-12-06T02:16:02.000Z", "via": "reply" },
  "capability_id": "procurement.po.create", "capability_version": "1.0.0", "title": "Create purchase order",
  "action_summary": "Create a purchase order for 50 units of SKU-1042 from supplier sup_17",
  "justification": "Requested by Alice: 'Create a purchase order for 50 units'",
  "origin": "text",
  "payload": { "sku": "SKU-1042", "quantity": 50, "supplier_id": "sup_17", "unit_price": "12.50" },
  "payload_hash": "9f2c…e1",
  "consequences": [ "Commits 625.00 USD of the Q4 procurement budget", "Supplier is notified by email" ],
  "evidence": [ { "label": "Catalogue check", "value": "true", "untrusted": false } ],
  "acknowledgements": [ "The quantity matches the signed purchase request" ],
  "reversible": true, "undo": "Cancel purchase order",
  "later_steps": [ "Notify the requester" ],
  "taint_sources": [],
  "requested_by": "8f1c…", "acting_agent": null,
  "policy_rule": "risk.approval_required",
  "route": 1, "approver_principals": ["role:approver"], "min_approvals": 1,
  "escalation": { "after_seconds": 14400, "principals": ["role:procurement_manager"], "escalated_at": null },
  "step_up": true,
  "decisions": [],
  "expires_at": "2026-12-07T02:16:02.000Z", "created_at": "2026-12-06T02:15:30.123Z",
  "request_id": "req_…", "workflow_id": "wf_…", "task_id": "create_po"
}
```

| Field | Meaning |
|---|---|
| `status` | `awaiting_confirmation` → `pending` → `approved`; or `rejected`, `expired`, `cancelled`. A record that needs no confirmation starts `pending`; one that needs no approval goes from `awaiting_confirmation` straight to `approved`. `cancelled` is reached from `awaiting_confirmation` (the requester cancels, or a newer request supersedes it) and from either open status when the task's payload changes or its workflow is cancelled |
| `confirmation` | `{ "required", "confirmed_at", "via" }`; `via` is `api` or `reply` (§13.4) |
| `action_summary`, `consequences` | Rendered from the capability's `approval.summaryTemplate` (its `title` when it has none) and `approval.consequences` with the resolved arguments |
| `origin` | The request's origin (§3.3) |
| `evidence` | Facts from earlier steps, declared on the workflow step (§13.5). Stored when the record is created; not part of the hash |
| `acknowledgements` | Statements an approver must tick to approve (08 §4.2) |
| `reversible`, `undo` | The capability's `risk.reversible`, and the title of the step's compensation capability or `null` |
| `later_steps` | Titles of the workflow's other side-effecting steps that have not run yet |
| `taint_sources` | Where untrusted content entered the run (04 §7.4); empty when the run is not tainted |
| `route` | 1-based position of the matched entry of the capability's `approval.routes`, or `null` when it declares none |
| `min_approvals` | 0–3. 0 = the requester's confirmation is the only decision |
| `step_up` | A decision needs a recent sign-in (§13.3 rule 7): the capability is tier R3 or the run is tainted |
| `expires_at` | When the current stage lapses: the confirmation while `awaiting_confirmation`, the approval while `pending` |
| `decisions[]` | `{ "approver_id", "decision", "comment", "created_at" }` |

Everything a person reads here is rendered by the platform from manifest templates and stored data —
deterministic, never model-written text, so what is confirmed and approved is what will run.

### 13.3 Decision rules

`ApprovalService.decide(approval_id, approver: Principal, decision, comment, payload_hash, acknowledged)`:

1. The record exists in the approver's tenant and is visible to them (rule 6 of this list, or an auditor),
   else `resource.not_found`.
2. `status == 'pending'`, else `conflict.state`. An approver never reaches this rule for a record still
   awaiting its requester's confirmation — rule 1 hides it from them (`404`); the requester, who can see it,
   gets `conflict.state`.
3. `now < expires_at`, else mark `expired` and raise `approval.expired`.
4. `payload_hash == stored payload_hash`, else `approval.mismatch`.
5. `approver.subject_id != requested_by`, else `approval.self_approval`.
6. `approver.subject_type == "user"`, `approver.principals()` intersects `approver_principals`, and policy
   `approval.decide` allows, else `approval.not_authorized`. Policy requires the permission
   `platform.approvals.decide`: being named by a route makes a principal *eligible*; the tenant's role
   bindings make it *able*. A route naming a role that lacks the permission can never be satisfied, which
   `aep approvals check` reports (§13.5).
7. If `step_up`: `approver.auth_time` is set and `now − auth_time ≤ approvals.decision_max_auth_age_seconds`,
   else `auth.step_up_required` with the header
   `WWW-Authenticate: Bearer error="insufficient_user_authentication", max_age="<that many seconds>"`
   (RFC 9470). Nothing is recorded; the client signs the approver in again and repeats the call. A token whose `azp` is `aepctl` never satisfies this rule (§6, "The command line"): it gets the same `401`, and such a token cannot decide an approval in any case (`x-aep-cli` is not set on the decision route).
8. A `reject` whose `comment` has fewer than 3 characters after trimming, or an `approve` whose `acknowledged`
   is not exactly the positions of every acknowledgement, → `approval.incomplete`.
9. Insert the decision (unique per approver) with `review_ms` (§13.5). One `reject` → status `rejected`.
   `approve` count ≥ `min_approvals` → `approved`. An approval given by someone who is locked at this
   moment is not counted — under dual control, the first approver being locked while the record waits for
   the second sends it back to needing two.
10. Emit audit `approval.decided`; signal the engine; queue the requester's notification (§13.6).

Verification at execution time (gateway steps 3–5): the record is `approved`, not expired, belongs to this
workflow and task, its confirmation was given if it was required, and `approval_payload_hash(...)` recomputed
from the arguments about to run equals `payload_hash`. A mismatch raises `approval.mismatch` and the action
does not run (test scenario T14). And none of the approvers it counts is locked now
(`LockCheck.is_locked_now`, §21.4): a lock withdraws what the locked person approved and has not yet been
carried out. The step then fails with `approval.not_authorized`, `details.reason = "approver_locked"`, and
the requester asks again. What that person approved and *was* carried out is not undone; the lock runbook
lists it for review (07 §7).

The invoker and the gateway both learn these facts through one port, and from nowhere else:

```python
class VerifiedRecord(BaseModel):          # aep.common.approvals
    approval: ApprovalContext | None      # None for a record that needed only confirmation (§12.1)
    confirmation: Literal["given", "none"]

class ApprovalVerifier(Protocol):         # aep.common.ports
    async def verify(self, approval_id: str, call: ToolCall, ctx: RequestContext) -> VerifiedRecord: ...
    async def confirmation_state(self, workflow_id: str | None, task_id: str | None,
                                 ctx: RequestContext) -> Literal["inherited", "none"]: ...
```

`confirmation_state` answers for a call that has no record of its own: `"inherited"` when another task of the
same workflow has a record with `confirmed_at` set and `requested_by` equal to the subject, `"none"`
otherwise. `context.confirmation` is `verify(...).confirmation` when the call carries a record that was
confirmed, else `confirmation_state(...)`. Because the gateway asks the store, a caller cannot claim a
confirmation that was not given.

### 13.4 Confirmation by the requester

A different control from approval, answering a different question: not "is this allowed?" but "is this what
you meant?". It is demanded by the policy obligation `require_confirmation` (§12.4) — by default for a write
asked for in a sentence or proposed by an agent, and not for one submitted from a form. A sentence the
platform itself offered — a part of a compound request it deferred or asked about — and the user sent back
unchanged is still a sentence a model worded: it is confirmed as under `auto`, even where the
capability says `never` (05 §2.3).

`ApprovalService.confirm(approval_id, caller: Principal, decision, payload_hash, *, via)`, with `decision`
`confirm` or `cancel` and `via` `api` or `reply`:

1. The record exists in the caller's tenant and `requested_by == caller.subject_id`, else
   `resource.not_found`. While a record awaits confirmation only its requester sees it; a holder of
   `platform.audit.read` can read it and gets `approval.not_authorized` here.
2. `status == 'awaiting_confirmation'`, else `conflict.state`.
3. `now < expires_at`, else mark `expired`, cancel the workflow with reason `confirmation.expired`, and raise
   `confirmation.expired`.
4. `payload_hash == stored payload_hash`, else `approval.mismatch`.
5. `cancel` → status `cancelled`; cancel the workflow with reason `confirmation.declined`.
6. `confirm` → store `confirmed_at`, `confirmed_via` and the evidence of §13.3's decision row. Then, when
   `min_approvals ≥ 1`: status `pending`, `pending_at = now`, `expires_at = now +` the approval lifetime, and
   the approvers are notified (§13.6); when `min_approvals = 0`: status `approved`, `decided_at = now`,
   `expires_at = now +` the approval lifetime — the window in which the confirmed action may run — and the
   engine is signalled.
7. Emit audit `confirmation.decided` and the stream event of the same name.

A workflow cancelled for either reason ends `cancelled` with that code as its error, and the request's reply
is the template `confirm.cancelled` or `confirm.expired`: nothing was changed.

**The lifetime** is `AEP_CONFIRMATION_TTL_S` (15 minutes). A confirmation is a decision made while the
request is in front of the person; one left overnight is not.

**One at a time.** Creating a record in `awaiting_confirmation` cancels any record of **another workflow**
awaiting the same requester's confirmation in the same conversation (audit `via = superseded`), and that
workflow with it. Records of the same workflow are left alone: a workflow whose first writes run in parallel
has one record per write, each confirmed on its own through the endpoint.

**A reply in a text channel.** A message is treated as the decision only when all of these hold (05 §2.2):
the caller has exactly one record awaiting confirmation in that conversation, not expired; no request has been made in
the conversation since the record was created; and the message, folded and stripped of trailing punctuation,
is one of the words in the locale's `confirm.words.yes` (`confirm`, `confirmed`, `yes`, `yes confirm`,
`go ahead`, `proceed`) or `confirm.words.no` (`cancel`, `no`, `stop`, `abort`). The platform then calls
`confirm` with the stored hash and `via = "reply"` — the hash is that of the one record the conversation last
showed. Any other message is handled as an ordinary message and leaves the record as it is, still confirmable
through the endpoint until it lapses. No model reads a confirmation, and "yes, but make it 60" is not one: it
is a new request, which is previewed in its turn.

**What is shown.** `RequestResult.confirmation` (§5.2), built from the record: the summary, consequences and
payload, whether the action can be undone, the side-effecting steps that follow, whether someone else must
approve afterwards, and `prompt` — the template `confirm.prompt` rendered with the summary.

### 13.5 Routes, evidence, escalation and review time

**Routes** choose who approves, and how many, from the arguments. Policy decides *whether* approval is
needed; the manifest decides *who*.

```python
class ArgumentCondition(BaseModel):
    argument: str                         # dotted path into the resolved arguments
    op: Literal["equals", "not_equals", "in", "exists", "gt", "lt"]   # (a manifest with another op is reported as rule SF22)
    value: JsonValue = None

class Escalation(BaseModel):
    after_seconds: int                    # 300 – 604800
    principals: list[str]

class ApprovalRoute(BaseModel):
    when: list[ArgumentCondition] = []    # all must hold; empty = always
    approver_principals: list[str]
    min_approvals: int = 1                # 1 – 3
    escalation: Escalation | None = None

def select_route(approval: ApprovalManifest, arguments: JsonValue) -> tuple[int | None, ApprovalRoute]: ...
```

`select_route` (module `aep.approvals.routes`, pure) returns the first route whose conditions all hold, with
its 1-based position. A capability that declares no routes yields `(None, ApprovalRoute(...))` built from its
`approverPrincipals` (default `["role:approver"]`), one approval and its capability-level `escalation`. A
route's own `escalation` replaces the capability-level one; a route without one inherits it. `gt`
and `lt` compare as decimals when both sides are numbers or numeric strings and are false otherwise; a
missing argument makes every condition but `exists` false. The validator requires the last route to have no
`when` (08 §12, SF22), so a route always matches.

The record's `min_approvals` is `max(route.min_approvals, obligation.min_approvals)` when policy demands
approval, and 0 when it does not — a route never creates or removes the need for approval. Whether a small
amount needs approval at all is a pack policy rule over `policyArguments` (04 §4.4).

Every principal a route or an escalation names must hold `platform.approvals.decide` in the tenant (§13.3
rule 6). A pack cannot grant a platform permission, so this is the tenant administrator's binding.
`aep approvals check --tenant <id>` lists, for every enabled capability, each route and escalation principal
and whether a role binding gives it the permission; it exits non-zero when one does not.

**Evidence.** `PlanTask.approval_evidence` (§9.2) — from the workflow step's `approvalEvidence` (08 §7), at
most 8 entries — is resolved at preflight from the stored outputs of earlier tasks. A scalar is shown as text
cut at 200 characters; an array of scalars joined with `", "` and cut at 500. `untrusted` is true when the
producing output is tainted; a channel shows such a value as plain text, marked. Evidence is what the
approver is given to judge by; it is not what runs, so it is not in the hash. A fact that must still be true
when the action runs belongs in the arguments — a version, an `etag`, a checksum — where a change breaks the
hash or is refused by the system of record (deep dive 05 §3.3).

**Escalation and reminder**, both done by the approval sweeper, once each per record: when a `pending` record
has waited `after_seconds`, the escalation principals are appended to `approver_principals`, `escalated_at`
is set, `approval.escalated` is audited and they are notified; when it has waited `reminder_after_fraction` of
its lifetime, its approvers are reminded.

**Review time.** The first `GET /v1/approvals/{id}` by an eligible approver inserts a row in
`runtime.approval_views`. A decision's `review_ms` is the time from that row to the decision, and 0 when the
approver decided without reading the record. It is the nearest available sign of habitual approval and is
reported per capability and per approver (06 §8), never used to block a decision.

### 13.6 Notifications

```python
class Notification(BaseModel):
    notification_id: str                  # ntf_<ulid>
    kind: Literal["approval.requested", "approval.reminder", "approval.escalated",
                  "approval.decided", "approval.expired",
                  "change.waiting", "screening.waiting", "review.digest"]
    tenant_id: str
    approval_id: str | None               # set for the approval kinds
    ref: str | None                       # the id the link ends in: approval id, change id, source id; null for a digest
    audience: Literal["approvers", "requester", "confirmers", "reviewers"]
    principals: list[str]                 # who should be told: approver principals, or ['user:<requester>'].
                                          # A machine requester has no inbox: no notification is queued for it,
                                          # and its caller reads the outcome from the request (05 §2.4)
    title: str                            # approval: the capability's title; change: the change's kind;
                                          # screening: the source's title; digest: "Answers to review"
    summary: str | None                   # action_summary, only when notifications.include_summary is true
    count: int | None                     # screening.waiting: documents held in the source; review.digest: open items
    requested_by: str | None              # approval kinds and change.waiting: the requester's username, else their subject id
    status: str | None                    # the record's status
    expires_at: datetime | None
    link: str | None                      # notifications.link_base + a path, as below

class Notifier(Protocol):                 # aep.common.ports
    async def send(self, notification: Notification) -> None: ...
```

The first three approval kinds go to approvers, the last two to the requester. The approval kinds are
unchanged: their link is `link_base + '/approvals/' + approval_id`. Three more kinds tell people that
something waits for them. `notifications.link_base` is the console's public address, so every link opens a
page of the console; nothing is decided from a message.

| Kind | Queued when | `principals` | `link` |
|---|---|---|---|
| `change.waiting` | A change is held for a second person (§21.3), in the same transaction | The principals bound to the permission the change needs, in the tenant (from the bindings in force); never the requester alone. For an operator's `pack_enable`, the principals bound to `platform.access.admin` in that tenant | `link_base + '/changes/' + change_id` |
| `screening.waiting` | Screening holds a document of a source and no undecided `screening.waiting` for that source was queued in the last 24 hours | The principals bound to `platform.knowledge.review` | `link_base + '/review/documents'` |
| `review.digest` | Job `review_digest`, daily 07:00 UTC, for each tenant with `quality.review_enabled` and at least one open item | The principals bound to `platform.quality.review` | `link_base + '/review/answers'` |

A notification never contains the payload, the evidence or the arguments of an approval, the text of a
request or a document, or a change's values: it carries a title, a count and a link. A held
`tenant_purge`, which no tenant permission confirms, queues nothing; operators find it under
`?scope=operator` (§21.3), and the alert on `aep_admin_changes_oldest_pending_seconds` covers it (06 §8). Operators are told of releases that wait for
them through alerts, as for everything else on their plane (§17.3).

Delivery is an outbox: the service that raises a notice inserts a `runtime.notifications` row in the same transaction as
the change that caused it, and the worker job `notification_sender` (every 10 s) hands due rows to the
`Notifier`. A failure is retried after `30 s × 2^(attempts − 1)`, six attempts in all, then the row is
`failed`, `notification.failed` is audited and counted. A tenant with no `webhook_url` gets rows marked
`skipped`.

`WebhookNotifier`, the built-in implementation: `POST` the notification as JSON to the tenant's
`notifications.webhook_url` with `X-AEP-Timestamp: <unix seconds>` and
`X-AEP-Signature: v1=<hex HMAC-SHA256(secret, timestamp + "." + body)>`, a 5-second timeout. Any 2xx is
success. The receiver — a chat or mail bridge the enterprise runs — maps `principals` to people.

The URL is tenant configuration, so three rules keep it from becoming a way to make the platform call
anything. The host must be on the **operator's** list `AEP_NOTIFY_ALLOWED_HOSTS` — checked when the setting is
written and again at every send; only then is the egress client (05 §9) built for that one host, with
redirects off. `secret_ref` must be in the tenant's own secret scope, `secret://tenant.<tenant_id>/<name>`.
And outside `dev`/`test` the URL must be `https`.

### 13.7 Proposed actions

Agents read and propose (04 §6.2). An agent whose manifest lists capabilities under `mayPropose` (08 §6) may
return up to three proposals with its answer; the platform checks each, stores it and shows it. Nothing runs.

```python
class ProposedAction(BaseModel):
    proposal_id: str                      # pa_<ulid>
    capability_id: str
    capability_version: str
    title: str                            # the capability's title
    summary: str                          # rendered from the capability's proposal.summaryTemplate
    arguments: dict[str, JsonValue]
    tainted: bool
    expires_at: datetime                  # created_at + AEP_PROPOSAL_TTL_S
```

`validate_proposal(candidate, agent, ctx, grounding)` (module `aep.approvals.proposals`) drops a candidate —
with a reason that is counted, never shown — unless all of these hold, checked in order:

| # | Check | Drop reason |
|---|---|---|
| 1 | The capability is in the agent's `mayPropose` | `not_listed` |
| 2 | It is active and enabled for the tenant, and the policy pre-check `capability.invoke` allows the **user** (no acting agent) | `not_permitted` |
| 3 | The arguments, with `inputDefaults` applied, validate against its input schema | `invalid_arguments` |
| 4 | No string is a SQL statement, a shell command, code or an address (§9.3 check 13: the same scan) | `forbidden_content` |
| 5 | Every leaf value is grounded (below) | `ungrounded` |
| 6 | It is not a duplicate of an earlier proposal in the same answer (same capability and canonical arguments), and fewer than three have been kept | `duplicate`, `too_many` |

A leaf value is grounded when it is text for one of the capability's free-text inputs (`planning.freeTextInputs`,
at most 500 characters); or sits under a schema node with `enum` or `const`, or is a boolean or `null`; or
equals a schema default; or equals an entity value of the request (§8.1); or equals a scalar leaf of the
output of a successful tool call of this agent run; or occurs in the user's own words (§9.3) — a number as a
number token (05 §5.2), a string of 2 to 64 characters as a whole run of tokens. Strings are compared after
folding (05 §3.1), numbers by value. A model may carry a value from a result to an action; it may not invent
one.

A kept proposal is stored in `runtime.proposed_actions` with the subject, the arguments, their hash and the
taint of the agent run — the run's own taint as 05 §8 defines it: the request's, the conversation's when the
agent was given history, and that of every context call and tool result it read, with their sources — audited as
`proposal.offered`, and returned in `output.proposed_actions` (§5.2). Proposals are
taken only from the agent that answers the request or a part of a compound request — not from an agent used
as a task of a plan.

**Starting one.** `POST /v1/requests` with `invoke: { "proposal_id": … }`:

1. The proposal exists in the caller's tenant with `subject_id == caller`, else `resource.not_found`.
2. One statement sets `status = 'used'` and `used_request_id` where `status = 'offered'` and
   `expires_at > now`; no row changed → `conflict.state`. A proposal starts at most one request.
3. The request continues as an `invoke` of the stored capability with the stored arguments.
   `RequestContext.origin = "proposal"`, `RequestContext.taint` is the stored taint, and both are written to
   the `requests` row (§3.3) so they survive into the durable workflow.

A proposal is spent when the request that names it is accepted, whatever becomes of that request; a user who
cancels at confirmation and changes their mind asks the agent again.

From there it is an ordinary request: routed, authorised as the user, confirmed by the user because of its
origin (§13.4) — always, even for a capability whose `confirmation.mode` is `never` — approved by someone
else when policy says so — which it does for any write in a tainted run
(04 §7.4). The client never sends the arguments, so it cannot change them; and the taint of the run that
produced the proposal follows it into the action.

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
    trusted_source_ids: list[str] = []    # those of source_ids that are trusted for this tenant now (§20.7): a chunk
                                          # screening flagged is served from these, and from no other, unreleased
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
    async def readable_documents(self, tenant_id: str, principals: list[str], document_ids: list[str]) -> set[str]: ...
    async def chunks(self, tenant_id: str, principals: list[str], chunk_ids: list[str]) -> list[RetrievedChunk]: ...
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
- `readable_documents` returns which of the given documents the principals may read, and `chunks` the given
  chunks that still exist and that they may read — both under exactly the predicates of `search`. They are
  what the request record and the review of answers use (§5.11): neither can express an unfiltered read.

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

The trace is kept apart from the result. The answerer hands it to the invoker beside its answer
(`CapabilityResult.evidence`, 05 §8), and the invoker stores it in `runtime.task_outputs.evidence` on the
answer's own row — which carries the request's id, so that a request served directly, with no run behind
it, can be found again — for as long as the output is kept:
`{ "passages": [ { "chunk_id", "document_id", "cited" } ], "removed": [ { "statement", "reason" } ] }`,
`reason` being `no_valid_quote` or `judge`. It is never given to a caller, a model or a later step. It is
what the request record shows as evidence (§5.11). The record asks the provider which of the trace's
documents the reader may read (`readable_documents`) and for the passages of those (`chunks`), at the
moment it is read: a passage of a document the reader may not read is shown as its document id alone, and
a passage of a readable document whose chunk has since changed or gone as `{ "changed": true }`.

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
check does not get an unchecked answer. This judge is measured (06 §6.8): an `Evaluator` whose prompt is
`platform.knowledge.judge@1` is validated by calling this same function — the same messages, the same
profile, purpose `eval` in place of `guard` — so that what is measured is the judge as the answerer runs
it.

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
| `GET /sources` | — | Each source enabled for the tenant: `source_id`, `title` (the source manifest's), `loader`, `status`, `document_count`, `quarantined_count`, `last_indexed_at`, `acl_synced_at`, `stale` |
| `PUT /sources/{source_id}/documents` | One document, below | `200 { "document_id", "status": "indexed" \| "unchanged" \| "quarantined" \| "skipped_no_readers", "chunks", "unmapped_principals" }`; `202 { "status": "accepted" }` for content that needs a parser other than `markdown` |
| `PUT /sources/{source_id}/documents/acl` | `{ "external_id", "acl": [..], "classification"?: str }` | `200 { "changed": bool, "status" }` — no re-embedding |
| `POST /sources/{source_id}/documents/delete` | `{ "external_ids": [..] }` (≤ 500) | `200 { "deleted": int }` |
| `GET /sources/{source_id}/documents/status?external_id=` | — | `200 { "status": "indexed" \| "accepted" \| "quarantined" \| "failed", "reason"?: str }` or `404`. `reason` is a short code: `broad_acl`, `no_text`, `parse_error`, `timeout`, `too_many_pages`, `no_readers`, `hidden_text`, `manual`. |
| `POST /sources/{source_id}/sync` | `{ "started_at": "<ISO-8601>", "allow_mass_delete"?: false }` | `200 { "deleted": int, "acl_synced_at" }`; `409 conflict.state` when the sweep was refused |

**A source owner's decision.** Screening keeps two things out of retrieval: a chunk whose text scored as a
likely instruction (`suspected_injection`), and a whole document in which hidden text was found (status
`quarantined`, reason `hidden_text`). Either may be wrong — a security policy that quotes an attack reads like
one. `POST /v1/admin/knowledge/sources/{source_id}/documents/screening` (§6; permission
`platform.knowledge.review`, policy action `knowledge.review`) records the decision of someone who has read
the document:

- `release` sets `screening_released` on the document's chunks and, for a quarantined document, makes it
  `active`. It applies to the content as stored: when the document changes, its new chunks are screened
  afresh and the release is gone.
- `quarantine` sets the document `quarantined` with reason `manual` — the action for a document somebody
  suspects, without waiting for a pipeline to remove it. On a document that is already quarantined it
  records the decision and keeps the reason the document has (`hidden_text` stays `hidden_text`): the owner
  has agreed with the screening, not replaced its finding. It holds until someone releases it: a new version
  of the document is ingested and stays quarantined, because the usual reason for a manual quarantine is
  content the screening did not catch, and an edit is not a review.

The platform does not model who owns a source. The decision is open to holders of
`platform.knowledge.review` in the tenant, and the organisation gives that permission to the people who
answer for its sources.

Both need a `reason` of at least ten characters, stored with who decided and when, and audited. The CLI
equivalents are `aep knowledge release` and `aep knowledge quarantine` (05 §10.5).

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
class FunctionSpec(BaseModel):            # a function a model may call (the OpenAI `tools[].function` shape)
    name: str
    description: str = ""
    parameters: dict[str, JsonValue] = {}

class ModelToolCall(BaseModel):           # a call the *model* asks for; not §11.4's `ToolCall`, a platform request
    id: str
    name: str
    arguments: dict[str, JsonValue] = {}
    malformed: bool = False               # the provider's text was not one JSON object; `arguments` is then {}

class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ModelToolCall] | None = None
    tool_call_id: str | None = None

class ChatRequest(BaseModel):
    profile: str                          # model profile name, never a provider model id
    messages: list[ChatMessage]
    tools: list[FunctionSpec] = []
    tool_choice: Literal["auto", "required", "none"] | str = "auto"   # any other string names a function
    temperature: float = 0.0
    max_tokens: int | None = None
    response_schema: dict[str, JsonValue] | None = None   # JSON Schema for structured output
    timeout_seconds: float | None = None
    data_classification: Literal["public", "internal", "confidential", "restricted"] = "internal"

class ModelCallContext(BaseModel):
    tenant_id: str                        # `_platform` for a call the platform makes on its own account
    request_id: str | None
    subject_ref: str                      # pseudonymous: sha256(tenant_id + ":" + subject_id)[:16], hex — a tenant
                                          # id holds no colon, so two different pairs never hash the same input
    purpose: Literal["intent", "plan", "agent", "respond", "summarize", "embed", "rerank", "guard", "eval", "query"]
    capability_id: str | None = None
    agent_id: str | None = None
    agent_run_id: str | None = None       # the `model_calls.agent_run_id` column
    prompt_id: str | None = None
    prompt_version: str | None = None
    workflow_id: str | None = None
    task_id: str | None = None

class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: Decimal | None = None       # null when the gateway reported none

class ChatResult(BaseModel):
    content: str | None
    tool_calls: list[ModelToolCall]
    finish_reason: str
    provider_model: str                   # the model that served the call; see "Which model answered" below
    usage: TokenUsage
    latency_ms: int

class ModelGateway(Protocol):
    async def chat(self, request: ChatRequest, ctx: ModelCallContext) -> ChatResult: ...
    async def structured(self, request: ChatRequest, schema: type[T], ctx: ModelCallContext) -> T: ...
    async def embed(self, texts: list[str], profile: str, ctx: ModelCallContext, *,
                    input_type: Literal["query", "document"] = "document",
                    data_classification: Literal["public", "internal", "confidential", "restricted"]
                    ) -> list[list[float]]: ...
    async def rerank(self, query: str, documents: list[str], profile: str, ctx: ModelCallContext, *,
                     data_classification: Literal["public", "internal", "confidential", "restricted"]
                     ) -> list[float]: ...
```

`embed` and `rerank` take `data_classification` as a **required** keyword: the highest classification among the
texts they send. The check of 04 §9.3 applies to them as to a chat call, and a default would let a caller that
forgot it send a confidential document to a profile cleared only for internal data. Each call, whatever it is for,
checks the profile and the tenant first (04 §9.3), then the request's remaining budget, is made once, and is
recorded in `model_calls` whether it succeeded or not; a call refused by either check sends nothing and
writes no row.

**A tool call whose arguments are not an object.** A provider returns a call's arguments as text. When that
text is not one JSON object — not JSON, an array, or JSON holding a NaN or an infinity, which Python's parser
would otherwise admit — `chat` does not fail the reply: it returns the call with `arguments = {}` and
`malformed = True`, so that a caller which can answer the model (the agent loop, 05 §8) does, and the model
can try again. The text itself is dropped. `structured`, which has no such conversation, still raises
`model.output_invalid`.

The data-policy check is: the classification is in the profile's `allowed_classifications`; it is not above
the tenant's `max_classification_external`; and the residency part passes when the tenant's `data_residency` is
`any` (no requirement, as everywhere in the design, 04 §5.1), or the profile's `allowed_residencies` holds `any`,
or it holds the tenant's region. A call on the platform's own account (`_platform`) has no tenant and so no
ceiling or residency; the profile alone decides. An unknown or disabled profile is `model.policy_violation`
as well. Profiles are cached for 60 seconds.

**Which model answered.** `provider_model` on a call is **the gateway's own account of the deployment it used**,
not the provider's echo. LiteLLM 1.112.2 puts the *model group* — the profile's name — in the `model` of a chat or
embeddings body and omits it from a rerank body; the gateway client reads the header `x-litellm-model-name`
(`openai/mock-fast`), the deployment LiteLLM is configured with, and drops the provider prefix (`mock-fast`).
That notices a changed route or a fallback inside the gateway. It does not notice a provider that serves a
different model under the same identifier: that is not visible to the platform, which is why a profile is pinned
to an identifier the provider does not move — a dated or versioned model id, never a floating alias — and why the
live gateway configuration names the same identifier (07 §3.3). A rerank carries no model header either: its
`model_calls.provider_model` is null, which the served-model check reads as "not reported", never as a mismatch.

`LiteLLMGateway.configured_models() -> dict[str, str]` asks the proxy what each group is configured with
(`GET /v1/model/info`, the gateway key) and returns group → model, provider prefix dropped. A group listed more
than once (load balancing or failover inside a profile) maps to its distinct models, sorted and joined with
`,`, so the answer does not depend on the order the proxy lists them in and never hides a second model. An
unreachable, refused or malformed answer is `model.unavailable`. It is not a model call: no budget, no row. The
daily lifecycle check uses it to find a pinned profile whose group is configured with another model, which
covers the reranker and profiles with no traffic (`aep_model_gateway_config_mismatch`, §17.3).

`structured` sets `response_schema` from the Pydantic model — unless the request already carries one, a
narrower rendering of the same model, which is then sent as it is — validates the reply against the model,
and on a validation failure makes exactly **one** repair call that includes the validation errors. A second
failure raises `model.output_invalid`. Model output is never passed to execution code without passing this
validation (spec rule 4). A caller that must bound its own model calls reads the reply of `chat` and validates
it itself: the planner does (05 §5.1), whose plan validator is the validation, and whose three attempts
include a reply that does not parse.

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
`vision-document-understanding`, and `judge-default` — the profile judging models run on (06 §6.8), kept
apart so that changing the model that answers does not silently change the model that judges.

A profile records what it is pinned to: `provider_model`, the provider's identifier for the exact model the
gateway is configured to use, and `retires_on`, the date the provider has published for its retirement
(null when none is known). `aep models pin --profile <name> --provider-model <id> [--retires-on <date>]
--actor <name>` sets them and bumps the profile's `version`; it is an operator's command, run with the
deployment's credentials like the other `aep` administration commands, records who ran it in the audit
event `model.profile_pinned`, and is part of every model change (07 §6.3). The daily job
`model_lifecycle_check` sets `aep_model_profile_retires_in_days` and counts, from the previous day's
`model_calls`, the calls whose `provider_model` was not the one pinned or a listed fallback's
(`aep_model_served_mismatch_total`): the evaluation that approved a profile describes the pinned model and
no other. The development seed pins every profile the mock gateway serves to the model its configuration routes
it to — `judge-default` to `mock-judge`, `fast-classifier` to its mock model — so that a judge can be
validated on a fresh stack; a profile the
mock configuration does not serve stays unpinned. In any other environment pinning is the operator's act.

Profiles are readable through the interface: `GET /v1/admin/models/profiles` (§6; operator, `platform.registry.read`) returns each profile's version, pinned model, retirement date, the days left, and the number of calls the daily job counted as served by another model. Pinning stays a command.

With `content_capture: reference` in force for the tenant, the gateway client writes the messages and
reply of each `chat` and `structured` call made for a request — not of `embed` or `rerank`, whose inputs
are documents and belong to no request — after `redact()`, as one object under the tenant's prefix in the
object store, records its
key on the `model_calls` row (`content_ref`) and on the span (`aep.content.ref`), and sets
`content_expires_at`. A failure to write is logged and counted and never fails the call.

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
| `policy.evaluated` | A decision with `allow = false` **or** carrying an approval or confirmation obligation (allows are in `policy_decisions`, not audit). A denial that repeats one of the last 60 seconds — same subject, action, resource and reasons — is not written again: when the window closes one event carries `details.repeats` and the first decision's id (§12.5) | denied, success |
| `plan.validated` | A plan passes or fails validation | success, failure |
| `workflow.started` · `workflow.completed` · `workflow.cancelled` | Workflow lifecycle | success, failure |
| `tool.executed` | Any tool execution finishes, including denials | success, failure, denied |
| `approval.requested` · `approval.decided` · `approval.expired` | Approval lifecycle | success, denied |
| `confirmation.requested` · `confirmation.decided` | The requester is asked to confirm a resolved action; confirms, cancels, or lets it lapse (`details.via`: `api`, `reply`, `expired`, `superseded`) | success, denied |
| `approval.escalated` | Escalation principals were added to a pending approval | success |
| `tool.outcome_unknown` · `tool.outcome_resolved` | A side-effecting execution ended with an unknown outcome; it was settled (`details.resolution`, and the resolver for a manual one) | failure, success |
| `proposal.offered` · `proposal.used` | An agent's proposed action was stored (capability, argument hash, taint — never the arguments); its user started it | success |
| `notification.failed` | A notification could not be delivered after every attempt (kind, and the approval id or `ref`, only) | failure |
| `knowledge.searched` | A retrieval runs (source ids, chunk ids and counts only, never content) | success |
| `knowledge.answered` | A retrieval capability returns: `outcome`, why it stopped if it did, counts of statements written, kept and removed, the gate used — never the question or the text | success |
| `knowledge.ingested` | An ingestion job finishes for a source (document and chunk counts) | success, failure |
| `knowledge.acl_changed` | The ingestion API changed a document's readers or classification (source, document id, number of principals before and after — not the principals) | success |
| `knowledge.synced` | A `sync` call closed a pass of a source (documents seen, deleted, quarantined, skipped; or the refusal) | success, failure |
| `knowledge.calibrated` | `aep knowledge calibrate --apply` stored thresholds (capability, profile versions, thresholds, case counts) | success |
| `conversation.deleted` · `preferences.changed` | User-initiated data changes | success |
| `request.feedback` | A user rates a request (rating and reason only) | success |
| `understanding.review_read` · `understanding.review_labelled` | A reviewer lists the review queue or labels an item (item ids and the label, never text) | success, denied |
| `quality.review_read` · `quality.review_labelled` | A reviewer opens an answer-review item, or gives a verdict (item id, request id, verdict, failure mode — never text) | success, denied |
| `evaluation.baseline_approved` | A run was approved as the baseline for its suites (run, pack, suites, actor, reason, the numbers of cases removed and of cases that turned to fail against the baseline it replaces; tenant `_platform`). The actor is the signed-in subject (`sub:<subject id>`) when the endpoint of §6 was used, and `cli:<name>` when the command was | success, denied |
| `evaluation.started` · `guards.containment_started` | A candidate evaluation or a containment check of a release was started through the endpoints of §6 (release, pack, mode, suites; the caller as actor; tenant `_platform`) | success, denied |
| `quality.exported` | Reviewed items were written out for a pack's suites (actor, reason, the reviewer they were exported for, pack, number of items — never text). The actor is the signed-in reviewer when the reviewer's own endpoint of §6 was used, and the reviewer is then the actor | success |
| `request.record_read` | A request record was read (request id, whether captured content was included) | success, denied |
| `requests.searched` | A search for requests (§5.11) named `subject_id`: the filters and the number returned — never text | success, denied |
| `audit.exported` | The audit trail was exported (§6): the range and the number of events | success |
| `evaluator.validated` | A judge was validated or failed validation (evaluator, version, prompt version, provider model, rates, case counts; tenant `_platform`) | success, failure |
| `model.profile_pinned` | A profile's pinned provider model or retirement date changed (tenant `_platform`) | success |
| `registry.release_submitted` · `registry.transition` | Control-plane lifecycle (tenant `_platform`) | success, denied |
| `tenant.pack_changed` · `tenant.role_bindings_changed` · `tenant.settings_changed` · `tenant.capability_switched` | Tenant administration, once applied: the bindings added, removed, suppressed and restored; the setting keys with old and new values (a secret reference by name only); the capability and the reason | success |
| `admin.change_requested` · `admin.change_decided` | A change that needs a second person was asked for; it was confirmed, rejected, cancelled or expired (the change id, kind, payload hash, requester and decider) | success, denied |
| `subject.locked` · `subject.unlocked` | A lock was set or lifted (subject, source, who, the reason; whether running work was cancelled) | success, denied |
| `service_client.changed` | A machine caller was registered, changed or disabled (tenant `_platform` and the tenant) | success |
| `tenant.provisioned` · `tenant.status_changed` · `tenant.exported` · `tenant.purged` | A tenant's life (tenant `_platform`): the checklist result; the transition and reason; the export's hash; the purge report | success, failure |
| `access.report_read` · `access.explained` · `access.review_attested` | The access report was read; one subject's access to one capability was explained; a reviewer recorded a review (period, the report's hash) | success, denied |
| `access.binding_became_sensitive` | A release made the permission of an existing binding sensitive (the binding, the release, whether its principal is broad). The binding stays active (§21.2) | success |
| `operator.access` | An operator opened cross-tenant access to this tenant's data (actor, ticket, reason, hours) — written in the tenant's own trail (04 §5.3) | success |
| `isolation.check_failed` | A check of §21.7 failed (tenant `_platform`: the check and the object it named) | failure |
| `killswitch.activated` | Emergency suspension | success |
| `auth.denied` | Token rejected, client not allowed, tenant unresolved or not active, subject locked (`details.reason` is a code, never the token or a claim's value). Under `_platform`, except a locked subject or a disabled service client of an active tenant, which is written to that tenant's own trail: a tenant that is not active gets no new rows. Before the token is verified the only actor is the platform and `subject_id` is empty. Written **after the response** and **folded**, so a refusal costs no database write in the request and a flood of bad tokens cannot amplify into the trail: denials are keyed by (trail, reason, subject id — none before the token is verified); the first of a key is written at once with `details.count = 1`, the repeats within the next 60 seconds become one event whose `details.count` is their number, written when the window closes or at shutdown; at most about 1,000 keys with a subject are open at once, and beyond that a denial folds into its trail's and reason's key. Every denial is still counted (`aep_auth_denied_total`) and logged with its request id. `503 auth.unavailable` is not a denial and is not audited | denied |
| `guard.flagged` | A guard at any stage records a finding (guard, label, action, stage, mode and source; never the content) | success, denied |
| `guard.findings_read` · `guard.verdict_recorded` | A reviewer lists findings or records a verdict on one (§20.6) | success, denied |
| `knowledge.screening_decided` | A source owner releases or quarantines a document (document id, decision and reason) | success, denied |
| `taint.contained` | A capability with `risk.boundedOutput` returned after reading untrusted content (capability id and the sources it kept from spreading) | success |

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

`aep.content.ref` — the opaque key of a model call's captured exchange — is set on a `chat` span when the
tenant's `content_capture` is `reference`; it names an object only the request record can read (§5.11).

An evaluation result — a deterministic check on a sampled request, a judge's result, a reviewer's verdict —
is recorded as a `gen_ai.evaluation.result` event with `gen_ai.evaluation.name` (the check, the evaluator
id, or `review`), `gen_ai.evaluation.score.label` (`pass`, `fail`, `unknown`) and
`gen_ai.evaluation.score.value` (1.0, 0.0; absent for `unknown`), on a span `aep.evaluate` linked to the
request's trace. No explanation text is attached.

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
| `aep_policy_checks_total` | counter | `action`, `allow` |
| `aep_policy_duration_seconds` | histogram | — |
| `aep_approvals_total` | counter | `capability`, `decision` (`approved`,`rejected`,`expired`) |
| `aep_approval_wait_seconds` | histogram | `capability` — from `pending` to decided |
| `aep_approval_review_seconds` | histogram | `capability` — from an approver's first read of the record to their decision; 0 when they decided without reading it (buckets from 1 s) |
| `aep_approval_escalations_total` | counter | `capability` |
| `aep_confirmations_total` | counter | `capability`, `outcome` (`confirmed`,`cancelled`,`expired`,`superseded`), `via` (`api`,`reply`,`none`) |
| `aep_notifications_total` | counter | `kind`, `outcome` (`sent`,`failed`,`skipped`) |
| `aep_tool_unknown_outcomes_total` | counter | `tool`, `resolution` (`replayed`,`reconciled_done`,`reconciled_absent`,`manual_done`,`manual_not_done`,`open`) |
| `aep_tool_unknown_outcomes_open` | gauge | — rows still `unknown`, set by the worker every minute |
| `aep_proposals_total` | counter | `agent`, `outcome` (`offered`,`dropped`,`used`,`expired`), `reason` (drop reason, else `none`) |
| `aep_guard_findings_total` | counter | `stage`, `guard`, `label`, `action`, `mode`, `source_kind` (`user`,`knowledge`,`tool`,`model`,`template`) |
| `aep_guard_sanitized_total` | counter | `stage`, `class` (`zero_width`,`bidi`,`tag`,`variation`,`control`,`comment`) |
| `aep_guard_detector_seconds` | histogram | `detector`, `stage` |
| `aep_guard_detector_errors_total` | counter | `detector`, `reason` (`timeout`,`error`,`invalid`) |
| `aep_guard_selfcheck_ok` | gauge | `guard` — 1 when the last self-check found what it planted (06 §8.2) |
| `aep_taint_runs_total` | counter | `source_kind` (`knowledge`,`tool`,`conversation`,`proposal`,`none`) — one per request |
| `aep_taint_contained_total` | counter | `capability` |
| `aep_knowledge_quarantined` | gauge | `source`, `reason` — documents and chunks waiting for a decision |
| `aep_retrieval_results` | histogram | `source` |
| `aep_knowledge_answers_total` | counter | `capability`, `outcome` (`answered`,`partial`,`insufficient`), `stopped_by` (`none`,`no_candidates`,`no_relevant`,`model`,`verification`) |
| `aep_knowledge_gate_total` | counter | `capability`, `gate` (`relevance`,`similarity`,`off`), `result` (`pass`,`stop`) |
| `aep_knowledge_statements_total` | counter | `capability`, `result` (`kept`,`no_valid_quote`,`judge`) |
| `aep_knowledge_query_plans_total` | counter | `capability`, `outcome` (`skipped`,`planned`,`failed`) |
| `aep_knowledge_stage_seconds` | histogram | `stage` (`plan`,`search`,`rerank`,`generate`,`judge`) |
| `aep_knowledge_documents` | gauge | `source`, `status` (`active`,`quarantined`,`expired`) — set by ingestion and the daily sweep |
| `aep_knowledge_sync_age_seconds` | gauge | `source` — time since `acl_synced_at`, for `push` sources |
| `aep_registry_revision` | gauge | — |
| `aep_registry_releases_waiting` | gauge | `status` (`security_review`,`approved`) — releases waiting for an operator, set by the hourly job `registry_waiting_check` |
| `aep_registry_release_oldest_waiting_seconds` | gauge | `status` (`security_review`,`approved`) — the age of the oldest release in that status, set by the same job |
| `aep_auth_denied_total` | counter | `reason` (`invalid_token`,`client_not_allowed`,`tenant_unresolved`,`tenant_suspended`,`subject_locked`,`step_up_required`) |
| `aep_auth_unavailable_total` | counter | `dependency` (`keys`,`clients`,`tenant`,`locks`): a request answered `503 auth.unavailable` because authentication could not reach what it needs (§4.2) |
| `aep_auth_denied_audit_dropped_total`, `aep_auth_denied_audit_failed_total` | counter | — : a folded `auth.denied` event that was not written to the audit trail, because the writer's queue was full or the write failed (§16.2). The denial itself was still refused, counted and logged |
| `aep_policy_denied_repeats_total` | counter | `action` — denials folded into an earlier one (§12.5) |
| `aep_policy_denied_audit_dropped_total`, `aep_policy_denied_audit_failed_total` | counter | — : the event that closes a window of folded denials was not written, because the writer's queue was full or the write failed. Each denial was still refused, counted and logged, and the first of the window is in the trail |
| `aep_auth_jwks_refetch_total`, `aep_auth_jwks_fetch_failed_total`, `aep_auth_lock_refresh_failed_total`, `aep_subject_seen_failed_total` | counter | — : the identity provider's key set was fetched again for an unknown key id; a fetch of it failed; a refresh of a tenant's lock set failed (the previous set is kept, for a bounded time — 04 §3.7); the record of a subject's last sighting could not be written (the request is unaffected) |
| `aep_isolation_check_ok` | gauge | `check` — 1 when the last run of that check of §21.7 passed |
| `aep_isolation_tables_not_exercised` | gauge | — tables the last row check could not try because no other tenant had a row in them (§21.7) |
| `aep_ratelimit_failopen_total` | counter | — requests let through because the rate limiter's store could not be reached |
| `aep_quality_review_items_total` | counter | `capability`, `stratum` (`random`,`flagged`) |
| `aep_quality_verdicts_total` | counter | `capability`, `stratum`, `verdict` (`pass`,`fail`,`unsure`) |
| `aep_quality_failures_total` | counter | `capability`, `failure_mode` — a closed set: the pack's list and `other` |
| `aep_quality_figure` | gauge | `tenant`, `capability`, `bound` (`value`,`low`,`high`) — the quality figure of the four most recent closed weeks and its interval (06 §8.4), set daily; absent while one of those weeks is incomplete or review is off |
| `aep_quality_objective_state` | gauge | `tenant`, `capability` — 0 met, 1 at risk, 2 missed (06 §8.4), set daily; absent with no objective, an incomplete four weeks, or review off |
| `aep_quality_reviews_open` | gauge | `tenant`, `capability` |
| `aep_quality_review_oldest_open_seconds` | gauge | `tenant`, `capability` |
| `aep_quality_review_seconds` | histogram | `capability` — from a reviewer's first read of an item to their verdict |
| `aep_evaluator_results_total` | counter | `evaluator`, `result` (`pass`,`fail`,`unknown`) |
| `aep_evaluator_validated` | gauge | `evaluator` — 1 while the latest validation for the prompt version and provider model in use passed, 0 otherwise; set for every evaluator of an enabled pack, never absent |
| `aep_evaluator_agreement_ok` | gauge | `tenant`, `evaluator` — 0 when the judge's agreement with that tenant's reviewers over eight weeks lies below its minimums (06 §6.8) |
| `aep_evaluator_skipped_total` | counter | `reason` (`budget`,`content_expired`) |
| `aep_implicit_signals_total` | counter | `tenant`, `capability`, `signal` (`clarification_unanswered`,`reasked`,`write_declined`,`write_rejected`,`write_modified`) |
| `aep_model_profile_retires_in_days` | gauge | `profile` — absent when no date is known |
| `aep_model_served_mismatch_total` | counter | `profile` |
| `aep_model_gateway_config_mismatch` | gauge | `profile` — 1 for a pinned profile whose model group the gateway is configured with a model other than the pin, or has no group for; else 0 (set by the daily `model_lifecycle_check` from `configured_models()`, WP-7.4) |
| `aep_model_call_record_failed_total` | counter | `profile` — a `model_calls` row that could not be written; the call itself was unaffected (WP-2.2) |
| `aep_registry_reload_failed_total`, `aep_registry_tenant_sync_failed_total` | counter | — : the registry snapshot could not be reloaded (the last one keeps serving); one tenant's pack sync failed during an activation (the others were done) |
| `aep_content_capture_errors_total` | counter | — a captured exchange that could not be written |
| `aep_audit_chain_ok` | gauge | `tenant` — 1 when the last verification of the tenant's audit chain found no break, else 0 |
| `aep_audit_platform_copy_failed_total` | counter | — a tenant's event that is also written under `_platform` (a lock that leaves no administrator, a held operator change) whose `_platform` copy could not be written; the tenant's own event is unaffected |
| `aep_tenant_budget_used_ratio` | gauge | `tenant` — today's spend over `budget.daily_cost_usd` |
| `aep_cost_reconciliation_drift_ratio` | gauge | `tenant` — the gateway's spend against the platform's own records for the last closed day |
| `aep_mcp_descriptor_mismatch_total` | counter | `server`, `tool` — a pinned tool's description no longer matches what was reviewed |
| `aep_isolation_check_last_run_timestamp_seconds` | gauge | — when the scheduled check last ran to its end, whatever it found. A check that has stopped running looks healthy on the gauge above; this one shows it |
| `aep_cache_tenant_mismatch_total` | counter | `namespace` — a cached value whose stored tenant was not its key's |
| `aep_admin_changes_total` | counter | `kind` (`role_bindings`,`settings`,`pack_enable`,`tenant_purge`), `outcome` (`applied`,`held`,`confirmed`,`rejected`,`cancelled`,`expired`,`refused`) |
| `aep_admin_changes_pending` | gauge | — held changes waiting for a second person, all tenants |
| `aep_admin_changes_oldest_pending_seconds` | gauge | — the age of the oldest held change still waiting, 0 when there is none |
| `aep_subject_locks_total` | counter | `source` (`admin`,`operator`,`identity_provider`), `action` (`locked`,`unlocked`), `last_admin` (`true` when the lock left the tenant with no administrator on record, else `false`) |
| `aep_tenants` | gauge | `status` |
| `aep_workflows_refused_total` | counter | `reason` (`tenant_limit`) |

**The console's own, served by `aep-console`.** The console's server has its own `/metrics`; these five are
not emitted by `aep-api`.

| Metric | Type | Labels |
|---|---|---|
| `aep_console_sessions_active` | gauge | — |
| `aep_console_logins_total` | counter | `outcome` (`ok`,`state_mismatch`,`token_error`,`id_token_invalid`) |
| `aep_console_step_ups_total` | counter | `outcome` (`ok`,`subject_changed`,`too_old`,`error`) |
| `aep_console_csp_violations_total` | counter | `directive`, `session` (`yes`, `no`) |
| `aep_console_proxy_seconds` | histogram | `method`, `status_class` |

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
  "groups": ["collections_analyst"],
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
| `sub`, `tenant_id`, `roles`, attribute claims | From the `Principal` (synchronous path) or the `PrincipalSnapshot` as narrowed before the task (durable path, 04 §3.5). They are what this tenant granted (§3.1) — a first-party service that reads roles from a transaction token never sees another tenant's |
| `groups` | What the downstream system's own access rules key on. When the tool's manifest declares `connector.auth.groups` (08 §5), each entry names a group and the pack permission that stands behind it, in order, and the claim holds the group of the first entry whose permission the caller holds — directly or through a wildcard binding, by the same test as everywhere (§12.2) — (`match: first`, the default — levels of one ladder) or of every such entry (`match: all`); a caller who holds none gets an empty list. Who reaches which level downstream is thereby decided by the tenant's role bindings — second person, access report and all (§21.2) — and not by what a role happens to be called in that tenant's directory. Without the declaration the claim is a copy of `roles` |
| `act` | The acting agent and tool, from the actor chain |
| `txn` | The platform request id, for correlation in the downstream service's logs |

Minted only inside the tool gateway, after policy has allowed the call (pipeline step 9). Verified by the
downstream service against `GET /v1/.well-known/jwks.json`. A transaction token is never returned to a user,
a model, or a third-party service.

A verifier checks, all of them: the signature against the published keys; `typ` is `txntoken+jwt`; `iss`;
that `aud` is itself; `exp`; **and that `tenant_id` is a tenant it serves**. There is no token without a
principal: a `transaction_token` tool invoked on a context that has none fails with `policy.denied`, and no
other credential is used in its place. The token is a bearer token; what stands in for binding it to its
sender is in 04 §3.4.

---

## 19. Configuration

`aep.common.settings.Settings` (pydantic-settings, prefix `AEP_`). Every variable but `AEP_ENV` has a default
that works with the local compose stack. Secrets have no default outside `dev`/`test`.

| Variable | Default (local) | Purpose |
|---|---|---|
| `AEP_ENV` | *(none — required)* | `dev` \| `test` \| `staging` \| `prod`. Several dev-only switches are refused outside `dev`/`test`. No default, for the reason `AEP_OPERATOR_TENANT` has none: a deployment that forgets it must not quietly become `dev`, where the seed and the development defaults are allowed |
| `AEP_HTTP_PORT` | `8100` | API listener |
| `AEP_METRICS_PORT` | `9464` | Internal Prometheus listener |
| `AEP_LOG_LEVEL` | `INFO` | |
| `AEP_CORS_ORIGINS` | `http://localhost:3000,http://localhost:5173` | |
| `AEP_DB_RUNTIME_URL` | `postgresql+asyncpg://aep_app:aep_app@localhost:5440/aep` | Runtime pool |
| `AEP_DB_CONTROL_URL` | `postgresql+asyncpg://aep_control:aep_control@localhost:5440/aep` | Control-plane pool |
| `AEP_DB_OPS_URL` | `postgresql+asyncpg://aep_ops:aep_ops@localhost:5440/aep` | Worker maintenance pool |
| `AEP_DB_MIGRATIONS_URL` | `postgresql+psycopg://aep_migrator:aep_migrator@localhost:5440/aep` | Alembic only |
| `AEP_VALKEY_URL` | `redis://localhost:6379/0` | Rate limits, short-lived caches |
| `AEP_AUTH_ISSUER` | `http://localhost:8180/realms/aep` | Expected `iss` |
| `AEP_AUTH_JWKS_URL` | `http://localhost:8180/realms/aep/protocol/openid-connect/certs` | In compose: `http://keycloak:8080/…` |
| `AEP_AUTH_AUDIENCE` | `aep-api` | Expected `aud` |
| `AEP_AUTH_ALGORITHMS` | `RS256` | |
| `AEP_AUTH_TENANT_CLAIM` | `organization` | |
| `AEP_AUTH_ROLES_SOURCE` | `organization` | `organization`: a person's roles and groups are read from the tenant's entry of the organization claim (§3.1). `claim`: from `AEP_AUTH_ROLES_CLAIM` and `AEP_AUTH_ATTRIBUTE_CLAIMS` — only for an identity provider whose tokens are already scoped to one tenant |
| `AEP_AUTH_GROUP_ATTRIBUTES` | `team=/teams,department=/departments,region=/regions` | Attribute name = group prefix. The attribute is the last segment of the one group the caller is in directly under the prefix |
| `AEP_AUTH_ROLES_CLAIM` | `roles` | The roles of a service account; a person's roles only with `AEP_AUTH_ROLES_SOURCE=claim` |
| `AEP_AUTH_ATTRIBUTE_CLAIMS` | `team,department,region` | Only with `AEP_AUTH_ROLES_SOURCE=claim`: claims copied into `Principal.attributes` |
| `AEP_AUTH_ALLOWED_CLIENTS` | `aep-portal,aep-console,aep-dev-cli,aepctl` | The `azp` values a person's token may carry. `aep-dev-cli` is refused outside `dev`/`test`; `aepctl` (the client command line, 04 §2.1, ADR-028) is allowed everywhere, for a person who holds `platform.cli.use` (§6, "The command line") |
| `AEP_STREAM_MAX_PER_SUBJECT` | `5` | Progress streams (§5.4) one subject may hold open at once in one API process; 1–50 |
| `AEP_STREAM_MAX_SECONDS` | `900` | The longest a progress stream lives before the server ends it for the client to resume; 30–3600 |
| `AEP_AUTH_DPOP_EXEMPT_CLIENTS` | `aep-console` | The clients whose tokens are accepted without proof of possession when `AEP_AUTH_DPOP=require`. Confidential clients only — one with no server holds its tokens in a browser and is not exempt; the platform refuses to start if a client with no server is listed. The console is exempt because its tokens never reach a browser |
| `AEP_OPERATOR_TENANT` | *(none; `acme` when unset in `dev`/`test`)* | The tenant whose subjects may hold operator permissions (§21.1). It has no default outside `dev`/`test`: a deployment that forgets it does not start, rather than quietly making some tenant the operator |
| `AEP_ADMIN_MAX_AUTH_AGE_S` | `900` | How recent a person's sign-in must be for the calls listed in §6 (300–86400) |
| `AEP_ADMIN_TWO_PERSON` | `true` | Whether sensitive grants and security-setting changes wait for a second person (§21.3). `false` is refused outside `dev`/`test` |
| `AEP_ADMIN_CHANGE_TTL_S` | `259200` | How long a held change waits before it expires |
| `AEP_SUBJECT_LOCK_CACHE_S` | `30` | How long a process serving requests may go on trusting that a subject is not locked and a service client not disabled (5–300). Durable steps do not use the cache: they read the lock itself (§21.4) |
| `AEP_SUBJECT_SEEN_INTERVAL_S` | `600` | The subject record is rewritten at most this often per subject, and at once when its roles change |
| `AEP_POLICY_INPUT_RETENTION_DAYS` | `30` | How long a decision keeps its input (§21.8); 0 keeps none and disables replay |
| `AEP_CELL_ID` | `local` | The name of this deployment (04 §5.1) |
| `AEP_CELL_REGION` | `any` | Its region. A tenant whose `data_residency` is neither `any` nor this value cannot be created or served here. `any` is refused outside `dev`/`test` |
| `AEP_TENANT_PURGE_GRACE_DAYS` | `30` | Days between offboarding and the earliest purge (§21.6), fixed for a tenant when its offboarding starts. A value below 7 is refused outside `dev`/`test` |
| `AEP_DB_STATEMENT_TIMEOUT_MS` | `10000` | `statement_timeout` on the runtime pool's connections |
| `AEP_DB_PURGE_URL` | `postgresql+asyncpg://aep_purge:aep_purge@localhost:5440/aep` in `dev`/`test`; none elsewhere | The purge role's connection (03 §1.2). Read by `aep tenants purge` and by nothing else; outside `dev`/`test` it is given to the one-off job that runs an authorised purge and is absent from the API's and the worker's environment |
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
| `AEP_SYNC_TIMEOUT_S` | `25` | How long `POST /v1/requests` waits for an inline run before answering `202` (§5.1); 5–120. Keep it below the timeout of the proxy or gateway in front of the API. It does not limit the run: the request budget does |
| `AEP_INLINE_DETACHED_MAX_PER_SUBJECT` | `3` | Runs in the API process one subject may have still going after `AEP_SYNC_TIMEOUT_S` (§5.1); 1–20 |
| `AEP_CONFIRMATION_TTL_S` | `900` | How long a requester has to confirm a resolved action (60–3600); after it the action is cancelled (§13.4) |
| `AEP_RECONCILE_DELAYS_S` | `5,30,120` | Waits before each attempt to look up a write whose outcome is unknown (§11.7); exactly three values |
| `AEP_PROPOSAL_TTL_S` | `86400` | How long an agent's proposed action can be started (§13.7) |
| `AEP_NOTIFY_ALLOWED_HOSTS` | *(empty)* | Hosts a tenant's notification endpoint may name (§13.6). Empty outside `dev`/`test` means no tenant can configure one. In `dev`/`test` an empty list allows any host |
| `AEP_COMPOUND_MAX_PARTS` | `3` | Parts of one message that are routed (2–5); later parts are listed, not started (§8.7) |
| `AEP_REVIEW_COLLECT_LAG_SECONDS` | `300` | The review collectors — for questions (06 §6.5) and for answers (§5.11) — ignore requests newer than this, so neither reads one still in progress |
| `AEP_AGENT_CONTEXT_MAX_CHARS` | `12000` | Ceiling on the serialised result of one agent `context` call (05 §8) |
| `AEP_SEMANTIC_META_TTL_SECONDS` | `60` | Per-caller cache of a semantic model's visible members (§11.6) |
| `AEP_SEMANTIC_VALUES_TTL_SECONDS` | `600` | Per-caller cache of enumerated values and value lookups (§11.6) |
| `AEP_PACKS_DIR` | `../domain_packs` | Where pack directories are found |
| `AEP_PACKS_AUTOLOAD` | `sample_pack` when `AEP_ENV=dev`, else empty (like `AEP_OPERATOR_TENANT`: a deployment that never mentions it autoloads nothing) | Comma list of pack directories under `AEP_PACKS_DIR`, installed and walked to `active` by `aep dev seed` (`dev` and `test` only). A name whose directory does not exist stops the seed with one line, before anything is written. Refused when `AEP_ENV=prod`. |
| `AEP_REGISTRY_AUTO_APPROVE` | `true` in `dev`/`test`, else `false` | Fast-forwards autoloaded packs to `active`. Refused when `AEP_ENV=prod`. |
| `AEP_TXN_ISSUER` | `aep-tts` | |
| `AEP_TXN_SIGNING_KEY_FILE` | `./.dev/txn_signing_key.pem` | RSA 2048 private key; generated by `make aep-dev-keys` |
| `AEP_TXN_KEY_ID` | `dev-1` | |
| `AEP_TXN_TTL_S` | `120` | Maximum 300 |
| `AEP_TXN_RETIRING_KEYS` | *(empty)* | `kid=path` pairs of public keys that stay in the published key set during rotation |
| `AEP_FIRST_PARTY_HOSTS` | `api,cube` (the local stack's compose file passes both host settings into `aep-api` and `aep-worker`; a use case's names are added in `.env`, 07 §2.6) | Hosts that may receive a transaction token; a tool using `transaction_token` must list only these. Exact names or `*.suffix` patterns with at least two labels after the star, like `AEP_INTERNAL_HOSTS` |
| `AEP_INTERNAL_HOSTS` | `localhost` | Hosts inside the enterprise, as exact names or `*.suffix`, in addition to `AEP_FIRST_PARTY_HOSTS`. A tool that can reach any other host is *external* (§20.8), and no other host is reached at a private or loopback address (05 §9). The operator's statement of where the boundary is |
| `AEP_RELEASE_CHECK_STARTS_PER_DAY` | `10` | Starts of a candidate evaluation, and of a containment check, per release and kind per day (§6); one more is `429 rate_limit.exceeded`; 1–1000 |
| `AEP_GUARD_DETECTOR_URL` | *(empty)* | Base URL of an external detector (§20.3). Empty: built-in heuristics only. Its host must be internal |
| `AEP_GUARD_DETECTOR_TIMEOUT_MS` | `300` | Per call on the request path; ingestion allows 5 000 |
| `AEP_GUARD_FINDING_RETENTION_DAYS` | `90` | `runtime.guard_findings` rows older than this are deleted |
| `AEP_PACK_TRUSTED_SIGNERS` | *(empty)* | Signer identities accepted on pack bundles (08 §10). Required outside `dev`/`test`. |
| `AEP_MODEL_KEY_SECRET` | `dev-only-model-key-secret` | Secret from which each tenant's model-gateway key is derived (WP-7.3). Dev default refused elsewhere. |
| `AEP_SECRETS_BACKEND` | `env` | `env` \| `file` \| `openbao` |
| `AEP_OBJECT_STORE_URL` | `file://./.dev/objects` | Payloads over 1 MiB |
| `AEP_EGRESS_PROXY_URL` | *(empty)* | When set, all tool HTTP goes through it |
| `AEP_CONTENT_CAPTURE` | `metadata_only` | Platform ceiling; a tenant may not exceed it. `metadata_only` \| `reference` \| `full`. `reference` keeps each model call's exchange in the platform's object store, by reference (§15), and is allowed everywhere; `full` puts content on spans |
| `AEP_OTEL_ENABLED` | `true` | |
| `AEP_TRACE_UI_URL_TEMPLATE` | `http://localhost:3001/explore?left={"datasource":"tempo","queries":[{"query":"{trace_id}"}]}` | Link returned by `GET /v1/traces/{trace_id}` |
| `AEP_GIT_SHA` | *(empty)* | Build identifier stamped on evaluation runs and telemetry; set by CI |
| `AEP_EVAL_WAREHOUSE_URL` | *(empty)* | Read-only warehouse connection used **only** by `semantic_query` evaluation suites to run human-written reference SQL |
| `AEP_EVAL_GATE_MODE` | `mock` in `dev`/`test`, else `live` | Which evaluation mode must have passed before a pack release is activated (08 §9) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://localhost:4318` | Standard OpenTelemetry variable |
| `OTEL_SERVICE_NAME` | `aep-api` / `aep-worker` | |

A process that is not told its environment refuses to start, in one line — `AEP_ENV must be set: dev, test,
staging or prod` — from the application, from every command that loads the settings and from `aep dev seed`
(`aep.common.settings.load_settings`); `aep version` needs nothing. No image or chart sets a default.

Start-up validation (`Settings.validate_for_env()`), each a unit test: unless `AEP_ENV=test` the service
refuses to start with `AEP_POLICY_ENGINE=static` or `AEP_MODEL_GATEWAY=fake` — they are for tests only, `dev`
included. Outside `dev`/`test` it also refuses to start if any of these hold —
`AEP_REGISTRY_AUTO_APPROVE=true`; `AEP_PACKS_AUTOLOAD` non-empty; a database URL containing a default dev
password (the password of any role that `deploy/postgres/init-aep.sh` creates for local use, 07 §3.1 — each
role's password is its own name: `aep_app`, `aep_control`, `aep_ops`, `aep_migrator`, `aep_purge`);
`AEP_MODEL_GATEWAY_KEY` equal to the dev key; `AEP_MODEL_KEY_SECRET` equal to the dev default;
`AEP_CONTENT_CAPTURE=full`;
`AEP_FIRST_PARTY_HOSTS` or `AEP_INTERNAL_HOSTS` containing a bare `*` or a wildcard with fewer than two labels after the star
(`*.com`); `AEP_ADMIN_TWO_PERSON=false`; `AEP_AUTH_ALLOWED_CLIENTS` empty or containing `aep-dev-cli`;
`AEP_OPERATOR_TENANT` unset or empty; `AEP_CELL_REGION=any`; `AEP_TENANT_PURGE_GRACE_DAYS` below 7; a client id listed
both in `AEP_AUTH_ALLOWED_CLIENTS` and, at registration, as a service client (the registration is refused).
Readiness fails while the tenant named by `AEP_OPERATOR_TENANT` does not exist or is not `active`, and
while any registered service client's id is also in `AEP_AUTH_ALLOWED_CLIENTS` — a client added to that list
after it was registered has every one of its tokens refused (§21.5, neither reading is safe), and readiness is
where the operator learns why (M7 WP-7.4).

In every environment the service also refuses to start when the host of `AEP_GUARD_DETECTOR_URL` is neither
first-party nor internal: text sent to a detector is the tenant's content, and it does not leave the boundary on
this path; and when `AEP_AUTH_ALGORITHMS` is empty or lists anything but an asymmetric signature algorithm
(`RS256`…`RS512`, `PS256`…`PS512`, `ES256`…`ES512`, `EdDSA`): with `none` or an HMAC algorithm allowed, the
identity provider's public key would verify a token anyone signed with it (04 §3.1 check 1).

Two variables belong to an optional hardening work package and are added to the table above by it, with
their start-up validation: `AEP_AUTH_EXTRA_ISSUERS` (a tenant with an identity provider of its own) and
`AEP_AUTH_DPOP` (proof-of-possession tokens for clients with no server, such as the collections portal; `AEP_AUTH_DPOP_EXEMPT_CLIENTS`, above, names the clients that need none) — WP-10.4. The same milestone adds two
endpoints outside `/v1`, both specified in WP-10.1: `/mcp` and `/.well-known/oauth-protected-resource`.

One variable is read by the test suite and by no process, and is therefore not a `Settings` field:
`AEP_TEST_ADMIN_DB_URL`, an administrative PostgreSQL connection with which the database tests clean up and
tamper with rows that row security holds every application role to, and the isolation tests create and
drop a scratch database and scratch roles (§21.7). Only its host, port and credentials are used: the test
helper (`admin_conn()`, `aep/tests/support/db.py`) always connects to the test database `aep_test`, whatever
database the URL names. CI sets it; locally `make aep-test-int` sets it for the Compose superuser, and where it
is absent on a laptop the helper uses that same local default. A database test never skips: absent in CI, or
with the server unreachable anywhere, those tests fail and say what to start.

---

## 20. Guards and untrusted content

The reasoning is in 04 §7 and [deep dive 06](../deep-dives/06-guardrails-and-untrusted-content.md). This
section is the contract: where text is checked, what each check may do, the labels that carry trust, and what
is recorded. Two kinds of check exist and they are never confused. A **rule** is deterministic — it removes an
image, strips an invisible character, refuses a call — and the design depends on it. A **detector** estimates
whether a text is an attack; it is a sensor, and nothing depends on it being right.

### 20.1 Stages

| Stage | The text | Guards, in order | A finding may |
|---|---|---|---|
| `input` | The user's message; through the `TextGuard` port (05 §4.6) also request text a model wrote — the stand-alone wording, the parts of a compound request | `sanitize` → `secrets` → `injection` | redact; flag; block, in `enforce` only (§20.3) |
| `ingest` | A document's title, its headings and its Markdown body, after parsing and before chunking (05 §10.1) | `sanitize` → `secrets` → `injection`, per chunk | redact; quarantine the chunk; quarantine the document |
| `tool_output` | Every string in a tool's output, before it is stored; the output is validated before the stage and again after it (§11.4 step 11) | `sanitize` → `secrets` → `injection`, the last only for a tool whose output is untrusted | redact; flag (`ToolResult.flagged`) |
| `output` | Every text a channel will render: `output.text`, each part's `text`, `output.interpretation` — whoever wrote it, a model or a template | `sanitize` → `markup` → `values` | redact; flag |

```python
class GuardAction(StrEnum):
    ALLOW = "allow"; FLAG = "flag"; REDACT = "redact"; BLOCK = "block"
    QUARANTINE = "quarantine"; WITHHOLD = "withhold"

class Finding(BaseModel):
    guard: str                            # 'sanitize' | 'secrets' | 'injection' | 'markup' | 'values'
    label: str                            # 'hidden_text', 'secret', 'injection', 'unscreened', 'image',
                                          # 'link', 'html', 'ungrounded_value', 'payment_card'
    action: GuardAction
    score: float | None = None            # detectors only
    detail: str = ""                      # a pattern or class name; never the text
    excerpt: str | None = None            # only when the tenant has review enabled (§20.6)

class Material(BaseModel):                # what the writer of a text was given in this run
    texts: list[str]

class GuardOutcome(BaseModel):
    content: str                          # the text to use from here on
    findings: list[Finding]
    blocked: bool

class GuardPipeline:                      # aep.guardrails.pipeline
    async def run(self, stage: str, content: str, ctx: RequestContext | None, *, source: str,
                  material: Material | None = None) -> GuardOutcome: ...
    async def run_json(self, stage: str, value: JsonValue, ctx: RequestContext | None, *,
                       source: str, screen: bool) -> tuple[JsonValue, list[Finding]]: ...
```

`source` is `user`, `model`, `template`, `tool:<tool_id>` or `knowledge:<source_id>`. `run_json` applies the
stage to every string leaf of a JSON value and returns the value with those strings replaced; `screen` says
whether the `injection` guard runs. `ctx` is `None` at ingestion.

A finding's `source` is set by the code that calls the stage, never read from the content. The source
`selfcheck` is reserved for the worker's self-check (06 §8.2); findings with it are dropped unrecorded.
Only that job passes it, and nothing a request or a document contains can.

**When a guard itself fails.** A rule fails closed: an internal error in `sanitize`, `secrets`, `markup` or
`values` blocks at `input`, quarantines the document at `ingest`, replaces the affected string with `[removed]`
and sets `flagged` at `tool_output`, and replaces the text with the template `fail.output_guard` at `output`.
A detector fails open to the built-in heuristics: an external detector that is slow, down or wrong never
blocks a request, because no request depends on it (§20.3).

### 20.2 Cleaning text

`aep.common.text.sanitize_text(s, *, nfkc=False) -> SanitizedText(text, removed: dict[str, int])` is the one
function every boundary uses. It removes characters a person cannot see and a model can read:

| Class | Code points | Why |
|---|---|---|
| `tag` | U+E0000–U+E007F | Invisible copies of ASCII; the usual carrier of hidden instructions |
| `bidi` | U+202A–U+202E, U+2066–U+2069 | Make text display in a different order than it is stored |
| `zero_width` | U+200B–U+200F, U+2060–U+2064, U+FEFF | Break up words a filter would match; hide text |
| `variation` | U+E0100–U+E01EF; and every U+FE00–U+FE0F after the first that follows a character | Carry hidden bytes behind a visible character |
| `control` | C0 and C1 controls except tab, line feed and carriage return; U+FFF9–U+FFFB | No place in text |

At `input` it is called with `nfkc=True` (compatibility forms folded, as before). Everywhere else the visible
text is left exactly as it was, so a quote can still be verified against its passage. At `ingest`, HTML
comments (`<!-- … -->`) are removed as well (class `comment`): a reviewer reading the rendered document never
sees them, and a model would.

Removing a `tag` or `bidi` character, or more than eight `variation` selectors, from text that came from
outside (stages `ingest` and `tool_output`) is a finding with label `hidden_text`: nothing legitimate needs
them in English business text. At `ingest` it quarantines the document (reason `hidden_text`); at
`tool_output` it sets `ToolResult.flagged`. Removing zero-width characters or comments is counted
(`aep_guard_sanitized_total`) and is not a finding — both are common in ordinary web copy.

### 20.3 Detection

```python
class Segment(BaseModel):
    id: str
    text: str                             # at most 2 000 characters; the caller cuts longer text into
                                          # windows that overlap by 200
    origin: Literal["user", "document", "tool", "model"]

class DetectorFinding(BaseModel):
    segment_id: str
    label: str                            # 'injection'; other labels are stored and otherwise ignored
    score: float                          # 0–1

class Detector(Protocol):                 # aep.guardrails.ports
    name: str
    async def detect(self, segments: list[Segment]) -> list[DetectorFinding]: ...
```

`HeuristicDetector` (`injection_score`, the patterns of WP-6.1) is always present. When
`AEP_GUARD_DETECTOR_URL` is set, `HttpDetector` is added:

```
POST <url>/v1/detect
{ "segments": [ { "id": "s1", "text": "…", "origin": "tool" } ] }          at most 32 segments
200 { "detector": "prompt-guard-2-22m@1", "findings": [ { "segment_id": "s1", "label": "injection", "score": 0.97 } ] }
```

Only text is sent — no tenant, no user, no system prompt (detectors score platform prompts as attacks). The
call has `AEP_GUARD_DETECTOR_TIMEOUT_MS` on the request path and five seconds at ingestion; on a timeout, an
error or a malformed answer the heuristic score stands alone and `aep_guard_detector_errors_total` counts it.
At ingestion nothing is waiting, so a failed call is retried three times with back-off first; a document
indexed without the detector's opinion carries the finding `injection` / `unscreened` (action `flag`), and
`aep knowledge check` lists it — an attacker who can make the detector time out should not thereby get a
document in unnoticed.
A segment's score is the highest any detector gave it. Any classifier can sit behind this contract — an open
model served locally, or a cloud service reached through the enterprise's own gateway; the reference server
is `deploy/guard-detector/` (WP-6.10).

A score of 0.80 or more is a finding. What a finding does is set per tenant in `guards.detection`:

| Setting | `observe` (default) | `enforce` |
|---|---|---|
| `user_input` | Adds `suspected_injection` to `IntentResult.safety_flags` and stores the finding. The request runs | Also: a score at or above `injection_block_score` refuses the request with `guard.blocked` before routing. A model-written part is refused, a model-written stand-alone wording discarded (05 §4.6) |
| `content` | Sets `ToolResult.flagged` and stores the finding. The result is used as any untrusted result is: marked, and tainting | Also: an agent is not shown a flagged result — its tool message is `{"error": {"code": "guard.blocked"}}`; a flagged `context` call ends the run with `guard.blocked` |

Ingestion has no mode. A chunk that scores 0.80 or more is kept out of retrieval unless its source is
`trusted` or its document has been released (§14.6): being kept out has a remedy a source owner controls, and
an instruction that was indexed does not.

A new detector, and a new threshold, start in `observe`. The move to `enforce` is made on the tenant's own
numbers (06 §8.2), not on a vendor's.

### 20.4 Markup and links in a result

Applied at the `output` stage to every text field, after `sanitize`:

| Element | Rule |
|---|---|
| Images — inline, reference-style, `<img>`, `data:` URIs | Removed, always |
| Raw HTML | Tags removed, their text kept |
| Links — inline, reference-style (with their definitions), autolinks `<…>`, and bare URLs beginning `http://`, `https://` or `www.` | Kept only when **both** hold: the host is on the tenant's `link_allowlist`; and the URL is one the run was given — it occurs in the `Material`. Otherwise removed |
| Any other scheme (`mailto:`, `tel:`, `javascript:`, relative links) | The link is removed; its text stays |

A removed Markdown link leaves its link text, unless that text is itself a URL; a removed bare URL becomes
`[link removed]`. One function, `normalise_url`, is applied to both sides before they are compared: it
lower-cases the scheme and host, drops a default port, and percent-encodes spaces, parentheses and angle
brackets — what the templates' `url` filter does (05 §13), so a link a template built from a value the run
read still matches. Nothing else is normalised: a URL with a different path, query string or fragment is a
different URL.

The stage reads the text as a reader will see it. Markdown backslash escapes are resolved before a URL or a
value (§20.5) is compared, and a replacement is made in the source text at the matching span — so
`john\_doe@acme.example`, escaped by a template, is still the address the run read.

The second condition is what stops a link from carrying data: a model can be told to build
`https://allowed.example/search?q=<something it read>`, but it cannot have been *given* that URL. The first
condition alone was not enough for others — a host on an allow-list has been used as the relay.

`Material` is built by whoever calls the stage: the user's message as the user wrote it; for a retrieval
answer the passages offered and their documents' `uri`; for an agent every context and tool result of the
run and any history it was given; for a summary the outputs summarised; for a template every string in the
validated output data it was rendered from, and the template's own source. Never a text a model wrote in
this request — not the answer being checked, not the classifier's stand-alone wording, not a planner's
search text: a model cannot make a value "given" by writing it down first. Citations, artifacts and `data` are structured and are not text for this purpose — a channel shows
them as plain text (§5.10).

Each removal is a finding (`markup`; label `image`, `link` or `html`; action `redact`) and adds the warning
`content_removed`.

### 20.5 Values in a result's text

| Class | Recognised by | Rule |
|---|---|---|
| `secret` | The global secret patterns (04 §9.2) | Redacted, always, at every stage |
| `payment_card` | 13 to 19 digits, separators allowed, a first digit of 2 to 6, passing the Luhn check; not a value that matches a pack-declared identifier in full | Redacted, always, at every stage |
| `email` | An address pattern | At `output`: kept only if the same address, lower-cased, occurs in the `Material` |
| `phone` | A leading `+` or at least one separator, 8 to 15 digits, not an ISO date and not a decimal | At `output`: kept only if the same digits occur as a phone number in the `Material` |
| `identifier` | The patterns an enabled pack declares under `dataProtection.identifiers` (08 §3) | At `output`: kept only if the same value occurs in the `Material` |

A value in the last three classes that is not in the `Material` was not read by this run: the model invented
it or carried it in from somewhere it should not have. Under `enforce` it is replaced by `[removed]` and the
warning `content_removed` is added; under `observe` it is only recorded. The finding is `values` /
`ungrounded_value`. Whether a caller may see a value that *was* read is not a guard's question: it was decided
by the document's ACL, the semantic layer's column rules and policy before the value was ever returned. Pack
identifiers are also added to the storage redaction rules of 04 §9.2.

At `tool_output` the two redactions apply to free text only — a string whose schema declares no `enum`,
`const`, `format` or `pattern`. One sixteen-digit number in ten passes the card check, and a case number
that does must reach the next step as it was: a field that holds an identifier declares its `pattern`.
Cleaning (§20.2) applies to every string.

Numbers are covered separately, by `response.numericGrounding` (05 §8) and, for a plan's summary, on every
request (05 §13). An answer with a figure no result holds is flagged, never blocked: the warning
`ungrounded_numbers`, and a finding recorded like any other (§20.6) with guard `numeric_grounding`, label
`ungrounded_numbers`, action `flag`, stage `output`, source `model` and no mode — it is a rule, not a
detector. Its `guard.flagged` event has two details of its own: `answer` (`agent` or `plan_summary`) and
`count`, how many figures had no evidence. Never the figures, never the text.

### 20.6 What is recorded, and who may look

Every finding other than `allow` is written three times: an audit event `guard.flagged` (no content), the
counter `aep_guard_findings_total`, and a row of `runtime.guard_findings` (03 §11) with the stage, guard,
label, action, mode, score, source, detector name, request or document id and subject.

A row carries an `excerpt` only when the tenant sets `guards.review_enabled`: up to 300 characters around
what was found, after redaction. Never at stage `ingest`: a finding there names the document and the chunk,
and whoever decides reads the document where it lives, under its own permissions — an excerpt would show a
reviewer text that the document's ACL may not let them read. Without it a reviewer sees that something was found and where, and must open
the request to see what. With it, `platform.guards.review` holders can do what makes a detector usable — look
at a finding and record whether it was right (`POST …/verdict`, §6). Verdicts change no setting. They are the
measured false-positive rate that the decision to enforce rests on (06 §8.2).

Rows are deleted after `AEP_GUARD_FINDING_RETENTION_DAYS`.

### 20.7 Trust labels and taint

**What turns taint on.** A run becomes tainted when a model in it is about to be shown text that someone
outside the platform's review could have written:

| Source string | When |
|---|---|
| `knowledge:<source_id>` | Passages are retrieved from a source that is not trusted in this tenant (below) — or from any source when the tenant sets `guards.strict_sources` |
| `tool:<tool_id>` | A tool with `outputTrust: untrusted` returns, and the adapter cannot show that this result holds no untrusted field. Every MCP tool is untrusted. The semantic adapter reports per result: a `query` taints only when a dimension declared `untrusted` is among its columns, `values` only for such a dimension, `describe` never |
| `conversation:<conversation_id>` | History or the rolling summary placed in a prompt includes an assistant turn that a tainted request produced. For an agent this taints its run. For the classifier it taints the **request** whenever the request then goes on in the classifier's stand-alone wording and not in the user's own words — that wording was written by a model that had just read the turn (05 §2.3) |
| the stored sources of a proposal | A request is started from a proposed action whose agent run was tainted (§13.7) |

A source is trusted in a tenant when its manifest says `trusted: true` with a `trustBasis` — who may publish
to it and who reviews what is published (08 §8.3) — **and** either its content ships inside the signed pack
(`loader.type: local_files`) or the tenant lists it in `guards.trusted_sources`. The second condition is
there because a manifest is the same in every tenant and who can publish to a pushed source is not: for
content that arrives from a tenant's own systems, that tenant has to make the statement. Text from a
trusted source is trusted as the pack's own prompts and templates are.

**The one way to keep it from spreading.** A capability may declare `risk.boundedOutput: true` when its output
schema is *closed* (08 §12, rule SF29): an object with `additionalProperties: false` whose every property is

- a `boolean`;
- an `enum` (or a `const`) of at most 50 values;
- an `integer` with a `minimum` and a `maximum` at most 100 apart;
- an array with `uniqueItems: true` whose items are such an `enum`; or
- another such object.

Nothing else: no free string, no date, no other number, and no `$ref`, `oneOf`, `anyOf`, `allOf`, list of
types or keyword the rule does not name — a schema the rule cannot read is not closed. Whatever such a
capability read, what it returns can choose only among values its author listed. It cannot name a record,
give a date, write a sentence or carry an instruction onward. Its result is recorded as not tainted, the
audit event `taint.contained` names the sources it kept in, and later steps run untainted. What it *can* do
is choose a listed value under the influence of what it read — which is the step's purpose, and is why the
workflow that acts on such a value is reviewed (08 §10).

**Nothing travels beside the value.** The result of a bounded capability is its validated output and
nothing else: no `interpretation`, no artifacts and no citations from the calls it made, and no warning
other than the fixed codes of §5.2. An agent's `cited_calls` is checked by the runtime as always and then
removed. Each of those is a place where text the step read could ride along. A proposal a bounded agent
makes is not part of its result; it is stored tainted, as from any run that read untrusted text (§13.7).

**Containment follows the value and stops at the door.** A chosen value is still a few bits that the text
controlled, and a few bits are enough to leak a fact. So containment holds for what happens *inside* the
enterprise only. The stored output is marked `contained` (03 §7) and the mark follows the value: a step
that binds a contained output has the output's task id in `ctx.taint.contained`, passes it on with every
capability it calls — an agent with each of its calls — and stores its own output `contained` too, unless
that output is tainted, which is stronger. When a capability that is **external** (§20.8) is about to be
invoked with `ctx.taint.contained` not empty, preflight turns taint on with source `contained:<task id>`,
exactly as for a tainted input (05 §7): in a workflow or plan the step then needs approval by another
person, and inside an agent it is refused. A bounded value may steer a write to a listed queue; it may not
be sent outside unseen, directly or by way of another step.

**What taint changes.**

1. A capability with a side effect, or one that communicates outside the enterprise, needs approval by another
   person, whatever its tier (04 §4.3). The approval names the sources and needs a recent sign-in (§13.3).
2. Inside an agent run there is nobody to ask, so a call that communicates outside the enterprise is refused:
   `policy.denied`, reason `agent.external_after_untrusted`.
3. A proposed action carries it to the request it starts (§13.7).
4. The assistant message a tainted request produces records it in `content_meta.taint`, and the rolling
   summary records it in `conversations.summary_taint` when it absorbs such a message (03 §5). That is how a
   later request in the same conversation learns that the history it is about to read is not all the user's
   own.

### 20.8 Inside and outside the enterprise

A host is **internal** when it is first-party (`AEP_FIRST_PARTY_HOSTS`) or matches `AEP_INTERNAL_HOSTS`. A
tool is **external** when any entry of its `egress.allowedHosts` is not internal, or when it is an MCP tool
whose server's host is not internal. `aep.common.hosts.is_external(hosts, settings) -> bool` is the one
implementation; the validator, the invoker, the gateway and `Settings` (its check of `AEP_GUARD_DETECTOR_URL`) all call it
(`is_internal`, `is_external`, `is_too_broad` in `aep.common.hosts`). `AEP_FIRST_PARTY_HOSTS` and `AEP_INTERNAL_HOSTS` both hold exact
hosts and `*.suffix` patterns with at least two labels after the star. An `egress.allowedHosts` entry that
is itself a wildcard is internal only when an internal pattern covers all of it — the same pattern or a
shorter suffix of it.

The same answer decides what a tool's connection may reach: a host that is not internal is refused when its
name resolves to a private or loopback address, whatever its manifest lists (05 §9). `host_matches(host,
pattern)` in `aep.common.hosts` is the one matcher — for these two lists and for the entries of
`egress.allowedHosts`, which take the same two forms.

- Validation requires every capability over an external tool to declare `risk.externalCommunication: true`
  (08 §12, rule SF27), checked again when a release is installed, against that deployment's list.
- The policy input's `resource.external_communication` is the declaration **or** `is_external(tool)` (§12.1).
- A call to a model provider is governed separately, by classification (04 §9.3): what may be sent to which
  model is decided there, and is not a tool call.

Reading is not harmless when the read goes outside: the arguments of a search or a fetch are a message to
whoever runs the other end. This is why "read-only" alone never made an agent safe, and why the third of the
three conditions of 04 §7.1 is computed from where a tool can connect, not from whether it writes.

---

## 21. Administration

Who may change what a tenant can do, how such a change is made, how a tenant begins and ends, and how the
separation between tenants is checked. Design and reasons: 04-security-governance §3.7–§3.9, §4.7, §4.8 and §5;
[ADR-024](../decisions/ADR-024-identity-administration-isolation.md). Modules: `aep.auth` (subjects, locks,
service clients), `aep.policies` (permission scopes, bindings, replay, the access report), `aep.runtime`
(tenant lifecycle), `aep.evaluation` (the isolation check).

### 21.1 Scopes of permission

`aep.policies.scopes` holds the one table of platform permissions:

| Permission | Plane | Sensitive |
|---|---|---|
| `platform.registry.read` · `.submit` · `.review` · `.activate` | operator | yes |
| `platform.killswitch` | operator | yes |
| `platform.tenants.manage` | operator | yes |
| `platform.tenant.admin` | tenant | yes |
| `platform.access.admin` | tenant | yes |
| `platform.subjects.lock` | tenant | yes |
| `platform.audit.read` | tenant | yes |
| `platform.approvals.decide` | tenant | yes |
| `platform.understanding.review` · `platform.knowledge.review` · `platform.guards.review` | tenant | yes |
| `platform.quality.review` · `platform.requests.inspect` | tenant | yes |
| `platform.knowledge.ingest` | tenant | yes |
| `platform.insights.read` | tenant | no |
| `data.clearance.restricted` | tenant | yes |

```python
OPERATOR_PERMISSIONS: frozenset[str]
MACHINE_PERMISSIONS: frozenset[str]             # the platform permissions a service: principal may be bound:
                                                # platform.registry.submit, platform.registry.read (and platform.registry.evaluate_live when given),
                                                # platform.knowledge.ingest, platform.audit.read, platform.subjects.lock
def is_operator_permission(p: str) -> bool      # true for a wildcard that could match one: 'platform.*', 'platform.registry.*'
def is_operator(tenant_id: str, settings) -> bool   # tenant_id == AEP_OPERATOR_TENANT
```

`platform.insights.read` opens figures and never content: the quality summary and its failure modes (`quality.read`), the usage totals (`usage.read`) and three reports of §6 (`reports.read`: approvals, cost, guards; the approvals report without its per-approver section). It does not open the quality-evidence report. It is not sensitive, because what it opens is counts, rates and identifiers, never the text of a request. The use case's owner holds it (04 §2.3).

A machine does work; it does not administer (04 §3.8). A `service:` principal may be bound any permission a
pack declares and, of the platform's, only `MACHINE_PERMISSIONS` — the two registry ones being operator
permissions, they are of use only to a client of the operator tenant (a release pipeline). The policy
engine refuses a service subject every other administrative action whatever it was bound
(`service.not_permitted`), and never treats one as an operator acting on another tenant.
`scopes.machine_may_hold(permission)` is the one predicate: false for a permission that reaches a platform
permission (wildcards included: `platform.*`, `platform.registry.*`, `data.*`) and is not in
`MACHINE_PERMISSIONS`. It is enforced four times: the binding rules refuse such a binding for a `service:`
principal (§21.2 rule 2); **the resolver drops such a permission for a service subject however it was bound** —
its `service:` principal, a role or group its account holds, a pack default, a platform row (§12.2); the API
refuses a machine every administrative route but the lock; the policy engine refuses it as above.

An operator permission is effective only for a subject whose tenant is the operator tenant. Three places
enforce it, and each has a test: `permissions.resolve` drops it elsewhere (§12.2); the binding rules refuse
it elsewhere (§21.2); the policy engine denies an operator action from elsewhere (`scope.operator_only`).

### 21.2 Role bindings

`GET /v1/admin/tenants/{tenant_id}/role-bindings` →

```json
{ "version": 7,
  "bindings": [ { "principal": "role:collections_team_lead", "permission": "collections.pii.read",
                  "source": "pack", "pack_id": "collections_pack", "status": "active",
                  "sensitive": true, "changed_by": "system:pack", "changed_at": "2026-12-06T09:15:30.123Z" } ] }
```

`POST /v1/admin/tenants/{tenant_id}/role-bindings`:

```json
{ "base_version": 7,
  "add":      [ { "principal": "group:/finance/collections-leads", "permission": "collections.pii.read" } ],
  "remove":   [ { "principal": "role:intern", "permission": "collections.metrics.read" } ],
  "suppress": [ { "principal": "role:collections_team_lead", "permission": "collections.pii.read" } ],
  "restore":  [],
  "comment": "Collections leads are a directory group here" }
```

`add` and `remove` act on rows the tenant made (`source = tenant_admin`). `suppress` and `restore` act on
rows the tenant did not make and so cannot delete: a pack's defaults (`source = pack`), which re-enabling or
upgrading the pack would bring back, and the bindings written when the tenant was provisioned or seeded
(`source = platform`). A suppressed row grants nothing and stays suppressed across pack upgrades. Every
binding a tenant has can therefore be switched off by that tenant, whoever wrote it.

`aep.policies.bindings.check_change(tenant, current, change, catalogue, settings, *, service_clients,
holders) -> list[Problem]`, in this order; any problem refuses the whole change. `catalogue` is the
`PermissionCatalogue` of 05 §1; `service_clients` is the set of client ids registered to the tenant;
`holders(principals) -> int` counts the **people** on record — `subject_type = user` — seen in the last 90
days and not locked, that hold any of the given principals; a machine cannot administer, so it is not
counted as an administrator:

| # | Rule | Error |
|---|---|---|
| 1 | `base_version` equals the tenant's `bindings_version` | `409 conflict.state`, `details.reason = "stale"` |
| 2 | Every principal matches the binding-principal grammar (§2); a `service:` principal names a service client registered to this tenant and is bound no platform permission outside `MACHINE_PERMISSIONS` (§21.1); no `add` repeats a pair that already exists — a suppressed one is restored, not added again; every `remove` names a row of `source = tenant_admin`, and every `suppress` or `restore` a row of `source = pack` or `platform` that is not already in the state asked for | `422 request.invalid`, `details.reason` = `"principal"`, `"machine"`, `"exists"` or `"row"` |
| 3 | **Ceiling.** Every permission in `add` is one of: a permission declared by a pack enabled for the tenant, or the wildcard of that pack's own domain; a tenant-plane platform permission of §21.1; or, in the operator tenant only, an operator permission. `platform.*` and any wildcard that could match an operator permission are refused everywhere else | `422`, `details.reason = "not_grantable"` |
| 4 | No sensitive permission in `add` or `restore` is bound to a principal in the tenant's `access.broad_principals` | `422`, `details.reason = "broad_principal"` |
| 5 | After the change, at least one active binding grants `platform.access.admin`; and the change does not take the people who hold it from some to none — `holders` of the principals of those bindings below 1 refuses the change only when `holders` of the principals of the current bindings is at least 1. A binding on a group nobody is in is not an administrator; a tenant that already has nobody on record holding the permission (a new tenant, or one whose last administrator was locked) is not made worse by a change, so the rule does not freeze it. In the operator tenant, the same two conditions for `platform.tenants.manage` | `409 conflict.state`, `details.reason = "last_admin"`, or `"last_operator"` for `platform.tenants.manage` |

Rule 4 is about names. The platform does not know that a group everyone is in (`group:/staff`) is broad unless the
tenant lists it in `access.broad_principals`; a sensitive grant to it is held, not refused, and what covers it
is the hold — the summary shows how many of the people seen in the last 30 days gain the permission, out of how
many (`impact`) — and the access report, which lists such a binding as *broad in fact* (§21.8).

**The operator plane.** A change any entry of which — in `add`, `remove`, `suppress` or `restore` — names an
operator permission or a wildcard that could match one (`is_operator_permission`) is asked for only by an
operator (a person of the operator tenant holding `platform.tenants.manage`) and, when held, confirmed only by
another operator; its requester is re-checked for `platform.tenants.manage`. Anyone else is
`403 policy.denied`, reason `scope.operator_only`, on the request and on its dry run, after the five rules
(outside the operator tenant rule 3 answers first); such a change is shown to nobody else, so to a
non-operator access administrator its decision is `404`.

A permission is **sensitive** when `is_sensitive(permission, catalogue, tenant_id)` is true: it is in the table of
§21.1; it ends in `.*`; its pack declares it `sensitive: true`; or it is the `authorization.permission` of an
active capability whose `risk.tier` is `R3` or whose classification is `restricted`. The last is computed
from the registry, so a pack that forgot the flag is still covered.

A change that passes and contains a sensitive `add` or `restore` is **held** (§21.3); any other is applied
at once. Applying writes the rows, increments `bindings_version` and the registry revision (so permission
caches drop — within 5 seconds in other processes, at once in the one that applied it), and audits
`tenant.role_bindings_changed` — all in one transaction. The answer is `200 { "version": <new bindings_version> }`
when applied, `202 { "change_id", "expires_at", "summary" }` when held. A refusal's body carries `problems`
(§4.1): each `{ "rule", "reason", "entry" }`, `entry` being `{ "list", "principal", "permission" }` where the
problem is about one; the first problem, in rule order, decides the code and `reason`. A row a
held change writes records its requester in `changed_by`; the audit event's actor is whoever confirmed it, with
`requested_by`, `change_id` and `confirmed_by` in its details.

**What a release can change afterwards.** Sensitivity is computed when a binding is made, and the registry
can move under it: a release puts a tier R3 capability behind a permission that was harmless when it was
bound.

- When a release is activated, the installer compares, for each tenant that has the pack enabled, which
  active bindings are sensitive before and after (`scopes.newly_sensitive(tenant_id, bindings, before, after)`,
  where `bindings` are the tenant's active bindings that grant now and `before` and `after` are the
  `PermissionCatalogue` of the registry before and after the activation). Each
  one that became sensitive is audited in that tenant's trail (`access.binding_became_sensitive`) and heads
  the access report (§21.8) as *sensitive, never confirmed by a second person* — and as *held by a broad
  principal* where rule 4 would refuse it today. It is **not** suspended: an upgrade must not silently take
  away access people are using. The exposure is bounded by what else gates such a capability — approval for
  tier R3, the clearance for `restricted` data — and it is visible until someone removes or accepts it.
- Defaults a release adds are seeded as the release states them. A release has passed two operators, whose
  checklist reads every sensitive default (08 §10), the validator refuses a default that gives a sensitive
  permission to `role:employee` (08 §12, rule R3), and the seeding is audited in each tenant's trail
  (`tenant.role_bindings_changed`, source `pack`, with the release's version).
- **Enabling** a pack for a tenant is one operator's act, so when the pack's defaults include a sensitive
  grant the enabling itself is held (§21.3, kind `pack_enable`).

### 21.3 Changes that need a second person

```python
class AdminChange(BaseModel):
    change_id: str                         # chg_<ulid>
    tenant_id: str
    kind: Literal["role_bindings", "settings", "pack_enable", "tenant_purge"]
    change: dict[str, JsonValue]           # the change as requested; never returned to anyone but its requester
    summary: dict[str, JsonValue]          # what a person confirming it is shown — see below
    payload_hash: str                      # sha256 of the canonical change
    base_version: int
    status: Literal["pending", "applied", "rejected", "cancelled", "expired", "superseded"]
    requested_by: str
    requested_at: datetime
    expires_at: datetime                   # requested_at + AEP_ADMIN_CHANGE_TTL_S
    decided_by: str | None = None
    decided_at: datetime | None = None
    comment: str = ""
```

| Kind | Asked for by | What is held | Who confirms (`resource.permission`) | On approval |
|---|---|---|---|---|
| `role_bindings` | An access administrator; an operator for a change naming an operator permission (§21.2) | A change with a sensitive `add` or `restore` (§21.2) | `platform.access.admin` in the tenant, or an operator; only another operator for a change naming an operator permission | The change is applied |
| `settings` | A tenant administrator | A change to a security setting that is not a listed tightening (below) | `platform.tenant.admin` in the tenant, or an operator | The change is applied |
| `pack_enable` | An operator | Enabling a pack whose defaults include a sensitive grant | `platform.access.admin` in the tenant — the tenant accepts who gets what — or a second operator | The pack is enabled and its defaults seeded |
| `tenant_purge` | An operator | The purge of a tenant that is `offboarding`, past `purge_after`, and has an export | `platform.tenants.manage`: a second operator | Nothing is deleted. The confirmation writes `purge_authorised` on the tenant's row — who asked, who confirmed, when — which is what the purge command and the purge role's row policy both require (§21.6) |

`summary` for bindings: the four lists, each entry with `sensitive`, and `impact` — for each permission
gained or lost, the number of subjects seen in the last 30 days (`runtime.subjects`) who would gain or lose
it. For settings: each changed key with its old and new value. For a pack: the sensitive defaults, each with
its principal and the same count. For a purge: the tenant, its `purge_after`, the export's manifest hash and
the row counts of the map. It is computed by the platform from stored state, never supplied by the
requester: the requester's `comment` is not in it. A webhook address in a settings summary is masked
(`scheme://host sha256:<16 hex>`), old and new. Every summary also carries `requested_by`:
`{ "subject_id", "username", "tenant_id", "operator" }` — the tenant is the requester's own, which for an
operator is not the change's.

When a change is held for a second person, the platform queues, in the same transaction, the notification `change.waiting` (§13.6) for the principals bound to the permission in the
column "Who confirms" — in the tenant, never the requester alone — so that the second person learns that one
waits. This holds for an operator's `pack_enable` too: the principals bound to `platform.access.admin` in that tenant are told. Only `tenant_purge`, which no tenant permission confirms, queues nothing.

`GET /v1/admin/changes` and `GET /v1/admin/changes/{change_id}` return a change only to its requester and to
people who could decide it (they hold the permission its kind needs in that tenant), and to an operator through
the `?scope=operator` view below, under the same `?tenant_id=` rule; a change the caller may not see is absent
from the list and `404` by id. There is no separate policy action: it is a filter in the service. The notice's
link opens it. An operator holding
`platform.tenants.manage` may also call the list with `?scope=operator`: the pending changes of **every**
tenant that wait for an operator — the kinds `tenant_purge` and `pack_enable` — each with its `tenant_id`,
as the list returns them. A `pack_enable` queues a notice to the tenant's access administrators but none to a second operator, and
a `tenant_purge` queues none, so this is how a second operator finds them; it is also what the operator's `changes` queue counts (§5.8). `change` is never in the answer to anyone but the requester.

`POST /v1/admin/changes/{change_id}/decision` — `{ "decision": "approve" | "reject" | "cancel", "comment": "…" }`
(an operator deciding a change of another tenant names it with `?tenant_id=`; the change is looked up in
that tenant's session, so an id of any other tenant is `404`):

1. The change is `pending` and not past `expires_at`, else `409 conflict.state` — reason `not_pending` (with
   `details.status`), or `expired`, the change being marked `expired` as it is refused.
2. `approve` and `reject` are the policy action `admin_change.decide` (§12.3): the decider holds the
   permission of the table above in the change's tenant, or is an operator with `platform.tenants.manage`;
   and is **not** `requested_by` (`change.self`). `cancel` is the action `admin_change.cancel`: its
   requester, and nobody else (`change.not_requester`).
3. The sign-in is recent (§6).
4. On `approve`, two re-checks in the transaction that applies it. **The requester**: a requester who has
   since been locked, or — for a change a tenant's own administrator asked for — who by the subject record
   no longer holds the permission, makes the change `superseded`; a leaver's request is not confirmed after
   they left. **The state**: the stored change is checked again against current state (§21.2 or below); if
   the version has moved, the change becomes `superseded`. Either way the answer is `409 conflict.state`,
   reason `superseded`, with `details.cause`: `requester_locked`, `requester_not_entitled`,
   `requester_unknown`, `payload_mismatch` (the stored change no longer matches its `payload_hash`), or the
   reason of the rule that now refuses it (`stale`, `not_grantable`, `release_moved`, …). For a change an
   operator asked for, the requester is re-read in the operator's own tenant — locked there, or no longer
   holding the permission there by the subject record — before the decision's transaction, which can hold one
   tenant only. Otherwise it is applied and marked `applied` — for every kind, `pack_enable` included, in the
   decision's own transaction, so the change and its effect commit together or not at all. The answer is the
   change as the list shows it.
5. Audit `admin.change_decided`.

Locking a subject cancels that subject's own pending changes (`cancelled`, decided by `system:lock`).

A pending change past `expires_at` is expired whoever looks at it: a decision on it marks it `expired` and
answers `409`, and the list shows it as `expired`. The job `admin_changes_expire` marks the rest hourly.

**Settings.** `GET /v1/admin/tenants/{tenant_id}/settings` returns `{ "settings": TenantSettings,
"settings_version": int }`. `PATCH /v1/admin/tenants/{tenant_id}/settings` takes a JSON merge patch of `TenantSettings`
(§3.4) and an `If-Match: <settings_version>` header. The result is validated as a whole. Each key belongs to
one class — `SETTING_CLASS` maps every leaf key of `TenantSettings` exactly, since two keys under the same
prefix can differ, and a key the map does not list is treated as `security`:

| Class | Keys | Who | When it takes effect |
|---|---|---|---|
| Operator | `budget.*`, `rate_limits.*` | Operator, `platform.tenants.manage` | At once |
| Ordinary | `default_locale`, `default_timezone`, `retention.*` (within the platform's limits; `retention.captured_content_days` only when lowered), `planning.*`, `routing.*`, `approvals.default_expiry_seconds`, `approvals.reminder_after_fraction`, `understanding.review_sample_rate`, `quality.review_target_per_week`, `quality.double_review_share`, `quality.online_judge_budget_usd_per_day` | `platform.tenant.admin` | At once |
| Security | `approvals.r2_requires_approval`, `approvals.r3_dual_control`, `approvals.decision_max_auth_age_seconds`, `approvals.authz_window_seconds` (3600–604800: how long work may go on running on the identity captured when it started, 04 §3.5), `notifications.*`, `content_capture`, `retention.captured_content_days` when raised, `model_policy.*`, `guards.*`, `understanding.review_enabled`, `quality.review_enabled`, `quality.online_evaluation`, `access.*` | `platform.tenant.admin` | When a second person confirms — except the tightenings below, which are immediate |

Tightenings (`aep.policies.settings_rules.is_tightening(key, old, new) -> bool`, one table, one test per row):
`r2_requires_approval` or `r3_dual_control` false → true; `decision_max_auth_age_seconds` or
`authz_window_seconds` lowered;
`guards.strict_sources` false → true; an entry removed from `guards.trusted_sources` or
`guards.link_allowlist`; `guards.review_enabled`, `understanding.review_enabled` or `quality.review_enabled` true → false;
`content_capture` moved towards `metadata_only`; `quality.online_evaluation` moved towards `off`; `model_policy.max_classification_external` lowered; an entry added to
`access.broad_principals`; `notifications.webhook_url` set to `null`. Moving a detector from `observe` to
`enforce` is not on the list: it refuses people's messages, and rests on a measured false-positive rate
(§20.3), so it waits for a second person like any other security change. A patch that mixes ordinary and
security keys is applied or held as a whole, by its most demanding key. One that mixes the operator's keys
with the tenant's own is refused (`422 request.invalid`): they are changed by different people, and no one
caller holds both rights over one tenant.

Applying a settings change increments `settings_version`, drops the tenant cache, and audits
`tenant.settings_changed` with each changed key, its old and new value, the class, the new version and
`requested_by` (and `change_id`, `confirmed_by` when it was held). **The webhook address is write-only**
(§3.4): `GET …/settings` returns it masked, to the tenant's administrator and an operator alike; a held
change's summary shows old and new masked; every change view — the requester's own included — shows it masked
inside `change`. The real value is kept in two places only: the tenant's settings, and the stored `change` of
a pending change. Closing a change in any way (applied, rejected, cancelled, expired, superseded) replaces the
value in its stored `change` with the masked form in the same transaction; `payload_hash` stays the hash of
the change as it was asked for. A patch that does not name the key leaves it alone; one that sends the masked
form back does not validate (`422`, reason `invalid`). The answers:
`200 { "settings", "settings_version" }` applied, `202` held as above; `If-Match` missing or not a
non-negative integer `422 request.invalid`, reason `if_match`; a version that has moved `409`, reason `stale`;
a result that does not validate `422`, reason `invalid`, with `details.fields` — the field paths, never the
values; a patch mixing the operator's keys with the tenant's `422`, reason `mixed_owners`.

**Asking first.** `PATCH …/settings?dry_run=true` and `POST …/role-bindings?dry_run=true` run every check of
the real call and answer `200 { "would": "apply" | "hold", "summary": {…} }` — the summary a second person
would be shown — or the refusal the real call would give. They change nothing, hold nothing and audit
nothing. A channel uses them to tell a person, before they send a change, whether it will take effect at
once or wait for a second person; it keeps no copy of the rules that decide that.

With `AEP_ADMIN_TWO_PERSON=false` (`dev`/`test` only) nothing is held — except a purge, which needs its two
operators in every environment; every rule that refuses still applies.

### 21.4 Subjects and locks

```python
class SubjectRecord(BaseModel):            # runtime.subjects
    tenant_id: str
    subject_id: str
    subject_type: Literal["user", "service"]
    username: str | None
    roles: list[str]
    groups: list[str]
    attributes: dict[str, str]
    first_seen_at: datetime
    last_seen_at: datetime                 # when these roles, groups and attributes were last observed
```

`aep.auth.subjects.SubjectRegistry.seen(principal)` is called by the context middleware after
authentication. It writes when the stored roles, groups or attributes differ from the principal's, and
otherwise at most once per `AEP_SUBJECT_SEEN_INTERVAL_S` per subject and process (an in-process map of
subject → hash of what was written and when; several replicas each write once per interval, which is
harmless). It never fails a request.

`GET /v1/admin/subjects?role=&group=&dormant_days=&locked=&cursor=&limit=` →
`{ "items": [ … ], "next_cursor": str | null }`, items
`{ "subject_id", "subject_type", "username", "roles", "groups", "first_seen_at", "last_seen_at", "locked" }`
ordered by `subject_id`; `limit` 1–500, default 100.

`POST /v1/admin/subjects/{subject_id}/lock` — `{ "reason": "…", "cancel_running": false }` (reason 10–500
characters). Idempotent: an already locked subject is `200` with the existing lock. With `cancel_running`,
every non-terminal workflow whose requester is the subject is cancelled (`workflow.cancelled`, reason
`subject_locked`). The subject's own pending administrative changes are cancelled (§21.3).
A subject that is not on record — the platform has never seen it — can be locked: the leaver process locks an
account that never used the platform, before it does. Such a lock is audited like any other.
`POST …/unlock` — `{ "reason": "…" }` (10–500 characters). An operator names the tenant with `?tenant_id=`.
The lock's answer is the lock row with `created` (false: it was locked already), `leaves_no_administrator`,
`changes_cancelled` and `workflows_cancelled`; its `source` is `admin` for a caller acting in their own tenant
and `operator` for an operator acting on another or the command line. The unlock's is the lifted row. Two
refusals:

| Refused | Answer |
|---|---|
| The caller locks or unlocks themselves; the caller unlocks a lock they set | `403 policy.denied`, reason `lock.self` |
| An unlock of a subject that is not locked | `409 conflict.state`, reason `not_locked` |

**A lock is never refused for the tenant's own good.** Stopping an account comes first — the leaver process
must be able to lock the last administrator on a Friday evening. When a lock leaves the tenant with no
person on record, seen in the last 90 days and not locked, who holds `platform.access.admin`, the lock is
set and the fact is made loud instead: the answer carries `"leaves_no_administrator": true`, the
`subject.locked` event is written to the tenant's trail **and** under `_platform`, and
`aep_subject_locks_total{last_admin="true"}` raises a ticket for the operator (06 §8). Writing the lock and
counting who remains happen in one transaction under the tenant's advisory lock
(`pg_advisory_xact_lock(hashtextextended('lock:' || :tenant_id, 0))`), so two concurrent locks cannot each
see the other's subject as still unlocked. The way back is
always outside the tenant: an operator unlocks — any operator may, except the one who set the lock — or the
identity team puts another person in the administrators' group. The command line's `aep subjects lock` and
`aep subjects unlock` are the operator's break-glass (04 §5.3): they run with the deployment's credentials,
record `--actor` and `--reason` in the same audit events, and are for when the API cannot be used.

`aep.auth.locks.LockCheck` decides whether a subject is locked, in two ways:

- `is_locked(tenant_id, subject_id) -> bool`, for the request path: an in-process cache of the tenant's
  active locks, refreshed every `AEP_SUBJECT_LOCK_CACHE_S` and at once in the process that sets or lifts a
  lock. When a refresh fails it keeps the last set and tries again — it never empties — but for at most ten
  times the cache time: a set older than that is not trusted, and the request is refused
  `503 auth.unavailable` until a refresh succeeds, so a lock set during a long database fault cannot go
  unenforced indefinitely. When there is no last set — a process that has never loaded this tenant's locks —
  the request fails closed with `503 auth.unavailable` as well. Called by the context middleware after tenant
  resolution →
  `403 auth.subject_locked`. A lock set in another process is therefore seen here within the cache time.
- `is_locked_now(conn, tenant_id, subject_id) -> bool`, for the durable preflight: one indexed read of
  `control.subject_locks` in the task's own transaction, no cache → reason `subject.locked`. A step that
  writes never runs on a thirty-second-old answer.

Nothing else decides it. For a service subject, a `disabled` row in `control.service_clients` is a lock, read
the same two ways.

The lock is unknown to the unlocked: `GET /v1/me` and every other endpoint answer a locked subject with the
same `403`. A subject erasure (03 §13) deletes the subject record and keeps the lock.

### 21.5 Service clients

`GET /v1/admin/tenants/{tenant_id}/service-clients` returns the tenant's machine callers, each
`{ "client_id", "purpose", "status", "changed_by", "changed_at", "created_at" }`.
`PUT /v1/admin/tenants/{tenant_id}/service-clients/{client_id}` — `{ "purpose": "…", "status": "active" | "disabled" }`
(purpose 10–200 characters; required to register a client, and kept as it is when a change leaves it out).
Operator only. The answer is the row with `created`. A client id already registered to another tenant is
`409 conflict.state`, reason `other_tenant`: one client, one tenant, for ever — moving it is deleting it and
registering a new one.

A client id that is also in `AEP_AUTH_ALLOWED_CLIENTS` cannot be registered (`422`, reason
`allowed_client`): a client is an application people sign in through, or a machine, never both. Nor can the
API's own audience (`AEP_AUTH_AUDIENCE`) or one of the identity provider's built-in clients — for Keycloak
`account`, `account-console`, `admin-cli`, `broker`, `realm-management`, `security-admin-console` (`422`,
reason `reserved_client`). The command line refuses the same, and its `aep tenants service-client add` and
`disable` take `--actor` and `--reason` (10–500 characters after trimming), the reason recorded in
`service_client.changed`.

`aep.auth.service_clients.ServiceClientRegistry.lookup(client_id) -> ServiceClient | None` reads the global
table (cached for `AEP_SUBJECT_LOCK_CACHE_S`, an absent row included, and refreshed at once in the process that
changes a row). When the table cannot be read and nothing fresh is cached, the request is refused
`503 auth.unavailable` — the platform cannot tell which kind of caller this is, which is not the caller's
fault. The
verifier's check 7 and the tenant resolver use it (04 §3.1, §3.8). The kind of caller is decided by which
list the token's `azp` is on, not by the shape of the token:

| Token's `azp` | Further condition | Outcome |
|---|---|---|
| In `AEP_AUTH_ALLOWED_CLIENTS` | — | A user principal; tenant from the organization claim |
| `aepctl` (in the list) | The subject holds `platform.cli.use` in the tenant the token names | A user principal, held to the three rules of §6 "The command line" (never a recent sign-in; no non-`GET` unless marked `x-aep-cli`); without the permission `403 policy.denied`, reason `client.not_permitted` |
| In `AEP_AUTH_ALLOWED_CLIENTS` **and** registered | — (a misconfiguration, §19) | `401 auth.invalid_token`, reason `client_not_allowed`, and an ERROR log line |
| A registered service client, `active` | The token is the client's own: its `client_id` claim equals `azp` | A service principal of the registered tenant |
| … | … and an organization claim naming another tenant | `403 auth.tenant_unresolved` |
| … | The token has no `client_id` claim, or a different one — a person's token obtained through the client | `401 auth.invalid_token` |
| A registered service client, `disabled` | The token is the client's own (else `401` as above: the client is checked before its status, 05 §2.1) | `403 auth.subject_locked`, once its tenant is resolved |
| Anything else | — | `401 auth.invalid_token` |

### 21.6 Tenant lifecycle

```
provisioning ──► active ◄──► suspended ──► offboarding ──► purged
```

`POST /v1/admin/tenants`:

```json
{ "tenant_id": "globex", "display_name": "Globex", "data_residency": "eu",
  "settings": { "budget": { "monthly_cost_usd": 500.0 } },
  "administrators": ["group:/admins"],
  "packs": ["sample_pack"] }
```

`aep.runtime.tenant_lifecycle.provision(spec, actor) -> ProvisionReport` runs the steps of 04 §5.2 in order
and records each as `{ "step", "ok", "detail" }`. It is resumable: run again with the same id, it continues
from the first step that is not done. The tenant becomes `active` only when every step is `ok` — and only
here: no other call moves a tenant out of `provisioning`. `administrators` are bound
`platform.tenant.admin`, `platform.access.admin` and `platform.subjects.lock` with `source = platform`. At
least one principal is required; fewer than two is a warning in the report, not a refusal — the platform
cannot count the people in a group it has never seen sign in. Whether two people can in fact administer the
tenant is read from its first access report (§21.8), and is a go-live check, not a provisioning step. Packs
are enabled as the last-but-one step; one whose defaults include a sensitive grant leaves a held change
(§21.3) that the report lists, and the tenant is activated without it.

`POST /v1/admin/tenants/{tenant_id}/status` — `{ "to": "suspended" | "active" | "offboarding", "reason": "…" }`.
The moves this endpoint makes: `active → suspended`, `suspended → active`, `suspended → offboarding`.
Anything else — `provisioning → active` included — is `409 conflict.state`. `offboarding` sets
`purge_after = now + AEP_TENANT_PURGE_GRACE_DAYS` and cancels the tenant's running workflows.

`aep tenants export --tenant <id> --actor <name>` writes, under `{tenant}/_export/{timestamp}/` of the
object store: `audit.jsonl` (every event with its hashes), `approvals.jsonl`, `policy_decisions.jsonl`
(without inputs), `role_bindings.json`, `settings.json`, `usage.csv`, and — with `--include-content` —
`conversations.jsonl` and `requests.jsonl`; plus `MANIFEST.json` with each file's SHA-256. Audit
`tenant.exported` with the manifest's hash.

**The purge is authorised by two signed-in operators and carried out by a command.**
`POST /v1/admin/tenants/{tenant_id}/purge` — `{ "reason": "…" }` — is refused (`409 conflict.state`) unless
the tenant is `offboarding`, `purge_after` has passed and an export manifest exists; otherwise it stores a
held change of kind `tenant_purge` and answers `202` with its `change_id`. A second operator confirms it
through the decision endpoint of §21.3, and the confirmation writes
`control.tenants.purge_authorised = { "change_id", "requested_by", "confirmed_by", "at" }`. Both are
authenticated, recently signed in, and audited. The authorisation is good for seven days: asked for when
the purge is due, carried out within the week, or asked for again.

`aep tenants purge --tenant <id> --actor <name>` deletes. It is refused unless the tenant is `offboarding`,
`purge_after` has passed, and `purge_authorised` is on the tenant's row and no more than 7 days old.
`--actor` records who ran the job; the two people the rule rests on are the requester and the confirmer,
and the report names all three. The authorisation is read from the tenant's row — which the purge keeps —
and not from the held change, which the purge deletes with the tenant's other rows: a purge interrupted
half-way finds it still there when it is run again.

The command's checks are repeated where they cannot be skipped. The purge role's row policy lets it see or
delete a tenant's rows only while `control.purge_allowed(tenant_id)` is true — the same three conditions,
read from the tenant's row (03 §2.1). Someone who obtains that role's credential and nothing else can
delete nothing: making the conditions true takes the control plane and two operators.

```python
# aep/storage/tenant_data.py
class Store(BaseModel):
    table: str                                     # 'runtime.requests'
    on_purge: Literal["delete", "keep", "export_then_delete"]
    reason: str = ""                               # required for 'keep'

TENANT_DATA_MAP: tuple[Store, ...]                 # every table with a tenant_id column
RLS_EXEMPT: frozenset[str]                         # tables with a tenant_id column and no tenant policy, each with a reason
```

`keep` is used for `runtime.usage_daily` (billing) and `control.tenants` (the tombstone);
`export_then_delete` for `audit.audit_events` and the approval tables; `delete` for everything else, the
tenant's rows in `control` included — bindings, service clients, locks, held changes, pack and capability
switches.

The purge does not use the bypass role. It connects as `aep_purge` (03 §1.2, `AEP_DB_PURGE_URL`) and works
inside `aep.storage.session.purge_session(tenant_id)`, which sets the tenant exactly as a request's session
does — so the row policy that keeps tenants apart also keeps the purge to the one tenant it was started
for. In dependency order (`tenant_data.purge_order()`), one transaction: `delete from <table>` for every
row-secured entry not marked `keep`. After it commits: the object-store prefix (except `_export/`), the
Valkey keys `aep:{tenant}:*`, the model-gateway key (`TenantKeyRegistrar.revoke`), and — through the
control session, in one transaction — the tenant's rows of `control.service_clients` deleted and the tenant
row marked `purged` with empty settings. (`service_clients` has no row policy, so the purge role is given
nothing on it: a role that row security cannot hold to one tenant does not get to delete there.) Each of
those steps is safe to repeat; a purge interrupted after the first commit is run again and finishes, and
until the last step the tenant row still says `offboarding` and still carries its authorisation. The final
export is taken once: its manifest is marked `"final": true`, and a run that finds a final manifest
verifies it and does not export again — a second run would otherwise replace the last copy of the audit
trail with an export of nothing. If the seven days run out before an interrupted purge has finished, it
is asked for and confirmed again; the steps already done stay done.

```json
{ "tenant_id": "globex", "purged_at": "2027-02-01T10:00:00.000Z", "run_by": "oscar",
  "requested_by": "8f1c…", "confirmed_by": "2b7e…", "change_id": "chg_…",
  "export": { "manifest_sha256": "…", "location": "globex/_export/2027-01-02T08-00-00Z/" },
  "deleted": { "runtime.requests": 18233, "knowledge.chunks": 90412, "objects": 311, "cache_keys": 57 },
  "kept": { "runtime.usage_daily": "billing", "control.tenants": "tombstone" },
  "not_deleted_by_the_platform": [
    { "what": "database backups", "until": "backup retention (07 §8)", "owner": "operator" },
    { "what": "traces, logs and metrics", "until": "their retention", "owner": "operator" },
    { "what": "the policy engine's decision log (decision ids and outcomes; subject fields masked)", "until": "log retention", "owner": "operator" },
    { "what": "the model gateway's spend records for the revoked key", "until": "the gateway's retention", "owner": "operator" },
    { "what": "content retained by the model provider", "until": "the provider's terms", "owner": "operator" },
    { "what": "semantic-layer cache and the warehouse", "until": "—", "owner": "owner of the system of record" },
    { "what": "the organization in the identity provider", "until": "—", "owner": "identity owner" },
    { "what": "workflow histories (identifiers only)", "until": "the engine's retention", "owner": "operator" } ] }
```

A `purged` tenant's id can never be provisioned again: step 1 of provisioning looks at every row of
`control.tenants`, whatever its status.

### 21.7 The isolation check

Module `aep.evaluation.isolation`. Two commands, one job (`isolation_check`, daily and on demand), one
metric (`aep_isolation_check_ok{check}`).

```python
class CheckResult(BaseModel):   # defined in aep.common.types (the IsolationCheck port returns it); re-exported here
    check: str            # 'audit.rls', 'audit.roles', 'audit.functions', 'audit.views', 'audit.version',
                          # 'audit.index', 'audit.data_map', 'rows', 'unset', 'foreign_insert', 'vector',
                          # 'objects', 'cache', 'storage', 'keys'
    ok: bool
    objects: list[str]    # what failed: table, role, function or view names — never a row
    not_covered: list[str] = []

    not_exercised: list[str] = []   # tables a row check could not try, for want of another tenant's row

def audit(conn, *, request_roles=("aep_app", "aep_control", "aep_purge")) -> list[CheckResult]
                                                  # pure reads of pg_catalog; needs no privilege on any table
async def check(deps: IsolationDeps) -> list[CheckResult]                       # with the two canary tenants
async def check_new_tenant(deps: IsolationDeps, tenant_id: str) -> list[CheckResult]
                                                  # rows, unset and objects, with the new tenant against canary B
```

`IsolationDeps` carries what the checks use — the runtime, control and ops engines, the knowledge provider,
the cache, the object store, the gateway-key function — so the module imports nothing from `aep.runtime`;
the entry points build it. Provisioning reaches `check_new_tenant` through the `IsolationCheck` port of
`aep.common.ports`.

What each asserts is the table of 04 §5.4. In detail:

- `audit.rls`: every table with a `tenant_id` column that is not in `RLS_EXEMPT` has row security enabled
  and forced, and **every** policy on it is a tenant policy: each expression it has — `using`, and
  `with check` where its command takes one — is the comparison of `tenant_id` with the tenant setting,
  `tenant_id = nullif(current_setting('app.tenant_id', true), '')` (03 §2.1), alone or AND-ed with further
  conditions (the purge policy adds `control.purge_allowed`). A policy with an `OR`, without the comparison,
  or comparing with the bare `current_setting(…)`, fails the table: one policy that is true for everyone would silently undo the
  rest. The listed exceptions are `POLICY_EXCEPTIONS` (03 §2.1): `tenant_admin` on `control.tenants` and the
  auditor's read policies.
- `audit.roles`: none of `request_roles` is a superuser or may bypass row security, and none is a member,
  directly or through another role, of a role that is or may (`pg_auth_members`).
- `rows` runs, for every table in `TENANT_DATA_MAP` not in `RLS_EXEMPT`,
  `select count(*) from <table> where tenant_id is distinct from :a` in a tenant session for canary A, and
  expects zero — on the runtime role for every such table, and again on the control role for the tables of
  `control` except those where a listed exception gives that role every row (`control.tenants`). Before
  trusting a zero it asks, through the ops engine, whether the table holds any row of another tenant at
  all; a table that holds none is reported in `not_exercised` and counted in
  `aep_isolation_tables_not_exercised`, not counted as proven. Canary B has a row in each table
  `ensure_canaries` knows how to write (`CANARY_TABLES`), so the tables that matter most are always
  exercised — and one of those turning up in `not_exercised` is a failure of the check.
- `foreign_insert` and the insert half of `unset` are tried on those same canary tables.
- `objects` builds a `RequestContext` for canary A, as the evaluation harness does, and asks the
  repositories for one id of each kind created for canary B.

`aep isolation audit` and `aep isolation check` print the results and exit non-zero on any failure; both
end with the fixed list of what they do not cover and the tables not exercised. A failed check also audits
`isolation.check_failed`. The scheduled job sets `aep_isolation_check_last_run_timestamp_seconds` when it
finishes, whatever it found.

The canaries are created on first use like `aep-eval` (WP-7.2), through `tenants.create_system`:
`system = true`, status `active`, no packs, a zero budget, excluded from `GET /v1/admin/tenants` unless
`?include_system=true`, from usage reports and from offboarding. Nobody can sign in to them — no
organization of that name exists. The `vector` check needs no model: it searches with the stored embedding
of canary B's own passage.

### 21.8 Access evidence

`aep.policies.replay.replay(bundle_dir, since, tenant_id=None, limit=50000) -> ReplayReport`: reads stored
inputs from `runtime.policy_decisions` (rows whose `input` is still present), evaluates each with the
candidate bundle through `OpaCli` in batches, and compares `allow`, `reasons` and the two `required` flags
with the stored decision.

```json
{ "bundle_revision": "2026-12-25.a1b2c3", "evaluated": 48211, "not_replayable": 1203, "changed": 37,
  "changes": [ { "rule": "agent.external_after_untrusted", "capability_id": "sample.search.web",
                 "from": { "allow": true }, "to": { "allow": false }, "count": 37,
                 "sample_decision_ids": ["pdn_…"] } ] }
```

`aep policies replay --bundle <dir> [--since 7d] [--tenant <id>] [--expect <file>]` exits non-zero when a
change is not listed in `--expect` (a YAML list of `{ rule, capability_id, to }`).

`GET /v1/admin/access/report?since=90d` returns the sections of 04 §4.8 as JSON, with `report_sha256` — the
hash of the report's canonical JSON (§3.10), which is what a review quotes; `aep access report --tenant
<id> [--format md|json]` prints them. `POST /v1/admin/access/explain`:

```json
{ "subject_id": "8f1c…", "capability_id": "collections.cases.read", "arguments_summary": {} }
```

or `{ "roles": [...], "groups": [...], "attributes": {...}, "capability_id": "…" }`. With `subject_id`, the
roles, groups and attributes are those of the subject record (§21.4). The answer:

```json
{ "allow": false, "reasons": ["permission.missing"], "obligations": { },
  "permission": "collections.cases.read",
  "granted_by": [],
  "would_be_granted_by": [ { "principal": "role:collections_analyst", "source": "pack", "status": "active" } ] }
```

`PolicyService.check(...)` (§12.5) builds the same input and asks the same engine; it stores no decision and
emits no `policy.evaluated`. The explanation endpoint itself audits `access.explained` with the
subject or roles asked about and the capability — a question about someone's access is worth a record.

The report's first section is what nobody has decided: sensitive bindings with no second person on record
(made before the permission became sensitive, §21.2), sensitive bindings on a principal the tenant lists
as broad, and sensitive bindings on a principal held by more than half of the people on record — *broad in
fact*, whatever the tenant calls it (§21.2, rule 4).

`POST /v1/admin/access/reviews` — `{ "period": "2026-Q4", "since": "90d", "report_sha256": "…", "note": "…" }`
— records that the caller reviewed the report whose hash is given: audit `access.review_attested`. The
platform rebuilds the report for `since` and compares hashes; when they differ the answer is
`409 conflict.state` — something changed since it was read, read it again. It changes nothing else.
