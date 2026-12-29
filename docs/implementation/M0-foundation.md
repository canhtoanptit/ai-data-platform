# M0 — Foundation

**Outcome.** A new developer runs three commands and has the existing data platform plus every platform
subsystem healthy; the `aep` project builds, lints, type-checks and tests in CI.

**Exit criteria** (specification, milestone 0):

- `make stack-up && make aep-up` succeeds on a clean checkout with no credentials.
- CI passes on a clean checkout: lint, types, import contracts, unit tests, integration tests.
- `GET /v1/health/live` and `/v1/health/ready` answer.

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-0.1 — Scaffold the `aep` project

**Goal.** Create the platform project with its tooling, foundational modules and a health endpoint.
**Size.** M · **Depends on.** nothing
**Read first.** [ADR-014](../decisions/ADR-014-repository-layout.md), [ADR-015](../decisions/ADR-015-async-python.md);
02 §1–§4 and §19; 05 §1.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Project `aep`, `requires-python = ">=3.12,<3.13"`, hatchling build with `packages = ["src/aep"]`, script `aep = "aep.cli:app"`. Runtime dependencies for this work package only: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `structlog`, `python-ulid`, `typer`. Dev group: `pytest`, `pytest-asyncio`, `pytest-cov`, `hypothesis`, `ruff`, `mypy`, `import-linter`, `httpx`. `[tool.uv] exclude-newer` set seven days before today. pytest: `asyncio_mode = "auto"`, markers `unit`, `integration`, `security`, `e2e`, `needs_time_skipping`; `pythonpath = ["../domain_packs"]`; `addopts = "--import-mode=importlib"` — several work packages add a test file with the same name in two directories (`test_discovery.py`, `test_retry.py`, `test_confirmation.py`, …) and the test directories carry no `__init__.py`, so without this pytest stops with "import file mismatch". |
| `aep/.python-version` | `3.12` |
| `aep/src/aep/__init__.py` | `__version__ = "1.0.0"` — the platform version packs declare compatibility against |
| `aep/src/aep/<module>/__init__.py` | An empty package for **every** module in the 05 §1 map, so import contracts can be declared now |
| `aep/src/aep/common/settings.py` | `Settings` with **every** variable in 02 §19, each with its "local" default and type, and `validate_for_env()`. Later work packages do not add variables: they add only the start-up refusals, validation and tests for the variables they use. |
| `aep/src/aep/common/ids.py` | `new_id(prefix)`, `is_id(value, prefix)`, the prefix table as an `Enum` |
| `aep/src/aep/common/hashing.py` | `canonical_json`, `sha256_hex` exactly as 02 §3.10 |
| `aep/src/aep/common/clock.py` | `Clock` protocol (`now() -> datetime`, UTC-aware), `SystemClock` |
| `aep/src/aep/common/errors.py` | `ErrorCategory`, `ErrorSpec`, `ERROR_CATALOGUE` (one entry per code of 02 §4.2; the row `plan.*` stands for every code of 02 §9.3 and is expanded to one entry each), `PlatformError`, `ErrorInfo` |
| `aep/src/aep/common/types.py` | `Actor`, `Taint`, `ExecutionBudget`, `UsageSummary`, `JsonValue` (02 §3). `Principal` and `RequestContext` arrive in WP-1.1. |
| `aep/src/aep/observability/logging.py` | structlog JSON configuration; `bind_request(request_id, trace_id, tenant_id)` |
| `aep/src/aep/api/main.py` | `create_app(container=None) -> FastAPI`; module-level `app` |
| `aep/src/aep/api/errors.py` | Exception handlers producing RFC 9457 bodies (02 §4.1) for `PlatformError`, validation errors and unexpected exceptions |
| `aep/src/aep/api/routers/health.py` | `GET /v1/health/live` → `{"status":"ok"}`; `GET /v1/health/ready` → `200` with an empty dependency report for now |
| `aep/src/aep/cli.py` | Typer app with `aep version` |
| `aep/.importlinter` | The layer contract (siblings joined with `:`), the `forbidden` pairs and the three further contracts in 05 §1. A `forbidden` contract naming a module that does not exist yet is added by the work package that creates the module. |
| `aep/Dockerfile` | Two-stage, same pattern as `api/Dockerfile`: non-root user, `python:3.12-slim`, `uv sync --locked --no-dev` in the builder |
| `aep/tests/conftest.py`, `aep/tests/support/determinism.py` | `settings` fixture; `FixedClock`, `SequentialIds`. `aep/tests/conftest.py` is the one conftest every test directory sees (`unit`, `integration`, `security`, `e2e`): shared fixtures are added there, or in a module under `aep/tests/support/` that it imports |
| `aep/README.md` | What the project is, how to run and test it |
| `.github/workflows/aep.yml` | Jobs: lint (`ruff check`, `ruff format --check`, `mypy --strict src`, `lint-imports`), unit tests with coverage. Third-party actions pinned by commit SHA. |
| `Makefile` | Add `aep-lint`, `aep-test`, `aep-dev` (07 §4) |
| `.gitignore` | Add `.dev/`, `aep/policies/build/`, `aep/evals/results/` |

