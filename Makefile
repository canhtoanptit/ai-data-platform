# Convenience wrapper so you never have to remember the flags.
# `uv run --env-file .env` loads your Snowflake creds into the environment,
# and we point dbt at the project + profiles dirs explicitly.

# --env-file only when .env exists (the API_ENV pattern below): `uv run --env-file` errors on a missing file,
# and the local Postgres targets need nothing from it.
DBT   := uv run $(if $(wildcard .env),--env-file .env,) dbt
FLAGS := --project-dir anz_banking --profiles-dir .dbt

# The API and eval targets want GROQ_API_KEY from .env when it is there, and
# must still work when it is not — `make eval`'s reference-check mode is the
# whole point. `uv run --env-file` errors on a missing file, so the flag is only
# passed if .env exists. Path is ../.env because these targets `cd api` first.
API_ENV := $(if $(wildcard .env),--env-file ../.env,)

.PHONY: help deps debug seed run test build snapshot docs clean fresh \
        local-up local-build local-run local-test local-docs local-down \
        api-dev api-test eval web-dev web-test stack-up stack-down \
        pipeline-up pipeline-down aep-dev aep-lint aep-test aep-test-int \
        aep-dev-keys aep-policies aep-up aep-down aep-reset-identity aep-legacy-stop aep-token aep-ask aep-e2e

help:            ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

deps:            ## Install dbt packages (dbt_utils)
	$(DBT) deps $(FLAGS)

debug:           ## Test the Snowflake connection + config
	$(DBT) debug $(FLAGS)

seed:            ## Load the CSVs in seeds/ into Snowflake
	$(DBT) seed $(FLAGS)

run:             ## Build all models (staging -> intermediate -> marts)
	$(DBT) run $(FLAGS)

test:            ## Run all data tests
	$(DBT) test $(FLAGS)

snapshot:        ## Run snapshots (SCD2 history)
	$(DBT) snapshot $(FLAGS)

build:           ## seed + run + snapshot + test, in dependency order
	$(DBT) build $(FLAGS)

docs:            ## Generate + serve the docs site (http://localhost:8080)
	$(DBT) docs generate $(FLAGS) && $(DBT) docs serve $(FLAGS)

clean:           ## Remove target/ and dbt_packages/
	$(DBT) clean $(FLAGS)

fresh: deps build ## First-time setup: install packages then build everything

# --- Local Postgres warehouse (docker compose) -------------------------------
# Same project, same models, different target. Snowflake can't run locally, so
# `--target local` builds everything into the postgres container instead.
# Usage: make local-up && make local-build

LOCAL := --target local

local-up:        ## Start the local Postgres warehouse and wait until healthy
	docker compose up -d --wait postgres

local-build:     ## seed + run + snapshot + test against local Postgres
	$(DBT) build $(FLAGS) $(LOCAL)

local-run:       ## Build all models against local Postgres
	$(DBT) run $(FLAGS) $(LOCAL)

local-test:      ## Run all data tests against local Postgres
	$(DBT) test $(FLAGS) $(LOCAL)

local-docs:      ## Generate catalog.json (warehouse column types) for the catalog page
	# --no-compile matters. Without it, `docs generate` runs a compile pass and
	# overwrites run_results.json with *compile* results — every node "success",
	# execution times of a few ms, and the 39 test pass/fail statuses gone. That
	# would silently gut the /runs observability page. --no-compile leaves the
	# build's run_results.json (and its compiled SQL in manifest.json) alone and
	# only writes catalog.json, so `local-build` then `local-docs` gives the API
	# all three artifacts with the numbers you actually ran.
	$(DBT) docs generate $(FLAGS) $(LOCAL) --no-compile

local-down:      ## Stop the local Postgres warehouse (keeps the data volume)
	docker compose down

# --- FastAPI read layer (api/) -----------------------------------------------
# api/ is its own uv project with its own lockfile — it shares nothing with the
# dbt tooling above except the Postgres it reads from. Hence `cd api` rather
# than the $(DBT) wrapper.

api-dev:         ## Run the API locally with autoreload (http://localhost:8000/docs)
	cd api && uv run uvicorn app.main:app --reload

api-test:        ## Run the API integration tests (needs the local warehouse built)
	cd api && uv run pytest

