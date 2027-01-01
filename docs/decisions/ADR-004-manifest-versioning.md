# ADR-004 — Manifest schema and versioning

**Status:** Accepted · 2026-12-06

## Context

Capabilities, tools, agents, workflows and the rest must be registered declaratively, validated before use,
versioned, and evolvable without breaking in-flight work or other packs.

## Decision

- **Envelope:** `apiVersion: aep.platform/v1`, `kind`, `metadata` (`id`, `version`, `owner`, `title`,
  `description`, `tags`), `spec`. YAML with camelCase keys.
- **One JSON Schema per kind** in `aep/src/aep/schemas/manifests/` (package data, so the installed wheel carries them), generated from the Pydantic manifest models and
  committed, so packs can validate offline and reviewers can diff schema changes.
- **Identity** is `(kind, id, version)`. Ids are lower-case dotted names with one grammar for every kind.
- **Semantic versions.** Patch: wording. Minor: additive. Major: anything a caller or a pinned plan could break
  on — removed or renamed properties, new required inputs, changed permission, raised tier.
- **Contract hash:** SHA-256 over the canonical `spec` plus resolved schemas, stored per version. The validator
  compares a new version with the active one and rejects a breaking difference without a major bump.
- **One active version per item**, with deprecated versions still executable for plans that pinned them.
- **References** between manifests use `id@major`.
- **Storage:** one polymorphic table, `control.registry_item_versions`, with views per kind.

## Alternatives

| Option | Why not |
|---|---|
| Python-only registration (decorators) | Not reviewable as data; cannot be validated without executing pack code; excludes non-Python packs |
| A table per kind with foreign keys between them | More integrity in the database, much more migration churn each time a kind gains a field; cross-references are checked by the validator instead |
| Calendar or integer versions | Do not communicate compatibility |
| Several active versions at once per tenant | Useful for canaries, but multiplies routing and policy states; deferred |

## Consequences

- A manifest change is a reviewable diff and a deterministic validation result.
- The validator carries the weight of referential integrity; its rule set (08 §12) is part of the contract.
- Breaking the manifest format itself means a new `apiVersion` served alongside the old one.

## Security implications

Validation rejects unsafe shapes before anything is routable: free-form query arguments, side effects without
idempotency, agents with write access, pack policies that try to allow. The contract hash makes silent
contract changes impossible.

## Revisit when

- Tenant-pinned or percentage roll-outs of capability versions are needed.
- A second manifest consumer (for example an external catalogue) needs a published schema registry.
