# ADR-010 — Domain-pack trust, signing, review and deployment

**Status:** Accepted · 2026-12-06

## Context

Domain packs add capabilities without changing the platform. A pack may contain Python tools. Code that runs
inside the platform process has the platform's privileges, so "install a pack" is, for such packs, "run someone
else's code with database and signing credentials". The specification requires that a pack cannot weaken tenant
isolation, platform policy, audit or safety limits.

## Decision

**Two trust tiers**, granted by a platform administrator during review, never self-declared:

| Tier | Tools | Who |
|---|---|---|
| `trusted_in_process` | Python tools loaded into the platform process | First-party packs, code-reviewed, built into the platform image |
| `isolated_remote` (default) | Declarative HTTP tools and MCP tools only | Everything else. The platform never executes the pack's code. |

**Mechanical limits on what any pack can do:**

- Pack Python may import only `aep.sdk` and may not import networking or process modules; network access is
  only through the egress-restricted client it is handed.
- Pack policy can only deny or require approval.
- The validator enforces the safety rules in 08 §12 before a release can leave `draft`.

**Supply chain:**

- A release is a deterministic archive with a SHA-256 content hash.
- Outside development it must carry a cosign signature from an identity on the trusted-signer list.
- Lifecycle: `draft → validated → security_review → approved → active`, with separation of duties — the
  submitter cannot approve; activation needs evaluation gates to pass.
- Activation makes a pack available; a tenant administrator must still enable it per tenant.
  *Note, 2026-12-25:* [ADR-024](./ADR-024-identity-administration-isolation.md) makes enabling a pack for a
  tenant the operator's act — it connects the tenant to the pack's systems of record — and leaves disabling
  it, switching a capability off and suppressing a seeded binding to the tenant.
- A kill switch suspends a pack or any item in it within seconds.

## Alternatives

| Option | Why not |
|---|---|
| All packs in-process | One careless or malicious pack compromises every tenant |
| All packs out-of-process | Safest, but forces a service deployment for a twenty-line first-party tool and slows the first use cases |
| Sandboxed in-process execution (WebAssembly, restricted interpreters) | Python sandboxing in-process is not dependable; a separate process is the honest boundary |
| A marketplace with automatic installation | Review is the control; automation would remove it |

## Consequences

- First-party packs ship with the platform image; their release cadence is tied to image builds. (Manifest-only
  changes still go through the registry without an image build.)
- Third-party integrations run as their own services and need network identity and egress rules.
- Review is a human step with a checklist; it is the slowest part of onboarding, deliberately.

## Security implications

This ADR is the answer to agentic supply-chain risk for extensions: provenance (signature), review
(lifecycle), least privilege (tiers, SDK surface, egress), and fast revocation (suspension).

## Revisit when

- A partner must supply Python tools and cannot run a service — consider a per-pack worker process with its own
  credentials.
- Pack volume makes manual review a bottleneck — add automated checks, not fewer humans, for R2+ capabilities.