### Specification notes

- `Settings` uses `env_prefix="AEP_"` and `extra="ignore"`. Defaults are the "local" column of 02 §19.
  `validate_for_env()` raises `ValueError` naming the offending variable for each prod-refusal rule listed
  under that table. `create_app` calls it.
- `AEP_CONTENT_CAPTURE` is typed as the three values `metadata_only` (default), `reference` and `full` (02 §19):
  any other value fails to load. `validate_for_env()` refuses `full` outside `dev`/`test` and nothing else —
  `reference` is allowed in every environment, because it keeps the exchange in the platform's own object
  store rather than on spans. The capture itself arrives in WP-7.1.
- `new_id("req")` returns `req_` + a 26-character ULID. Reject an unknown prefix with `ValueError`.
- `PlatformError.__init__(code, message=None, *, details=None)` looks the code up in the catalogue and raises
  `KeyError` at construction for an unknown code. `to_error_info()` returns the `ErrorInfo`.
- The unexpected-exception handler returns `internal.error` with only `request_id` and `trace_id` — never the
  exception text. It logs the exception class and stack server-side.
- Problem `type` is `https://aep.example/errors/<code>`.
- The correlation middleware is minimal here: generate `req_…`, set `X-Request-Id`, bind the logger. Trace
  handling arrives in WP-7.1; until then `trace_id` is 32 zeros.

### Tests (`aep/tests/unit/`)

