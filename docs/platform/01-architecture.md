# 01 — Platform Architecture

**Audience:** solution architects, platform engineers, security engineers, and the coding agents that will
implement the work packages in [`docs/implementation`](../implementation/00-plan.md).

**Input brief:** [`AGENTIC_ENTERPRISE_PLATFORM_IMPLEMENTATION_SPEC.md`](../../AGENTIC_ENTERPRISE_PLATFORM_IMPLEMENTATION_SPEC.md)
("the specification"). This document is the design that satisfies it for *this* repository. Where this design
makes a choice the specification left open, the choice is recorded as an ADR in [`docs/decisions`](../decisions/README.md).

---

## 1. What is being built

Today the repository is an **AI data platform**: files land in a warehouse, dbt builds tested marts, a FastAPI
service reads them, a React dashboard shows them, an Airflow DAG ingests uploads, and one endpoint
(`/api/chat`) turns an English question into SQL.

The target is two layers:

1. **The Agentic Enterprise Platform (AEP)** — a domain-agnostic runtime and control plane. It owns identity
   context, capability registry, intent understanding, routing, planning, orchestration, tool execution,
   knowledge retrieval, memory, policy, approvals, model access, observability and evaluation. It contains no
   business logic.
2. **Use cases as domain packs** — bundles that register capabilities, agents, tools, workflows, knowledge and
   policies with the platform. The first real one, the **collections pack**, turns the existing data platform
   into a governed assistant. A **sample pack** exercises every platform path with mock tools.

The test of the split (specification, final design test): adding an HR, manufacturing or B2B2C use case must
not require editing the platform's planner, router or orchestrator. It is enforced mechanically — an
import-linter contract in CI forbids `aep` from importing any domain pack, and forbids packs from importing
anything but `aep.sdk`. It is also a matter of running and delivering: the platform has its own local runtime, a use case is built outside the platform's tree and reaches a running platform
as a release ([ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md), §3.3).

### 1.1 What changes for each existing component

| Existing component | Today | In the target architecture |
|---|---|---|
| `postgres` (warehouse) | One database, one superuser | **Unchanged, and no longer shared.** The demonstration application keeps its Postgres and the warehouse; the platform has a Postgres of its own with `aep`, `aep_test`, `keycloak` and `litellm` (07 §2.2). The platform never queries the warehouse directly. |
| `anz_banking/` (dbt) | Builds the marts | Unchanged. It is a *data product* owned by the collections domain. |
| `cube/` | Example models against Snowflake | Becomes the **governed data-access path for agents**: runs locally against the warehouse's Postgres, verifies platform-issued tokens, enforces row- and column-level policy from the user's identity. It is the collections use case's system: the use case's compose fragment runs it, not the platform's. |
| `api/` (FastAPI) | Unauthenticated read layer + `/api/chat` | Becomes the **collections data API**, a domain service that platform tools call, by the name `collections-api` on the network `aep-usecases`. Gains token verification. `/api/chat` is retired in favour of the platform (strangler pattern). |
| `web/` (React) | Anonymous dashboard | Becomes the collections use case's **portal** (its own application, joined to the platform's network): sign-in through Keycloak for its own pages — the Ingest page and its existing data pages. Asking, approving and reviewing are the console's, not the portal's. |
| *(new)* `console/` | — | The **console**: the platform's own web application for every person's work around the assistant — asking, confirming, approving, reviewing, owning a use case, administering a tenant, auditing, operating. A channel over the public interface. |
| `airflow/` | Runs `file_ingest` on upload | Unchanged role — data-pipeline orchestration. The platform triggers it through a registered tool inside a governed, approved workflow. |
| `platform_ops.llm_calls` + token budget | One table, one global budget | Superseded by `runtime.model_calls`, per-tenant budgets in the model gateway, and traces. |
| `slowapi` per-IP limit | Per-IP, in memory | Per-user and per-tenant limits keyed on the verified token, in Valkey. |
| `api/evals/` | NL→SQL result-set comparison | Generalised into the platform evaluation framework; the golden set becomes a pack evaluation suite. |
| `api/app/sql_guard.py` | Guards model-written SQL | No longer on the main path — agents emit a *semantic-layer query*, not SQL. Kept for the legacy endpoint until it is removed. |

Two boundaries worth stating plainly, because both orchestrators and both "APIs" look similar from a distance:

- **Airflow orchestrates data pipelines. Temporal orchestrates agentic and business workflows.** A business
  workflow may *trigger* a pipeline as one of its steps; neither engine does the other's job.
- **`api/` is a domain service. `aep/` is the platform.** They are separate deployables with separate
  dependencies, and the platform reaches `api/` only through a registered tool.

---

## 2. Principles

The specification's twelve principles apply unchanged. This design adds the mechanisms that make each one
checkable rather than aspirational.

