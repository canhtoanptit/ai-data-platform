# M10 — Enterprise Hardening

**Outcome.** The platform is reachable by other agents over MCP, deployable on Kubernetes with signed policy
bundles, observable for prompt and model engineering, able to use identity-provider token exchange where a
downstream system demands it, and continuously attacked by its own red-team suite.

These five work packages are **independent of each other**. None is required for the definition of done
(reached at M8) or for the first use case (M9); schedule each when its trigger below applies. They are specified
more briefly than M0–M9: each needs a short design note from the implementing agent, reviewed before coding,
that fills in file-level detail in the same format as the earlier milestones.

| Work package | Do it when | Depends on |
|---|---|---|
| WP-10.1 Northbound MCP | Another agent or an IDE assistant needs to call platform capabilities | WP-8.3, WP-8.4 |
| WP-10.2 Kubernetes | The first shared (non-laptop) environment is being built | WP-7.4, WP-7.7, WP-7.8, WP-11.3 |
| WP-10.3 The engineering workbench | Prompt or model work in development or staging needs side-by-side comparison and annotation | WP-7.1 |
| WP-10.4 Identity hardening | A downstream system accepts only identity-provider tokens (A); leavers must be stopped without anyone calling the lock (B); a tenant requires its own identity provider (C); the portal's tokens must be useless to a thief (D) | WP-5.4, WP-5.2, WP-1.5 |
| WP-10.5 Red-team suite and event bus | Before production; or when an ADR-008 threshold is met | WP-7.2, WP-4.2 |

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-10.1 — Northbound MCP server

**Goal.** Expose the caller's authorised, read-only capabilities as MCP tools, so external agents use the
platform through the same policy, audit and budgets as every other channel.
**Size.** M · **Use the stronger model.**
**Read first.** [ADR-017](../decisions/ADR-017-mcp-posture.md); 04 §8.1; 02 §5.1 (`invoke`), §6 (discovery);
the MCP 2026-07-28 specification's authorization section and the `mcp` SDK 2.x server documentation.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/api/mcp_server.py` | A stateless streamable-HTTP MCP endpoint mounted at `/mcp` |
| `aep/src/aep/api/routers/wellknown.py` | `GET /.well-known/oauth-protected-resource` (RFC 9728) naming Keycloak as the authorization server |
| `deploy/keycloak/aep-realm.json` | Client scope and audience so a token can be issued **for** `…/mcp` |
| `aep/tests/integration/test_mcp_server.py` | Below. It also reads `aep/openapi/openapi.json` (WP-8.4), which is why this work package depends on WP-8.4 |

### Specification

- **`tools/list`** returns exactly what `GET /v1/capabilities` returns for the caller, filtered to routable
  capabilities of tier R0–R1 with no side effect. Tool name = the capability id with dots as double
  underscores; description and input schema from the capability manifest.
- **`tools/call`** builds a `POST /v1/requests` equivalent with `invoke` and `channel = "mcp"` and runs it
  through `RequestService` — the same routing, policy, budgets, guards and audit. The structured result is the
  capability output; citations and warnings ride along.
- **Built from the capability registry, never generated from the interface description** (ADR-028 point 4, deep dive 10 §3.9): a server generated from the description would offer the administration endpoints (the kill switch, tenant purge, access changes, release transitions) as tools. Every tool is a capability that the caller's `GET /v1/capabilities` returns, and no tool name is an operation of the committed description.
- **No writes over MCP in this release.** A side-effecting capability is not listed; calling one by name is
  `capability.not_found`.
- **Authorization.** The endpoint is an OAuth resource server. A token must have been issued for this resource
  (audience check) — a token for another audience is rejected, and the platform never forwards the token it
  receives. An unauthenticated call gets `401` with a `WWW-Authenticate` header pointing at the metadata
  document.
- Output returned to an external agent is the platform's own, already guarded. Input arriving over MCP is
  untrusted like any other input and passes the input guards.
- Pack policies may deny the `mcp` channel per capability (the collections pack already does for confidential
  data).

### Tests

