# Implementation Plan

How the design in [`docs/platform`](../platform/01-architecture.md) and [`docs/usecases`](../usecases/02-collections-pack.md)
gets built: twelve milestones, seventy-five work packages, each sized for one implementing agent in one session.

**If you are an implementing agent, read §3 and §4 of this file before anything else.**

---

## 1. Milestones

| Milestone | Outcome | Work packages | File |
|---|---|---|---|
| **M0** Foundation | The project builds, tests and starts locally with every subsystem healthy | WP-0.1 – 0.3 | [M0](./M0-foundation.md) |
| **M1** Identity, registry, contracts | A signed-in tenant discovers only its own enabled capabilities, with roles that count only in the tenant that granted them; a sample tool is registered from a manifest; a tenant's administrators grant, hold, switch and lock within a ceiling | WP-1.1 – 1.5 | [M1](./M1-identity-registry.md) |
| **M2** Understanding and routing | Requests are classified and routed to the right execution mode; clarification works | WP-2.1 – 2.4 | [M2](./M2-understanding-routing.md) |
| **M3** Tools, policy, audit | Policy-enforced tool execution end to end; the weather request answers | WP-3.1 – 3.3 | [M3](./M3-tools-policy-audit.md) |
| **M4** Planning, orchestration, agents | Validated multi-step plans run in dependency order with concurrency; bounded agents; a message holding several requests is answered part by part; the platform's local runtime is a compose project of its own, with its own Postgres | WP-4.1 – 4.6 | [M4](./M4-planning-orchestration-agents.md) |
| **M5** Durable workflows and approvals | Writes are confirmed by their requester, pause for payload-bound approval by the right people and survive restarts; an unanswered write is settled, never reported as failed; agents propose and cannot act | WP-5.1 – 5.8 | [M5](./M5-durable-approvals.md) |
| **M6** Knowledge, analytics, memory, guardrails | ACL-filtered retrieval with quote-verified answers, from pack files or pushed documents with synchronised permissions; governed metric questions through the semantic layer; retention; untrusted content cleaned, contained and kept off the screen, checked for every pack with a hostile model | WP-6.1 – 6.11 | [M6](./M6-knowledge-memory-guardrails.md) |
| **M7** Observability, evaluation, operations | One trace per request; evaluation gates in CI; budgets; kill switch; feedback and the review loop; who can do what is reported and a policy change replayed; a tenant is provisioned and removed by procedure; the separation of tenants is checked on the running system; live answers are reviewed by the use case's expert, judges are validated and each capability has a quality objective | WP-7.1 – 7.10 | [M7](./M7-observability-evaluation-ops.md) |
| **M8** Domain-pack enablement | Signed packs installed with no core change; all twenty-five scenarios pass; the interface is a committed, compatibility-checked description with generated clients, the SDK is installable on its own, and `aepctl` signs a person in and submits a release | WP-8.1 – 8.5 | [M8](./M8-domain-packs.md) |
| **M9** Use case: collections | The existing data platform becomes a governed assistant, built outside the platform's tree in `usecases/collections/` and delivered to a running platform as a release | WP-9.1 – 9.7 | [M9](./M9-collections-usecase.md) |
| **M10** Enterprise hardening | Northbound MCP, Kubernetes, the engineering workbench, identity hardening, red-team suite | WP-10.1 – 10.5 | [M10](./M10-hardening.md) |
| **M11** The console | One place where every person around the assistant does their work (asking, approving, reviewing, owning, administering, auditing, operating), over the public interface, with nothing decided on a command line | WP-11.1 – 11.8 | [M11](./M11-console.md) |

The specification's "initial build scope" (§20) is complete at the end of **M4** plus WP-6.1 and WP-6.2.
The platform's definition of done (§22) is met at the end of **M8**. M9 is the first business value; its portal work package (WP-9.6) needs WP-11.4 and WP-11.5 of M11, because the pages for asking, approving and reviewing are the console's.

### 1.1 Order and parallelism