| Principle | How this design enforces it |
|---|---|
| Platform core + domain extensions | Import contracts in CI. Packs are data (manifests) plus tools written against a four-symbol SDK. |
| Capability-first | The router's only output is a capability id. No code path mentions an agent name or a department. |
| Policy before action | A single choke point, the **capability invoker**, sits in front of every execution path; the tool gateway re-authorises immediately before the call. |
| Planner advisory, orchestrator authoritative | The planner returns a typed `Plan`. A pure, deterministic state machine decides what runs. A plan that fails validation never reaches it. |
| Simplest valid execution path | A deterministic decision table picks the mode. The planner is one row in that table, not the default. |
| Model/provider agnostic | Code names a *model profile*. Only the gateway knows which provider serves it. No LLM SDK is imported outside `aep.models`. |
| API-first, event-ready | Versioned HTTP API plus a transactional outbox. A bus can be attached later without changing producers. |
| Durable where necessary | Two engines behind one port: inline for short read-only work, Temporal for anything that writes, waits or must survive a restart. |
| Least privilege | Distinct identities for user, platform, agent, tool. Three database roles. Per-tool egress allow-lists. Short-lived, audience-bound tokens. |
| Observable by design | Correlation ids are created at ingress and are required arguments, not optional context. Audit is separate from tracing and is complete, not sampled. |
| Tenant-aware by default | Tenant is in the token, the request context, every row, every cache key, every vector query and every span. Row-level security fails closed. |
| Human accountability | Approvals are records bound to a payload hash, enforced in the tool gateway — never by prompt wording. |

Additional principles this design adopts from current practice:

- **Agents read and propose; workflows write.** An agent's tool allow-list may contain only read-only
  capabilities. A state change is always a workflow step with its own policy check and, where required,
  approval. This removes the hardest class of agent failure — a model talked into a harmful write — by
  construction.
- **All untrusted content is tainted.** Retrieved documents, third-party tool output and web content mark the
  run as tainted, and policy tightens for a tainted run. Details in 04-security-governance §7.
- **Authorization lives at the data layer too.** When an agent queries business data, the semantic layer
  enforces row- and column-level rules on the *user's* identity. A prompt cannot widen what a user may see.
- **Everything through a gateway.** Models through LiteLLM, tools through the tool gateway, policy through the
  decision point. No component talks to a provider, a system of record or a database it does not own.

---

## 3. Logical architecture

```mermaid
flowchart TB
    subgraph EXP[Experience]
      CONSOLE[Console - React + backend for the front end]
      PORTAL[Collections portal - React]
      APICLIENT[API clients]
      MCPCLIENT[MCP clients]
    end

    subgraph EDGE[Edge]
      GW[Ingress / API gateway<br/>TLS, rate limit]
    end

    subgraph AEP[AEP - modular monolith: aep-api + aep-worker]
      direction TB
      CTX[Auth + request context]
      GUARD[Input / output guards]
      INTENT[Intent + entities]
      ROUTER[Capability router<br/>execution-mode selector]
      PLAN[Planner]
      VALID[Plan validator]
      CORE[Orchestration core<br/>pure state machine]
      INLINE[Inline engine]
      TENG[Temporal engine]
      INVOKER[Capability invoker<br/>the policy choke point]
      AGENT[Agent runtime<br/>LangGraph]
      TOOLGW[Tool gateway]
      KNOW[Knowledge service]
      MEM[Memory]
      MODELS[Model gateway client]
      RESP[Response generator]
      REG[Registry + pack installer]
      APPR[Approvals]
      AUDIT[Audit + telemetry]
    end

    subgraph TRUST[Trust and control services]
      KC[Keycloak<br/>identity]
      OPA[Open Policy Agent<br/>decisions]
      TEMPORAL[Temporal<br/>durable execution]
    end

    subgraph AI[AI plane]
      LITELLM[LiteLLM proxy<br/>model gateway]
      PROVIDERS[Model providers<br/>cloud or self-hosted]
    end

    subgraph DATA[Enterprise systems and data]
      CUBE[Cube<br/>semantic layer]
      CAPI[Collections data API]
      AIRFLOW[Airflow]
      WH[(Warehouse)]
      EXT[External APIs / MCP servers]
    end

    subgraph STATE[Platform state]
      PG[(PostgreSQL + pgvector)]
      VK[(Valkey)]
    end

    subgraph OBS[Observability]
      OTEL[OpenTelemetry collector]
      LGTM[Grafana / Tempo / Loki / Prometheus]
      LF[Langfuse - optional]
    end

    EXP --> GW --> CTX --> GUARD --> INTENT --> ROUTER
    ROUTER --> INVOKER
    ROUTER --> PLAN --> VALID --> CORE
    CORE --> INLINE --> INVOKER
    CORE --> TENG --> INVOKER
    INVOKER --> TOOLGW
    INVOKER --> KNOW
    INVOKER --> AGENT --> INVOKER
    INVOKER --> RESP --> GUARD
    TOOLGW --> CUBE --> WH
    TOOLGW --> CAPI --> WH
    TOOLGW --> AIRFLOW --> WH
    TOOLGW --> EXT
    INTENT --> MODELS
    PLAN --> MODELS
    AGENT --> MODELS
    KNOW --> MODELS
    RESP --> MODELS
    MODELS --> LITELLM --> PROVIDERS
    CTX -.verify.-> KC
    INVOKER -.decide.-> OPA
    TOOLGW -.decide.-> OPA
    TENG <--> TEMPORAL
    ROUTER <--> REG
    CORE <--> APPR
    AEP --> PG
    AEP --> VK
    AUDIT --> OTEL --> LGTM
    OTEL --> LF
    LITELLM --> OTEL
```

### 3.1 Control plane and execution plane

