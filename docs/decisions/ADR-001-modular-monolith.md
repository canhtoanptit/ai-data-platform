# ADR-001 — Modular monolith, two processes

**Status:** Accepted · 2026-12-06

## Context

The platform has about twenty logical modules (intent, routing, planning, orchestration, tools, knowledge and
so on). The specification says to start with a modular monolith or a small number of services and not to split
every layer prematurely. The team is small, the request path crosses most modules, and the heaviest latency is
in model calls, not in module-to-module hops.

## Decision

One codebase (`aep/`), one container image, two processes:

- `aep-api` — the HTTP API and inline executions.
- `aep-worker` — Temporal workflows and activities, and background jobs.

Module boundaries are enforced in CI with import-linter layer contracts, so the code stays splittable.

Everything else the platform needs — identity, policy, model gateway, semantic layer, durable execution,
telemetry — is an adopted subsystem running as its own service.

## Alternatives

| Option | Why not |
|---|---|
| A service per module | Distributed transactions for registry + audit + outbox; many network hops on the request path; operational weight far beyond current need |
| One process | Long-running workflows and ingestion jobs would compete with request latency and complicate graceful shutdown |
| Serverless functions | Poor fit for streaming responses, connection pooling and Temporal workers |

## Consequences

- One deploy, one version, one transaction for state that must change together.
- A slow module affects its neighbours; mitigated by timeouts and budgets at each port.
- Splitting later is mechanical for any module whose port is already an interface (`ModelGateway`,
  `PolicyDecisionPoint`, `KnowledgeProvider`, `ExecutionEngine`).

## Security implications

In-process modules share memory, so a compromised dependency sees everything the process sees. Mitigations:
separate database roles limit what the request path can write; the policy engine and model gateway are separate
processes; domain-pack code is admitted in-process only at the trusted tier (ADR-010).

## Revisit when

- A module needs to scale or be released on a different cadence from the rest (likely first: knowledge ingestion).
- A regulatory boundary requires a module to run in a separate trust zone.
- Team size makes a single deployable a coordination bottleneck.