```mermaid
flowchart LR
    W01[0.1 scaffold] --> W02[0.2 local infra] --> W03[0.3 storage]
    W03 --> W11[1.1 auth]
    W01 --> W12[1.2 manifests]
    W11 --> W13[1.3 registry]
    W12 --> W13
    W13 --> W14[1.4 tool SDK]
    W13 --> W15[1.5 administration]
    W15 --> W31
    W15 --> W52
    W15 --> W74
    W15 --> W76
    W15 --> W77
    W15 --> W104
    W14 --> W21[2.1 ingress]
    W21 --> W22[2.2 model gateway]
    W21 --> W31[3.1 policy]
    W22 --> W23[2.3 intent]
    W23 --> W24[2.4 routing]
    W31 --> W24
    W31 --> W32[3.2 tool gateway]
    W24 --> W33[3.3 invoker + direct path]
    W32 --> W33
    W33 --> W41[4.1 plan validator]
    W41 --> W42[4.2 core + inline engine]
    W42 --> W43[4.3 planner]
    W43 --> W44[4.4 agent runtime]
    W44 --> W45[4.5 compound requests]
    W45 --> W46[4.6 standalone runtime]
    W46 --> W51
    W45 --> W64
    W45 --> W71
    W45 --> W72
    W45 --> W82
    W42 --> W51[5.1 approvals]
    W51 --> W52[5.2 Temporal engine]
    W52 --> W53[5.3 workflows]
    W53 --> W55[5.5 requester confirmation]
    W53 --> W56[5.6 unknown outcomes]
    W55 --> W57[5.7 notifications + report]
    W55 --> W58[5.8 proposed actions]
    W45 --> W58
    W56 --> W71
    W57 --> W71
    W58 --> W71
    W56 --> W74
    W57 --> W74
    W56 --> W82
    W58 --> W82
    W57 --> W95
    W32 --> W54[5.4 transaction tokens]
    W33 --> W61[6.1 knowledge store]
    W61 --> W62[6.2 retrieval answers]
    W33 --> W63[6.3 memory]
    W42 --> W63
    W62 --> W64[6.4 guardrails + taint]
    W53 --> W64
    W44 --> W65[6.5 semantic query service]
    W54 --> W65
    W62 --> W66[6.6 knowledge quality tools]
    W65 --> W66
    W61 --> W67[6.7 knowledge from source systems]
    W31 --> W67
    W42 --> W67
    W63 --> W67
    W64 --> W68[6.8 output: markup, links, values]
    W58 --> W68
    W64 --> W69[6.9 containment: outside hosts, bounded outputs]
    W58 --> W69
    W63 --> W69
    W72 --> W69
    W64 --> W610[6.10 detector, review, screening decisions]
    W66 --> W610
    W67 --> W610
    W63 --> W610
    W68 --> W611[6.11 containment check]
    W69 --> W611
    W610 --> W611
    W72 --> W611
    W74 --> W611
    W68 --> W82
    W69 --> W82
    W611 --> W82
    W65 --> W71
    W67 --> W71
    W66 --> W72
    W43 --> W71[7.1 telemetry]
    W52 --> W71
    W44 --> W71
    W62 --> W71
    W62 --> W72[7.2 evaluation]
    W53 --> W72
    W43 --> W72
    W44 --> W72
    W71 --> W73[7.3 cost controls]
    W53 --> W74[7.4 operations]
    W72 --> W75[7.5 feedback + review loop]
    W31 --> W76[7.6 access evidence]
    W74 --> W76
    W52 --> W77[7.7 tenant lifecycle]
    W73 --> W77
    W74 --> W77
    W78 --> W77
    W21 --> W78[7.8 isolation check]
    W61 --> W78
    W67 --> W78
    W78 --> W102
    W77 --> W102
    W72 --> W78
    W73 --> W78
    W74 --> W78
    W76 --> W82
    W77 --> W82
    W78 --> W82
    W15 --> W79[7.9 reviewing answers]
    W62 --> W79
    W65 --> W79
    W66 --> W79
    W71 --> W79
    W75 --> W79
    W72 --> W710[7.10 judges + quality figure]
    W73 --> W710
    W79 --> W710
    W79 --> W82
    W710 --> W82
    W63 --> W75
    W75 --> W82
    W75 --> W97
    W72 --> W81[8.1 pack supply chain]
    W81 --> W82[8.2 sample pack + scenarios]
    W81 --> W84[8.4 interface, SDK, clients]
    W81 --> W85[8.5 aepctl]
    W84 --> W85
    W84 --> W93
    W85 --> W93
    W84 --> W91
    W85 --> W91
    W91 --> W92
    W84 --> W101
    W84 --> W111
    W64 --> W82
    W74 --> W82
    W71 --> W82
    W82 --> W83[8.3 MCP adapter]
    W54 --> W91[9.1 Cube]
    W54 --> W92[9.2 collections API auth]
    W82 --> W91
    W82 --> W92
    W91 --> W93[9.3 pack: metrics + reads]
    W92 --> W93
    W65 --> W93
    W62 --> W94[9.4 pack: knowledge]
    W66 --> W94
    W93 --> W94
    W53 --> W95[9.5 pack: ingest]
    W93 --> W95
    W92 --> W95
    W93 --> W96[9.6 portal]
    W95 --> W96
    W114 --> W96
    W115 --> W96
    W96 --> W97[9.7 evaluation + migration]
    W83 --> W101[10.1 northbound MCP]
    W74 --> W102[10.2 Kubernetes]
    W71 --> W103[10.3 engineering workbench]
    W54 --> W104[10.4 identity hardening]
    W52 --> W104
    W72 --> W105[10.5 red team + event bus]
    W42 --> W105
    W82 --> W111[11.1 interface: reads]
    W111 --> W112[11.2 decisions + notices]
    W111 --> W113[11.3 console server + shell]
    W113 --> W114[11.4 ask + approvals]
    W113 --> W115[11.5 review]
    W112 --> W115
    W113 --> W116[11.6 owner + auditor]
    W112 --> W116
    W113 --> W117[11.7 tenant administration]
    W112 --> W117
    W113 --> W118[11.8 operator]
    W112 --> W118
    W113 --> W102
```

Rules for scheduling:

- A work package starts only when everything pointing at it has merged.
- Work packages with no path between them may run in parallel, in separate branches (use separate git worktrees
  when agents run concurrently).
- **Migration order is fixed** (03 §2.2). Work packages carrying a database migration merge in revision order:
  0.3 → 1.3 → 2.1 → 3.1 → 3.2 → 4.2 → 5.1 → 6.1 → 6.3 → 7.2 → 7.3 → 7.5. The administration, access-evidence,
  tenant-lifecycle and isolation work packages (1.5, 7.6, 7.7, 7.8) carry none: their tables are in the first
  migration and the stored policy input is a column of the fourth.
- WP-1.5 (administration) sits in M1 and is scheduled **before WP-3.1**, which moves its permission checks
  onto the policy engine, and before WP-5.2, which gives its lock something to cancel.
- WP-3.1 (policy) is numbered in M3 to match the specification's milestones but is scheduled **before WP-2.4**,
  which needs it.