| File | Cases |
|---|---|
| `test_settings.py` | `test_defaults_load_without_env`; `test_prod_refuses_static_policy`; `…_fake_model_gateway`; `…_auto_approve`; `…_autoload`; `…_dev_database_password`; `…_dev_gateway_key`; `…_full_content_capture`; `test_content_capture_accepts_three_values` (`metadata_only`, `reference`, `full` load in `dev`/`test`; any other value is a validation error); `test_prod_allows_reference_content_capture` (`reference` passes `validate_for_env()` in `prod`; `full` is the refusal above); `test_allowed_clients_default` (`AEP_AUTH_ALLOWED_CLIENTS` is `aep-portal,aep-console,aep-dev-cli`) |
| `test_ids.py` | `test_format_and_prefix`; `test_unknown_prefix_rejected`; `test_ids_sort_by_creation_time` |
| `test_hashing.py` | `test_key_order_does_not_matter`; `test_unicode_preserved`; `test_nan_rejected`; `test_known_answer` (a fixed input with its expected SHA-256 hard-coded) |
| `test_errors.py` | `test_catalogue_is_complete` (compares the dict's keys with the codes parsed from `docs/platform/02-contracts.md` §4.2, the row `plan.*` expanded to the codes listed in §9.3); `test_unknown_code_raises`; `test_every_raised_code_is_catalogued` (scans `aep/src` and `domain_packs` for string literals passed to `PlatformError(` and `ToolError(` and checks each against the catalogue — it keeps passing as later work packages add code); `test_problem_details_shape`; `test_unexpected_exception_hides_message` |
| `test_health.py` | `test_live`; `test_ready` |
| `test_import_contracts.py` | Runs `lint-imports` as a subprocess and asserts exit code 0 |

### Acceptance

```bash
cd aep && uv sync && uv run ruff check . && uv run ruff format --check . \
  && uv run mypy --strict src && uv run lint-imports && uv run pytest -m unit --cov=aep --cov-fail-under=85
docker build -t aep:dev aep
docker run --rm -e AEP_ENV=dev -p 8100:8100 aep:dev uvicorn aep.api.main:app --host 0.0.0.0 --port 8100 &
curl -fsS localhost:8100/v1/health/live      # {"status":"ok"}
```

### Out of scope

Database, authentication, any business endpoint, telemetry export.

### Pitfalls

- A directory or package called `platform` shadows the standard library. Do not create one.
- `uv run --env-file` fails on a missing file; follow the root Makefile's existing `$(if $(wildcard .env),…)` pattern.
- Keep `aep/` a separate uv project with its own lock file, as `api/` is. Do not add it to the root project.

---

## WP-0.2 — Local infrastructure

**Goal.** Add the platform's subsystems to Docker Compose so `make aep-up` brings them up healthy with no credentials.
**Size.** L · **Depends on.** WP-0.1
**Read first.** 07 §2–§4 (the Compose file, init script and LiteLLM configuration are given there); 04 §2 (realm design)
and §3.8 (machine callers); 01 §5.

### Deliverables

| File | Content |
|---|---|
| `docker-compose.yml` | One change: `postgres.image` → `pgvector/pgvector:0.8.7-pg16` |
| `deploy/compose/aep.yml` | As 07 §2.3, without `temporal` and `aep-worker` (added in WP-5.2) and with `aep-migrate` running `aep version` until WP-0.3 (WP-0.3 gives it the command and the environment of 07 §2.3) |
| `deploy/postgres/init-aep.sh` | As 07 §3.1 |
| `deploy/keycloak/aep-realm.json` | Realm per 04 §2.1–§2.4 |
| `deploy/keycloak/bootstrap.py` | Applies through the admin REST API, idempotently, what the export does not carry (07 §3.4): each organization's groups, the realm role assigned to each group, each user's organizations and groups, the service client `kb-sync-acme` with its own roles mapper. Standard library and `httpx` only. `make aep-up` runs it after Keycloak is healthy |
| `deploy/litellm/config.mock.yaml`, `config.live.yaml` | As 07 §3.2, §3.3 |
| `aep/src/aep/devtools/mock_llm.py` | A minimal OpenAI-compatible server: `GET /health`; `POST /v1/chat/completions` → HTTP 422 `{"error":{"message":"no fixture matched"}}`; `POST /v1/embeddings` → HTTP 501. Completed in WP-2.2. |
| `aep/src/aep/devtools/dev_keys.py` | `generate_dev_keys()`, also runnable as `python -m aep.devtools.dev_keys`: writes an RSA-2048 private key to `AEP_TXN_SIGNING_KEY_FILE` (default `.dev/txn_signing_key.pem`, mode `0600`) if absent. `make aep-up` needs it before the transaction-token service exists, so it is delivered here; WP-5.4 adds the `aep dev keys` command that calls the same function |
| `aep/policies/platform/authz.rego` | A placeholder that denies everything: `package aep.authz` with `decision := {"allow": false, "reasons": ["policy.not_installed"], "obligations": {}, "policy_revision": "bootstrap"}`. Replaced in WP-3.1. |
| `Makefile` | `COMPOSE_AEP`; `aep-dev-keys`, `aep-policies` (for now: copy `aep/policies/platform` to `aep/policies/build/platform`), `aep-up`, `aep-down`, `aep-reset-identity`, `aep-token` |
| `.env.example` | A new section listing every new variable with its default, commented out, in the file's existing style |
| `docs/platform/07-deployment-operations.md` | Update image references to `tag@sha256:digest` once pulled; record any tag that had to change |

### Specification notes

- **Verify every image tag by pulling it.** If a tag does not exist, use the newest patch release of the same
  minor line, and say so in the report. After pulling, pin by digest.
- **Authoring the realm file.** Do not hand-write it. Start Keycloak, create the realm through the admin
  console or `kcadm.sh` following 04 §2, then export
  (`/opt/keycloak/bin/kc.sh export --realm aep --users realm_file --file /tmp/aep-realm.json`) and commit the
  result. Then prove it by dropping the `keycloak` database and starting from the file alone.
- The realm must: enable Organizations; define organizations `acme` and `globex`; give each organization one
  group per role of 04 §2.3 that its users need, with that realm role assigned **to the group**, and the
  groups `/teams/early_stage` and `/teams/late_stage` in `acme`; assign no realm role to any user directly;
  set the organization membership mapper's `addOrganizationId` to true and add the organization group
  membership mapper to the same scope with *Add group role mappings* on; put **no** roles or attribute mapper
  on the `aep` client scope; contain the nine users of 04 §2.4 (`olga`, the use case's owner, with the role `usecase_owner` in `acme`, is defined in the same way as the others) with password `password` — `heidi` a member
  of both organizations with different groups in each; contain the confidential client `aep-console` beside `aep-portal` (04 §2.1: authorization-code flow
  with PKCE (S256); the fixed development client secret `aep-console-dev-secret`, which the compose file gives the
  console as its default (07 §2.3); redirect URI `http://localhost:3100/auth/callback`,
  post-logout redirect URI `http://localhost:3100/`; back-channel logout URL
  `http://aep-console:3100/auth/backchannel-logout` with the session id required; default scopes
  `openid profile aep`, optional scope `organization`); contain the dev-only `aep-dev-cli` client with direct
  access grants; contain the confidential client `kb-sync-acme` with a service account holding
  `knowledge_publisher`, every user flow off, and a mapper that puts the service account's realm roles in
  `roles`. Keep group self-service off and leave unmanaged user attributes disabled.
- **Settle four facts about the pinned Keycloak by test, and record the answers in your report.** The design
  rests on documentation that could not be exercised when it was written (deep dive 07 §9):
  1. a role assigned to an organization's group appears at `organization.<alias>.realm_access.roles` of an
     access token, and the group at `organization.<alias>.groups`, when the scope `organization` is requested;
  2. which of organizations, their groups, group role assignments and memberships survive
     `kc.sh export` / import — whatever does not is `bootstrap.py`'s job, and say which;
  3. a client-credentials token of `kb-sync-acme` carries a `client_id` claim equal to its `azp`; whether a
     person's token carries a `client_id` claim at all (the platform tells people from machines by which
     list `azp` is on, so it works either way — but if people's tokens carry it, the refusal of "a person's
     token obtained through a service client" rests on that client's user flows being off, and 04 §3.8 must
     say so); and whether
     it carries an `organization` claim when the service account is made a member of `acme` (the platform
     works either way — 04 §3.8 — but the answer goes in 04 §3.8 and deep dive 07 §9);
  4. a signed-in user cannot add themselves to a group or change which groups they are in through the
     account console or the account REST API.
  If (1) is false in the pinned version, stop and report: the fallback is to bind permissions to
  `group:` principals and leave roles empty (04 §2.3), which changes the seed and the packs' defaults and
  must be decided, not improvised. Access tokens must carry `auth_time` — the
  platform refuses a high-impact approval decision from a sign-in older than the tenant's limit (02 §13.3
  rule 7). Keycloak sets the claim from the session; confirm it is present in access tokens of both the
  browser client and the direct-grant client, and add an `auth_time` protocol mapper to the `aep` client
  scope if it is not. Each `make aep-token` call starts a new session, so its `auth_time` is the present.