eval:            ## Score the NL->SQL feature against api/evals/golden.yaml
	# Two modes, and it says which. With GROQ_API_KEY set it runs the full
	# pipeline and reports valid-SQL rate, execution rate and accuracy. Without
	# one it runs in reference-check mode: every reference_sql in the golden file
	# is still validated and executed, so a broken golden file fails here rather
	# than silently scoring every future run. Add --threshold 75 for CI.
	cd api && uv run $(API_ENV) python -m evals.run $(ARGS)

# --- React dashboard (web/) --------------------------------------------------
# Its own pnpm project, so `cd web` for the same reason api/ gets its own
# targets. pnpm rather than npm for two supply-chain settings in
# web/pnpm-workspace.yaml: a 7-day quarantine on newly published versions, and
# dependency install scripts blocked unless allowlisted.
# In dev, Vite proxies /api to localhost:8000 — so run `make api-dev` or
# `make stack-up` alongside it.

web-dev:         ## Run the dashboard with hot reload (http://localhost:5173)
	cd web && pnpm install && pnpm dev

web-test:        ## Run the dashboard unit + component tests (vitest)
	cd web && pnpm test

stack-up:        ## Start the whole stack (Postgres + API + dashboard), wait until healthy
	docker compose up -d --wait

stack-down:      ## Stop the whole stack (keeps the data volume)
	docker compose down

# --- Airflow (docker compose profile `pipeline`) ------------------------------
# Its own profile, so `make stack-up` stays a 30-second start: the Airflow image
# is by far the largest service here and the other four are useful without it.
# Turning it on is what makes the dashboard's Ingest page work — the API answers
# 503 with this exact make target until then.
# First run builds the image (a few minutes: Airflow, plus dbt in its own venv).

pipeline-up:     ## Start Airflow for the Ingest page (http://localhost:8081, admin/admin)
	# --wait blocks on the healthcheck, which reads /health's body rather than
	# its status code — so this returns when the SCHEDULER is up, not merely
	# when the webserver is answering. See docker-compose.yml.
	docker compose --profile pipeline up -d --wait

pipeline-down:   ## Stop Airflow (keeps its run history and the uploads volume)
	# Names the service, unlike `stack-down`. A bare `docker compose --profile
	# pipeline down` would take Postgres, the API and the dashboard with it,
	# which is the opposite of what turning one optional service off should mean.
	# `rm -sf` = stop it, remove the container, don't ask; the named volumes
	# (airflow_state, uploads) survive, so run history and staged files come
	# back with `make pipeline-up`.
	docker compose --profile pipeline rm -sf airflow

# --- Agentic enterprise platform (aep/) ---------------------------------------
# aep/ is its own uv project with its own lockfile, like api/, so `cd aep`.
# The platform reads its settings from AEP_* variables; the defaults match the
# local compose stack — all but AEP_ENV, which has none (02 §19): every target
# that runs a platform process on the host names it, `dev` or `test`.

aep-dev:         ## Run the platform API on the host with autoreload (http://localhost:8100/v1/health/live)
	cd aep && AEP_ENV=dev uv run uvicorn aep.api.main:app --reload --port 8100 --no-access-log

# `PYTHONPATH=../domain_packs`: the pack contract names `sample_pack`, which lint-imports finds only on the path.
aep-lint:        ## ruff, mypy --strict and the import contracts on aep/ (and ruff on the sample pack)
	cd aep && uv run ruff check . ../domain_packs/sample_pack && uv run ruff format --check . ../domain_packs/sample_pack \
	  && uv run mypy --strict src && PYTHONPATH=../domain_packs uv run lint-imports

# The packs' tests are named by path, so pytest would look for its settings above domain_packs/ and find none:
# `-c pyproject.toml --rootdir=.` gives them this project's (pythonpath, asyncio mode, markers).
aep-test:        ## Run the aep unit tests with coverage, and the sample pack's own tests (no services needed)
	cd aep && AEP_ENV=test uv run pytest -m unit --cov=aep --cov-fail-under=85
	cd aep && AEP_ENV=test uv run pytest -c pyproject.toml --rootdir=. -m unit ../domain_packs/sample_pack/tests

