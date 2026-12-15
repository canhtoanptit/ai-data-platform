# 07 — Deployment and Operations

How the platform runs on a laptop, how it runs in production, how it is built and released, and what to do
when it breaks. Configuration variables are catalogued in [02-contracts.md](./02-contracts.md) §19.

---

## 1. Environments

| Environment | Purpose | Identity | Models | Policy | Data |
|---|---|---|---|---|---|
| `test` | Unit and integration tests in CI | Test-minted tokens | `FakeModelGateway` | OPA container, or static for pure unit tests | Ephemeral Postgres |
| `dev` | A developer's laptop, Docker Compose | Local Keycloak realm with seeded users | `mock-llm` behind LiteLLM; optional real key | Local OPA watching a directory | Seeded demo data |
| `staging` | Production-shaped; nightly live evaluations | Enterprise identity provider, test tenants | Real profiles, low budgets | Signed bundles | Synthetic |
| `prod` | Production | Enterprise identity provider | Real profiles | Signed bundles | Real |

`AEP_ENV` selects behaviour. Dev-only switches are refused outside `dev` and `test` at start-up (02 §19).

---

## 2. Local topology

### 2.1 Services and ports

All host ports are overridable with the variable shown. Existing services are unchanged except where noted.

| Service | Image | Profile | Host port | Purpose |
|---|---|---|---|---|
| `postgres` | `pgvector/pgvector:0.8.7-pg16` (**changed** from `postgres:16`) | default | 5432 `POSTGRES_PORT` | Warehouse + platform databases |
| `api` | built `./api` | default | 8000 `API_PORT` | Collections data API |
| `web` | built `./web` | default | 3000 `WEB_PORT` | Portal |
| `airflow` | built `./airflow` | `pipeline` | 8081 `AIRFLOW_PORT` | Data pipelines |
| `db-init` | `pgvector/pgvector:0.8.7-pg16` | `aep` | — | One-shot: databases, roles, extension |
| `keycloak` | `quay.io/keycloak/keycloak:26.8.2` | `aep` | 8180 `KEYCLOAK_PORT` | Identity |
| `opa` | `openpolicyagent/opa:1.23.0-static` | `aep` | 8181 `OPA_PORT` | Policy decisions |
| `valkey` | `valkey/valkey:9.2.1-alpine3.24` | `aep` | 6379 `VALKEY_PORT` | Rate limits, caches |
| `mock-llm` | built `./aep` | `aep` | 8090 `MOCK_LLM_PORT` | Scripted model responses |
| `litellm` | `ghcr.io/berriai/litellm:v1.112.2` | `aep` | 4001 `LITELLM_PORT` | Model gateway |
| `cube` | `cubejs/cube:v1.8.37` | `aep` | 4000 `CUBE_PORT` | Semantic layer |
| `otel-lgtm` | `grafana/otel-lgtm:0.42.0` | `aep` | 3001 Grafana, 4317, 4318 | Traces, metrics, logs |
| `aep-migrate` | built `./aep` | `aep` | — | One-shot: `alembic upgrade head` |
| `aep-api` | built `./aep` | `aep` | 8100 `AEP_PORT` | The platform API |
| `temporal` | `temporalio/temporal` (CLI 1.10.1) | `durable` | 7233, 8233 (UI) | Durable execution |
| `aep-worker` | built `./aep` | `durable` | — | Workflows, activities, jobs |
| Langfuse stack | `docker.langfuse.com/langfuse/langfuse:4` + stores | `llmops` | 3002 | LLM engineering store |

Port notes: 8080 is left free because `make docs` serves dbt documentation there. LiteLLM and Cube both default
to 4000 inside their containers; on the host LiteLLM is published on 4001.

Approximate memory for the `aep` profile: 3 GB. With `durable`: 3.5 GB. With `llmops`: add 3 GB.

**Verify every image tag by pulling it** before committing the Compose file (WP-0.2). Two tags could not be
confirmed against a registry listing when this was written: `temporalio/temporal` (the official sample uses
`latest`; pin the newest numbered tag that pulls) and `grafana/otel-lgtm`. After the first successful pull,
replace each tag with `tag@sha256:<digest>`.

### 2.2 Compose layout

The existing `docker-compose.yml` stays the entry point. New services live in `deploy/compose/aep.yml` and are
merged in with a second `-f`:

```make
COMPOSE_AEP := docker compose -f docker-compose.yml -f deploy/compose/aep.yml
```

