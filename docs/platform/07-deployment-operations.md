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

An environment holds one or more **cells** (04 §5.1). A cell is everything in §5 deployed once, in one
region, named by `AEP_CELL_ID` and `AEP_CELL_REGION`; a tenant lives in exactly one. Most deployments are one
cell. A second cell is how a tenant gets another region or stronger separation — its own database, workers,
gateway, provider account, semantic layer and signing key — and it is a deployment, not a setting. Cells
share nothing at run time; they may share an identity provider and the pipeline that builds them.

---

## 2. Local topology

### 2.1 Services and ports

All host ports are overridable with the variable shown. Existing services are unchanged except where noted.

| Service | Image | Profile | Host port | Purpose |
|---|---|---|---|---|
| `postgres` | `pgvector/pgvector:0.8.7-pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` (**changed** from `postgres:16`) | default | 5432 `POSTGRES_PORT` | Warehouse + platform databases |
| `api` | built `./api` | default | 8000 `API_PORT` | Collections data API |
| `web` | built `./web` | default | 3000 `WEB_PORT` | The collections portal: its own pages (Ingest, data) |
| `airflow` | built `./airflow` | `pipeline` | 8081 `AIRFLOW_PORT` | Data pipelines |
| `db-init` | `pgvector/pgvector:0.8.7-pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` | `aep` | — | One-shot: databases, roles, extension |
| `keycloak` | `quay.io/keycloak/keycloak:26.8.4@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165` | `aep` | 8180 `KEYCLOAK_PORT` | Identity |
| `opa` | `openpolicyagent/opa:1.23.0-static@sha256:5eda3af02ff7b2c5f12bbf893a5bdebfde3adb8d6338e7fcf1f37d90b819e88d` | `aep` | 8181 `OPA_PORT` | Policy decisions |
| `valkey` | `valkey/valkey:9.2.1-alpine3.24@sha256:89a978dab433c98ba6dfcd06cb94a8adb57ccc465306d35e4e03bd3ce5083b66` | `aep` | 6379 `VALKEY_PORT` | Rate limits, caches |
| `console-valkey` | `valkey/valkey:9.2.1-alpine3.24@sha256:89a978dab433c98ba6dfcd06cb94a8adb57ccc465306d35e4e03bd3ce5083b66` | `aep` | — (no published port) | The console's own session store: no persistence, shared with nothing (04 §9.9) |
| `mock-llm` | built `./aep` | `aep` | 8090 `MOCK_LLM_PORT` | Scripted model responses |
| `litellm` | `ghcr.io/berriai/litellm:v1.112.2@sha256:3c608333c550304e7fbfa2bcfc0cb9d6a901bba99d9b797d0ea1e3dcb268ed6f` | `aep` | 4001 `LITELLM_PORT` | Model gateway |
| `cube` | `cubejs/cube:v1.8.37` | `aep` | 4000 `CUBE_PORT` | Semantic layer |
| `otel-lgtm` | `grafana/otel-lgtm:0.42.0@sha256:4985d774edb38c05314eb517b929af7464340d8e025e4aff789d395ca74281f1` | `aep` | 3001 Grafana, 4317, 4318 | Traces, metrics, logs |
| `aep-migrate` | built `./aep` | `aep` | — | One-shot: `alembic upgrade head` |
| `aep-api` | built `./aep` | `aep` | 8100 `AEP_PORT` (the host port Compose publishes — a Compose variable, not a platform setting; inside the container the API listens on `AEP_HTTP_PORT`) | The platform API |
| `aep-console` | built `./console` | `aep` | 3100 `CONSOLE_PORT` | The console: where people ask, approve, review, own a use case, administer a tenant, audit and operate (04 §9.9). Not in the request path of anything else |
| `temporal` | `temporalio/temporal` (CLI 1.10.1) | `durable` | 7233, 8233 (UI) | Durable execution |
| `aep-worker` | built `./aep` | `durable` | — | Workflows, activities, jobs |
| Langfuse stack | `docker.langfuse.com/langfuse/langfuse:4` + stores | `llmops` | 3002 | Engineering workbench for development and staging (06 §5.2). Where Opik or MLflow is already run, point the collector at that and leave this profile off |

Port notes: 8080 is left free because `make docs` serves dbt documentation there. LiteLLM and Cube both default
to 4000 inside their containers; on the host LiteLLM is published on 4001.

Approximate memory for the `aep` profile: 3 GB. With `durable`: 3.5 GB. With `llmops`: add 3 GB.

**Verify every image tag by pulling it** before committing the Compose file (WP-0.2). After the first successful
pull, replace each tag with `tag@sha256:<digest>` — the digest of the multi-platform index, which is what
`docker image inspect --format '{{json .RepoDigests}}'` reports. WP-0.2 pulled and pinned the six images it uses
(above, and in `deploy/compose/aep.yml` and the root `docker-compose.yml`); every tag existed, none had to change.
`grafana/otel-lgtm:0.42.0` is among them. `cubejs/cube:v1.8.37` and `temporalio/temporal:1.10.1` also exist and
are pinned by the work packages that add their services (WP-9.1, WP-5.2). Keycloak then moved from the 26.8.2
first written here to 26.8.4, the newest patch of its line (04 §2.5 asks for the latest): the realm was rebuilt
and exported on 26.8.4, and the end-to-end smoke test passed on both.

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
in the image, remove the health check and change dependants to `condition: service_started`. WP-0.2 checked the
ones it ships: Keycloak's `/dev/tcp` check works with the image's bash, the LiteLLM image has `python`
(`/app/.venv/bin/python`), Valkey has `valkey-cli`; `otel-lgtm` keeps the health check its image declares
(`/otel-lgtm/docker/healthcheck.sh`). No health check had to be removed.