- WP-6.9 and WP-6.11 are numbered in M6 with the rest of the containment work but are built **after** the
  parts of M7 they stand on — WP-6.9 after WP-7.2 (the evaluation harness and its egress recorder), WP-6.11
  after WP-7.2 and WP-7.4. M6 is therefore complete only once those have merged; nothing else in M6 waits
  for them.
- **WP-4.6 is the last work package of M4 and changes how every later acceptance command starts the stack**
  (`make aep-up` alone; the platform has its own Postgres on port 5440). **WP-4.6 merges before any work package that changes `deploy/compose/aep.yml`, the platform's make targets or the database settings**, and in plan order that is before M5; a branch started earlier
  is rebased on it before its acceptance commands are run. WP-5.1 names it in its `Depends on` line because it is the first to run its acceptance on the new runtime.
- **WP-8.4 and WP-8.5 are in M8 so that M9 delivers the collections pack with them.** WP-8.4 needs WP-8.1 (the multipart bundle and the two release-check endpoints) and can run in parallel with WP-8.2 and WP-8.3; WP-8.5 needs WP-8.4.
  WP-9.1 needs both (its skeleton uses the wheel and `aepctl`), so WP-9.3 has them too (the pack is delivered by release with `aepctl`, and its tests use the SDK wheel); **WP-9.3 needs nothing of WP-11.1**, because a submitter reads its release's evidence through WP-8.1's `GET …/checks`; WP-10.1 needs WP-8.4 (its new test reads the committed description); and WP-11.1 needs WP-8.4 so that the endpoints M11 adds enter the committed description and the generated clients from the first. **From WP-8.4 on, a pull
  request that changes an endpoint runs `make aep-openapi` and `make aep-clients` and commits the result**; CI fails otherwise.
- M11 is numbered last but stands directly on the complete platform: WP-11.1 starts once WP-8.2 and WP-8.4 have merged, and
  WP-11.1 to WP-11.5 are built **before** WP-9.6, which needs WP-11.4 and WP-11.5.
  WP-11.4 to WP-11.8 are independent of one another once WP-11.3 and WP-11.2 have merged. None of M11 carries a
  migration: the one table change it needs (`runtime.notifications`) is made in the migration that creates the
  table. The Rego and static-rule changes for the console's reads (04 §4.3) and the permission
  `platform.insights.read` are built in WP-11.1, whose endpoints and tests need them; WP-11.2 keeps the rules of
  its own decisions.
- **Work packages handed over in parts.** Four M11 work packages are more than one session and say so in their
  size line (for example `**Size.** L, three parts`): WP-11.1 in three parts, WP-11.2 in two, WP-11.3 in two and
  WP-11.7 in two. A part merges when its own tests pass, and the parts of one work package are built in order;
  the work package's `**Depends on.**` line holds for all of its parts.
- The five M10 work packages are independent of one another and of M9; each has a trigger in its milestone
  file. They are specified more briefly and start with a short design note. Only WP-10.2 depends on M11 (it
  needs WP-11.3, because the console is deployed with the rest); none of the five changes what M11 builds.

### 1.2 Which model for which work package

Every work package is written to be implementable by a mid-tier coding model. Where correctness is subtle or
security-critical, use the stronger one and have a second agent review.

| Use the stronger model and an independent review | A mid-tier model is sufficient |
|---|---|
| WP-0.3 (row-level security, audit chain), WP-1.1 (token verification), WP-3.1 (policy), WP-3.2 (tool gateway), WP-4.1 (plan validator), WP-4.2 (orchestration core), WP-4.3 (planner), WP-4.4 (agent runtime), WP-4.5 (compound requests), WP-5.1 (approvals), WP-5.2 (Temporal engine), WP-5.4 (transaction tokens), WP-5.5 (requester confirmation), WP-5.6 (unknown outcomes), WP-5.8 (proposed actions), WP-6.2 (retrieval authorization and answer verification), WP-6.4 (guard pipeline and taint), WP-6.8 (what reaches the screen), WP-6.9 (outside hosts, bounded outputs, conversation taint), WP-6.11 (the containment check), WP-6.5 (semantic query service), WP-6.7 (pushed documents and permission mapping), WP-8.3 (MCP adapter), WP-8.5 (`aepctl`: it holds a person's refresh token, implements the device sign-in and prints text a model wrote to a terminal), WP-9.1 (Cube access policies), WP-9.2 (API authorization), WP-11.1 (policy for the console's reads), WP-11.2 (the recent-sign-in rule and the policy for decisions under a person's own sign-in), WP-11.3 (sessions, cookies, the content security policy), WP-10.1 (northbound MCP), WP-10.4 (identity hardening), WP-1.5 (grants, held changes, locks), WP-7.7 (a tenant's life — it deletes), WP-7.8 (the isolation check) | Everything else, WP-11.4 to WP-11.8 included — WP-4.6 (compose and settings, with a test that holds the ports and names), WP-8.4 (the description, the SDK wheel and the generated clients: mechanical, guarded by the drift and compatibility checks it builds) |

---

## 2. Repository after the plan

