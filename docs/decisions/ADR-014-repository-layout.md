# ADR-014 — Repository layout and package naming

**Status:** Accepted · 2026-12-06 · amended 2027-01-01 by [ADR-027](./ADR-027-platform-and-use-cases-apart.md) (see the note at the end)

## Context

The specification sketches a new repository with a package at `src/platform/`. This work extends an existing
repository that already contains `api/`, `web/`, `airflow/`, `anz_banking/`, `cube/` and `snowflake/`, each
with its own tooling. And `platform` is the name of a module in Python's standard library.

## Decision

- The platform lives in a new top-level directory **`aep/`**, a self-contained `uv` project like `api/`.
- The import package is **`aep`** (`aep/src/aep/`). **A package named `platform` must not be created**: it would
  shadow the standard-library module that many dependencies import, and fail in confusing ways.
- Domain packs live in **`domain_packs/<pack_id>/`**, outside `aep/`, each an importable package when it ships
  Python tools.
- Deployment configuration for adopted subsystems lives in **`deploy/`**.
- Design documents live in **`docs/`**.
- The existing `api/` stays where it is and becomes the *collections data API* — a domain service, not part of
  the platform. It does not import `aep`, and `aep` does not import it.

```
aep/                 the platform: pyproject.toml, src/aep/, migrations/, policies/, schemas/, tests/
domain_packs/        sample_pack/, collections_pack/
deploy/              compose/, postgres/, keycloak/, litellm/, otel/, grafana/, k8s/
docs/                platform/, usecases/, decisions/, implementation/, runbooks/
api/  web/  airflow/  anz_banking/  cube/  snowflake/     existing, changed only where a work package says so
```

Import rules enforced in CI: `aep` never imports a domain pack; a domain pack imports only `aep.sdk`; `api`
and `aep` never import each other.

## Alternatives

| Option | Why not |
|---|---|
| Grow `api/` into the platform | Mixes a domain read-service with the domain-agnostic runtime — the coupling the specification exists to prevent |
| A separate repository | Cleaner long term, but the first use case, its data and its portal are here; splitting now would slow every cross-cutting change. The layout keeps extraction easy. |
| Package named `platform` as in the sketch | Shadows the standard library |
| Packs inside `aep/src` | Makes "no core change to add a pack" impossible to check mechanically |

## Consequences

- Two Python projects with separate lock files (`api/`, `aep/`), as today's `api/` and root project already are.
- Pack Python is found through the path (`AEP_PACKS_DIR` on `PYTHONPATH`), not installed into the platform's
  environment.
- Extracting `aep/` and `domain_packs/` into their own repositories later is a move, not a refactor.

## Security implications

The import contracts are a security control as much as a design one: they are what keeps pack code away from
platform internals and keeps the domain API from acquiring platform credentials by accident.

## Revisit when

- A second team owns packs and needs its own release pipeline and repository.
- The platform is to be reused by another product.

## Note of 2027-01-01 (ADR-027)

What this record decided stands: `aep/`, the package `aep`, no package named `platform`, `deploy/`, `docs/`, and the import rules. Two lines of its layout
are superseded. **Use cases are not in `domain_packs/`**: that directory keeps only `sample_pack`, the platform's conformance sample; a use case lives in
`usecases/<name>/` (for the collections use case, its pack is `usecases/collections/pack/`, still the pack `collections_pack`) and reaches a platform as a release. And
the platform's local runtime is its own compose project, `deploy/compose/aep.yml`, no longer merged over the root `docker-compose.yml`. The revisit condition "a second team owns packs and needs
its own release pipeline and repository" is now the conditions listed in ADR-027 point 6. The layout as of ADR-027:

```
aep/                 the platform
console/             the console (ADR-026)
sdk/  clients/       the SDK wheel's build, and the generated clients and `aepctl` (ADR-028)
domain_packs/        sample_pack/ only
usecases/            collections/ (pack/, compose.yml, tests/), and any other use case
deploy/              compose/, postgres/, keycloak/, litellm/, otel/, grafana/, k8s/, console/
docs/                platform/, usecases/, decisions/, implementation/, runbooks/
api/  web/  airflow/  anz_banking/  cube/  snowflake/     the demonstration application; changed only where a work package says so
```
