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
| `aep/pyproject.toml` | Project `aep`, `requires-python = ">=3.12,<3.13"`, hatchling build with `packages = ["src/aep"]`, script `aep = "aep.cli:app"`. Runtime dependencies for this work package only: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `structlog`, `python-ulid`, `typer`. Dev group: `pytest`, `pytest-asyncio`, `pytest-cov`, `hypothesis`, `ruff`, `mypy`, `import-linter`, `httpx`. `[tool.uv] exclude-newer` set seven days before today. pytest: `asyncio_mode = "auto"`, markers `unit`, `integration`, `security`, `e2e`, `needs_time_skipping`; `pythonpath = ["../domain_packs"]`. |
| `aep/.python-version` | `3.12` |
| `aep/src/aep/__init__.py` | `__version__ = "1.0.0"` — the platform version packs declare compatibility against |
| `aep/src/aep/<module>/__init__.py` | An empty package for **every** module in the 05 §1 map, so import contracts can be declared now |
| `aep/src/aep/common/settings.py` | `Settings` with every variable in 02 §19 and `validate_for_env()` |
| `aep/src/aep/common/ids.py` | `new_id(prefix)`, `is_id(value, prefix)`, the prefix table as an `Enum` |
| `aep/src/aep/common/hashing.py` | `canonical_json`, `sha256_hex` exactly as 02 §3.10 |
| `aep/src/aep/common/clock.py` | `Clock` protocol (`now() -> datetime`, UTC-aware), `SystemClock` |
| `aep/src/aep/common/errors.py` | `ErrorCategory`, `ErrorSpec`, `ERROR_CATALOGUE` (every row of 02 §4.2), `PlatformError`, `ErrorInfo` |
| `aep/src/aep/common/types.py` | `Actor`, `Taint`, `ExecutionBudget`, `UsageSummary`, `JsonValue` (02 §3). `Principal` and `RequestContext` arrive in WP-1.1. |
| `aep/src/aep/observability/logging.py` | structlog JSON configuration; `bind_request(request_id, trace_id, tenant_id)` |
| `aep/src/aep/api/main.py` | `create_app(container=None) -> FastAPI`; module-level `app` |
| `aep/src/aep/api/errors.py` | Exception handlers producing RFC 9457 bodies (02 §4.1) for `PlatformError`, validation errors and unexpected exceptions |
| `aep/src/aep/api/routers/health.py` | `GET /v1/health/live` → `{"status":"ok"}`; `GET /v1/health/ready` → `200` with an empty dependency report for now |
| `aep/src/aep/cli.py` | Typer app with `aep version` |
| `aep/.importlinter` | The layer contract (siblings joined with `:`), the `forbidden` pairs and the three further contracts in 05 §1. A `forbidden` contract naming a module that does not exist yet is added by the work package that creates the module. |
| `aep/Dockerfile` | Two-stage, same pattern as `api/Dockerfile`: non-root user, `python:3.12-slim`, `uv sync --locked --no-dev` in the builder |
| `aep/tests/conftest.py`, `aep/tests/support/determinism.py` | `settings` fixture; `FixedClock`, `SequentialIds` |
| `aep/README.md` | What the project is, how to run and test it |
| `.github/workflows/aep.yml` | Jobs: lint (`ruff check`, `ruff format --check`, `mypy --strict src`, `lint-imports`), unit tests with coverage. Third-party actions pinned by commit SHA. |
| `Makefile` | Add `aep-lint`, `aep-test`, `aep-dev` (07 §4) |
| `.gitignore` | Add `.dev/`, `aep/policies/build/`, `aep/evals/results/` |

### Specification notes