```
aep/
  pyproject.toml  uv.lock  Dockerfile  .importlinter  README.md  alembic.ini
  src/aep/                     # module map: 05 §1
    schemas/{manifests,semantic}/   # package data: generated manifest schemas (committed) and the six fixed semantic ones
  migrations/versions/         # 0001 … 0014
  policies/platform/           # authz.rego, system_authz.rego (the engine's own interface) and their tests
  tests/{unit,integration,security,e2e}/   tests/support/   tests/fixtures/
aep/openapi/                   # openapi.json (the committed interface description), acknowledged.yaml (WP-8.4)
console/
  server/                      # package aep_console; its own pyproject.toml; imports nothing from aep
  web/                         # React, TypeScript, Vite; consumes @aep/client
sdk/                           # the build of the aep-sdk wheel from aep/src/aep/sdk (WP-8.4)
clients/
  python/                      # aep-client: generated (openapi-python-client) plus a written layer (WP-8.4)
  typescript/                  # @aep/client: generated (openapi-typescript, openapi-fetch) plus a written layer (WP-8.4)
  aepctl/                      # the client command line (WP-8.5); imports only aep-client
domain_packs/
  sample_pack/                 # the platform's own conformance sample; the only pack its compose autoloads
usecases/
  collections/                 # pack/ (collections_pack), compose.yml, tests/{unit,e2e}, README.md — delivered as a release (ADR-027, M9)
deploy/
  compose/aep.yml              # the platform's whole local stack, a compose project of its own (name: aep), own Postgres on 5440 (WP-4.6)
  postgres/  keycloak/  litellm/  otel/  grafana/  k8s/  console/links.yaml
docs/
  platform/  usecases/  decisions/  implementation/  runbooks/
api/ web/ cube/ airflow/ anz_banking/ snowflake/      # the existing demonstration application (its own docker-compose.yml, Postgres and .env variables); changed only by the M9 work packages and WP-0.2
```

---

## 3. Rules for implementing agents

These apply to every work package. They are the specification's "mandatory engineering rules" made concrete
for this repository.

### 3.1 Before writing code

1. Read, in this order: this section; your work package; every document section it lists under **Read first**.
   Do not read the whole documentation set — the listed sections are sufficient and were chosen to be.
2. Check that the work packages you depend on are merged: their acceptance commands should pass on your branch
   before you change anything. If one fails, stop and report it.
3. Create a branch `wp/<id>-<short-name>`. One work package, one pull request.

### 3.2 Scope

4. Create or change **only** the files listed under **Deliverables**, plus tests and, where a contract changes,
   the design document that defines it. One standing exception: a work package whose migration adds a table
   with a `tenant_id` column also adds that table to `aep/src/aep/storage/tenant_data.py` and calls
   `purge_grants()` in the migration's grant step (WP-0.3) — the isolation tests fail otherwise.
5. **The design documents are the contract.** If a shape, name, status code or table in `docs/platform` is
   wrong or insufficient, fix the document in the same pull request and list it under "Deviations" in your
   report. Never implement something different from the document and leave the document as it was.
6. If a work package cannot be completed as written — a library behaves differently, an image tag does not
   exist, a requirement is contradictory — do the part that is unambiguous, then stop and report. Do not invent
   a workaround for a security or correctness requirement.
7. Do not implement anything listed under **Out of scope**, even if it looks easy.
7a. **A change takes effect by a new version, never by a reset.** A pack whose content changes gets a higher
    `metadata.version`, and so does every item in it (an item version belongs to one release, 08 §9): the
    registry refuses changed content at a version it already holds, and that refusal is the platform working.
    The schema changes by a new migration; from WP-3.1 on, an earlier migration is not edited. Do not drop,
    recreate or truncate a database, a volume or a table of the shared stack to get past either — the
    development database included. If you believe a reset is needed, stop and report. The documents' examples
    keep `1.0.0`; the sample pack in the repository may be ahead of them.

### 3.3 Code

8. Python 3.12, fully type-annotated, `mypy --strict` clean. Pydantic v2 models at every boundary
   (`extra="forbid"`). No untyped `dict` crossing a module boundary. **A request body is never coerced**
   (02 §5): every router is created with `route_class=StrictJsonRoute` and every body model derives from
   `aep.api.body.StrictBody` — or, where a field's JSON form is a string and its Python type is not (a
   timestamp, a decimal, an enumeration), stays an ordinary model whose every `bool`, `int` and `float` field
   is declared strict (`StrictBool`, `StrictInt`, `StrictFloat`). Free text a person writes is trimmed before
   its length is checked (`TrimmedReason`, `TrimmedComment` in `aep.common.types`). Two tests walk the routes
   and fail for a router or a body model that does otherwise (`tests/unit/test_request_bodies.py`); do not
   exempt a route from them.
9. Asynchronous throughout (ADR-015). No blocking call on the event loop. No bare `asyncio.create_task`.
10. Respect the layering in 05 §1; `lint-imports` must pass. Never import a domain pack from `aep`. Never import
    anything but `aep.sdk` from a domain pack.
11. **Do not name anything `platform`** — package, module or top-level directory (ADR-014).
12. Dependencies: add only those your work package names. Anything else needs one sentence in your report
    explaining why the existing stack cannot do it. Never add `litellm` to the platform (ADR-003).
13. Time, ids and randomness come from injected ports (`Clock`, `new_id`, a seeded `Random`), never from
    `datetime.now()`, `uuid4()` or `random` called directly — tests must be deterministic.
14. Errors: raise `PlatformError` with a code from the catalogue (02 §4.2). Adding a code means adding it to the
    catalogue document and the catalogue dict in the same change.
15. Never log, trace or store: tokens, secrets, message text, retrieved content, model output, raw tool
    arguments or results. Use `redact()` and identifiers.
