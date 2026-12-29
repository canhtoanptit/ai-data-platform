# ADR-024 — Tenant-scoped identity, two planes of administration, and isolation that is checked

**Status:** Accepted · 2026-12-25 · amends [ADR-005](./ADR-005-tenant-isolation.md),
[ADR-006](./ADR-006-policy-engine.md) and [ADR-011](./ADR-011-identity-and-delegation.md)

Review behind it: [deep dive 07](../deep-dives/07-identity-policy-and-tenant-isolation.md).

## Context

ADR-011 made the tenant a Keycloak Organization and the user the subject of every decision. ADR-006 put
authorization in a stateless policy engine fed from per-tenant role bindings. ADR-005 chose a shared database
with row-level security and defence at every layer. A review of the three against the identity provider's
current behaviour, agent platforms, control frameworks and published incidents found the model sound and
these gaps under it:

1. **Roles and attributes were realm-wide.** A member of two organizations carried the union of their roles,
   and the same `team`, into a token for either. The identity provider reports per-organization roles only
   inside the organization's own entry of the claim (version 26.7 and later); the platform read the
   realm-wide claim.
2. **Platform-wide powers were held inside a tenant.** `platform_admin` in any tenant could use the kill
   switch and the registry lifecycle, and administrative paths took a tenant id with no rule about whose.
3. **Grants had no ceiling, no second person and no guard against lock-out;** a pack's seeded binding could
   not be narrowed; security settings and the per-capability switch had no interface.
4. **A disabled user's durable work ran until its snapshot expired** (seven days), and nothing in the
   platform could stop one account.
5. **A machine caller's tenant rested on an untested assumption** about the identity provider.
6. **"Stronger separation by configuration" had no mechanism,** and a residency field decided nothing about
   where data is stored.
7. **A tenant could not be removed.**
8. **No check asked whether every tenant table was isolated,** and none ran against a deployed system.
9. **Decisions could not be replayed and access could not be reviewed.**
10. **Operator access to tenant data was unstated.**
11. **A tool's own credential for a third-party system, and the identity rule for a channel, were silent.**

## Decision

**Identity**

1. Roles, groups and attributes are read **only from the entry of the resolved tenant in the organization
   claim**: `organization[<tenant>].realm_access.roles` and `.groups`. Attributes such as `team` are derived
   from the caller's groups in that organization by prefix (`AEP_AUTH_GROUP_ATTRIBUTES`): exactly one group
   under the prefix, or no value. Realm-wide role and attribute claims are neither read nor issued for people.
   `AEP_AUTH_ROLES_SOURCE=claim` exists for an identity provider whose tokens are already scoped to one tenant.
2. A user token is accepted only from a client in `AEP_AUTH_ALLOWED_CLIENTS`. Which list a token's client
   is on — that one, or the registry of service clients — decides whether the caller is a person or a
   machine; the shape of the token does not, and a client is on one list only.
3. A machine caller is a **registered service client** (`control.service_clients`): one client, one tenant.
   Its tenant comes from that registry; an organization claim, if present, must agree. It carries the
   principal `service:<client id>` and may hold no administrative permission beyond five: submitting a
   release and reading its state (of use only to a pipeline of the operator tenant), writing to a knowledge
   source, reading audit events and locking a subject. It is never an operator acting on another tenant.
4. The platform keeps a **subject record** (`runtime.subjects`: who was seen, with which roles, when) and
   **subject locks** (`control.subject_locks`). A lock is checked on every request (30-second cache) and,
   read directly with no cache, before every durable task; it needs nothing from the identity provider. The
   locker cannot be the unlocker, and nobody locks or unlocks themselves.
5. Before a durable task, in order: the tenant is active; the subject is not locked; the authorization
   window is open; roles and groups are the snapshot's **intersected with the latest seen** where the subject
   was seen after the snapshot, and attributes are the latest seen; permissions are re-resolved from current
   bindings. Reason codes `tenant.suspended`, `subject.locked`, `authz.expired` are produced by the platform.
6. A tool that reaches a third-party system with its own credential must state a `sharedAccessBasis`
   (validation rule SF31). A tool that needs the caller's identity and has none fails; there is no fallback
   credential. A channel adapter must present a token from the user's own sign-in — recorded as a rule for
   the adapters that are not yet built.

**Administration**