The committed file grows towards this one: WP-0.2 leaves out `temporal` and `aep-worker` (WP-5.2), `cube`
(WP-9.1), `console-valkey` and `aep-console` (WP-11.3 — `./console` does not exist before it), and runs
`aep version` in `aep-migrate` until WP-0.3.

```yaml
services:
  db-init:
    image: pgvector/pgvector:0.8.7-pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f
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
    image: quay.io/keycloak/keycloak:26.8.4@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165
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
    image: openpolicyagent/opa:1.23.0-static@sha256:5eda3af02ff7b2c5f12bbf893a5bdebfde3adb8d6338e7fcf1f37d90b819e88d
    profiles: ["aep"]
    command: ["run", "--server", "--addr", ":8181", "--watch", "/policies"]
    volumes:
      - ./aep/policies/build:/policies:ro
    ports:
      - "${OPA_PORT:-8181}:8181"
    # No health check: the static image has no shell. aep-api's readiness probes GET /health.

  valkey:
    image: valkey/valkey:9.2.1-alpine3.24@sha256:89a978dab433c98ba6dfcd06cb94a8adb57ccc465306d35e4e03bd3ce5083b66
    profiles: ["aep"]
    command: ["valkey-server", "--save", "", "--appendonly", "no"]
    ports:
      - "${VALKEY_PORT:-6379}:6379"
    healthcheck:
      test: ["CMD", "valkey-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10

  console-valkey:       # the console's own session store; no published port, no persistence
    image: valkey/valkey:9.2.1-alpine3.24@sha256:89a978dab433c98ba6dfcd06cb94a8adb57ccc465306d35e4e03bd3ce5083b66
    profiles: ["aep"]
    command: ["valkey-server", "--save", "", "--appendonly", "no"]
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
    image: ghcr.io/berriai/litellm:v1.112.2@sha256:3c608333c550304e7fbfa2bcfc0cb9d6a901bba99d9b797d0ea1e3dcb268ed6f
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
    healthcheck:   # the image ships python (/app/.venv/bin/python)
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
    image: grafana/otel-lgtm:0.42.0@sha256:4985d774edb38c05314eb517b929af7464340d8e025e4aff789d395ca74281f1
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
    command: ["sh", "-c", "alembic upgrade head && aep dev seed"]
    environment:
      AEP_ENV: dev   # no default (02 §19); the seed runs only in dev and test
      AEP_DB_MIGRATIONS_URL: postgresql+psycopg://aep_migrator:aep_migrator@postgres:5432/aep
      # `aep dev seed` runs in this service after the migration (dev and test only) and needs what the
      # API needs to install and enable the autoloaded packs: the control and ops connections, the
      # pack directory and the list — the same values as on aep-api, with service names, not localhost. The
      # runtime connection too: activating a release reads the registry's revision on the request-path role.
      AEP_DB_RUNTIME_URL: postgresql+asyncpg://aep_app:aep_app@postgres:5432/aep
      AEP_DB_CONTROL_URL: postgresql+asyncpg://aep_control:aep_control@postgres:5432/aep
      AEP_DB_OPS_URL: postgresql+asyncpg://aep_ops:aep_ops@postgres:5432/aep
      AEP_PACKS_DIR: /srv/domain_packs
      AEP_PACKS_AUTOLOAD: ${AEP_PACKS_AUTOLOAD:-sample_pack}  # a name with no directory stops the seed
      # Enabling a pack that ships a policy file compares it with the running bundle (04 §4.2), so the
      # seed must be able to ask OPA. It waits up to 30 s for OPA to answer /health and to have loaded
      # the bundle that `make aep-up` built, before enabling anything.
      AEP_OPA_URL: http://opa:8181
    volumes:
      - ./domain_packs:/srv/domain_packs:ro
    depends_on:
      db-init: { condition: service_completed_successfully }
      opa: { condition: service_started }
    restart: "no"

  aep-api:
    build: ./aep
    profiles: ["aep"]
    command: ["uvicorn", "aep.api.main:app", "--host", "0.0.0.0", "--port", "8100", "--no-access-log"]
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
      AEP_PACKS_AUTOLOAD: ${AEP_PACKS_AUTOLOAD:-sample_pack}  # a name with no directory stops the seed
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

  aep-console:
    build: ./console
    profiles: ["aep"]
    environment:
      APP_ENV: dev
      AEP_CONSOLE_PUBLIC_URL: http://localhost:${CONSOLE_PORT:-3100}
      AEP_CONSOLE_API_URL: http://aep-api:8100
      AEP_CONSOLE_OIDC_ISSUER: http://localhost:${KEYCLOAK_PORT:-8180}/realms/aep
      AEP_CONSOLE_OIDC_BACKCHANNEL_URL: http://keycloak:8080/realms/aep
      AEP_CONSOLE_OIDC_CLIENT_ID: aep-console
      AEP_CONSOLE_OIDC_CLIENT_SECRET: ${AEP_CONSOLE_OIDC_CLIENT_SECRET:-aep-console-dev-secret}   # the value the development realm gives the client
      AEP_CONSOLE_VALKEY_URL: redis://console-valkey:6379/0
      AEP_CONSOLE_INTERNAL_PORT: 9100      # /healthz and /metrics; not published
      AEP_CONSOLE_LINKS_FILE: /etc/aep-console/links.yaml
      # AEP_CONSOLE_SESSION_KEY is generated at start in dev and test; required elsewhere (§2.5)
    volumes:
      - ./deploy/console/links.yaml:/etc/aep-console/links.yaml:ro
    ports:
      - "${CONSOLE_PORT:-3100}:3100"
    depends_on:
      keycloak: { condition: service_healthy }
      console-valkey: { condition: service_healthy }
      aep-api: { condition: service_healthy }
    healthcheck:   # verify: needs python in the image
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9100/healthz').read()"]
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

**An optional detector.** The platform runs without one — the built-in patterns are always present and no
control depends on detection (04 §7.3). A deployment that wants a classifier adds the reference service
under its own profile and points the platform at it:

```yaml
  guard-detector:
    build: ./deploy/guard-detector            # WP-6.10: a small HTTP server implementing POST /v1/detect
    profiles: ["guards"]
    environment:
      DETECTOR_MODEL: ""                      # a text-classification model id; the operator's choice and licence
    ports: ["8190:8190"]