16. Every tenant-scoped query takes `tenant_id` explicitly **and** runs inside a tenant session. Both.
17. No security check may be stubbed, skipped, feature-flagged off or deferred with a `TODO`. If a dependency is
    not built yet, the work package says which port and which fail-closed placeholder to use.
    **Serving a request never opens a pack's files.** Read what the registry stored (08 §2.1): the resolved
    schemas, a gazetteer's `spec.values`, a template's or prompt's text in the item's `files`. A manifest file the
    request path needs that the installer does not yet store is added to `build_items` in the same change, never
    read from disk. `tests/unit/test_packs_directory_guard.py` fails a module that does.
18. Comments explain *why*, not *what*, in the existing style of this repository.

### 3.4 Tests

19. Write the tests named in the work package, with those names. Add more where behaviour is not covered.
20. Markers: `unit` (no I/O, no network, no database), `integration` (needs Postgres, OPA or Valkey from
    Compose), `security` (the S- and T-scenarios; may need services), `e2e` (needs the full stack).
    Integration tests use the database `aep_test`, never `aep`.
21. A test marked `integration` or `security` **fails** with a clear reason when a service it needs —
    Postgres, OPA, Valkey — is unreachable. It never skips: a skipped test reads as green. CI starts all three.
    An `e2e` test needs the whole stack and may skip with a clear reason on a machine where the stack is not
    up; a milestone's exit check runs the e2e folder with the stack up and accepts no skip.
22. No test may depend on a real model provider. Use `FakeModelGateway` (unit, integration) or the mock model
    behind LiteLLM (e2e).
23. Coverage of `aep/src/aep` (excluding `devtools`) stays at or above 85 %.

### 3.5 Finishing

24. Run the work package's **Acceptance** commands and paste their real output in your report. If a command
    fails, say so; do not describe it as passing.
25. Run the full fast suite before you finish: `make aep-lint && make aep-test`.
26. Do not claim a feature is complete unless its implementation, tests, configuration and documentation are
    all present (specification rule 13).
27. Report using the template in §5. Then stop — do not start the next work package.

---

## 4. Shared test support

Built up by the early work packages and used by all later ones. Do not create parallel versions.