Merging (rather than `include:`) is deliberate: the new services depend on `postgres` from the root file, and
merged files are validated as one model, with all relative paths resolved from the repository root.

The single edit to the root file: `postgres.image` becomes `pgvector/pgvector:0.8.7-pg16`. It is PostgreSQL 16
with one extra extension available, so the existing `pgdata` volume opens unchanged.

### 2.3 `deploy/compose/aep.yml`

Reference content. Health checks marked *verify* depend on what the image ships; if the command is not present
in the image, remove the health check and change dependants to `condition: service_started`.

```yaml
services:
  db-init:
    image: pgvector/pgvector:0.8.7-pg16
    profiles: ["aep"]
    depends_on:
      postgres: { condition: service_healthy }
    environment:
      PGHOST: postgres
      PGUSER: ${POSTGRES_USER:-platform}
      PGPASSWORD: ${POSTGRES_PASSWORD:-platform}
      PGDATABASE: ${POSTGRES_DB:-platform}
      MARTS_SCHEMA: ${MARTS_SCHEMA:-analytics_marts}
    volumes:
      - ./deploy/postgres/init-aep.sh:/init-aep.sh:ro
    entrypoint: ["bash", "/init-aep.sh"]
    restart: "no"

  keycloak:
    image: quay.io/keycloak/keycloak:26.8.2
    profiles: ["aep"]
    command: ["start-dev", "--import-realm"]
    environment:
      KC_BOOTSTRAP_ADMIN_USERNAME: admin
      KC_BOOTSTRAP_ADMIN_PASSWORD: admin
      KC_DB: postgres
      KC_DB_URL: jdbc:postgresql://postgres:5432/keycloak
      KC_DB_USERNAME: keycloak
      KC_DB_PASSWORD: keycloak
      KC_HEALTH_ENABLED: "true"
      # The browser-facing URL. With backchannel-dynamic, containers may call
      # http://keycloak:8080 while the `iss` claim stays this value.
      KC_HOSTNAME: http://localhost:${KEYCLOAK_PORT:-8180}
      KC_HOSTNAME_BACKCHANNEL_DYNAMIC: "true"
    volumes:
      - ./deploy/keycloak:/opt/keycloak/data/import:ro
    ports:
      - "${KEYCLOAK_PORT:-8180}:8080"
    depends_on:
      db-init: { condition: service_completed_successfully }
    healthcheck:
      # The image has no curl. This is the check from Keycloak's own health guide;
      # the health endpoints are on the management port 9000.
      test: ["CMD-SHELL", "{ printf 'HEAD /health/ready HTTP/1.0\\r\\n\\r\\n' >&0; grep 'HTTP/1.0 200'; } 0<>/dev/tcp/localhost/9000"]
      interval: 10s
      timeout: 5s
      retries: 18
      start_period: 40s

  opa:
    image: openpolicyagent/opa:1.23.0-static
    profiles: ["aep"]
    command: ["run", "--server", "--addr", ":8181", "--watch", "/policies"]
    volumes:
      - ./aep/policies/build:/policies:ro
    ports:
      - "${OPA_PORT:-8181}:8181"
    # No health check: the static image has no shell. aep-api's readiness probes GET /health.

  valkey:
    image: valkey/valkey:9.2.1-alpine3.24
    profiles: ["aep"]
    command: ["valkey-server", "--save", "", "--appendonly", "no"]
    ports:
      - "${VALKEY_PORT:-6379}:6379"
    healthcheck:
      test: ["CMD", "valkey-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10

  mock-llm:
    build: ./aep
    profiles: ["aep"]
    command: ["python", "-m", "aep.devtools.mock_llm", "--port", "8090", "--fixtures", "/srv/domain_packs"]
    volumes:
      - ./domain_packs:/srv/domain_packs:ro
    ports:
      - "${MOCK_LLM_PORT:-8090}:8090"
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health').read()"]
      interval: 5s
      timeout: 3s
      retries: 10

  litellm:
    image: ghcr.io/berriai/litellm:v1.112.2
    profiles: ["aep"]
    command: ["--config", "/app/config.yaml", "--port", "4000"]
    environment:
      LITELLM_MASTER_KEY: ${LITELLM_MASTER_KEY:-sk-aep-dev-master}     # must start with sk-
      LITELLM_SALT_KEY: ${LITELLM_SALT_KEY:-sk-aep-dev-salt}           # never change once keys are stored
      DATABASE_URL: postgresql://litellm:litellm@postgres:5432/litellm
      MOCK_LLM_BASE: http://mock-llm:8090/v1
      GROQ_API_KEY: ${GROQ_API_KEY:-}
      ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY:-}
      OTEL_EXPORTER: otlp_http
      OTEL_ENDPOINT: http://otel-lgtm:4318
    volumes:
      - ./deploy/litellm/${LITELLM_CONFIG:-config.mock.yaml}:/app/config.yaml:ro
    ports:
      - "${LITELLM_PORT:-4001}:4000"
    depends_on:
      db-init: { condition: service_completed_successfully }
      mock-llm: { condition: service_healthy }
    healthcheck:   # verify: needs python in the image
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4000/health/liveliness').read()"]
      interval: 10s
      timeout: 5s
      retries: 18
      start_period: 30s

  cube:
    image: cubejs/cube:v1.8.37
    profiles: ["aep"]
    environment:
      CUBEJS_DB_TYPE: postgres
      CUBEJS_DB_HOST: postgres
      CUBEJS_DB_PORT: "5432"
      CUBEJS_DB_NAME: ${POSTGRES_DB:-platform}
      CUBEJS_DB_USER: cube_reader
      CUBEJS_DB_PASS: cube_reader
      CUBEJS_DEV_MODE: "false"                    # true would bypass authentication
      CUBEJS_CACHE_AND_QUEUE_DRIVER: memory       # single node; production uses cubestore
      CUBEJS_API_SECRET: ${CUBEJS_API_SECRET:-dev-only-not-used-once-jwk-is-set}
      # Tokens come from the platform's transaction-token service, not from Keycloak.
      CUBEJS_JWK_URL: http://aep-api:8100/v1/.well-known/jwks.json
      CUBEJS_JWT_ISSUER: aep-tts
      CUBEJS_JWT_AUDIENCE: cube
      CUBEJS_JWT_ALGS: RS256
      MARTS_SCHEMA: ${MARTS_SCHEMA:-analytics_marts}
    volumes:
      - ./cube/model:/cube/conf/model:ro
      - ./cube/cube.py:/cube/conf/cube.py:ro
    ports:
      - "${CUBE_PORT:-4000}:4000"
    depends_on:
      db-init: { condition: service_completed_successfully }
    healthcheck:   # /readyz also checks the data source connection
      test: ["CMD", "node", "-e", "require('http').get('http://127.0.0.1:4000/readyz', r => process.exit(r.statusCode === 200 ? 0 : 1)).on('error', () => process.exit(1))"]
      interval: 10s
      timeout: 5s
      retries: 18
      start_period: 20s

  otel-lgtm:
    image: grafana/otel-lgtm:0.42.0
    profiles: ["aep"]
    ports:
      - "3001:3000"
      - "4317:4317"
      - "4318:4318"
    volumes:
      - lgtm_data:/data

  aep-migrate:
    build: ./aep
    profiles: ["aep"]
    command: ["alembic", "upgrade", "head"]
    environment:
      AEP_DB_MIGRATIONS_URL: postgresql+psycopg://aep_migrator:aep_migrator@postgres:5432/aep
    depends_on:
      db-init: { condition: service_completed_successfully }
    restart: "no"

  aep-api:
    build: ./aep
    profiles: ["aep"]
    command: ["uvicorn", "aep.api.main:app", "--host", "0.0.0.0", "--port", "8100"]
    environment:
      AEP_ENV: dev
      AEP_DB_RUNTIME_URL: postgresql+asyncpg://aep_app:aep_app@postgres:5432/aep
      AEP_DB_CONTROL_URL: postgresql+asyncpg://aep_control:aep_control@postgres:5432/aep
      AEP_DB_OPS_URL: postgresql+asyncpg://aep_ops:aep_ops@postgres:5432/aep
      AEP_VALKEY_URL: redis://valkey:6379/0
      AEP_AUTH_ISSUER: http://localhost:${KEYCLOAK_PORT:-8180}/realms/aep
      AEP_AUTH_JWKS_URL: http://keycloak:8080/realms/aep/protocol/openid-connect/certs
      AEP_OPA_URL: http://opa:8181
      AEP_MODEL_GATEWAY_URL: http://litellm:4000/v1
      AEP_MODEL_GATEWAY_KEY: ${LITELLM_MASTER_KEY:-sk-aep-dev-master}
      AEP_DURABLE_ENGINE: ${AEP_DURABLE_ENGINE:-none}
      AEP_TEMPORAL_ADDRESS: temporal:7233
      AEP_PACKS_DIR: /srv/domain_packs
      AEP_PACKS_AUTOLOAD: ${AEP_PACKS_AUTOLOAD:-sample_pack}
      AEP_TXN_SIGNING_KEY_FILE: /run/aep/txn_signing_key.pem
      OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-lgtm:4318
      OTEL_SERVICE_NAME: aep-api
    volumes:
      - ./domain_packs:/srv/domain_packs:ro
      - ./.dev/txn_signing_key.pem:/run/aep/txn_signing_key.pem:ro
    ports:
      - "${AEP_PORT:-8100}:8100"
    depends_on:
      aep-migrate: { condition: service_completed_successfully }
      keycloak: { condition: service_healthy }
      valkey: { condition: service_healthy }
      opa: { condition: service_started }
      litellm: { condition: service_started }
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/v1/health/live').read()"]
      interval: 10s
      timeout: 3s
      retries: 12
      start_period: 10s

  temporal:
    image: temporalio/temporal:1.10.1        # verify the tag pulls; the official sample uses :latest
    profiles: ["durable"]
    command: ["server", "start-dev", "--ip", "0.0.0.0",
              "--db-filename", "/home/temporal/temporal.db", "--namespace", "aep"]
    ports:
      - "7233:7233"
      - "8233:8233"
    volumes:
      - temporal_data:/home/temporal        # without this, workflows vanish on restart

  aep-worker:
    build: ./aep
    profiles: ["durable"]
    command: ["python", "-m", "aep.worker"]
    environment:
      # same variables as aep-api, plus:
      OTEL_SERVICE_NAME: aep-worker
      AEP_DURABLE_ENGINE: temporal
    volumes:
      - ./domain_packs:/srv/domain_packs:ro
      - ./.dev/txn_signing_key.pem:/run/aep/txn_signing_key.pem:ro
    depends_on:
      aep-migrate: { condition: service_completed_successfully }
      temporal: { condition: service_started }

volumes:
  lgtm_data:
  temporal_data:
```