# The database tests clean up through the Postgres superuser (02 §19). Without this variable they would all
# fail, so the target supplies the superuser of the platform's own Postgres (deploy/compose/aep.yml, port 5440)
# unless one is set. The variables are the platform's own: the root .env also holds the demonstration
# application's POSTGRES_*.
AEP_TEST_ADMIN_DB_URL ?= postgresql://$(call env_or,AEP_PG_SUPERUSER,aep_admin):$(call env_or,AEP_PG_PASSWORD,aep_admin)@localhost:$(call env_or,AEP_PG_PORT,5440)/aep_test

aep-test-int:    ## Run the aep integration and security tests (needs the platform's stack: make aep-up)
	cd aep && AEP_ENV=test AEP_TEST_ADMIN_DB_URL='$(AEP_TEST_ADMIN_DB_URL)' uv run pytest -m "integration or security"

# The scenarios of usecases/01 §2 that need the running stack (T01, T04, T06 so far), and the other end-to-end
# tests, with real Keycloak tokens. Needs `make aep-up`; a test whose service is unreachable skips and says so.
aep-e2e:         ## Run the end-to-end scenarios against the running platform stack (make aep-up first)
	cd aep && AEP_ENV=test uv run pytest tests/e2e

# --- The platform's local stack (its own compose project, `aep`) -------------
# deploy/compose/aep.yml is a complete compose file with its own Postgres (port 5440), started alone: it is
# not merged over the root docker-compose.yml, which belongs to the demonstration application, so the two
# stacks run side by side and neither needs the other (07 §2.2, ADR-027). `--project-directory .` makes every
# relative path in the file resolve from the repository root and reads its .env. No credentials needed: the
# models are mocked and every secret has a development default, which .env may override.

COMPOSE_AEP := docker compose --project-directory . -f deploy/compose/aep.yml

# A variable from the environment, else from .env, else a default — the precedence compose itself uses.
# Read with sed rather than sourced, so nothing in .env is ever executed.
env_or = $(or $($(1)),$(shell sed -n 's/^$(1)=\([^[:space:]\#]*\).*/\1/p' .env 2>/dev/null | tail -n 1),$(2))

KEYCLOAK_URL = http://localhost:$(call env_or,KEYCLOAK_PORT,8180)
AEP_API_URL  = http://localhost:$(call env_or,AEP_PORT,8100)
# A confidential client's secret: <CLIENT_ID>_CLIENT_SECRET (upper case, `-` as `_`) from the environment or
# .env, else the development value the realm gives it (deploy/keycloak/bootstrap.py).
CLIENT_SECRET_VAR = $(shell printf '%s' '$(CLIENT)' | tr 'a-z-' 'A-Z_')_CLIENT_SECRET
DEV_SECRET_kb-sync-acme := kb-sync-acme-dev-secret
BOOTSTRAP    = KEYCLOAK_URL=$(KEYCLOAK_URL) \
               KB_SYNC_ACME_CLIENT_SECRET=$(call env_or,KB_SYNC_ACME_CLIENT_SECRET,$(DEV_SECRET_kb-sync-acme)) \
               uv run --project aep python deploy/keycloak/bootstrap.py

# USER is also your login name in the environment, so only a value given on the command line
# (`make aep-token USER=bob`) is taken; otherwise alice.
TOKEN_USER = $(if $(filter command line,$(origin USER)),$(USER),alice)

aep-dev-keys:    ## Generate the local transaction-token signing key (.dev/txn_signing_key.pem) if absent
	@AEP_ENV=dev AEP_TXN_SIGNING_KEY_FILE=$(CURDIR)/.dev/txn_signing_key.pem uv run --project aep python -m aep.devtools.dev_keys

aep-policies:    ## Build the policy bundle in aep/policies/build (platform rules + pack policies), checked and tested
	# `aep policies build` (WP-3.1): validates each pack's policy file and tests (SF9), writes meta.rego, runs
	# `opa check --strict` and `opa test` where it assembles the bundle — the test files are never copied into
	# build/ (04 §4.5) — and only then replaces build/'s contents file by file — never build/ itself: OPA has
	# that directory bind-mounted and watches it. A failure leaves the previous bundle in place.
	# Uses `opa` from PATH, or the pinned OPA image through Docker.
	cd aep && uv run aep policies build --packs-dir ../domain_packs --out policies/build