- `make aep-token USER=alice` posts to
  `http://localhost:8180/realms/aep/protocol/openid-connect/token` with `grant_type=password`,
  `client_id=aep-dev-cli`, `scope=openid organization aep` and prints `access_token`. `ORG=<alias>` replaces
  the scope `organization` with `organization:<alias>` — `heidi` needs it. `CLIENT=<client id>` returns a
  client-credentials token of that client instead (secret from `.env`).
- If a health check in 07 §2.3 cannot work because the image lacks the binary it calls, remove that health
  check, change dependants to `service_started`, and note it in the report and in 07.
- The existing stack must be unaffected: `make stack-up` alone still starts only `postgres`, `api`, `web`.

### Tests

`aep/tests/e2e/test_stack_smoke.py` (marker `e2e`):

| Case | Asserts |
|---|---|
| `test_databases_and_roles_exist` | `aep`, `aep_test`, `keycloak`, `litellm` exist; the six `aep_*` roles (`aep_purge` among them) and `cube_reader` exist; `aep_ops` has `rolbypassrls`, the others do not, and none of `aep_app`, `aep_control`, `aep_purge` is a member of another role; `vector` is installed in `aep` |
| `test_keycloak_token_shape` | For `alice`: `iss` is `http://localhost:8180/realms/aep`; `aud` contains `aep-api`; `organization` has the single key `acme`; `organization.acme.realm_access.roles` contains `collections_analyst`; `organization.acme.groups` contains `/teams/early_stage`; `auth_time` is an integer within 60 seconds of now |
| `test_no_realm_wide_role_or_attribute_claims` | For `alice` and `heidi`: the token has no `roles`, `realm_access`, `team` or `department` claim at its top level |
| `test_console_client_and_owner_exist` | The realm file defines the confidential client `aep-console` with redirect URI `http://localhost:3100/auth/callback`, and `olga`'s token has `usecase_owner` in `organization.acme.realm_access.roles` and no other role of `acme` than `employee` |
| `test_dave_is_in_globex` | `organization` has the single key `globex` |
| `test_member_of_two_organizations_gets_each_ones_roles_only` | `heidi` with `ORG=acme`: roles `["employee"]`, no `hr_staff`. With `ORG=globex`: roles include `hr_staff`. With both organizations requested: two keys in `organization` |
| `test_user_cannot_change_own_groups` | As `alice`, with her own token, every account-API call that could add or remove a group membership is refused; her next token has the same groups |
| `test_service_client_token_shape` | `CLIENT=kb-sync-acme`: `client_id == azp == "kb-sync-acme"`; `roles` contains `knowledge_publisher`; record whether `organization` is present |
| `test_bootstrap_is_idempotent` | Running `bootstrap.py` twice changes nothing the second time |
| `test_opa_answers` | `POST /v1/data/aep/authz/decision` returns `result.allow == false` |
| `test_litellm_live` | `GET /health/liveliness` is 200 |
| `test_litellm_routes_to_mock` | A chat completion for `general-reasoning` with the master key fails with an upstream error mentioning the mock's message — proving the route |
| `test_valkey_ping` | `PING` → `PONG` |

### Acceptance