`aep-worker` repeats the `aep-api` environment block; use a YAML anchor (`x-aep-env: &aep-env`) so the two
cannot drift.

### 2.4 Routing in front of the services

`web/nginx.conf` gains one location so the portal reaches the platform on the same origin:

```nginx
location /v1/ {
    proxy_pass http://aep-api:8100;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;            # server-sent events
    proxy_read_timeout 3600s;
}
```

`aep-api` may not be running (the `aep` profile is opt-in), and nginx refuses to start when an upstream host
does not resolve. Use a variable so the name is resolved per request instead:
`resolver 127.0.0.11 valid=10s; set $aep http://aep-api:8100; proxy_pass $aep;`.

The Vite development server gets the equivalent proxy entry for `/v1` → `http://localhost:8100`.

---

## 3. Configuration files

```
deploy/
  compose/aep.yml
  postgres/init-aep.sh
  keycloak/aep-realm.json
  litellm/config.mock.yaml
  litellm/config.live.yaml
  otel/collector.yaml                 # used with the llmops profile (06 §5.2)
  grafana/dashboards/*.json
  k8s/                                # WP-10.2
cube/
  cube.py                             # new: security context → groups, tenant guard (usecases/02 §4)
  model/…                             # updated for Postgres
aep/policies/
  platform/authz.rego
  build/                              # generated; git-ignored
```