| | Control plane | Execution plane |
|---|---|---|
| Manages | Tenants, role bindings, pack releases, registry lifecycle, model profiles, policy bundles, evaluation results | Requests, conversations, routing, plans, workflows, tool calls, retrieval, responses |
| Modules | `aep.registry`, `aep.api.admin`, `aep.evaluation` | Everything else |
| Database role | `aep_control` | `aep_app` |
| Changes take effect | By bumping `control.registry_revision`; caches reload within 5 seconds | Per request |

The control plane is administered on two levels (04 §4.7). The **operator** acts on what every tenant
shares — pack releases, the kill switch, tenants themselves, machine callers — and only from the operator
tenant. Each **tenant's administrators** act on that tenant's settings and on who may do what in it. An
operator decides what a tenant can reach; a tenant can always reduce it. Neither reads a tenant's content by
virtue of administering it (04 §5.3).

A request records the `registry_revision` and `policy_revision` it started under. A plan pins the exact
capability versions it was validated against. A version that is later **deprecated** still executes for plans
that pinned it; a version that is **retired** or **suspended** fails the task with `capability.revoked`. Policy is
the one thing never pinned — every task is authorised against the *current* policy, so a security fix applies to
in-flight work immediately. Both revisions are written to the audit record so the decision can be reconstructed.

### 3.2 Deployable units

A modular monolith in one codebase, `aep/`, built into one image, run as two processes (ADR-001):

| Process | Entry point | Runs |
|---|---|---|
| `aep-api` | `uvicorn aep.api.main:app --no-access-log` | The HTTP API; inline executions |
| `aep-worker` | `python -m aep.worker` | Temporal workflows and activities; background jobs (knowledge ingestion, outbox relay, retention, usage rollup) |

Internal module boundaries are enforced with import-linter layers, so a module can be split into a service
later without untangling it first.

The console is a third deployable, outside this codebase: `console/` has its own package, `aep_console`, its own
image (`aep-console`) and its own dependencies, and it does not import `aep`. It is a channel over the public
interface, like the portal, the chat adapters and the MCP server, and it is not in the request path of any
other channel: when it is down, the API, every other channel, every job and every command go on working
(07 §2).

### 3.3 The boundary, and the ways in

Two lines are drawn here, both by [ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md) and [ADR-028](../decisions/ADR-028-interface-description-clients-and-command-line.md).