```bash
make stack-up && make local-build && make api-test        # the existing platform still works on the new image
make aep-up                                               # exits 0 with everything healthy
make aep-token USER=alice | cut -d. -f2 | base64 -d 2>/dev/null | python -m json.tool
cd aep && uv run pytest -m e2e tests/e2e/test_stack_smoke.py
make aep-down && docker compose ps                        # postgres, api, web still running
```

### Out of scope

Temporal, the engineering-workbench stack (WP-10.3), Cube configuration (WP-9.1 — the `cube` service may be left out of the file until then),
Kubernetes.

### Pitfalls

- Keycloak imports a realm only if it does not exist. After changing the JSON, `make aep-reset-identity`.
- The token's `iss` is the browser-facing URL (`localhost:8180`), while containers fetch keys from
  `keycloak:8080`. Both are intended (04 §3.1).
- `LITELLM_MASTER_KEY` must begin with `sk-`. Never change `LITELLM_SALT_KEY` after the first start.
- An existing `pgdata` volume will not re-run image init scripts — that is why `db-init` is a job, not an init script.
- The group mapper reports nothing unless it sits in the same client scope as the membership mapper and has
  *Add group role mappings* on. The symptom is a token whose organization entry has an `id` and no roles —
  and, later, a platform in which nobody may do anything.
- Do not add a realm-roles or user-attribute mapper to the `aep` scope "to make a test pass". A role at the
  top of a person's token is the same in every organization they belong to; the design reads none (04 §2.1).

---

## WP-0.3 — Storage foundation, tenancy and audit