### 3.1 `deploy/postgres/init-aep.sh`

Idempotent — safe on every start, and it is how an *existing* data volume (which will not re-run image init
scripts) gets the new databases.

```bash
#!/usr/bin/env bash
set -euo pipefail

ensure_role() {  # name, password, extra attributes
  psql -tAc "select 1 from pg_roles where rolname = '$1'" | grep -q 1 \
    || psql -c "create role \"$1\" login password '$2' $3"
}
ensure_db() {    # name, owner
  psql -tAc "select 1 from pg_database where datname = '$1'" | grep -q 1 \
    || psql -c "create database \"$1\" owner \"$2\""
}

ensure_role aep_migrator aep_migrator ""
ensure_role aep_app      aep_app      ""
ensure_role aep_control  aep_control  ""
ensure_role aep_ops      aep_ops      "bypassrls"
ensure_role aep_auditor  aep_auditor  ""
ensure_role keycloak     keycloak     ""
ensure_role litellm      litellm      ""
ensure_role cube_reader  cube_reader  ""

ensure_db aep      aep_migrator
ensure_db aep_test aep_migrator      # integration tests run here, never in `aep`
ensure_db keycloak keycloak
ensure_db litellm  litellm

# Extensions need a superuser, so they are created here rather than in a migration.
for db in aep aep_test; do
  psql -d "$db" -c "create extension if not exists vector"
  psql -d "$db" -c "create extension if not exists pg_trgm"
done

# Cube reads the marts and nothing else. The schema may not exist until dbt has run.
psql -c "do \$\$ begin
  if exists (select 1 from pg_namespace where nspname = '${MARTS_SCHEMA}') then
    execute 'grant usage on schema ${MARTS_SCHEMA} to cube_reader';
    execute 'grant select on all tables in schema ${MARTS_SCHEMA} to cube_reader';
    execute 'alter default privileges in schema ${MARTS_SCHEMA} grant select on tables to cube_reader';
  end if;
end \$\$;"
```