**The platform and a use case are apart.** The platform is `aep/` (with `console/`, `deploy/`, `sdk/`, `clients/`) and its own compose project. A use case is `usecases/<name>/`: its pack, its compose fragment for the systems it needs, its tests, its
pipeline. It depends on the platform in exactly two ways: the SDK (`aep-sdk`, a wheel; a pack imports nothing else) and the public interface (a release submitted through the registry API; calls from its tests and its systems over the network).
The platform knows no use case: the only pack its development compose autoloads is `domain_packs/sample_pack`, its own conformance sample. A use case's systems are reached by the names its manifest lists, which the operator admits
(`AEP_INTERNAL_HOSTS`: may be called; `AEP_FIRST_PARTY_HOSTS`: may be sent the platform's transaction token); locally those names resolve on the network `aep-usecases` that the platform declares, which is a convenience of the local stack and not a control (07 §2.6).

**Four ways in, one interface, one identity.** Every way in calls the same public interface with a token of the person or the service, so the same permission, policy and audit rules apply to each, and none adds authority. A release delivers a pack's manifests; a pack's policy and Python code reach the deployment through its bundle build and its image (08 §2).

```mermaid
flowchart LR
    P[a person at work] --> C[console]
    D[a developer, an operator, a pipeline] --> K[aepctl]
    S[a script, a service, a test] --> L[aep-client / @aep/client]
    A[an agent or an IDE assistant] --> M[MCP server]
    C --> API[public interface /v1]
    K --> API
    L --> API
    M --> REG[capability registry] --> API
    DESC[(openapi.json)] -. generates .-> L
    DESC -. types .-> C
    DESC -. typed layer .-> K
    API --> ID[Keycloak: one identity]
    C --> ID
    K --> ID
```

| Way in | For | Signs in with | Built from |
|---|---|---|---|
| The console (ADR-026) | People's work: ask, approve, review, own, administer, audit, release | Authorization code, tokens held by its server | The committed description, through the TypeScript client |
| `aepctl` (ADR-028) | A developer's or operator's day at a terminal; a pipeline; a coding agent | The device authorization grant, for a person who holds `platform.cli.use`; or a service client's credentials. A person's command-line token cannot decide anything and is never a recent sign-in: the platform refuses every non-`GET` not marked `x-aep-cli` (02 §6) | The Python client |
| The clients (ADR-028) | Code | Any token source: static, client credentials, refreshing, cookie session | The committed description |
| The MCP server (ADR-017, WP-10.1) | Agents: the caller's authorised read-only capabilities | OAuth, as an MCP resource server | **The capability registry, not the description**: a server generated from the description would offer administration endpoints as tools |

`aep` (the operator's command) is not a way in: it runs inside the deployment with the deployment's credentials, for jobs and break-glass (04 §5.3).

---

## 4. Component catalogue

"Build" means code in `aep/`. "Adopt" means an open-source subsystem run as-is and configured.

| Component | Build / adopt | Responsibility | State | Detail |
|---|---|---|---|---|
| Ingress / API gateway | Adopt (nginx locally; Envoy Gateway in production) | TLS, coarse rate limits, routing `/v1/*` → `aep-api`, `/api/*` → collections API | none | 07 §2 |
| Identity provider | Adopt — **Keycloak** | Sign-in, tokens, organisations as tenants, roles granted through each organisation's own groups, service accounts | own DB | 04 §2 |
| Console | Build `console/` (package `aep_console` and a React application); not part of `aep` | The platform's own web application: sign-in, a session that keeps the tokens on its server, and one page per kind of work, each a view of `/v1` endpoints called with the signed-in person's own token. It adds no authority and holds no database or service credential | sessions in the console's own Valkey instance (`console:` keys), not the platform's | 04 §9.9, 07 §2; [deep dive 09](../deep-dives/09-one-console.md) |
| Auth + request context | Build `aep.auth`, `aep.runtime` (`context.py`) | Verify tokens, resolve tenant, build `RequestContext`, load conversation context | — | 04 §3, 05 §2 |
| Guards | Build `aep.guardrails`; an external detector is optional and adopted, never built | Rules at four boundaries — the user's message, a document at ingestion, a tool result, a result's text: invisible characters removed, secrets redacted, images and raw HTML removed, links and contact details kept only if the run was given them. Detectors as sensors with a watch-only mode. Taint, and what a tainted run may not do. Findings stored for review | `runtime.guard_findings` | 04 §7, 02 §20; [deep dive 06](../deep-dives/06-guardrails-and-untrusted-content.md) |
| Intent + entities | Build `aep.intent` | Intents declared by description and examples; a cascade of pattern or exact example, similarity, then a small model choosing from a closed list; entity extraction and normalisation; values from systems of record resolved as the caller | — | 05 §3, §4.5; [deep dive 01](../deep-dives/01-understanding-requests.md) |
| Router | Build `aep.routing` | Capability discovery, policy pre-check, deterministic execution-mode selection, clarification | — | 05 §4 |
| Registry | Build `aep.registry` | Manifest validation, lifecycle, pack install, tenant bindings, in-memory snapshot | `control.*` | 08 |
| Planner | Build `aep.planning` | Typed plan proposal from candidate capabilities; bounded revision | `runtime.plans` | 05 §5 |
| Plan validator | Build `aep.planning` | Fifteen checks; rejects before anything runs | — | 02 §9.3 |
| Orchestration core | Build `aep.orchestration.core` | Pure state machine: transitions, scheduling, retry, cancellation | — | 05 §6 |
| Inline engine | Build | Runs short read-only plans in-process | `runtime.workflow_runs` | 05 §6.3 |
| Temporal engine | Build on **Temporal** | Durable driver around the same core: approvals, timers, restarts | Temporal + projection in Postgres | 05 §6.4 |
| Capability invoker | Build `aep.orchestration.invoker` | The single path to execution: resolve version, authorise, handle approval obligation, validate, dispatch | — | 05 §7 |
| Agent runtime | Build on **LangGraph** | Bounded tool-calling loop; tools are capabilities routed back through the invoker | `runtime.agent_runs` | 05 §8 |
| Tool gateway | Build `aep.tools` | Thirteen-step pipeline; adapters for Python, HTTP, MCP and semantic tools | `runtime.tool_executions` | 02 §11, 05 §9 |
| Policy decision point | Adopt — **Open Policy Agent** | Authorization decisions and obligations from Rego rules | none (stateless) | 04 §4 |
| Approvals | Build `aep.approvals` | Structured approval records bound to a payload hash | `runtime.approval_*` | 02 §13 |
| Knowledge service | Build `aep.knowledge` on **pgvector** | Ingestion from pack files or pushed by the enterprise's pipeline with each document's permissions; hybrid retrieval with tenant, ACL, freshness and expiry predicates in the query; a calibrated relevance gate; answers whose every statement carries a verified quote | `knowledge.*` | 05 §10; ADR-007, ADR-020 |
| Memory | Build `aep.memory` | Conversation context, task state, explicit preferences, retention | `runtime.*` | 05 §11 |
| Model gateway | Adopt — **LiteLLM proxy**; client in `aep.models` | Provider routing, keys, budgets, fallbacks, spend logs | own DB | 05 §12 |
| Semantic layer | Adopt — **Cube** | Governed metrics; row- and column-level policy on the user's identity | none (pre-aggregations optional) | usecases/02 §4 |
| Semantic query service | Build `aep.semantic` + the `semantic` tool adapter | Turns a model's typed query into a governed one: members checked, values matched against the caller's own data, dates resolved, differences computed, verified queries offered and marked, what ran stated in words | none (per-caller caches in process) | 02 §11.6, 05 §9.1, 08 §8.6; [deep dive 02](../deep-dives/02-analytical-questions.md) |
| Response generator | Build `aep.response` | Template rendering first, grounded model summary only when needed | — | 05 §13 |
| Audit | Build `aep.observability.audit` | Append-only, hash-chained events | `audit.audit_events` | 03 §9 |
| Telemetry | Adopt — **OpenTelemetry**, **Grafana LGTM**; optionally an engineering workbench — **Langfuse**, **Opik** or **MLflow** | Traces, metrics, logs; at the workbench, prompt and trace work in development and staging | own stores | 06 |
| Evaluation | Build `aep.evaluation` | Suites, runners, gates with their uncertainty, baselines compared case by case, judges and their validation | `evals.*` | 06 §6 |
| Quality in production | Build `aep.quality` | The request record; the expert's review of sampled and flagged answers; validated judges on live traffic; the quality figure, its objective and its evidence | `runtime.answer_reviews`, `runtime.evaluator_results` | 06 §6.7, §6.8, §8.4 |
| Cache / limits | Adopt — **Valkey** | Rate limits, short-lived caches. Nothing correctness-critical. | volatile | 07 §2 |

---

## 5. Technology stack

Versions are the latest stable releases as checked on **2026-12-06**. Each row says how the version was
confirmed. Work package WP-0.2 re-confirms every image tag by pulling it before it is committed; if a tag does
not exist, use the newest patch of the same minor line and record the change in the milestone report.

| Concern | Choice | Version / image | Licence | Confirmed from |
|---|---|---|---|---|
| Language | Python | 3.12 (matches `api/`) | PSF | repository |
| API framework | FastAPI + Pydantic v2 | resolve with `uv lock` | MIT | — |
| Identity | Keycloak | 26.8.4 — `quay.io/keycloak/keycloak:26.8.4` | Apache-2.0 | keycloak.org release post; pulled, pinned by digest and tested by WP-0.2 (first written as 26.8.2) |
| Policy | Open Policy Agent | 1.23.0 — `openpolicyagent/opa:1.23.0-static` | Apache-2.0 | GitHub releases, Docker Hub tags |
| Model gateway | LiteLLM proxy (open-source edition) | 1.112.2 — `ghcr.io/berriai/litellm:v1.112.2` (LTS line: 1.108.x) | MIT (core) | GitHub releases |
| Semantic layer | Cube Core | 1.8.37 — `cubejs/cube:v1.8.37` | Apache-2.0 | GitHub releases, Docker Hub tags |
| Durable workflows | Temporal | Server 1.32.2; dev image `temporalio/temporal` (CLI 1.10.1); Python SDK `temporalio` 1.37.0 | MIT | GitHub releases, PyPI |
| Agent graph | LangGraph | 1.2.25 (`langgraph`) | MIT | PyPI |
| Relational + vector store | PostgreSQL 16 + pgvector | `pgvector/pgvector:0.8.7-pg16` | PostgreSQL | Docker Hub tags |
| Embedding and reranking models (examples; any behind the gateway) | `bge-m3` (1 024 dimensions) · `bge-reranker-v2-m3` | served by the deployment's inference endpoint | MIT · Apache-2.0 | model cards |
| Document parsing (optional extra, worker only) | Docling | resolve with `uv lock` | MIT (code; check the licences of its layout models) | project repository |
| Cache | Valkey | 9.2.1 — `valkey/valkey:9.2.1-alpine3.24` | BSD-3 | GitHub releases, Docker Hub tags |
| Telemetry SDK | OpenTelemetry Python | `opentelemetry-sdk` 1.46.1 with contrib 0.67b1 | Apache-2.0 | PyPI |
| Telemetry backend (local) | Grafana `otel-lgtm` | 0.42.0 — `grafana/otel-lgtm:0.42.0` | AGPL-3.0 (components) | GitHub releases |
| Engineering workbench (optional; one of three, 06 §5.2) | Langfuse | 4.x — `docker.langfuse.com/langfuse/langfuse:4` | MIT (core) | GitHub releases |
| Tool protocol | Model Context Protocol | Specification 2026-07-28; `mcp` Python SDK 2.3.0 | MIT | modelcontextprotocol.io, PyPI |
| Data pipelines | Airflow, dbt | as in the repository today | Apache-2.0 | repository |
| Secrets (production) | External Secrets Operator + OpenBao | OpenBao 2.7.3 | MPL-2.0 | GitHub releases |

PostgreSQL 16 is kept deliberately although 19 is current: the repository's existing data volume is 16, dbt and
Airflow are tested against it, and nothing in this design needs a newer major. Moving up is an independent,
low-risk change.

### 5.1 Open-source edition limits that shaped the design

Each of these was checked against the vendor's documentation, because designing around a paid feature by
accident is an expensive mistake to find late.

| Subsystem | Not available in the open-source edition | Consequence in this design |
|---|---|---|
| LiteLLM | Token (JWT/OIDC) authentication of API calls; audit logs; secret-manager integrations; per-key or per-team guardrail assignment; tag budgets; IP allow-lists | End users never call LiteLLM. Only the platform does, with a **virtual key per tenant**. The platform is the audit source. Secrets are injected as environment variables by the secret store. Guardrails run in the platform, not the proxy. |
| LiteLLM | Customer management is capped (five organisations, five teams each) in the free tier | Tenants map to **virtual keys**, which are not capped, not to LiteLLM organisations. |
| Cube Core | The hosted MCP server, chat API and AI agents are Cube Cloud features. Cube has no field for synonyms, sample values or verified queries; its `meta.ai_context` is read only by its own agent. | Agents use Cube's REST API through the platform's semantic adapter, which emits a Cube JSON query. The curation an assistant needs — synonyms, how values are found, verified queries — lives in the pack's `SemanticModel` manifest (08 §8.6). No dependency on Cube Cloud. |
| PostgreSQL full-text search | No BM25: `ts_rank_cd` ranks by proximity and frequency with no notion of how rare a term is. The BM25 extensions either need PostgreSQL 17 or later (`pg_textsearch`, PostgreSQL licence, and its statistics ignore row-level security) or are AGPL (ParadeDB). | The index and the query both use the built-in `english` configuration (stemming, stop-words), titles and headings are weighted, and the keyword branch contributes only a rank to the fusion. BM25 is a revisit item for the next PostgreSQL upgrade (ADR-020). |
| Open-source enterprise assistants (Onyx, RAGFlow) — considered, not used | Onyx's Community Edition treats connector documents as public to every user; synchronising permissions from the source is a paid feature. RAGFlow documents no per-user document permissions. | Permission-aware retrieval is built on the platform's own identity, policy and audit; both projects remain useful references for parsing and chunking. |
| Keycloak | Token-exchange delegation (the `act` claim) is a preview feature; resource indicators, client-id metadata documents and cross-domain identity assertion are experimental | The baseline does not depend on any preview or experimental Keycloak feature. Delegation is carried by platform-issued transaction tokens (02 §18). Keycloak token exchange is an optional connector mode for later (WP-10.4). |
| Langfuse | Project-level role-based access, audit logs, retention policies | The workbench is optional, is used in development and staging, and is not the system of record: review of production answers, audit and retention are the platform's own (06 §5.2, §6.7). Opik's self-hosted edition has no user management; MLflow has no built-in single sign-on and its workspaces are not an isolation boundary |

### 5.2 Supply chain

In March 2026 two releases of the `litellm` Python package on PyPI were published by an attacker and carried
a credential stealer; the project's signed container images were not affected. That incident is the reason for
three rules in this design:

1. **The platform does not install the `litellm` Python package.** It talks to the LiteLLM *proxy* over HTTP
   with the `openai` client. A compromised gateway package cannot run inside the platform process.
2. **Every third-party image is pinned by digest and signature-verified** before it is promoted beyond a
   developer laptop (07 §6). Floating tags (`latest`, `main-stable`) are forbidden in committed files.
3. **Dependencies have a cooling-off period**: Python resolution uses `uv` with `exclude-newer` set seven days
   back; the web project already quarantines new npm versions for seven days.

---

## 6. Request lifecycle

The twelve steps of the specification (§4.1), with the module that owns each.

| # | Step | Module | Notes |
|---|---|---|---|
| 1 | Ingress | `aep.api` | Size limit, content type, idempotency lookup |
| 2 | Authenticate | `aep.auth` | Signature, issuer, audience, expiry, tenant resolution |
| 3 | Normalise | `aep.runtime`, `aep.guardrails` | Unicode normalisation, locale and timezone resolution, input guards |
| 4 | Build context | `aep.runtime`, `aep.memory` | Conversation window and pending clarification — only the caller's own |
| 5 | Understand | `aep.intent` | Rules, then model fallback; entities; whether the message holds several requests |
| 6 | Discover capabilities | `aep.routing`, `aep.registry` | Tenant-enabled, active, policy pre-checked |
| 7 | Select execution mode | `aep.routing` | Decision table (02 §8.4), applied to each part of a compound request (02 §8.7) |
| 8 | Authorise | `aep.orchestration.invoker`, `aep.policies` | At invocation, and again in the tool gateway |
| 9 | Execute | engines, `aep.tools`, `aep.knowledge`, `aep.agents` | |
| 10 | Validate result | `aep.tools`, `aep.orchestration.invoker` | Output schema, provenance, taint |
| 11 | Respond | `aep.response`, `aep.guardrails` | Template or grounded summary; output guards |
| 12 | Persist and observe | `aep.memory`, `aep.observability` | Messages, audit, traces, usage |

### 6.1 Simple read: the weather request

```mermaid
sequenceDiagram
    autonumber
    participant U as Portal
    participant A as aep-api
    participant K as Keycloak (JWKS)
    participant O as OPA
    participant T as Tool gateway
    participant W as Weather tool
    U->>A: POST /v1/requests "What is the weather in Hanoi today?"
    A->>K: verify token (cached keys)
    A->>A: rules classify: weather.current_conditions, location=hanoi
    A->>A: discover weather.current.read
    A->>O: capability.invoke? (pre-check)
    O-->>A: allow
    A->>A: decision table row 7: direct_tool
    A->>T: execute(weather_provider.current, {location})
    T->>O: tool.execute?
    O-->>T: allow
    T->>W: call with timeout + idempotency key
    W-->>T: observation
    T->>T: validate output schema, audit
    T-->>A: ToolResult
    A->>A: render template
    A-->>U: 200 RequestResult
```

No model is called. The planner is not on this path at all.

### 6.2 Multi-step read: compare two periods

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant A as aep-api
    participant L as LiteLLM
    participant C as Orchestration core
    participant I as Capability invoker
    U->>A: POST /v1/requests "Compare sales for Q2 and Q3"
    A->>A: intent strategy = plan → row 12: planned_multi_step
    A->>L: planner call (high-accuracy-planner, structured output)
    L-->>A: Plan {task_q2, task_q3, task_compare}
    A->>A: validate: schema, capabilities, policy, DAG, budgets
    A->>C: start (inline engine)
    par task_q2
        C->>I: invoke sales.revenue.read {Q2}
    and task_q3
        C->>I: invoke sales.revenue.read {Q3}
    end
    I-->>C: both succeeded
    C->>I: invoke analytics.compare_periods {left, right}
    I-->>C: succeeded
    C-->>A: completed
    A->>L: grounded summary (general-reasoning)
    A-->>U: 200 RequestResult
```

### 6.3 Governed write: a purchase order

```mermaid
sequenceDiagram
    autonumber
    participant U as Requester
    participant A as aep-api
    participant TP as Temporal
    participant WK as aep-worker
    participant O as OPA
    participant AP as Approver
    participant G as Tool gateway
    U->>A: POST /v1/requests "Create a purchase order for 50 units"
    A->>A: capability is a workflow → row 11
    A->>TP: start PlanExecutionWorkflow (id = wf_…)
    A-->>U: 202 Accepted + status URL
    TP->>WK: preflight create_po
    WK->>O: capability.invoke?
    O-->>WK: allow, require_confirmation, require_approval
    WK->>WK: create the record (payload hash), awaiting the requester's confirmation
    U->>A: POST /v1/approvals/{id}/confirmation {confirm, payload_hash}
    A->>A: record pending — the approvers are told
    Note over TP,WK: workflow waits — hours or days, survives restarts
    AP->>A: POST /v1/approvals/{id}/decision {approve, payload_hash}
    A->>TP: update: approval decided
    TP->>WK: preflight again, then execute create_po
    WK->>G: execute(po.create, args, approval_id)
    G->>O: tool.execute? (with approval)
    O-->>G: allow
    G->>G: recompute payload hash == approved hash
    G->>G: call ERP with idempotency key, validate, audit
    WK-->>TP: succeeded
    TP-->>A: completed (projection updated)
```

The request was a sentence, so the requester first confirms what the platform understood (steps 8–10,
02 §13.4); a request submitted from a form goes straight to the approver. If the arguments differ from what
was approved, step 17's comparison fails with `approval.mismatch` and the order is not created.

---

## 7. Deployment views

Full detail, ports and environment variables: [07-deployment-operations.md](./07-deployment-operations.md).

### 7.1 Local (Docker Compose)

The platform is one compose project, `aep` (`deploy/compose/aep.yml`), started alone with `make aep-up`; it contains its own Postgres (07 §2.2). Profiles keep the heavy subsystems opt-in.

| Profile | Services | Start with |
|---|---|---|
| *(default)* | `postgres`, `db-init`, `keycloak`, `opa`, `valkey`, `console-valkey`, `mock-llm`, `litellm`, `otel-lgtm`, `aep-migrate`, `aep-api`, `aep-console` | `make aep-up` |
| `durable` | `temporal`, `aep-worker` | `make aep-durable-up` |
| `llmops` | The engineering workbench (Langfuse) and its stores | `make llmops-up` |

Not the platform's, and started separately: the demonstration application (`postgres`, `api`, `web`, and `airflow` with the `pipeline` profile — `make stack-up`, `make pipeline-up`) and a use case's systems (for collections, `make collections-up`, which
adds `cube` and joins the network `aep-usecases`). The two stacks run side by side; the platform does not need the demonstration application to start, test or run.

The whole platform runs with **no paid credentials**: model profiles route to `mock-llm`, a small
OpenAI-compatible stub in this repository that answers from scripted fixtures, and embeddings are a
deterministic hash. Adding a real provider key switches the profiles over without a code change.

### 7.2 Production (Kubernetes)

```mermaid
flowchart LR
    subgraph EDGE[Edge]
      WAF[WAF + Gateway API ingress]
    end
    subgraph NS1[namespace aep-system]
      API[aep-api ×N + OPA sidecar]
      WRK[aep-worker ×N + OPA sidecar]
      CON[aep-console ×2]
    end
    subgraph NS2[namespace identity]
      KC[Keycloak via Operator ×2+]
    end
    subgraph NS3[namespace ai-gateway]
      LL[LiteLLM ×N]
    end
    subgraph NS4[namespace semantic]
      CB[Cube API + refresh worker + Cube Store]
    end
    subgraph NS5[namespace workflow]
      TM[Temporal cluster or Temporal Cloud]
    end
    subgraph NS6[namespace observability]
      OC[OTel collector] --> BACK[Tempo / Loki / Mimir / Langfuse]
    end
    subgraph MANAGED[Managed data services]
      PGM[(PostgreSQL HA + pgvector)]
      VKM[(Valkey)]
      VKC[(Console Valkey)]
      OBJ[(Object storage)]
      SEC[(Secret store)]
    end
    WAF --> API
    WAF --> CON
    CON --> API
    CON --> KC
    CON --> VKC
    API --> KC
    API --> LL
    WRK --> LL
    API --> TM
    WRK --> TM
    WRK --> CB
    API --> CB
    API --> PGM
    WRK --> PGM
    API --> VKM
    API --> OC
    WRK --> OC
    LL --> OC
```

Network policy is default-deny. Tools reach the internet only through an egress proxy with a per-tool host
allow-list. OPA runs as a sidecar so a policy decision is a localhost call with no shared failure domain.

---

## 8. How this design answers current agentic-system practice

A checklist of the practices that distinguish a governed enterprise agent platform from a chatbot with tools,
and where each lands in this design.

| Practice | Where |
|---|---|
| Prefer workflows over agents; use the simplest pattern that works | Decision table (02 §8.4); agents are one execution type among four |
| Structured outputs validated at every model boundary | `ModelGateway.structured` (02 §15) |
| Deterministic control, model-driven proposal ("plan-then-execute") | Planner / validator / pure core (05 §5–§6) |
| Durable execution for long-running agentic work | Temporal engine (05 §6.4) |
| Semantic layer instead of free-form SQL for analytics agents | Cube; ADR-012 |
| A curated analytics space per domain: few members, real vocabulary, values grounded in data, verified queries, benchmarks before launch | `SemanticModel` and the semantic query service; ADR-019 |
| Every agent and tool has its own identity; delegation is explicit | Actor chain, agent identities, transaction tokens (04 §3) |
| Externalised, testable authorization | OPA with `opa test`; decisions logged with their input (04 §4) |
| Human approval bound to the exact action | Payload hash (02 §13) |
| Defence in depth against prompt injection: isolation, least privilege, taint | Read-only agents, tool-less retrieval, taint-aware policy (04 §7) |
| Answers from documents show checkable evidence, decline when the retrieved text is not enough, and inherit the source system's permissions | Quote verification, the calibrated relevance gate, pushed sources with permission freshness; ADR-020 |
| Tool integrations pinned and verified, not trusted by description | Descriptor hashes for MCP tools, egress allow-lists (04 §8) |
| One gateway for models with budgets and fallbacks constrained by data policy | LiteLLM + model profiles (05 §12) |
| Standard telemetry with content capture off by default | OpenTelemetry GenAI conventions (06 §2) |
| Evaluation as a release gate, with baselines per model and prompt version | 06 §6 |
| Explicit, bounded memory; nothing remembered silently | 05 §11 |
| Signed, reviewed, versioned extensions | Pack lifecycle and trust tiers (08 §9–§10) |
| Supply-chain hygiene after the 2026 package compromises | §5.2, 07 §6 |

The mapping of controls to the OWASP Top 10 for Agentic Applications (2026) and the OWASP Top 10 for LLM
Applications (2025) is in 04-security-governance §10.

---

## 9. Non-goals and known limits of the first release

| Not in the first release | Why | When |
|---|---|---|
| Agents that perform writes directly | "Agents read and propose; workflows write" is simpler to secure and to audit | Revisit when a use case needs it (ADR-002) |
| Arbitrary code execution or a general SQL tool | Specification rule 7 | Never as a general tool; a sandboxed analysis capability would be its own ADR |
| Kafka or another event bus | Outbox + Postgres is enough until throughput or fan-out demands more | Thresholds in ADR-008 |
| Relationship-based access control service | Array-overlap ACLs on chunks cover the first sources | When a source with deep permission inheritance is onboarded (ADR-007) |
| Teams and Slack channels | The API is channel-independent; adapters are thin | After the console is proven |
| A mobile layout of the console | The console is built for a desktop browser first | When a use case needs it |
| Translation of the console's own text | Every text is in one message file, in English | When a deployment needs another language |
| Other consoles embedded in the console | A tool the platform does not control would sit inside a page that holds a session; they are linked, for those who hold the permission each link names (04 §9.9) | Not planned |
| Editing examples, synonyms or verified queries live | They are pack content and travel by release, so that a change is reviewed and evaluated (ADR-018, ADR-019) | Not planned |
| Deciding from a chat tool or an e-mail | A notice carries a title, a count and a link to the console; nothing is decided from a message | Not planned |
| A dashboard builder | The console shows the figures the platform defines | Not planned |
| Pages contributed by a pack | A pack contributes nothing to the console; its capabilities appear there from their manifests (08 §2). A use case's own application is a link | Not planned |
| Refusing decisions from tokens issued to a browser-only client | The recent sign-in rule and the policy apply to every token; the console's tokens never reach a browser (04 §9.9) | With proof of possession for such clients (M10) |
| Multi-region active-active | A region is a **cell**: one complete deployment, and a tenant lives in one (04 §5.1). Residency and stronger separation are met by adding a cell. Serving one tenant from two regions at once is not designed | Production hardening |
| Delegated credentials for third-party systems | A tool reaches a third-party system with a credential of its own, stated and reviewed (04 §3.9). Letting that system decide on the *user* needs a vault of per-user tokens or the cross-application identity grant — a design of its own | With the first use case that needs it (ADR-024) |
| Administration narrower than a tenant | An administrator of one pack, a reviewer of one source | When a tenant is large enough to need it: a scope on a binding (ADR-024) |
| Long-term agent memory | Memory poisoning risk outweighs the benefit before there is a governed use case | With an explicit capability and user consent |

Risks the implementers should keep in view:

1. **GenAI telemetry names are not stable.** The convention moved repositories in November 2026 and renamed
   metrics. All such names are confined to one file (02 §17.2).
2. **The MCP specification changed shape in July 2026** (stateless, no initialisation handshake). Older
   tutorials and library snippets are wrong for it. The MCP adapter is late in the plan (WP-8.3) for this reason.
3. **Temporal's time-skipping test server downloads a binary** and has no Linux/ARM build. Tests that need
   skipped time are isolated in one marker and pre-cache the binary in CI (WP-5.2).
4. **Cube visibility under access policies** — whether `/v1/meta` hides members a policy excludes — is not
   stated in the documentation. WP-9.1 includes a test that settles it before the agent relies on it.
