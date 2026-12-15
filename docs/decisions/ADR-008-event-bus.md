# ADR-008 — Event bus adoption threshold

**Status:** Accepted · 2026-12-06

## Context

The specification asks for an API-first, event-ready design that does not require Kafka for simple
request/response flows. Events are needed for progress streaming to clients, audit export, and — later —
event-driven capabilities.

## Decision

- **Now:** a transactional **outbox** table (`runtime.outbox`). An event is inserted in the same transaction as
  the state change it describes. A relay loop in the worker publishes unpublished rows in order.
- **In-process consumers** in the first release: the server-sent-events endpoint (reads the outbox by request
  id) and the audit exporter.
- **One envelope** (`EventEnvelope`, CloudEvents-shaped) for every event, so a bus can be attached without
  changing producers.
- An `EventBus` port with a no-op/Postgres adapter now; a Kafka-compatible adapter when a threshold below is met.

**Adopt a bus when any of these holds:**

1. More than two independent consumer systems need the same events.
2. Sustained event volume above about 200 per second, or relay lag above 5 seconds at p95.
3. A domain pack needs to *react* to enterprise events (order shipped, sensor alarm) rather than be called.
4. Events must be replayable by consumers for longer than outbox retention (7 days).

## Alternatives

| Option | Why not now |
|---|---|
| Kafka from day one | Significant operational cost for no current consumer |
| Publish directly from request handlers | Dual-write problem: state committed but event lost, or the reverse |
| Postgres `LISTEN/NOTIFY` only | No durability, payload limit, lost on disconnect; acceptable only as a wake-up signal for the relay |
| Temporal signals as the event mechanism | Couples all consumers to the workflow engine |

## Consequences

- Events are at-least-once and ordered per tenant; consumers must be idempotent on `event_id`.
- The outbox adds one insert per state change and needs a retention sweep.
- Adding Kafka later is an adapter and a deployment, not a redesign.

## Security implications

Events carry identifiers and statuses, not content. Tenant id is in every envelope; a future bus uses per-tenant
keys or topics and consumer authorization. Audit export does not depend on the bus being healthy — the audit
table is the source of truth.

## Revisit when

Any threshold above is met, or an enterprise-wide event backbone already exists and integration with it is required.