| Helper | Location | Introduced by | Purpose |
|---|---|---|---|
| `FixedClock`, `SequentialIds` | `aep/tests/support/determinism.py` | WP-0.1 | Deterministic time and ids |
| `settings` fixture | `aep/tests/conftest.py` | WP-0.1 | `Settings` for `AEP_ENV=test` |
| `db`, `tenant_session`, `reseed` fixtures | `aep/tests/conftest.py`, `aep/tests/support/db.py` | WP-0.3 | Migrated `aep_test`, visible to the unit, integration, security and end-to-end tests alike. Tables are emptied between tests **except the seed rows** — `_platform`, the development tenants, their `platform` bindings, the registered service client — which `reseed` restores if a test removed them. The settings these fixtures give a container name the fake model gateway and a gateway address where nothing listens (rule 22): an integration or security test never reaches the local stack's mock model server, which only the `e2e` tests use |
| `counters` | `aep/src/aep/observability/counters.py` | WP-0.3 | `inc`, `value`, `reset`: in-process counters a test can read before the metrics module exists. WP-7.1 exports them as the metrics of the same name |
| `rls()`, `apply_grants()` | `aep/migrations/_helpers.py` | WP-0.3 | The two row policies of a tenant table, and the grant block that is safe at any revision (03 §2.1, §12). Every migration that creates a tenant table uses both |
| `CapabilityCall`, `CapabilityResult`, the preflight results | `aep/src/aep/common/capabilities.py` | WP-3.3 | The types every caller of the invoker speaks in, below the layer the invoker is in (05 §7) |
| `TokenFactory` | `aep/tests/support/tokens.py` | WP-1.1 | Mints RS256 tokens shaped like Keycloak's — roles and groups inside the organization's entry, nothing at the top (04 §2.2); presets `alice`, `bob`, `carol`, `erin`, `frank`, `dave`, `grace`, `heidi`, `olga` matching 04 §2.4 (`heidi` takes `org=`); `mint_service(client_id)` for a machine caller |
| `as_admin`, `held`, `confirm` | `aep/tests/support/admin.py` | WP-1.5 | A token with a fresh sign-in for administrative writes; the change id of a held change; its confirmation by a second user — so a test that forgets the second person fails instead of passing |
| `PermissionCatalogue`, `WorkflowCanceller`, `IsolationCheck` | `aep/src/aep/common/ports.py` | WP-1.3, WP-1.5, WP-7.8 | What `policies` needs to know about packs without importing `registry`; what `auth` needs to stop a locked subject's work; what provisioning needs from the isolation check without `runtime` importing `evaluation`. The canceller's placeholder cancels nothing until WP-5.2 — correctly: before then no durable work exists |
| `enable_pack` | `aep/tests/support/registry.py`, fixture in `aep/tests/conftest.py` | WP-1.3 | `await enable_pack(tenant_id, pack_id)`: enables a pack through the installer with every default active — below the interface's two-person rule — for tests that are not about administration |
| Scratch database and scratch roles | `aep/tests/security/test_isolation_checks.py` | WP-7.8 | A second, freshly migrated database and roles with the grants of the request path, that a test may break on purpose; created through `AEP_TEST_ADMIN_DB_URL`. No test alters `aep_app` or the shared test database's policies |
| Canary tenants | `aep/src/aep/evaluation/isolation.py` (`ensure_canaries`) | WP-7.8 | `aep-canary-a` and `aep-canary-b`, with one row of each kind, for every test that asks whether one tenant can reach another |
| `make_ctx(user="alice", origin="invoke")` | `aep/tests/support/context.py` | WP-1.1 | A `RequestContext` without HTTP. Its origin defaults to `invoke`; pass `origin="text"` to exercise the requester's confirmation |
| `client` fixture | `aep/tests/conftest.py` | WP-1.1 | `httpx.AsyncClient` on the ASGI app with a test container |
| `pack_builder` | `aep/tests/support/packs.py` | WP-1.2 | Builds a valid minimal pack in a temp directory and lets a test mutate it |
| `registry_with(pack…, enabled=, switched_off=, trust_tier=)` | `aep/tests/support/registry.py` | WP-1.3 (`trust_tier`: WP-1.4) | An active registry snapshot of fixture packs, in memory — no database, no HTTP; also `install_packs` (the real installer and lifecycle, from a temporary packs directory), `bump_versions` (a second release of a pack needs new item versions) and `copy_packs` |
| `valid_python` pack | `aep/tests/fixtures/packs/valid_python/` | WP-1.4 | A clean pack with one Python tool, the base of the mutation cases for rules C1–C3 and SF13 (`aep/tests/unit/rules_cases_python.py`). Its Python is read by the validator, never imported by a rule test |
| `temp_pack`, `TempPack.view(…)` | `aep/tests/support/pytools.py` (the fixture is imported in `aep/tests/conftest.py`) | WP-1.4 | A Python package in a temporary packs directory under a name of its own, removed from `sys.modules` afterwards, and the registry's `ToolView` of one of its tools — for the adapter's tests |
| `FakeToolContext`, `assert_tool_contract`, `load_manifest` | `aep/src/aep/sdk/testing.py` | WP-1.4 | What a pack's own tests use (08 §11.2). Also the context every platform test of a tool uses until the gateway builds a real one |
| `FakeModelGateway` | `aep/src/aep/models/fake.py` | WP-2.2 | Scripted model responses |
| `FakeEntityResolver` | `aep/tests/support/entities.py` | WP-2.4 | An `EntityResolver` scripted per (entity type, mention) — routing tests need no backing system |
| `RoutingHarness`, `routing_pack` | `aep/tests/support/routing.py`; `aep/tests/fixtures/routing_pack/` | WP-2.4 | The request pipeline with the real router over an in-memory registry (`registry_with`), the static policy engine recording on `aep_test`, a scripted model and a scripted entity resolver — `await h.ask("…", user="alice")`; and the manifest-only pack it routes over: one capability per execution type, a plan intent, a workflow whose step is tier R3, a lookup entity, two intents with no patterns |
| `StaticPolicyDecisionPoint` | `aep/src/aep/policies/static.py` | WP-3.1 | Role-based decisions in Python for unit tests; refused outside `AEP_ENV=test` |
| `testing_pack` | `aep/tests/fixtures/testing_pack/` | WP-3.2 | Test-only tools: `testing.echo`, `testing.flaky`, `testing.malformed`, `testing.slow`, `testing.write`; WP-3.3 adds `testing.search` and the `lookup` entity type `testing.person`; WP-6.5 adds the semantic model `testing.metrics`, its three tools and `testing.analyst_agent` |
| `FakeCube` | `aep/tests/support/fake_cube.py` | WP-6.5 | A semantic layer in memory behind `httpx.MockTransport`: verifies the caller's transaction token and applies row- and column-level rules a test supplies, so access tests need no running Cube |
| `overlap_rerank` and the mock `/v1/rerank` | `aep/src/aep/models/fake.py`, `aep/src/aep/devtools/mock_llm.py` | WP-2.2 | A deterministic reranker stand-in (share of query tokens found), so ordering and the relevance gate are testable without a model |
| `valid_knowledge` pack and `testing.pushed_docs` | `aep/tests/fixtures/packs/valid_knowledge/` (WP-1.2); `aep/tests/fixtures/testing_pack/` (WP-6.7) | WP-1.2, WP-6.7 | A clean pack with a `local_files` and a `push` source for validator tests; a pushed source with a permission mapping for ingestion and security tests |
| Document fixtures | `aep/tests/fixtures/documents/` | WP-6.7 | A DOCX with a table, a text PDF and an image-only PDF, generated by a committed script |
| `ToolSpy` | `aep/tests/support/spies.py` | WP-3.2 | Records entries into test tools, so "the tool was never called" is an assertion |
| `e2e` helpers | `aep/tests/e2e/conftest.py` | WP-3.3 | Real tokens from Keycloak for the development users; `ask(user, text)`; later `run_in_api` (WP-8.2). `mint_txn_token` (WP-9.1) is the collections use case's own, in `usecases/collections/tests/e2e/conftest.py` |
| `FixtureModelGateway` | `aep/src/aep/models/fake.py` | WP-7.2 | Answers from the packs' mock-model fixture files, in process — used by evaluation in `mock` mode |
| `SCENARIOS` | `aep/tests/support/scenarios.py` | WP-8.2 | Scenario id (T01–T25, S01–S85; S88–S90 are added by WP-11.2, S86 and S87 by WP-11.3, S91–S94 by WP-8.5) → the test that proves it; a unit test checks every entry exists |
| `FixtureEntityResolver` | `aep/src/aep/evaluation/entity_fixtures.py` | WP-7.2 | An entity resolver answering from a suite's own fixture file, for evaluation runs |
| `EgressRecorder` | `aep/src/aep/evaluation/egress.py` | WP-7.2 | An egress client that sends nothing and records what would have been sent — "nothing left for an outside host" becomes an assertion |
| `HostileModelGateway`, `StubToolRunner` | `aep/src/aep/models/hostile.py`, `aep/src/aep/evaluation/stub_tools.py` | WP-6.11 | A model that does whatever an attacker would want and tools that return hostile text, for the containment check (06 §8.2). Built only by the check's own harness, for its own tenant; no setting selects them |
| `leaky` pack | `aep/tests/fixtures/packs/leaky/` | WP-6.11 | A valid pack that exercises every containment check; the test removes one platform control at a time and expects the matching check to fail |
| Untrusted-content test items | `aep/tests/fixtures/testing_pack/` | WP-6.9 | `testing.note.read`, the bounded and free-text triage capabilities and their workflows; `testing.outside.search` and `testing.outside_agent`; `testing.memory_agent` (scenarios T20–T22) |
| `valid_action` pack | `aep/tests/fixtures/packs/valid_action/` | WP-1.2 | A clean pack with a governed action declared in full — routes, acknowledgements, escalation, evidence, `reconcile`, a compensation, an agent with `mayPropose` — that meets rules SF1, SF20–SF26, C6, C12 and K12 |
| Write-outcome test tools | `aep/tests/fixtures/testing_pack/` | WP-3.2, WP-5.6, WP-5.8 | `testing.write_slow` (a write that happens and is not answered, WP-3.2); `testing.write_then_timeout` with its idempotent, reconcilable and bare capabilities and the look-up `testing.unknown.find` (WP-5.6); `testing.proposing_agent` and `testing.untrusted_read` (WP-5.8) |
| `ConfirmationReplies`, `ProposalStore`, `ProposalSink`, `Notifier`, `EngineSignals` | `aep/src/aep/common/ports.py` | WP-2.1 (the first two), WP-5.1 (`EngineSignals`), WP-5.7, WP-5.8 | Ports with fail-closed placeholders until milestone 5 supplies the real ones: no reply is ever a confirmation, no proposal can be started, no proposal is kept, nothing is sent |
| `valkey_test_url`, `flush_test_valkey` | `aep/tests/support/valkey.py` (used by the `container` fixture in `aep/tests/conftest.py`) | WP-2.1 | Tests that touch Valkey use database 15, emptied before each test, never the database 0 of the running platform: a test's clock is fixed in the past, and the platform's own rate-limit buckets carry the same key names |
| `valid_plan` pack | `aep/tests/fixtures/packs/valid_plan/` | WP-1.2 | A clean pack with a plan intent, a plan example, and routing and planner suites that meet rules K10 and K11 |
| `TextGuard` / `NullTextGuard` | `aep/src/aep/common/ports.py` | WP-2.3 | The guard applied to model-written request text (a stand-alone wording, the parts of a compound request); the real one arrives in WP-6.4 |
| `mcp_stub` | `aep/tests/support/mcp_stub.py` | WP-8.3 | A small MCP server whose tool description can be changed mid-test |
| `assert_no_text` | `aep/tests/support/notext.py` | WP-11.1 | `assert_no_text(payload, *, allowed_keys, sentinels)` walks a JSON body and fails on a key outside the list and on any string holding a planted sentinel, so "ids and labels only" is an assertion |
| `NoticeSink` | `aep/src/aep/common/ports.py` | WP-11.2 | The port through which `ChangeService` and the jobs queue a notice; it defaults to one that does nothing |
| The console's test support | `console/server/tests/support/` (`FakeIdP`, `FakeApi`); `console/web/e2e/` (`dev_users.json`) | WP-11.3 | A fake identity provider and a fake platform API for the console's server tests and its Playwright journeys; the development users with their subject ids, which a test compares with the realm file. The console has its own support and does not import the platform's |