# and on aep-api and aep-worker:
#   AEP_GUARD_DETECTOR_URL: http://guard-detector:8190
#   AEP_INTERNAL_HOSTS: localhost,guard-detector,mock-llm
```

`AEP_INTERNAL_HOSTS` is also where a deployment states which of its tools' hosts are inside the enterprise:
the ERP, the ticket system, an internal search. Anything not listed there or among the first-party hosts is
outside, and a tool that can reach it is treated as a way to send data out (02 §20.8). The same list decides
which hosts a tool may reach at a private or loopback address: a host that is not on it is refused when its
name resolves inside the enterprise's network, whatever the pack's manifest lists (05 §9). Review this list as
carefully as a firewall rule: adding a host to it removes an approval and opens an address.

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

The console does not use this location: its own server forwards `/api/v1/…` to the platform (04 §9.9).

### 2.5 The console's settings

The console's server reads these. They are **not** platform settings and are not in 02 §19: `aep_console` does
not import `aep` and has its own configuration.

| Setting | Default | Meaning |
|---|---|---|
| `AEP_CONSOLE_PUBLIC_URL` | `http://localhost:3100` | The address people open. Origin checks, redirect URIs and cookie rules derive from it |
| `AEP_CONSOLE_API_URL` | `http://aep-api:8100` | Where `/api/v1/…` is forwarded |
| `AEP_CONSOLE_OIDC_ISSUER` | `http://localhost:8180/realms/aep` | Expected `iss`; the browser is sent here |
| `AEP_CONSOLE_OIDC_BACKCHANNEL_URL` | *(the issuer)*; in compose `http://keycloak:8080/realms/aep` | Where the server itself calls the token endpoint and reads keys |
| `AEP_CONSOLE_OIDC_CLIENT_ID` | `aep-console` | |
| `AEP_CONSOLE_OIDC_CLIENT_SECRET` | *(none; `aep-console-dev-secret` in compose, the value the development realm gives the client)* | Required |
| `AEP_CONSOLE_VALKEY_URL` | `redis://console-valkey:6379/0` | The console's own session store, not the platform's Valkey |
| `AEP_CONSOLE_SESSION_KEY` | *(none; generated at start in `dev` and `test`)* | 32 random bytes, base64. Encrypts the tokens in the session store (AES-256-GCM). Required outside `dev` and `test` |
| `AEP_CONSOLE_SESSION_IDLE_S` | 1800 (300–43200) | A session ends after this long of a person's inactivity (a call the web application's timers make does not extend it, 04 §9.9) |
| `AEP_CONSOLE_SESSION_MAX_S` | 28800 (900–86400) | A session ends this long after sign-in whatever its use |
| `AEP_CONSOLE_INTERNAL_PORT` | 9100 | The port for `/healthz` and `/metrics`; not published. The health check and the scrape use it |
| `AEP_CONSOLE_LINKS_FILE` | `/etc/aep-console/links.yaml` | The links to other consoles (`deploy/console/links.yaml`, 04 §9.9) |
| `APP_ENV` | `dev` | As for the platform |

The tenant setting `notifications.link_base` is the console's public address: the notices that send approvers,
reviewers and administrators to a page end in a link under it (02 §13.6).

---

## 3. Configuration files

