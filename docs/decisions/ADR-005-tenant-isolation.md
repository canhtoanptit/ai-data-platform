# ADR-005 — Tenant isolation

**Status:** Accepted · 2026-12-06

## Context

The platform serves many tenants. The specification requires that tenant A cannot reach tenant B's records,
cache entries, documents, task state or capabilities, and says to use row-level security where appropriate but
not as the only control.

## Decision

A **shared database, shared schema ("pool") model** with isolation enforced independently at every layer:

1. The tenant is derived only from the verified token.
2. `tenant_id` is a required field of `RequestContext` and a required argument of every repository method.
3. Every tenant-scoped table has a real `tenant_id` column and **forced row-level security** keyed on a
   transaction-local setting, which returns no rows when unset.
4. The request path uses a database role without `BYPASSRLS`. A separate bypass role exists only for named
   maintenance jobs.
5. Vector retrieval applies tenant and ACL predicates in the same statement as the similarity search.
6. Cache keys can only be built through a helper that requires the tenant.
7. One model-gateway key per tenant; the semantic layer receives the tenant in a signed token.
8. A foreign-tenant id and an unknown id are the same `404`.

A tenant that needs stronger separation gets a **silo**: its own database, model deployment or data source,
selected by tenant in configuration. No code changes — every interface already carries the tenant.

*Note, 2026-12-25.* [ADR-024](./ADR-024-identity-administration-isolation.md) withdraws the paragraph above:
no part of the design routed a tenant to its own database by configuration, and a database alone would not
separate the workers, the gateway, the cache or the signing key. Stronger separation, and a region, is a
**cell** — one complete deployment — and a tenant lives in one. ADR-024 also adds what this record lacked:
the separation is audited from the database's catalogue and attempted between two canary tenants every day,
cached values carry their owner, operators administer tenants without reading them, and a tenant has a
defined life from provisioning to a purge with a report.

## Alternatives

| Option | Why not as the default |
|---|---|
| Database per tenant | Strongest isolation, but connection and migration cost grows with tenants; kept as the silo option |
| Schema per tenant | Migration fan-out and catalogue bloat with little gain over row-level security |
| Application-level filtering only | One forgotten `WHERE` is a breach |
| Row-level security only | One mis-set session variable or one bypass role is a breach; and it does not cover caches, vectors or downstream services |

## Consequences

- Cheap to add a tenant; one migration for all.
- Every query pays a small row-level-security cost; every table needs a tenant-leading index.
- Noisy-neighbour effects are possible; mitigated by per-tenant rate limits and budgets.
- Cross-tenant analytics must use aggregates, never the request path.

## Security implications

Defence in depth: a bug must defeat the explicit filter *and* the row policy to leak. Tests prove each layer
separately (S04, S05, T13). The bypass role is the main residual risk; its callers are enumerated in a test.

## Revisit when

- A tenant has a contractual or regulatory requirement for physical separation (a cell of its own — ADR-024).
- One tenant's volume dominates and needs its own partitions or instance.
- Tenant count makes per-tenant metric labels or the shared connection pool impractical.