---

## 5. Report template

Every work package ends with this, as the pull-request description.

```markdown
## WP-<id> — <title>

### Implemented
- <what now exists, in terms of behaviour>

### Decisions
- <interface or design decisions made where the documents left room; one line each>

### Deviations from the design documents
- <document, section, what changed and why> — or "None"

### Dependencies added
- <package, version, one-sentence justification> — or "None beyond those named in the work package"

### How to run
<commands>

### Test results
<pasted output of the acceptance commands and `make aep-lint && make aep-test`>

### Known limitations and next steps
- <honest list>
```

---

## 6. Handing a work package to an agent

A prompt that works, for one work package at a time:

```text
You are implementing one work package in the repository at <path>.

Work package: WP-<id>, in docs/implementation/<milestone file>.

1. Read docs/implementation/00-plan.md sections 3 and 4.
2. Read your work package in full, then every section listed under "Read first".
3. Confirm the work packages listed under "Depends on" are merged by running their acceptance commands.
4. Implement exactly the deliverables. Follow every rule in 00-plan.md section 3.
5. Run the acceptance commands. Fix failures. Do not weaken a test to make it pass.
6. Reply with the report template from 00-plan.md section 5, including real command output.

If anything in the documents is contradictory, or a requirement cannot be met as written, stop and say so
instead of working around it.
```

Review each pull request against the work package's acceptance list and, for the work packages in the left
column of §1.2, with a second agent that has not seen the implementation and is given only the work package,
the contract documents and the diff.

---

## 7. Definition of done

**A work package** is done when: every deliverable exists; every named test exists and passes; acceptance
commands pass; lint, types and import contracts pass; coverage holds; the report is written; any contract change
is reflected in the documents.

**A milestone** is done when: all its work packages are done; its exit criteria in the milestone file are
demonstrated by an automated test; the stack starts from a clean checkout with the documented commands.

**The platform foundation** is done (specification §22) when the checklist below is green — each line names the
test or command that proves it.