7. **Two planes.** Operator permissions (`platform.registry.*`, `platform.killswitch`,
   `platform.tenants.manage`) take effect only for subjects of `AEP_OPERATOR_TENANT`: the resolver drops them
   elsewhere, the binding interface refuses them elsewhere, and policy denies an operator action from
   elsewhere (`scope.operator_only`). Tenant administration is split into `platform.tenant.admin` (settings,
   switches) and `platform.access.admin` (bindings, locks, reviews).
8. A tenant id in an administrative path must be the caller's own unless the caller is an operator.
   **An operator decides what a tenant can reach; a tenant can always reduce it**: enabling a pack for a
   tenant is the operator's act (this changes one sentence of [ADR-010](./ADR-010-pack-trust.md)); disabling
   it, switching a capability off and suppressing a seeded binding are the tenant's.
9. An administrative write by a person needs a sign-in no older than `AEP_ADMIN_MAX_AUTH_AGE_S` (900).
10. **Grants have a ceiling**: permissions of packs enabled for the tenant, and tenant-plane platform
    permissions. **Sensitive** permissions — platform permissions, clearances, wildcards, those a pack marks,
    and those the platform computes as gating a tier R3 or `restricted` capability — cannot be bound to a
    broad principal. The last administrator cannot be removed, counted as a person the platform has seen
    and not as a binding or a machine. A lock is never refused — the leaver process must be able to lock
    anyone — and one that leaves a tenant with no administrator is reported to the operator, who can always
    unlock. Every binding a tenant did not write itself — a pack's default, a provisioning
    binding — can be suppressed by that tenant. Changes are made against a version.
11. **Two people to open, one to stop.** A sensitive grant and a loosening of a security setting are held
    (`control.admin_changes`) until a different administrator, or an operator, confirms. Removal, suppression,
    tightening, a lock and a switch-off take effect at once. The same holds for what an operator does to a
    tenant: enabling a pack whose defaults grant a sensitive permission waits for the tenant's access
    administrator or a second operator, and a purge waits for a second operator. Sensitivity is decided
    when a binding is made: a release that later makes a bound permission sensitive does not suspend the
    binding — it is recorded in the tenant's trail and heads the access report until someone acts on it.

**Evidence**

12. The input of every decision is stored for `AEP_POLICY_INPUT_RETENTION_DAYS` (30). `aep policies replay`
    evaluates a candidate bundle over stored inputs and reports changed decisions; a bundle is released with
    that report.
13. `aep access report`, `aep access explain` and a recorded review (`access.review_attested`).

**Isolation**

14. **A cell** is one complete deployment in one region; a tenant lives in one. Stronger separation is a
    cell of one's own. A tenant's residency must be `any` or the cell's region, enforced at provisioning.
    ADR-005's "silo selected in configuration" is withdrawn.
15. **A tenant has a life**: `provisioning → active ⇄ suspended → offboarding → purged`. Provisioning is a
    checklist and the only way to a first `active`; offboarding exports and waits; a purge is asked for by
    one signed-in operator and confirmed by another before the command that deletes will run. That command
    uses a database role of its own (`aep_purge`), held by no running service, which row security admits
    only to the tenant being removed and only while that tenant's row says it is offboarding, past its
    grace period and authorised — so the role's credential alone deletes nothing; it works from a maintained list of stores (`TENANT_DATA_MAP`), returns a
    report that says what it could not delete, and leaves a tombstone so the id is never reused.
16. **Isolation is checked on the running system**: `aep isolation audit` (from the catalogue — every policy
    on a tenant table, and the memberships of the request-path roles, not only their own attributes) and
    `aep isolation check` (two canary tenants), daily, after each deployment and for each new tenant; a
    failure pages, a check that has stopped running is noticed, and a table the row check could not
    exercise is reported as such. Cached values carry their owner and are discarded when it does not match
    their key.
17. **Operators administer tenants and do not read them.** Cross-tenant database roles and the command line
    are for jobs; a person uses them under stated conditions, and opening access to a tenant's data is
    recorded in that tenant's audit trail (`operator.access`).
18. A tenant has a ceiling on concurrent durable workflows; request-path database statements have a timeout.

## Alternatives