dbt drops and recreates mart tables on every build, which discards table-level grants. `alter default
privileges` covers tables created by the *same role that ran the statement*; since dbt runs as the warehouse
owner, also add a dbt `on-run-end` hook in `anz_banking/dbt_project.yml`
(`grant select on all tables in schema {{ target.schema }}_marts to cube_reader`, guarded by
`target.type == 'postgres'`) so the grant survives every build. WP-9.1 owns this.

Passwords above are local-development values. Staging and production roles are created by infrastructure code
with generated secrets.

### 3.2 `deploy/litellm/config.mock.yaml`

Every profile routes to `mock-llm`. No provider key needed.

```yaml
model_list:
  - model_name: fast-classifier
    litellm_params: { model: openai/mock-fast, api_base: os.environ/MOCK_LLM_BASE, api_key: mock }
  - model_name: general-reasoning
    litellm_params: { model: openai/mock-general, api_base: os.environ/MOCK_LLM_BASE, api_key: mock }
  - model_name: high-accuracy-planner
    litellm_params: { model: openai/mock-planner, api_base: os.environ/MOCK_LLM_BASE, api_key: mock }
  - model_name: embedding-default
    litellm_params: { model: openai/mock-embed, api_base: os.environ/MOCK_LLM_BASE, api_key: mock }
    model_info: { mode: embedding }
  - model_name: reranker-default
    litellm_params: { model: infinity/mock-rerank, api_base: os.environ/MOCK_LLM_BASE, api_key: mock }
    model_info: { mode: rerank }

litellm_settings:
  drop_params: true
  num_retries: 0            # retries are the platform's decision (02 §10.5)
  request_timeout: 30
  callbacks: ["otel"]

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
  database_url: os.environ/DATABASE_URL
```

### 3.3 `deploy/litellm/config.live.yaml`

Selected with `LITELLM_CONFIG=config.live.yaml`. The mapping is an **example** — which provider serves a
profile is a deployment decision recorded in the model-profile version, and every change runs the evaluation
gate (06 §6.4). Confirm model identifiers against the provider's current model list.

```yaml
model_list:
  # Small and fast: intent classification.
  - model_name: fast-classifier
    litellm_params: { model: anthropic/claude-haiku-5-5, api_key: os.environ/ANTHROPIC_API_KEY }
  # General reasoning: agents, grounded answers, summaries.
  - model_name: general-reasoning
    litellm_params: { model: anthropic/claude-sonnet-5-5, api_key: os.environ/ANTHROPIC_API_KEY }
  # Strongest: planning only.
  - model_name: high-accuracy-planner
    litellm_params: { model: anthropic/claude-opus-5-5, api_key: os.environ/ANTHROPIC_API_KEY }
  # Embeddings: any 1024-dimension model (the platform asserts the dimension).
  - model_name: embedding-default
    litellm_params: { model: openai/bge-m3, api_base: os.environ/EMBEDDING_API_BASE, api_key: os.environ/EMBEDDING_API_KEY }
    model_info: { mode: embedding }
  # Reranker: optional. Without it, retrieval capabilities that set `rerank: true` fall back to the similarity
  # gate (05 §10.4). A cross-encoder of this size wants a GPU; on CPU, expect seconds for 50 candidates.
  - model_name: reranker-default
    litellm_params: { model: infinity/bge-reranker-v2-m3, api_base: os.environ/RERANK_API_BASE, api_key: os.environ/RERANK_API_KEY }
    model_info: { mode: rerank }

litellm_settings:
  drop_params: true
  num_retries: 0
  request_timeout: 60
  callbacks: ["otel"]

router_settings:
  routing_strategy: simple-shuffle
  allowed_fails: 3
  cooldown_time: 30

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
  database_url: os.environ/DATABASE_URL
```

