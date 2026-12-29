# ADR-011 — Identity: Keycloak organizations as tenants; transaction tokens for delegation

**Status:** Accepted · 2026-12-06

## Context

The platform needs standards-based sign-in, a trustworthy tenant for every request, distinct identities for
users, agents and tools, and a way for downstream systems to authorise on the *user's* identity when an agent or
workflow calls them — including hours or days later, when the user's token has expired.

Facts about Keycloak 26.8 that constrain the choice: Organizations are generally available; standard token
exchange is supported but sets `azp` to the requesting client and adds **no `act` claim**, cannot impersonate,
and yields tokens no longer-lived than the subject token; delegation with `act` is a preview feature; resource
indicators, client-id metadata documents and cross-domain identity assertion are experimental.

## Decision

1. **Keycloak** is the identity provider; one realm per environment.
2. **A tenant is a Keycloak Organization.** `tenant_id` is the organization alias, taken only from the verified
   token's `organization` claim. Exactly one organization per token.
3. **Roles are coarse; permissions are resolved by the platform** from per-tenant role bindings.
4. **Agents and tools are identities in the actor chain**, not holders of user tokens. Policy evaluates the user
   as subject with the agent as actor; the result is the intersection of the two.
5. **Delegation to first-party services uses platform-issued transaction tokens**: short-lived (120 s),
   single-audience, RS256-signed JWTs carrying the user's subject, tenant, roles and attributes plus the acting
   agent and tool. They are minted only by the tool gateway after policy allows the call, verified downstream
   against the platform's published key set, and never leave the trust domain.
6. **Durable work** is authorised from a stored principal snapshot, re-evaluated against current policy and
   current role bindings before every task, until an explicit expiry.
7. **Nothing in the baseline depends on a preview or experimental Keycloak feature.** Keycloak token exchange is
   an optional connector mode for systems that insist on identity-provider tokens.

## Alternatives

| Option | Why not |
|---|---|
| Realm per tenant | Full isolation but one realm's worth of clients, keys and configuration per tenant; kept as an option for tenants that require it |
| A custom `tenant_id` user attribute | Works, but forgoes organization membership management, per-organization identity providers and domains |
| Forward the user's token to downstream services | Token passthrough: wrong audience, over-broad scope, breaks on the durable path |
| Keycloak token exchange for every downstream call | Needs the live user token (fails for durable work), a round-trip per tool call, and still gives no actor claim in the supported feature set |
| Tool service accounts with full read access | Confused deputy: downstream cannot tell users apart, so the platform becomes the only gate |
| Refresh tokens stored for durable work | Long-lived user credentials at rest inside the platform |

## Consequences

- The platform runs a small token service and must manage a signing key and its rotation.
- First-party services must trust a second issuer (the platform) for tool calls.
- A user disabled in the identity provider is not noticed by a running workflow until its authorization expiry;
  mitigated by a short default expiry and fresh approvals for high-impact steps.

## Security implications

The pattern is the one described by the IETF OAuth Transaction Tokens work: exchange an external token for a
short-lived internal one that carries identity and context through a call chain. Compromise of the signing key
would let an attacker mint tokens for first-party services, so the key is held in the secret store, mounted
read-only, rotated on a schedule, and its use is confined to one module.

*Note, 2026-12-25.* [ADR-024](./ADR-024-identity-administration-isolation.md) changes where a person's
roles are read. Realm roles are the same in every organization a user belongs to, so a role at the top of a
token says nothing about the tenant the request is for: roles, groups and attributes are now taken only from
the tenant's own entry of the organization claim, granted through that organization's groups. A machine
caller is registered to one tenant and gets its tenant from that registration. The platform keeps a record of
each subject and a lock it can set at once, which replaces the planned status call to the identity provider
before durable steps. A tool that reaches a third-party system with a credential of its own must state what
that credential can reach; delegated per-user credentials for such systems remain open.

## Revisit when

- Keycloak's delegation with `act` becomes a supported feature (it may replace the optional exchange mode).
- A workload-identity standard for agents is adopted across the estate.
- A downstream system cannot trust a second issuer.
