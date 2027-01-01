# ADR-027 — The platform and its use cases are apart: at run time, in the repository, and in delivery

**Status:** Accepted · 2027-01-01 (revised after two independent reviews, round 2) · amends [ADR-014](./ADR-014-repository-layout.md) (which carries a note) · builds on
[ADR-010](./ADR-010-pack-trust.md)

Review behind it: [deep dive 10](../deep-dives/10-platform-and-use-cases-apart.md).

## Context

The platform was separate from what is built on it in code only: `aep/` imports no pack, and a pack imports only
`aep.sdk`, both as import contracts. Everything else was shared:

1. **The runtime.** The platform's local stack was `deploy/compose/aep.yml` merged over the root
   `docker-compose.yml`, which belongs to an older demonstration data application in the same repository (`api/`, `web/`,
   `cube/`, `airflow/`, `anz_banking/`, `snowflake/`). The platform's databases (`aep`, `aep_test`, `keycloak`,
   `litellm`) lived in that application's Postgres container and volume, and one `.env` fed both.
2. **The first use case.** M9 planned `domain_packs/collections_pack/` inside the platform's tree, autoloaded
   by the platform's compose file, tested by the platform's suite, calling `api:8000` and `cube:4000` on the shared network.
3. **The SDK.** `aep.sdk` is a sub-package of the platform's one distribution, so a pack's own environment needed
   the platform's web framework, ORM and database driver.
4. **Delivery.** The way a pack reaches production — a bundle submitted through the registry, validated, evaluated,
   reviewed, activated (08 §9, WP-8.1) — was never the way a use case reached development, and two steps of it
   (the candidate evaluation and the containment check) were commands run inside the deployment.

## Decision

1. **The platform's runtime stands alone** (WP-4.6). `deploy/compose/aep.yml` is a compose project of its own
   (`name: aep`) with its own Postgres service (the same image line and digest) and volume, started alone with
   `--project-directory .`. Host port 5440, on loopback; the platform's Postgres variables are `AEP_PG_*`, so the shared `.env` cannot collide. Every
   other host port is unchanged and none collides with the demonstration application's. `make aep-up`, `aep-down`, `aep-reset-identity` and the
   test targets, the settings defaults, `.env.example` and CI use it alone. The demonstration application's compose
   file and make targets (`stack-up`, `stack-down`, `local-*`, `pipeline-*`) are not changed and are not a prerequisite of anything of the platform's.
   The databases in the old Postgres are left; a runbook says how to move over and how to remove them by hand. Plan rule 7a holds: the new home starts empty and
   is seeded; no shared data is reset.
2. **A use case is not part of the platform's tree** and is delivered as any third party's would be. The collections use case moves to
   `usecases/collections/` (its pack in `pack/`, a compose fragment for the systems it needs, its tests, its pipeline). `domain_packs/`
   keeps only `sample_pack`, the platform's own conformance sample and the only pack the platform's compose autoloads. The pack id
   `collections_pack` does not change; the directory does.
3. **A use case reaches a platform as a release**: a deterministic bundle, submitted through `POST /v1/registry/releases`, validated, evaluated, reviewed
   and activated. Three endpoints that the path lacked are **accepted** and added to WP-8.1 — `POST /v1/registry/releases/{release_id}/evaluations`, `…/containment-checks` and `GET …/checks` — outside `/v1/admin`, so that a pipeline's service identity can call them (they generate or read evidence; they decide nothing). Rules (02 §6):
   the registry is the deployment's, not a tenant's, so the caller is a subject of the operator tenant holding `platform.registry.submit` — **a use case team's pipeline is a service client registered in the operator tenant with that one permission, by the platform's operator; that is what "delivered like a third party's" costs the platform team: one registration per use case team**; a start is allowed only for a release waiting for its evidence or its review, else `409 conflict.state`;
   one run in flight per release and kind, and one containment run in the deployment; `mock` costs no model call, `live` needs a second permission (`platform.registry.evaluate_live`) and is charged to the evaluation budget, at most `AEP_RELEASE_CHECK_STARTS_PER_DAY` (default 10) starts per release and kind per day; activation reads, per suite, the latest completed run for the release's content hash, and the review bundle lists every run with who started it.
   **A release does not carry two things**: a pack's **policy** (its Rego reaches the policy engine through the deployment's bundle build, `aep policies build --pack`, `AEP_EXTRA_PACK_DIRS` locally and the operator's pipeline in production; activation checks the hash is in the running bundle) and its **Python code** (through the platform image, from a wheel whose hash the image build pins, 08 §10.1). A release alone delivers a pack whose policy and code the deployment already holds; a change to either is an operator's change first.
   The author's day-to-day loops are three — inner (seconds, no platform), try it (about a minute, development only, skips no check) and deliver (the real path) — in deep dive 10 §3.3.