To keep working with the repository's existing free Groq key instead, map the three chat profiles to
`groq/llama-3.3-70b-versatile` with `api_key: os.environ/GROQ_API_KEY`.

A second deployment under the same `model_name` gives load balancing and failover *within* a profile. Only add
one whose provider satisfies the same data policy as the first.

Knowledge retrieval depends on three of these, and each change has a consequence written down elsewhere:

| Change | What must follow |
|---|---|
| A different embedding model | A re-index (`index_version`, ADR-007), a new `embedding-default` profile version, then `aep knowledge calibrate --apply` for every retrieval capability — until then the relevance gate is off for it (02 §14.7) |
| An embedding model that encodes questions and passages differently (E5, Qwen3-Embedding and similar) | Set `query_prefix` / `document_prefix` in the profile's `default_params` (02 §15). `bge-m3` needs neither. |
| Adding, removing or changing the reranker | A new `reranker-default` profile version and recalibration. Confirm the provider prefix for rerank endpoints against the gateway's current documentation. |

**Parsing PDF and Office documents.** The `docling` parser is an optional extra of the worker image only
(`docker build --build-arg AEP_EXTRAS=docling`); the API image never contains it. Its layout and table models
are downloaded at image build time and the worker runs it with the network denied, so a document cannot cause
a fetch. A source that needs it sets `parser: docling` (08 §8.3); a deployment without the extra rejects such
documents at the ingestion API with `422`.

LiteLLM operating notes, each from its documentation: `/metrics` needs a key since 1.85; set `LITELLM_MODE=PRODUCTION`
and one worker per pod in production; run schema migrations from a job with `DISABLE_SCHEMA_UPDATE=true` on
serving pods; the end-user `user` field is client-supplied and therefore spoofable — the platform is the only
client, which is why that is acceptable here.

### 3.4 `deploy/keycloak/aep-realm.json`

Contains the realm, clients, client scopes with the mappers in 04 §2.1, realm roles, the two organizations
(`acme`, `globex`) with their members, and the six development users (04 §2.4). Keycloak imports only when the
realm does not already exist — after editing the file, drop the `keycloak` database (`make aep-reset-identity`)
or the change is silently ignored.

---

## 4. Make targets

Added to the root `Makefile`, following its existing style (one `##` help line each).

| Target | Does |
|---|---|
| `aep-dev-keys` | Generates `.dev/txn_signing_key.pem` if absent (`.dev/` is git-ignored) |
| `aep-policies` | `aep policies build` — assembles and tests the policy bundle into `aep/policies/build` |
| `aep-up` | `aep-dev-keys`, `aep-policies`, then `$(COMPOSE_AEP) --profile aep up -d --wait` |
| `aep-durable-up` | `AEP_DURABLE_ENGINE=temporal $(COMPOSE_AEP) --profile aep --profile durable up -d --wait` |
| `aep-down` | Stops and removes the `aep` and `durable` services; keeps volumes and the base stack |
| `aep-reset-identity` | Drops and recreates the `keycloak` database, restarts Keycloak |
| `aep-dev` | Runs `aep-api` on the host with reload against the Compose dependencies |
| `aep-lint` | `ruff check`, `ruff format --check`, `mypy`, `lint-imports` |
| `aep-test` | Unit tests only — no services needed |
| `aep-test-int` | Integration and security tests — needs `postgres`, `opa`, `valkey` |
| `aep-e2e` | End-to-end scenarios T01–T17 against the running stack |
| `aep-eval` | `aep eval run --all --mode mock --fail-on-gate` |
| `aep-token USER=alice` | Prints an access token for a development user (password grant on `aep-dev-cli`) |
| `aep-ask Q="…" USER=alice` | Sends a request and pretty-prints the result |
| `aep-dashboards` | Posts the Grafana dashboards to the local Grafana |
| `llmops-up` | Starts the Langfuse stack and the fan-out collector |

Quick start after implementation:

```bash
make stack-up && make local-build      # existing: warehouse, API, dashboard, marts
make aep-up                            # the platform, with mock models
make aep-ask Q="What is the weather in Hanoi today?"
make aep-durable-up                    # add Temporal for approvals and writes
```

---

## 5. Production topology

Kubernetes, one cluster per environment, namespaces as in 01 §7.2.

