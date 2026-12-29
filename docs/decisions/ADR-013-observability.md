# ADR-013 — Observability: OpenTelemetry first; audit separate; Langfuse optional

**Status:** Accepted · 2026-12-06

## Context

The platform must trace a request end to end, expose metrics attributable to tenant, capability and model
profile without leaking sensitive data, and keep a complete audit trail. The OpenTelemetry GenAI semantic
conventions are still in development and were renamed and relocated in November 2026. LLM-specific tools add
real value for prompt and model work but bring their own storage.

## Decision

1. **OpenTelemetry is the only instrumentation API** in platform code. Traces and metrics go by OTLP to a
   collector; backends are a deployment choice.
2. **Model, agent and tool spans are created by platform code**, not by auto-instrumentation libraries, using
   the GenAI conventions. Every convention name is a constant in one file.
3. **Dashboards and alerts are built on the platform's own `aep_*` metrics**, whose names the platform controls,
   not on GenAI convention metrics.
4. **Content capture is off by default.** It needs both a platform ceiling and a tenant setting, passes through
   redaction, and is stripped in the collector on the general tracing pipeline.
5. **Audit is not telemetry.** Audit events are written transactionally to an append-only, hash-chained table,
   never sampled, never dependent on the telemetry pipeline.
6. **Local backend:** `grafana/otel-lgtm` (development only). **Production:** Tempo, Loki and Mimir or a managed
   equivalent.
7. **Langfuse is optional**, fed by collector fan-out, used for prompt and model engineering. The platform works
   identically without it.
8. `tenant` is a metric label only while tenant count is in the low hundreds; beyond that, per-tenant questions
   are answered from `usage_daily`.

## Alternatives

| Option | Why not |
|---|---|
| An LLM observability product's SDK as the primary instrumentation | Vendor coupling in every module; audit and ops telemetry would still need a second path |
| Auto-instrumentation for LLM libraries | Attribute names and content capture outside the platform's control; and the platform calls a gateway, not provider SDKs |
| Audit derived from traces | Sampled, mutable, short-lived — the opposite of an audit trail |
| Langfuse mandatory | Four extra stateful services for every developer |
| A single-container LLM trace viewer under a source-available licence | Lighter, but the licence restricts offering it as a service and it lacks dataset and prompt management |

## Consequences

- When the GenAI conventions change again, the edit is one file and the optional dashboards.
- Two write paths (audit and telemetry) must both be maintained and tested.
- Without Langfuse there is no side-by-side prompt comparison UI; evaluation runs still give the numbers.

## Security implications

Traces are a common leak path for prompts and personal data. Default-off capture, redaction before
attribute-setting, collector-side stripping and pseudonymous subject references are layered so one mistake does
not expose content. Audit's hash chain makes tampering detectable; the single per-tenant lock that keeps it
linear is the known scaling limit — the path beyond it is batching with periodic anchoring to write-once storage.

*Note, 2026-12-25.* [ADR-025](./ADR-025-quality-operating-model.md) amends points 4 and 7. Content capture
gains a middle level, `reference`: a model call's exchange kept in the platform's own store, by reference,
for a tenant that opts in — content on spans stays confined to development and test. And the optional store
is no longer Langfuse specifically: it is an engineering workbench for development and staging, any of
Langfuse, Opik or MLflow behind the same OpenTelemetry contract, while production review and the record of
quality live in the platform. Points 1 to 3, 5, 6 and 8 stand.

## Revisit when

- The GenAI conventions reach stable status (then adopt convention metrics for portability).
- Audit volume makes one advisory lock per event a bottleneck.
- Tenant count exceeds a few hundred.