**Goal.** Database access with enforced tenant isolation, the first migration, and the audit emitter.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-0.2
**Read first.** 03 §1–§3, §9, §12; 04 §5, §11; [ADR-005](../decisions/ADR-005-tenant-isolation.md); 02 §16.2,
§21.6 (`TENANT_DATA_MAP` only).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `sqlalchemy[asyncio]>=2`, `asyncpg`, `alembic`, `psycopg[binary]` |
| `aep/alembic.ini`, `aep/migrations/env.py` | Synchronous Alembic using `AEP_DB_MIGRATIONS_URL` |
| `aep/migrations/_helpers.py` | `rls(table, *, auditor_read=False)` — `table` is the schema-qualified name, `"runtime.requests"`; emits `enable` and `force row level security`, the `tenant_isolation` and `tenant_purge` policies of 03 §2.1 and, with `auditor_read=True`, the `auditor_read` policy; and `apply_grants()` — executes the grant block of 03 §12 plus `purge_grants()`, skipping a statement whose table does not exist (`to_regclass(...) is null`), so it is idempotent and runs at any revision. Every migration that creates a tenant table uses `rls()` and ends with `apply_grants()`. |
| `aep/migrations/versions/0001_base.py` | 03 §3 and §9 verbatim via `op.execute`; `rls()` on each tenant-scoped table of the migration (the audit table's own policies of 03 §9 are written out); `apply_grants()` as its last statement. First statement: assert the `vector` extension exists. |
| `aep/src/aep/storage/engine.py` | `Engines` holding three async engines: runtime, control, ops |
| `aep/src/aep/storage/session.py` | `tenant_session(tenant_id)`, `control_session(tenant_id=None)`, `platform_session()`, `ops_session(job_name)`, `purge_session(tenant_id)` — async context managers yielding an `AsyncConnection` inside a transaction. `platform_session()` is a session on the request-path role with `app.tenant_id = '_platform'`, for what the runtime records on its own account (`auth.denied`, a system model call); `control_session("_platform")` is the control-plane equivalent (03 §2.1 "The platform's own rows"). `purge_session` connects with `AEP_DB_PURGE_URL` (an engine created on first use and only by the purge command; the setting has a default in `dev`/`test` only, which `Settings` already carries) and sets the tenant exactly as `tenant_session` does |
| `aep/src/aep/storage/tables.py` | SQLAlchemy Core `Table` definitions matching the DDL (extended by each migration-bearing work package) |
| `aep/src/aep/storage/repositories/tenants.py` | `get(tenant_id)`, `list(include_system=False)`, `create(...)`, `create_system(tenant_id, display_name)` (`system = true`, status `active`, a zero budget — for the evaluation, containment and canary tenants, which are never provisioned), `update_settings(..., expected_version)`, `set_status(...)`, `exists_in_any_status(tenant_id)` |
| `aep/src/aep/storage/tenant_data.py` | `Store`, `TENANT_DATA_MAP`, `RLS_EXEMPT`, `POLICY_EXCEPTIONS` (the policies that are not a tenant comparison, each with its reason, exactly as 03 §2.1 lists them: `tenant_admin` on `control.tenants`, and `auditor_read` — `for select to aep_auditor using (true)` — on `audit.audit_events` and on each runtime table that role is granted in 03 §12), `purge_order()`, `purge_grants() -> list[str]` (03 §12) with the tables of migration 0001. Every later work package that adds a tenant-scoped table adds its entry to `TENANT_DATA_MAP` in the same change (00-plan rule 4 allows the edit); `apply_grants()` at the end of its migration then grants the purge role the new table |
| `aep/src/aep/observability/audit.py` | `AuditEmitter.emit(conn, event: AuditEvent)` implementing the chain of 03 §9.1; `AuditEmitter.emit_platform(event)`, which opens its own `platform_session()` transaction and writes the event under `_platform`; `verify_chain(conn, tenant_id)` |
| `aep/src/aep/observability/counters.py` | A minimal in-process counter registry: `inc(name, **labels)` and `value(name, **labels) -> int` (a dict keyed by name and sorted labels; `reset()` for tests). Work packages that must count something before the metrics module exists (WP-1.5, WP-2.1) use it, and their tests read it with `value`. WP-7.1 exports these counters as metrics |
| `aep/src/aep/cli.py` | `aep db upgrade`, `aep audit verify --tenant`, `aep dev seed` |
| `aep/src/aep/devtools/seed.py` | Idempotent: tenants `acme` and `globex`, status `active`; the tenant-plane role bindings of 04 §2.3 for the `platform.*` permissions only (`source='platform'`; pack permissions arrive through `installer.enable` in WP-1.3 — 04 §2.3 "Where each seed comes from"), among them `platform.quality.review` → `role:data_steward` and `platform.requests.inspect` → `role:auditor`, for both; the operator bindings (`platform_admin`, `registry_approver`) **for the operator tenant only** — and, so that scenario S66 has something to defeat, a `role:platform_admin` binding of `platform.killswitch` written straight into `globex`, which the resolver must ignore; the service client `kb-sync-acme` registered to `acme` |
| `aep/src/aep/api/routers/health.py` | `ready` now checks the runtime database |
| `deploy/compose/aep.yml` | `aep-migrate` runs `alembic upgrade head && aep dev seed`, with the environment of 07 §2.3: the migrations URL, the control and ops URLs (service name `postgres`, not `localhost`), `AEP_PACKS_DIR`, `AEP_PACKS_AUTOLOAD` and the read-only packs volume. WP-1.3's seed needs them to install and enable the autoloaded packs |
| `Makefile` | Add `aep-test-int` (07 §4): `pytest -m "integration or security"` against the Compose `postgres`, `opa` and `valkey`. The target exports `AEP_TEST_ADMIN_DB_URL` for the Compose Postgres superuser when it is not already set — without it the database tests would skip and the run would look green |
| `aep/tests/conftest.py` (extended), `aep/tests/support/db.py` | `db` (session-scoped: migrate `aep_test`) and the `tenant_session` helper, in `tests/support/db.py` and exposed as fixtures by `aep/tests/conftest.py`, so `integration`, `security` and `e2e` tests all see them. These helpers need a connection that row security does not bind: the tables are under *forced* row security, which holds the owner too (03 §2.1), and nobody but the purge role may delete an audit row. So cleanup, and every test step that inserts a row directly or tampers with one, uses `admin_conn()` from `tests/support/db.py` — a superuser connection read from `AEP_TEST_ADMIN_DB_URL` (02 §19; the local Compose Postgres superuser; set in CI). It exists only in tests: nothing under `aep/src` reads that variable. Per-test cleanup deletes, through it, every row **except** the seed rows: `control.tenants` rows `_platform`, `acme`, `globex` and the operator tenant, the `source = 'platform'` role bindings and the service client `kb-sync-acme`; the fixture `reseed()` (from `tests/support/db.py`) re-runs the idempotent seed of `devtools/seed.py` and is what a test calls after it has changed one of those rows, and the cleanup calls it once per session. A test that needs another state inserts its own rows and removes them |
| `.github/workflows/aep.yml` | Integration job with a Postgres service (`pgvector/pgvector:0.8.7-pg16`) running `init-aep.sh`, with `AEP_TEST_ADMIN_DB_URL` set to that service's superuser: without it the database tests cannot clean up, and a skipped test fails the job |

### Specification notes

- `tenant_session` begins a transaction, executes `select set_config('app.tenant_id', :t, true)`, yields, and
  commits or rolls back. It validates the tenant-id pattern first and refuses `_platform`, so a tenant id that came out of a token can never select the platform's rows. Never
  `set_config(..., false)`: a session-level setting survives on a pooled connection and becomes the next
  request's tenant.
- The runtime engine sets `statement_timeout` to `AEP_DB_STATEMENT_TIMEOUT_MS` on connect (the setting
  exists with its default of 10 000). The control and ops engines do not: migrations and sweeps run long.
- Migration 0001 also asserts `server_version_num >= 160005` (03 §2.1 rule 4) with a message naming the
  reason. No statement in `aep/src` or `aep/migrations` issues `SET ROLE`, `SET SESSION AUTHORIZATION` or
  creates a `SECURITY DEFINER` function; a view over a tenant-scoped table is created
  `with (security_invoker = true)`.
- `control_session` uses the control engine. With a `tenant_id` it also sets the tenant setting (needed to write
  tenant-scoped control tables under row-level security); without one it can touch only global tables. It
  accepts `"_platform"` (a registry transition, a platform audit event); `platform_session()` is the same for
  the request-path role.
- `ops_session(job_name)` uses the bypass role. `job_name` must be in `ALLOWED_OPS_JOBS` — a frozenset in the
  same module, initially `{"retention_sweep", "usage_rollup", "audit_export", "janitor"}`. Anything else raises.
  A job that handles tenants one at a time lists them once through the ops session and then opens a
  `tenant_session` for each; the bypass role is for the statement that has to span tenants, not for
  convenience (04 §5 rule 2).
- Use Core, not the ORM. Repositories return Pydantic models; no SQLAlchemy object crosses a module boundary.
- `AuditEvent` is a Pydantic model with the columns of `audit.audit_events` minus `seq`, `prev_hash`,
  `event_hash`; `event_type` is validated against the catalogue (02 §16.2), kept as a `frozenset` in the module.
- The emitter is called **inside the caller's transaction** — the event commits or rolls back with the state
  change it describes. A second `app.tenant_id` in one transaction would trip the policy's `with check`, so an
  event written to a tenant's trail *and* under `_platform` is two transactions: the tenant's with the change,
  then `emit_platform(event)` once that has committed. If the second fails it is logged and counted
  (`counters.inc("platform_audit_copy_failed")`) and the tenant's
  trail is complete without it (03 §2.1). Model calls of a system context (tenant `_platform`) are stored
  through `platform_session()`.
- `verify_chain` streams rows in `seq` order, recomputes each hash and returns the first mismatching `seq` or `None`.

### Tests

`aep/tests/integration/test_tenancy.py`:

| Case | Asserts |
|---|---|
| `test_no_tenant_setting_sees_nothing` | A raw runtime connection with no setting selects zero rows from `control.role_bindings` and cannot insert (S05) |
| `test_tenant_sees_only_its_rows` | Rows for `acme` and `globex`; each session sees only its own |
| `test_cannot_insert_for_another_tenant` | Insert with a mismatched `tenant_id` is rejected by the policy |
| `test_runtime_role_cannot_write_control` | `aep_app` insert into `control.tenants` → permission denied |
| `test_platform_tenant_cannot_be_used` | `tenant_session("_platform")` raises |
| `test_platform_session_writes_platform_rows` | Through `platform_session()` and through `control_session("_platform")` an audit event under `_platform` is written and read back; `AuditEmitter.emit_platform(event)` writes one under `_platform` in its own transaction; a session on `acme` cannot read it |
| `test_seed_binds_review_and_inspect_permissions` | After `aep dev seed`, `acme` has `source = 'platform'` bindings `platform.quality.review` → `role:data_steward` and `platform.requests.inspect` → `role:auditor`; `globex` has them too; re-running the seed adds no row |
| `test_ops_session_requires_allowed_job` | Unknown job name raises before any query |
| `test_every_tenant_table_is_isolated` | Reflect the catalogue: every table with a `tenant_id` column is in `TENANT_DATA_MAP`; unless it is in `RLS_EXEMPT`, it has row security enabled **and forced**, and **every** policy on it is a tenant policy — each expression it has (`using`; `with check` where its command takes one) is the comparison of `tenant_id` with `app.tenant_id`, alone or AND-ed with more, never with an OR (a policy in `POLICY_EXCEPTIONS` excepted); it has the `tenant_purge` policy unless it is marked `keep` (the audit table has the same expression as two policies, `tenant_purge_select` and `tenant_purge_delete`, and the test accepts those two instead); it has an index whose first column is `tenant_id`. Runs against the migrated head, so it covers every later migration without being edited |
| `test_request_path_roles_cannot_bypass` | `aep_app`, `aep_control` and `aep_purge` are neither superuser nor `BYPASSRLS`, and `pg_auth_members` gives none of them a role that is |
| `test_purge_role_matches_the_map` | The tables on which `aep_purge` holds DELETE are exactly the entries of `TENANT_DATA_MAP` that are not marked `keep` and not in `RLS_EXEMPT`; it holds INSERT or UPDATE on nothing; it holds nothing on a table without a row policy (`control.service_clients` among them) |
| `test_purge_session_is_confined_to_its_tenant` | With `acme` made purgeable in the test (status `offboarding`, `purge_after` in the past, `purge_authorised` set now): in `purge_session("acme")`, `delete from runtime.subjects` removes `acme`'s rows and leaves `globex`'s; `select` shows no `globex` row; with no tenant set, a delete removes nothing |
| `test_purge_role_can_touch_nothing_of_a_tenant_that_may_not_be_purged` | In `purge_session("acme")`, one condition missing at a time — `acme` is `active`; `purge_after` is in the future; `purge_authorised` is null; it is eight days old — `select count(*)` is 0 and a delete removes nothing, on `runtime.subjects` and on `audit.audit_events` (the only tenant tables at migration 0001). The role cannot update `control.tenants` to make it otherwise |
| `test_only_the_purge_role_can_delete_audit_rows` | A delete on `audit.audit_events` fails for `aep_app`, `aep_control` and `aep_ops`; an update fails for all four, `aep_purge` included |
| `test_no_definer_functions_and_views_run_as_caller` | No function in the five schemas is `SECURITY DEFINER`; a view whose base table has a `tenant_id` column has `security_invoker=true` |
| `test_decider_constraints` | Inserted through `admin_conn()`, so that it is the constraint and not a row policy that answers: a `subject_locks` row lifted by its locker, an `admin_changes` row applied by its requester, and a `purge_authorised` whose requester and confirmer are the same, are rejected by the database |
| `test_statement_timeout_on_runtime_pool` | `select pg_sleep(…)` beyond the limit fails on the runtime engine and not on the ops engine |

`aep/tests/integration/test_audit.py`:

| Case | Asserts |
|---|---|
| `test_chain_is_gapless_under_concurrency` | 50 events from 10 concurrent tasks → `seq` 1..50, chain verifies |
| `test_chains_are_per_tenant` | Two tenants each start at `seq = 1` |
| `test_update_and_delete_are_denied` | As `aep_app` and `aep_control`: `UPDATE` and `DELETE` raise (S26) |
| `test_tampering_is_detected` | Modify a row through `admin_conn()` — no application role can, and under forced row security neither can the owner → `verify_chain` returns that `seq` |
| `test_unknown_event_type_rejected` | Validation error before any SQL |
| `test_rollback_removes_event` | An exception in the surrounding transaction leaves no audit row |

`aep/tests/integration/test_migrations.py`: `test_upgrade_from_empty`; `test_tables_match_definitions`
(reflect the database and compare with `storage/tables.py`: same tables, columns, nullability).

### Acceptance

```bash
make aep-up
cd aep && uv run pytest -m "unit or integration"
uv run aep audit verify --tenant acme           # "chain ok: 0 events" or a count
curl -fsS localhost:8100/v1/health/ready
```

### Out of scope

Any table beyond migration 0001. Retention jobs. Audit export.

### Pitfalls

- `FORCE ROW LEVEL SECURITY` matters: without it the table owner bypasses the policy and tests run as the owner pass falsely.
  Run isolation tests as `aep_app`.
- `control.service_clients` is the one table with a `tenant_id` and no tenant policy — it is read before a
  tenant is known. It is in `RLS_EXEMPT` with that reason; do not add a second exception without one. For
  the same reason the purge role is granted nothing on it.
- The row-security pattern is two policies per table (03 §2.1): `tenant_isolation` for the request-path
  roles and `tenant_purge` for the purge role, whose extra condition is the function
  `control.purge_allowed`. Create that function in migration 0001, as an ordinary (invoker's rights) SQL
  function, before the first policy that uses it; `rls()` (in `_helpers.py`) emits both policies — and, for
  the tables 03 §12 grants to `aep_auditor`, the `auditor_read` policy that role needs to see anything under
  forced row security. Every migration uses it; the migration that creates such a table passes
  `auditor_read=True`. The audit table's own variant (select and insert policies for the request-path roles,
  `tenant_purge_select` and `tenant_purge_delete`, 03 §9) is written out in migration 0001. On a `control`
  table `rls()` still emits `for all`: the request-path role's grants there are read-only, so the policy
  gives it no more than `select`.
- Migration 0001 runs `apply_grants()` before the tables of later migrations exist; it skips their
  statements, and each later migration runs it again.
- `control.tenants.status` defaults to `provisioning`. The seed and the test fixtures insert `active`
  explicitly; a tenant left `provisioning` serves nobody, which is what a half-made tenant should do.
- `set_config(..., true)` is transaction-local. Outside a transaction it has no lasting effect — always inside `begin()`.
- `asyncpg` does not accept multiple statements in one `execute`; migrations use the synchronous driver, so
  `op.execute` with a multi-statement string is fine there only.
- `hashtextextended` returns `bigint`, which is what `pg_advisory_xact_lock` wants; `hashtext` returns `int4` and
  collides more often.