```
deploy/
  compose/aep.yml
  postgres/init-aep.sh
  keycloak/aep-realm.json
  litellm/config.mock.yaml
  litellm/config.live.yaml
  console/links.yaml                  # the console's links to other consoles (04 §9.9)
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
ensure_role aep_purge    aep_purge    ""          # a tenant's purge only; no service holds its URL outside dev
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
  - model_name: judge-default
    litellm_params: { model: openai/mock-judge, api_base: os.environ/MOCK_LLM_BASE, api_key: mock }

litellm_settings:
  # No drop_params here: see below.
  num_retries: 0            # retries are the platform's decision (02 §10.5)
  request_timeout: 30
  callbacks: ["otel"]

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
  database_url: os.environ/DATABASE_URL
```

**No `drop_params` in the mock configuration** (WP-0.2). With `litellm_settings.drop_params: true`, LiteLLM
1.112.2 answers an upstream **HTTP 422** on `/v1/chat/completions` with **HTTP 200 and the body `null`**; 400,
404, 429, 500 and 501 pass through as errors, and without `drop_params` a 422 passes through too (measured
against a stub upstream answering each status). The mock's "no fixture matched" is exactly such a 422, meant
to be loud (05 §12.4), and the mock accepts every parameter, so the setting would only hide a missing fixture.
The live configuration keeps it; the platform's gateway client must treat a body that is not a completion as an
upstream error, whatever the status (WP-2.2).

**What LiteLLM reports about the model** (1.112.2, measured against the mock stack, WP-2.2). The `model` of a
chat or embeddings body is the **model group** — the profile's name — not the upstream model: a call to
`fast-classifier` comes back as `"model": "fast-classifier"` although `mock-fast` served it. The response header
`x-litellm-model-name` (`openai/mock-fast`) is the deployment LiteLLM is **configured** with — its own account of
the route, not anything the upstream reported — and the gateway client records it, provider prefix dropped, as
`provider_model` (02 §15). A **rerank** response carries neither: no `model` in the body (counts are in
`meta.tokens`) and no model header, only `x-litellm-model-id` and `x-litellm-model-group`; the client records
none. `GET /v1/model/info` lists every group with its `litellm_params.model`, the reranker included
(`infinity/mock-rerank`); `LiteLLMGateway.configured_models()` reads it. Chat responses carry no
`x-litellm-response-cost` when the model has no price (the mock); a rerank carries `0.0`.

### 3.3 `deploy/litellm/config.live.yaml`

Selected with `LITELLM_CONFIG=config.live.yaml`. The mapping is an **example** — which provider serves a
profile is a deployment decision recorded in the model-profile version, and every change runs the evaluation
gate (06 §6.4). Confirm model identifiers against the provider's current model list.
**Name a model the provider does not move**: a dated or versioned identifier, never a floating alias, and the same one the profile is pinned to (`aep models pin`, 02 §15) — the platform sees the identifier the gateway is configured with, not what the provider serves under it.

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
  # Judging models (06 §6.8). A profile of its own: changing the model that answers must not change the
  # model that judges. Record what it is pinned to with `aep models pin` (02 §15).
  - model_name: judge-default
    litellm_params: { model: anthropic/claude-sonnet-5-5, api_key: os.environ/ANTHROPIC_API_KEY }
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
  drop_params: true         # beware: an upstream 422 becomes HTTP 200 with a `null` body (§3.2)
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
(`acme`, `globex`) and the nine development users (04 §2.4), the console's client `aep-console` beside `aep-portal` (04 §2.1) among the clients. Keycloak imports only when the
realm does not already exist — after editing the file, drop the `keycloak` database (`make aep-reset-identity`)
or the change is silently ignored.

`deploy/keycloak/bootstrap.py` then applies, through the administrative interface and idempotently, what the
import file of the pinned version cannot hold or what WP-0.2 finds it does not import: each organization's
groups, the role assigned to each group, each user's membership of organizations and groups — `heidi` in
both — and the service client `kb-sync-acme`. It runs as the last step of `make aep-up` and of
`make aep-reset-identity`, after Keycloak is healthy; `--check` prints what it would change and changes nothing.
The same script, pointed at another realm, is the reference for how a production tenant's groups are
built; production membership comes from the enterprise directory, never from a script.

**What the import file of Keycloak 26.8 holds** (WP-0.2, by test: build the realm through the administrative
API, export it, drop the `keycloak` database, start from the file alone, run `bootstrap.py`). Everything:
organizations (`organizations[]`), their groups with the realm role of each (`organizations[].groups[]`,
`realmRoles`), membership of organizations *and* of their groups (`organizations[].members[]` with the member's
group ids and `membershipType`), the service client with its mappers, role scope and its service account's
role. After an import `bootstrap.py` finds nothing to change; it stays as the idempotent guard against drift and
as the reference above. A user's own `groups` list in the file is empty: organization groups are not realm
groups.

How the file is produced: build the realm through the administrative API, then with Keycloak stopped
`kc.sh export --realm aep --users same_file --file <file>` (26.8 accepts `--users realm_file` only for a
directory export), then remove `components."org.keycloak.keys.KeyProvider"` — the realm's generated private keys
and secrets — so that Keycloak generates fresh keys at import and no key is committed. The only secrets left are
the documented development values `aep-console-dev-secret` and `kb-sync-acme-dev-secret` (the latter
overridable as `KB_SYNC_ACME_CLIENT_SECRET`), and the users' password hashes of `password`.