aep-up: aep-policies aep-dev-keys ## Start the platform's whole local stack with mock models, wait until healthy, apply the realm bootstrap
	# Builds the images first: three services run the ./aep image, and a stale one hides the change you are
	# testing. If a port is already in use, a platform container of the old shared project is still running:
	# `make aep-legacy-stop`.
	$(COMPOSE_AEP) build
	$(COMPOSE_AEP) up -d --wait
	$(BOOTSTRAP)

aep-down:        ## Stop and remove the platform's containers (every profile); keeps its volumes. The demonstration application is not touched
	# Names every profile the file may come to hold: a service of a profile that was not named is not an
	# orphan, and would keep running and keep the network. A profile the file does not define yet is no error.
	$(COMPOSE_AEP) --profile durable --profile llmops --profile guards down --remove-orphans

aep-reset-identity: ## Drop and recreate the keycloak database, restart Keycloak on the realm file, re-apply the bootstrap
	# Keycloak imports aep-realm.json only into an empty database; this is how an edit to it takes effect.
	$(COMPOSE_AEP) rm --stop --force keycloak
	$(COMPOSE_AEP) up -d --wait postgres
	$(COMPOSE_AEP) exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d postgres -c "drop database if exists keycloak with (force)"'
	# db-init runs again as Keycloak's dependency and recreates the empty database.
	$(COMPOSE_AEP) up -d --wait keycloak
	$(BOOTSTRAP)

# Temporary: delete it in the release after the one that contains WP-4.6. `project` is the directory name
# unless COMPOSE_PROJECT_NAME was set when the old stack was started. No volume is touched.
aep-legacy-stop: ## One-off after WP-4.6: remove the platform containers of the old shared project; keeps its Postgres, its data and the demonstration application
	@project=$$(basename "$(CURDIR)" | tr 'A-Z' 'a-z'); \
	found=0; \
	for id in $$(docker ps -aq --filter "label=com.docker.compose.project=$$project"); do \
	  found=1; \
	  svc=$$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' $$id); \
	  case " db-init keycloak opa valkey console-valkey mock-llm litellm otel-lgtm aep-migrate aep-api aep-worker aep-console temporal cube " in \
	    *" $$svc "*) echo "removing $$svc"; docker rm -f $$id >/dev/null ;; \
	    *) echo "leaving $$svc" ;; \
	  esac; \
	done; \
	test $$found = 1 || echo "no container of project '$$project' found (set COMPOSE_PROJECT_NAME if the old stack was started under another name)"

# A person signs in through the browser flow, scripted (aep.devtools.dev_token): no client of the realm accepts
# the password grant, whose tokens carry no auth_time. ORG may name several aliases. No comment inside the
# recipe: make would echo it onto the token's stdout.
aep-token:       ## Print an access token: USER=alice [ORG=<alias>] or CLIENT=<client id>; CLAIMS=1 prints the payload
	@$(if $(CLIENT),$(CLIENT_SECRET_VAR)='$(call env_or,$(CLIENT_SECRET_VAR),$(DEV_SECRET_$(CLIENT)))') \
	  AEP_ENV=dev uv run --project aep python -m aep.devtools.dev_token --issuer $(KEYCLOAK_URL)/realms/aep \
	  $(if $(CLIENT),--client '$(CLIENT)',--user '$(TOKEN_USER)' $(foreach org,$(ORG),--org '$(org)')) \
	  $(if $(CLAIMS),--claims)

# Q reaches the recipe as an environment variable (make exports what is given on its command line), so a
# question with quotes or a dollar sign in it is never parsed by the shell. The token is the one aep-token
# prints, for the same USER.
aep-ask:         ## Ask: Q="your question" [USER=alice] - posts it to POST /v1/requests and pretty-prints the result
	@test -n "$$Q" || { echo 'usage: make aep-ask Q="your question" [USER=alice]' >&2; exit 2; }
	@token=$$($(MAKE) -s aep-token) || exit 1; \
	  body=$$(uv run --project aep python -c 'import json, os; print(json.dumps({"input": {"text": os.environ["Q"]}}))') \
	    || exit 1; \
	  curl -sS -X POST '$(AEP_API_URL)/v1/requests' -H "Authorization: Bearer $$token" \
	    -H 'Content-Type: application/json' -d "$$body" | uv run --project aep python -m json.tool