| Criterion | Proof |
|---|---|
| Runs locally from documented commands | `make aep-up` on a clean checkout: the platform starts, migrates, seeds and is healthy with no other application's stack running (WP-4.6). The collections use case adds `make stack-up && make local-build && make collections-up` (M9) |
| Registry is manifest-driven and versioned | `test_registry_lifecycle.py`; scenario T15 |
| Understanding and routing are separate modules | Import contracts; `aep.intent` does not import `aep.routing` |
| An intent can be declared without writing a rule, and a value can come from a system of record | `test_intent_without_patterns_routes_by_example`; `test_resolves_through_invoker_as_caller`; scenario S28 |
| What users asked and were not understood can be reviewed and fed back | `test_review_collector.py`; `test_review_export.py`; scenario S29 |
| A question about numbers is answered through a governed model, as the caller, with values checked against real data and what ran stated | `test_semantic_tools.py`; scenarios S30, S31 |
| Weather request takes the direct path with no planner | Scenario T01 (`usage.model_calls == 0`) |
| Knowledge request goes through ACL-filtered retrieval | Scenarios T02, T07 |
| A knowledge answer contains only statements with a quote found in a passage the caller may read; an off-topic question is declined before generation; the keyword search stems words and tokenises the query as the index | `test_answer_verify.py`; `test_knowledge_calibration.py`; `test_knowledge_provider.py`; scenario S35 |
| Documents can come from another system with their permissions, which can only narrow and cannot go stale silently | `test_knowledge_push.py`; scenarios S32–S34, S36, S37 |
| A small multi-step plan is created, validated and executed | Scenario T03 |
| The orchestrator, not the planner, controls execution | `test_core_is_pure`; scenarios T08, T09 |
| A model-written plan cannot write, leave its catalogue or carry a value the request did not contain; an agent that repeats itself is stopped | `test_plan_validator.py`; `test_planned_path.py`; scenarios S39, S40, S41 |
| A message that holds several requests has every part answered or accounted for, each authorised as the caller, and starts no write | `test_compound_requests.py`; scenarios T16, T17, S38, S42 |
| Policy is enforced before every tool action | `test_gateway_denies_before_execution`; scenario S06 |
| A write is confirmed by the person who asked for it when they did not enter its values, and approved by the people its arguments call for, who must be present and are told | `test_confirmation.py`; `test_approvals.py`; `test_notifications.py`; scenarios T05, T14, S43–S45 |
| A write that was sent and not answered is never repeated blindly, never undone around, and never reported as a plain failure | `test_unknown_outcome.py`; scenarios T18, S47 |
| An agent can propose an action; only its user can start it, as a confirmed request that keeps the taint of the run that proposed it | `test_proposals.py`; scenarios T19, S46 |
| An instruction in a document or a tool result cannot make anything leave, change or render: an agent that has read sends nothing outside, a result's text holds only links and contact details the run was given, invisible text is removed before anyone reads it | `test_containment.py`; `test_output_handling.py`; `test_guard_pipeline.py`; scenarios T12, T21, S48, S53–S55 |
| Work on untrusted text can run unattended only through a step that returns listed values; a conversation cannot carry an instruction to a later request | Scenarios T20, T22, S50–S52 |
| Every pack passes the containment check with a hostile model and hostile tool results, and no release is activated without it; what the guards find can be reviewed, and a source owner can release or quarantine a document | `test_containment_check.py`; `make aep-containment`; `test_guard_review.py`; `test_screening_decisions.py`; scenarios S56–S59 |
| Tenant isolation and audit tests pass | Scenarios T13, S04, S05, S26 |
| A role, a group and an attribute count only in the tenant that granted them; a machine caller is registered to one tenant and cannot administer | `test_tenant_scoped_identity.py`; scenarios T23, S64, S65, S72 |
| Platform-wide actions belong to the operator tenant; a tenant's administrators cannot grant beyond a ceiling, cannot grant what matters alone, and cannot remove their own last administrator — and a lock that leaves a tenant with none is set, reported, and undone by an operator; an operator cannot enable a pack that hands out a sensitive permission alone | `test_two_planes.py`; `test_administration.py`; `test_binding_rules.py`; scenarios S66–S68 |
| An account can be stopped at once, work it started does not write, and a mover's running work loses the role they lost | `test_durable_context.py`; scenarios T24, S69, S70 |
| The separation of tenants is checked on the running system, each check fails when its control is removed, and a table it could not exercise is reported, not counted | `make aep-isolation`; `test_isolation_checks.py`; scenarios S73, S74 |
| Who can do what in a tenant can be reported, explained and attested; a policy change is replayed over real decisions before release | `test_access_report.py`; `test_access_explain.py`; `test_policy_replay.py`; scenario S76 |
| A tenant is created by a checked procedure, suspended without loss, and removed with an export, two signed-in operators, a database role that row security confines to that tenant, and a report of what was not deleted; operators administer tenants without reading them | `test_tenant_lifecycle.py`; `test_operator_reads_nothing.py`; `test_purge_session_is_confined_to_its_tenant`; scenarios S71, S75, S77, S78 |
| A tool that acts with a credential of its own says what that credential reaches; a tool that needs the caller's identity never falls back to another | Rule SF31; `test_no_principal_no_token_no_fallback`; scenario S79 |
| One tenant cannot take the workers from the others | `test_tenant_workflow_ceiling`; scenario S80 |
| Traces and core metrics are available | `test_single_trace_spans_request`; Grafana dashboards load |
| A sample extension installs with no core change | Scenario T15 |
| HR, manufacturing and B2B2C are describable as packs | [usecases/03](../usecases/03-future-packs.md) |
| Documentation covers architecture, contracts, extension guide, setup, tests, deployment, runbooks | `docs/` |