4. **A use case's systems are reached over the network by the names its manifest lists**, which the operator admits in two settings
   (`AEP_INTERNAL_HOSTS`: the host may be called; `AEP_FIRST_PARTY_HOSTS`: the host may be sent the platform's transaction token — admit it only when the system behind it verifies the token). Both are passed into the containers by the compose file. Locally the platform declares a network `aep-usecases` and attaches `aep-api` and `keycloak` (and the worker) to it and nothing else; a use case's fragment
   joins it as an external network, with aliases that carry the use case's name (`collections-api`, `collections-cube`). The use case's services verify platform tokens
   from the platform's published key set and the identity provider's.
5. **The SDK is built as its own wheel**, `aep-sdk`, from the same source tree (`aep/src/aep/sdk/`): no code moves, the platform's wheel is unchanged, and a use case's environment needs only the SDK.
   The bundle builder moves into `aep.sdk`. Two wheels with the same files must not be installed into one environment: **a guard, not the documentation, stops it** — `aep.sdk.__init__` checks at import, with `importlib.metadata`, that the platform's distribution and `aep-sdk` are not both installed and raises `ImportError` naming both and what to uninstall — and a test states the SDK's files are a subset of the platform's. The clean split —
   the SDK as its own source tree and `aep` a namespace package — is done when the repositories are split.
6. **Separate repositories are the end state**, not a work package. They need: the SDK stable through at least one full use case; the namespace split of point 5 done; an index that serves
   `aep-sdk`, `aep-client` and `aepctl`; the interface description released as an artifact; and a second use case team that asks for it.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keep the merge and move only the use case | The platform still cannot start, test or be deleted without the other application, and the `.env` collision stays |
| Compose `include:` of the root file | Declares the dependency the decision removes |
| A shared Postgres as a third project both join | A third thing to start first for two stacks that need nothing from each other; the platform's superuser would then be a superuser of the other application's data |
| Rename the demonstration application's variables | Changes what this decision leaves alone |
| Keep the use case in the platform's tree and autoload it | Development and production differ in the steps a use case team must get right |
| Mount the pack into the platform's container from the use case's compose | The same, with one more path to keep in step |
| Separate repositories now | The SDK is not stable; the split's cost is paid before it buys anything |
| SDK as a PEP 420 namespace split now | Right end state; the platform's `aep/__init__.py` and `__version__` change and the import-linter and type-checker views of a namespace root must be re-checked, for a need that is not yet there |
| Rename the SDK's import to `aep_sdk` | Every pack and the rule "imports only `aep.sdk`" change at once |
| The platform joins each use case's network | The platform would have to know its use cases |
| Publish the use case's ports on the host and call `host.docker.internal` | Host-dependent, and the manifest's host names would be a development-only spelling |

## Consequences

- One new work package, WP-4.6, the last of M4 (so the M4 exit check runs on the new runtime); seventy-five work packages in all with WP-8.4 and WP-8.5 of
  [ADR-028](./ADR-028-interface-description-clients-and-command-line.md).
- A developer who has the old layout runs `make aep-legacy-stop` and `make aep-up` once. Nothing is restored; the seed refills the database.
- `cube`, the `cube_reader` role and the marts grant leave the platform's compose and init script for the use case's fragment and setup (WP-9.1).
- M9's work packages change their paths, commands and tests; WP-9.3 depends on WP-8.4 and WP-8.5 and on nothing of WP-11.1, because a submitter reads its release's evidence from the registry (`GET …/checks`).
- One registration per use case team in the operator tenant (point 3).
- A new top-level `usecases/` and a second workflow, `collections.yml`. `domain_packs/` holds one pack.
- The platform's CI no longer runs a use case's tests, and a use case's failures no longer block the platform.
- Three endpoints and their tests are added to WP-8.1.

## Security implications

The shared network is a convenience of the local stack, **not a control**. True statements only: a container on `aep-usecases` reaches **every port** of `aep-api` and of `keycloak` — the identity provider's administration console, with the development bootstrap password, included; any compose project on the host may join a network by its name; two fragments can claim one alias, and the platform would then send a transaction token to whichever answers (so an alias carries the use case's name, and the fragment's own test asserts who answers it); and use cases on the network reach each other. Postgres, OPA, the model gateway and Valkey are on the platform's own network only, which is a layout and not a boundary. In production the reach between the platform and a use case's systems is the operator's network policy (07 §5), and what protects a use case's system is that it verifies the platform's token.

The admission of a use case's hosts stays the operator's, in two settings with two meanings: `AEP_INTERNAL_HOSTS` says a host may be called, `AEP_FIRST_PARTY_HOSTS` says it may be sent the transaction token that acts for a person. A host not admitted stays outside, with the rules of 02 §20.8. A use case can no longer be trusted because it is in the platform's tree: it arrives reviewed, with the evaluation and containment evidence activation requires; and a submitter's ability to start checks is bounded (operator tenant, a permission, states, one at a time, a daily limit, and a separate permission for live evaluation) and visible (every run is listed to the reviewer).
The platform's Postgres is bound to loopback. Splitting the variables removes the chance that a change made for the demonstration application (a password, a port) reaches the platform's database.

## Revisit when

- A second use case needs something from the platform's network that the key set and the identity provider's do not give.
- A use case needs Python tools often enough that "a platform release per change" is the bottleneck.
- The conditions of point 6 are met: split the repositories.
- Hatch or uv make building a wheel from a path outside the project root reliable, so that the copy step can go.