---

## 4. Make targets

Added to the root `Makefile`, following its existing style (one `##` help line each).

`AEP_ENV` has no default (02 §19): a platform process started without it refuses to start. Every target
below that runs one on the host sets it (`dev`, or `test` for the test targets), and every command written
out in these documents for the host carries it — `AEP_ENV=dev uv run aep …` — so that it works when pasted.

| Target | Does |
|---|---|
| `aep-dev-keys` | Generates `.dev/txn_signing_key.pem` if absent (`.dev/` is git-ignored) |
| `aep-policies` | `aep policies build` — assembles and tests the policy bundle into `aep/policies/build` |
| `aep-up` | `aep-dev-keys`, `aep-policies`, then `$(COMPOSE_AEP) --profile aep build` of the profile's own services (three run the `./aep` image, and a stale one hides a change; `up --build` would rebuild `api` and `web` too), then `$(COMPOSE_AEP) --profile aep up -d --wait`, then `deploy/keycloak/bootstrap.py` (§3.4) |
| `aep-durable-up` | `AEP_DURABLE_ENGINE=temporal $(COMPOSE_AEP) --profile aep --profile durable up -d --wait` |
| `aep-down` | Stops and removes the `aep` and `durable` services; keeps volumes and the base stack |
| `aep-reset-identity` | Drops and recreates the `keycloak` database, restarts Keycloak (which imports `aep-realm.json` into the empty database), then runs `deploy/keycloak/bootstrap.py` |
| `aep-dev` | Runs `uvicorn aep.api.main:app --reload --port 8100 --no-access-log` with `AEP_ENV=dev` on the host, against the Compose dependencies |
| `console-dev` | Runs the console's server and the Vite development server on the host with reload, against the Compose dependencies (needs `aep-up`) |
| `console-test` | The console's tests: `pytest` on `console/server`, Vitest on `console/web`, `lint-imports`, and the accessibility check with Playwright and `@axe-core/playwright` |
| `console-types` | Generates `console/web/src/api/schema.d.ts` from the platform's OpenAPI document; never edited by hand |
| `console-build` | Builds the web application and the `aep-console` image from `./console` |
| `aep-lint` | `ruff check`, `ruff format --check`, `mypy`, `lint-imports` |
| `aep-test` | Unit tests only — no services needed |
| `aep-test-int` | Integration and security tests — needs `postgres`, `opa`, `valkey` |
| `aep-e2e` | End-to-end scenarios T01–T25 against the running stack |
| `aep-verify` | Everything that must pass before a release, in order: lint, unit, integration and security, `aep-up`, `aep-durable-up`, `aep-e2e`, `aep-isolation`, `aep-containment`, `aep-eval` (WP-8.2) |
| `aep-isolation` | `aep isolation audit` and `aep isolation check` against the running stack (04 §5.4) — needs `postgres`, `valkey` |
| `aep-policies-replay` | `aep policies replay` of the built bundle over the stored decisions (04 §4.8) |
| `aep-containment` | `aep guards containment` for every pack under `domain_packs/` (06 §8.2) — needs `postgres`, `opa`, `valkey` and the durable engine: run it after `aep-durable-up` |
| `aep-eval` | `aep eval run --all --mode mock --fail-on-gate` |
| `aep-eval-judges` | `aep eval judge --all` — validates every judge against its labelled cases (06 §6.8), skipping one whose prompt and model already have a passing row. Needs real model credentials: it is part of the nightly live evaluation and of every release, not of `aep-verify` |
| `aep-token USER=alice` | Prints an access token for a development user: a scripted browser sign-in on `aep-dev-cli` (authorization code with PKCE, `aep.devtools.dev_token`) — no client of the realm accepts the password grant, whose tokens carry no `auth_time` (04 §2.1). `ORG=<alias>` names the organization for a user who belongs to several (several may be named); `CLIENT=<id>` prints a service client's token instead (client credentials, secret `<CLIENT_ID>_CLIENT_SECRET` from the environment or `.env`); `CLAIMS=1` prints the decoded payload, unverified, instead of the token |
| `aep-ask Q="…" USER=alice` | Sends a request and pretty-prints the result |
| `aep-dashboards` | Posts the Grafana dashboards to the local Grafana |
| `llmops-up` · `llmops-down` | Starts, and stops, the workbench of the `llmops` profile (Langfuse) and the fan-out collector |
| `aep-catalog` · `aep-eval-collections` · `eval-compare` | The collections use case's own targets (WP-9.4, WP-9.7): load the data catalogue source; run the collections suites; compare two evaluation runs |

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
| `aep-console` | Deployment, 2 replicas; sessions in its own Valkey instance, so any replica serves any request | HPA on request rate | Stateless. Its network policy: in from the ingress, out to the API, the identity provider and its own Valkey instance only (WP-10.2). Readiness: `GET /healthz` on the internal port (`AEP_CONSOLE_INTERNAL_PORT`) |
| Console Valkey | Its own instance, not the platform's | — | Losing it signs everyone out of the console and affects nothing else |
| Valkey | Managed or operator, primary + replica | — | Losing it degrades rate limiting and caches; nothing correctness-critical lives there |
| Collector | DaemonSet or gateway Deployment | — | Tail sampling here |
| Ingress | Gateway API implementation (Envoy Gateway) + WAF | — | TLS, request size limits, coarse rate limits, routes `/v1/*` |

