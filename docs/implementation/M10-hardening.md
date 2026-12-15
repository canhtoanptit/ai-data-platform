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
| WP-10.1 Northbound MCP | Another agent or an IDE assistant needs to call platform capabilities | WP-8.3 |
| WP-10.2 Kubernetes | The first shared (non-laptop) environment is being built | WP-7.4 |
| WP-10.3 Langfuse | Prompt or model work needs side-by-side comparison and annotation | WP-7.1 |
| WP-10.4 Token exchange and subject status | A downstream system accepts only identity-provider tokens, or R3 workflows run for days | WP-5.4, WP-5.2 |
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
| `aep/tests/integration/test_mcp_server.py` | Below |

### Specification

- **`tools/list`** returns exactly what `GET /v1/capabilities` returns for the caller, filtered to routable
  capabilities of tier R0–R1 with no side effect. Tool name = the capability id with dots as double
  underscores; description and input schema from the capability manifest.
- **`tools/call`** builds a `POST /v1/requests` equivalent with `invoke` and `channel = "mcp"` and runs it
  through `RequestService` — the same routing, policy, budgets, guards and audit. The structured result is the
  capability output; citations and warnings ride along.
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
`test_unauthenticated_gets_metadata_pointer`; `test_pack_channel_rule_denies`; `test_rate_limit_and_budget_apply`;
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
**Read first.** 07 §5, §6, §8; 01 §7.2; 04 §4.5, §9.5.

### Deliverables

| Path | Content |
|---|---|
| `deploy/k8s/chart/` | Helm chart: `aep-api` and `aep-worker` Deployments, each with an OPA sidecar; migration Job (pre-upgrade hook); Services; HPA for the API; a KEDA `ScaledObject` for the worker on Temporal backlog; PodDisruptionBudgets; a default-deny NetworkPolicy plus the allowed flows of 07 §5; ServiceAccounts; ExternalSecret resources |
| `deploy/k8s/values-{staging,prod}.yaml` | Example values with no secrets |
| `deploy/k8s/opa/` | OPA configuration for signed bundle download and decision logging |
| `aep/src/aep/common/secrets.py` | `OpenBaoSecretResolver` |
| `.github/workflows/policy-bundle.yml` | Build, test, sign and push the policy bundle |
| `deploy/otel/collector-gateway.yaml` | Tail sampling (06 §2.5) |
| `docs/runbooks/deploy-and-rollback.md` | |

### Specification

- Pods run as non-root with a read-only root file system, drop all capabilities, and set resource requests and
  limits. Probes: liveness → `/v1/health/live`; readiness → `/v1/health/ready`; a startup probe sized for
  migrations to finish.
- The worker's termination grace period exceeds the longest tool timeout plus 30 seconds.
- Secrets arrive as mounted files; no secret appears in values files, environment variable literals or the
  chart.
- Images are referenced by digest; the chart refuses a tag without one.
- The policy bundle is built from `aep/policies` plus the policies of the packs to be active, signed, and
  verified by OPA before activation; the sidecar reports its revision, and readiness fails without a bundle.
- Migrations are expand-only within a release (07 §6.3) so the previous image keeps working during a roll-out.

### Tests

`helm lint`; `helm template` rendered and validated with `kubeconform` in CI; a policy test (Conftest or
`kube-score`) asserting non-root, read-only root, limits and digest-pinned images on every container;
`test_openbao_resolver` against a development-mode OpenBao container; an install into a `kind` cluster in CI
that reaches ready and serves T01.

### Acceptance

`helm install` into a local `kind` cluster with in-cluster Postgres, Keycloak and OPA → `GET /v1/health/ready`
is `200` → scenario T01 passes through the cluster's ingress.

### Out of scope

Provisioning the cluster and managed services (infrastructure code), multi-region, service mesh, the Keycloak,
Temporal and LiteLLM charts themselves (use their official ones; document the values).

---

## WP-10.3 — Langfuse for LLM engineering

**Goal.** Optional side-by-side prompt and model analysis, fed by trace fan-out, without touching platform code.
**Size.** S
**Read first.** 06 §5.2, §2.4; 07 §2.1 (the Langfuse row).

### Deliverables