| Option | Why not |
|---|---|
| Keep the realm-wide roles claim and forbid membership of two organizations | The identity provider has no such setting; the platform sees one organization per token and cannot know |
| A realm per tenant as the default | Roles become per-tenant by construction at the price of a realm's configuration per tenant; kept as an option |
| Role assignments held in the platform | A second directory and a joiner-mover-leaver process to build |
| A subject-status call to the identity provider before every durable step | Couples every workflow to an administrative interface and misses role changes; a job that turns "disabled" into a lock replaces it (WP-10.4) |
| Storing users' refresh tokens for durable work | Long-lived user credentials at rest |
| A separate realm for operators | Compatible, not required: the operator tenant can be the only organization of its own realm |
| A second person for every administrative change | A confirmation asked for everything is given unread |
| "An administrator may grant only what they hold" | A tenant's access administrator should hold no business permission |
| Cedar in place of Rego | Its analysis is valuable; it has no obligations. Replay gives the practical half of the benefit |
| A database or schema per tenant selected at run time | Leaves the workflow engine, cache, gateway, provider cache, semantic layer and signing key shared |
| A vault of per-user delegated credentials for third-party systems | The mainstream direction and a design of its own; a bulk target when built badly. Until then, the stated basis |
| A per-tenant encryption key in a shared database | Covers part of where the data is; real in a single-tenant cell, as a storage feature |

## Consequences

- The realm changes shape: roles are assigned to an organization's groups and reported inside its entry; no
  role or attribute claim at the top of a person's token. Anything that verified user tokens directly — the
  collections API — reads the same place.
- A deployment must name an operator tenant — the setting has no default outside development, so one that
  forgets does not start — and register every machine caller.
- A tenant needs two people who can administer it, or relies on an operator as the second. The platform
  cannot verify that at provisioning; the tenant's first access report shows it.
- A sixth database role (`aep_purge`) and a connection setting that no running service is given.
- The engine's decision log is masked of who the subject was, so the thirty-day limit on stored inputs is
  not undone by a log pipeline.
- Four tables and a handful of columns are added to the first migration; no migration is added.
- `runtime.policy_decisions` grows by one JSON document per decision for thirty days.
- The platform holds a record of who it has seen, with roles — personal data with its own retention and
  erasure.
- Four work packages are added (WP-1.5, WP-7.6, WP-7.7, WP-7.8) and three runbooks.
- A tenant that needs another region or stronger separation costs a deployment.

## Security implications

- The cross-tenant role and attribute leak is closed at the point where identity enters, and one end-to-end
  scenario (T23) proves it against the real identity provider.
- The identity provider's own administrators can still change groups and mappers; they are operators in
  everything but name and must be governed as such.
- The lock is a new power: an administrator can stop any account of their tenant. It is audited, and
  reversible only by someone else.
- Stored decision inputs contain subject ids, roles and declared policy arguments. They are tenant-scoped,
  never content, and expire.
- Residual, accepted in a shared cell and stated: the provider-side prompt cache scope, the gateway as a
  single holder of provider credentials, the transaction token's signing key as a single issuer key, and a
  third-party system reached with a shared credential.
- The transaction token is not sender-constrained. It never leaves the trust domain; production restricts
  who can reach its audiences and runs mutual TLS between them.

*Note, 2026-12-25 (review of the whole design).* Reading the seven reviews together showed the collections
pack's sensitive permission — the right to see a customer's name — controlling nothing: the semantic layer
and the collections API decided by the role names in the downstream token. A permission that is granted
with a second person and reviewed each quarter must be the thing that opens the data. A tool that calls
with a transaction token may therefore declare which downstream group each of its pack's permissions
stands for, and the token then carries those groups in place of the caller's roles (02 §18; 08 §5). Two
things follow: the tenant's role bindings, not its directory's role names, decide what a caller reaches
downstream; and a pack no longer depends on a tenant having roles called what the pack's author called
them. A system that people also reach directly — the collections dashboard — still decides by the
identity provider's roles on that path, and its owner keeps the two in step.

Also settled then: an approver reads the approval they must decide (the policy had left that to the
requester and auditors only); unattended work is an ordinary request from a registered machine, and a
scheduler owned by the platform is left for later (05 §2.4); an emergency stop on one item is lifted
through an endpoint of its own, by someone other than the person who set it (02 §6).

## Revisit when

- The identity provider ships roles that belong to an organization (tracked upstream), a supported
  Shared Signals transmitter, or an organization claim for service accounts.
- A use case needs a third-party system to authorise on the user: build delegated credentials.
- A tenant needs an administrator of one pack or one source: scope on a binding.
- Tenants in one cell need provider-side cache separation.
- A knowledge source has permissions that are a graph (ADR-006).
- The cross-application identity grant or transaction tokens become RFCs and the identity provider
  implements the issuing side.
