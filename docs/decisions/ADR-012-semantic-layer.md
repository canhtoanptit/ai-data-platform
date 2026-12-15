# ADR-012 — Agents query a semantic layer; no model-written SQL

**Status:** Accepted · 2026-12-06

## Context

The existing "Ask AI" feature has a model write PostgreSQL, guards it with a parser, a read-only transaction and
a timeout, and runs it with the service's read access. That protects the warehouse from writes. It does not make
metric definitions consistent, and it cannot express per-user row or column rules. The specification forbids
unrestricted SQL and requires row- and column-level controls on query services. The repository already contains
Cube models.

## Decision

- Analytics capabilities reach business data through **Cube** (open-source core), not through SQL.
- The model's output is a **constrained query object** — measures, dimensions, filters, time range, order,
  limit — validated against a JSON Schema and against the members the caller is allowed to see.
- **Access rules live in Cube**: access policies on a governed view, evaluated from the caller's identity in the
  transaction token (groups from roles, `team`, `tenant_id`). Default-deny for callers in no policy group.
- Agents are exposed to **views**, never to raw cubes.
- The same row and column rules are mirrored in the collections API so the dashboard and the assistant agree.
- No dependency on Cube Cloud features (hosted MCP server, chat API, agents).
- The SQL path is retired once the semantic path meets the evaluation gate.

## Alternatives

| Option | Why not |
|---|---|
| Keep model-written SQL with stronger guards | Cannot fix definitional drift; per-user rules would need query rewriting that is fragile against arbitrary SQL |
| Database row-level security with a connection per user | Possible on Postgres, awkward on Snowflake at assistant concurrency; still leaves metric definitions to the model |
| dbt semantic layer / MetricFlow | Good model; the open-source serving story is weaker than Cube's API with built-in access policies |
| Fixed, hand-written API endpoints only | Safe but answers only anticipated questions |
| Model-written SQL against Cube's SQL API | Keeps free-form SQL as the interface; a JSON query is easier to validate and to explain to a user |

## Consequences

- "Cure rate" means one thing everywhere. New questions need a measure or dimension to exist — that is a
  feature: the modelling step is where definitions get reviewed.
- Questions outside the model get an honest "cannot answer from the available measures".
- Another service to run; pre-aggregations become the tuning lever for latency and warehouse cost.
- Three Cube behaviours are verified by test before the agent depends on them (use case 02 §4.3).

## Security implications

A prompt cannot widen access: the enforcement point is a different process that trusts only a signed token.
There is no SQL string for an injection to alter. Result sets are capped at 100 rows before reaching a model.

## Revisit when

- Evaluation shows a class of legitimate questions the query grammar cannot express.
- A second semantic layer is standardised organisation-wide (the tools are an adapter).
- Cube's access-policy behaviour in the open-source core changes.