The load balancer, the ingress, the WAF and any proxy in front of the platform must not record query strings in
their access logs — a token pasted into a URL by mistake would be stored there — just as the platform's own
processes never do (uvicorn's access log is off; the API writes one access line with the path only, 05 §2.1).

Network: default-deny NetworkPolicies; `aep-*` may reach only Postgres, Valkey, OPA (localhost), Keycloak,
LiteLLM, Cube, Temporal, the collector and the egress proxy. Tools reach external hosts only through the
egress proxy, whose allow-list is generated from active tool manifests. The proxy resolves each name itself,
so the address rule of 05 §9 is its to enforce as well — no private, loopback, link-local or metadata address
for a host that is not internal, none of the last two for any host — and the platform's own check, made on an
earlier answer to the same name, is the first of two. A proxy that cannot apply that rule is not an egress
control for this platform. The reverse matters as much: only
`aep-*` pods may reach the model gateway — it holds every tenant's provider credentials — and the first-party
services that accept transaction tokens, and that traffic runs over mutual TLS (a mesh, or certificates the
services check), because a transaction token is a bearer token (04 §3.4).

Cross-tenant access by people (04 §5.3): the database's audit extension is on, its log leaves the cluster to
storage the operators cannot edit, and the three cross-tenant database roles have no standing human login —
a person obtains one through the operator's own elevation procedure, for a stated time. The purge role's
credentials are in no deployment's environment: `AEP_DB_PURGE_URL` is given to the one-off job that runs an
authorised purge (§7) and to nothing else. The policy sidecar's decision log is masked of who the subject
was before it leaves the pod (04 §4.5).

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
| Integration and security | `pytest -m "integration or security"` with Postgres, OPA and Valkey service containers. The job sets `AEP_TEST_ADMIN_DB_URL` (02 §19), without which the database tests fail: they never skip, here or on a laptop | Yes |
| Evaluation (mock) | `aep eval run --all --mode mock --fail-on-gate` | Yes |
| Build | Image build, SBOM, scan, sign | Yes on critical findings |
| End-to-end | Compose stack, T01–T25, then `aep-isolation` | Yes on the main branch |
| Containment | `make aep-containment`, on the stack of the end-to-end stage with the durable profile up: a hostile model and hostile tool results against every pack | Yes |
| Evaluation (live) | Nightly on staging: every suite in `live` mode with the case-by-case comparison against the approved baseline (06 §6.3), then `make aep-eval-judges` | Alerts |
| Judges, per environment | After a pack release that adds or changes an evaluator, and after every `aep models pin`: `aep eval judge` in that environment, production included. A validation is a row in that environment's database and says nothing about another's gateway (06 §6.4) | The release is not finished until it has run; an evaluator left without a valid row raises an alert |
| Alert rules | Every rule in `deploy/alerts/` carries a `receiver` label that `deploy/alerts/routes.yaml` knows (06 §8.5) | Yes |

### 6.3 Releasing

- **Console**: its own image, `aep-console`, built from `./console`, signed and promoted by the same pipeline.
  It has no database and no migration, and speaks to the platform only through `/v1`, so it can be released
  before or after a platform release that does not change the interface it calls.
- **Platform**: trunk-based; each merge builds a signed image; Argo CD promotes by pull request to the
  environment repository; database migrations run as a pre-sync job and are backward-compatible with the
  previous image (expand, then contract in a later release).
- **Domain packs**: built by their own pipeline into a signed bundle, submitted to the registry API, and moved
  through the lifecycle (08 §9). A release of a manifest-only pack never requires a platform release. A
  release of a `trusted_in_process` pack whose Python changed does: its code is in the image, and the new
  image is rolled out with surge before the release is activated (08 §10.1).
- **Policies**: bundle built and signed in CI; a change to the platform's rules carries the output of
  `aep policies replay` over recent decisions and the security owner's approval of it (04 §4.8); OPA sidecars
  pull it and verify the signature — a deployment test proves an unsigned bundle is refused; the new revision
  is recorded on activation.
- **After every roll-out**: `aep isolation audit` and `aep isolation check` (04 §5.4). A failure stops the
  promotion.
- **Model profiles**: gateway configuration change, then `aep models pin` — which records the provider's
  model identifier and its published retirement date and bumps the profile's version (02 §15). Nothing
  polls a provider for that date: the platform team reads each provider's retirement page on the first
  working day of the month and whenever a notice arrives, and records what it finds with the same
  command. Then the
  evaluation gate with its comparison against the baseline, then `aep eval judge` for every judge on that
  profile — in staging first, and again in production when the change arrives there, since each
  environment keeps its own validations. Between the pin and that run the judges on the profile are not
  validated, and say so. When the change reaches production the tenant's administrator, at the request of
  the owner of each use case it touches, doubles `quality.review_target_per_week` for a week — the new
  rate applies from the next hourly run: the gate says the change did not break what was known; the
  sample says what it did to real questions (06 §8.4).
- **Prompts** are part of a pack and change only through a pack release — an evaluation for every change,
  which is the first remedy of the best-documented quality incident in the field (deep dive 08 §2.5).

Rollback: platform → previous image (migrations are backward-compatible). Pack → transition the previous
release back to `active`. Policy → previous bundle. Model → previous gateway mapping. Each is one action and
each is audited.

---

## 7. Runbooks

Kept as Markdown under `docs/runbooks/`. WP-7.4 writes the full text of eleven; the other five come with the
work package that delivers what they describe (WP-6.11, WP-7.7 twice, WP-7.8, WP-7.10). The first sixteen:

| Runbook | Trigger | First actions |
|---|---|---|
| Policy decision point down | `policy.unavailable` rate > 0; readiness failing | Requests are failing closed by design. Check the sidecar, the bundle download and its signature. Do **not** enable any bypass — none exists. |
| Stop a misbehaving capability | Unexpected side effects, cost spike, abuse report | `POST /v1/admin/kill-switch`. Confirm the registry revision moved. Cancel in-flight workflows. Review audit events for the capability. If the cause is a whole pack release, suspend the release (`to: suspended`) and, to return to the previous one, reinstate it (`deprecated` → `active`, 08 §9, §10.1; roll the image back first for an in-process pack). |
| Approval backlog | Pending approvals ageing, expiring unanswered, or notifications failing | Check that notifications are being delivered (`aep_notifications_total`, the tenant's `notifications` settings, `AEP_NOTIFY_ALLOWED_HOSTS`) and that the approver roles have enough members; run `aep approvals check --tenant <id>` — a route naming a role that cannot decide looks exactly like approvers who never answer; add an `escalation` to the capability; extend expiry per tenant setting. Expired approvals fail cleanly and can be re-requested. Never approve on someone's behalf. |
| A write with an unknown outcome | `aep_tool_unknown_outcomes_open` above zero; a user reports "it may have happened" | Do **not** repeat the action and tell the requester not to. `GET /v1/admin/unknown-outcomes` gives the capability, the redacted arguments and the idempotency key. Look the action up in the system of record with its owner. Record what was found with `POST /v1/admin/tool-executions/{id}/resolution`. If it happened, complete or undo the workflow's remaining steps by hand, following the workflow manifest; if it did not, the requester may ask again. Then ask why the capability has neither an idempotency key nor a `reconcile` lookup. |
| Model provider outage | `model.unavailable` rate rising | Same-policy fallbacks inside the profile engage automatically. Rules-only classification keeps simple reads working. Never remap a profile to a provider with a looser data policy under pressure. |
| Tenant budget exhausted | `budget.exhausted` for one tenant | Confirm with `usage_daily`; raise the virtual-key budget only on the tenant owner's request; look for a loop first. |
| Suspected cross-tenant exposure | Report or anomaly; `aep_isolation_check_ok` at zero; `aep_cache_tenant_mismatch_total` rising | Page security. Run `aep isolation audit` and `aep isolation check` — they name the table, role or layer. Suspend the capability, or the tenant, that the exposure went through. Pull audit events and policy decisions for the request ids. A failed `audit.*` check after a deployment: roll the deployment back first, investigate after. |
| Lock an account | A leaver, a compromised account, abuse by one subject | `POST /v1/admin/subjects/{subject_id}/lock` with a reason, and `cancel_running` when work must stop now and not at its next step. Confirm with `GET /v1/admin/subjects?locked=true`. It does not disable the person at the identity provider — do that too. `aep approvals check --tenant <id>` afterwards: approvals routed to a role may have lost a decider. What the locked person approved and has not yet run no longer counts (02 §13.3); what they approved in the days before and *did* run is in the audit trail (`approval.decided` by that subject) — read it when the lock was for a compromised account. Unlocking needs a different administrator, or an operator. A lock is never refused; if its answer says `leaves_no_administrator`, the tenant now has nobody who can administer it — the operator is ticketed, and either unlocks someone or has the identity team add an administrator. `aep subjects lock` and `unlock` are for when the API cannot be used. |
| Offboard a tenant | A contract ends; a tenant asks for deletion | `POST /v1/admin/tenants/{tenant_id}/status` to `suspended`, then `offboarding`. `aep tenants export`; hand the export over and have its receipt confirmed. After `purge_after`, one operator asks for the purge (`POST /v1/admin/tenants/{tenant_id}/purge`) and a second confirms it. Then run `aep tenants purge` as a one-off job that is given `AEP_DB_PURGE_URL` — within seven days of the confirmation, or ask again. If the job is interrupted, run it again: it resumes. Give the tenant the purge report, including its list of what was not deleted and when that will expire. Remove the organization at the identity provider. Never reuse the id. |
| Operator access to a tenant's data | A support case or an incident that cannot be handled from the tenant's side | First ask whether the tenant's own administrator or auditor can produce what is needed — usually they can. If not: `aep support open --tenant <id> --actor <name> --ticket <ref> --reason "…" --hours <n>`, then obtain the database role through the elevation procedure, for that time. Read, never change. Close the ticket with what was looked at. The tenant's auditor can see that it happened. |
| Audit chain verification failed | Alert from `aep audit verify` | Page security. Preserve the database. Compare with the exported copy in write-once storage. |
| Rotate a signing or provider key | Schedule or suspected leak | Publish new key → switch key id → retire old key after one token lifetime. For provider keys: update the secret, reload LiteLLM, verify, revoke the old key at the provider. |
| A knowledge source has gone dark | `aep_knowledge_sync_age_seconds` past the source's limit; users report "nothing found" for a whole topic | By design: permissions older than the limit are not trusted. Check the pipeline that pushes the source and its service identity; a `409` on `sync` means the sweep was refused because it would delete more than 30 % — find out why before using `allow_mass_delete`. Do **not** raise `maxAgeHours` to bring it back without the data owner. |
| A model is being retired, or another was served | `aep_model_profile_retires_in_days` below 60; any increase of `aep_model_served_mismatch_total`; `aep_model_gateway_config_mismatch` at 1 for any profile | Retirement: choose the candidate with the provider's notice in hand; change the gateway mapping in staging; `aep models pin`; run the gates with the baseline comparison and `aep eval judge`; promote, and run `aep eval judge` again in production; double the review sample for a week. Sixty days is the whole of one provider's notice and more than some others give — start at the first ticket. Mismatch: read which model answered (`model_calls.provider_model`); a fallback inside the profile is expected during an outage and is listed in the profile; anything else means the provider moved an alias — pin the dated identifier, and treat the period as un-evaluated |
| The quality objective is at risk or missed | `aep_quality_objective_state` at 1 or 2; the review queue unread (`aep_quality_review_oldest_open_seconds`) | For the use case's owner, not the on-call engineer. First check the figure is real: `GET /v1/admin/quality/summary` — are the four weeks closed and complete, were there eligible reviewers (for answers that used a tool: does anyone hold the pack's review permission?), did the list of failure modes change? Then read the failures by mode and the cases behind the leading one. At state 2, only fixes for the leading modes are released for that capability until it recovers, and the release comment says so. An unread queue is fixed by a person: name a second reviewer, or lower `quality.review_target_per_week` to what can be read — a smaller sample that is read beats a larger one that is not |
| Suspected poisoned content | A spike of findings from one source or tool; a user reports an answer that tells them to do something odd; a guard self-check failing | First contain, then look. `aep knowledge quarantine` the document — it stops being served at once — or kill-switch the tool. `aep guards report --tenant <id> --since 7d` shows which source and since when; `GET /v1/admin/guard-findings?source=…` lists the findings. Pull the audit events of requests that read the source in that window: for each, the result's warnings, any proposal offered and any approval raised show whether anything went further than an answer. Find how the text got into the source and close that; then release what was wrongly kept out. If the self-check is what failed, treat it as an outage of a control: a rule the design depends on is not running |

**When the console is down.** Nothing else stops: the console is not in the request path of the API, of any other
channel, of any job or of any command. People who must decide meanwhile use the interface directly with their
own token (an approver's `POST /v1/approvals/{id}/decision`, an administrator's calls under `/v1/admin`), and the
break-glass commands of 04 §5.3 remain. What is lost is the screen, and the sessions held in the console's own Valkey if that
is what failed: everyone signs in again. No runbook is needed beyond restarting the service and checking
`/healthz`, the sign-in log (`aep_console_logins_total`) and the identity provider's reachability.

---

## 8. Capacity, backup and recovery

Sizing starting points for a tenant population in the low hundreds and about 20 requests per second at peak:
three `aep-api` pods (1 vCPU, 1 GiB each), two workers, PostgreSQL 4 vCPU / 16 GiB with 200 connections behind
a pooler, Valkey 1 GiB. The dominant latency is model calls, not platform compute; load-test with the mock
model to find platform limits and with real profiles to find provider limits.

| Data | Backup | Recovery objective |
|---|---|---|
| Platform PostgreSQL | Continuous archiving, point-in-time recovery, daily snapshot, cross-zone replica | RPO ≤ 5 minutes, RTO ≤ 1 hour |
| Audit events | Additionally exported hourly, with each tenant's anchor (the last exported `seq` and `event_hash`), to object storage with object lock (write once) | No loss tolerated |
| Temporal persistence | As PostgreSQL | In-flight workflows resume after restore |
| Keycloak database | As PostgreSQL | Sign-in unavailable during restore; issued tokens stay valid until expiry |
| Knowledge index | Rebuildable from sources; backed up with PostgreSQL | Re-ingestion is the fallback |
| Valkey (the platform's, and the console's own) | None | Rebuilt empty |

Backups hold every tenant's data, a purged tenant's included, until they age out: the backup retention
period is therefore part of what a tenant is told at offboarding (04 §5.2) and belongs in the contract. A
restore brings purged tenants' rows back; the rehearsal below ends by re-running the purge for every tenant
whose row says `purged`.

Disaster-recovery rehearsal twice a year: restore PostgreSQL to a new instance, run `aep audit verify` for every
tenant, replay one pending approval workflow to completion.
