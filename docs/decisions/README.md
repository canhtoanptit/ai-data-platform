# Architecture Decision Records

One file per decision. Each has the six sections the specification requires: context, decision, alternatives,
consequences, security implications, and revisit criteria.

A decision is changed by writing a new ADR that supersedes the old one — never by editing history. Implementers:
if a work package seems to need something an ADR rules out, stop and raise it; do not work around it.

| ADR | Decision | Spec §21 item |
|---|---|---|
| [001](./ADR-001-modular-monolith.md) | One codebase, one image, two processes (`aep-api`, `aep-worker`) | 1 |
| [002](./ADR-002-orchestration-engines.md) | A pure orchestration core with two engines; LangGraph only for bounded agent loops; Temporal for anything durable | 2 |
| [003](./ADR-003-model-gateway.md) | LiteLLM proxy behind a `ModelGateway` port; fallbacks only within an equal-or-stricter data policy | 3 |
| [004](./ADR-004-manifest-versioning.md) | Kubernetes-style manifests, semantic versions, contract hashes | 4 |
| [005](./ADR-005-tenant-isolation.md) | Shared database with forced row-level security plus explicit tenant arguments at every layer | 5 |
| [006](./ADR-006-policy-engine.md) | Open Policy Agent, stateless decisions, pack rules that can only deny | 6 |
| [007](./ADR-007-knowledge-provider.md) | pgvector with full-text hybrid retrieval behind a `KnowledgeProvider` port | 7 |
| [008](./ADR-008-event-bus.md) | Transactional outbox now; an event bus when stated thresholds are crossed | 8 |
| [009](./ADR-009-retention.md) | Short retention for content, long retention for accountability records | 9 |
| [010](./ADR-010-pack-trust.md) | Two trust tiers, signed bundles, a reviewed lifecycle | 10 |
| [011](./ADR-011-identity-and-delegation.md) | Keycloak organizations as tenants; platform-issued transaction tokens for delegation | — |
| [012](./ADR-012-semantic-layer.md) | Agents query a semantic layer; no model-written SQL | — |
| [013](./ADR-013-observability.md) | OpenTelemetry first; audit separate from telemetry; Langfuse optional | — |
| [014](./ADR-014-repository-layout.md) | The platform lives in `aep/`; the package is `aep`, never `platform` | — |
| [015](./ADR-015-async-python.md) | Asynchronous Python end to end | — |
| [016](./ADR-016-one-execution-model.md) | Workflow manifests compile to the same plan the planner emits | — |
| [017](./ADR-017-mcp-posture.md) | MCP is an adapter, not the internal tool abstraction | — |
| [018](./ADR-018-understanding.md) | Intents are declared by description and examples; open entities are resolved from data; a governed review loop | — |
| [019](./ADR-019-semantic-query-service.md) | Analytics questions are served by a platform semantic query service over a curated model: values grounded in the caller's data, verified queries, arithmetic and dates done by the platform. Extends 012. | — |
| [020](./ADR-020-grounded-knowledge-answers.md) | Knowledge answers: every statement carries a quote the platform verified; a relevance gate calibrated per deployment; an English keyword index that agrees with its queries; documents pushed from source systems with permissions that can only narrow and have a maximum age. Extends 007. | — |
| [021](./ADR-021-multi-step-requests.md) | Multi-step requests: a message holding several requests is split and each part routed as the caller; what a model sequences only reads; plan arguments are traced to the request; the planner is opt-in per intent and can decline; agents detect repeats and end with an answer. Extends 016 and 002. | — |
| [022](./ADR-022-governed-actions.md) | Governed actions: the requester confirms what was understood; approvers are routed by argument, told, and must be present; a write that was sent and not answered is never called a failure; an undo needs no second approval; agents propose and cannot act | — |
| [023](./ADR-023-untrusted-content.md) | Untrusted content: the way out is computed from where a tool can connect; taint follows source trust and what was returned, is carried by conversations and contained only by a closed output; every text of a result is checked; detectors are sensors; each pack is tested with a hostile model | — |
| [024](./ADR-024-identity-administration-isolation.md) | Identity, administration and isolation: a role counts only in the tenant whose organization granted it; machines are registered to one tenant; the platform keeps a subject record and a lock; platform-wide actions belong to an operator tenant and a tenant's grants have a ceiling and, where they matter, a second person; decisions are stored to be replayed; stronger separation is a cell; a tenant has a life that ends in a reported purge; the separation is checked on the running system | — |
| [025](./ADR-025-quality-operating-model.md) | Quality: the use case's expert reviews a random sample of live answers inside the platform, under its access rules; failures have names the pack owns; a judging model is validated against the expert before it decides anything; gates say how sure they are and compare case by case; a quality objective per capability; content captured by reference only; an outside store is an engineering workbench and a deployment choice | — |
| [026](./ADR-026-one-console.md) | One console, the platform's own, over its public interface: a channel that adds no authority and keeps every token on its server; what a person decides is an endpoint under their own sign-in; a recent sign-in from one table; one renderer under a strict content security policy; other consoles linked, never embedded; a reviewer judges before they are shown what others concluded; the use case's owner reads the figures | — |
| [027](./ADR-027-platform-and-use-cases-apart.md) | The platform and its use cases are apart: the platform's runtime is a compose project of its own with its own Postgres; a use case lives outside the platform's tree (`usecases/`) and reaches a running platform as a release and its systems over a shared network by names the operator admits; `aep-sdk` is built as its own wheel; separate repositories are the end state | — |
| [028](./ADR-028-interface-description-clients-and-command-line.md) | The interface description is a committed, compatibility-checked contract; Python and TypeScript clients are generated, with a written layer for sign-in, idempotency, errors, pagination and the progress stream; `aepctl`, a client command line that signs a person in with the device grant and adds no authority, beside the operator's `aep`; the MCP server is built from the capability registry, not generated | — |

Status: 001–018 **Accepted** 2026-12-06; 019, 020 and 021 **Accepted** 2026-12-13; 022 **Accepted** 2026-12-15; 023 **Accepted** 2026-12-23; 024 **Accepted** 2026-12-25 (amends 005, 006 and 011, and one sentence of 010 — each carries a dated note); 025 **Accepted** 2026-12-25 (amends 013, which carries a dated note); 026 **Accepted** 2026-12-25 (amends 025, which carries a note; closes the revisit notes of 018 and 019); 027 and 028 **Accepted** 2027-01-01 (027 amends 014, which carries a note; 028 builds on 017 and 026).