| Component | Deployment | Scaling | Notes |
|---|---|---|---|
| `aep-api` | Deployment, ≥ 3 replicas across zones, OPA sidecar | HPA on CPU and request rate | Stateless. Readiness gates on Postgres, OPA and registry cache. |
| `aep-worker` | Deployment, ≥ 2 replicas, OPA sidecar | KEDA on Temporal task-queue backlog | Graceful shutdown waits for running activities |
| Keycloak | Keycloak Operator, ≥ 2 replicas, external PostgreSQL | — | Patch releases roll without downtime; a minor upgrade needs a full restart |
| LiteLLM | Deployment, ≥ 2 replicas, one worker per pod | HPA | External PostgreSQL and Valkey; migrations from a job |
| Cube | API deployment + refresh worker + Cube Store | HPA on the API | `cubestore` cache driver; pre-aggregations for hot queries |
| Temporal | Official Helm chart with PostgreSQL persistence, or Temporal Cloud | Per Temporal guidance | Server 1.30+ needs chart 0.73.1+ |
| PostgreSQL | Managed service or CloudNativePG, HA, point-in-time recovery | Vertical first; read replica for reporting | `vector` extension required; separate instances for platform, Keycloak, LiteLLM, Temporal |
| Valkey | Managed or operator, primary + replica | — | Losing it degrades rate limiting; nothing correctness-critical lives there |
| Collector | DaemonSet or gateway Deployment | — | Tail sampling here |
| Ingress | Gateway API implementation (Envoy Gateway) + WAF | — | TLS, request size limits, coarse rate limits, routes `/v1/*` |

Network: default-deny NetworkPolicies; `aep-*` may reach only Postgres, Valkey, OPA (localhost), Keycloak,
LiteLLM, Cube, Temporal, the collector and the egress proxy. Tools reach external hosts only through the
egress proxy, whose allow-list is generated from active tool manifests.

Secrets: External Secrets Operator synchronising from the secret store; mounted as files; rotated without
redeploying where the consumer supports reload (signing keys, provider keys in LiteLLM).

### 5.1 Reference mapping to AWS

The repository's cloud path is already AWS and Snowflake; the platform maps onto it as follows.

| Need | AWS service |
|---|---|
| Kubernetes | EKS |
| PostgreSQL with pgvector | RDS for PostgreSQL or Aurora PostgreSQL |
| Valkey | ElastiCache for Valkey |
| Object storage | S3 with per-tenant prefixes and SSE-KMS |
| Secrets | Secrets Manager + External Secrets Operator |
| Model providers behind LiteLLM | Amazon Bedrock and/or direct provider APIs |
| Data pipelines | MWAA (existing design) |
| Warehouse | Snowflake (existing design); Cube connects with a read-only role |
| Telemetry | Managed Prometheus and Grafana, or self-hosted Tempo/Loki/Mimir |
| Ingress and WAF | ALB + AWS WAF in front of the Gateway |

Nothing in the platform depends on AWS; each row is an adapter or a configuration value.

---

## 6. Supply chain and delivery

### 6.1 Rules

| Rule | How |
|---|---|
| No floating image tags | Every image reference in a committed file is `name:tag@sha256:digest`. CI fails on `:latest`, `:main-stable` or a missing digest. |
| Verify signatures for third-party images that publish them | LiteLLM: `cosign verify` with the keyless identity from its release notes. Record the verification in the dependency-update pull request. |
| Lock everything | `uv.lock` committed; `uv sync --locked` in CI and in the image build. |
| Cooling-off for new releases | `[tool.uv] exclude-newer` set seven days back; the web project's existing seven-day quarantine stays. |
| No LLM gateway SDK in the platform | The platform depends on `openai` as an HTTP client only. `litellm` must not appear in `aep/uv.lock`; a CI check greps for it. |
| Pin CI actions by commit SHA | Not by tag — the March 2026 compromise travelled through a CI dependency. |
| Scan and attest | SBOM (CycloneDX) per image; vulnerability scan; images signed with cosign; provenance attestation. |
| Secrets never in the repository | Secret scanning in CI and as a pre-commit hook. |

### 6.2 Pipeline

| Stage | Runs | Blocks merge |
|---|---|---|
| Lint | `ruff`, `mypy --strict` on `aep/src`, `lint-imports`, `opa check --strict`, manifest validation of every pack | Yes |
| Unit | `pytest -m unit` with coverage ≥ 85 % on `aep/src/aep` excluding `devtools` | Yes |
| Policy | `opa test` | Yes |
| Integration and security | `pytest -m "integration or security"` with Postgres, OPA and Valkey service containers | Yes |
| Evaluation (mock) | `aep eval run --all --mode mock --fail-on-gate` | Yes |
| Build | Image build, SBOM, scan, sign | Yes on critical findings |
| End-to-end | Compose stack, T01–T17 | Yes on the main branch |
| Evaluation (live) | Nightly on staging | Alerts |

