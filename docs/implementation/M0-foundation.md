# M0 — Foundation

> **Note of 2027-01-01 (WP-4.6, ADR-027).** The compose layout this milestone delivered — `deploy/compose/aep.yml` merged over the root `docker-compose.yml`, the platform's databases inside that application's Postgres, `make stack-up && make aep-up` — was replaced by WP-4.6: the platform is a compose project of its own with its own Postgres on port 5440, started alone with `make aep-up`. What WP-0.2 and WP-0.3 delivered is described below as it was built and is not rewritten — the `cube_reader` role and the marts grant that `db-init` created then, and that the smoke test expected, among it: they belong to the collections use case now (WP-9.1). 07 §2 is the current text.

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
| `aep/pyproject.toml` | Project `aep`, `requires-python = ">=3.12,<3.13"`, hatchling build with `packages = ["src/aep"]`, script `aep = "aep.cli:app"`. Runtime dependencies for this work package only: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `structlog`, `python-ulid`, `typer`. Dev group: `pytest`, `pytest-asyncio`, `pytest-cov`, `hypothesis`, `ruff`, `mypy`, `import-linter`, `httpx`. `[tool.uv] exclude-newer` set seven days before today. pytest: `asyncio_mode = "auto"`, markers `unit`, `integration`, `security`, `e2e`, `needs_time_skipping`; `pythonpath = ["../domain_packs", "."]` (the dot so tests can `from tests.support… import`); `addopts = "--import-mode=importlib"` — several work packages add a test file with the same name in two directories (`test_discovery.py`, `test_retry.py`, `test_confirmation.py`, …) and the test directories carry no `__init__.py`, so without this pytest stops with "import file mismatch". |
| `aep/.python-version` | `3.12` |
| `aep/src/aep/__init__.py` | `__version__ = "1.0.0"` — the platform version packs declare compatibility against |
| `aep/src/aep/<module>/__init__.py` | An empty package for **every** module in the 05 §1 map, so import contracts can be declared now |
| `aep/src/aep/common/settings.py` | `Settings` with **every** variable in 02 §19, each with its "local" default and type, and `validate_for_env()`. Later work packages do not add variables: they add only the start-up refusals, validation and tests for the variables they use. |
| `aep/src/aep/common/ids.py` | `new_id(prefix)`, `is_id(value, prefix)`, the prefix table as an `Enum` |
| `aep/src/aep/common/hashing.py` | `canonical_json`, `sha256_hex` exactly as 02 §3.10 |
| `aep/src/aep/common/clock.py` | `Clock` protocol (`now() -> datetime`, UTC-aware), `SystemClock`, `format_timestamp` (the §1 timestamp format; its one home) |
| `aep/src/aep/common/errors.py` | `ErrorCategory`, `ErrorSpec`, `ERROR_CATALOGUE` (one entry per code of 02 §4.2; the row `plan.*` stands for every code of 02 §9.3 and is expanded to one entry each), `PlatformError`, `ErrorInfo` |
| `aep/src/aep/common/types.py` | `Actor`, `Taint`, `ExecutionBudget`, `UsageSummary`, `JsonValue` (02 §3). `Principal` and `RequestContext` arrive in WP-1.1. |
| `aep/src/aep/observability/logging.py` | structlog JSON configuration; `bind_request(request_id, trace_id, tenant_id)` |
| `aep/src/aep/api/main.py` | `create_app(container=None, *, settings=None) -> FastAPI`; module-level `app`. `settings` is what a test passes before the container exists; WP-1.1's container carries its own |
| `aep/src/aep/api/errors.py` | Exception handlers producing RFC 9457 bodies (02 §4.1) for `PlatformError`, validation errors, the framework's own 404 and 405, and unexpected exceptions |
| `aep/src/aep/api/middleware.py` | `CorrelationMiddleware` (the correlation middleware of the notes below; WP-7.1 extends it) |
| `aep/src/aep/api/routers/health.py` | `GET /v1/health/live` → `{"status":"ok"}`; `GET /v1/health/ready` → `200` with an empty dependency report for now |
| `aep/src/aep/cli.py` | Typer app with `aep version` |
| `aep/.importlinter` | The layer contract (siblings joined with `:`), the `forbidden` pairs and the three further contracts in 05 §1. A `forbidden` contract naming a module that does not exist yet is added by the work package that creates the module. |
| `aep/.dockerignore` | Keeps the virtualenv, caches and tests out of the build context |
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
| `test_settings.py` | `test_defaults_load_with_only_the_environment_named`; `test_refuses_to_start_without_an_environment` (no `AEP_ENV` → `load_settings()` refuses with the one line `AEP_ENV must be set: dev, test, staging or prod`; WP-0.3 removed the variable's default); `test_prod_refuses_static_policy`; `…_fake_model_gateway`; `test_dev_refuses_static_policy`; `test_dev_refuses_fake_model_gateway`; `…_auto_approve`; `…_autoload`; `…_dev_database_password`; `…_dev_gateway_key`; `test_prod_refuses_dev_model_key_secret`; `…_full_content_capture`; `test_content_capture_accepts_three_values` (`metadata_only`, `reference`, `full` load in `dev`/`test`; any other value is a validation error); `test_prod_allows_reference_content_capture` (`reference` passes `validate_for_env()` in `prod`; `full` is the refusal above); `test_allowed_clients_default` (`AEP_AUTH_ALLOWED_CLIENTS` is `aep-portal,aep-console,aep-dev-cli`); `test_every_documented_variable_has_a_field` (parses the table of 02 §19) |
| `test_ids.py` | `test_format_and_prefix`; `test_unknown_prefix_rejected`; `test_ids_sort_by_creation_time` |
| `test_hashing.py` | `test_key_order_does_not_matter`; `test_unicode_preserved`; `test_nan_rejected`; `test_unsupported_type_rejected`; `test_known_answer` (a fixed input with its expected SHA-256 hard-coded) |
| `test_errors.py` | `test_catalogue_is_complete` (compares the dict's keys with the codes parsed from `docs/platform/02-contracts.md` §4.2, the row `plan.*` expanded to the codes listed in §9.3); `test_unknown_code_raises`; `test_every_raised_code_is_catalogued` (scans `aep/src` and `domain_packs` for string literals passed to `PlatformError(` and `ToolError(` and checks each against the catalogue — it keeps passing as later work packages add code); `test_problem_details_shape`; `test_unexpected_exception_hides_message`; `test_unknown_route_is_problem_json`; `test_wrong_method_is_problem_json`; `test_other_http_exception_is_internal_error` |
| `test_health.py` | `test_live`; `test_ready` |
| `test_import_contracts.py` | Runs `lint-imports` as a subprocess and asserts exit code 0 |
| `test_docs_consistency.py` | `test_every_node_of_the_plan_is_a_work_package_and_the_reverse`; `test_each_depends_on_line_matches_the_plan` (each work package's **Depends on** line against the graph of [00-plan §1.1](./00-plan.md)); `test_the_plan_has_no_cycle`; `test_links_between_documents_resolve` — every work package corrects the documents it finds wrong (plan rule 5), and these keep the plan and its seventy-five work packages from drifting apart |

### Acceptance

```bash
cd aep && uv sync && uv run ruff check . && uv run ruff format --check . \
  && uv run mypy --strict src && uv run lint-imports && uv run pytest -m unit --cov=aep --cov-fail-under=85
docker build -t aep:dev aep
docker run -d --name aep-check -e AEP_ENV=dev -p 8100:8100 aep:dev uvicorn aep.api.main:app --host 0.0.0.0 --port 8100 --no-access-log
for i in 1 2 3 4 5 6 7 8 9 10; do curl -fsS localhost:8100/v1/health/live && break; sleep 1; done   # {"status":"ok"}
docker rm -f aep-check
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
| `docker-compose.yml` | One change: `postgres.image` → `pgvector/pgvector:0.8.7-pg16@sha256:<digest>` |
| `deploy/compose/aep.yml` | As 07 §2.3 without `temporal` and `aep-worker` (WP-5.2), `cube` (WP-9.1), `aep-console` and `console-valkey` (WP-11.3 — `./console` does not exist before it), and with `aep-migrate` running `aep version` until WP-0.3 (WP-0.3 gives it the command and the environment of 07 §2.3). Every third-party image as `tag@sha256:<digest>` |
| `deploy/postgres/init-aep.sh` | As 07 §3.1 |
| `deploy/keycloak/aep-realm.json` | Realm per 04 §2.1–§2.4: the `kc.sh export` of a realm built through the admin REST API, **without** `components."org.keycloak.keys.KeyProvider"` — the realm's generated keys — so Keycloak generates fresh ones at import and no private key is committed (07 §3.4) |
| `deploy/keycloak/bootstrap.py` | Converges through the admin REST API, idempotently, what sits on top of the import file (07 §3.4): each organization's groups, the realm role assigned to each group, each user's organizations and groups, the service client `kb-sync-acme` with its own roles mapper, and no client accepting the password grant. Prints every change; `--check` changes nothing and exits 1 if anything differs. Standard library and `httpx` only. `make aep-up` and `make aep-reset-identity` run it after Keycloak is healthy. On Keycloak 26.8 the import file carries all of it, so after an import it reports 0 changes — it stays as the guard against drift and as the reference script |
| `deploy/litellm/config.mock.yaml`, `config.live.yaml` | As 07 §3.2, §3.3 — the mock configuration without `drop_params` (07 §3.2) |
| `aep/src/aep/devtools/mock_llm.py` | A minimal OpenAI-compatible server: `GET /health`; `POST /v1/chat/completions` → HTTP 422 `{"error":{"message":"no fixture matched"}}`; `POST /v1/embeddings` → HTTP 501. Completed in WP-2.2. |
| `aep/src/aep/devtools/dev_keys.py` | `generate_dev_keys()`, also runnable as `python -m aep.devtools.dev_keys`: writes an RSA-2048 private key to `AEP_TXN_SIGNING_KEY_FILE` (default `.dev/txn_signing_key.pem`, mode `0600`) if absent; refuses a directory (what Docker leaves at a bind-mounted path that was missing). `make aep-up` needs it before the transaction-token service exists, so it is delivered here; WP-5.4 adds the `aep dev keys` command that calls the same function |
| `aep/src/aep/devtools/dev_token.py` | Development tokens the way a person's or a machine's are obtained — never by the password grant. **Standard library only** (it imports in the production image). `fetch_user_token(user, *, org=None, password="password", issuer=…, client_id="aep-dev-cli", redirect_uri=…, scope=None, client_secret=None) -> str`: the scripted browser sign-in — authorization request with PKCE (S256) and the scopes of `user_scope(org)`, Keycloak's sign-in form (username step, then password step), the code exchange; the redirect URI `http://127.0.0.1:8765/callback` is read from `Location`, never followed. `fetch_client_token(client_id, secret, …) -> str`: client credentials. `decode_claims(token) -> dict`: the payload with correct base64url padding and **no signature check** — for display and tests, never for a decision. A screen it does not expect (an error page, a required action, an organization chooser) fails with one line naming what it saw; it never guesses. `python -m aep.devtools.dev_token --user alice [--org acme …] [--client kb-sync-acme] [--claims]` |
| `aep/policies/platform/authz.rego` | A placeholder that denies everything: `package aep.authz` with `decision := {"allow": false, "reasons": ["policy.not_installed"], "obligations": {}, "policy_revision": "bootstrap"}`. Replaced in WP-3.1. |
| `aep/pyproject.toml` | Runtime: `cryptography` (`dev_keys`; the standard library cannot generate an RSA key, and WP-1.1's `pyjwt[crypto]` brings it anyway). Dev group: `psycopg[binary]` (the smoke test's database checks; WP-0.3 makes it a runtime dependency) |
| `domain_packs/.gitkeep` | So the directory exists before the bind mounts of `mock-llm` and `aep-api` — otherwise Docker creates it, root-owned on Linux |
| `Makefile` | `COMPOSE_AEP`; `aep-dev-keys`, `aep-policies` (for now: copy `aep/policies/platform` to `aep/policies/build/platform`), `aep-up` (builds the `aep` profile's own images, never `api` and `web`, then `up -d --wait`, then the bootstrap), `aep-down` (the profiles' services, computed), `aep-reset-identity` (drop the `keycloak` database, restart Keycloak, bootstrap), `aep-token` (calls `aep.devtools.dev_token`). And the existing `DBT` line passes `--env-file .env` only when `.env` exists — `uv run --env-file` fails on a missing file, so `make local-build` failed on a clean checkout |
| `.env.example` | A new section listing every new variable with its default, commented out, in the file's existing style |
| `docs/platform/07-deployment-operations.md` | Image references as `tag@sha256:digest` once pulled; any tag that had to change |

### Specification notes

- **Verify every image tag by pulling it.** If a tag does not exist, use the newest patch release of the same
  minor line, and say so in the report. After pulling, pin by digest (the multi-platform index digest).
  Keycloak runs on 26.8.4, the newest patch of its line when WP-0.2 ran (04 §2.5); the smoke test passed on
  26.8.2 and on 26.8.4.
- **Authoring the realm file.** Do not hand-write it. Start Keycloak without `--import-realm` on an empty
  `keycloak` database, build the realm through the admin REST API following 04 §2, then with Keycloak stopped
  export it (`/opt/keycloak/bin/kc.sh export --realm aep --users same_file --file /tmp/aep-realm.json` —
  `--users realm_file` is accepted only for a directory export), remove
  `components."org.keycloak.keys.KeyProvider"`, and commit the result. Then prove it by dropping the
  `keycloak` database and starting from the file alone (`make aep-reset-identity`): the bootstrap must
  report 0 changes.
- The realm must: enable Organizations; define organizations `acme` and `globex`; give each organization one
  group per role of 04 §2.3 that its users need, with that realm role assigned **to the group**, and the
  groups `/teams/early_stage` and `/teams/late_stage` in `acme`; assign no role of 04 §2.3 to any user
  directly (Keycloak's own `default-roles-aep` stays, and is in no token); set the organization membership
  mapper's `addOrganizationId` to true and add the organization group membership mapper to the same scope
  with *Add group role mappings* on; put **no** roles or attribute mapper on the `aep` client scope; give no
  client the `roles` scope, and take it out of the realm's defaults for new clients; contain the nine users of
  04 §2.4 (`olga`, the use case's owner, with the role `usecase_owner` in `acme`, is defined in the same way
  as the others) with password `password` — `heidi` a member of both organizations with different groups in
  each; contain the confidential client `aep-console` beside `aep-portal` (04 §2.1: authorization-code flow
  with PKCE (S256); the fixed development client secret `aep-console-dev-secret`, which the compose file gives the
  console as its default (07 §2.3); redirect URI `http://localhost:3100/auth/callback`,
  post-logout redirect URI `http://localhost:3100/`; back-channel logout URL
  `http://aep-console:3100/auth/backchannel-logout` with the session id required); contain the dev-only public
  client `aep-dev-cli` with the authorization-code flow, PKCE (S256) and the one redirect URI
  `http://127.0.0.1:8765/callback`; contain the confidential client `kb-sync-acme` with a service account
  holding `knowledge_publisher`, every user flow off, and a mapper that puts the service account's realm roles
  in `roles`. **No client accepts the password grant** — direct access grants off everywhere, Keycloak's
  built-in `admin-cli` of the realm included. Keep group self-service off and leave unmanaged user attributes
  disabled.
- **Default scopes, in Keycloak's terms.** The people's clients (`aep-portal`, `aep-console`, `aep-dev-cli`)
  have the default client scopes `basic profile email aep` and the optional scope `organization`. `basic` is
  required: since Keycloak 25 it carries the `sub` and `auth_time` mappers, so a client without it issues
  tokens with neither. `openid` is the protocol scope a client sends, not a client scope.
- **Settled on Keycloak 26.8.4 (and 26.8.2 before it)** — the design rested on documentation that could not
  be exercised when it was written (deep dive 07 §9). Tests: `aep/tests/e2e/test_stack_smoke.py`,
  `aep/tests/unit/test_realm_file.py`; details in 04 §2.1 and §3.8.
  1. A role assigned to an organization's group appears at `organization.<alias>.realm_access.roles`, and the
     group at `organization.<alias>.groups` (direct memberships, paths relative to the organization), when
     the scope `organization` is requested. Those roles never appear in the top-level `realm_access`, and a
     client's role scope does not narrow them.
  2. Everything survives `kc.sh export` / import: organizations, their groups, the role on each group, and the
     membership of organizations and of their groups (`organizations[].members[].groups`). After an import
     `bootstrap.py` has nothing to change.
  3. A client-credentials token of `kb-sync-acme` carries `client_id` equal to its `azp`; no person's token
     carries `client_id`; and the service token never carries an `organization` claim — not even when its
     service account is made a member of `acme` and the client asks for `organization`, `organization:acme` or
     `organization:*` (the scope is dropped without an error).
  4. A signed-in user cannot add themselves to a group or change which groups or organizations they are in
     through the account console or the account REST API: no route writes them (`404`, `405`), unmanaged
     attributes are dropped from a profile update, and the administrative API answers a person's token `401`.
- **`auth_time`.** Access tokens must carry it — the platform refuses an administrative write (02 §6) and a
  high-impact approval decision (02 §13.3 rule 7) from a sign-in older than the limit, and counts a token
  without it as too old. *Finding:* a browser sign-in carries it (from `basic`); a password-grant token cannot
  — Keycloak records no `AUTH_TIME`, and no session note at all that a protocol mapper could read, for a
  password-grant session. *Decision:* no client accepts the password grant; development tokens come from the
  same flow as a person's, scripted (`aep.devtools.dev_token`). Each `make aep-token` call is a new sign-in,
  so its `auth_time` is the present.
- `make aep-token USER=alice` runs `python -m aep.devtools.dev_token --user alice`: the scripted sign-in on
  `aep-dev-cli` with the scopes `openid organization aep`, printing the access token. `ORG=<alias>` (several
  may be given) replaces the scope `organization` with `organization:<alias>` — `heidi` needs it: with a bare
  `organization` Keycloak shows her an organization chooser, and the script stops there instead of choosing.
  `CLIENT=<client id>` returns a client-credentials token of that client instead (secret
  `<CLIENT_ID>_CLIENT_SECRET` from the environment or `.env`, else the realm's development value).
  `CLAIMS=1` prints the decoded payload (unverified) instead of the token.
- If a health check in 07 §2.3 cannot work because the image lacks the binary it calls, remove that health
  check, change dependants to `service_started`, and note it in the report and in 07.
- The existing stack must be unaffected: `make stack-up` alone still starts only `postgres`, `api`, `web`.

### Tests

`aep/tests/e2e/test_stack_smoke.py` (marker `e2e`):

| Case | Asserts |
|---|---|
| `test_databases_and_roles_exist` | `aep`, `aep_test`, `keycloak`, `litellm` exist; the six `aep_*` roles (`aep_purge` among them) and `cube_reader` exist; `aep_ops` has `rolbypassrls`, the others do not, and none of `aep_app`, `aep_control`, `aep_purge` is a member of another role; `vector` is installed in `aep` |
| `test_keycloak_token_shape` | For `alice` (`make aep-token`): `iss` is `http://localhost:8180/realms/aep`; `aud` contains `aep-api`; `organization` has the single key `acme`; `organization.acme.realm_access.roles` contains `collections_analyst`; `organization.acme.groups` contains `/teams/early_stage`; `auth_time` is an integer within 60 seconds of now |
| `test_browser_sign_in_carries_auth_time` | Sign-ins through `aep-portal` (public) and `aep-console` (confidential) carry `auth_time`, the organization claim and `aep-api` in `aud` |
| `test_no_realm_wide_role_or_attribute_claims` | For `alice` and `heidi`: the token has no `roles`, `realm_access`, `team` or `department` claim at its top level |
| `test_console_client_and_owner_exist` | The realm file defines the confidential client `aep-console` with redirect URI `http://localhost:3100/auth/callback`, and `olga`'s token has `usecase_owner` in `organization.acme.realm_access.roles` and no other role of `acme` than `employee` |
| `test_dave_is_in_globex` | `organization` has the single key `globex` |
| `test_member_of_two_organizations_gets_each_ones_roles_only` | `heidi` with `ORG=acme`: roles `["employee"]`, no `hr_staff`. With `ORG=globex`: roles include `hr_staff`. With both organizations requested: two keys in `organization`, each with its own roles |
| `test_member_of_two_organizations_must_name_one` | `heidi` without `ORG`: the sign-in stops at Keycloak's organization chooser with a `DevTokenError` naming it |
| `test_naming_an_organization_one_is_not_in_gives_no_tenant` | `alice` asking for `organization:globex` gets a token without an organization claim (Keycloak does not reject the request) |
| `test_user_cannot_change_own_groups` | As `alice`, with her own tokens (the account console's and `aep-dev-cli`'s), every account-API call that could add or remove a group or organization membership is refused; her next token has the same groups |
| `test_service_client_token_shape` | `CLIENT=kb-sync-acme`: `client_id == azp == "kb-sync-acme"`; `roles` contains `knowledge_publisher`; record whether `organization` is present |
| `test_person_tokens_carry_no_client_id` | Neither `aep-dev-cli`'s nor `aep-portal`'s token for `alice` has `client_id` |
| `test_password_grant_is_refused_for_every_client` | For every client of the realm, `grant_type=password` (with the client's secret where it has one) answers an error and no token |
| `test_bootstrap_is_idempotent` | Running `bootstrap.py` twice changes nothing the second time |
| `test_opa_answers` | `POST /v1/data/aep/authz/decision` returns `result.allow == false` |
| `test_litellm_live` | `GET /health/liveliness` is 200 |
| `test_litellm_routes_to_mock` | A chat completion for `general-reasoning` with the master key fails with an upstream error mentioning the mock's message — proving the route |
| `test_valkey_ping` | `PING` → `PONG` |

`aep/tests/unit/test_realm_file.py` (marker `unit`, no Keycloak): no key material in the file; Organizations on,
`acme` and `globex` defined; no role of 04 §2.3 mapped to a person; the file's memberships and group roles equal
`bootstrap.py`'s declaration; the `aep` scope holds only the two audience mappers; the `organization` scope holds
both mappers; no person's client has the `roles` scope or mappers of its own; `kb-sync-acme` has only
client credentials; `test_no_client_accepts_the_password_grant`; `aep-dev-cli` signs in like a browser (PKCE S256,
the one redirect URI); unmanaged attributes stay disabled.

`aep/tests/unit/test_devtools.py` (marker `unit`, no network): the mock server's three answers; `dev_keys` writes
once with mode `0600`, refuses a directory, defaults to the setting; `dev_token` — the PKCE pair (RFC 7636
appendix B's example), `decode_claims` padding for every payload length, the username and password steps, one
line for each unexpected screen (wrong password, organization chooser, required action, error page, an
unknown field), the redirect's code, state and error, the client secret's lookup, and that it imports only the
standard library.

### Acceptance

```bash
make stack-up && make deps && make local-build && make local-docs && make api-test   # the existing platform on the new image
make aep-up                                               # exits 0 with everything healthy
make aep-token USER=alice CLAIMS=1                        # the decoded payload of alice's token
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
- Keycloak marks its sign-in cookies `Secure`. A browser still sends them to `http://localhost`; an HTTP
  library does not, and the sign-in then fails at the second step with HTTP 400. `dev_token` carries them by hand.
- `kc.sh export` run inside the running container exports, then fails to bind the management port the
  server holds; export with Keycloak stopped (`docker compose run --rm --no-deps keycloak export …`).
- `docker compose up --build` builds every service it starts — `api` and `web` too. `make aep-up` builds only
  the `aep` profile's images.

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
| `aep/Dockerfile` | Copies `alembic.ini` and `migrations/` into `/srv` of the runtime image, so that `aep-migrate` can run `alembic upgrade head` there |
| `aep/migrations/_helpers.py` | `rls(table, *, auditor_read=False)` — `table` is the schema-qualified name, `"runtime.requests"`; emits `enable` and `force row level security`, the `tenant_isolation` and `tenant_purge` policies of 03 §2.1 (comparing with `nullif(current_setting('app.tenant_id', true), '')`, `TENANT_MATCH` in `tenant_data.py`) and, with `auditor_read=True`, the `auditor_read` policy; and `apply_grants()` — executes the grant block of 03 §12 plus `purge_grants()`, skipping a statement whose table does not exist (`to_regclass(...) is null`), so it is idempotent and runs at any revision. Every migration that creates a tenant table uses `rls()` and ends with `apply_grants()`. |
| `aep/migrations/versions/0001_base.py` | 03 §3 and §9 verbatim via `op.execute`; `rls()` on each tenant-scoped table of the migration (the audit table's own policies of 03 §9 are written out); `apply_grants()` as its last statement. First statement: assert the `vector` extension exists. |
| `aep/src/aep/storage/engine.py` | `Engines` holding three async engines: runtime, control, ops |
| `aep/src/aep/storage/session.py` | `tenant_session(tenant_id)`, `control_session(tenant_id=None)`, `platform_session()`, `ops_session(job_name)`, `purge_session(tenant_id)` — async context managers yielding an `AsyncConnection` inside a transaction. Each takes the `Engines` as its first argument — `tenant_session(engines, tenant_id)`; the documents write `tenant_session(tenant_id)` for short, and the container of WP-1.1 holds the engines (03 §2.1). `platform_session()` is a session on the request-path role with `app.tenant_id = '_platform'`, for what the runtime records on its own account (`auth.denied`, a system model call); `control_session("_platform")` is the control-plane equivalent (03 §2.1 "The platform's own rows"). `purge_session` connects with `AEP_DB_PURGE_URL` (an engine created on first use and only by the purge command; the setting has a default in `dev`/`test` only, which `Settings` already carries) and sets the tenant exactly as `tenant_session` does |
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
| `aep/tests/conftest.py` (extended), `aep/tests/support/db.py` | `db` (session-scoped: migrate `aep_test`) and the `tenant_session` helper, in `tests/support/db.py` and exposed as fixtures by `aep/tests/conftest.py`, so `integration`, `security` and `e2e` tests all see them. These helpers need a connection that row security does not bind: the tables are under *forced* row security, which holds the owner too (03 §2.1), and nobody but the purge role may delete an audit row. So cleanup, and every test step that inserts a row directly or tampers with one, uses `admin_conn()` from `tests/support/db.py` — a superuser connection built from `AEP_TEST_ADMIN_DB_URL` (02 §19; the local Compose Postgres superuser; set in CI), of which only the host, port and credentials are used: the helper always connects to `aep_test`, whatever database the URL names. It exists only in tests: nothing under `aep/src` reads that variable. Per-test cleanup deletes, through it, every row **except** the seed rows: `control.tenants` rows `_platform`, `acme`, `globex` and the operator tenant, the `source = 'platform'` role bindings and the service client `kb-sync-acme`; the fixture `reseed()` (from `tests/support/db.py`) re-runs the idempotent seed of `devtools/seed.py` and is what a test calls after it has changed one of those rows, and the cleanup calls it once per session. A test that needs another state inserts its own rows and removes them |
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
  (`counters.inc("aep_audit_platform_copy_failed_total")`) and the tenant's
  trail is complete without it (03 §2.1). Model calls of a system context (tenant `_platform`) are stored
  through `platform_session()`.
- `verify_chain` streams rows in `seq` order, recomputes each hash and returns the first mismatching `seq` or `None`.

### Tests

`aep/tests/integration/test_tenancy.py`:

| Case | Asserts |
|---|---|
| `test_no_tenant_setting_sees_nothing` | A raw runtime connection with no setting selects zero rows from `control.role_bindings` and cannot insert (S05) |
| `test_empty_tenant_setting_sees_and_writes_nothing` | On one runtime connection, a first transaction sets a tenant and commits; in a second, which sets nothing, the setting reads `''`: zero rows from `runtime.subjects` (a row with `tenant_id = ''` exists) and `control.role_bindings`, and an insert into `runtime.subjects` with `tenant_id = ''` is rejected by the policy — the case the `nullif` of 03 §2.1 closes |
| `test_tenant_sees_only_its_rows` | Rows for `acme` and `globex`; each session sees only its own |
| `test_cannot_insert_for_another_tenant` | Insert with a mismatched `tenant_id` is rejected by the policy |
| `test_runtime_role_cannot_write_control` | `aep_app` insert into `control.tenants` → permission denied |
| `test_platform_tenant_cannot_be_used` | `tenant_session("_platform")` raises |
| `test_platform_session_writes_platform_rows` | Through `platform_session()` and through `control_session("_platform")` an audit event under `_platform` is written and read back; `AuditEmitter.emit_platform(event)` writes one under `_platform` in its own transaction; a session on `acme` cannot read it |
| `test_seed_binds_review_and_inspect_permissions` | After `aep dev seed`, `acme` has `source = 'platform'` bindings `platform.quality.review` → `role:data_steward` and `platform.requests.inspect` → `role:auditor`; `globex` has them too; re-running the seed adds no row |
| `test_ops_session_requires_allowed_job` | Unknown job name raises before any query |
| `test_every_tenant_table_is_isolated` | Reflect the catalogue: every table with a `tenant_id` column is in `TENANT_DATA_MAP`; unless it is in `RLS_EXEMPT`, it has row security enabled **and forced**, and **every** policy on it is a tenant policy — each expression it has (`using`; `with check` where its command takes one) is the comparison `tenant_id = nullif(current_setting('app.tenant_id', true), '')`, alone or AND-ed with more, never with an OR, and never the bare `current_setting(…)` comparison (a policy in `POLICY_EXCEPTIONS` excepted); it has the `tenant_purge` policy unless it is marked `keep` (the audit table has the same expression as two policies, `tenant_purge_select` and `tenant_purge_delete`, and the test accepts those two instead); it has an index whose first column is `tenant_id`. Runs against the migrated head, so it covers every later migration without being edited |
| `test_request_path_roles_cannot_bypass` | `aep_app`, `aep_control` and `aep_purge` are neither superuser nor `BYPASSRLS`, and `pg_auth_members` gives none of them a role that is |
| `test_purge_role_matches_the_map` | The tables on which `aep_purge` holds DELETE are exactly the entries of `TENANT_DATA_MAP` that are not marked `keep` and not in `RLS_EXEMPT`; it holds INSERT or UPDATE on nothing; it holds nothing on a table without a row policy (`control.service_clients` among them) |
| `test_purge_session_is_confined_to_its_tenant` | With `acme` made purgeable in the test (status `offboarding`, `purge_after` in the past, `purge_authorised` set now): in `purge_session("acme")`, `delete from runtime.subjects` removes `acme`'s rows and leaves `globex`'s; `select` shows no `globex` row; with no tenant set, a delete removes nothing |
| `test_purge_role_can_touch_nothing_of_a_tenant_that_may_not_be_purged` | In `purge_session("acme")`, one condition missing at a time — `acme` is `active`; `purge_after` is in the future; `purge_authorised` is null; it is eight days old — `select count(*)` is 0 and a delete removes nothing, on every tenant table of migration 0001 the purge role is granted: `runtime.subjects`, `audit.audit_events`, `control.role_bindings`, `control.subject_locks` and `control.admin_changes`. The role cannot update `control.tenants` to make it otherwise |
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
make aep-lint && make aep-test                  # unit coverage >= 85 %
make aep-test-int                               # zero skipped
cd aep && AEP_ENV=dev uv run aep audit verify --tenant acme  # "chain ok: 0 events" or a count
curl -fsS localhost:8100/v1/health/ready         # the runtime database in the dependency report
```

A database test never skips: one that was asked for and could not run is a failure, because a run in which
every database test skipped looks green and proves nothing. Without `AEP_TEST_ADMIN_DB_URL` the test helper
uses the Compose stack's superuser — the default `make aep-test-int` supplies — so a bare
`pytest tests/integration/…` runs against the local stack; in CI (`CI` set) the variable must be set, and an
unreachable server fails the test with the command that starts it.

### As built

Tests added beyond the named ones: `tests/integration/test_tenants_repository.py`,
`tests/integration/test_health_ready.py`; in `test_tenancy.py` also `test_tenant_setting_does_not_outlive_its_transaction`,
`test_tenant_expression_reader`, `test_policy_exceptions_are_the_listed_ones`, `test_purge_order_respects_foreign_keys`,
`test_auditor_reads_only_what_it_is_granted`; in `test_audit.py` also `test_removed_row_is_detected`,
`test_event_is_written_only_in_its_tenants_session`, `test_stored_event_reads_back_as_written`; in
`test_migrations.py` also `test_upgrade_refuses_without_prerequisites`; unit tests
`tests/unit/test_storage_rules.py`, `test_audit_chain.py`, `test_counters.py`, `test_migration_sql.py` (the
migration's SQL equals 03's blocks, `apply_grants()` equals 03 §12) and `test_seed_rows.py`.

Added by the review round:

- `test_tenancy.py`: `test_privileges_match_the_document` — every privilege in the catalogue of the migrated
  head (tables, views and sequences, columns, schemas, functions, default privileges, grants to `PUBLIC`,
  grant options) compared, as an exact set, with `expected_privileges()` of `migrations/_helpers.py`, which
  reads the same `grants()` list `apply_grants()` executes; `test_no_role_can_delete_a_tenant_row`;
  `test_purge_role_reads_only_the_purge_columns_of_a_tenant`; `test_empty_tenant_setting_sees_and_writes_nothing`.
- `test_audit.py`: `test_forged_sequence_is_rejected` (the append-only trigger, as `aep_app` and on both
  `_platform` sessions); `test_truncation_is_detected_with_an_anchor`; `test_rewrite_is_detected_with_an_anchor`;
  `test_sub_millisecond_change_is_detected`; `test_negative_zero_does_not_break_the_chain`;
  `test_nul_character_does_not_abort_the_transaction`; `test_details_survive_the_jsonb_round_trip` (a
  `hypothesis` property over arbitrary JSON: written through the emitter, read back, same `canonical_json`).
- `tests/unit/test_settings.py`: `test_refuses_to_start_without_an_environment`,
  `test_a_refused_configuration_is_one_line_without_values`; `tests/unit/test_cli.py`: the commands refuse
  without `AEP_ENV`, `aep version` does not, `import aep.api.main` exits with one line.

Decisions a later work package must know:

- Error codes: a malformed tenant id, or `_platform`, given to `tenant_session`, `purge_session` or
  `control_session` → `auth.tenant_unresolved`; `ops_session` with a job not in `ALLOWED_OPS_JOBS` →
  `internal.error`; `TenantRepository.create` with an id already used in any status → `conflict.state`, with a
  malformed id → `request.invalid`; `update_settings` with a stale `expected_version` → `conflict.state`, for
  an unknown tenant → `resource.not_found`.
- `AuditEmitter.emit` refuses (`internal.error`) an event whose `tenant_id` is not the session's
  `app.tenant_id`, before inserting; row security would refuse it anyway. It fills `event_id` and
  `occurred_at` from its injected id factory and clock when the event does not carry them.
- `AuditEvent.details` may not hold a float that is not finite or is 1e16 or larger: jsonb stores numbers as
  decimals and gives 1e20 back as `100000000000000000000`, which reads as an integer, so the recomputed hash
  would not match and `verify_chain` would report tampering that did not happen.
- `normalise_details` (03 §9.1), applied by the model and again by the emitter before hashing: NUL and lone
  surrogates become U+FFFD in strings and keys, `-0.0` becomes `0.0`, the floats above are refused, and keys
  that collide once normalised are refused. The text columns get the same replacement. `occurred_at` is
  truncated to whole milliseconds; `verify_chain` reports a stored sub-millisecond part.
- `verify_chain(conn, tenant_id, *, anchor=None)`; `ChainAnchor(seq, event_hash)`; `aep audit verify
  --anchor-seq --anchor-hash`. Without an anchor the newest rows removed, or a rewrite, are not detected —
  WP-7.4's export writes the anchors and its daily job passes them.
- The trigger `audit_events_append_only` refuses (SQLSTATE 23000, fixed text) a row that is not the next link
  of its tenant's chain — any writer, the superuser included: a test that writes audit rows past the emitter
  writes them in chain order.
- No role holds DELETE on `control.tenants`, and every foreign key to it restricts (03 §3, §4 included).
- `aep_purge` holds column-level SELECT on `control.tenants` (the four columns `purge_allowed` reads) and is
  the only role with EXECUTE on `control.purge_allowed`; nobody holds EXECUTE on the trigger function.
- `AEP_ENV` has no default. `aep.common.settings.load_settings()` refuses in one line; `create_app`, the CLI
  commands that load settings, `aep dev seed`, Alembic's environment and `aep.devtools.dev_keys` use it.
  `tests/conftest.py` sets `AEP_ENV=test` before the platform is imported; host commands are written
  `AEP_ENV=dev uv run aep …` (07 §4).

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