- `Settings` uses `env_prefix="AEP_"` and `extra="ignore"`. Defaults are the "local" column of 02 §19.
  `validate_for_env()` raises `ValueError` naming the offending variable for each prod-refusal rule listed
  under that table. `create_app` calls it.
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
| `test_settings.py` | `test_defaults_load_without_env`; `test_prod_refuses_static_policy`; `…_fake_model_gateway`; `…_auto_approve`; `…_autoload`; `…_dev_database_password`; `…_dev_gateway_key`; `…_full_content_capture` |
| `test_ids.py` | `test_format_and_prefix`; `test_unknown_prefix_rejected`; `test_ids_sort_by_creation_time` |
| `test_hashing.py` | `test_key_order_does_not_matter`; `test_unicode_preserved`; `test_nan_rejected`; `test_known_answer` (a fixed input with its expected SHA-256 hard-coded) |
| `test_errors.py` | `test_catalogue_is_complete` (compares the dict's keys with the codes parsed from `docs/platform/02-contracts.md` §4.2); `test_unknown_code_raises`; `test_every_raised_code_is_catalogued` (scans `aep/src` and `domain_packs` for string literals passed to `PlatformError(` and `ToolError(` and checks each against the catalogue — it keeps passing as later work packages add code); `test_problem_details_shape`; `test_unexpected_exception_hides_message` |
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
**Read first.** 07 §2–§4 (the Compose file, init script and LiteLLM configuration are given there); 04 §2 (realm design);
01 §5.

### Deliverables

| File | Content |
|---|---|
| `docker-compose.yml` | One change: `postgres.image` → `pgvector/pgvector:0.8.7-pg16` |
| `deploy/compose/aep.yml` | As 07 §2.3, without `temporal` and `aep-worker` (added in WP-5.2) and with `aep-migrate` running `aep version` until WP-0.3 |
| `deploy/postgres/init-aep.sh` | As 07 §3.1 |
| `deploy/keycloak/aep-realm.json` | Realm per 04 §2.1–§2.4 |
| `deploy/litellm/config.mock.yaml`, `config.live.yaml` | As 07 §3.2, §3.3 |
| `aep/src/aep/devtools/mock_llm.py` | A minimal OpenAI-compatible server: `GET /health`; `POST /v1/chat/completions` → HTTP 422 `{"error":{"message":"no fixture matched"}}`; `POST /v1/embeddings` → HTTP 501. Completed in WP-2.2. |
| `aep/src/aep/devtools/dev_keys.py` | Generates an RSA-2048 key pair into `.dev/` if absent |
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
- The realm must: enable Organizations; define organizations `acme` and `globex` with their members; declare
  `team` and `department` as managed user-profile attributes; set the organization membership mapper's
  `addOrganizationId` to true; contain the six users of 04 §2.4 with password `password`; contain the
  dev-only `aep-dev-cli` client with direct access grants.
- `make aep-token USER=alice` posts to
  `http://localhost:8180/realms/aep/protocol/openid-connect/token` with `grant_type=password`,
  `client_id=aep-dev-cli`, `scope=openid organization aep` and prints `access_token`.
- If a health check in 07 §2.3 cannot work because the image lacks the binary it calls, remove that health
  check, change dependants to `service_started`, and note it in the report and in 07.
- The existing stack must be unaffected: `make stack-up` alone still starts only `postgres`, `api`, `web`.

### Tests

`aep/tests/e2e/test_stack_smoke.py` (marker `e2e`):

| Case | Asserts |
|---|---|
| `test_databases_and_roles_exist` | `aep`, `aep_test`, `keycloak`, `litellm` exist; the five `aep_*` roles and `cube_reader` exist; `aep_ops` has `rolbypassrls`, the others do not; `vector` is installed in `aep` |
| `test_keycloak_token_shape` | For `alice`: `iss` is `http://localhost:8180/realms/aep`; `aud` contains `aep-api`; `roles` contains `collections_analyst`; `team == "early_stage"`; `organization` has the single key `acme` |
| `test_dave_is_in_globex` | `organization` has the single key `globex` |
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

Temporal, Langfuse, Cube configuration (WP-9.1 — the `cube` service may be left out of the file until then),
Kubernetes.

### Pitfalls

- Keycloak imports a realm only if it does not exist. After changing the JSON, `make aep-reset-identity`.
- The token's `iss` is the browser-facing URL (`localhost:8180`), while containers fetch keys from
  `keycloak:8080`. Both are intended (04 §3.1).
- `LITELLM_MASTER_KEY` must begin with `sk-`. Never change `LITELLM_SALT_KEY` after the first start.
- An existing `pgdata` volume will not re-run image init scripts — that is why `db-init` is a job, not an init script.
- Custom user attributes are dropped silently unless declared in the user profile. The token-shape test catches it.

---

## WP-0.3 — Storage foundation, tenancy and audit

**Goal.** Database access with enforced tenant isolation, the first migration, and the audit emitter.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-0.2
**Read first.** 03 §1–§3, §9, §12; 04 §5, §11; [ADR-005](../decisions/ADR-005-tenant-isolation.md); 02 §16.2.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `sqlalchemy[asyncio]>=2`, `asyncpg`, `alembic`, `psycopg[binary]` |
| `aep/alembic.ini`, `aep/migrations/env.py` | Synchronous Alembic using `AEP_DB_MIGRATIONS_URL` |
| `aep/migrations/versions/0001_base.py` | 03 §3 and §9 verbatim via `op.execute`, the row-level-security pattern of §2.1 on each tenant-scoped table, the grant block of §12. First statement: assert the `vector` extension exists. |
| `aep/src/aep/storage/engine.py` | `Engines` holding three async engines: runtime, control, ops |
| `aep/src/aep/storage/session.py` | `tenant_session(tenant_id)`, `control_session(tenant_id=None)`, `ops_session(job_name)` — async context managers yielding an `AsyncConnection` inside a transaction |
| `aep/src/aep/storage/tables.py` | SQLAlchemy Core `Table` definitions matching the DDL (extended by each migration-bearing work package) |
| `aep/src/aep/storage/repositories/tenants.py` | `get(tenant_id)`, `list()`, `create(...)`, `update_settings(...)` |
| `aep/src/aep/observability/audit.py` | `AuditEmitter.emit(conn, event: AuditEvent)` implementing the chain of 03 §9.1; `verify_chain(conn, tenant_id)` |
| `aep/src/aep/cli.py` | `aep db upgrade`, `aep audit verify --tenant`, `aep dev seed` |
| `aep/src/aep/devtools/seed.py` | Idempotent: tenants `acme` and `globex`; the platform role bindings of 04 §2.3 (`source='platform'`) for both |
| `aep/src/aep/api/routers/health.py` | `ready` now checks the runtime database |
| `deploy/compose/aep.yml` | `aep-migrate` runs `alembic upgrade head && aep dev seed` |
| `aep/tests/integration/conftest.py` | `db` (session-scoped: migrate `aep_test`), per-test truncation, `tenant_session` helper |
| `.github/workflows/aep.yml` | Integration job with a Postgres service (`pgvector/pgvector:0.8.7-pg16`) running `init-aep.sh` |

### Specification notes

- `tenant_session` begins a transaction, executes `select set_config('app.tenant_id', :t, true)`, yields, and
  commits or rolls back. It validates the tenant-id pattern first and refuses `_platform`.
- `control_session` uses the control engine. With a `tenant_id` it also sets the tenant setting (needed to write
  tenant-scoped control tables under row-level security); without one it can touch only global tables.
- `ops_session(job_name)` uses the bypass role. `job_name` must be in `ALLOWED_OPS_JOBS` — a frozenset in the
  same module, initially `{"retention_sweep", "usage_rollup", "audit_export", "janitor"}`. Anything else raises.
- Use Core, not the ORM. Repositories return Pydantic models; no SQLAlchemy object crosses a module boundary.
- `AuditEvent` is a Pydantic model with the columns of `audit.audit_events` minus `seq`, `prev_hash`,
  `event_hash`; `event_type` is validated against the catalogue (02 §16.2), kept as a `frozenset` in the module.
- The emitter is called **inside the caller's transaction** — the event commits or rolls back with the state
  change it describes.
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
| `test_ops_session_requires_allowed_job` | Unknown job name raises before any query |

`aep/tests/integration/test_audit.py`:

| Case | Asserts |
|---|---|
| `test_chain_is_gapless_under_concurrency` | 50 events from 10 concurrent tasks → `seq` 1..50, chain verifies |
| `test_chains_are_per_tenant` | Two tenants each start at `seq = 1` |
| `test_update_and_delete_are_denied` | As `aep_app` and `aep_control`: `UPDATE` and `DELETE` raise (S26) |
| `test_tampering_is_detected` | Modify a row as the migrator → `verify_chain` returns that `seq` |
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
- `set_config(..., true)` is transaction-local. Outside a transaction it has no lasting effect — always inside `begin()`.
- `asyncpg` does not accept multiple statements in one `execute`; migrations use the synchronous driver, so
  `op.execute` with a multi-statement string is fine there only.
- `hashtextextended` returns `bigint`, which is what `pg_advisory_xact_lock` wants; `hashtext` returns `int4` and
  collides more often.