### 6.3 Releasing

- **Platform**: trunk-based; each merge builds a signed image; Argo CD promotes by pull request to the
  environment repository; database migrations run as a pre-sync job and are backward-compatible with the
  previous image (expand, then contract in a later release).
- **Domain packs**: built by their own pipeline into a signed bundle, submitted to the registry API, and moved
  through the lifecycle (08 §9). A pack release never requires a platform release.
- **Policies**: bundle built and signed in CI; OPA sidecars pull it; the new revision is recorded on activation.
- **Model profiles**: gateway configuration change + profile version bump + evaluation gate.

Rollback: platform → previous image (migrations are backward-compatible). Pack → transition the previous
release back to `active`. Policy → previous bundle. Model → previous gateway mapping. Each is one action and
each is audited.

---

## 7. Runbooks

Kept as Markdown under `docs/runbooks/` (WP-7.4 writes the full text). The first nine:

| Runbook | Trigger | First actions |
|---|---|---|
| Policy decision point down | `policy.unavailable` rate > 0; readiness failing | Requests are failing closed by design. Check the sidecar, the bundle download and its signature. Do **not** enable any bypass — none exists. |
| Stop a misbehaving capability | Unexpected side effects, cost spike, abuse report | `POST /v1/admin/kill-switch`. Confirm the registry revision moved. Cancel in-flight workflows. Review audit events for the capability. |
| Approval backlog | Pending approvals ageing | Check approver role membership; extend expiry per tenant setting; expired approvals fail cleanly and can be re-requested. |
| Model provider outage | `model.unavailable` rate rising | Same-policy fallbacks inside the profile engage automatically. Rules-only classification keeps simple reads working. Never remap a profile to a provider with a looser data policy under pressure. |
| Tenant budget exhausted | `budget.exhausted` for one tenant | Confirm with `usage_daily`; raise the virtual-key budget only on the tenant owner's request; look for a loop first. |
| Suspected cross-tenant exposure | Report or anomaly | Page security. Suspend the capability. Pull audit events and policy decisions for the request ids. Verify row-level security is still forced on the affected tables. |
| Audit chain verification failed | Alert from `aep audit verify` | Page security. Preserve the database. Compare with the exported copy in write-once storage. |
| Rotate a signing or provider key | Schedule or suspected leak | Publish new key → switch key id → retire old key after one token lifetime. For provider keys: update the secret, reload LiteLLM, verify, revoke the old key at the provider. |
| A knowledge source has gone dark | `aep_knowledge_sync_age_seconds` past the source's limit; users report "nothing found" for a whole topic | By design: permissions older than the limit are not trusted. Check the pipeline that pushes the source and its service identity; a `409` on `sync` means the sweep was refused because it would delete more than 30 % — find out why before using `allow_mass_delete`. Do **not** raise `maxAgeHours` to bring it back without the data owner. |

---

## 8. Capacity, backup and recovery

Sizing starting points for a tenant population in the low hundreds and about 20 requests per second at peak:
three `aep-api` pods (1 vCPU, 1 GiB each), two workers, PostgreSQL 4 vCPU / 16 GiB with 200 connections behind
a pooler, Valkey 1 GiB. The dominant latency is model calls, not platform compute; load-test with the mock
model to find platform limits and with real profiles to find provider limits.

| Data | Backup | Recovery objective |
|---|---|---|
| Platform PostgreSQL | Continuous archiving, point-in-time recovery, daily snapshot, cross-zone replica | RPO ≤ 5 minutes, RTO ≤ 1 hour |
| Audit events | Additionally exported to write-once object storage hourly | No loss tolerated |
| Temporal persistence | As PostgreSQL | In-flight workflows resume after restore |
| Keycloak database | As PostgreSQL | Sign-in unavailable during restore; issued tokens stay valid until expiry |
| Knowledge index | Rebuildable from sources; backed up with PostgreSQL | Re-ingestion is the fallback |
| Valkey | None | Rebuilt empty |

Disaster-recovery rehearsal twice a year: restore PostgreSQL to a new instance, run `aep audit verify` for every
tenant, replay one pending approval workflow to completion.