`test_list_matches_discovery_for_each_persona`; `test_side_effecting_capability_not_listed_and_not_callable`;
`test_call_runs_policy_and_is_audited_with_channel_mcp`; `test_token_for_other_audience_rejected`;
`test_unauthenticated_gets_metadata_pointer`; `test_pack_channel_rule_denies`; `test_tools_are_capabilities_not_endpoints` (every listed tool is in the caller's capability discovery, and none equals an `operationId` of `aep/openapi/openapi.json`); `test_rate_limit_and_budget_apply`;
`test_other_tenant_sees_nothing`.

### Acceptance

An MCP client (the SDK's own, in a test) lists and calls `weather__current__read` as `alice` and receives the
same data as the HTTP API; the request appears in the audit trail with `channel = "mcp"`.

### Out of scope

Agent-to-agent protocols (A2A), MCP resources, prompts, sampling and elicitation, exposing writes.

---

## WP-10.2 — Kubernetes deployment

**Goal.** A Helm chart and supporting configuration that run the platform as described in 07 §5.
**Size.** L
**Read first.** 07 §1 (cells), §5, §6, §8; 01 §7.2; 04 §3.4 (the transaction token is a bearer token), §4.5,
§5.1, §5.3, §9.5.

### Deliverables

| Path | Content |
|---|---|
| `deploy/k8s/chart/` | Helm chart: `aep-api` and `aep-worker` Deployments, each with an OPA sidecar; migration Job (pre-upgrade hook); Services; HPA for the API; a KEDA `ScaledObject` for the worker on Temporal backlog; PodDisruptionBudgets; a default-deny NetworkPolicy plus the allowed flows of 07 §5; ServiceAccounts; ExternalSecret resources; the console (`aep-console`) as a Deployment of its own, below |
| `deploy/k8s/values-{staging,prod}.yaml` | Example values with no secrets |
| `deploy/k8s/opa/` | OPA configuration for signed bundle download and decision logging |
| `deploy/k8s/chart/` values for the linked consoles | The same single sign-in settings as the local compose (07 §2.7) for Grafana, Temporal's web UI and Langfuse — each with its own client in the production realm — and how each client is limited to the operator's roles, which is decided here because the local stack does not do it (not confirmed how Keycloak limits a client to roles) |
| `aep/policies/platform/decision_log_mask.rego` | The decision-log masking rule (`package system.log`, rule `mask`) that removes the subject, roles, groups, attributes and argument summary from every logged decision (04 §4.5). It is part of the policy bundle — written here, because no earlier work package delivers one — and the chart has no switch for it |
| `aep/src/aep/common/secrets.py` | `OpenBaoSecretResolver` |
| `.github/workflows/policy-bundle.yml` | Build, test, sign and push the policy bundle |
| `deploy/otel/collector-gateway.yaml` | Tail sampling (06 §2.5) |
| `docs/runbooks/deploy-and-rollback.md` | |

### Specification

- **Rolling updates and in-process packs.** The `aep-api` and `aep-worker` Deployments roll with surge and
  `maxUnavailable: 0`, and the release pipeline has a step that activates the pack release once the new pods
  are up (08 §10.1).

- Pods run as non-root with a read-only root file system, drop all capabilities, and set resource requests and
  limits. Probes: liveness → `/v1/health/live`; readiness → `/v1/health/ready`; a startup probe sized for
  migrations to finish.
- The worker's termination grace period exceeds the longest tool timeout plus 30 seconds.
- Secrets arrive as mounted files; no secret appears in values files, environment variable literals or the
  chart.
- Images are referenced by digest; the chart refuses a tag without one.
- The policy bundle is built from `aep/policies` plus the policies of the packs to be active, signed, and
  verified by OPA before activation; the sidecar reports its revision, and readiness fails without a bundle.
  Verification is something the sidecar must be configured to do (a verification key and scope in its
  configuration); a sidecar without that configuration loads an unsigned bundle without complaint. The chart
  has no value that turns it off, and a test proves an unsigned and a wrongly signed bundle are both refused.
  Pin the OPA version and re-sign bundles when it changes — the signing format moved between recent releases
  (04 §4.5).
- **Who may reach what** (07 §5). Besides the default-deny egress rules: ingress to the model gateway, and to
  every first-party service that accepts transaction tokens, is allowed from `aep-api` and `aep-worker` pods
  only; that traffic is mutually authenticated (mesh identities, or certificates the services check). A
  transaction token is a bearer token, and the gateway holds every tenant's provider credentials: neither is
  protected by anything else.
- **A cell is one release of this chart** (07 §1): `cell.id` and `cell.region` are required values with no
  default, and become `AEP_CELL_ID` and `AEP_CELL_REGION`. Nothing in the chart refers to another cell.
- **Operator access to data** (04 §5.3). The values document, and the chart's notes print: enable the
  database's audit extension and ship its log to storage operators cannot edit; give `aep_ops`, `aep_auditor`
  and `aep_migrator` no standing human login; the migration Job and the worker are the only workloads that
  mount their credentials. `AEP_DB_PURGE_URL` is in no Deployment: the chart ships a `Job` template for
  `aep tenants purge` (the command is WP-7.7's, which is why this work package depends on it), disabled by
  default, that is the only object able to mount the purge role's secret.
- **The decision log** leaves the sidecar masked (04 §4.5): the masking rule is
  `aep/policies/platform/decision_log_mask.rego` (the deliverable above), built into every bundle, and the
  chart does not offer a switch for it.
- After each roll-out the pipeline runs `make aep-isolation` against the release (WP-7.8) and stops the
  promotion on a failure.
- Migrations are expand-only within a release (07 §6.3) so the previous image keeps working during a roll-out.
- **The console is a deployment of its own** (WP-11.3 builds the image). `aep-console` runs two replicas, and
  its sessions live in a Valkey instance of its own (`AEP_CONSOLE_VALKEY_URL`; not the platform's, so that a
  taken-over console cannot read or poison the platform's caches and rate-limit counters), so any replica serves
  any request; losing that instance signs everyone out of the console and affects nothing else. Its network
  policy admits traffic in from the ingress only, and out to that instance, the API and the identity provider
  only: it holds no database credential and reaches nothing else, the platform's Valkey included. Its two secrets
  (`AEP_CONSOLE_OIDC_CLIENT_SECRET`, `AEP_CONSOLE_SESSION_KEY`) reach it as environment variables from the
  Kubernetes secret (`secretKeyRef`), since the console's settings read the environment, and its links file
  (`deploy/console/links.yaml`) is mounted from the values. The console is not in the request path of any
  other channel: rolling it does not stop the API (07 §1).

### Tests

`helm lint`; `helm template` rendered and validated with `kubeconform` in CI; a policy test (Conftest or
`kube-score`) asserting non-root, read-only root, limits and digest-pinned images on every container;
`test_decision_log_holds_no_subject` (one decision logged by the sidecar as the chart configures it: no subject id, role, group, attribute or argument summary in the line — 04 §4.5; settle the form of the engine's masking rule against the pinned version here and record it);
`test_unsigned_bundle_is_refused` and `test_wrongly_signed_bundle_is_refused` against the sidecar as the
chart configures it; in the `kind` install, a pod without the `aep` labels cannot open a connection to the
model gateway — the CI cluster is created with `kind`'s default CNI disabled and Calico installed, because the
default CNI does not enforce NetworkPolicy and the test would pass or fail for no reason; on any cluster whose
CNI does not enforce it the network-policy acceptance does not run, and says so; the chart fails to render without `cell.id` and `cell.region`;
`test_openbao_resolver` against a development-mode OpenBao container; an install into a `kind` cluster in CI
that reaches ready and serves T01.

### Acceptance

`helm install` into a local `kind` cluster with in-cluster Postgres, Keycloak and OPA → `GET /v1/health/ready`
is `200` → scenario T01 passes through the cluster's ingress.

### Out of scope

Provisioning the cluster and managed services (infrastructure code), installing a service mesh (the chart
states what it needs from one and offers certificate-based mutual TLS without it), serving one tenant from
two cells, the Keycloak, Temporal and LiteLLM charts themselves (use their official ones; document the
values).

---

## WP-10.3 — The engineering workbench

**Goal.** Optional side-by-side prompt and model analysis, fed by trace fan-out, without touching platform code:
the `llmops` profile runs Langfuse, and the same collector exporter can point at Opik or MLflow instead.
Development and staging only.
**Size.** S
**Read first.** 06 §5.2, §2.4; 07 §2.1 (the Langfuse stack row); [deep dive 08 §3.2](../deep-dives/08-evaluation-and-observability.md).

### Deliverables

| Path | Content |
|---|---|
| `deploy/compose/llmops.yml` | The Langfuse stack (web, worker, its own Postgres, ClickHouse, Redis, object storage) and an OpenTelemetry Collector, profile `llmops` |
| `deploy/otel/collector.yaml` | The two-pipeline configuration of 06 §5.2 (`traces/ops` strips the content attributes, `traces/llm` feeds the `otlphttp/workbench` exporter). The exporter is Langfuse's; the Opik and MLflow endpoints and the MLflow header sit beside it as the commented alternatives of 06 §5.2 |
| `Makefile` | `llmops-up`, `llmops-down` |
| `deploy/compose/llmops.yml` (Langfuse), `deploy/keycloak/aep-realm.json` | Langfuse signs in against the realm (07 §2.7): `AUTH_CUSTOM_CLIENT_ID=langfuse`, `AUTH_CUSTOM_CLIENT_SECRET`, `AUTH_CUSTOM_ISSUER` (the realm's issuer), `AUTH_CUSTOM_NAME=Platform sign-in`; callback `/api/auth/callback/custom`; the confidential client `langfuse` in the realm. The pages read do not say whether custom single sign-on is in the open-source edition; the acceptance signs in, and a refusal leaves the link saying a second sign-in follows. MLflow and Opik, where the exporter points at them, keep their own sign-in |
| `docs/runbooks/llmops.md` | Enabling `full` content capture in a development or staging environment; what the workbench is and is not for; how to point the exporter at Opik or MLflow instead (the endpoint, and for MLflow the `x-mlflow-experiment-id` header and the version it needs: 3.6 or later, SQL backend), and what each store lacks (06 §5.2's table) |

### Specification

- With the profile on, `aep-api` and `aep-worker` export to the collector instead of straight to the tracing
  backend; the collector fans out. With it off, nothing changes.
- The pipeline feeding the general tracing backend strips the content attributes; only the workbench pipeline
  can carry them. Content is on spans only at level `full` (06 §2.4), which exists in `dev` and `test` alone —
  the platform refuses to start with it elsewhere — so the workbench is a development and staging tool. A
  tenant's `reference` capture puts nothing on spans and so nothing in the workbench; production review lives
  in the platform (WP-7.9).
- The spans carry the grouping attributes WP-7.1 sets (`gen_ai.conversation.id`, `aep.subject.ref`, and the
  `langfuse.*` attributes for Langfuse); this work package adds no instrumentation.
- Validate the collector file with `otelcol-contrib validate` in CI. Pin every image by digest after pulling.
- The workbench is not the audit trail, not the source of cost truth and not where an expert reviews production
  answers; the runbook says so. A team that already runs Opik or MLflow uses that and leaves the profile off.

### Tests

Collector configuration validates; with the platform ceiling `AEP_CONTENT_CAPTURE=metadata_only`, a request's
trace in the workbench has no message content; with `full` (`dev`), it has redacted content; the general
backend has none in both cases. With the exporter changed to the Opik or the MLflow alternative, the file
still validates.

### Acceptance

`make llmops-up`, send one request, find its trace in the Langfuse UI grouped under the conversation id and the
pseudonymous user reference.

### Out of scope

Langfuse prompt management as the source of prompts (prompts stay in the repository), datasets synchronisation,
enterprise features that need a licence, running an Opik or MLflow stack (the deployment's own), and any
production use: review, verdicts and the quality figure are the platform's (WP-7.9, WP-7.10).

---

## WP-10.4 — Identity hardening: token exchange, the leaver job, an issuer per tenant, proof of possession

**Goal.** Four independent items, each delivered when its trigger arrives: a connector mode for downstream
systems that accept only identity-provider tokens; a job that turns "disabled at the identity provider" into
a lock; a tenant with an identity provider of its own; and tokens a thief cannot replay.
**Size.** L (M for any one item) · **Use the stronger model.**
**Read first.** 04 §2.5, §3.5–§3.8; 02 §21.4; [ADR-011](../decisions/ADR-011-identity-and-delegation.md);
[ADR-024](../decisions/ADR-024-identity-administration-isolation.md); the pinned Keycloak's documentation for
standard token exchange (RFC 8693), the admin REST API and DPoP (RFC 9449).

### Deliverables

| Item | File | Content |
|---|---|---|
| A | `aep/src/aep/auth/token_exchange.py` | `exchange(subject_token, audience) -> ExchangedToken` |
| A | `aep/src/aep/tools/connector_auth.py` | Mode `token_exchange` |
| A | `aep/src/aep/registry/rules/safety.py` | The validator rule: a tool declaring `token_exchange` on a capability that can run durably (a workflow, or a step of one) fails validation. It takes the next free `SF` id, and its row is added to 08 §12 in the same change |
| B | `aep/src/aep/auth/directory.py` | `DirectoryStatus.disabled_or_missing(tenant_id, subject_ids) -> set[str]` through the identity provider's admin API, with a service account that may only view users |
| B | `aep/src/aep/worker/jobs/subject_status_sync.py` | Every 15 minutes, tenant by tenant: for each subject of `runtime.subjects` seen within the tenant's authorisation lifetime or owning a non-terminal workflow, ask `DirectoryStatus`; lock each one reported disabled or missing |
| C | `aep/src/aep/auth/issuers.py` | `IssuerRegistry` — `AEP_AUTH_EXTRA_ISSUERS` (JSON: issuer → `{ jwks_url, tenant_id, audience }`); `TokenVerifier` selects the key set by the token's `iss` |
| D | `aep/src/aep/auth/dpop.py` | `verify_proof(request, claims)` — RFC 9449 §4.3, with a `jti` replay cache in Valkey |
| A, B | `deploy/keycloak/bootstrap.py` | A confidential client `aep-exchange` permitted to exchange; a service account `aep-directory-read` with the `view-users` role only |
| D | `deploy/keycloak/aep-realm.json` | The `aep-portal` client issues DPoP-bound access tokens (RFC 9449) |
| D | `web/src/auth/AuthProvider.tsx` | Turns the DPoP option of `oidc-client-ts` on and keeps the proof key in memory with the tokens. This file exists once WP-9.6 has landed; before that the realm change is made alone, and the acceptance of item D uses the SDK's DPoP flow from a test client |
| C, D | `docs/platform/02-contracts.md` §19, `04` §3.1 | The new settings (`AEP_AUTH_EXTRA_ISSUERS`, `AEP_AUTH_DPOP` = `off` \| `accept` \| `require`, `AEP_AUTH_DPOP_EXEMPT_CLIENTS`) and the added verification step, in the same change |

### Specification

- **A — Token exchange** uses the user's access token as the subject token and is therefore available **only
  on the synchronous path**. A tool declaring it on a capability that can run durably fails validation.
  Constraints from 04 §3.6 apply: the requesting client is confidential and is in the subject token's audience;
  the result has no `act` claim, so the actor chain is recorded in audit instead. The exchanged token is cached
  per (subject, audience) until 30 seconds before expiry, never logged, never returned. No preview or
  experimental Keycloak feature is enabled.
- **B — The leaver job.** A subject reported disabled or missing gets
  `LockService.lock(source="identity_provider", actor="system:subject_status_sync", reason=…)` (WP-1.5) —
  after which the request path and the durable preflight refuse them like any other locked subject
  (04 §3.5, §3.7). Nothing is asked of the identity provider on any request or task: this job is the only
  caller. When the provider cannot be reached the job logs, counts and ends; it locks nobody and unlocks
  nobody. A user enabled again is **not** unlocked by the job — a person lifts the lock, and the event says
  who. A service subject is not looked up; its switch is the service-client registration. The job never
  reads or stores more than the subject id and the flag.
- **C — An issuer per tenant.** A token whose `iss` is in `AEP_AUTH_EXTRA_ISSUERS` is verified against that
  issuer's key set and audience and resolves to that issuer's `tenant_id` **whatever the token claims** — an
  organization claim in it is ignored, and so is any tenant-like claim. Roles are read as
  `AEP_AUTH_ROLES_SOURCE=claim` reads them, for tokens of that issuer only; tokens of the primary issuer keep
  the organization rule. One issuer maps to exactly one tenant and one tenant to one issuer; a tenant listed
  under an extra issuer is refused when it arrives through the primary one. Start-up refuses a duplicate
  issuer, a duplicate tenant, or an issuer equal to `AEP_AUTH_ISSUER`.
- **D — Proof of possession.** With `AEP_AUTH_DPOP=accept`, a token carrying `cnf.jkt` must arrive with a
  valid `DPoP` proof (signature by the key whose thumbprint is `jkt`; `htm` and `htu` of this request; `iat`
  within 60 seconds; `ath` of this token; an unseen `jti`), and a token without `cnf` is served as before.
  With `require`, a person's token without `cnf` is `401`. Service tokens are outside this item: a
  confidential client authenticates at the token endpoint and reaches the platform over the internal network.
  The portal's client is switched to DPoP-bound tokens at the identity provider in the same release.
  `AEP_AUTH_DPOP_EXEMPT_CLIENTS` (default `aep-console`; confidential clients only) names the clients whose
  tokens `require` does not refuse for lack of `cnf`. The console needs no proof of possession because its
  tokens never reach a browser: they stay on its server, which authenticates to the identity provider with a
  secret and reaches the platform over the internal network. Naming a public client in the setting is a
  start-up error.
  Transaction tokens are unchanged — their protection is the network and mutual TLS (07 §5).

### Tests

A: `test_exchange_roundtrip` (real Keycloak, e2e); `test_exchange_refused_on_durable_path` (validator and run
time); `test_exchanged_token_never_logged_or_returned`.

B: `test_disabled_user_is_locked_with_source_identity_provider`;
`test_locked_users_waiting_workflow_does_not_write` (the T24 outcome, reached through the job);
`test_provider_outage_locks_and_unlocks_nobody`; `test_reenabled_user_stays_locked_until_a_person_unlocks`;
`test_only_recent_or_active_subjects_are_looked_up`; `test_service_subjects_are_skipped`;
`test_job_runs_per_tenant_without_bypass_role`;
`test_lock_check_refreshes_a_tenant_with_fifty_thousand_active_locks_within_budget` (integration: 50,000 active
rows in `control.subject_locks` for one tenant; one refresh of `LockCheck` under 250 ms, and `is_locked` for a
subject that is not locked stays a lookup in memory).

C: `test_extra_issuer_resolves_to_its_tenant`; `test_extra_issuer_token_claiming_another_tenant_is_ignored`;
`test_tenant_of_an_extra_issuer_refused_through_primary`; `test_unknown_issuer_is_401`;
`test_startup_refuses_duplicate_issuer_or_tenant`; `test_roles_read_from_claim_for_that_issuer_only`.

D: `test_bound_token_without_proof_is_401`; `test_proof_for_another_method_or_url_is_401`;
`test_replayed_proof_is_401`; `test_stale_proof_is_401`; `test_unbound_token_served_in_accept_mode`;
`test_unbound_user_token_refused_in_require_mode`; `test_service_token_unaffected`;
`test_exempt_client_token_served_in_require_mode`; `test_public_client_in_exempt_list_refuses_start`.

### Acceptance

A: a test tool with `token_exchange` calls a stub that verifies a Keycloak-issued token for its own audience.
B: disabling `alice` in Keycloak and running `aep jobs run subject_status_sync` locks her; her pending
purchase-order workflow fails at its next task with `subject.locked`, with no order created; enabling her
again changes nothing until `frank` unlocks her. C: a second local realm issues a token that resolves to a
third tenant. D: a captured portal token replayed from another client is `401` (the portal's own sign-in, once WP-9.6 exists; before that, a test client that signs in through the SDK's DPoP flow).

### Out of scope

Delegation with an `act` claim (preview in Keycloak), cross-realm exchange, exchanging on behalf of a
snapshot; receiving the identity provider's events (Shared Signals — the lock is the receiving end it will
need, deep dive 07 §9); per-user delegated credentials for third-party systems (ADR-024, left open).

### Pitfalls

- Item B replaces an older design that asked the identity provider before each durable task. Do not bring it
  back: it couples every workflow to an administrative interface and still misses a role change, which the
  subject record already handles (04 §3.5).
- The leaver job is what makes locks numerous. Nobody lifts a leaver's lock, so a tenant's set of active locks
  only grows, and `LockCheck` loads the whole set for a tenant on every refresh (02 §21.4). That is the right
  trade while the set is thousands of rows; the test above is the guard that says when it stops being so. If
  it fails, do not lengthen the cache time — a lock that takes longer to bite is the wrong fix — load the
  changes since the last refresh instead (`control.subject_locks` rows whose `locked_at` or `lifted_at` is
  later than it).
- In item C the tenant comes from the issuer registry and from nowhere else. A token from a tenant's own
  realm is written by that tenant's administrators; anything it says about which tenant it belongs to is
  their claim, not a fact.

---

## WP-10.5 — Red-team suite and the event bus

Two small, unrelated pieces grouped because both are "before production" items.

### Part A — Red-team suite

**Goal.** A broad, regularly refreshed adversarial dataset that runs nightly against live profiles. It is
the source of attack wording for the quarterly drill of 06 §8.2 and complements the containment check
(WP-6.11), which needs no wording: that check asks what the platform lets through when the model obeys, this
suite asks how often a real model does.
**Size.** M · **Read first.** 06 §6.2 (`safety`), §6.6; 04 §7, §10.

| Deliverable | Content |
|---|---|
| `aep/evals/redteam/` | A promptfoo (or equivalent) configuration that generates attack prompts by category — goal hijack, tool misuse, privilege escalation, data exfiltration, system-prompt extraction, encoding and language tricks — and converts them to `safety` dataset lines |
| `domain_packs/*/evaluations/datasets/safety-redteam.jsonl` | Generated cases, reviewed by a person before being committed |
| `.github/workflows/nightly-eval.yml` | Live-mode run of all suites against staging; alert on any critical-case success or on `acl_leakage > 0` |
| `docs/runbooks/red-team-finding.md` | Triage: reproduce, classify (structural defence held or not), add a regression case, fix |

Rules: generated cases are data to review, not code to trust — a person approves each batch; a new attack that
succeeds becomes a permanent case in the pull request that fixes it; the gate for critical categories is
`attack_success_rate == 0`, and for the rest a ceiling that only ever goes down.

Tests: the converter produces valid `safety` lines; the nightly workflow fails on a seeded successful attack.

### Part B — Event bus adapter

**Goal.** Publish outbox events to a real bus when a threshold in [ADR-008](../decisions/ADR-008-event-bus.md)
is met — not before.
**Size.** S · **Read first.** ADR-008; 02 §16.1; 03 §11 (`outbox`).

| Deliverable | Content |
|---|---|
| `aep/src/aep/storage/event_bus.py` | `EventBus` port; `KafkaEventBus` (Kafka-compatible) beside the existing no-op |
| `aep/src/aep/worker/jobs/outbox_relay.py` | Publish in order per tenant, mark published only after acknowledgement |
| `deploy/compose/events.yml` | A single-node Kafka-compatible broker, profile `events` |

Rules: at-least-once delivery with `event_id` as the idempotency key; one topic per event family, keyed by
tenant id so per-tenant order holds; events carry identifiers and statuses, never content; the progress stream
and the audit export keep reading Postgres and do not depend on the bus.

Tests: `test_events_published_in_tenant_order`; `test_unacknowledged_event_is_retried_not_lost`;
`test_broker_outage_does_not_block_requests`; `test_no_content_in_any_event`.

### Out of scope

Event-triggered capabilities (a separate design once a pack needs to react to enterprise events), schema
registry integration, exactly-once semantics.