| Path | Content |
|---|---|
| `deploy/compose/llmops.yml` | The Langfuse stack (web, worker, its own Postgres, ClickHouse, Redis, object storage) and an OpenTelemetry Collector, profile `llmops` |
| `deploy/otel/collector.yaml` | The two-pipeline configuration of 06 §5.2 |
| `Makefile` | `llmops-up`, `llmops-down` |
| `docs/runbooks/llmops.md` | Enabling content capture for one tenant; what Langfuse is and is not for |

### Specification

- With the profile on, `aep-api` and `aep-worker` export to the collector instead of straight to the tracing
  backend; the collector fans out. With it off, nothing changes.
- The pipeline feeding the general tracing backend strips the content attributes; only the Langfuse pipeline
  can carry them — and only for tenants whose settings allow capture.
- Validate the collector file with `otelcol-contrib validate` in CI. Pin every image by digest after pulling.
- Langfuse is not the audit trail and not the source of cost truth; the runbook says so.

### Tests

Collector configuration validates; with capture off, a request's trace in Langfuse has no message content;
with platform and tenant capture on, it has redacted content; the general backend has none in both cases.

### Acceptance

`make llmops-up`, send one request, find its trace in the Langfuse UI grouped under the conversation id and the
pseudonymous user reference.

### Out of scope

Langfuse prompt management as the source of prompts (prompts stay in the repository), datasets synchronisation,
enterprise features that need a licence.

---

## WP-10.4 — Token exchange and subject-status checks

**Goal.** A connector mode for downstream systems that accept only identity-provider tokens, and a check that a
user still exists before long-running work acts for them.
**Size.** M · **Use the stronger model.**
**Read first.** 04 §3.5–§3.6; [ADR-011](../decisions/ADR-011-identity-and-delegation.md); Keycloak 26.8
documentation for standard token exchange (RFC 8693) and the admin REST API.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/auth/token_exchange.py` | `exchange(subject_token, audience) -> ExchangedToken` |
| `aep/src/aep/tools/connector_auth.py` | Mode `token_exchange` |
| `aep/src/aep/auth/subject_status.py` | `SubjectStatus.is_active(tenant_id, subject_id)` through the admin API, cached 60 s |
| `aep/src/aep/orchestration/durable_context.py` | Call the status check before a task of tier R2 or above |
| `deploy/keycloak/aep-realm.json` | A confidential client `aep-exchange` permitted to exchange; a service account allowed to read user status |

### Specification

- **Token exchange** uses the user's access token as the subject token and is therefore available **only on
  the synchronous path**. A tool declaring it on a capability that can run durably fails validation.
  Constraints from 04 §3.6 apply: the requesting client is confidential and is in the subject token's audience;
  the result has no `act` claim, so the actor chain is recorded in audit instead. The exchanged token is cached
  per (subject, audience) until 30 seconds before expiry, never logged, never returned.
- No preview or experimental Keycloak feature is enabled.
- **Subject status.** A disabled or deleted user → the task fails closed with `policy.denied`, reason
  `subject.inactive`, and the workflow fails without the side effect. If the identity provider is unreachable:
  R3 tasks fail closed; R2 tasks proceed only if the last successful check is under 15 minutes old.
- Add reason codes `subject.inactive` and `authz.expired` to 02 §12.4.

### Tests

`test_exchange_roundtrip` (real Keycloak, e2e); `test_exchange_refused_on_durable_path` (validator and run
time); `test_exchanged_token_never_logged_or_returned`; `test_disabled_user_blocks_r3_task`;
`test_idp_outage_fails_r3_closed_and_allows_recent_r2`; `test_status_cached`.

### Acceptance

A test tool with `token_exchange` calls a stub that verifies a Keycloak-issued token for its own audience;
disabling `alice` in Keycloak makes her pending purchase-order workflow fail at the next task with
`subject.inactive`, with no order created.

### Out of scope

Delegation with an `act` claim (preview in Keycloak), cross-realm exchange, exchanging on behalf of a snapshot.

---

## WP-10.5 — Red-team suite and the event bus

Two small, unrelated pieces grouped because both are "before production" items.

### Part A — Red-team suite

**Goal.** A broad, regularly refreshed adversarial dataset that runs nightly against live profiles.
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
