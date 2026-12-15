# ADR-003 — Model gateway: LiteLLM proxy behind a port

**Status:** Accepted · 2026-12-06

## Context

The platform must be independent of any model provider, attribute usage to tenants, enforce budgets, and allow
provider fallback only where data policy permits. The existing API calls one provider directly with the OpenAI
client. In March 2026 two releases of the `litellm` Python package on PyPI were malicious; the project's
container images were not affected.

## Decision

- All model traffic goes through the **LiteLLM proxy** (open-source edition), run as its own service.
- Platform code depends only on the `ModelGateway` port and names a **model profile**, never a provider model.
  A profile is a row in `control.model_profiles` mapped to a LiteLLM model group of the same name.
- The platform talks to the proxy over HTTP with the `openai` client. **The `litellm` package is never
  installed in the platform.**
- One **virtual key per tenant**; the platform is the only client of the proxy. End users never reach it.
- **Fallback policy:** load balancing and failover *within* a profile are configured in the proxy, and every
  deployment in a profile must satisfy the same data policy. The platform falls back *across* profiles only to a
  profile's declared `fallback_profile`, which the registry requires to be equal or stricter. There is no
  automatic fallback to a looser profile, ever.
- Retries are the platform's decision; the proxy is configured with `num_retries: 0`.
- A profile change (new provider or model) requires a version bump and an evaluation run against the approved baseline.

## Alternatives

| Option | Why not |
|---|---|
| Direct provider SDKs behind the port | Re-implements keys, budgets, spend logs, routing and normalisation per provider |
| The `litellm` library in-process | Puts a large, fast-moving dependency with a recent compromise inside the process that holds database and signing credentials |
| A commercial or cloud-specific gateway | Lock-in; conflicts with the open-source preference |
| A proxy-level approach to end-user authentication | Token authentication is a paid LiteLLM feature; not needed when the platform is the only client |

## Consequences

- One more service to run, with its own database.
- Features that need a LiteLLM licence — token authentication, audit logs, secret-manager integration,
  per-team guardrails, tag budgets — are not relied on. The platform supplies audit, guardrails and secret
  handling itself.
- Cost is read from the gateway and reconciled nightly against its spend logs.
- A local stub (`mock-llm`) sits behind the proxy so the full path runs with no credentials.

## Security implications

Provider keys live only in the proxy's environment. The image is pinned by digest and its signature verified.
A profile's `allowed_classifications` and residency are checked before every call; a violation is a typed
refusal, not a quiet reroute.

## Revisit when

- A required provider feature cannot be expressed through the OpenAI-compatible surface.
- The proxy becomes a latency or availability bottleneck that horizontal scaling does not fix.
- Organisation-wide policy mandates a different gateway (the port makes the swap a single adapter).
