# ADR-006 — Policy engine: Open Policy Agent, stateless decisions, deny-only pack rules

**Status:** Accepted · 2026-12-06

## Context

Authorization must be decided outside prompts and outside scattered application code, combine role-based and
attribute-based rules, be testable, and let domain packs add rules without weakening platform rules.

## Decision

- **Open Policy Agent** (1.x, Rego v1) is the decision point, called over HTTP at one entry point,
  `data.aep.authz.decision`.
- **Stateless:** every dynamic fact — subject permissions, resource attributes, tenant settings, taint,
  approval — is in the decision input. The platform resolves permissions from `control.role_bindings` and passes
  them in. OPA holds rules, not data.
- **Input shape** follows the AuthZEN information model (subject, action, resource, context) so a different
  decision point could be substituted.
- **Decisions carry obligations** — most importantly "allowed once approved".
- **Pack policies** live in `aep.packs.<pack_id>` and may define only `deny` and `require_approval`. The
  baseline reads nothing else from a pack, and the pack validator rejects any other rule.
- **Fail closed:** an unreachable decision point is `503`, never an allow.
- **Distribution:** a mounted directory locally; signed bundles pulled by a sidecar in production. The bundle
  revision is recorded on every request and decision.
- Every decision is stored with a hash of its input; denials and approval obligations are also audit events.

## Alternatives

| Option | Why not |
|---|---|
| Authorization in application code | Not reviewable as policy; hard to test exhaustively; packs could not extend it safely |
| Cedar | Strong analysis tooling and a clear model, but a smaller ecosystem for bundles, sidecars and testing at the time of writing |
| OpenFGA or another relationship store | Excellent for deep relationship graphs; adds a stateful service and a synchronisation path. Not needed until a source with inherited permissions is onboarded |
| Cerbos | Friendly YAML policies; fewer primitives for obligation-style decisions |
| OPA with data pushed into it | Faster rule evaluation over large data, but introduces staleness and a sync pipeline; decisions stop being reproducible from the input alone |
| The identity provider's authorization services | Couples policy to the identity product; weaker test story |

## Consequences

- Policy changes are code-reviewed, unit-tested with `opa test`, and released as a versioned bundle.
- Each request makes several small HTTP calls to a local sidecar; the latency budget is 50 ms at p99.
- The decision input is the contract; adding a fact means changing the input builder and the contract document.
- Document-level access uses array-overlap ACLs in SQL, not OPA, because it must be a query predicate.

## Security implications

Separation of authority from the model is absolute: nothing a model emits reaches the decision except as the
resource being asked about. Pack rules cannot allow by construction. Decision logs give an independent record.

*Note, 2026-12-25.* [ADR-024](./ADR-024-identity-administration-isolation.md) keeps this engine and adds
what surrounds a decision: administration on two planes (platform-wide actions only from the operator
tenant), a ceiling and a second person on the grants that matter, the stored input of every decision for
thirty days so that a changed bundle is replayed over real traffic before release, and a report of who can
do what. It also records two facts about the engine that an operator must act on: bundle signatures are
verified only when the sidecar is configured to verify them, and the signing format changed between recent
releases.

## Revisit when

- A knowledge source or business object needs relationship-based permissions with inheritance (add OpenFGA
  behind the same port for that resource type).
- Policy evaluation needs data too large to pass in the input.
- AuthZEN-native decision points become the organisational standard.
