# M1 — Identity, Tenant Context, Registry, Contracts

**Outcome.** Requests are authenticated and carry a trustworthy tenant. Packs are validated, installed and
versioned. A sample tool is registered from a manifest and discoverable only by tenants and users entitled to it.

**Exit criteria** (specification, milestone 1):

- A tenant discovers only capabilities enabled for that tenant and subject — `test_discovery_is_tenant_and_subject_scoped`.
- Invalid manifests and incompatible tool schemas are rejected — one test per validation rule.
- A role counts only in the tenant that granted it, platform-wide actions belong to the operator tenant, and a
  tenant's administrator cannot grant beyond a ceiling or, where it matters, alone —
  `test_tenant_scoped_identity.py`, `test_two_planes.py`, `test_administration.py` (scenarios S64–S68, S72).

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-1.1 — Authentication and the request principal

**Goal.** Verify bearer tokens, resolve the tenant, and give every handler a `Principal` and a `RequestContext`
whose roles, groups and attributes were granted by that tenant and by no other.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-0.3
**Read first.** 04 §2.2, §3.1–§3.3, §3.7 (the lock and the subject record), §3.8; 02 §3.1–§3.4, §5 (headers), §5.8,
§19 (the start-up refusals), §21.4, §21.5; 05 §2.1; [ADR-011](../decisions/ADR-011-identity-and-delegation.md);
[ADR-024](../decisions/ADR-024-identity-administration-isolation.md) (decisions 1–5).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `pyjwt[crypto]`, `httpx` (runtime) |
| `aep/src/aep/auth/jwks.py` | `KeySetProvider` protocol; `HttpJwksProvider` (fetch, cache 10 minutes, at most one forced refetch per 30 seconds); `StaticJwksProvider` |
| `aep/src/aep/auth/verifier.py` | `TokenVerifier.verify(token) -> VerifiedClaims` — the six cryptographic and claim checks of 04 §3.1. Check 7 (the calling client) is `classify`, below |
| `aep/src/aep/auth/service_clients.py` | `ServiceClientRegistry.lookup(client_id) -> ServiceClient \| None` over `control.service_clients`, cached for `AEP_SUBJECT_LOCK_CACHE_S` (02 §21.5); `classify(claims) -> Literal["user", "service"]` raising `auth.invalid_token` for a client that is neither allowed nor registered |
| `aep/src/aep/auth/tenant.py` | `TenantResolver.resolve(claims, kind) -> str` — 04 §3.2: from the organization claim for a person, from the registration for a machine; the tenant must exist, be `active`, and have a residency this cell satisfies |
| `aep/src/aep/common/settings.py` | Add `effective_content_capture(platform: str, tenant: str) -> str` — the lower of the platform ceiling `AEP_CONTENT_CAPTURE` and the tenant's `content_capture` on the order `metadata_only < reference < full`. WP-1.5's tightening check for `content_capture` and WP-7.1's `capture_level(ctx)` both call it; nobody else compares the two values |
| `aep/src/aep/auth/tenant_settings.py` | `TenantSettingsCache(repository, clock)` — the one tenant cache of 02 §3.3 and §21.3: `get(tenant_id) -> TenantSettings` reads `control.tenants.settings` once and serves it for at most 60 s (the injected `Clock`, so a test moves the clock); `invalidate(tenant_id)` drops it in this process. WP-1.5 calls `invalidate` on a settings change; later work packages read `ctx.tenant_settings`, never the repository |
| `aep/src/aep/auth/principal.py` | `build_principal(claims, tenant_id, kind) -> Principal`; `subject_ref(tenant_id, subject_id)`; `group_attributes(groups, mapping) -> dict[str, str]` |
| `aep/src/aep/auth/locks.py` | `LockCheck` (02 §21.4). `is_locked(tenant_id, subject_id) -> bool` for the request path: the tenant's active locks in an in-process cache, refreshed every `AEP_SUBJECT_LOCK_CACHE_S`; a failed refresh keeps the last set, for at most ten times the cache time; with no last set, or one older than that, it raises `auth.unavailable`. `is_locked_now(conn, tenant_id, subject_id) -> bool` for the durable path: one indexed read of `control.subject_locks`, no cache; `is_service_disabled_now(conn, client_id) -> bool`, the same for a service subject's client — one indexed read of `control.service_clients.status`, no cache (02 §21.4 requires both read paths of the durable check). `invalidate(tenant_id)` for whoever writes a lock in this process |
| `aep/src/aep/auth/subjects.py` | `SubjectRegistry.seen(principal)` (02 §21.4): upsert into `runtime.subjects` when roles, groups or attributes changed, else at most once per `AEP_SUBJECT_SEEN_INTERVAL_S` per process — an in-process map, no Valkey (the cache module arrives in WP-2.1 and is not needed here); never raises to the caller |
| `aep/src/aep/common/settings.py` | The variables `AEP_AUTH_ROLES_SOURCE`, `AEP_AUTH_GROUP_ATTRIBUTES`, `AEP_AUTH_ALLOWED_CLIENTS`, `AEP_OPERATOR_TENANT`, `AEP_ADMIN_MAX_AUTH_AGE_S`, `AEP_SUBJECT_LOCK_CACHE_S`, `AEP_SUBJECT_SEEN_INTERVAL_S`, `AEP_CELL_ID`, `AEP_CELL_REGION` already exist (WP-0.1 created every variable of 02 §19); add their start-up refusals of 02 §19 to `validate_for_env()` |
| `aep/src/aep/auth/context.py` | A `ContextVar` holding the raw token as `SecretStr`; `current_token()` |
| `aep/src/aep/common/types.py` | Add `Principal`, `PrincipalSnapshot` (with `client_id`, which a resumed step of a service's request needs), `RequestContext` (02 §3.1–§3.3, including `tenant_settings: TenantSettings`) and `TenantSettings` (02 §3.4) — every key of the document with its default, `access.broad_principals` and `budget.max_concurrent_workflows` among them; work packages that own a key use it from here |
| `aep/src/aep/api/deps.py` | `get_principal`, `get_ctx` FastAPI dependencies — the seven steps of 05 §2.1, with `ctx.tenant_settings` from `TenantSettingsCache.get`; `require_recent_sign_in` (a person's `auth_time` present and within `AEP_ADMIN_MAX_AUTH_AGE_S`, else `auth.step_up_required` with the RFC 9470 challenge — a missing `auth_time` is too old; a service subject passes — what a machine may do is decided by policy); `require_own_tenant(path_tenant_id)` (`404` unless it equals the caller's tenant) |
| `aep/src/aep/auth/denials.py` | `DenialAuditor`: the `auth.denied` events, recorded in the request without I/O and written after the response by one writer the application's lifespan starts; repeats folded per (trail, reason, subject) for 60 s into one event with `details.count`, at most ~1,000 live keys (02 §16.2, 04 §11) |
| `aep/src/aep/api/middleware.py` | Correlation, with the one access line (path without the query string); 64 KiB body limit counted on the bytes received, `Content-Length` ASCII digits only |
| `aep/src/aep/api/routers/me.py` | `GET /v1/me` |
| `aep/src/aep/runtime/container.py` | `Container` and `build_container(settings)`; holds the verifier, resolver, `TenantSettingsCache`, engines, clock. It owns the `Engines` (WP-0.3), built once at start-up and disposed on shutdown, and the readiness check uses them: they replace the `Engines` that WP-0.3's `/v1/health/ready` builds lazily on `app.state` |
| `aep/tests/support/tokens.py` | `TokenFactory`: one RSA key per test session, `mint(user="alice", org=None, **overrides)`, presets for the nine development users (`olga` among them) with the claim shape of 04 §2.2 — roles and groups **inside** the organization entry, nothing at the top; `heidi` takes `org="acme"` or `org="globex"`; `mint_service(client_id="kb-sync-acme", roles=("knowledge_publisher",))`; `jwks()` |
| `aep/tests/support/context.py` | `make_ctx(user="alice", origin="invoke", tenant_settings=None)` — a context built without HTTP stands for a structured call, so a write under test is not asked for a confirmation it cannot give; tests of the confirmation rule pass `origin="text"`; `tenant_settings` defaults to `TenantSettings()` and a test passes a modified copy to change one key |
| `aep/tests/conftest.py` (extended) | The `client` fixture: an `httpx.AsyncClient` over `create_app(container)` (ASGI transport, no network) whose container uses the integration database and `StaticJwksProvider(TokenFactory.jwks())`; `client.get("/v1/me", headers=token_headers("alice"))` style helpers `token_headers(user, org=None, **overrides)`. The fixture runs the application's lifespan around each test (`async with app.router.lifespan_context(app)`): an ASGI transport sends no lifespan events, and from WP-3.3 on the lifespan holds the task group every inline run starts in. Every HTTP test of every later work package uses it |

### Specification notes

- **`TenantSettings` keys that deep dive 08 adds** (02 §3.4), each with its default and range as a validated
  field: `quality.review_enabled` (false), `quality.review_target_per_week` (30, 0–500),
  `quality.double_review_share` (0.0, 0–0.5), `quality.online_evaluation` (`off | code | judges`, default
  `code`), `quality.online_judge_budget_usd_per_day` (5.0, 0–1000); `retention.captured_content_days` (14, 1–30);
  and `content_capture`, now `metadata_only | reference | full` (default `metadata_only`; a tenant's value is
  never above the platform ceiling `AEP_CONTENT_CAPTURE`, 02 §3.4 — this work package validates the three
  values, and the capture that reads them is WP-7.1). A document that holds none of these keys loads with the defaults.
- Use `jwt.decode(token, key, algorithms=settings.auth_algorithms, audience=…, issuer=…,
  options={"require": ["exp", "iat", "sub", "iss", "aud"], "verify_exp": False, "verify_iat": False,
  "verify_nbf": False})`, and make the time checks of 04 §3.1 check 5 — `exp`, `iat`, `nbf` with
  `AEP_AUTH_LEEWAY_SECONDS` — from the injected `Clock`: PyJWT reads the system clock, which a test cannot move
  (plan rule 13). Read the header first to select the key by `kid`. Reject a missing `kid`.
- Never derive the algorithm from the token. Never accept `HS*` — an RS public key used as an HMAC secret is the
  classic confusion attack, and the allow-list is what stops it.
- **Which kind of token** is decided by which list its `azp` is on, never by the token's shape (02 §21.5):
  in `AEP_AUTH_ALLOWED_CLIENTS` → a person, whatever other claims it carries; a row of
  `control.service_clients` → a machine, and then the token must be the client's own — a `client_id` claim
  equal to `azp` — or it is refused (a person's token obtained through that client). On neither list, or on
  a service client's token without that claim: `auth.invalid_token` — the same body as every other
  authentication failure, reason code `client_not_allowed` in the audit event. (Whether a service-account
  token carries `preferred_username` depends on the client's scopes — the development realm's `kb-sync-acme`
  token does not — so its presence or absence proves nothing.) `ServiceClientRegistry` caches a row, an
  absent one included, for `AEP_SUBJECT_LOCK_CACHE_S`.
- **A person's roles and groups** (`AEP_AUTH_ROLES_SOURCE=organization`): take the value of the organization
  claim for the resolved tenant. If it is an object, `roles` are its `realm_access.roles` and `groups` its
  `groups`; missing keys, a non-object value, or the array form of the claim give empty sets. **Do not fall
  back** to `roles`, `realm_access` or any other claim at the top of the token: those are the same in every
  organization the person belongs to, and reading them is the defect this work package exists to prevent.
- **A person's attributes.** `group_attributes(groups, mapping)` with `mapping` parsed from
  `AEP_AUTH_GROUP_ATTRIBUTES` (`team=/teams,…`): for each name, the groups whose path is exactly
  `<prefix>/<one segment>`; exactly one → the attribute is that segment; none or several → the attribute is
  absent. Nested groups under the prefix (`/teams/a/b`) do not count.
- **`AEP_AUTH_ROLES_SOURCE=claim`.** Roles from `AEP_AUTH_ROLES_CLAIM`, attributes from the string-valued
  claims in `AEP_AUTH_ATTRIBUTE_CLAIMS`, groups empty. For an identity provider whose tokens are scoped to
  one tenant; never the default.
- **A machine.** Tenant from the registry row. If the token carries an organization claim, its single key
  must equal that tenant, else `auth.tenant_unresolved`. Roles from `AEP_AUTH_ROLES_CLAIM`; no groups, no
  attributes; `principals()` starts with `service:<client id>`. A `disabled` row → `auth.subject_locked`.
- **The lock.** After the tenant is resolved and before anything else runs: `LockCheck.is_locked` →
  `403 auth.subject_locked`, audit `auth.denied` with reason `subject_locked`. `LockCheck` loads
  `select subject_id from control.subject_locks where lifted_at is null` in a tenant session, per tenant,
  and keeps it for `AEP_SUBJECT_LOCK_CACHE_S`. When the reload fails it logs, keeps what it has and retries
  on the next call: a database error must never empty the set — but what it keeps is trusted for at most ten
  times the cache time, after which the request is refused `503 auth.unavailable` until a reload succeeds.
  When it has nothing to keep — the first load for this tenant in this process failed — the request is
  refused with `503 auth.unavailable`: no list is not an empty list. The cache takes its time from the injected `Clock`, so a test moves the clock instead
  of sleeping, and whoever writes a lock in the same process calls `invalidate` (WP-1.5).
- **Seen.** `SubjectRegistry.seen` runs after the handler, in a background task bound to the request's task
  group (no bare `create_task`), inside its own tenant session. It compares a hash of
  (roles, groups, attributes) with the one it last wrote for (tenant, subject), held in a bounded
  in-process map with the time of the write; equal and younger than the interval → nothing. Any exception
  is logged and swallowed.
- **The cell.** A tenant whose `data_residency` is neither `any` nor `AEP_CELL_REGION` →
  `auth.tenant_unresolved` and an ERROR log line (04 §3.2 step 5).
- `auth_time` is the integer claim of that name converted to a UTC `datetime`, `None` when absent or not an
  integer — never defaulted to `iat` or to now. An approval decision that needs a recent sign-in treats `None`
  as too old (02 §13.3 rule 7), so a missing claim fails closed. `TokenFactory.mint` sets `auth_time` to the
  factory clock's now unless overridden (`auth_time=None` omits the claim); unit tests:
  `test_auth_time_parsed`, `test_auth_time_absent_is_none`, `test_auth_time_not_taken_from_iat`.
- `email_verified` is the boolean claim of that name, `False` when absent or not a boolean. `principals()`
  includes `email:<lower-cased email>` only when `email` is set **and** `email_verified` is true (02 §3.1) —
  documents synchronised from other systems name readers by address, and an address nobody verified must not
  open them (04 §9.8, scenario S37).
- `permissions` stays empty in this work package (filled by WP-1.3).
- Every authentication failure: `401 auth.invalid_token` (or `auth.missing_token`), identical body regardless of
  cause, plus an `auth.denied` audit event under tenant `_platform` — written with `AuditEmitter.emit_platform`
  (WP-0.3: the request has no tenant, so the event has its own transaction) — whose details carry the failure
  *reason code* (`bad_signature`, `expired`, `wrong_audience`, …) but never the token. A failure to write the
  event is logged and never changes the `401`. The audit reason is the specific cause; the counter
  `aep_auth_denied_total{reason}` (02 §17.3) uses the coarser metric vocabulary: every token-verification
  cause and a missing token count as `invalid_token`, and `client_not_allowed`, `tenant_unresolved`,
  `tenant_suspended`, `subject_locked` and `step_up_required` count as themselves.
- Tenant failures are `403`: `auth.tenant_unresolved` or `auth.tenant_suspended`.
- `get_ctx` builds the `RequestContext`: registry revision `0` and policy revision `"bootstrap"` until WP-1.3
  and WP-3.1 supply real ones; `tenant_settings` from `TenantSettingsCache.get(tenant_id)`; budget = platform
  defaults ∧ `tenant_settings`.

### Tests

`aep/tests/unit/test_token_verifier.py` — each mints a valid token and breaks one property:
`test_valid_token`; `test_bad_signature`; `test_wrong_issuer`; `test_wrong_audience`; `test_expired`;
`test_issued_in_future`; `test_missing_sub`; `test_alg_none_rejected`; `test_hs256_rejected`;
`test_missing_kid_rejected`; `test_unknown_kid_triggers_one_refetch`; `test_refetch_is_rate_limited`;
`test_leeway_applied`.

`aep/tests/unit/test_principal.py`: `test_principals_order`; `test_email_principal_only_when_verified`;
`test_email_principal_is_lower_cased`; `test_email_verified_non_boolean_is_false`;
`test_roles_and_groups_come_from_the_tenants_entry`; `test_top_level_roles_claim_is_ignored`;
`test_top_level_realm_access_is_ignored`; `test_top_level_team_claim_is_ignored`;
`test_array_form_of_the_claim_gives_no_roles`; `test_other_organizations_entry_is_never_read`;
`test_team_from_single_group_under_prefix`; `test_no_team_when_in_two_team_groups`;
`test_nested_group_under_prefix_does_not_count`; `test_claim_mode_reads_top_level` ;
`test_service_principal_starts_with_service_prefix`; `test_service_has_no_groups_or_attributes`.

`aep/tests/unit/test_tenant_resolver.py` (S02): `test_object_claim`; `test_array_claim`; `test_string_claim`;
`test_no_organization`; `test_two_organizations`; `test_platform_alias_rejected`; `test_invalid_alias_pattern`;
`test_unknown_tenant`; `test_suspended_tenant`; `test_provisioning_offboarding_and_purged_serve_nobody`;
`test_residency_the_cell_cannot_hold`; `test_service_tenant_comes_from_registry`;
`test_service_organization_claim_must_match_registry`.

`aep/tests/unit/test_locks.py`: `test_locked_subject`; `test_lifted_lock_is_not_a_lock`;
`test_refresh_failure_keeps_last_set`; `test_first_load_failure_refuses_with_503`;
`test_cache_expires_after_interval` (the clock is advanced); `test_invalidate_is_seen_at_once`;
`test_is_locked_now_reads_the_table_not_the_cache`; `test_is_service_disabled_now_reads_the_table_not_the_cache`;
`test_locks_are_per_tenant`.

`aep/tests/unit/test_tenant_settings_cache.py`: `test_second_get_within_60_seconds_does_not_read`;
`test_get_after_60_seconds_reads_again` (the clock is advanced); `test_invalidate_drops_one_tenant_only`;
`test_get_returns_defaults_for_a_tenant_with_empty_settings`.

`aep/tests/unit/test_tenant_settings_model.py`: `test_quality_defaults` (every `quality.*` key and
`retention.captured_content_days` at the default of 02 §3.4); `test_quality_ranges` (`review_target_per_week`
501, `double_review_share` 0.6, `online_judge_budget_usd_per_day` 1001, `captured_content_days` 0 and 31 are each
a validation error; the bounds themselves load); `test_online_evaluation_takes_three_values` (`off`, `code`,
`judges` load; `sometimes` is an error); `test_effective_content_capture_is_the_lower_of_the_two` (all nine pairs of platform × tenant value, each giving the lower on the order above), `test_content_capture_takes_three_values` (`metadata_only`, `reference`,
`full` load; `partial` is an error).

`aep/tests/unit/test_settings.py` (extend): one case per start-up refusal of 02 §19 that this work package adds —
`…_empty_allowed_clients`; `…_dev_cli_client`;
`…_unset_operator_tenant` (and `test_dev_defaults_operator_tenant_to_acme`); `…_cell_region_any`.

`aep/tests/integration/test_subjects_seen.py`: `test_first_request_creates_record`;
`test_role_change_rewrites_at_once`; `test_unchanged_within_interval_is_not_rewritten`;
`test_failure_does_not_fail_the_request`; `test_record_is_tenant_scoped`.

`aep/tests/security/test_authn.py` (through HTTP, using the `client` fixture, scenarios S01–S03): `test_no_token_is_401`;
`test_failure_bodies_are_identical`; `test_tenant_header_is_ignored`; `test_tenant_in_body_is_ignored`;
`test_auth_denied_is_audited_without_token`; `test_me_returns_principal`.

`aep/tests/security/test_tenant_scoped_identity.py` (S64, S65, part of S69):
`test_s64_member_of_two_organizations_has_only_this_tenants_roles` (a token for `acme` minted for `heidi`,
then the same token with `roles: ["hr_staff"]` and `team: "late_stage"` added at the top — `/v1/me` is
identical for both); `test_s65_unlisted_azp_is_401`; `test_s65_unregistered_service_client_is_401`;
`test_s65_service_client_resolves_without_organization_claim`;
`test_s65_service_organization_mismatch_is_403`; `test_s65_disabled_service_client_is_locked`;
`test_s65_user_token_through_a_service_client_is_401` (a token with `azp = kb-sync-acme` and no `client_id`
claim); `test_person_token_carrying_client_id_is_still_a_person` (`azp = aep-portal` with a `client_id`
claim added → served as a user: the list decides); `test_locked_subject_is_403_on_every_endpoint`
(parametrised over the routers that exist; later work packages add theirs to the list);
`test_require_recent_sign_in` (old `auth_time`, missing `auth_time`, a service subject);
`test_require_own_tenant_is_404`.

### Acceptance

```bash
cd aep && AEP_TEST_ADMIN_DB_URL=postgresql://aep_admin:aep_admin@localhost:5440/aep_test \
  uv run pytest -m "unit or integration or security" tests/unit/test_token_verifier.py \
  tests/unit/test_tenant_resolver.py tests/unit/test_principal.py tests/unit/test_locks.py \
  tests/unit/test_settings.py tests/integration/test_subjects_seen.py \
  tests/security/test_authn.py tests/security/test_tenant_scoped_identity.py
make aep-up && curl -fsS -H "Authorization: Bearer $(make -s aep-token USER=alice)" localhost:8100/v1/me
# {"subject_id":"…","tenant_id":"acme","username":"alice","roles":[…],"permissions":[], "tenant":{…}, …}
```

Without `AEP_TEST_ADMIN_DB_URL` the database tests of that list use the Compose stack's superuser, the default
`make aep-test-int` supplies (WP-0.3); with the stack down they fail — a database test never skips.

### As built

Decisions a later work package must know:

- **Reason codes** of `auth.denied` (`details.reason`): `missing_token`, `malformed`, `bad_algorithm`,
  `bad_header` (`jku`, `x5u`, `jwk`, `x5c`, `crit`, `b64`), `missing_kid`, `unknown_kid`, `bad_signature`,
  `wrong_issuer`, `wrong_audience`, `missing_claim`, `bad_claim`, `expired`, `issued_in_future`,
  `not_yet_valid`, `missing_sub`, `wrong_token_type`, `client_not_allowed`, `tenant_unresolved`,
  `tenant_suspended`, `subject_locked`. A verifier failure is
  `PlatformError("auth.invalid_token", details={"reason": …})`; `details` never reaches a response body.
- **Canonical tokens only**: three non-empty base64url segments, no `=` anywhere, nothing around them — else
  `malformed`, before anything is decoded. **Time claims** (`exp`, `iat`, `nbf`, `auth_time`) must be finite
  numbers within 0 … 253402300799 (the last second a `datetime` holds), else `bad_claim`;
  `claims_from_payload` raises nothing but that refusal.
- **`503 auth.unavailable`** (category `unavailable`, retryable, `Retry-After: 5`, message "The platform
  cannot verify identity right now.") when authentication cannot reach a dependency and has nothing fresh
  cached: `details.dependency` is `keys` (no usable key set: never loaded or older than 10 minutes, and the
  fetch fails), `clients` (`ServiceClientLoader` fails), `tenant` (`TenantReader` fails), `locks` (the first
  load of a tenant's locks fails, or the last set is older than `MAX_STALENESS_FACTOR` (10) × the cache time).
  The error handler counts it as `aep_auth_unavailable_total{dependency}` and logs it at ERROR with the
  dependency only; it is not a denial: not in `aep_auth_denied_total`, never audited. An unknown `kid` while a
  fresh key set is cached stays `401 unknown_kid`, even when the refetch fails.
- **Where and when a denial is audited**: `deps._deny` counts it, logs `auth.denied` with the reason and the
  request id, and hands it to `container.denials` (`aep.auth.denials.DenialAuditor`) — no I/O in the request.
  One writer task, started in the application's lifespan task group (`DenialAuditor.start(group)`), writes the
  events after the response: the first per (trail, reason, subject id or none) at once with
  `details.count = 1`, the repeats of the next 60 s folded into one event with their count — written when the
  window closes (checked every second against the injected clock) or by `close()` at shutdown. At most
  `MAX_LIVE_KEYS` (1,000) keys with a subject are open; beyond that a denial folds into its (trail, reason)
  key. The trail is `_platform` (`AuditEmitter.emit_platform`) — except `subject_locked`, written in the
  tenant's own session. Before the token is verified the actor is the platform alone and `subject_id` is
  empty; afterwards it is the caller (a machine by its client id). Tests that read the rows call the
  `audit_written` fixture first (it drains the writer).
- **The token type** (04 §3.1 check 6): Keycloak's `typ: Bearer` claim, or the RFC 9068 header `at+jwt`.
  WP-5.4's transaction tokens (`typ: txntoken+jwt`) are refused by this verifier by construction.
- **A client on both lists** (allowed clients and `control.service_clients`) is refused, `client_not_allowed`,
  with an ERROR line — so every person's token also costs one cached registry lookup of its `azp`. WP-7.4's
  readiness reports the same misconfiguration (`test_readiness_fails_while_a_client_is_on_both_lists`).
- **The tenant cache** is one: `TenantSettingsCache.get_tenant(tenant_id) -> CachedTenant | None` (status,
  residency, display name, validated settings) serves the resolver and `GET /v1/me`; `get(tenant_id)` the
  settings. An absent tenant is cached as absent for the same 60 s. Stored settings that do not validate
  answer `500 internal.error` and are logged by field path, never by value.
- **The key set** is read as a stream, uncompressed (`Accept-Encoding: identity`; a compressed answer is
  refused), and abandoned at `MAX_JWKS_BYTES` (256 KiB).
- **The ports** each auth service takes, with a database adapter beside it: `TenantReader`
  (`SessionTenantReader`), `ServiceClientLoader` (`DatabaseServiceClientLoader`, in `platform_session`),
  `LockLoader` (`DatabaseLockLoader`), `SubjectWriter` (`DatabaseSubjectWriter`), `DenialSink`
  (`AuditDenialSink`). In-memory versions for unit tests are in `aep/tests/support/fakes.py`.
- `LockCheck.is_service_disabled_now` counts a client that is no longer registered as disabled.
- `build_principal(claims, tenant_id, kind, rules=None)` takes the `IdentityRules` of the settings;
  `claims_from_payload(payload)` and `organization_aliases(value)` are the pure parts `make_ctx` reuses.
- `subject_ref(tenant_id, subject_id)` is `sha256(tenant_id + ":" + subject_id)[:16]` (02 §15).
- `aep.auth.context.build_request_context(...)` builds the context of 02 §3.3 for `get_ctx` and `make_ctx`
  alike: `origin` is `service` for a machine, the actor chain `[user|service, platform]`, the budget the
  element-wise minimum of the platform's and the tenant's.
- `AuthChallenge(code, challenge)` (`aep.api.deps`) is a `PlatformError` that carries `WWW-Authenticate`.
- `require_recent_sign_in` also refuses an `auth_time` later than now by more than `AEP_AUTH_LEEWAY_SECONDS`:
  a sign-in in the future is no evidence of a recent one.
- `create_app(container)` owns the container: its lifespan runs the denial writer in a task group (WP-3.3's
  inline runs join the same group) and, on shutdown, flushes it and closes the pools and the HTTP client. The
  readiness check uses the container's pools; `app.state.engines` is gone.
- **Logs and query strings**: uvicorn runs with `--no-access-log` on every start line (image, Compose,
  `make aep-dev`; `tests/unit/test_http_edge.py` reads them), and the mock model gateway with
  `access_log=False`. `CorrelationMiddleware` writes the one access line, `http.request`: method, path
  without the query string, status, `duration_ms` (from `time.perf_counter`, a port — a duration from the
  wall clock goes wrong when the clock is stepped, and it decides nothing), request id, and `tenant_id` once
  `get_principal` has set `request.state.tenant_id`.
- **The body limit** (64 KiB) is counted on the bytes received on every route — no `Content-Length`, or one
  that lies, is caught as the body is read. `Content-Length` must be ASCII digits (one value, or the same value
  repeated), else `request.invalid` — `422`, the catalogue's status for that code. The routes that accept
  documents (WP-6.x) need their own limit.
- **API documentation** (`/docs`, `/redoc`, `/openapi.json`) exists only when `AEP_ENV` is `dev` or `test`;
  elsewhere it is `404`. `app.openapi()` still works in process in every environment, which is what
  `aep openapi export` (WP-8.4) uses; M11's WP-11.3 has no generator of its own.
- **`aep/tests/fixtures/token_shapes.json`** records claim names and JSON types — no values — of three real
  tokens (`alice`; `heidi` with `globex` named; `kb-sync-acme`). The unit test
  `test_token_factory_has_the_recorded_shapes_of_real_tokens` holds `TokenFactory` to it and the e2e test
  `test_live_tokens_have_the_recorded_shapes` holds the realm to it. After a realm change, with the stack up:
  `cd aep && uv run python -m tests.support.token_shapes`, then bring `TokenFactory` along until the unit test
  passes, and commit both.
- Tests beyond the named ones: `tests/unit/test_deps.py`, `test_http_edge.py`, `test_service_clients.py`,
  `test_subjects.py`, `test_token_factory.py`, `tests/e2e/test_auth_stack.py` (real tokens at the running
  `aep-api`, and the claim sets of real and minted tokens compared), and further cases in each named file.

### Out of scope

Permission resolution, policy, rate limiting, token exchange, transaction tokens. The endpoints that set a
lock or register a service client (WP-1.5): tests here insert rows directly.

### Pitfalls

- The convenient fallback is the vulnerability. A token with an empty organization entry is a person with no
  roles, not a reason to look elsewhere in the token.
- `heidi` exists to keep this honest. Every test helper that builds a principal goes through `TokenFactory`,
  so no test can accidentally construct roles the real claim shape could not carry.
- A lock must hold when the database hiccups. The failure mode to avoid is a cache that empties on error.
- Do not use OIDC discovery to locate the key set (04 §3.1).
- The raw token never enters `Principal`, a log line or a span.
- `PyJWKClient` is synchronous. Fetch keys with `httpx.AsyncClient` and build keys with
  `jwt.PyJWK.from_dict` instead.

---

## WP-1.2 — Manifest models and the validator

**Goal.** Parse every manifest kind into typed models and reject unsafe or inconsistent packs before installation.
**Size.** L · **Depends on.** WP-0.1
**Read first.** 08 in full; 02 §2, §11.6 (the three operation schemas only); [ADR-004](../decisions/ADR-004-manifest-versioning.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `pyyaml`, `jsonschema`, `jinja2`, `packaging`, `google-re2` (prebuilt cp312 wheels for macOS arm64 and manylinux x86_64 / aarch64, so the slim image needs no compiler) |
| `aep/src/aep/registry/manifests.py` | Pydantic models: `Envelope`, `DomainPackSpec`, `CapabilitySpec`, `ToolSpec`, `AgentSpec`, `WorkflowSpec`, `IntentSpec`, `EntityTypeSpec`, `KnowledgeSourceSpec`, `SemanticModelSpec` (with `VerifiedQuery`), `EvaluationSuiteSpec` (its gates gain `minCases`), `McpServerSpec`, `EvaluatorSpec` (08 §8.7), and `QualitySpec` as `DomainPackSpec.quality` (08 §3); aliases generate camelCase |
| `aep/src/aep/schemas/semantic/*.json` | The six fixed schemas of the semantic operations — `describe`, `values`, `query`, each `-input` and `-output` — written by hand from 02 §11.6 and committed. The validator needs them now (rules C4, SF17); the operations themselves arrive in WP-6.5. Both schema directories are **package data inside `aep/src/aep/`**, not a directory beside it: the Docker image installs a wheel, and the validator and the semantic adapter must find them there. Every reader locates them with `importlib.resources.files("aep") / "schemas" / …`, never by a path relative to a source file. |
| `aep/src/aep/registry/schema_export.py` | Writes `aep/src/aep/schemas/manifests/<Kind>.json`; `aep registry export-schemas` (in a source checkout only: it refuses, in one line, when the package is installed read-only) |
| `aep/src/aep/schemas/manifests/*.json` | Generated and committed (package data) |
| `aep/src/aep/registry/loader.py` | `load_pack(path) -> PackBundle` (manifests, resolved schemas, file inventory, content hash) |
| `aep/src/aep/registry/validator.py` | `validate_pack(bundle, *, platform_version, granted_tier, existing, internal_hosts) -> ValidationReport` — `internal_hosts` is the first-party and internal host lists of the deployment doing the validating (rule SF27) |
| `aep/src/aep/registry/rules/` | One module per rule group: `structure.py` (V1–V5), `references.py` (R1–R4), `contracts.py` (C1–C15; C1–C3 are registered as no-ops, below), `safety.py` (SF1–SF8, SF10–SF12, SF14–SF31; SF9 and SF13 are registered as no-ops, below), `coverage.py` (K1–K17, severity `warning`) |
| `aep/src/aep/common/hosts.py` | `is_internal(host, settings)`, `is_external(hosts, settings)` (02 §20.8) — exact names and `*.suffix` patterns over `AEP_FIRST_PARTY_HOSTS` and `AEP_INTERNAL_HOSTS`; `AEP_INTERNAL_HOSTS` is already in `Settings` (default `localhost`); add its start-up refusal (a bare `*`, or a wildcard with fewer than two labels after the star, is refused outside `dev`/`test`). A wildcard egress entry is internal only when an internal pattern covers all of it |
| `aep/src/aep/common/stats.py` | `wilson(k, n, z=1.96) -> tuple[float, float]` — the 95 % Wilson interval of 06 §6.3 (centre `(k + z²/2) / (n + z²)`, half-width `z · sqrt(k(n − k)/n + z²/4) / (n + z²)`), pure; `wilson(k, 0)` returns `(0.0, 1.0)`, the whole range, for no cases; used here by rule K15's report line. This work package creates the file with `wilson(k, n)`; WP-7.2 adds `sign_test` and `corrected_rate` to the same file. It lives in `common` because `registry` (layer 3) may not import `evaluation` (layer 6); everything that needs it imports it from here |
| `aep/src/aep/common/patterns.py` | `compile_pattern(source) -> CompiledPattern` (raises `PatternError`, one line, naming what RE2 refused), `CompiledPattern.search/fullmatch/group_names`, `PatternMatch.group/groupdict/span`, `min_width(source)`. **Pack-supplied regular expressions are compiled and run by RE2 (`google-re2`), never by `re`**: a pattern runs against text any signed-in user types, on the event loop, and a backtracking engine lets one pattern stall the service. The `re2` import lives only in this module, behind typed wrappers; length bound 500 characters. Later work packages (rule classifier, entity extractors) use it |
| `aep/src/aep/common/schemas.py` | `PackSchemaValidator` (Draft 2020-12 with `pattern`, `patternProperties` and `additionalProperties` evaluated by `compile_pattern`, so RE2, linear time, compiled once per source), `validate_instance(schema, instance) -> list[SchemaViolation]` (path and keyword, never the offending value), `check_pack_schema(schema) -> list[str]` (`check_schema` plus every `pattern` and `patternProperties` key compiled under RE2; `unevaluatedProperties` refused). Rule V4 calls it; every instance check against a pack schema uses `PackSchemaValidator`, never the stock `jsonschema` validator. `format` is an annotation: no format checker is enabled |
| `aep/src/aep/common/text.py` | `fold(s)` (05 §3.1) — used here by the coverage rules and later by `aep.intent` |
| `aep/src/aep/common/compound.py` | `JOINERS`, `COMPOUND_MIN_SIDE_TOKENS = 3`, `compound_hint(folded_text) -> bool` (05 §3.5) — pure; used here by rule K10 and later by the classifier |
| `aep/src/aep/common/approvals.py` | Create the file with the route models of 02 §13.5: `ArgumentCondition`, `Escalation`, `ApprovalRoute`. They live in `common`, not in `registry`, because the approval service and the invoker's `ApprovalSpec` (WP-3.1, WP-3.3, WP-5.1) use them and a lower layer may not import `registry`; `registry/manifests.py` imports and re-exports them, so the manifest models use the same classes. Later work packages add `ApprovalContext`, `VerifiedRecord` and `ApprovalSpec` to this file |
| `aep/src/aep/common/ports.py` | `PlanExampleChecker` — `check(tasks, intent_spec, entities, request, bundle) -> list[issue]`; create the file if it does not exist yet. The registry never imports `aep.planning`: the composition root injects an implementation (WP-4.1) |
| `aep/tests/fixtures/packs/valid_action/` | A governed action declared in full: a workflow that reads, writes and undoes; a tier R3 write capability with routes, acknowledgements, an escalation and `reconcile`; its lookup capability; its undo capability with `risk.undoes`; a second, idempotent write whose tool declares `idempotency.supported`; an agent with `mayPropose`, and a `routing` suite of 12 cases (rule SF14; see Tests) |
| `aep/tests/fixtures/packs/valid_plan/` | A plan intent with two read-only capabilities, a `many` entity, one plan example, a `routing` suite with 5 compound and 5 look-alike cases and a `planner` suite of 10 (see Tests) |
| `aep/src/aep/registry/contract_hash.py` | `contract_hash(spec, input_schema, output_schema)`; `is_breaking(old, new)` |
| `aep/src/aep/cli.py` | `aep registry validate <dir> [--json]`; `aep pack new <pack_id>` (scaffolds 08 §2) |
| `aep/tests/support/packs.py` | `pack_builder(tmp_path, base="valid_minimal")` → a copy of the named fixture pack (`valid_minimal` or `valid_evaluator`) plus `.mutate(file, fn)` |
| `aep/tests/fixtures/packs/valid_minimal/` | One capability, one HTTP tool, one intent, one entity type, schemas, a template |
| `aep/tests/fixtures/packs/valid_semantic/` | A semantic model with its verified queries, three semantic tools, an agent with `context`, a `semantic_query` suite (see Tests) |
| `aep/tests/fixtures/packs/valid_evaluator/` | `valid_minimal` plus the elements of deep dive 08 §3: a `quality` block (`owner`, `failureModes` that include `unsupported_statement`, no objectives — its one capability is not an agent or retrieval capability), one `Evaluator` targeting that capability (`prompt: prompts/judge.md`, a file of the pack whose first line is `<!-- prompt: sample.judge.unsupported_statement@1.0.0 -->`, `profile: judge-default`, `shows: [question, answer, evidence]`) and its labelled dataset `evaluations/datasets/judge.unsupported-statement.jsonl`. Valid with no errors and with no K16 or K17 warning |
| `aep/tests/fixtures/packs/make_valid_evaluator_dataset.py` | The committed generator of that dataset — deterministic, no randomness, run as `python make_valid_evaluator_dataset.py`. It writes 70 `test` lines (35 labelled `pass`, 35 labelled `fail`) and 10 `dev` lines (5 and 5), each `{ id, split, shown: { question, answer, evidence }, label, mock_result }` with ids `t-pass-01…`, `t-fail-01…`, `d-pass-1…`, `d-fail-1…` and `mock_result` equal to `label`. Nobody edits the `.jsonl` by hand; a test regenerates it and compares (see Tests) |
| `aep/tests/fixtures/packs/valid_knowledge/` | Two knowledge sources and a retrieval capability over each, with a `retrieval` and a `grounding` suite per capability and a `routing` suite of 12 cases (rule SF14 asks for one beside any routable capability; see Tests) |

### Specification notes

- Three manifest additions come from the review of the whole design, and the models are `extra="forbid"`,
  so each must be there: `ToolSpec.connector.auth.groups` — `match: "first" | "all"` (default `first`) and
  `from`, 1 to 20 entries of `{group, permission}`, group names unique — accepted only with
  `mode: transaction_token`, every permission one this pack declares (rule R2 covers it) (08 §5; 02 §18);
  `SemanticModelSpec.callerAttributes`, at most 5 attribute names (08 §8.6); and `$ctx.message` among the
  values an `inputDefaults` entry may have, for a string input only (08 §4.2). Each has a passing case in
  the `valid_*` fixtures and a failing mutation in the rule tests. Rule **SF16** gains three checks with
  them (08 §12): `groups` only with `transaction_token`; the semantic tools of one model declare the same
  `groups`, or none does; and, when they do, every name in the model's `visibleTo` lists is one of those
  groups — mutations: `groups` on an `api_key` tool; `describe` without the map its `query` tool has; a
  `visibleTo` name that is no group.
- Two manifest fields come from the review of identity and administration (deep dive 07): a permission in
  `DomainPackSpec.permissions` may carry `sensitive: bool = False` (08 §3), and `ToolSpec.connector.auth` may
  carry `sharedAccessBasis: str | None` (08 §4.2, rule SF31). A `roleBindings` principal must start `role:` or
  `group:` — a pack cannot seed a binding for a `service:` principal; the manifest model rejects any other
  prefix, and the loader reports that refusal under the rule's own id, **R3**, not V1.
- `ValidationReport = { valid: bool, issues: [ { rule, severity, file, path, message } ] }`. Collect every
  issue; do not stop at the first. `severity` is `error` or `warning`; `valid` is true when no issue is an
  `error`. Rules V, R, C and SF produce errors; the coverage rules K1–K17 (08 §12) produce warnings. The CLI
  prints `valid: 0 errors, <m> warnings` for a pack without errors (exit 0) and `invalid: <n> errors, <m> warnings` when
  <n> > 0 (exit 1); `--json` carries the boolean `valid`. Warnings never change either.
- `IntentSpec` carries `notFor`, `examples`, `negativeExamples`, `patterns`, `excludePatterns` (08 §8.1) —
  `patterns` may be empty. `EntityTypeSpec` carries `mentionPatterns` and, for `extractor: lookup`, the `lookup`
  block (08 §8.2); the block is required for that extractor and forbidden for the others.
- **Multi-step declarations** (08 §4, §6, §8.1, §8.4; ADR-021). `IntentSpec.strategy` (`single | plan`),
  `IntentSpec.planExamples` (paths; only with `plan`; at most 3) and, per entity, `many` (default false).
  The loader reads each plan example into `bundle.plan_examples[intent_id]` as `{ request, entities, tasks }`.
  `CapabilitySpec.planning.freeTextInputs` (default empty). `EvaluationSuiteSpec.repeat` (1–8, default 1).
  Rules: **SF19** (a plan intent's capability list), **SF5** also caps an agent's `allowedCapabilities` at 12,
  **C7** as reworded (`many` maps to an array input; `mapsTo` unused for plan intents), **C11** (free-text
  inputs are top-level strings with `maxLength` ≤ 500). **C10** needs the plan validator, which lives in a higher layer: the rule takes an optional
  `env.plan_checker` (the `PlanExampleChecker` port); with none supplied it only checks that each example
  parses and uses the intent's capabilities. WP-4.1 supplies the checker through the composition root. **K10**
  counts, over the pack's `routing` datasets, cases with `expected_parts` and cases without them whose folded
  `text` makes `compound_hint` true; it applies only to a pack with two or more routable intents. **K11**
  counts `planner` cases per plan intent (by the capability set of `expected` or, failing that, all planner
  cases of the pack when it has one plan intent) and those with `expected_outcome: not_possible`; it also fires
  for a plan intent whose capability list includes an agent capability with `mayPropose` — a proposal is
  taken only from an agent that answers a request, never from one used as a step of a plan (02 §13.7).
- **Governed-action declarations** (08 §4.2–§4.3, §6, §7; ADR-022). `CapabilitySpec` gains
  `confirmation.mode` (`auto | always | never`, default `auto`); under `approval`: `routes[]`
  (`when[]` of `{ argument, op, value }`, `approverPrincipals`, `minApprovals` default 1, optional
  `escalation`), `acknowledgements[]`, `escalation` (`afterSeconds`, `principals`); `reconcile`
  (`capability`, `input`); `risk.undoes[]` (default empty); and `proposal.summaryTemplate`. `ToolSpec`'s
  `idempotency` gains `natural` (default false). `AgentSpec` gains `mayPropose[]` (default empty).
- **Declarations about untrusted content** (08 §3, §4.2, §5, §8.3; ADR-023). `CapabilitySpec.risk` gains
  `boundedOutput` (default false). `KnowledgeSourceSpec` gains `trustBasis` (optional string).
  `DomainPackSpec` gains `dataProtection.identifiers[]` (`id`, `label`, `pattern`, `examples[]`, `owner`).
  `ToolSpec.rateLimit` gains `perSubjectPerHour` (optional, 1–10000; only with `sideEffect: true`). Rules:
  **SF27** (a capability over an external tool declares `externalCommunication` — `is_external` over the
  tool's `egress.allowedHosts`, or over the host of its MCP server's URL, with the `internal_hosts` the
  validator was given), **SF28** (`trusted` ⇒ `trustBasis` of 20–300 characters; for a source whose loader
  is not `local_files`, add an `info` line to the report saying the declaration needs the tenant's
  `guards.trusted_sources`), **SF29** (`boundedOutput` ⇒ no side effect, type `tool` or `agent`, a closed
  output schema — write `is_closed_schema(schema, *, ignore=("cited_calls",)) -> bool` as an allow-list
  walk, exactly as 08 §12 states it: return false for anything it does not recognise, never true by
  default; test it on its own), **SF30** (identifiers: at most 20, unique ids, each pattern compiles
  with `compile_pattern` as in SF11, has a minimum width of at least 6 — `min_width`, read from the parse tree
  (`re._parser`) of a pattern RE2 accepted — and `fullmatch`es each of its examples, in RE2), **SF31** (a tool whose
  `connector.auth.mode` is `api_key` or `oauth_client_credentials` has `sharedAccessBasis`, 20–300
  characters after trimming; with any other mode the field is an error; the report's `info` list names each
  such tool, its basis and the capabilities over it — the reviewer's reading list, 08 §10), **C13** (scan every
  template's source for the `safe` filter, `Markup`, `{% autoescape` and `{% filter`; and for an
  interpolation without `| url` directly after `](`, after `]:` at the start of a line, or directly after
  `<` when the interpolation is followed by `>`), **K13** (an agent holding both an untrusted reader — a
  retrieval over a source that is not `trusted` or not `local_files`, a tool with untrusted output, any MCP
  tool — and an external capability), **K14** (a side-effecting workflow step bound to the output of a
  `boundedOutput` capability).
  SF27 depends on the deployment's host lists, so the installer runs the validator again at install
  (WP-1.3) and SF27 can fail there for a bundle that validated elsewhere.
  A workflow step gains `approvalEvidence[]` of `{ label, ref }`. The models for a route, a condition and an
  escalation are the ones of 02 §13.5 and live in `aep/common/approvals.py` (above); `manifests.py` re-exports
  them and `aep.approvals` (WP-5.1) imports them from `common`.
  Rules: **SF20** (tier R3 write ⇒ idempotent or `reconcile`), **SF21** (`never` only for a reversible tier R2
  capability), **SF22** (routes, escalation and acknowledgements well formed; the last route unconditional and
  only the last), **SF23** (the `reconcile` capability and its `input` map), **SF24** (a compensation is listed
  in the compensating capability's `risk.undoes`, is not of a higher tier, and binds only to workflow input
  and its own step's output), **SF25** (`mayPropose` entries), **SF26** (an idempotent write's tool says how:
  `idempotency.supported` or `idempotency.natural`, exactly one), **C12** (`approvalEvidence` references).
  **SF1** now also accepts `reconcile`, and **C6** rejects a step id beginning `undo_`. C8 also
  renders `proposal.summaryTemplate` against an example of the capability's input. **K12** has four
  independent clauses (08 §12); report each as its own issue with the clause in the message.
- **Quality declarations** (08 §3, §8.4, §8.7, §12; ADR-025, deep dive 08 §3). `DomainPackSpec.quality`
  (optional): `owner` (string), `reviewPermission` (string or null, default null), `failureModes[]` of
  `{ id, title, description }` (at most 20; default empty, meaning the platform's starting list of 08 §3 —
  `misunderstood`, `wrong_figure`, `wrong_explanation`, `unsupported_statement`, `missed_content`,
  `should_have_declined`, `should_have_answered`, `wrong_action` — kept as `PLATFORM_FAILURE_MODES` in
  `manifests.py`), and `objectives[]` of `{ capability, minPassShare }`. `EvaluationSuiteSpec` gates gain the
  optional `minCases` (integer, at least 1). A new manifest kind `Evaluator`: `spec.target.capability`,
  `failureMode`, `prompt`, `profile`, `shows` (a list over `question`, `history`, `answer`, `evidence`,
  `steps`), `validation` (`dataset`, `minTpr` and `minTnr`, each defaulting to 0.80) and `online` (`sampleRate`; the whole block is optional) — fields and values
  exactly as the example of 08 §8.7; `kind: Evaluator` is added to the known kinds of V1, and
  `aep registry export-schemas` writes `Evaluator.json`. A dataset line of any suite may carry `id` (a string) and
  `critical` (a boolean). The loader keeps every line that is valid JSON as a dict; a line that is not JSON,
  or a field of the wrong type (`critical` not a boolean, `id` not a string), is a V1 error naming the file and
  line. It reads each evaluator's validation dataset into `bundle.evaluator_datasets[evaluator_id]` as a list
  of those dicts — the shape of a judge line is `{ id, split: dev | test, shown: { question?, history?,
  answer, evidence?, steps? }, label: pass | fail, note?, mock_result? }`, but the loader does not enforce
  it: a judge line with no `split`, no `shown.answer` or no `label`, and duplicate ids in a judge dataset, are
  rule C14, not V1.
  Rules: **C14** and **C15** (the text of 08 §12 — C15 requires `quality.reviewPermission`, when set, to be declared by the pack with `sensitive: true`; the chat profiles C14 accepts are the seeded ones of 02 §15
  whose purpose is chat — `fast-classifier`, `general-reasoning`, `high-accuracy-planner`, `judge-default`;
  a platform prompt reference has the shape `platform.<id>@<version>`; a prompt file of the pack must begin
  with the header comment `<!-- prompt: <evaluator id>@<evaluator version> -->`; when the prompt is
  `platform.knowledge.judge@1` the profile must be `fast-classifier`, and that is the only prompt the rule binds
  — a pack's own prompt may use any chat profile, `fast-classifier` included; and a gate whose metric is
  `evaluator:<id>` must name an evaluator of this pack whose prompt is the pack's own — not `platform.groundedness`
  and not a pack evaluator on the platform prompt — in a suite of type `grounding` or `e2e`; an evaluator whose
  prompt is `platform.knowledge.judge@1` has no `online` block), and coverage rules **K15** (a gate
  with `>=` or `<=` and a threshold strictly between 0 and 1, in a suite whose dataset has fewer than 30 lines, and no
  `minCases`. The validator counts every line of the dataset; a metric computed over a subset has fewer
  still, which `minCases` checks exactly at run time. One warning per gate; its message prints the 95 % interval of
  the weakest result that still meets the gate at that size: `wilson(k, n)` with `k = ceil(threshold · n − 1e-9)`
  for `>=` and `k = floor(threshold · n + 1e-9)` for `<=`, as whole percentages (`0.90` over 20 lines reads
  `70 % – 97 %`); with no lines at all, the whole range, `0 % – 100 %`, still one warning), **K16** (three clauses, each
  its own issue: a routable capability of execution type `agent` or `retrieval` absent from
  `quality.objectives`; a pack that has such a capability and no `quality.owner`; and an objective for a
  capability that can execute a tool — execution type `tool` or `workflow`, or an `agent` whose
  `allowedCapabilities` include a capability of type `tool` — in a pack with no `quality.reviewPermission`:
  nobody could be offered its answers for review, 02 §5.11. An agent that only retrieves needs none. Other capabilities may be listed and
  need not be) and **K17** (two clauses, each its own issue: an `Evaluator` whose dataset has fewer than
  30 `test` lines of either label; a retrieval capability with `verify: quotes_and_judge` and no evaluator of
  the pack with `prompt: platform.knowledge.judge@1` whose `target.capability` is that capability). A pack
  with no `quality` block is valid — only K16 speaks, and only for a pack with an agent or retrieval capability. `bundle.evaluator_datasets` is the only place the
  validator reads dataset lines for rules about evaluators.
- **Fixtures and K16.** Every clean `valid_*` fixture must still validate with no coverage warning, checked
  against all three clauses of K16. What each `quality` block holds:
  - `valid_knowledge` (retrieval capabilities, routable): `owner`, and one objective with `minPassShare` for the
    retrieval capability over each source. No `reviewPermission` — it has no capability that can execute a tool
    (retrieval capabilities only), so the third clause does not apply.
  - `valid_action`: its agent capability (the one with `mayPropose`) answers a request, so it is **routable**;
    its `allowedCapabilities` include a tool capability (its lookup), so the third clause applies to it; the
    block holds `owner`, one objective for that agent capability, and a `reviewPermission` naming a
    permission the fixture declares, `<domain>.quality.review` (`<domain>` the first segment of the fixture's
    capability ids), declared in `permissions` with `sensitive: true` and bound by no `roleBindings` default.
  - `valid_plan`: two read-only tool capabilities and a plan intent, no agent or retrieval capability — **no
    `quality` block**.
  - `valid_semantic`: its agent capability is declared `routable: false` and its three semantic-tool
    capabilities are internal, so **none is routable** — **no `quality` block**.
  - `valid_minimal`: one routable tool capability — **no `quality` block**; coverage warnings other than K16
    are expected of it, as before.
  - `valid_evaluator`: a block with `owner` and `failureModes`, no objectives (above).
  The C15 mutations start from `valid_knowledge`, which has a block; the K16 mutations from `valid_knowledge`
  and `valid_action`. None of these fixtures sets `verify: quotes_and_judge`, so K17 does not apply to them,
  and a gate on a share in a suite of fewer than 30 lines would make K15 fire, so every such gate in these
  fixtures either carries `minCases` or is an exact one (`==`).
- The fixture packs `valid_semantic` and `valid_knowledge` must stay free of warnings: keep each to a single
  routable intent (rule K10 then does not apply) or give its routing dataset the ten cases K10 asks for.
- **`compound_hint`** exactly as 05 §3.5: on folded text, true for two or more `?`, or when any occurrence of
  a joiner leaves at least three word tokens (`\w+`) on each side. No model, no I/O.
- **Semantic models (08 §8.6).** `SemanticModelSpec`: `provider`, `connection` (`baseUrl`, `view`, `audience`),
  `classification`, `measures[]` (`name`, `additive` default false, `synonyms`, `visibleTo`), `dimensions[]`
  (`name`, `values` ∈ `enumerate | search | none` default `search`, `valueAliases`, `synonyms`, `untrusted`
  default false, `visibleTo`), `segments[]` (`name`, `synonyms`, `visibleTo`), `defaults`, `limits`,
  `verifiedQueries` (a path). The loader reads the verified-queries YAML into `bundle.verified_queries[model_id]`
  as `VerifiedQuery` (`id`, `questions`, `query`, `parameters`, `verifiedBy`, `verifiedAt`, `note`); `query` is
  kept as a plain mapping and validated against `aep/src/aep/schemas/semantic/query-input.json` by rule SF17.
- **Semantic tools.** `ToolSpec.implementation` gains the variant `{ type: semantic, modelRef, operation }`; for
  it `inputSchema` and `outputSchema` must be absent, and the loader attaches the fixed schemas of the
  operation so every later rule (C4 included) sees a tool with schemas. A capability whose tool is semantic
  likewise omits its schemas and inherits the tool's.
- **Agent context.** `AgentSpec.context`: a list of `{ capability, arguments }`; an argument value is a JSON
  literal or a string of the form `$input.<property>` (rule C9).
- **Evaluation target.** `EvaluationSuiteSpec.target`: optional `{ capability, semanticModel }`, required when
  `type` is `semantic_query`. Rules K6 and K7 read `semantic_query` datasets the way K3 and K4 read routing
  datasets: the case fields `question`, `as_user` and `expected_outcome` only. `retrieval` and `grounding`
  suites require `target.capability` naming a `retrieval` capability; K8 reads their case fields
  `as_user` and `expected_outcome` only.
- **Knowledge sources (08 §8.3).** `KnowledgeSourceSpec`: `loader` (`type` ∈ `local_files | push`; `path` and
  `glob` for the first), `parser` ∈ `markdown | docling` (default `markdown`),
  `chunking` (`strategy`, `maxTokens`, `overlapTokens`, `contextualize` default false), `embeddingProfile`,
  `classification`, `trusted`, `contact` (optional), `defaultAcl`, `documentAcl`, `aclSync` (`maxAgeHours`,
  `principalMap[]` of `{ from, to }`, `broadPrincipals[]`), `permission`. Rules SF10 and SF18 decide which of the
  ACL fields each loader type must and must not carry. For K9 the loader also reads the front matter of a
  `local_files` source's documents — `kind` and `validUntil` only — into `bundle.knowledge_documents[source_id]`.
- **Retrieval capabilities (08 §4.1).** `CapabilitySpec.implementation` for `executionType: retrieval` carries
  `knowledgeSources` and the optional settings `queryPlanning`, `candidates`, `rerank`, `topK`,
  `maxPerDocument`, `contextNeighbours`, `contextMaxTokens`, `verify`, each with the default and range of the
  table in 08 §4.1; an out-of-range value is a V1 error from the kind's JSON Schema. There is no threshold
  field — do not add one (02 §14.7).
- K-rules compare texts after `fold` (05 §3.1). Put `fold` in `aep/src/aep/common/text.py` so the registry and,
  later, `aep.intent` share one implementation.
- Implement each rule as a function `rule_<id>(bundle, env) -> list[Issue]`, registered in a list. The rule id in
  an issue is exactly the id in 08 §12.
- Rules deferred to later work packages, registered now as no-ops that return nothing: C1–C3 and SF13 (need the
  SDK — WP-1.4), and SF9 (needs OPA — WP-3.1; it is listed here so that no rule of SF1–SF31 is unaccounted for; SF33 — policy arguments are scalars and bounded strings — arrived with WP-4.1; SF32 — a pack names only secrets of its own scope — was added by WP-3.2, with its fixtures beside the others). C10 is partial until WP-4.1 supplies `plan_checker` (above).
- Path safety (V3): resolve each referenced path against the pack root and require the result to stay inside it.
- JSON Schema references between a pack's schema files (`$ref` to a sibling file) are resolved at load time into
  a single self-contained schema; remote `$ref` is rejected.
- C8 renders each template in a `jinja2.sandbox.SandboxedEnvironment` with `undefined=StrictUndefined` against
  an example object generated from the schema (use each property's `examples[0]`, else a type-appropriate dummy).
- SF11: every pack-supplied pattern (intent `patterns` and `excludePatterns`, entity `mentionPatterns`, a `regex` extractor's
  `pattern`) must compile with `aep.common.patterns.compile_pattern`; there is no separate backtracking check, because
  RE2 runs in linear time. Pattern length is capped at 500 characters (08 §12). Tests: a lookbehind, a lookahead, a
  backreference and an over-long pattern are refused; a nested-quantifier pattern is accepted.
- SF6: flag an input-schema property whose name is one of `sql`, `query_string`, `command`, `script`, `code`,
  `shell`, `expression`, or whose description matches `\b(sql|shell|script|arbitrary)\b`; and any
  `format: uri` string property lacking both `enum` and a `pattern` that begins `^https?://<literal host>`.
- `is_breaking` compares schemas structurally: a removed property, a new entry in `required`, a changed `type`,
  a narrowed `enum`, plus a changed permission or a raised tier.

### Tests

`aep/tests/unit/test_manifest_models.py`: every example manifest in `docs/platform/08-domain-pack-sdk.md` parses
(the test extracts the fenced YAML blocks with a `kind:` line and loads each).

`aep/tests/unit/test_validator_rules.py`: `test_valid_minimal_pack_has_no_errors`, then **one parametrised case
per rule id** — mutate the valid pack to violate exactly that rule and assert that rule id (and no unrelated
error) is reported. Minimum set of mutations:

| Rule | Mutation |
|---|---|
| V2 | Capability id `Weather.Read` |
| V3 | `inputSchema: ../../etc/passwd` |
| V4 | Schema object without `additionalProperties` |
| V5 | `platformCompat: ">=9.0"` |
| R1 | `toolRef` naming a tool that does not exist |
| R2 | Capability permission `platform.tenant.admin` |
| R3 | A role binding of a permission the pack does not declare; a binding whose principal is `service:x`; a binding of a permission declared `sensitive: true` to `role:employee`; a binding to `role:employee` of a permission that gates a tier R3 capability of the pack and carries no flag — each is an error. The same sensitive permission bound to `role:hr_staff` validates |
| C4 | Tool requires an input the capability schema lacks |
| C6 | Workflow step referencing `${steps.missing.output.x}`; a two-step cycle |
| C7 | Intent `mapsTo` naming a non-existent argument |
| C8 | Template using an undefined variable |
| SF1 | `sideEffect: true` with tier R1 |
| SF2 | Tier R3 with no `approval.summaryTemplate` |
| SF3 | Capability tier below its tool's |
| SF4 | Agent allow-listing a side-effecting capability |
| SF5 | `maxSteps: 500`; `longTermMemory: true` |
| SF6 | Tool input property named `sql` |
| SF7 | `urlTemplate: "http://{host}/x"` |
| SF10 | `defaultAcl: []`; a `local_files` source with an `aclSync` block; a `local_files` source with `parser: docling` |
| SF11 | A lookbehind; a lookahead; a backreference; a pattern of 501 characters; an unclosed group; 21 patterns; a `mentionPatterns` entry without the group `value`; a `regex` extractor pattern with a lookbehind. Accepted: `(a+)+$`, `(a|aa)+$` |
| SF12 | An AWS-style key in a prompt file |
| SF14 | Retrieval suite with no forbidden documents |
| SF15 | `lookup` entity naming a side-effecting capability; a `queryArgument` the input schema lacks; `resultsPath` that is not an array |
| C9 | Agent `context` naming a capability outside `allowedCapabilities`; `$input.missing`; three entries |
| SF16 | Semantic tool with `auth.mode: api_key`; with an extra egress host; with `sideEffect: true`; with `dataClassification` below the model's; declaring an `inputSchema` |
| SF17 | Verified query naming an undeclared member; a verified query without `verifiedBy`; two verified queries sharing a question after folding; `valueAliases` on a `search` dimension; an `untrusted` dimension with `values: enumerate`; an untrusted dimension whose `query` tool is `outputTrust: trusted`; 61 members; `parameters: [limit]` |
| SF5 (agents) | An agent with 13 `allowedCapabilities` |
| SF19 | A plan intent with one capability; with 13; listing a side-effecting capability; listing a tier R2 read; listing a workflow capability; `planExamples` on a `single` intent |
| C7 (`many`) | A `single` intent whose `many` entity maps to a string input |
| C10 | A plan example that does not parse; one whose task uses a capability outside the intent's list |
| C11 | `freeTextInputs` naming a property that does not exist; a number property; a string without `maxLength`; with `maxLength: 2000` |
| C12 | `approvalEvidence` on a read-only step; nine entries; a `ref` to a step this one does not depend on; a `ref` resolving to an object |
| SF20 | A tier R3 side-effecting capability with `idempotent: false` and no `reconcile`; the same with `reconcile` is valid |
| SF21 | `confirmation.mode: never` on a tier R3 capability; on a tier R2 capability with `reversible: false` |
| SF22 | A route whose `when` names an argument the input schema lacks; an unknown `op`; a last route with a `when`; an unconditional route that is not last; `minApprovals: 0` and `4`; a principal without a prefix; `escalation.afterSeconds` of 60, and one longer than the expiry; six acknowledgements |
| SF23 | `reconcile` naming a side-effecting capability; a retrieval capability; one whose output lacks `found`; an `input` value `$args.missing`; a required lookup input left uncovered |
| SF24 | A step of a tier R2 capability whose compensation is tier R3; a compensation capability whose `risk.undoes` does not list the step's capability; a compensation input bound to another step's output |
| SF26 | An idempotent write over a tool with neither `idempotency.supported` nor `natural`; with both; over a tool whose own `idempotent` is false |
| SF1 (`reconcile`) | A non-idempotent, uncompensated write that declares `reconcile` is valid; the same without `reconcile` fails |
| C6 (`undo_`) | A workflow step with id `undo_create` |
| SF25 | `mayPropose` with six entries; naming an agent capability; a non-routable capability; one without `proposal.summaryTemplate`; one that is also in `allowedCapabilities` |
| C14 | On `valid_evaluator`, one mutation each: `target.capability` naming a capability that is not routable; one that does not exist (R1 as well); `failureMode: other`; a `failureMode` that is not in the pack's `quality.failureModes`; a `prompt` file that does not exist (V3 as well); a prompt file whose first line is not the header comment, or names another evaluator id or version; `prompt: platform.unknown` (no `@<version>`); `prompt: platform.knowledge.judge@1` with `profile: judge-default`; `profile: embedding-default`; `profile: vision-document-understanding`; `shows: [question]`; a dataset line with no `shown.answer`; a line with no `split`; a line with no `label`; two lines with one `id`; `minTpr: 0.4`; `minTnr: 1.2`; `online.sampleRate: 1.5`; `prompt: platform.knowledge.judge@1` with `profile: fast-classifier` and `online.sampleRate: 0.1`; a gate in a `routing` suite with metric `evaluator:sample.judge.unsupported_statement`; a gate in a `grounding` suite with metric `evaluator:platform.groundedness`; a gate in a `grounding` suite naming a second pack evaluator whose prompt is `platform.knowledge.judge@1`; a gate in a `grounding` suite with metric `evaluator:nobody`. Passing cases: the fixture itself; the same with the `quality.failureModes` removed and `failureMode: should_have_declined` (the platform's list applies); `prompt: platform.knowledge.judge@1` with `profile: fast-classifier`; the pack's own prompt with `profile: fast-classifier`; a gate in a `grounding` suite, and one in an `e2e` suite, with the fixture's evaluator as metric; `prompt: platform.knowledge.judge@1` with `profile: fast-classifier` and no `online` block. V1 cases, in the same file: a dataset line that is not JSON; `critical: "yes"`; `id: 7` — each reported as V1 with the line number, and none as C14 |
| C15 | On `valid_knowledge`, one mutation each: 21 failure modes; two with one id; the id `Wrong-Figure`; the id `other`; a `description` of 19 characters; one of 301; `reviewPermission` naming a permission the pack does not declare; `reviewPermission` naming a permission the pack declares without `sensitive: true`; an objective naming a capability that is not routable; one naming a capability that does not exist; two objectives for one capability; `minPassShare: 0`; `minPassShare: 1.2`. Passing cases: `minPassShare: 1`; `reviewPermission` naming a permission declared with `sensitive: true` (`valid_action` as it stands); no `failureModes` at all |
| SF18 | A `push` source without `aclSync`; with `maxAgeHours: 0`; with a `defaultAcl`; a `principalMap` entry whose `to` is `user:someone`; two entries with the same `from`; a `confidential` source whose `defaultAcl` contains `tenant:acme` |

Coverage warnings, in the same file — each asserts the rule id is reported with severity `warning` and that
`valid` stays true: `test_k1_few_examples`; `test_k1_patterns_without_examples`; `test_k2_required_entity_without_prompt`;
`test_k3_too_few_dataset_cases`; `test_k4_dataset_case_repeats_example`; `test_k4_example_shared_by_two_intents`;
`test_k5_few_verified_queries`; `test_k5_member_used_by_no_verified_query`; `test_k6_too_few_semantic_cases`;
`test_k6_no_decline_cases`; `test_k6_single_user`; `test_k7_case_repeats_verified_question`;
`test_k8_too_few_retrieval_cases`; `test_k8_too_few_grounding_cases`; `test_k8_no_insufficient_cases`;
`test_k8_single_user`; `test_k9_approved_answer_expiring`; `test_k10_too_few_compound_cases`;
`test_k10_too_few_look_alike_cases`; `test_k10_not_applied_to_a_single_intent_pack`;
`test_k11_plan_intent_without_example`; `test_k11_too_few_planner_cases`; `test_k11_no_decline_cases`; `test_k11_plan_intent_lists_a_proposing_agent`;
`test_k12_write_without_summary_template`; `test_k12_r3_step_without_evidence_or_acknowledgements`;
`test_k12_r2_write_that_only_a_person_can_settle`; `test_k12_idempotent_write_with_retry_none`;
`test_k15_share_gate_over_few_cases_without_min_cases` (a `>=` gate of 0.90 in a suite of 20 lines → one warning);
`test_k15_report_line_prints_the_interval` (the same warning's message contains `70 %` and `97 %`, the
row of 06 §6.3 for 20 cases, and the two numbers equal `wilson(18, 20)` rounded; a suite of 30 lines is not warned about);
`test_k15_min_cases_silences_it`; `test_k15_interval_for_a_le_gate` (`<=` 0.05 over 20 lines → one warning whose numbers equal `wilson(1, 20)`);
`test_k15_dataset_with_no_lines` (one warning reading `0 % – 100 %`);
`test_k15_exact_gate_is_not_a_share` (`==` 1.0 and `<=` 0 over 5 lines → none);
`test_k16_agent_or_retrieval_capability_without_objective` (the objectives of `valid_knowledge` removed → one warning
naming each capability); `test_k16_pack_without_owner` (`quality.owner` removed from `valid_knowledge` → one warning; a pack
with no agent or retrieval capability and no owner → none); `test_k16_other_capabilities_need_no_objective` (`valid_minimal`,
which has no block → none); `test_k16_pack_without_quality_block` (`valid_knowledge` with no block → both of the first two clauses report);
`test_k16_objective_on_a_non_retrieval_capability_needs_a_review_permission` (`valid_action` with `quality.reviewPermission`
removed → one warning naming the agent capability; with it → none; `valid_knowledge` with an extra objective on a
tool or workflow capability and no `reviewPermission` → one warning; an objective on a retrieval capability needs none;
an agent whose `allowedCapabilities` are retrieval capabilities only, with an objective and no `reviewPermission` → none; the same agent with a tool capability added → one warning);
`test_k17_too_few_test_lines` (29 `fail` lines in the `test` split → one warning; 29 `dev` lines do not count);
`test_k17_quotes_and_judge_without_evaluator` (`valid_knowledge` with `verify: quotes_and_judge` → one warning;
adding an evaluator with `prompt: platform.knowledge.judge@1` targeting that capability, over a dataset of 30 and
30 `test` lines → none; an evaluator with a prompt file of the pack does not satisfy it);
`test_valid_evaluator_pack_has_no_errors_and_no_k16_or_k17`; `test_valid_evaluator_dataset_is_the_generators_output` (runs `make_valid_evaluator_dataset.py` into a temporary file and compares it byte for byte with the committed dataset).
The governed-action cases build on `valid_action`, which must validate with no errors and no warnings
(`test_valid_action_pack_is_clean`).

Untrusted-content rules, one failing mutation each unless stated:

| Rule | Mutation |
|---|---|
| SF27 | A tool gains `api.example.com` in `allowedHosts` while its capability keeps `externalCommunication: false`; the same host listed in `AEP_INTERNAL_HOSTS` validates; an MCP tool on an outside server without the flag |
| SF28 | `trusted: true` with no `trustBasis`; with one of 5 characters |
| SF29 | `boundedOutput` with a free string; with `format: date`; with `type: number`; with an integer whose range is 0–1000; with an integer lacking `maximum`; with an enum of 51 values; with an object lacking `additionalProperties: false`; with an array lacking `uniqueItems`; with `$ref`; with `oneOf`; with `type: ["string", "null"]`; with an empty property schema; on a side-effecting capability. A schema of booleans, a ten-value enum, an integer 0–100 and an array of unique enum values validates, with or without `cited_calls` |
| SF30 | 21 identifiers; a pattern that matches the empty string; a pattern whose minimum width is 5; a pattern with nested quantifiers; an example its pattern matches only in part |
| SF31 | An `api_key` tool with no `sharedAccessBasis`; with one of 10 characters; a `transaction_token` tool that has one; an `oauth_client_credentials` tool with a valid basis validates and appears in the report's list |
| C13 | A template using `\| safe`; one with a `{% filter %}` block; one with `]({{ url }})` and no `url` filter; one with a reference definition `[1]: {{ url }}`; one with `<{{ url }}>`; each of the last three validates with the filter. `https://intranet.example/case/{{ id }}` validates without it |
| K13 | An agent allowed a retrieval over an untrusted source and an external capability → one warning; the same with the source `trusted` and `local_files` → none; the same with the source `trusted` and pushed → one warning |
| K14 | A workflow whose write step binds an input to a bounded step's output → one warning naming both steps |

`aep/tests/unit/test_hosts.py`: `test_exact_and_suffix_match`; `test_first_party_is_internal`;
`test_any_outside_host_makes_external`; `test_empty_host_list_is_not_external`.
The multi-step cases build on `valid_plan`, which must validate with no errors and no warnings
(`test_valid_plan_pack_is_clean`).

`aep/tests/unit/test_compound_hint.py` — a parametrised table of at least 20 folded texts, including:
`"weather in hanoi and da nang"` (false: two tokens after the joiner); `"compare sales for q2 and q3"`
(false); `"what is the weather in hanoi and what is the expense deadline"` (true);
`"which team has the highest cure rate, and what counts as a cure?"` (true); two questions with two `?`
(true); a sentence break with three tokens on each side (true); `"open cases over 90 days and by team"`
(false: two tokens after); `"open cases over 90 days and sort by balance"` (true — a look-alike the model
will return as one request); an empty string (false). Also `test_hint_is_pure`.
The knowledge cases build on a third fixture, `aep/tests/fixtures/packs/valid_knowledge/` — one `local_files`
source with three documents and one approved answer, one `push` source with an
`aclSync` block, a retrieval capability over each, a `retrieval` suite of 20 cases and a `grounding` suite of
12 (three expecting `insufficient`, two users) — which must validate with no errors and no
warnings (`test_valid_knowledge_pack_is_clean`).
The semantic cases build on a second fixture, `aep/tests/fixtures/packs/valid_semantic/` — a `SemanticModel`
with six members and five verified queries, three semantic tools and their capabilities, one agent with a
`context` entry (its capability `routable: false`, so the fixture needs no intent and no routing suite), and a
`semantic_query` suite of 30 cases — which must itself validate with no errors and no warnings
(`test_valid_semantic_pack_is_clean`).
Also `test_intent_without_patterns_is_valid` and `test_intent_with_neither_patterns_nor_examples_fails_s11`.

`aep/tests/unit/test_patterns.py`: named groups; unicode text; each unsupported construct (lookbehind, lookahead, backreference, possessive quantifier, atomic group) refused with the reason named; `test_catastrophic_pattern_is_linear` (`(a+)+$` and `(a|aa)+$` over 5,000 `a` and a `b` return in under a second); `test_pack_patterns_do_not_use_the_backtracking_engine` (a lookbehind in an intent is refused by SF11).
`aep/tests/unit/test_schemas.py`: `test_schema_pattern_is_linear` (`^(a+)+$` against 5,000 `a` and a `b` validates in under a second and reports a violation); `test_pattern_properties_use_the_same_engine`; `test_additional_properties_does_not_run_the_backtracking_engine`; `test_violations_do_not_repeat_the_value`; a `pattern` with a lookbehind and a `patternProperties` key RE2 refuses are V4 errors, a nested-quantifier `pattern` is accepted (rule cases).

`aep/tests/unit/test_stats.py`: `test_wilson_matches_the_table_of_06_6_3` (18 of 20 → 70 %–97 %; 27 of 30 →
74 %–97 %; 45 of 50 → 79 %–96 %; 90 of 100 → 83 %–94 %; 180 of 200 → 85 %–93 %, each within one percentage point);
`test_wilson_of_zero_and_all` (0 of 10 and 10 of 10 stay within 0 and 1); `test_wilson_of_no_cases_is_the_whole_range` (`wilson(0, 0) == (0.0, 1.0)`); `test_wilson_is_pure`.

`aep/tests/unit/test_contract_hash.py`: `test_hash_is_stable`; `test_description_change_is_not_breaking`;
`test_new_required_input_is_breaking`; `test_removed_output_is_breaking`; `test_breaking_without_major_bump_fails_v2`.

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_manifest_models.py tests/unit/test_validator_rules.py tests/unit/test_contract_hash.py tests/unit/test_stats.py
AEP_ENV=dev uv run aep registry validate tests/fixtures/packs/valid_evaluator         # "valid: 0 errors, …"; no K16 or K17 line
AEP_ENV=dev uv run aep registry validate tests/fixtures/packs/valid_minimal          # "valid: 0 errors, …" (coverage warnings are expected for a minimal pack)
AEP_ENV=dev uv run aep registry export-schemas && git diff --exit-code src/aep/schemas/      # generated schemas are committed and current
```

### Out of scope

Persistence, lifecycle, signing, executing tools, policy-file validation.

### Pitfalls

- Manifests are camelCase, Python is snake_case: use `alias_generator=to_camel` with `populate_by_name=True`, and
  `extra="forbid"` so a misspelt key is an error rather than ignored.
- `yaml.safe_load` only. Never `yaml.load`.
- Validate ids with the regular expressions in 02 §2, not ad hoc.

---

## WP-1.3 — Registry: persistence, lifecycle, installation, discovery

**Goal.** Store releases and items, move them through the lifecycle, enable packs per tenant, and serve
tenant- and subject-scoped discovery.
**Size.** L · **Depends on.** WP-1.1, WP-1.2
**Read first.** 03 §2.1, §4, §12; 08 §8.7, §9; 02 §6, §12.2, §15, §21.1, §21.2 (`is_sensitive`, `sensitive_defaults`, `newly_sensitive`); 01 §3.1; 04 §2.3 ("Where each seed comes from"), §4.7 (the two planes — the first table and the
three paragraphs after it).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0002_registry.py` | 03 §4, including `control.model_profiles.provider_model` and `retires_on` (nullable; 02 §15) and the `evaluator` value in the `kind` check of `control.registry_item_versions` (see the first specification note). Use `rls()` for each table of §4 that carries a `tenant_id`, add each to `TENANT_DATA_MAP` (WP-0.3's `tenant_data.py`), and end with `apply_grants()`; pass `auditor_read=True` only for a table 03 §12 grants to the export role (none here) |
| `aep/src/aep/registry/repository.py` | Releases, items, transitions, tenant packs, overrides, revision |
| `aep/src/aep/registry/lifecycle.py` | `TRANSITIONS` table (08 §9) and `transition(release, to, actor, comment)` |
| `aep/src/aep/registry/installer.py` | `submit(bundle, actor) -> SubmitResult` (the release id, its status and the validation report; see the notes); `autoload(packs_dir, names)` for `dev`/`test` (installs each named pack and walks it to `active`); `enable(tenant_id, pack_id, actor)` and `disable(...)`; `build_registry(...)`, the composition of the registry's parts, which the container and the seed both call |
| `aep/src/aep/registry/snapshot.py` | `RegistrySnapshot` (immutable, in memory) and `RegistryCache` (reloads when the revision moves; polls every 5 s) |
| `aep/src/aep/registry/views.py` | `CapabilityView`, `ToolView`, `AgentView`, `IntentView` — the read models other modules use |
| `aep/src/aep/policies/scopes.py` | The table of 02 §21.1: `PLATFORM_PERMISSIONS`, `OPERATOR_PERMISSIONS`, `MACHINE_PERMISSIONS`, `is_operator_permission(p)` (true also for a wildcard that could match one), `is_operator(tenant_id, settings)`, `is_sensitive(permission, catalogue, tenant_id) -> bool` (02 §21.2, over the packs enabled for the tenant), `sensitive_defaults(pack_id, catalogue) -> list[DefaultBinding]` (the same clauses over one pack's own release — what the enable check uses, because the pack being enabled is not yet enabled) |
| `aep/src/aep/common/ports.py` | Add to the module (WP-1.2 created it). `PermissionCatalogue` — for a tenant, over the packs enabled for it: `declared_permissions(tenant_id)`, `declared_sensitive(tenant_id)`, `capabilities_for(tenant_id, permission)` (id, tier, classification), `shared_credential_tools(tenant_id)`, `domains(tenant_id)` (the domain of each pack enabled for the tenant — what `grantable()` in WP-1.5 needs for `<domain>.*`); and for one pack's active release, whether or not any tenant has it enabled: `default_bindings(pack_id)`, `pack_declared_sensitive(pack_id)`, `pack_capabilities_for(pack_id, permission)`, `active_release_id(pack_id) -> str | None` (what the `pack_enable` held change of WP-1.5 compares when it re-checks). The registry snapshot implements it; `policies` reads the registry only through it (05 §1) |
| `aep/src/aep/policies/permissions.py` | `resolve(tenant_id, principals) -> frozenset[str]` (02 §12.2) over `active` bindings, dropping operator permissions unless the tenant is the operator tenant; `has_permission(perms, wanted)` with `.*` wildcard; `invalidate(tenant_id)` drops this process's cached resolutions for a tenant (other processes follow the registry revision) |
| `aep/src/aep/api/deps.py` | `require_permission("platform.registry.submit")` dependency; `require_operator(permission)` = that permission **and** `is_operator(ctx.tenant_id)`; `get_principal` now fills `permissions` |
| `aep/src/aep/api/routers/registry.py` | `POST /v1/registry/validate`, `POST /v1/registry/releases`, `GET /v1/registry/releases/{id}`, `POST …/transitions`. Until WP-8.1 the bundle is `{"files": {path: text}}` (no archive, no multipart dependency); the `review` object of the release page is M11's |
| `aep/src/aep/api/routers/capabilities.py` | `GET /v1/capabilities`, `GET /v1/capabilities/{id}`, `GET /v1/agents` |
| `aep/src/aep/api/routers/admin.py` | `GET /v1/admin/tenants` and a minimal `POST` (a dev and test placeholder: inserts an `active` tenant and answers `404` in every other environment — it skips the residency check and the provisioning checklist; WP-7.7 replaces it with the full procedure), `PUT /v1/admin/tenants/{id}/packs/{pack_id}` — all three `require_operator("platform.tenants.manage")`, the last also open, for `enabled: false` only, to `platform.tenant.admin` of that tenant. Enabling a pack whose defaults include a sensitive grant is **refused** here (`409 conflict.state`, `details.reason = "needs_second_person"`) — the fail-closed placeholder until WP-1.5 turns the refusal into a held change. The role-binding, settings, switch, lock and service-client endpoints are WP-1.5 |
| `aep/tests/support/registry.py` | `registry_with(*pack_dirs)` → an active snapshot without HTTP; `enable_pack(tenant_id, pack_id)` → calls `installer.enable` directly, below the two-person rule of the interface, so a test that is not about administration gets a pack with all its defaults active |

### Specification notes

- **The `Evaluator` kind** (08 §8.7) is a registry item like the others: the installer stores one row per
  evaluator in `control.registry_item_versions` with `kind = 'evaluator'`, and the snapshot exposes it
  (`evaluators_for(tenant_id)`, `evaluator(id, version=None)`) with the same active/deprecated rules as any
  item. Its contract hash covers `target`, `failureMode`, `shows` and `validation`. This work package only
  stores and serves it; running it is WP-7.10.
- **Model profiles.** The two new columns are what `aep models pin` (WP-7.4) writes. The profile `judge-default`
  (purpose `chat`, `gateway_model` `judge-default`, 02 §15) is one of the seeded profiles; its row is created by
  the profile seed of WP-2.2 (the seventh row), which needs these columns to exist.
- **Snapshot.** Built from all items whose status is `active` or `deprecated`, plus tenant bindings. Accessors:
  `capability(id, version=None)`, `tool(id, major)`, `agent(...)`, `intents_for(tenant_id)`,
  `capabilities_for(tenant_id)`, `is_enabled(tenant_id, capability_id)`. Look-ups by pinned version may return a
  deprecated item; look-ups without a version return only the active one.
- **Revision.** Every write that changes what is routable — a transition to or from `active`, `deprecated`,
  `suspended`, `retired`; a tenant pack or override change; a role-binding change — increments
  `control.registry_revision` in the same transaction.
- **Lifecycle.** `transition` checks the table, the actor's permission, and separation of duties (reviewer ≠
  submitter; re-activator ≠ suspender). Activation deprecates the previously active version of each item in the
  same transaction. Each transition inserts `control.registry_transitions` (with `item_kind` and `item_id`, 03 §4) and an audit
  event `registry.transition` under tenant `_platform`, both in one `control_session("_platform")` transaction
  (03 §2.1 "The platform's own rows").
- **Auto-approve.** With `AEP_REGISTRY_AUTO_APPROVE=true` (dev/test only) `autoload` submits each named pack and
  walks it to `active` as actor `system:autoload`, skipping the separation-of-duties check and logging that it did.
- **Enabling a pack** is `installer.enable(tenant_id, pack_id, actor)`: it upserts `tenant_packs`, copies the pack's `roleBindings` into
  `control.role_bindings` with `source='pack'`, and bumps the revision. The endpoint calls it only for a pack
  with no sensitive default (`sensitive_defaults(pack_id, catalogue)` is empty — computed over the pack's
  own active release, since none of its capabilities is enabled for the tenant yet); the seed and the test
  helper call it directly. One operator enabling a pack that hands out a sensitive permission would be one person
  opening something that matters (04 §4.7): this work package refuses that, and WP-1.5 holds it for a
  second person. A row that already exists keeps its
  `status`: a default the tenant suppressed stays suppressed when the pack is enabled again or upgraded
  (02 §21.2). Disabling sets `enabled = false` and leaves the rows — the resolver ignores bindings of a pack
  that is not enabled for the tenant — so suppressions survive a disable and re-enable.
- **Two planes** (04 §4.7). The registry endpoints and tenant listing are operator actions:
  `require_operator`. A caller with the permission bound in some other tenant gets `403 policy.denied`; the
  resolver has already dropped the permission, so this is the same check seen twice, on purpose. A
  `{tenant_id}` in a path that is not the caller's own is `404` unless the route is an operator's
  (`require_own_tenant`, WP-1.1). Every administrative write takes `require_recent_sign_in`.
- **Discovery** returns a capability only if **all** hold: the item is `active`; `routable: true`; its pack is
  enabled for the caller's tenant and not overridden off; the caller holds its `authorization.permission`.
  Anything else is absent, and `404` by id. (Policy-based authorization replaces the permission check in WP-3.1
  without changing this endpoint's contract.)
- `require_permission` is a plain role-binding check in this work package. WP-3.1 re-implements it on the policy
  decision point; call sites do not change.
- The seed (`aep dev seed`) now also calls `installer.autoload(AEP_PACKS_DIR, AEP_PACKS_AUTOLOAD)` and then,
  for tenant `acme` only, `installer.enable` for each of those packs — in that order, because
  `tenant_packs.pack_id` has a foreign key to `domain_packs` and enabling a pack that is not installed fails.
  All defaults become active (`source = 'pack'`), which is right for a development stack and is why the seed
  is refused outside `dev`/`test`. The seed itself binds only `platform.*` permissions (WP-0.3; 04 §2.3). It
  needs the control and ops database URLs, `AEP_PACKS_DIR` and `AEP_PACKS_AUTOLOAD`, which WP-0.3 gave the
  `aep-migrate` service. A name in `AEP_PACKS_AUTOLOAD` whose directory does not exist **stops the seed** with one
  clear line and writes nothing — a typo must never yield a platform that silently has no packs. WP-1.3 left the
  default of the list empty (Compose, 07 §2.3, 02 §19 and the settings) because `sample_pack` did not exist yet;
  WP-1.4 created it and made the default `sample_pack` when `AEP_ENV=dev` (empty in `test`, `staging` and `prod`); this work package's own tests install fixture packs
  through a temporary packs directory.
- **On activation of a release** of a pack that tenants already have enabled: new defaults are seeded for
  each of them (suppressed rows stay suppressed) and audited in that tenant's trail
  (`tenant.role_bindings_changed`, source `pack`, the release's version); and for each such tenant the
  installer calls `newly_sensitive(tenant, before, after)` — every active binding whose permission was not
  sensitive under the old snapshot and is under the new — and audits `access.binding_became_sensitive` for
  each, with whether its principal is in the tenant's `access.broad_principals`. Nothing is suspended
  (02 §21.2). `newly_sensitive` lives in `policies/scopes.py` beside `is_sensitive`.
- `resolve` reads bindings whose principal is any of `principal.principals()` with prefix `role:`, `group:`
  or `service:`, whose `status` is `active`, and — for `source = 'pack'` — whose pack is enabled for the
  tenant. Its cache key includes the service id.

### Tests

`aep/tests/unit/test_lifecycle.py`: every legal transition (including `deprecated → active`, reinstate); every illegal pair raises; reviewer-is-submitter
rejected; re-activation by the suspender rejected.

`aep/tests/integration/test_registry_lifecycle.py`:

| Case | Asserts |
|---|---|
| `test_submit_validates_and_stores` | Release `validated`; items stored with contract hashes |
| `test_invalid_pack_stays_draft_with_report` | Issues returned; nothing routable |
| `test_activation_deprecates_previous_version` | v1 `deprecated`, v2 `active`; unique-active index holds |
| `test_breaking_change_needs_major_bump` | v1.1 with a removed property rejected by V2 |
| `test_revision_bumps_and_cache_reloads` | Snapshot changes within the poll interval |
| `test_evaluator_is_stored_and_served` | Submitting the `valid_evaluator` fixture (WP-1.2) stores a row with `kind = 'evaluator'`; once active, `snapshot.evaluator(id)` returns it and `evaluators_for(tenant_id)` lists it for a tenant that has the pack enabled and not for one that has not |
| `test_model_profiles_have_pin_columns` | After migration 0002, `control.model_profiles` has nullable `provider_model` (text) and `retires_on` (date); an inserted profile without them gets nulls |
| `test_transitions_are_audited` | One `registry.transition` event per move, tenant `_platform` |
| `test_suspended_item_not_resolvable` | `capability(id)` returns nothing; pinned look-up raises `capability.revoked` |
| `test_reinstate_returns_to_the_previous_release` | v1 active → v2 active (v1 deprecated) → v2 suspended → reinstate v1: v1 active, v2 suspended, an enabled tenant is served v1's items again |
| `test_reinstate_is_refused_while_another_release_is_active` | `409 another_release_active` |
| `test_reinstate_needs_the_activation_permission_and_a_comment` | Permission, comment, and a machine refused |
| `test_reinstate_reruns_the_activation_checks` | A checks port that refuses refuses the reinstatement with `activation_preconditions` |
| `test_a_retired_release_cannot_be_reinstated` | `illegal_transition` |
| `test_reinstate_and_lift_cannot_both_win` | Reinstating v1 and lifting v2's suspension at once: exactly one moves |

`aep/tests/integration/test_discovery.py`:

| Case | Asserts |
|---|---|
| `test_discovery_is_tenant_and_subject_scoped` | `alice` (acme, employee) sees the minimal pack's capability; `dave` (globex, pack not enabled) does not; an `acme` user without the permission does not |
| `test_unlisted_capability_is_404_not_403` | By-id for an existing but unauthorised capability → `404 resource.not_found` (S07) |
| `test_internal_capabilities_are_hidden` | `routable: false` never listed |
| `test_enabling_pack_seeds_role_bindings` | Bindings appear with `source = 'pack'` and grant; after disabling they grant nothing; after enabling again they grant |
| `test_seed_installs_then_enables_autoloaded_packs` | On an empty database `aep dev seed` leaves the autoloaded pack active and enabled for `acme` and not for `globex`; a second run writes nothing. **Run with the fixture pack `valid_minimal` in a temporary packs directory**, because `sample_pack` is created by WP-1.4, after this work package; WP-1.4 added the same check for `sample_pack` itself (`tests/integration/test_sample_pack_registered.py`) |
| `test_suppressed_default_survives_reenable_and_upgrade` | A `suppressed` pack row stays suppressed and grants nothing |
| `test_permission_wildcard` | `collections.*` grants `collections.metrics.read` |
| `test_service_principal_binding` | A binding on `service:kb-sync-acme` grants that client and nobody else |
| `test_enable_refused_when_a_default_is_sensitive` | For a pack whose default carries the flag, and for one whose default is sensitive only because it gates a tier R3 capability of that same pack (the `valid_action` fixture): `409` with `needs_second_person`; nothing seeded; `installer.enable` called directly seeds everything. WP-1.5 replaces the refusal, and this test's expectation, with a held change |
| `test_upgrade_audits_new_defaults_in_each_tenant` | A release that adds a default binding, activated while two tenants have the pack: each tenant's trail holds one `tenant.role_bindings_changed` (source `pack`, the release's version, the binding added) and the row exists; a tenant without the pack is told nothing |
| `test_upgrade_reports_bindings_that_became_sensitive` | A new release puts a tier R3 capability behind a bound permission → `access.binding_became_sensitive` in that tenant's trail, flagged broad when bound to `role:employee`; the binding still grants |
| `test_is_sensitive` | One case per clause of 02 §21.2: a platform permission, a clearance, a wildcard, a declared flag, a tier R3 capability, a `restricted` classification, and a plain permission that is none of these |

`aep/tests/security/test_two_planes.py` (S66, first half — the administration endpoints of WP-1.5 add the
rest): `test_operator_permission_dropped_outside_operator_tenant` (`grace`'s resolved permissions hold no
operator permission although the seed wrote one into `globex`); `test_registry_endpoints_refuse_non_operator`
(submit, read, transition as `grace` → `403`); `test_tenant_listing_and_creation_refuse_non_operator`;
`test_pack_enable_is_operator_only_and_disable_is_the_tenants`;
`test_other_tenants_path_is_404` ; `test_admin_write_needs_recent_sign_in`;
`test_wildcard_that_could_match_operator_permission_is_operator` (`platform.*`, `platform.registry.*`).

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_lifecycle.py \
  tests/integration/test_registry_lifecycle.py tests/integration/test_discovery.py \
  tests/security/test_two_planes.py
make aep-up
TOKEN=$(make -s aep-token USER=carol)
curl -fsS -H "Authorization: Bearer $TOKEN" localhost:8100/v1/capabilities | python -m json.tool
```

### As built

Tests beyond the named ones: `tests/unit/test_scopes.py` (the table of 02 §21.1 compared with the document; each
clause of `is_sensitive` and its edge; `sensitive_defaults`; `newly_sensitive`), `test_permissions.py`,
`test_snapshot.py`, `test_installer.py`, `test_error_reason.py`; in `test_lifecycle.py` every one of the 81 pairs
of statuses; `tests/integration/test_registry_lifecycle.py` also covers atomicity (an audit failure rolls the move
back), two concurrent moves of one release, two concurrent activations of one pack, the collision at activation,
the placeholder of the activation checks, the autoload (idempotent, never undoes a suspension, stops at a typo,
a failing pack, a changed version) and enabling as all-or-nothing; `tests/integration/test_discovery.py` proves
each scope with the other held constant; `tests/security/test_two_planes.py` also walks a release over HTTP as two
operators, and covers a machine, a wildcard that could match an operator permission and the placeholder tenant
route in `staging` and `prod`.

Decisions a later work package must know:

- **Tables.** `control.tenant_packs` and `control.tenant_capability_overrides` carry a tenant: forced row
  security through `rls()`, in `TENANT_DATA_MAP` (purge deletes them), written through `control_session(tenant_id)`.
  Every other table of 03 §4 — packs, releases, items, transitions, the revision counter, agent identities, model
  profiles, policy bundles — is the platform's: no `tenant_id`, no policy, `aep_app` selects, `aep_control` writes
  inside `control_session("_platform")` when the change is audited. `domain_pack_releases` gained `trust_tier`
  (03 §4), because the review grants it and 08 §9 says it is stored on the release.
- **An item version belongs to one release** (03 §4 note, 08 §9): the primary key of the item table is
  `(kind, item_id, version)` and an item carries its release's status, so a second release of a pack must carry
  new versions for its items (`bump_versions` in `tests/support/registry.py` does it for a fixture). A release
  that reuses one is `409 item_version_exists`.
- **A stored item is self-contained for serving** (08 §2.1). `control.registry_item_versions` has a column
  `files jsonb not null default '{}'` (added to `0002_registry.py` in place, and to 03 §4): `build_items` fills it with
  the text of every template and prompt the item's manifest names, keyed by the path as the manifest writes it, and
  of each locale sibling of a template (`<name>.<lang>.md.j2`) under its own path. It finds the paths with the
  validator's own list (`loader.referenced_files`, the check of rule V3) through `loader.stored_files`, so there is
  one place that says which fields name files. A gazetteer's entries go into the entity type's `spec.values`. Neither
  changes the contract hash (ADR-004); the release's `content_hash` covers every file. `CapabilityView`, `AgentView`
  and `EvaluatorView` expose `files` as a read-only mapping from the snapshot. Rule V6 bounds it (256 KiB a file, 1 MiB
  an item, a gazetteer at most 5,000 values and 20,000 aliases). `tests/unit/test_packs_directory_guard.py` fails any
  module outside a short list of commands that reads the packs directory.
- **`submit` returns `SubmitResult(release_id, status, report, created)`**, not a bare id: the report is what
  the pipeline needs, and `created` is false for a bundle already submitted (the same release, nothing
  written). A draft that failed validation is replaced by a corrected bundle of the same version; every other
  release of a version is immutable (`409 version_exists`). The autoload validates before it submits, so a typo in a
  development pack stores nothing.
- **Autoload** (`aep dev seed`, `dev`/`test` with `AEP_REGISTRY_AUTO_APPROVE`): `AEP_PACKS_AUTOLOAD` was empty by
  default until WP-1.4 (it is `sample_pack` in `dev` now); a name whose directory does not exist stops the seed with one line, `refused: AEP_PACKS_AUTOLOAD
  names 'x' but there is no such directory under AEP_PACKS_DIR (…); check the spelling`, exit status 2, before the seed
  writes anything. The seed then enables each autoloaded pack for `acme` only, once: a pack already enabled
  for `acme` is left alone, so a second run writes no row and no audit event and a suppressed default stays
  suppressed. `SeedReport` gained `packs` and `pack_enablements`.
- **Activation by a person is refused (fail closed) until the later checks exist.** The port is
  `ActivationChecks` (`registry/lifecycle.py`); its placeholder names `signature_not_verified` outside `dev`/`test`,
  `evaluation_runs_missing` for a release with suites and `containment_report_missing` always, so only
  `system:autoload` activates anything. The tests that walk a release as people give the port a double that says
  all met, in the test only. WP-8.1, WP-7.2 and WP-6.11 each replace one name with a real check.
  `deprecated → retired` asks `PinnedVersions`, whose placeholder `NoDurableWork` answers 0 — true until a
  workflow table exists (WP-4.2); `active → deprecated` by hand is refused (`no_newer_version_active`).
- **Reinstate** (`deprecated → active`, added after WP-1.4): under the same pack-then-release locks, it needs no
  other active release of the pack (`another_release_active`), the activation permission, a person and a comment,
  and runs `_check_activation` again (collision and the `ActivationChecks` port, so a person is refused until
  WP-6.11/7.2/8.1 exist). It bumps the revision, syncs the tenants that have the pack as after an activation, and
  leaves a suspended release suspended.
- **Discovery's registry reads.** `RegistryCache.current()` looks at `control.registry_revision` at most every 5
  seconds and reloads when it moved (no background task; `invalidate()` makes the next call look at once, and the
  installer calls it after every write of its own process). A reload reads the global tables and each tenant's
  `tenant_packs` and overrides in a session of that tenant, on the control role (one transaction cannot hold two
  tenants). A failed reload keeps the last snapshot; a process that never loaded one answers `503
  policy.unavailable`. `get_principal` calls `current()` first, so the permission resolver sees a moved revision
  within the poll interval.
- **`snapshot.catalogue`** is the `PermissionCatalogue`: a separate object, because the snapshot's own
  `capabilities_for(tenant_id)` and the port's `capabilities_for(tenant_id, permission)` are different questions.
- **Activation in tenants that have the pack** (`TenantReleaseSync`): after the activation commits, each tenant that
  has the pack enabled is synced in a transaction of its own — new defaults seeded (existing rows untouched),
  `tenant.role_bindings_changed`, `access.binding_became_sensitive` for each active binding the release made
  sensitive, the revision bumped — all or nothing per tenant. A tenant that fails is logged, counted
  (`aep_registry_tenant_sync_failed_total`) and named in the transition's result (`follow_up_failed`); the
  release is active whatever happens to it. `newly_sensitive(tenant_id, bindings, before, after)` takes the
  bindings (02 §21.2 wrote three arguments).
- **`enable`** is one transaction on the tenant's session (row, defaults, `bindings_version`, revision, two audit
  events); it takes the pack's row `for share`, so it waits for an activation of the same pack and never reads a
  release that is being replaced. `disable` leaves the rows.
- **Errors.** `reason` is now part of the problem body for `conflict.state`, `policy.denied` and `request.invalid`
  (02 §4.1), because the console and pipelines act on it. `details` otherwise stays server-side.
- **R4 is not R3.** `is_sensitive` reads "a risk tier R3" as written; a capability at tier R4 ("always denied",
  04 §6.1) does not make its permission sensitive.
- **Operator permissions** moved from `aep.common.types` to `aep.policies.scopes` (the table of 02 §21.1, wildcards
  that could match one included); `/v1/me` imports it from there.
- **Placeholder tenant route**: `POST /v1/admin/tenants` is guarded first by a dependency that answers `404` outside
  `dev`/`test`, before any authentication.
- Existing tests changed, with their reasons: the table of authenticated routes in
  `test_tenant_scoped_identity.py` (one row per route, with a user who may reach it); `test_me_returns_principal`
  (alice's four `data_steward` permissions, which the seed has always bound); `test_deps.py`'s `World` builds the new
  container fields; the settings tests that read the `AEP_PACKS_AUTOLOAD` default; `test_storage_rules.py`'s
  purge order; `test_migrations.py` counts base tables and checks the three views.

### Out of scope

Signature verification (WP-8.1), policy-engine authorization (WP-3.1), evaluation gates on activation (WP-7.2),
the kill-switch endpoint (WP-7.4).

### Pitfalls

- The snapshot is immutable; never mutate it in place — build a new one and swap the reference.
- Tenant-scoped control tables (`tenant_packs`, `role_bindings`) are under row-level security: write them through
  `control_session(tenant_id=…)`.
- "Operator" is a fact about the caller's tenant, not a role name. `grace` holds a role called
  `platform_admin`; in `globex` it is a word.
- Reviewer and submitter are compared by `subject_id`, not by username.

---

## WP-1.4 — Tool SDK, the Python adapter and the first sample tool

**Goal.** Give packs a minimal SDK, load Python tools by entry point, and register the sample weather capability.
**Size.** M · **Depends on.** WP-1.3
**Read first.** 08 §1–§5, §8.1–§8.2, §11, §12 (rules C1–C3, SF13); 02 §11.1–§11.2; usecases/01 §1.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/sdk/__init__.py`, `sdk/tools.py` | `tool` decorator, `ToolContext` protocol, `ToolError`, `SubjectRef` |
| `aep/src/aep/sdk/testing.py` | `FakeToolContext`, `assert_tool_contract`, `load_manifest` |
| `aep/src/aep/tools/adapters/python.py` | `PythonToolAdapter.load(tool_view) -> ToolCallable`; caches per registry revision |
| `aep/src/aep/registry/rules/contracts.py`, `safety.py` | Implement C1, C2, C3, SF13 |
| `deploy/compose/aep.yml`, `docs/platform/07-deployment-operations.md` §2.3, `aep/src/aep/common/settings.py`, `docs/platform/02-contracts.md` §19 | Set the default of `AEP_PACKS_AUTOLOAD` back to `sample_pack` (WP-1.3 left it empty — in Compose, in the settings and in the documents — because the directory did not exist and a name without one stops the seed); `test_defaults_load_with_only_the_environment_named` and `test_staging_is_not_a_development_environment` follow |
| `domain_packs/sample_pack/` | `__init__.py`, `pack.yaml` (declaring only the weather permission and its role binding for now — each later work package adds the permissions of the capabilities it introduces, ending at the form shown in 08 §3), the weather intent, the `sample.location` entity type with its gazetteer, the weather capability and tool manifests, schemas, `tools/weather.py`, `templates/weather-current.md.j2`, `tests/test_weather.py` |
| `aep/.importlinter` | `root_packages` gains `sample_pack`, and a `forbidden` contract: `sample_pack` may not import `aep.*` except `aep.sdk`. `lint-imports` finds `sample_pack` only if `../domain_packs` is on the path (the pytest `pythonpath` setting does not reach it) |
| `Makefile`, `.github/workflows/aep.yml` | `aep-lint` runs `lint-imports` with `PYTHONPATH=../domain_packs`, and so does the lint job; `aep-test` also runs `pytest -c pyproject.toml --rootdir=. -m unit ../domain_packs/sample_pack/tests` (the unit job does too) |

### Specification notes

- `@tool(id=…, version=…)` attaches `__aep_tool__ = ToolMeta(id, version, input_model, output_model)` to the
  function, reading the models from the type hints of `args` and the return annotation. It requires a coroutine
  function with exactly the parameters `(args, ctx)`.
- `ToolError(code, message, details=None)`: `code` must start with `tool.` and be in the catalogue.
- `aep.sdk` must not import any other `aep` module (the import contract enforces it), so it defines its own
  `ToolContext` protocol and a tiny `SubjectRef` model; the platform's concrete context (WP-3.2) satisfies the protocol.
- The adapter imports `module:function`, and refuses unless the module's top-level package equals the pack's
  declared `pythonPackage` and the pack's granted tier is `trusted_in_process`.
- C1 and C2 read the pack's source with `ast` and **never import it** (`POST /v1/registry/validate` takes files
  from a caller, before anyone has decided to trust them). C2 builds the schema Pydantic would generate for the
  input and output models, for the subset of Pydantic a tool uses, and compares it with the manifest's after
  normalisation (drop `title`, sort `required`, inline `$defs`): the same properties, types and required set. What
  it cannot read it reports. `assert_tool_contract` (the pack's own test) does the comparison with the schemas
  Pydantic really generates.
- SF13 parses each `.py` file of the pack with `ast` and rejects forbidden imports and calls (08 §12).
- `FakeToolContext(tenant_id, *, now=…, secrets=None, http=None, config=None)` — everything a tool can ask for,
  in memory.
- The weather tool is exactly the listing in 08 §11.1. Template (English, and a template sees only the validated
  output, so it may name only the output's properties — the listing has `location`, not a label):
  `{{ location }}: {{ temperature_c }}°C, {{ condition }}. Observed {{ observed_at }}.`

### Tests

`aep/tests/unit/test_sdk.py`: `test_decorator_records_models`; `test_sync_function_rejected`;
`test_wrong_signature_rejected`; `test_tool_error_requires_catalogued_tool_code`;
`test_sdk_imports_nothing_from_platform` (import contract).

`aep/tests/unit/test_python_adapter.py`: `test_loads_entrypoint`; `test_rejects_module_outside_pack_package`;
`test_rejects_isolated_tier`; `test_id_or_version_mismatch_fails_c1`.

`aep/tests/unit/test_validator_rules.py` (extend): C1, C2, C3, SF13 cases — including a pack file that imports
`requests` and one that imports `aep.storage`.

`domain_packs/sample_pack/tests/test_weather.py`: the three tests in 08 §11.2.

`aep/tests/integration/test_sample_pack_registered.py`: `test_sample_pack_validates`;
`test_weather_capability_discoverable_by_alice`; `test_not_discoverable_by_dave`;
`test_seed_leaves_sample_pack_active_and_enabled_for_acme` (the seed test of WP-1.3, with `AEP_PACKS_AUTOLOAD=sample_pack`).

### Acceptance

```bash
cd aep && AEP_ENV=dev uv run aep registry validate ../domain_packs/sample_pack
PYTHONPATH=../domain_packs uv run lint-imports
# `-c pyproject.toml --rootdir=.`: with a path under domain_packs/ among its arguments pytest would look for its
# settings above that directory, find none, and import neither `tests` nor `sample_pack`.
AEP_ENV=test uv run pytest -c pyproject.toml --rootdir=. -m "unit or integration" tests/unit/test_sdk.py \
  tests/unit/test_python_adapter.py tests/integration/test_sample_pack_registered.py ../domain_packs/sample_pack/tests
make aep-up
curl -fsS -H "Authorization: Bearer $(make -s aep-token USER=alice)" localhost:8100/v1/capabilities \
  | python -c "import json,sys; print([c['capability_id'] for c in json.load(sys.stdin)])"
# ['weather.current.read']
```

### Out of scope

Executing the tool through the gateway (WP-3.2), HTTP and MCP adapters, the rest of the sample pack.

### Pitfalls

- Pack code is found through the path (`pythonpath` in pytest, `PYTHONPATH=/srv/domain_packs` in the image), not
  installed into the platform environment.
- Do not let the platform import `sample_pack` at module import time — only the adapter imports it, by string.


### As built

**What was added beyond the table above.** `aep/src/aep/sdk/contract.py` (the schema comparison `assert_tool_contract`
and rule C2 share; standard library only); `aep/src/aep/registry/rules/pycode.py` (a pack's Python read with `ast`);
`aep/src/aep/tools/adapters/__init__.py`; `ToolView` gained `entrypoint`, `python_package` and `granted_tier`
(`registry/views.py`, filled by `RegistrySnapshot` from the item's release); `aep/Dockerfile` sets
`PYTHONPATH=/srv/domain_packs` (the pitfall below); `aep-migrate` gained `AEP_DB_RUNTIME_URL` (activating a
release reads the registry's revision on the request-path role, which WP-1.3's seed never needed while the list was
empty); the sample pack has a routing suite (`evaluations/routing.yaml`, 22 cases) because rule SF14 requires one
of a pack with a routable capability, and a `tools/__init__.py` because the import contract sees only packages.
Test support: the `valid_python` fixture pack, `aep/tests/support/pytools.py` (`temp_pack`),
`registry_with(trust_tier=)`, and `PackBuilder.validate` now validates under the tier the pack asks for, as the
installer does.

**Decisions a later work package must know.**

- **Validation never imports a pack's code.** `POST /v1/registry/validate` takes files from a caller, so C1, C2 and
  SF13 work on `ast` trees. C2's reader covers scalars, `datetime`, `Literal`, `X | None`, `list`, `dict`, models
  of the pack (also imported from another module of it) and `Field` defaults; anything else — a `Decimal`, an
  alias, a base class from outside the pack — is a C2 error that says so. `@tool`'s `id` and `version` must be string
  literals. SF13 also refuses `importlib`, `__import__`, `os.popen`, `os.exec*`, `os.spawn*`, `os.fork` and a relative
  import that leaves the pack's package; it is a lint, and the trust tier is the boundary.
- **The adapter is where code is first imported**, only for a release granted `trusted_in_process`, only by
  `module:function` whose module is inside the declared package, only when that package is the directory under
  `AEP_PACKS_DIR` (a pack called `json` is not the standard library), and only when `@tool`'s id and version are
  the registry's. A refusal is `tool.not_registered` with `details.reason` one of a fixed set of words. The adapter
  is built with the packs directory and a `revision` callable; WP-3.2's container supplies `cache.revision`.
  Python keeps an imported module for the life of the process, so a new release of a pack with changed code is
  refused (`version_mismatch`) until the process restarts: there is no reload. 08 §10.1 states how an image and a
  release change together, and what the lifecycle allows for going back.
- **`ToolCallable.run(arguments, ctx)`** is what the gateway (WP-3.2) calls: it validates the arguments, runs the
  tool and returns JSON checked against the manifest's output schema. A `ToolError` passes with its catalogue code;
  any other exception becomes `tool.upstream_error` with `details.unexpected = true` and no message, so the gateway
  can tell it from a declared failure and, for a side-effecting tool, record `tool.outcome_unknown` (02 §11.7).
  `ToolCallable.__call__` is the author's function, unwrapped.
- **The tool context** carries the fifteen members of 02 §11.2 and nothing else; `SubjectRef` has no name, address,
  token or permission. A test pins both lists.
- **The response template** is `{{ location }}: …`, not `{{ location_label }}`: a template sees only the validated
  output, and 08 §11.1's output has no label.
- **Packs' tests and `pytest`.** Naming a path under `domain_packs/` makes pytest look for its settings above that
  directory and find none, so the Makefile, CI and the acceptance block pass `-c pyproject.toml --rootdir=.`.
- **`AEP_PACKS_AUTOLOAD` defaults by environment**, in `Settings._fill_env_defaults`: `sample_pack` for `dev`,
  empty for `test`, `staging` and `prod` — so production never refuses to start over a default it did not choose,
  and the test database is seeded without packs (no test pins it; `test_autoload_default_follows_the_environment`).
  Compose runs `dev` and so gets the pack; with the seed run for real, alice also holds `weather.read`
  (`tests/e2e/test_auth_stack.py`).

---

## WP-1.5 — Administration: grants, held changes, switches, locks

**Goal.** Give a tenant's administrators the interface the design assumes they have — bindings, settings,
switches, locks — with a ceiling on what can be granted, a second person for what matters, and no way to lock
a tenant out.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-1.3
**Read first.** 04 §4.7, §3.7, §3.8, §6.3; 02 §3.4, §6 (the `/v1/admin` rows and the three paragraphs above
the table), §12.3, §21.1–§21.5; 03 §3; 05 §1 (the three ports), §2.1;
[ADR-024](../decisions/ADR-024-identity-administration-isolation.md) (decisions 7–11).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/policies/bindings.py` | `BindingChange` model; `check_change(tenant, current, change, catalogue, settings, *, service_clients, holders) -> list[Problem]` — the five rules of 02 §21.2, in order; `apply_change(conn, tenant_id, change, actor)`; `impact(conn, tenant_id, change) -> dict` (subjects seen in 30 days who gain or lose each permission); `admin_holders(conn, tenant_id, bindings) -> int` (people on record — `subject_type = 'user'` — seen in 90 days and not locked, holding a principal of an active binding of `platform.access.admin`) |
| `aep/src/aep/policies/settings_rules.py` | `SETTING_CLASS: dict[str, Literal["operator", "ordinary", "security"]]` — every leaf key of `TenantSettings`, exactly, as 02 §21.3 lists them; a key missing from the map is `security`; `is_tightening(key, old, new) -> bool` — one table (02 §21.3); `classify_patch(old, new) -> Literal["operator", "ordinary", "security_tightening", "security"]`. The keys of deep dive 08 are classed as in 02 §21.3: ordinary — `quality.review_target_per_week`, `quality.double_review_share`, `quality.online_judge_budget_usd_per_day`; `retention.captured_content_days` is ordinary only when lowered and security when raised (02 §21.3, so `is_tightening` is true for a lowering); security — `content_capture` (whose tightening test uses `effective_content_capture`, WP-1.1), `quality.review_enabled`, `quality.online_evaluation`. Tightenings added to the table: `quality.review_enabled` true → false; `content_capture` moved towards `metadata_only` (`full` → `reference` → `metadata_only`); `quality.online_evaluation` moved towards `off` (`judges` → `code` → `off`) |
| `aep/src/aep/policies/scopes.py` | Add to `PLATFORM_PERMISSIONS` (WP-1.3 created the table) the two permissions of deep dive 08: `platform.quality.review` and `platform.requests.inspect`, plane `tenant`, sensitive (02 §21.1, §21.2) — binding either waits for a second person and cannot name a broad principal |
| `aep/src/aep/policies/changes.py` | `AdminChange` (02 §21.3); `ChangeKind` — a small record per kind: `permission` (what a confirmer must hold), `summarise`, `recheck`, `apply`; `ChangeService.register(kind, ChangeKind)`; `.submit(kind, change, ctx, tenant_id) -> Applied \| Held`; `.decide(change_id, decision, comment, ctx, tenant_id)`; `.cancel_for_subject(tenant_id, subject_id)`; `.expire_due(tenant_id, now) -> int`. Kinds registered by `policies` itself: `role_bindings`, `settings`. `pack_enable` is registered from `aep/runtime/container.py` (the composition root), because its `apply` is `installer.enable` and `policies` never imports `registry` (05 §1). `tenant_purge` is registered by WP-7.7 |
| `aep/src/aep/storage/repositories/admin.py` | Role bindings (with `status`), `admin_changes`, `subject_locks`, `service_clients`, `tenant_capability_overrides`; every write through `control_session(tenant_id=…)` |
| `aep/src/aep/auth/locks.py` | Add `LockService.lock(tenant_id, subject_id, reason, source, actor, cancel_running)` and `.unlock(tenant_id, subject_id, reason, actor, *, operator)`; both call `LockCheck.invalidate` |
| `aep/src/aep/common/ports.py` | Add `WorkflowCanceller` — `cancel_for_subject(tenant_id, subject_id, reason) -> int`, `cancel_for_tenant(tenant_id, reason) -> int`; the container binds a placeholder that cancels nothing and returns 0 until WP-5.2 supplies the real one |
| `aep/src/aep/api/deps.py` | `acted_on_tenant(ctx, named)` (05 §2.1): the caller's own tenant, or — for an operator holding `platform.tenants.manage`, on the routes 02 §6 marks — the tenant named in the path or in `?tenant_id=`; from anyone else a `?tenant_id=` is ignored and a foreign path tenant is `404` |
| `aep/src/aep/api/routers/admin.py` | The rows of 02 §6: tenant settings (`GET`, `PATCH` with `If-Match`); capability switch; role bindings (`GET`, `POST`); changes (`GET`, decision); subjects (`GET`, lock, unlock); service clients (`GET`, `PUT`). The pack endpoint of WP-1.3: its `409 needs_second_person` becomes a held change of kind `pack_enable` |
| `aep/src/aep/cli.py` | `aep access bindings --tenant <id>`; `aep subjects lock\|unlock --tenant <id> --subject <id> --actor <name> --reason "…"` (break-glass, 04 §5.3: source `operator`); `aep tenants service-client add\|disable --tenant <id> --client <id> --purpose "…" --actor <name>` |
| `aep/src/aep/common/settings.py` | `AEP_ADMIN_TWO_PERSON` and `AEP_ADMIN_CHANGE_TTL_S` already exist; add the refusal of `AEP_ADMIN_TWO_PERSON=false` outside `dev`/`test`, with `test_prod_refuses_two_person_off` in `tests/unit/test_settings.py` |
| `aep/src/aep/runtime/container.py` | Registers the `pack_enable` kind with `ChangeService` (`permission` = `platform.access.admin` or an operator's `platform.tenants.manage`; `summarise` from `PermissionCatalogue.default_bindings` and the subjects on record; `recheck` compares `PermissionCatalogue.active_release_id(pack_id)` with the id stored in the change; `apply` = `installer.enable`) |
| `aep/tests/support/admin.py` | `as_admin(client, user)` (a token with a fresh `auth_time`); `held(response) -> change_id`; `confirm(client, change_id, user)` |

### Specification notes

- **Permission checks in this work package** use `require_permission` / `require_operator` from WP-1.3, which
  WP-3.1 re-implements on the policy engine with the actions of 02 §12.3. Three rules are written **in the
  services**, not in route handlers, because they must hold whatever checks the permission: a change is not
  decided by its requester (and is cancelled only by its requester); a lock is not lifted by whoever set it;
  nobody locks or unlocks themselves. And one more, also in a dependency used by every write route here:
  **a service subject administers nothing** — `subject_type == "service"` is refused on every route of this
  work package except the lock (`403 policy.denied`; the engine later names it `service.not_permitted`).
- **`policies` does not import `registry`** (05 §1). Everything this work package needs to know about packs
  arrives as the `PermissionCatalogue` of WP-1.3; unit tests pass a fake with a dozen lines.
- **Role bindings.** `GET` returns `version` and the rows with `sensitive` computed. `POST` validates the body,
  runs `check_change`, and then: if `AEP_ADMIN_TWO_PERSON` and the change holds a sensitive `add` or `restore`
  → `ChangeService.submit` stores it `pending` with its `summary` (including `impact`) and returns
  `202 { "change_id", "expires_at", "summary" }`; otherwise it is applied and the answer is
  `200 { "version" }`. `apply_change` runs in one transaction: rows written with `changed_by`, the tenant's
  `bindings_version` incremented, the registry revision bumped, audit `tenant.role_bindings_changed` with the
  four lists. `add` and `remove` touch `tenant_admin` rows; `suppress` and `restore` touch `pack` and
  `platform` rows — every binding a tenant has can be switched off by that tenant, and a row it did not
  write cannot be deleted by it.
- **`check_change`, rule by rule** (02 §21.2). Rule 2 needs the service clients registered to the tenant
  (the `service_clients` argument, read by the route from the repository) and refuses a `service:` principal
  any platform permission outside `MACHINE_PERMISSIONS`, and an `add` of a pair that already exists. Rule 5
  needs people, not rows: `holders` is `admin_holders` bound to the connection. While the tenant has no
  subject on record at all, rule 5 is the binding count alone — a brand-new tenant has seen nobody.
- **`is_sensitive`** is WP-1.3's (`policies/scopes.py`). A release can make a bound permission sensitive
  later; existing bindings are not revisited here — WP-1.3 audits them at activation and WP-7.6 reports them.
- **Ceiling.** `grantable(tenant, catalogue, settings)` = permissions declared by packs enabled for the
  tenant (`catalogue.declared_permissions`) ∪ `{<domain>.* for each domain in catalogue.domains(tenant)}` ∪ tenant-plane platform permissions ∪
  `{data.clearance.restricted}` ∪ (operator permissions, only when the tenant is the operator tenant).
  `is_operator_permission` is true for any wildcard that could match an operator permission, so `platform.*`
  is refused in an ordinary tenant and is not on the list at all.
- **Settings.** `PATCH` requires `If-Match` equal to `settings_version` (missing → `422 request.invalid`;
  stale → `409 conflict.state`). Merge, validate the whole document as `TenantSettings`, then
  `classify_patch`: `operator` keys need `require_operator("platform.tenants.manage")` and are applied at
  once; `ordinary` and `security_tightening` are applied at once; `security` is held when
  `AEP_ADMIN_TWO_PERSON`. A patch that mixes ordinary and security keys is applied or held as a whole, by
  its most demanding key (02 §21.3). A patch that touches both an operator key and a tenant key is
  `422 request.invalid`: they are changed by different people. `approvals.authz_window_seconds` (3600–604800)
  is a security key, and lowering it is a tightening. Applying increments `settings_version`, calls
  `TenantSettingsCache.invalidate` (WP-1.1) in this process (other processes within its 60 seconds), audits `tenant.settings_changed` with each key and its old and new value — a `secret_ref` by
  name, never a secret.
- **Held changes** (02 §21.3). `submit` computes `summary` from stored state through the kind's
  `summarise`; `decide` runs the steps of the contract in one transaction: pending and not expired; the
  decider holds the kind's `permission` in the change's tenant or is an operator; is not `requested_by`;
  has a recent sign-in; **the requester is still entitled** — not locked, and, when the requester is of the
  change's own tenant, still holding that permission by the subject record — else `superseded`; the kind's
  `recheck` against **current** state — a moved version makes it `superseded` and the answer `409`; then
  `apply`. `cancel` is the requester's and nobody else's. A pending change past `expires_at` is expired
  whoever looks at it: `decide` marks it `expired` and answers `409`; the list reports it as `expired`.
  `expire_due` marks a tenant's remaining ones; the scheduled job that calls it for every tenant is
  registered by WP-7.6, once the job scheduler exists.
- **Operators and other tenants.** `GET /v1/admin/changes`, the decision, `GET /v1/admin/subjects`, lock and
  unlock take `acted_on_tenant` (the access report and its review do not: those are the tenant's own, 02 §6): an operator names the tenant with `?tenant_id=`, and the row is then looked
  up in **that tenant's** session — an operator who passes a change id of a third tenant gets `404`. The
  subjects list an operator sees is what administering needs (ids, usernames, roles, lock state), not
  content.
- **Enabling a pack whose defaults grant a sensitive permission** (kind `pack_enable`). The operator's
  `PUT …/packs/{pack_id}` stores a held change whose summary lists those defaults with their principals and
  how many subjects on record hold each; a holder of `platform.access.admin` in the tenant, or a second
  operator, confirms; `apply` is `installer.enable`. `recheck` refuses when `PermissionCatalogue.active_release_id(pack_id)` differs from the
  release id stored in the change when it was requested (`superseded`). A pack with no sensitive default is enabled at once, as before.
- **Capability switch.** `PUT …/capabilities/{capability_id}` upserts `tenant_capability_overrides`. The
  capability must belong to a pack enabled for the tenant (`404` otherwise). `enabled: true` is accepted only
  when a row with `enabled = false` exists. Bumps the registry revision; audits `tenant.capability_switched`.
- **Locks** (02 §21.4). `lock`: reason 10–500 characters; an existing active lock is returned unchanged with
  `200`. `source` is `admin` for a tenant's own caller, `operator` for an operator or the command line, and
  `identity_provider` only from the job of WP-10.4. One refusal, in the service: the caller is the subject
  (`403`, `lock.self`). **A lock is never refused because it would leave the tenant without an
  administrator** — stopping an account comes first (04 §3.7). Instead, in the transaction that writes the
  lock and under the tenant's advisory lock (02 §21.4) — so that two locks set at the same instant cannot
  each count the other's subject as remaining — the service computes `admin_holders`; at zero, the answer carries `"leaves_no_administrator": true`, `subject.locked`
  is audited in the tenant's trail and again under `_platform` — two transactions: the tenant's with the lock,
  then `AuditEmitter.emit_platform` once it has committed (03 §2.1) — and
  `counters.inc("aep_subject_locks_total", source=…, action="locked", last_admin="true")` is recorded
  (the same call with `last_admin="false"` for an ordinary lock). A lock also calls `ChangeService.cancel_for_subject` and, with `cancel_running`,
  `WorkflowCanceller`. Audit `subject.locked`. `unlock`: allowed to a holder of `platform.access.admin` in the tenant or to an
  operator; `403` (`lock.self`) when the caller is the subject or is `locked_by`; `409` when the subject is
  not locked; the database constraint is the backstop for the locker rule.
- **Subjects list.** From `runtime.subjects` joined with active locks. `dormant_days=N` filters to
  `last_seen_at` older than N days.
- **Service clients.** `PUT` is an operator's (`require_operator`). A client id registered to another tenant
  → `409`; a client id that is in `AEP_AUTH_ALLOWED_CLIENTS` → `422`. The registry cache is refreshed in
  this process at once. Audit `service_client.changed` twice: under the tenant with the change, then under `_platform` through `AuditEmitter.emit_platform`.
- **What takes effect when.** The process that applies a change sees it at once: `apply_change` drops this
  process's permission cache (`permissions.invalidate`, WP-1.3), `LockService` calls `LockCheck.invalidate`,
  a settings change calls `TenantSettingsCache.invalidate`. Other processes follow within the times of 04 §3.7. Tests run in one process and take time from
  the injected clock; none sleeps.
- **The canceller's placeholder is not a stubbed check** (00-plan rule 17). Until WP-5.2 no durable workflow
  exists, so there is nothing to cancel and "0 cancelled" is the true answer; the lock itself — the security
  control — is complete in this work package.
- **`AEP_ADMIN_TWO_PERSON=false`** (refused outside `dev`/`test`): nothing is held; every refusal above still
  applies. The test fixtures set it to `true` — the default — so that a test which forgets the second person
  fails.
- Every endpoint here is under `/v1/admin`: `require_own_tenant` or `acted_on_tenant`, and
  `require_recent_sign_in`, apply (05 §2.1). Every one is added to the list in
  `test_locked_subject_is_403_on_every_endpoint` (WP-1.1).

### Tests

`aep/tests/unit/test_binding_rules.py`: one case per rule of 02 §21.2 in order
(`test_stale_version`, `test_bad_principal`, `test_service_principal_of_another_tenant`,
`test_service_principal_cannot_hold_an_administrative_permission`, `test_add_of_an_existing_pair`,
`test_not_grantable_other_packs_permission`, `test_not_grantable_platform_wildcard`,
`test_operator_permission_only_in_operator_tenant`, `test_sensitive_to_broad_principal`,
`test_last_admin_binding_removed`, `test_last_admin_when_remaining_binding_has_no_holder`,
`test_a_machine_holding_the_role_is_not_an_administrator`,
`test_new_tenant_with_no_subject_on_record_counts_bindings`);
`test_remove_and_suppress_are_never_sensitive`; `test_platform_row_can_be_suppressed_not_removed`;
`test_whole_change_refused_on_one_problem`.

`aep/tests/unit/test_settings_rules.py`: one case per row of the tightening table, in both directions;
`test_every_settings_key_has_a_class` (walks the `TenantSettings` model — a new key without a class fails);
`test_two_keys_under_one_prefix_can_differ` (`approvals.default_expiry_seconds` is ordinary,
`approvals.r2_requires_approval` is security); `test_mixed_patch_takes_most_demanding_class`;
`test_operator_and_tenant_keys_do_not_mix` (the service answer is `422 request.invalid`);
`test_lowering_authz_window_is_a_tightening` (`approvals.authz_window_seconds` 604800 → 3600 is immediate;
raising it is held); `test_captured_content_days_lowered_is_immediate_raised_is_held`; `test_quality_keys_have_the_classes_of_02_21_3` (the five `quality.*` keys, `content_capture` and
`retention.captured_content_days`, one assertion each); `test_content_capture_towards_metadata_only_is_a_tightening`
(`full` → `reference`, `reference` → `metadata_only` immediate; `metadata_only` → `reference` held);
`test_online_evaluation_towards_off_is_a_tightening` (`judges` → `code`, `code` → `off` immediate; the reverse
held); `test_quality_review_enabled_off_is_a_tightening` (true → false immediate, false → true held).


`aep/tests/integration/test_administration.py`:

| Case | Asserts |
|---|---|
| `test_plain_grant_applies_at_once` | `200`; version incremented; registry revision bumped; the grantee's next request has the permission |
| `test_sensitive_grant_is_held` | `202`; nothing granted; `summary.impact` counts the subjects seen holding the principal |
| `test_review_and_inspect_permissions_are_sensitive` | A binding of `platform.quality.review`, and of `platform.requests.inspect`, to `role:hr_staff` is held (`202`); to `role:employee` is `422` with the sensitive-to-broad-principal reason; nothing is granted either way |
| `test_requester_cannot_confirm` | `403`; change still `pending` (S67) |
| `test_second_admin_confirms` | Applied; audit has `admin.change_requested` and `admin.change_decided` with both subjects |
| `test_refusals_over_http` | S67, through the endpoint: another pack's permission, `platform.*`, and a sensitive permission to `role:employee` are each `422` with their reason; removing the last binding of `platform.access.admin` is `409 last_admin`; nothing changed |
| `test_requester_cancels_and_nobody_else_can` | The requester's `cancel` → `cancelled`; another administrator's `cancel` → `403` |
| `test_operator_may_be_the_second_person` | An operator confirms with `?tenant_id=`; without the parameter, or with another tenant's, `404` |
| `test_leavers_request_is_not_confirmed` | The requester is locked after asking → the change is already `cancelled`; a requester who lost the role (the subject record rewritten) → `superseded` on approval |
| `test_change_superseded_when_version_moved` | `409`; status `superseded`; nothing applied |
| `test_change_expires` | Past `expires_at`: a decision is `409` and leaves the row `expired`; the list shows it `expired`; `expire_due` marks the others and returns their number |
| `test_suppress_pack_default` | The row is `suppressed`; the permission is gone on the next request; re-enabling the pack keeps it suppressed |
| `test_restore_of_sensitive_default_is_held` | |
| `test_pack_with_sensitive_default_is_held_at_enable` | The operator's `PUT` → `202`; the pack is not enabled; the requester's confirmation → `403`; an access administrator of the tenant confirms → enabled, defaults active. A pack with no sensitive default → `200` at once (S67, last clause). This replaces WP-1.3's `test_enable_refused_when_a_default_is_sensitive`: change that test's expectation from `409` to the held change |
| `test_settings_loosening_is_held_and_tightening_is_not` | S68: `guards.trusted_sources` add and `r2_requires_approval` off are held; `guards.strict_sources` on is immediate; the `tenant.settings_changed` event names each key, and for `notifications.secret_ref` holds the reference and never a secret value |
| `test_settings_if_match` | Missing and stale versions refused |
| `test_operator_keys_need_operator` | A tenant admin patching `budget.monthly_cost_usd` → `403` |
| `test_capability_switch_off_and_on` | Off: absent from discovery and `GET /v1/capabilities/{id}` → `404`; on: back. `enabled: true` with no prior `false` → `409`. (That an invocation is refused is asserted where invocation exists: WP-3.3) |
| `test_lock_and_unlock` | Lock → the subject's next request is `403`; unlock by the locker → `403`; by another admin → `200` (S69, request half) |
| `test_nobody_locks_or_unlocks_themselves` | `403` both ways |
| `test_pack_enable_kind_is_registered_by_the_container` | `build_container` leaves `ChangeService` with the kinds `role_bindings`, `settings` and `pack_enable`; `aep.policies` has no import of `aep.registry` |
| `test_lock_that_leaves_no_administrator_is_set_and_reported` | In `globex` — not the operator tenant — with `grace` and a second minted access administrator on record: the second locks `grace` → `200`, an ordinary lock; a service client holding `platform.subjects.lock` then locks the second → `200` with `leaves_no_administrator: true`, the event also under `_platform`, and `counters.value("aep_subject_locks_total", last_admin="true", …)` is 1. Nobody in `globex` can unlock; `carol`, an operator, unlocks one with `?tenant_id=globex` (S69, last clause) |
| `test_concurrent_locks_of_the_last_two_administrators` | Fired together, both are set and exactly one answer carries `leaves_no_administrator` |
| `test_lock_cancels_the_subjects_pending_changes` | |
| `test_lock_is_idempotent` | |
| `test_service_client_register_and_disable` | Registered: its token resolves; disabled: `403 auth.subject_locked` on the next request |
| `test_service_client_cannot_move_tenants` | `409` |
| `test_service_client_cannot_be_an_allowed_application` | `422` for `aep-portal` |
| `test_two_person_off_holds_nothing_but_refuses_the_same` | With the dev switch |

`aep/tests/security/test_two_planes.py` — add (S66, second half; S72): `test_non_operator_cannot_bind_operator_permission`
(`422`); `test_other_tenants_bindings_settings_locks_are_404` (as `grace`, addressing `acme`: the paths that
name a tenant answer `404`; a lock names a subject, not a tenant, so her lock of an `acme` subject id lands in her
own tenant and the test asserts that `acme` has no lock and that the subject still signs in there);
`test_tenant_id_parameter_is_ignored_for_a_non_operator` (`grace` with `?tenant_id=acme` sees her own
tenant's changes and subjects); `test_service_identity_cannot_administer` — the test writes bindings of
`platform.access.admin` and `platform.tenant.admin` for `service:kb-sync-acme` straight into the database,
so that the refusal is not merely a missing permission, then calls bindings, settings, the switch and a
change decision → `403` each, nothing changed; `test_service_identity_may_lock_with_the_one_permission`;
`test_every_admin_write_needs_recent_sign_in` (parametrised over this work package's write endpoints, each
with an old `auth_time` and with none).

### Acceptance

```bash
make aep-up                 # the database tests below need it
make aep-test               # the rules, as unit tests
make aep-test-int           # the database and security tests; the summary line must show no test skipped
CAROL=$(make -s aep-token USER=carol); FRANK=$(make -s aep-token USER=frank)
curl -fsS -H "Authorization: Bearer $CAROL" localhost:8100/v1/admin/tenants/acme/role-bindings | python3 -m json.tool
# bind a sensitive permission as carol -> 202 with a change_id; confirm as carol -> 403; as frank -> 200
cd aep && AEP_ENV=dev uv run aep access bindings --tenant acme
```

The database tests need the stack (`make aep-up`); with it down they fail and say so — they never skip (WP-0.3).

### Out of scope

Policy-engine authorization of these endpoints (WP-3.1 re-implements the permission checks without changing
them); cancelling running workflows on a lock (the port's real implementation, WP-5.2); the access report,
explanation and replay (WP-7.6); provisioning, offboarding and purging a tenant, and the `tenant_purge` kind
of held change (WP-7.7); copying "disabled" from the identity provider (WP-10.4).

### Pitfalls

- A held change stores what was asked, and is checked again when it is confirmed. Do not apply the stored
  rows blindly: three days is long enough for a pack to be disabled under it, and for its requester to leave.
- `summary` is computed by the platform. A confirmer who is shown the requester's own description of a change
  is confirming a sentence.
- Count administrators as people on record, not as bindings — a binding on a group nobody is in passes a
  count of rows and leaves the tenant with nobody. And do not let the count trap a tenant: refuse a change that
  takes the administrators from some to none, not one made when there are none already — a brand-new tenant
  with nobody on record, or one whose last administrator was locked, must still be changeable. The last binding
  of `platform.access.admin` is kept regardless, and in the operator tenant the last of `platform.tenants.manage`.
- A lock stops administering too, and it is still never refused: the leaver process must be able to lock a
  tenant's last administrator. Do not turn the `leaves_no_administrator` report into a refusal; the way back
  is an operator, which is why the report also goes under `_platform`.
- Tightening is a closed table. A settings key that is not in it is, by default, held: when in doubt a change
  waits for a second person.

### As built

**What was added beyond the table above.** `AdminStore` (`storage/repositories/admin.py`): the repository and
`control_session` behind one object, so the services can be driven without a database
(`aep/tests/support/admin_store.py`, `MemoryAdminStore`, enforces the same check constraints on who decides and who
unlocks). `holders_from` (`policies/bindings.py`): the definition of a person who could administer —
`subject_type = user`, not locked, seen in 90 days — as a pure function, so its edges are unit tests.
`ServiceClientAdmin` sits in `auth/locks.py` next to `LockService`, because `auth/service_clients.py` (the
registry the verifier reads) is not in the table; it invalidates that registry. `build_administration` and
`pack_enable_kind` in `runtime/container.py`; `acted_on_tenant`, `ActedOn`, `require_in_tenant` and
`refuse_service` in `api/deps.py`. Test support: `decide`, `on_record` in `tests/support/admin.py`.
`AEP_ADMIN_TWO_PERSON=false` was already refused outside `dev` and `test` by an earlier work package, and `platform.quality.review`
and `platform.requests.inspect` were already in `PLATFORM_PERMISSIONS` (WP-1.3): `settings.py` and `scopes.py` are
unchanged, and `test_prod_refuses_two_person_off` pins the first.

**Decisions a later work package must know.**

- **One lock order.** Every administrative write takes `pg_advisory_xact_lock(hashtextextended('lock:' ||
  tenant_id, 0))` first — submit, decide, cancel, expire, lock, unlock — then the tenant's row `for update`, then
  `admin_changes` rows, then the audit lock. A new kind of administrative change keeps that order.
- **Reasons added to the contract** (02 §21.2–§21.5 now list them): rule 2's `row`; `not_pending`, `expired`,
  `superseded` with `details.cause`, `kind_not_available`; settings' `if_match`, `invalid` (field paths only) and
  `mixed_owners`; `not_locked`, `not_switched_off`, `other_tenant`, `allowed_client`, `reason_length`,
  `purpose_length`, `release_moved`.
- **Who a row and an event name.** A binding a held change writes records the requester in `changed_by`; the audit
  event's actor is whoever confirmed it, with `requested_by`, `change_id` and `confirmed_by` in its details.
- **An operator's own request** is re-read in the operator's tenant (locked there, or no longer holding the
  permission by the subject record) in a transaction before the decision's own — one transaction holds one tenant.
  This is stricter than the step as first written, which re-read only a tenant's own administrator.
- **Every kind applies in its decision's transaction**, `pack_enable` included: `installer.enable(..., conn=…,
  confirmed=…)` writes in the caller's transaction, commits nothing and leaves dropping the caches to the kind's
  `after_commit` (`installer.changed()`). A held enable's `tenant.pack_changed` names the confirmer as actor, with
  `requested_by`, `change_id` and `confirmed_by`. A failure after the installer's writes leaves the pack not
  enabled and the change pending (`test_pack_enable_commits_with_its_decision`).
- **`?tenant_id=` is ignored for anyone but an operator**: a tenant administrator who names another tenant acts in
  their own. A lock is about a subject of the tenant acted on, so a lock "of another tenant's subject" by a
  non-operator is a lock in the caller's own tenant, and the other tenant is untouched.
- **A machine** is refused every administrative endpoint before any policy (`service.not_permitted`) except the
  lock, which it may use when it holds `platform.subjects.lock` — through `service:<client id>`, or through a role
  its account holds (04 §3.8): a service token carrying `access_admin` gets the seeded lock binding. It never
  unlocks. Whatever it is bound, **the resolver gives a service subject only what `scopes.machine_may_hold`
  allows** — a pack's permissions and `MACHINE_PERMISSIONS` — so a role binding of `platform.tenant.admin` gives a
  machine nothing (`test_a_machine_resolves_only_what_a_machine_may_hold`).
- **Operator-plane binding changes** (an operator permission named in any list) are asked for and confirmed by
  operators only, and the requester is re-checked for `platform.tenants.manage` (02 §21.2).
- **Rule 5 refuses only a change that makes it worse** — some administrators to none — and keeps the last binding
  of `platform.access.admin` (and, in the operator tenant, of `platform.tenants.manage`: `last_operator`) in every
  case. An operator cannot submit a binding change for another tenant at all (02 §6 gives `role-bindings` to
  `platform.access.admin`; an operator confirms, 02 §21.3), so the relief reaches whoever can still act in the
  tenant — an administrator who is on record as dormant, for instance — not an operator.
- **Request bodies** (02 §5): JSON parsed by `api.body.strict_loads` on every route (no `NaN`, no infinities, no
  integer outside 64 bits), body models strict (`StrictBody`), sentences measured after trimming, `If-Match` 1 to
  18 digits. **Refusals** carry `cause`, `problems` and `fields` besides `reason`, and nothing else (02 §4.1).
- **The webhook address is write-only** (02 §3.4, §21.3), and a closed change keeps only its masked form.
- **The control role writes only its session's tenant** in `control.tenants` and `control.service_clients`
  (03 §3); the seed and the dev-only `POST /v1/admin/tenants` write a tenant in its own session.
- **Reserved client ids** (the API's audience, Keycloak's built-in clients) are refused, and the command line's
  service-client commands take `--reason`.
- **Not built here, by plan:** the `change.waiting` notification (WP-11.2 adds a `NoticeSink` to
  `ChangeService.submit`); the hourly `admin_changes_expire` job (WP-7.x calls `ChangeService.expire_due`);
  `GET /v1/admin/tenants/{tenant_id}/packs` (M11); cancelling running workflows (`NoDurableWorkflows` answers 0 and
  logs `workflows.cancel_skipped` until WP-5.2).
