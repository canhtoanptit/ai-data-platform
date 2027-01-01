# M2 — Request Understanding and Capability Routing

**Outcome.** A request is accepted, normalised, classified and routed to one explicit execution mode by a
deterministic decision table. Ambiguity produces one targeted question. Nothing is executed yet.

**Exit criteria** (specification, milestone 2), each checked with `options.route_only`:

- The weather request routes to `direct_tool` with no planner — `test_route_weather_direct_tool`.
- A knowledge question routes to `retrieval`.
- A multi-step question is identified as needing planning.
- Unknown or unauthorised capabilities are not selected.

Scheduling note: **WP-3.1 (policy) must merge before WP-2.4.**
Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-2.1 — Request ingress, conversations and context

**Goal.** `POST /v1/requests` accepts, normalises and persists a request with idempotency and rate limiting, and
runs a pipeline whose stages are ports.
**Size.** L · **Depends on.** WP-1.4
**Read first.** 02 §5.1–§5.5; 05 §2; 03 §5; 04 §9.4.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `redis` (asyncio client; Valkey speaks the same protocol) |
| `aep/migrations/versions/0003_runtime_core.py` | 03 §5, copied exactly — `requests.timezone`, `requests.run_deadline_at` and `model_calls.purpose` with its ten values, `query` included, and the two columns of deep dive 08, `model_calls.content_ref` (text, null) and `content_expires_at` (timestamptz, null), among them. Nothing writes them until WP-7.1. Use `rls()` for each table (none of them is granted to the export role, so no `auditor_read`), add each to `TENANT_DATA_MAP` (WP-0.3's `tenant_data.py`), and end with `apply_grants()` |
| `aep/src/aep/api/schemas.py` | `RequestBody`, `RequestResult`, `AcceptedResponse` and nested models (02 §5.1–§5.2). `RequestBody.channel` and `RequestContext.channel` (02 §3.3) share one type, `Literal["portal", "console", "api", "teams", "slack", "mcp", "a2a", "eval"]`, default `api`; `console` is the channel of the platform's own console (WP-11.3 sends it). The models are defined in `aep/src/aep/common/request_models.py` and re-exported here: `RequestService` (in `runtime`, below `api`) takes the body and returns the result, so it may not import them from `api`; `StrictBody` moves with them to `aep.common.types` and `aep.api.body` re-exports it, so a router still derives from `aep.api.body.StrictBody` (00-plan rule 8). `RoutingDecision`, `IntentResult` and `PendingClarification` (02 §8.1, §8.3, §8.5) are copied into `aep/src/aep/common/routing_types.py` for the same reason, and WP-2.3 and WP-2.4 re-export what they own |
| `aep/src/aep/api/routers/requests.py` | `POST /v1/requests`, `GET /v1/requests/{id}` |
| `aep/src/aep/api/routers/conversations.py` | The five endpoints of 02 §5.5 |
| `aep/src/aep/api/ratelimit.py` | Token bucket per user and per tenant (one Lua script); fail-open with a counter: `counters.inc("aep_ratelimit_failopen_total")` (`aep.observability.counters`, WP-0.3). Applied as a dependency of `POST /v1/requests` **and `POST /v1/conversations`**, charged to the same two buckets (05 §2.1 step 4: it needs the principal and the tenant's limits, which exist only after authentication). The tenant's two settings are requests per minute, so the limit covers the routes that create something on a caller's word; reads and deletes are bounded by the deployment's ingress, not by the platform; the limiter is built by `create_app` and held in `app.state`, because the container in `runtime` may not import `api` |
| `Makefile` | `aep-ask Q="…" USER=alice`: gets a token as `make aep-token` does, posts `{"input":{"text": Q}}` to `POST /v1/requests` and pretty-prints the result (07 §4) |
| `aep/src/aep/locales/en.yaml` | Created here: the key `refuse.unsupported` (and whatever `NullRouter`'s refusal text needs); WP-2.4 adds the `clarify.*` and further `refuse.*` keys |
| `aep/src/aep/common/cache.py` | `key(tenant_id, namespace, *parts)` — the only way to build a Valkey key; `TenantCache.get(tenant_id, namespace, *parts)` / `.set(..., value, ttl)` — the only way to read or write a cached value in Valkey. (It is not the tenant-settings cache of WP-1.1, `TenantSettingsCache`, which is in process and holds `TenantSettings` only; the two never share a store.) A value is stored as `{"t": tenant_id, "v": value}`; `get` returns a miss, and counts `aep_cache_tenant_mismatch_total{namespace=…}` (WP-0.3's registry; WP-7.1 exports it) when the stored `t` is not the tenant the key was built for (04 §5). `common` is below `observability`, so the cache takes the counting as `on_mismatch=` and the composition root passes `counters.inc` in (`aep.runtime.container.tenant_cache`). Counters and rate-limit buckets, which hold no tenant data, use `key` with the raw client. Unit tests: `test_roundtrip`; `test_value_with_another_tenant_is_a_miss_and_counted` (scenario S74 — plant `{"t": "globex", …}` under an `acme` key); `test_unreadable_value_is_a_miss`; `test_no_other_module_calls_the_client_get_or_set` (an import-and-AST check over `aep/src`) |
| `aep/src/aep/common/budget.py` | `BudgetTracker` (per-request counters for model calls, tool calls, tokens, cost), `budget_scope(budget)` context manager, `current_budget()` accessor |
| `aep/src/aep/common/text.py` | Add `normalise_input(text)` — NFKC, strip control and zero-width characters, collapse whitespace (the file exists from WP-1.2, which put `fold` there) |
| `aep/src/aep/common/i18n.py` | `resolve_locale(...)`, `resolve_timezone(...)`, `t(key, locale, **vars)` reading `aep/src/aep/locales/<locale>.yaml` and falling back to `en` — the only file that ships |
| `aep/src/aep/memory/conversations.py` | Repository: create, get (owner-checked), list, delete, append message, set/clear pending clarification |
| `aep/src/aep/memory/context_window.py` | `ContextWindow.load` (05 §2.3). `ConversationContext` also carries `offered` — the folded text of each part of a compound request that the previous assistant turn deferred or asked about (its `content_meta.offered`, written by WP-2.4 for parts asked about one at a time and by WP-4.5 for deferred parts). Only parts: the option labels of an ordinary clarification are values, not sentences a model wrote, and are not in it — and `taint`, the union of the `content_meta.taint` of the messages and summary it returns (05 §2.3) |
| `aep/src/aep/runtime/context.py` | `build_request_context(principal, body, …)` |
| `aep/src/aep/runtime/ports.py` | Protocols `Understanding`, `Router`, `Executor`, `Responder`, and the null implementations the container wires: `NullRouter`, `NullExecutor` (a decision that reaches it ends `failed`, `internal.error`, "execution is not available in this build" — changed in WP-2.4; WP-3.3 replaces it), `TemplateResponder`. `Router.route(ctx, body, *, message, window)` takes the cleaned text and the conversation context beside the body, which 05 §4.4 writes as `route(ctx, body)`: neither is in the body or in the context. From WP-2.4 it returns `Routed` (the decision, with the origin and taint routing settled, the clarification to keep or drop, and the wording the answer offered), not the bare `RoutingDecision` |
| `aep/src/aep/runtime/service.py` | `RequestService.handle(ctx, body) -> RequestResult` |
| `aep/src/aep/storage/repositories/requests.py` | Insert, get (owner-checked), update status/routing/result/usage, idempotency look-up |

### Specification notes

- Follow the ten steps of 05 §2.2 in order. Two of them depend on things built in milestone 5, so this work
  package defines the ports and wires fail-closed placeholders. The ports go in `aep/src/aep/common/ports.py`,
  not in `runtime` — they are implemented later by `aep.approvals`, a lower layer that may not import
  `runtime`: `ConfirmationReplies.pending_for(tenant_id, conversation_id, subject_id) -> None` always (step 6
  then never fires), and `ProposalStore.consume(conn, *, tenant_id, subject_id, proposal_id, request_id) -> ConsumedProposal`, which the
  placeholder answers with `resource.not_found` for every proposal — so `invoke.proposal_id` is accepted by the schema
  and answers `404` until WP-5.8 supplies the store. **`RequestService` calls `consume` inside the accepting
  transaction, on its connection, after the `requests` row is won** (the idempotency row first): a repeat of the same
  `Idempotency-Key` and body returns the stored request and never calls it, and a refusal — or any later failure of
  the acceptance — rolls the spending back with the row, the conversation, the message and the audit event. The
  port's refusals follow 02 §13.7: absent or not the caller's → `resource.not_found`; the caller's own, already used
  or expired → `conflict.state`. What it returns (the stored capability and arguments, and the proposal's taint) is
  written to the row in the same transaction: `input_meta.invoke` and `requests.initial_taint`.
- **Origin.** `build_request_context` sets `ctx.origin` exactly as 02 §3.3 (`service` for a service principal;
  else `proposal`, `invoke` or `text` from the body) and `ctx.confirm_requested` from `options.confirm`, and
  the repository stores `requests.origin`, `requests.confirm_requested` and `requests.initial_taint` (the
  taint the context starts with — empty here; a proposal sets it in WP-5.8) and `requests.timezone` (from
  `ctx.timezone`; a worker that resumes the request reads it back, 05 §6.4). The durable engine reads all
  three back (WP-5.2), so they must be on the row before any workflow starts. `RequestBody` rejects (`422 request.invalid`) an `invoke` that has
  both `proposal_id` and either of `capability_id` and `arguments`, or neither form.
- `RequestService` composes four ports. In this work package the container wires **null implementations**:
  `NullRouter` returns `refuse_or_escalate` with `capability.not_found` and reason `unknown_intent` for every
  request. That is the truthful behaviour of a platform with no routing yet, and it lets the whole HTTP path,
  persistence and idempotency be built and tested now.
- A `refused` or `waiting_input` result is HTTP `200` (02 §4.1).
- Ownership: a request or conversation that is not the caller's — or is in another tenant — is
  `404 resource.not_found`. Run the query and return the same body either way; no early return on a "wrong
  tenant" branch.
- Idempotency: store `payload_hash` in `input_meta`. Handle the unique-violation race by re-reading.
- Persist the user message and the assistant message (the rendered refusal text) in `messages`, already
  normalised. Redaction of secrets arrives in WP-6.4; structure the code so the redactor is a call you can drop in.
- Rate limits from tenant settings. Exceeding one → `429 rate_limit.exceeded` with `Retry-After`.
- `conversations.expires_at` = now + tenant `retention.conversation_days`; refreshed on each message.
- **Budget scope.** One `BudgetTracker` per request, held in a `ContextVar` and entered by `RequestService` with
  `async with budget_scope(ctx.budget):` (later also by each durable activity, seeded from the workflow's
  counters). `current_budget()` returns it and raises if no scope is active — a model or tool call outside a
  budget scope is a bug. The tracker yields the request's `UsageSummary`. Unit tests: counters, each limit,
  no-scope error, isolation between concurrent requests.
- Audit: `request.received`, `request.completed`, `conversation.deleted`.

### Tests

`aep/tests/unit/test_text.py`: `test_nfkc`; `test_strips_zero_width_and_bidi`; `test_collapses_whitespace`;
`test_empty_after_normalisation_rejected`.

`aep/tests/unit/test_i18n.py`: locale resolution order; invalid timezone falls back; missing key falls back to English; `test_refusal_key_exists_in_en_yaml`.

`aep/tests/integration/test_requests_api.py`:

| Case | Asserts |
|---|---|
| `test_post_creates_request_conversation_and_messages` | Rows exist; `status = refused`; HTTP 200 |
| `test_too_long_text_is_422` | 4001 characters |
| `test_text_and_invoke_both_missing_is_422` | |
| `test_idempotent_repeat_returns_same_request` | Same id, one row |
| `test_idempotency_key_with_different_body_is_409` | `conflict.idempotency_mismatch` |
| `test_concurrent_identical_posts_create_one_request` | Ten concurrent posts, one row |
| `test_get_request_owner_only` | Another user in the same tenant → 404 |
| `test_foreign_conversation_id_is_404` | S04 |
| `test_rate_limit_per_user` | 31st request in a minute → 429 |
| `test_rate_limiter_fails_open_without_valkey` | Requests succeed; `counters.value("aep_ratelimit_failopen_total")` increases |
| `test_delete_conversation_removes_messages_and_audits` | |
| `test_request_and_completion_are_audited` | |
| `test_channel_values` | The accepted values of `channel` are exactly `portal`, `console`, `api`, `teams`, `slack`, `mcp`, `a2a`, `eval`; `"console"` is accepted and stored in `requests.channel`; any other value is `422` |
| `test_model_calls_has_the_content_capture_columns` | After migration 0003, `runtime.model_calls` has nullable `content_ref` (text) and `content_expires_at` (timestamptz); a `model_calls` row inserted without them reads back with both null |

`aep/tests/security/test_tenant_isolation_http.py` (T13): as `dave`, every `GET` on `alice`'s ids → 404 with a
body identical, apart from ids, to the response for a random id.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_text.py tests/unit/test_i18n.py \
  tests/integration/test_requests_api.py tests/security/test_tenant_isolation_http.py
make aep-up && make aep-ask Q="hello" USER=alice        # status "refused", error.code "capability.not_found"
```

The `aep-ask` Make target (07 §4) is delivered here, in the deliverables above, because this is the first work package where `POST /v1/requests` answers.

### Out of scope

Classification, routing, execution, SSE, summarisation, preferences.

### Pitfalls

- `GET /v1/requests/{id}` must not leak existence through timing or status code.
- Build every Valkey key through `cache.key`; a test greps the source for direct `redis` key strings.
- A NUL character (`\u0000`) in any string of a request body is refused `422 request.invalid` at ingress:
  PostgreSQL's `text` and `jsonb` cannot store it, and the insert would fail inside the request's
  transaction. Test: `test_nul_character_in_request_is_invalid`. The audit emitter's normalisation (WP-0.3,
  03 §9.1) is the last line of defence, not the first.

---

## WP-2.2 — Model gateway

**Goal.** One port for every model call, an adapter for the LiteLLM proxy, a scripted fake, and a mock model
server so the stack runs without credentials.
**Size.** L · **Depends on.** WP-2.1
**Read first.** 02 §15; 05 §12; 04 §9.3; [ADR-003](../decisions/ADR-003-model-gateway.md); 07 §3.2.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `openai`, `>=2,<3` (used as an HTTP client only; 3.x moved to a second HTTP stack, `httpx2`, which `respx` cannot intercept). **Do not add `litellm`.** Dev: `respx`. |
| `aep/src/aep/models/ports.py` | The models and `ModelGateway` protocol of 02 §15 |
| `aep/src/aep/models/litellm_gateway.py` | `LiteLLMGateway` |
| `aep/src/aep/models/fake.py` | `FakeModelGateway` (scripted), `hash_embedding(text, dim)`, `overlap_rerank(query, documents)` |
| `aep/src/aep/models/profiles.py` | Profile repository with a 60-second cache; data-policy check |
| `aep/src/aep/models/prompts.py` | `load_prompt(path) -> Prompt(id, version, text)`; header-comment parsing; hash registry |
| `aep/src/aep/models/prompt_files/` | Empty for now, plus `PROMPT_HASHES.json` |
| `aep/src/aep/models/usage.py` | `UsageRecorder` writing `runtime.model_calls`; a `ModelCallContext` whose tenant is `_platform` (a system call, WP-2.3) is written through `platform_session()` (WP-0.3, 03 §2.1), any other through `tenant_session` |
| `aep/src/aep/devtools/mock_llm.py` | Complete: fixtures, chat completions, embeddings, rerank (05 §12.4) |
| `aep/src/aep/devtools/seed.py` | Seed the seven rows of `control.model_profiles`: the six of 02 §15 and `judge-default` (purpose `chat`, `gateway_model` `judge-default`). The seed **pins** each to the model its mock gateway configuration routes it to (02 §15; 07 §3.2): `fast-classifier` → `mock-fast`, `general-reasoning` → `mock-general`, `high-accuracy-planner` → `mock-planner`, `embedding-default` → `mock-embed`, `reranker-default` → `mock-rerank`, `judge-default` → `mock-judge` (`provider_model` set, `retires_on` null). `vision-document-understanding` has no group in that file and stays unpinned — see the report. A fresh stack therefore has nothing the served-model check would call unpinned |
| `deploy/litellm/config.mock.yaml` | A model group `judge-default` mapped to `openai/mock-judge` behind the mock model server, as in 07 §3.2. WP-0.2 wrote the file from 07, so this is a check that the group is there; add it if the file predates it |
| `.github/workflows/aep.yml` | A step that fails if `litellm` appears in `aep/uv.lock` |

### Specification notes

- **Client.** `AsyncOpenAI(base_url=…, api_key=…, max_retries=0, timeout=…)`. Send the attribution headers and
  `user` field of 05 §12.1 through `extra_headers`.
- **Structured output.** `structured()` builds `response_format` from `schema.model_json_schema()`, validates the
  reply with `schema.model_validate_json`, and on failure makes exactly one repair call whose final user message
  is `Your previous reply did not match the schema: <errors>. Reply with corrected JSON only.` A second failure
  raises `model.output_invalid`.
- **Data policy.** Before a call: load the profile; if `request.data_classification` is not in
  `allowed_classifications`, or the tenant's residency is not permitted, raise `model.policy_violation`. Do not
  silently choose another profile.
- **Budget.** Use the request's `BudgetTracker` (WP-2.1) through `current_budget()`. Before a call the gateway
  raises `budget.exhausted` if `max_model_calls`, `max_tokens` or `max_cost_usd` would be exceeded; after a
  call it adds usage.
- **Recording.** One `model_calls` row per call, success or failure, with `prompt_id`, `prompt_version`,
  `purpose` (any of the ten values of 03 §5, `query` included), the profile and the provider's reported model.
  A test, `test_system_context_call_is_recorded_under_platform`, makes a call with a `_platform` context and
  finds the row under that tenant.
- **Errors.** Map as 05 §12.1. Never include provider text in a `PlatformError` message.
- **Prompt files.** First line `<!-- prompt: <id>@<version> -->`. `PROMPT_HASHES.json` maps `id@version` to the
  SHA-256 of the text; the unit test fails when a file's hash changes without a version bump.
- **`FakeModelGateway(script)`**: `script` is a list of `(predicate(request) -> bool, response)`; unmatched
  requests raise `AssertionError` naming the prompt id, so a test never passes by accident. It records every
  request for assertions.
- **`mock_llm`.** Loads `**/evaluations/fixtures/llm/*.yaml` under `--fixtures`. Matching and defaults exactly as
  05 §12.4. Returns realistic `usage` (characters ÷ 4). `tool_calls` responses use the OpenAI wire shape.
  `/v1/embeddings` returns `hash_embedding` vectors of the requested or default dimension (1024).
- **Configuration question.** `LiteLLMGateway.configured_models()` returns group → configured model from
  `GET /v1/model/info` (02 §15); nothing calls it until WP-7.4. Tests: normal answer, a group listed twice,
  malformed body, 401, timeout (unit); the six mock groups (e2e).
- **Classification.** `embed` and `rerank` take a required keyword `data_classification`; a tenant whose
  `data_residency` is `any` passes the residency part (04 §9.3). `test_unknown_model_group_is_unavailable` pins
  the mapping of LiteLLM's `400 Invalid model name`.
- **`mock-judge`.** `judge-default` routes to the model `mock-judge`, which the mock server answers as it
  answers any chat model: fixtures matched by the judge's prompt id — a platform judge by
  `platform.knowledge.judge`, a pack's judge by its evaluator's id, which the header comment of its prompt file
  carries (08 §8.7) — `respond.json` being `{ "result": "pass" | "fail" | "unknown" }`; an unmatched judge prompt is
  the usual loud `422`. `aep eval judge --mode mock` (WP-7.10) does not use the server: it scripts the judge in
  process from each dataset line's `mock_result`.
- **Served model.** Every chat, embeddings and rerank response of the mock server carries, as its `model`, the
  model name the request asked for (`mock-fast`, `mock-judge`, …), so the gateway reports it as the
  provider's model and `model_calls.provider_model` equals the profile's pinned `provider_model`; the
  served-model check (WP-7.4) finds no mismatch on the local stack. **Through LiteLLM** 1.112.2 the body's `model`
  is the model group, not the echoed name, so `LiteLLMGateway` reads the served model from the header
  `x-litellm-model-name` (`openai/mock-fast` → `mock-fast`); a rerank response names none and its row has a null
  `provider_model` (07 §3.2, 02 §15).
- **`hash_embedding`.** Fold the text (`aep.common.text` + diacritic stripping); tokens are word unigrams and
  bigrams; for each, `h = sha1(token)`; index = first 4 bytes mod `dim`; sign = +1 or −1 from the next bit;
  accumulate; L2-normalise; an empty text yields a fixed unit vector.
- **`embed(…, input_type)`** (02 §15). Read `query_prefix` and `document_prefix` from the profile's
  `default_params`; prepend the one for `input_type` to every text when it is set. The default is
  `"document"`. `FakeModelGateway.embed` and the mock server ignore the type — `hash_embedding` is symmetric.
- **`rerank`.** `POST /rerank` on the proxy with `{ model, query, documents }`; read `results[]` as
  `(index, relevance_score)` and return the scores in **input** order. If any score lies outside [0, 1], pass
  all of them through the logistic function — callers compare scores with stored thresholds (02 §14.7), so the
  range is part of the contract. Budget, data-policy check and the `model_calls` row apply as for `embed`.
- **`overlap_rerank(query, documents)`**: fold both sides, split on non-alphanumerics, keep tokens of two or
  more characters; a document's score is the share of the query's distinct tokens it contains (0 for an empty
  query). `FakeModelGateway.rerank` and the mock server's `/v1/rerank` and `/rerank` return it.

### Tests

`aep/tests/unit/test_litellm_gateway.py` (with `respx`): `test_sends_profile_as_model`;
`test_sends_attribution_headers_and_user`; `test_maps_429_to_rate_limited`; `test_maps_timeout_and_5xx_to_unavailable`; `test_non_completion_200_is_unavailable`;
`test_provider_message_not_exposed`; `test_structured_valid_first_time`; `test_structured_repairs_once`;
`test_structured_fails_after_one_repair`; `test_classification_not_allowed_for_profile`;
`test_budget_exhausted_before_call`; `test_usage_recorded_on_success_and_failure`;
`test_embed_default_input_type_is_document`; `test_embed_applies_query_prefix_from_profile`;
`test_embed_without_prefixes_sends_text_unchanged`; `test_rerank_returns_scores_in_input_order`;
`test_rerank_logits_are_squashed_to_unit_interval`.

`aep/tests/unit/test_prompts.py`: `test_header_parsed`; `test_missing_header_rejected`;
`test_changed_text_without_version_bump_fails`.

`aep/tests/unit/test_hash_embedding.py`: `test_deterministic`; `test_unit_norm`; `test_dimension`;
`test_similar_texts_are_closer_than_unrelated`; `test_accent_insensitive` (`"Café"` ≈ `"cafe"`);
`test_overlap_rerank_share_of_query_tokens`; `test_overlap_rerank_empty_query_is_zero`.

`aep/tests/unit/test_mock_llm.py` (ASGI client): `test_fixture_match_by_prompt_and_contains`;
`test_absent_prevents_match`; `test_first_match_wins`; `test_intent_prompt_default_is_none`;
`test_unmatched_prompt_is_422_naming_prompt`; `test_tool_calls_wire_shape`; `test_embeddings_shape`;
`test_rerank_shape`; `test_response_model_is_the_model_asked_for` (chat, embeddings and rerank each echo the requested `model`); `test_mock_judge_model_is_answered_from_a_fixture` (a fixture with `respond.json: { "result": "fail" }` for a judge prompt is returned for model `mock-judge`; an unmatched judge prompt is `422` naming it).

`aep/tests/e2e/test_model_gateway_e2e.py`: `test_chat_through_litellm_to_mock`; `test_embeddings_through_litellm`; `test_judge_default_through_litellm_to_mock` (a chat call with profile `judge-default` reaches `mock-judge` and is recorded in `model_calls` with that profile).

`aep/tests/integration/test_model_profiles_seed.py`: `test_seed_creates_seven_profiles_including_judge_default` (`judge-default` has purpose `chat`); `test_seed_pins_each_profile_to_its_mock_model` (the six pins above; `provider_model` equals the model the mock configuration routes the profile to — the test reads `config.mock.yaml` and compares); `test_seed_is_idempotent`.

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_litellm_gateway.py tests/unit/test_prompts.py \
  tests/unit/test_hash_embedding.py tests/unit/test_mock_llm.py
cd aep && uv run pytest -m integration tests/integration/test_model_profiles_seed.py
! grep -q '^name = "litellm"' uv.lock
make aep-up && cd aep && uv run pytest -m e2e tests/e2e/test_model_gateway_e2e.py
```

### Out of scope

Per-tenant virtual keys and gateway budgets (WP-7.3), tracing spans (WP-7.1). A live deployment without a
`reranker-default` model group gets `model.unavailable` from `rerank`; retrieval treats that as "no reranker"
(05 §10.4).

### Pitfalls

- An OpenAI-compatible `api_base` generally needs the `/v1` suffix.
- The system message's header comment is how the mock identifies a prompt; keep it as the very first line.
- Costs are `Decimal`, never `float`.
- With `litellm_settings.drop_params: true`, LiteLLM 1.112.2 answers an upstream `422` on a chat completion with
  HTTP `200` and the body `null` (07 §3.2 — why the mock configuration has no `drop_params`; the live one keeps
  it). The client treats a `200` whose body is not a completion object as an upstream error, `model.unavailable`
  (05 §12.1's "anything else"), never as an empty answer: `test_non_completion_200_is_unavailable` (bodies
  `null`, `{}` and a list).

---

## WP-2.3 — Intent and entity understanding

**Goal.** Classify a message to an intent and extract entities with a cascade — pattern or exact example,
similarity to examples, then a small model choosing among retrieved candidates.
**Size.** L · **Depends on.** WP-2.2
**Read first.** 05 §3 (all six subsections); 02 §8.1–§8.2, §3.4 (`routing`); 08 §8.1–§8.2;
[ADR-018](../decisions/ADR-018-understanding.md); [ADR-021](../decisions/ADR-021-multi-step-requests.md)
(compound requests). Background, not required: deep-dives/01; deep-dives/04 §3.2.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `numpy` |
| `aep/src/aep/intent/ports.py` | `IntentClassifier` protocol. `IntentResult` and its nested types (`EntityValue`, `EntityOption`, `IntentCandidate`, `RequestPart`; 02 §8.1) already exist in `aep/src/aep/common/routing_types.py` (WP-2.1 put them there because they cross the `runtime` ports); this module imports and re-exports them, and extends them there if 02 §8.1 needs more — it does not define them again |
| `aep/src/aep/intent/text.py` | Re-export of `aep.common.text.fold` |
| `aep/src/aep/intent/entities.py` | Extractors: gazetteer, regex, enum, number, quantity; mention capture. A `regex` extractor's pattern and every `mentionPatterns` entry are compiled with `aep.common.patterns.compile_pattern`, never with `re`; test `test_pack_pattern_cannot_stall_the_classifier` covers the extractors too; `extract(text, specs) -> (entities, unresolved)` |
| `aep/src/aep/intent/dates.py` | `parse_date_expression(text, now, tz, locale)` |
| `aep/src/aep/intent/rules.py` | `RuleClassifier` — patterns and exact examples. Pack-supplied patterns are compiled with `aep.common.patterns.compile_pattern` (RE2, linear time; WP-1.2) and never with `re`; test `test_pack_pattern_cannot_stall_the_classifier` (a pattern like `(a+)+$` against 5,000 `a` and a `b` returns at once) |
| `aep/src/aep/models/embedding_index.py` | `EmbeddingIndex` — generic: embeds `(key, text)` pairs, caches vectors, answers `nearest(text, k)` (05 §3.6) |
| `aep/src/aep/intent/examples.py` | `ExampleIndex`, `Neighbour`, `NearestResult` — intent ids and polarity on top of `EmbeddingIndex` |
| `aep/src/aep/intent/model_classifier.py` | `ModelClassifier` |
| `aep/src/aep/intent/composite.py` | `CompositeClassifier` |
| `aep/src/aep/intent/compound.py` | Re-export of `aep.common.compound.compound_hint` (written and tested in WP-1.2, where rule K10 needs it) |
| `aep/src/aep/common/ports.py` | Add `TextGuard` (`check(text, ctx) -> Literal["allow", "flag", "block"]`) and `NullTextGuard` (always `allow`), registered in the container until WP-6.4 provides the real one; create the file if it does not exist yet |
| `aep/src/aep/intent/thresholds.py` | `S_ACCEPT`, `S_SUPPORT`, `K_NEIGHBOURS`, `MAX_MODEL_CANDIDATES` (02 §8.2) |
| `aep/src/aep/common/budget.py` | Add `BudgetTracker.system(max_model_calls=1000)` — a tracker for platform-initiated work |
| `aep/src/aep/models/prompt_files/intent_classify.md` | Prompt `platform.intent.classify@2` (05 §3.4) |
| `aep/src/aep/runtime/service.py` | Wire the classifier as the `Understanding` port |
| `aep/src/aep/runtime/understanding.py`, `aep/src/aep/runtime/ports.py`, `aep/src/aep/runtime/container.py` | **As built.** `ClassifierUnderstanding` implements the `Understanding` port over the cascade: it reads the registry snapshot being served, passes the tenant's intents, entity types and capabilities and the last two turns of the window, counts `aep_intent_classifications_total` and writes one `request.understood` log line (ids, labels and counts only). `RequestService` does not classify (05 §4.4: routing does); `NullRouter(understanding)` classifies a text request exactly as the real router will, then refuses as before, so a request is understood while nothing can act on it. The container builds it (`build_understanding`); under `AEP_MODEL_GATEWAY=fake` the gateway answers the classifier prompt with "no intent" |
| `aep/src/aep/registry/views.py`, `snapshot.py`, `installer.py` | **As built.** `IntentView` gains `not_for`, `negative_examples`, `patterns`, `exclude_patterns` and `entities`; `EntityTypeView` and `RegistrySnapshot.entity_types_for(tenant_id)` are new. A gazetteer's file is not in the registry, so the installer stores its entries in the item's manifest as `spec.values` (the contract hash is unchanged); an item installed before this change has no entries and its gazetteer matches nothing until the pack is released again |
| `aep/src/aep/intent/calls.py`, `aep/src/aep/intent/text.py` | The `ModelCallContext` of a call on a request's behalf; `Folded`, a folded text that maps a span back to the original spelling (`raw`) |
| `aep/src/aep/models/fake.py`, `aep/src/aep/devtools/mock_llm.py`, `aep/src/aep/common/patterns.py` | `NO_INTENT_REPLY` and `is_intent_prompt`; the mock's default reply for the classifier prompt gains `language`; `CompiledPattern.finditer` and `PatternMatch.span(group)` |

### Specification notes

- Implement exactly the behaviour of 05 §3.2–§3.6.
- **Entities.**
  - Gazetteer matching: fold aliases at load; sort by length descending; match on word boundaries of the folded
    text; map the match back to the original span for `raw`.
  - Mentions: apply an entity type's `mentionPatterns` to the folded text; the group `value`, mapped back to
    the original-case span, is the mention. For a required `gazetteer` or `enum` entity with no match, a
    mention goes to `unresolved_mentions[name]`. For a `lookup` entity every mention goes there — this module
    never resolves a lookup.
  - Date expressions to support, in English: today; tomorrow; yesterday; this|next|last
    week|month|quarter|year; `Q1`–`Q4` with an optional year; `YYYY-MM-DD`. Return an ISO date or
    `{ "start": date, "end": date }`.
  - `many: true` on an intent's entity (08 §8.1): keep every distinct match in order of appearance, at most
    five; `value` is the list of normalised values and `raw` the matched spans joined with `, `.
  - Without `many`, an entity takes one value. One match, or several matches of the **same** value, give that
    value. Two or more **different** values give no value: put them in `ambiguous_mentions[name]` as
    `EntityOption(value, label = the matched span)` in order of appearance (05 §3.3). Routing then asks which
    one (row 6) with the code WP-2.4 already has for ambiguous lookups. This applies to `gazetteer`, `enum`
    and `regex` extractors; `number`, `quantity` and `date_expression` keep their first match, as before.
- **Rules.** Besides patterns, build a map from each folded positive example to its intent; a message whose
  folded text is a key matches that intent. An example claimed by two intents counts as two matches.
- **Example index.** Everything below about embedding, caching, the matrix and failure handling is
  implemented once in `EmbeddingIndex(profile, items: list[tuple[str, str]])` with
  `async build(gateway)` and `async nearest(text, k, gateway, ctx) -> list[tuple[key, text, score]] | None`;
  `ExampleIndex` composes it and maps keys back to `(intent_id, polarity)`. WP-6.5 reuses `EmbeddingIndex` for
  verified queries, so keep it free of anything intent-specific.
  - Keyed by `(tenant_id, registry_revision)`; keep the two most recent per tenant. Build under an
    `asyncio.Lock` per key so concurrent first requests embed once.
  - Embed with `ModelGateway.embed(texts, "embedding-default", ctx)` in batches of 96. For the build use a
    system `ModelCallContext` (tenant `_platform`, `purpose="embed"`, no request id; its row is stored under
    `_platform` by `UsageRecorder`, WP-2.2) inside its own
    `async with budget_scope(BudgetTracker.system()):`, so pack examples are never charged to the user whose
    request happened to trigger the build (the scope is a `ContextVar`: the request's tracker is restored on
    exit). For the query use the request's context with `purpose="intent"`.
  - Cache vectors in a process-wide dict keyed by `sha256(profile + "\n" + text)`; cap at 50 000 entries.
  - Store L2-normalised `float32` rows in one matrix; similarity is a matrix–vector product. `nearest()`
    returns the top `K_NEIGHBOURS` as `Neighbour(intent_id, polarity, text, score)` and the distinct intents of
    the positive neighbours in rank order.
  - Any failure to build or query → `nearest()` returns `None`, one warning log per minute, rebuild allowed
    after 60 seconds. Never raise into the request.
- **Model classifier.**
  - Candidates and prompt content as 05 §3.4. The JSON Schema is built per request with `intent_id` as an
    `enum` of candidate ids plus `"none"`.
  - Each returned entity span is re-extracted through the extractors; a span that fails, and every span of a
    `lookup` entity, goes to `unresolved_mentions`. Discard a span that is not a substring of the message
    (compare folded) — the model must copy, not paraphrase.
  - `standalone` and `parts` (05 §3.4). Truncate each text to 300 characters; drop a part whose text is empty
    after trimming; keep at most five parts; fewer than two parts means none. Set
    `IntentResult.standalone_text` only when the folded `standalone` differs from the folded message, and
    discard it when `TextGuard.check` answers `block`. Part texts are checked by routing when the parts are
    routed (WP-4.5), because a blocked part must be reported, not dropped. The prompt's definition of a separate request, with its "this is one request" examples, is
    part of the prompt file — copy the four kinds listed in 05 §3.4 and give two examples of each.
- **Compound hint.** Use `compound_hint` from WP-1.2 on the folded text; it never calls a model.
  `classify(..., allow_parts=True)` is the default; with `allow_parts=False` the hint is skipped, the
  conversation window is left out of the model's input, and any parts the model returns are dropped.
- **Composite.** The pseudo-code of 05 §3.5, including the compound hint, "settled", "unanimous", "degraded"
  and the fallback intent. Note the order: a fast-path result is computed first and returned at once unless
  the hint is true; with the hint true the model is asked, and if it returns fewer than two parts **the
  fast-path result is returned unchanged** except for `standalone_text` — the model's view of the intent is
  not used for a message the rules had settled. If the model is unavailable, the fast-path result is returned
  with `degraded = True`. `tenant.routing.*` comes from `ctx.tenant_settings` (WP-1.1). `T_HIGH` and `T_LOW` are constructor arguments
  (defaults 0.80 and 0.50): `aep.intent` may not import `aep.routing`, so the composition root passes the
  routing constants in once WP-2.4 defines them. `IntentResult.candidates` is empty — not a
  low-confidence guess — when nothing matched and no fallback applies.
- The fallback intent's usability check needs the caller's authorisation, which this module cannot see: the
  composite checks only that the intent is enabled, `strategy: single`, and its primary capability is a
  non-side-effecting `retrieval` or `agent`. Routing's ordinary authorisation check (row 5 of the decision
  table) does the rest.

### Tests

`aep/tests/unit/test_fold.py`: accented pairs (`"Zürich"`/`"zurich"`, `"Café"`/`"cafe"`), mixed case, width forms.

`aep/tests/unit/test_entities.py`: `test_many_keeps_every_match_in_order` (`"Q2 and Q3"` against a quarter
gazetteer → two values); `test_many_drops_repeats_and_caps_at_five`;
`test_two_different_values_for_single_entity_are_ambiguous` (`"weather in Hanoi and Da Nang"` → no value,
two options); `test_same_value_twice_is_one_value` (`"Hanoi, HN"`); `test_gazetteer_longest_alias_wins`; `test_gazetteer_word_boundary`
(`"hanoi"` does not match inside `"shanoiz"`); `test_raw_span_keeps_original_text`; `test_regex_named_group`;
`test_enum_alias`; `test_quantity_with_unit`; `test_unresolved_mention_recorded` (`"weather in Atlantis"`);
`test_lookup_mention_is_recorded_not_resolved`; `test_lookup_without_mention_patterns_records_nothing`.

`aep/tests/unit/test_dates.py`: a parametrised table of at least 16 expressions with a
fixed clock of 2026-12-06 in `Asia/Ho_Chi_Minh`, including quarter boundaries and week start on Monday.

`aep/tests/unit/test_rule_classifier.py`: `test_single_match_is_095`; `test_two_matches_are_060_each`;
`test_no_match_is_empty`; `test_exclude_pattern_vetoes`; `test_weather_sentence`;
`test_exact_example_matches_without_pattern`; `test_exact_example_ignores_case_and_accents`;
`test_intent_without_patterns_is_never_matched_by_pattern`.

`aep/tests/unit/test_embedding_index.py`: `test_nearest_ranks_shared_words_first`;
`test_keys_and_texts_round_trip`; `test_empty_index_returns_empty_list`.

`aep/tests/unit/test_example_index.py` (with `FakeModelGateway` returning `hash_embedding` vectors):
`test_nearest_returns_same_intent_for_paraphrase`; `test_negative_examples_are_indexed_with_polarity`;
`test_vectors_cached_across_revisions` (second build embeds only new texts);
`test_build_uses_system_context_not_request_budget`; `test_unavailable_gateway_returns_none_and_retries_later`;
`test_concurrent_first_requests_embed_once`.

`aep/tests/unit/test_model_classifier.py` (with `FakeModelGateway`): `test_schema_enum_is_candidate_ids_plus_none`;
`test_none_yields_no_candidates`; `test_entity_spans_are_renormalised`; `test_unnormalisable_span_becomes_unresolved`;
`test_span_not_in_message_is_discarded`; `test_at_most_15_candidates_sent`;
`test_prompt_contains_not_for_and_nearest_examples`; `test_falls_back_to_token_overlap_without_index`;
`test_parts_returned_when_two_or_more`; `test_single_part_means_no_parts`; `test_at_most_five_parts_kept`;
`test_part_text_truncated_to_300`; `test_standalone_set_only_when_it_differs`;
`test_blocked_standalone_is_discarded` (a `TextGuard` double answering `block`).

`aep/tests/unit/test_composite_classifier.py`: `test_no_model_call_when_rules_conclusive`;
`test_no_model_call_when_required_entity_not_mentioned` (the type has `mentionPatterns`, none matched);
`test_model_called_when_required_entity_type_has_no_mention_patterns`;
`test_model_called_when_rules_ambiguous`; `test_fast_accept_off_by_default`;
`test_fast_accept_when_enabled_and_unanimous`; `test_fast_accept_blocked_by_negative_neighbour`;
`test_degraded_uses_rules_then_unanimous_neighbours`; `test_degraded_flag_set`;
`test_rule_entities_win_over_model_entities`; `test_fallback_intent_used_when_nothing_matched`;
`test_fallback_ignored_when_unusable`; `test_fallback_never_applied_with_safety_flags`;
`test_hint_sends_a_rules_settled_message_to_the_model`;
`test_hinted_message_without_parts_keeps_the_rules_result` (the model names a different intent and no parts →
the rules' intent and entities are returned, `classifier == "rules"`, `standalone_text` from the model);
`test_hinted_message_with_parts_returns_them`;
`test_hinted_message_with_model_unavailable_is_degraded_rules_result`;
`test_allow_parts_false_skips_hint_and_drops_parts`.

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_fold.py tests/unit/test_entities.py tests/unit/test_dates.py \
  tests/unit/test_rule_classifier.py tests/unit/test_embedding_index.py tests/unit/test_example_index.py tests/unit/test_model_classifier.py \
  tests/unit/test_composite_classifier.py
```

### Out of scope

Routing, capability discovery, resolving `lookup` entities, pending-clarification handling (all WP-2.4); the
review queue (WP-7.5); a trained classifier.

### Pitfalls

- A model must never supply a normalised entity value directly; it supplies spans.
- Do not add a language-detection dependency. `language` is the request locale's primary subtag unless the model
  classifier ran and returned one.
- A request settled by a pattern or an exact example makes **no** model call and no embedding call — scenario
  T01 asserts `usage.model_calls == 0`. Embed the message only after the rule stage has failed to settle it.
  The one exception is a message that trips the compound hint; keep the hint as specified (three tokens each side)
  or every sentence with "and" in it will cost a model call.
- A part's text is a model's wording. Nothing in this work package may take an entity value from it; parts
  are classified from scratch by routing (WP-4.5), which also checks their values against the user's words.
- `hash_embedding` (the mock) is lexical: paraphrases with no shared words are *not* close. Unit tests that
  need "close" must share words; do not tune thresholds to the mock.
- Similarity thresholds are not portable between embedding models. Keep them in `intent/thresholds.py`, never
  inline.

---

## WP-2.4 — Capability discovery, execution-mode selection and clarification

**Goal.** Turn an `IntentResult` into a `RoutingDecision` with the deterministic decision table, resolve
entities that live in a system of record, and ask one targeted question when input is missing or ambiguous.
**Size.** L · **Depends on.** WP-2.3, **WP-3.1**
**Read first.** 02 §8.3–§8.7, §5.1 (`route_only`), §3.3 (`origin`); 05 §2.3 (the taint rules), §4 (including §4.5; of §4.6 only the outcome
"ask"); 08 §4, §8.1–§8.2.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/routing/thresholds.py` | `T_HIGH`, `T_LOW`, `MARGIN`, `DECISION_TABLE_VERSION` |
| `aep/src/aep/routing/discovery.py` | `discover(intent_result | invoke, ctx) -> list[CandidateCapability]` |
| `aep/src/aep/common/ports.py` | Add `EntityResolver`, `Resolved`, `Ambiguous`, `NotFound` (02 §8.6); create the file if WP-3.2 has not merged yet. The resolver takes a `LookupEntitySpec` (`aep/src/aep/common/entities.py`), not the registry's `EntityTypeSpec`: `common` may not import `registry` |
| `aep/src/aep/common/entities.py` | `match_rows(rows, raw, lookup_spec) -> Resolved \| Ambiguous \| NotFound` — the row-count table of 05 §4.5 as a pure function, used by the real resolver in WP-3.3 |
| `aep/src/aep/routing/entity_resolution.py` | `resolve_lookups(intent, intent_spec, resolver, ctx) -> IntentResult`; `NullEntityResolver` |
| `aep/src/aep/routing/plan_values.py` | `collect_plan_values(intent_spec, message_entities, user_turns) -> dict[str, EntityValue]` (05 §5.1) — pure given the extractors |
| `aep/tests/support/entities.py` | `FakeEntityResolver` |
| `aep/src/aep/routing/decision_table.py` | `select_execution_mode(signals) -> RoutingDecision` — pure |
| `aep/src/aep/routing/clarification.py` | Renders the question and options; reads and writes `PendingClarification` (defined in `aep/src/aep/common/routing_types.py` with `RoutingDecision`, `Clarification`, `CandidateCapability` and `PartRouting` by WP-2.1; `routing/decision_table.py` and the rest import them, and extend them there if 02 §8.3 or §8.5 needs more) |
| `aep/src/aep/routing/service.py` | `RoutingService.route(ctx, body, *, message, window) -> Routed` — the `Router` port of WP-2.1. `message` is the request's normalised text (`normalise_input`; `None` for an `invoke`); `window` is the conversation's `ConversationContext`, which never contains the message being handled |
| `aep/src/aep/locales/en.yaml` | Add (the file exists from WP-2.1) the keys `clarify.*` (including `clarify.ambiguous_entity` and `clarify.one_at_a_time`) and the remaining `refuse.*` (05 §4.3) |
| `aep/src/aep/runtime/service.py` | Wire the router; implement `clarify`, `refuse_or_escalate` and `route_only` outcomes |
| `aep/src/aep/runtime/container.py` | Pass `T_HIGH` and `T_LOW` to `CompositeClassifier`; register `NullEntityResolver` as the `EntityResolver` |
| `aep/tests/fixtures/routing_pack/` | A **manifest-only** test pack (declarative HTTP tools, no Python) with one capability per execution type, so every row of the decision table has a case before the real implementations exist: `rt.kb.search` (retrieval + a knowledge-source manifest), `rt.sales.read` and `rt.analytics.compare` under a `strategy: plan` intent, `rt.order.create` (workflow whose step `rt.order.submit` is tier R3) with a required `sku` entity, `rt.briefing.create` (agent), `rt.note.write` (one side-effecting tool, tier R2), and — for entity resolution — `rt.account.read` (read-only tool) under an intent with a required `customer` entity of the `lookup` type `rt.customer`, backed by the non-routable read-only `rt.customers.search`; plus `evaluations/datasets/routing.jsonl` with at least 28 cases. Two of the intents have no `patterns` at all, so the example and model paths are exercised. |

### Specification notes

- The decision table is an ordered list of `(name, predicate, build)` in the order of 02 §8.4. Encode the rows as
  data; do not write a chain of nested `if`s.
- Row 3's margin rule: ambiguous when `top1 − top2 < MARGIN` and `top1 < 0.95`. With one candidate, `top2 = 0`.
- **Plan intents.** For an accepted intent with `strategy = plan`, call `collect_plan_values` before the
  decision table: the message's entities, completed from the user messages among the turns the classifier was
  shown (most recent first; a value the message lacks, or further items of a `many` entity up to five) —
  never from an assistant turn. The result replaces the entities for the rest of the request. Row 6 also
  fires for `strategy = plan` when `RoutingSignals.required_entities_missing` is not empty: the routing
  service fills that list with the intent's `required` entities that still have no value — missing,
  unresolved or ambiguous — after that step and entity resolution. Row 12 is `strategy = plan` with planning
  enabled, nothing else: there are no complexity signals, and a request is never sent to the planner because
  of how it looked.
- **Several requests in one message.** `RoutingDecision` carries `parts` (02 §8.3). When the classifier
  returned two or more parts, this work package answers with the **one-at-a-time clarification** of 02 §8.7:
  `clarify`, template `clarify.one_at_a_time`, `options` = the part texts, `missing = []`, reason code
  `compound_request`, and **no** pending clarification — each option is a complete request. `parts` stays
  empty here (the parts are not routed yet). That is the platform's `ask` behaviour and the permanent
  fallback; WP-4.5 adds routing the parts, fills `parts` in both outcomes, and runs what can run. Until
  then nothing is silently dropped, which is the point.
- Policy pre-check (discovery step 4) asks the policy service about `capability.invoke` for each candidate
  with **`PolicyService.check`** (02 §12.5): the same input and rules as a decision, nothing stored, nothing
  audited — a candidate the user never named is not an access attempt. Build the resource with
  `capability_resource(view, enabled=…, reaches_outside=False)` (discovery has no tool to ask about its
  egress; the invoker and the gateway pass the real value). For a `workflow` capability, also check each
  step's capability and set `approval_required` if any step carries the obligation. Add `routing/discovery.py`
  to the allow-list of `tests/unit/test_policy_check_guard.py` — it is one of the modules that test's
  docstring names.
- **A refusal is a decision.** When row 5 refuses because no candidate is authorised, call
  `PolicyService.authorize` once, on the primary candidate, before answering: the refusal then has a stored
  decision and a `policy.evaluated` audit event behind it, with the request's id. Nothing else in routing
  stores a decision; a candidate that is selected is decided again, and recorded, by the invoker (WP-3.3).
- `invoke` requests: no classification. Unknown or non-discoverable capability → `404 capability.not_found`.
  Arguments failing the input schema → `422 request.invalid` with the validation errors. Then the table applies
  from row 5.
- **Entity resolution** (05 §4.5): between discovery and selection, only for an accepted intent with at least
  one authorised candidate. At most three lookups, run with `asyncio.gather`, each under
  `asyncio.timeout(2.0)` (a timeout counts as `NotFound(failed=True)`). A `NotFound` with `failed = True` adds
  `entity_lookup_failed` to the reason codes. Then recompute `missing_inputs`. This work package ships the
  port, `NullEntityResolver` and the pure `match_rows`; the resolver that really searches arrives in WP-3.3.
  Routing tests use a `FakeEntityResolver` scripted per `(entity type id, raw)`.
- **Ambiguous entities.** Row 6 of the decision table fires on `ambiguous_mentions` as on `missing_inputs`.
  Ask about one entity per turn — a missing input first, then an ambiguous one — and render
  `clarify.ambiguous_entity` with the option labels.
- Pending clarification (02 §8.5): on `clarify`, store it on the conversation, with `options` when the question
  offered choices. On the next message in that conversation: if unexpired, match the reply against the stored
  options (folded label, or a 1-based position such as `2`), then extract only the missing entity types; if
  all are filled, restore the stored intent and entities, merge, clear the pending state, and continue routing
  from discovery. Otherwise clear it and classify normally.
- **`$ctx.message`** (05 §4.1 step 3). When `discover` computes `missing_inputs`, a required string input named
  `question` of a retrieval capability — which has `question: $ctx.message` without declaring it — and any input
  whose `inputDefaults` entry is `$ctx.message` count as covered: the user is never asked what their question
  is. The value is the request's own cleaned text, not the classifier's `standalone_text`.
- **Wording the platform offered** (05 §2.3; 02 §3.3). Checked *after* the pending-clarification step above:
  a reply that matches a stored option continues the clarification exactly as before and is not touched by
  this rule. Otherwise, if the folded message equals one of `ConversationContext.offered` (WP-2.1) — a part
  of a compound request the previous turn deferred or asked about — the request inherits that turn's taint
  (source `conversation:<id>`) and `ctx.origin` becomes `"proposal"`: the sentence is a model's wording, and
  policy then confirms a write as it does for a proposal, even where the capability says
  `confirmation.mode: never` (WP-3.1 `test_proposal_origin_is_confirmed_even_with_mode_never`). The routing
  gains the reason code `offered_wording`. This work package writes `content_meta.offered` for the one-at-a-time clarification — the part texts,
  folded — and for no other clarification; WP-4.5 writes it for the parts it defers.
- **What routing decides is stored before anything runs** (05 §2.3). `RoutingService.route` returns, with
  the decision, the origin and the taint the request now has — changed by the rule above, or by a
  stand-alone wording or parts written from a tainted window (WP-2.3) — as `Routed`, and the request handler
  writes `origin` and `initial_taint` to the `requests` row in the transaction that stores `routing` (the
  pending clarification to keep or drop, and the audit event `routing.decided`, go in the same one). A context
  rebuilt on the durable path reads them from there.
- **Fallback intent.** When `IntentResult.fallback` is true, append `fallback_intent` to the reason codes. No
  other special handling: the fallback is routed like any accepted intent, so an unauthorised caller is refused
  by row 5.
- `route_only`: return after routing with `status = completed` and no `output`.
- The routing fixture pack exists because the sample pack gains each capability only in the work package that
  implements it (sales in WP-4.3, the agent in WP-4.4, procurement in WP-5.3, knowledge in WP-6.1 and WP-6.2).
  Routing needs none of them to *run* — only their manifests — so it is tested against manifests alone.
- Until WP-3.3 provides an executor, a routed-and-executable request that is not `route_only` ends `failed` with
  `internal.error` and the message "execution is not available in this build". State this in the report; it
  disappears with WP-3.3.
- Refusal text never names a capability the caller cannot use. The "unsupported" text lists up to five titles
  from the caller's own discovery list.
- **As built** (decisions the text above left open).
  - `plan_only` stops where `route_only` does until the planner builds plans (WP-4.3). A `clarify` decision is
    answered `waiting_input` and a refusal `refused` even under `route_only`: the question or the refusal *is*
    the routing outcome, and the clarification is stored so a reply can be tried.
  - The blocking safety flag of row 1 is `blocked` (`aep/src/aep/routing/thresholds.py`); WP-6.4's guard sets it.
    `suspected_injection` is advisory and never blocks.
  - A refusal by row 4 or 5 answers without the intent that matched and the values taken for it
    (`aep/src/aep/runtime/results.py`); the stored decision keeps them.
  - Options for an enum or short gazetteer (at most eight values) are offered alphabetically by label: the
    registry stores the values in a JSON object whose key order is the database's, and "the second option" must
    mean one thing.
  - `aep/src/aep/registry/rules/contracts.py`, rule C7, now treats a retrieval capability's `question` as
    covered, as 08 §4.1 and §12 say and the routing fixture pack needs; the implementation had left it out.
  - The views gained what routing reads from the stored manifest: `CapabilityView.input_defaults` and
    `.channels`, `EntityTypeView.lookup`, and a new `WorkflowView` (`RegistrySnapshot.workflow(id, major)`).

### Tests

`aep/tests/unit/test_decision_table.py` — one parametrised case per row of 02 §8.4, plus boundaries:
confidence exactly `T_LOW` and `T_HIGH`; margin exactly `MARGIN`; top-1 at 0.95 with a close top-2;
`planning_enabled = false`; all candidates unauthorised; one authorised among several; a plan intent with and
without `required_entities_missing`.
Also `test_selection_is_pure` (no I/O — the function is called with plain data and no fixtures).

`aep/tests/unit/test_match_rows.py`: `test_single_row_resolves`; `test_exact_folded_label_wins_over_other_rows`
(rows `Acme`, `Acme Holdings` for the mention `acme`); `test_two_to_max_options_is_ambiguous`;
`test_more_than_max_options_is_not_found`; `test_no_rows_is_not_found`; `test_row_missing_a_field_is_skipped`;
`test_at_most_20_rows_read`.

`aep/tests/unit/test_discovery.py`: `test_missing_inputs_computed_from_schema_entities_and_defaults`;
`test_input_defaults_from_context`; `test_internal_capability_never_discovered`;
`test_disabled_for_tenant_excluded`; `test_channel_restriction`; `test_workflow_capability_reports_step_approval`.

`aep/tests/integration/test_routing.py` (`registry_with(sample_pack)` for the weather cases and
`registry_with(routing_pack)` for the rest — never both at once, so their intents cannot collide —
`StaticPolicyDecisionPoint`,
`FakeModelGateway`):

| Case | Asserts |
|---|---|
| `test_route_weather_direct_tool` | "What is the weather in Hanoi today?" → `direct_tool`, `weather.current.read`, `planner_required = false`, zero model calls |
| `test_route_knowledge_question` | → `retrieval` |
| `test_route_single_side_effecting_tool_is_governed` | `rt.note.write` → `workflow`, reason `governed_action` (row 8) |
| `test_route_agent_capability` | → `single_agent` |
| `test_route_comparison_needs_planning` | → `planned_multi_step`, `planner_required = true`, reason `plan_intent` |
| `test_plan_intent_with_missing_required_entity_clarifies` | A plan intent whose required entity has no value → `clarify`, `missing` names it; `planner_required = false` |
| `test_plan_values_completed_from_earlier_user_turns` | History: user "Compare sales for Q2 and Q3"; message "and against Q1?" → `entities.periods.value` holds all three quarters, this message's first; a quarter that only an assistant turn mentioned is not collected |
| `test_two_values_for_single_entity_asks_which` | "weather in Hanoi and Da Nang" → `clarify` with the two options; the reply "Da Nang" completes routing |
| `test_message_with_parts_asks_one_at_a_time` | The model returns two parts → `clarify`, `options` are the two part texts, reason `compound_request`; no pending clarification is stored; zero tool calls |
| `test_option_sent_back_routes_as_a_normal_request` | After the one-at-a-time clarification above (the two part texts are in the assistant message's `content_meta.offered`): the first part's text as the next message → routed as a single request, reason code `offered_wording`; when the previous turn was tainted the request starts with that taint; `requests.origin` is `proposal` and `requests.initial_taint` holds the taint — both read back from the row |
| `test_entity_option_reply_is_not_offered_wording` | After "weather in Hanoi and Da Nang" → `clarify`, the reply "Da Nang" continues the pending clarification: origin stays `text`, no reason code `offered_wording` |
| `test_retrieval_question_is_filled_from_the_message` | `rt.kb.search` has no `question` entity or default in its manifest → routed to `retrieval`, no clarification, `missing_inputs` empty |
| `test_route_purchase_order_missing_sku_clarifies` | → `clarify`, `missing = ["sku"]`, capability set |
| `test_clarification_follow_up_completes_routing` | Second message `"SKU-1042"` → `workflow`, `approval_required = true` |
| `test_expired_clarification_is_ignored` | |
| `test_unresolved_location_clarifies_with_options` | T06 routing half |
| `test_unknown_domain_refused` | T04 routing half: `capability.not_found`; text lists only real capabilities |
| `test_unauthorised_capability_refused_without_naming_it` | The refusal text does not name it; exactly one row of `runtime.policy_decisions` for the request (`capability.invoke`, `allow = false`, the primary candidate) and its `policy.evaluated` event |
| `test_routing_checks_store_no_decision` | A routed request (`route_only`) with three candidates leaves no row in `runtime.policy_decisions` and no `policy.evaluated` event; its `requests.routing` holds `authorized` and `deny_reasons` per candidate |
| `test_ambiguous_intent_asks_which` | Model returns two candidates 0.55 and 0.50 |
| `test_invoke_unknown_capability_404`, `test_invoke_invalid_arguments_422` | |
| `test_routing_is_persisted_and_audited` | `requests.routing`, audit `routing.decided` |
| `test_intent_without_patterns_routes_by_example` | An exact example of a pattern-less intent → routed, zero model calls |
| `test_lookup_entity_resolved` | `"account summary for Acme"`; resolver returns one row → `direct_tool`; `entities.customer` has `value` and `label` |
| `test_lookup_ambiguous_asks_with_options` | Two rows, neither an exact label → `clarify`, `options` are the labels, pending clarification stores the values |
| `test_ambiguous_reply_by_label_or_position_completes_routing` | Reply `"Acme Holdings"` and, in a second run, `"2"` → routed; the resolver is **not** called again |
| `test_lookup_not_found_clarifies_quoting_the_mention` | |
| `test_lookup_failure_is_not_found_with_reason_code` | Resolver returns `NotFound(failed=True)` → `clarify`, reason codes include `entity_lookup_failed` |
| `test_lookup_timeout_is_not_found` | A resolver that sleeps 3 s |
| `test_at_most_three_lookups_per_request` | |
| `test_no_lookup_when_intent_not_accepted` | Ambiguous intent → the resolver is never called |
| `test_fallback_intent_reason_code` | Tenant setting names `rt.kb_question`; an unmatched sentence → `retrieval`, reason codes include `fallback_intent` |

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_decision_table.py tests/unit/test_discovery.py \
  tests/unit/test_match_rows.py tests/integration/test_routing.py
AEP_ENV=dev uv run aep registry validate tests/fixtures/routing_pack
make aep-up
curl -fsS -X POST localhost:8100/v1/requests -H "Authorization: Bearer $(make -s aep-token USER=alice)" \
  -H 'Content-Type: application/json' \
  -d '{"input":{"text":"What is the weather in Hanoi today?"},"options":{"route_only":true}}' \
  | python -m json.tool
# routing.execution_mode == "direct_tool", routing.planner_required == false
```

### Out of scope

Executing anything; the planner; the evaluation runner (the dataset is created here, the runner in WP-7.2).

### Pitfalls

- Confidence and the number of steps are separate things. Do not send a low-confidence request to the planner,
  and do not send any request to it that is not a declared plan intent.
- The decision function must stay pure; do the policy calls in discovery, before it.
