# Deep dive 07 — Identity, policy and tenant isolation

Who a caller is, what they may do, who may change that, and how one tenant is kept apart from another. Every
earlier step rests on these three: an answer is "as the caller", a write is "approved by someone else", a
document is "readable by this role". This document compares the design with what identity providers, agent
platforms, policy engines, cloud guidance and published incidents say, lays out the alternatives for every
sub-step, and records what changed in the design as a result.

- **Reviewed:** 2026-12-25, against vendor documentation, project documentation and source, standards and
  drafts, control frameworks and incident reports (sources at the end).
- **Scope:** English only. From a token arriving to a decision being recorded: what is taken from a token,
  how a person, a machine and an agent are told apart, how identity reaches a downstream system, how
  permissions are granted and by whom, how a policy change is tested, what tenants share, how a tenant is
  created and removed, what an operator can see, and how any of it is known to hold. Approval of a write was
  deep dive 05; untrusted content was deep dive 06. This is the last step of the request flow to be reviewed.
- **Decision record:** [ADR-024](../decisions/ADR-024-identity-administration-isolation.md), amending
  [ADR-005](../decisions/ADR-005-tenant-isolation.md), [ADR-006](../decisions/ADR-006-policy-engine.md) and
  [ADR-011](../decisions/ADR-011-identity-and-delegation.md).
- **Authoritative design after this review:** [02 §2, §3.1, §3.2, §3.4, §4.2, §6, §12, §16.2, §17.3, §18, §19 and §21](../platform/02-contracts.md),
  [03 §1.2, §2.1, §3, §6, §12 and §13](../platform/03-data-model.md),
  [04 §1, §2, §3, §4.3, §4.7, §4.8, §5, §8 and §12](../platform/04-security-governance.md),
  [05 §2.1 and §6.4](../platform/05-runtime-design.md), [06 §8 and §8.3](../platform/06-observability-evaluation.md),
  [07 §1, §3.4, §5, §6.3, §7 and §8](../platform/07-deployment-operations.md),
  [08 §3, §4.2 and §12](../platform/08-domain-pack-sdk.md), [usecases/01 §1](../usecases/01-sample-pack.md),
  [usecases/02 §2, §4.5 and §9](../usecases/02-collections-pack.md).
- **Work packages affected:** WP-0.2, WP-0.3, WP-1.1, WP-1.2, WP-1.3, WP-2.1, WP-3.1, WP-5.2, WP-5.4, WP-7.1,
  WP-7.4, WP-8.2, WP-9.2, WP-9.3, WP-10.2, WP-10.4, and the new WP-1.5 (administration), WP-7.6 (access
  evidence), WP-7.7 (a tenant's life) and WP-7.8 (the isolation check).

---

## 1. Findings in brief

1. **The model was right; four things under it were not.** The user is the subject of every decision, an
   agent is an actor that can only narrow what its user may do, downstream systems get a short token for one
   audience, policy is outside the model, and isolation is layered. Every platform and draft standard
   reviewed here describes the same shape (§2). That stays. What follows are places where the shape rested
   on something that was not true, was not specified, or was not checked.
2. **A role granted in one tenant was valid in every tenant.** Roles came from a realm-wide claim. A person
   who belongs to two organizations — a consultant, a shared-services employee — carried the roles of both
   into a token for either, and each tenant's role bindings turned them into permissions. The same was true
   of `team`, the attribute the row-level rules key on. The identity provider has had the remedy since its
   version 26.7: roles assigned through groups that belong to one organization, reported inside that
   organization's entry of the claim. The platform read the wrong place.
3. **There was one administrator, and it was everyone's.** `platform_admin` was a role inside a tenant. It
   carried the kill switch and the registry lifecycle, which act on every tenant, and tenant administration,
   whose endpoints take a tenant id in the path with no rule saying it must be the caller's own. An
   administrator of one tenant could stop a capability for all of them.
4. **An administrator could grant anything, alone.** The role-bindings endpoint replaced a tenant's bindings
   wholesale. No ceiling on what could be granted, no second person for the grants that matter, no guard
   against removing the last administrator, no way to narrow a default a pack had seeded. The design put
   separation of duties on a pack release and none on the change that decides who may use it.
5. **Tenant administration was half specified.** Security settings introduced by the last two reviews —
   which sources a tenant trusts, whether tier R2 needs approval — had no endpoint and no audit event; the
   per-capability switch had a table and no way to set it.
6. **A leaver's work could run for seven days.** Durable work is authorised from a snapshot of roles. A user
   disabled in the identity provider was not noticed until the snapshot expired; a user who lost a role kept
   it for running work. The check was a hardening item. Nothing in the platform could stop one account at
   once, whatever the identity provider was doing.
7. **Machines had no defined tenant.** The design said a service account "is a member of exactly one
   organization". The identity provider's documentation does not say a client-credentials token carries the
   organization claim; whether it does was never tested. The rule telling a service token from a user's was
   wrong for this provider.
8. **"Stronger separation is a configuration choice" was a claim the design could not keep.** Nothing
   selects a database, a model deployment or a semantic layer per tenant, and a database alone would not
   separate the workflow engine, the cache, the gateway or the provider's own cache. A residency field on a
   tenant row decided nothing about where the row is stored.
9. **A tenant could be created and never removed.** A status value `offboarding` existed with no procedure
   behind it: no list of the stores a tenant's data is in, no export, no deletion, no statement of what
   cannot be deleted.
10. **Nothing checked that isolation held.** Each layer had a test written by hand. No test asked whether
    *every* table with a tenant column had its row policy, so the next table added without one would pass
    review. Nothing ran against the deployed system.
11. **A decision could not be replayed, and nobody could be shown who can do what.** Decisions were stored
    with a hash of their input, so a new policy could not be tried against last week's traffic. There was no
    report of who holds what for the periodic review every control framework asks for.
12. **Nothing said what an operator may see.** Two database roles read across tenants; one was described as
    for "human auditors". The conditions under which a person uses them were not written.
13. **Two exceptions were silent.** A tool that calls a third-party system with its own credential gives
    every user of the capability that credential's reach; nothing made an author say so. A channel adapter
    — Teams, Slack — is a later item, and the one rule it must not break was not recorded.

---

## 2. What leading platforms do

### 2.1 Who an agent acts as

| Platform | The agent's own identity | Whose rights | Notable detail |
|---|---|---|---|
| **Microsoft Entra Agent ID** (generally available; several parts in preview) | An agent identity under a blueprint that holds the credential | Two modes on one identity: *delegated* — "the human user is the token subject", the agent identified alongside — and *autonomous*; a third, an agent's own user account, "isn't the human user who signs in" | "Each access token has one subject and one audience." Conditional Access "only protects resources secured by Microsoft Entra ID … if an agent accesses resources using an API key, it bypasses" it. A refresh token "can be used for asynchronous scenarios and background processes" |
| **Okta and Auth0** | Agents registered "as first-class identities" | Per-user delegated tokens: an identity assertion exchanged for a token at the target (Cross App Access), or a token vault | Auth0 issues a token for a sensitive action "when the user approves the transaction" (asynchronous authorization). Okta's Cross App Access is the basis of the enterprise extension to MCP authorization |
| **Amazon Bedrock AgentCore** — Identity and Policy | A workload identity: agents "authenticate as themselves rather than impersonating users" | A token "that contains both workload identity and user identity information"; machine access with client credentials, user data through the user's own consent, held in a vault "accessed by the specific agent and user combination" | Policy "intercepts all agent traffic through … Gateways and evaluates each request against defined policies … before allowing tool access", in Cedar, with "default-deny and forbid-wins semantics" |
| **Google Cloud agent identity** | A SPIFFE identity and an IAM principal per agent | The agent for Google resources; a brokered user-delegated token for user data | Audit "records both the agent and the delegating user". Redeploying yields a new principal; "deleting an agent doesn't remove the IAM bindings" |
| **Databricks** | A service principal per app by default — "all users share its permissions" | On-behalf-of-user authorization is in public preview | Its documentation warns that a missing forwarded token "falls back to the Databricks service principal without raising" |
| **Snowflake Cortex Agents** | Agent identity recorded per session | *Delegated*: "the session belongs to the user"; *autonomous*: its own user | Row access and masking policies "are evaluated against those roles"; access history lists "the agent chain … from the nearest agent up to the top-level one" |
| **ServiceNow AI Agents** | *Dynamic user* (the default: the invoking user) or a dedicated *AI user* | "Role filtering restricts the roles that AI agents can inherit from the invoking user" | The subject of the most instructive incident of the year (§2.6) |
| **Salesforce Agentforce** | A dedicated agent user for service agents | Employee agents run in the signed-in user's context | From search summaries; the documentation pages could not be read |
| **Glean** | "By default, an agent acts as the person who runs it" | Or "scoped service credentials instead of borrowed user credentials", chosen per tool | States the trade-off plainly: with borrowed credentials "actions in audit logs appear as the person who triggered them" |

### 2.2 Standards and guidance

| Source | Says |
|---|---|
| **OAuth Transaction Tokens** (IETF draft 11, July 2026 — working-group consensus, not yet an RFC) | A short-lived token carrying identity and context through a call chain: "on the order of minutes or less"; context "expected to remain constant"; "exactly one logical" issuer per trust domain, which "should be selective in which workloads can successfully request" one. It must not be issued once the credential it was requested with has expired — which the durable path here does, on purpose (§3.6) |
| **RFC 8693** (token exchange) | Delegation keeps the actor's own identity in `act`. A consumer "MUST only consider the token's top-level claims and the party identified as the current actor"; earlier actors "are informational only" |
| **RFC 9700** (OAuth security practice, 2025) | Access tokens "SHOULD be audience-restricted"; servers "SHOULD use mechanisms for sender-constraining access tokens"; refresh tokens of public clients "MUST be sender-constrained or use refresh token rotation" |
| **MCP authorization** (specification of July 2026) | A protected server "acts as an OAuth 2.1 resource server", "MUST validate that access tokens were issued specifically for" it and "MUST NOT accept or transit any other tokens". An enterprise extension makes "the organization's IdP the authoritative decision-maker" |
| **IETF WIMSE, AI identity draft** (November 2026) | Agents are workloads with an identifier; static API keys are an antipattern; the delegating user is the subject; audit must "include the delegated subject"; transaction tokens "so that access tokens are not passed between microservices" |
| **OpenID** | AuthZEN Authorization API 1.0 is final (January 2026): subject, action, resource, context; a boolean decision — no standard field for an obligation. Shared Signals, CAEP and RISC are final (September 2025): events such as *session revoked* and *account disabled*, pushed to whoever relies on the identity |
| **OWASP agentic top ten (2026), ASI03** | "Per-action authorization: re-verify each privileged step with a centralized policy engine". One listed scenario is this design's durable path: a purchase completed "using an old token after the user's spending limit has been reduced" |
| **OWASP non-human identities top ten (2025)** | First on the list: improper offboarding. Also long-lived secrets, over-privilege, reuse of one identity, and people using a machine's identity |
| **NIST** | SP 800-53 AC-5 and AC-6: separation of duties; privileges reviewed periodically; privileged functions logged. A 2026 concept paper on identity and authorization for software and AI agents, towards a practice guide (the paper itself could not be read) |

### 2.3 Policy engines and their governance

| Topic | Finding |
|---|---|
| **Open Policy Agent** | Version 1.23 in December 2026, a graduated CNCF project. Its founders moved to Apple in 2025; the project's statement: "no changes to the project governance or licensing". Decision logs record the full input and the bundle revision, with a masking hook. Bundle signature verification happens only when configured, and its behaviour changed in two releases late in 2026 — pin the version and re-sign on upgrade |
| **Cedar** | A CNCF sandbox project since October 2025. Its distinguishing tool is analysis: whether one policy set permits anything another does not, with a counterexample. Rego cannot be analysed that way; the equivalent there is replaying recorded requests |
| **Amazon Bedrock AgentCore Policy** | The same pattern as this design — one deterministic checkpoint at the tool gateway, outside the agent's code — plus checks before deployment for policies that are "overly permissive, overly restrictive, or contain conditions that can never be satisfied" |
| **OpenFGA, SpiceDB** | Relationship-based: the right tool when permission follows a graph (folder to document, team to project) and for "list everything this user can see". They document the hazard of a stale answer after a revocation, and both pre- and post-filtering for retrieval |
| **Vendors** | The commercial control planes around these engines have been closing or changing hands (Aserto closed in 2025; reports on Styra and Oso are unconfirmed). The open-source cores are the stable part |
| **Testing a change** | Google's Policy Simulator "replays recorded access attempts from logs against the proposed allow policy" and "reports only the attempts whose result would change". AWS offers a check that a new policy grants no new access |
| **Explaining a decision** | Google's Policy Troubleshooter answers why one principal can or cannot reach one resource; OpenFGA has queries for who can reach an object |

### 2.4 Administration

| Practice | Where |
|---|---|
| Two levels: the operator of the platform, and the administrator of one tenant | Every multi-tenant platform reviewed; Entra's administrative units scope a delegated administrator to part of an organization |
| The highest role is held by at least two people, with multi-factor authentication, and not used for daily work | Snowflake's guidance for its account administrator |
| An administrator cannot grant more than a stated ceiling | Kubernetes: a role can be created or bound only by someone who holds all its permissions, or an explicit `escalate` or `bind` permission. AWS: a permissions boundary is "the maximum permissions that an identity-based policy can grant" |
| The last administrator cannot be removed | Entra |
| Elevation is requested, approved, time-bound | Entra Privileged Identity Management |
| Access-control administrators do not also run audit; privileges are reviewed on a schedule | NIST SP 800-53 AC-5, AC-6(7) |
| An operator has no standing access to a customer's content; access is requested with a reason, approved, time-limited, logged where the customer can see it | Microsoft Customer Lockbox (a request expires in twelve hours; access lasts at most four); Google Access Approval and Access Transparency |

### 2.5 Tenant isolation

| Topic | Finding |
|---|---|
| **AWS SaaS guidance** | "The fact that a tenant user is authenticated does not mean that your system has achieved isolation." Crossing the boundary "would represent a significant and potentially unrecoverable event" |
| **Azure multitenant guidance** | Stronger separation is a deployment: "single-tenant stamps … provide the highest level of isolation", and they are where a "target geopolitical region" is met. A noisy neighbour in shared resources "can't be completely avoided": quotas, throttling, per-tenant telemetry. A tenant's life has a deactivated state before removal; billing and audit records are kept when workload data is deleted |
| **PostgreSQL row security** | A table owner bypasses it unless forced; superusers and roles with `BYPASSRLS` always do; `TRUNCATE` and referential checks are outside it. Two fixed defects (2023 and 2024) applied the wrong policy when a query planned under one role ran under another — the lesson is to avoid switching roles inside a session and to stay patched |
| **pgvector** | Its own advice: "for tenant isolation, use list partitioning or separate tables"; for a filter with many values, iterative index scans |
| **Temporal** | One task queue with fairness keys is the recommended start; a namespace per tenant "only practical for a smaller number of high-value tenants" |
| **Cube** | With a row filter, tenants "share the data model, the database connections and the pre-aggregations"; "without `context_to_orchestrator_id`, all tenants share one query orchestrator"; and "if you need complete isolation between tenants, use a separate Cube deployment for each tenant" |
| **Model providers** | Prompt caches are separated per organization at both large providers, and per workspace on one provider's own API. Tenants behind one provider key share that scope. A 2025 study found cache sharing wider than documented at seven of the eight providers it could measure, visible in response times |
| **The model gateway** | It holds every tenant's provider credentials. Its own security log for 2026 lists an authentication bypass, an injection in key verification and a compromised release. A key per tenant is accounting; the gateway is one boundary |
| **Residency** | Microsoft's commitment for its assistant separates data at rest from where a model call is processed, and meets both with regional programmes — not with a field on a record |
| **The identity provider** (Keycloak 26.8) | Organizations supported since 26.0. A user can belong to several. Roles are realm-wide; since 26.6 an organization has its own groups, and since 26.7 a role assigned to such a group is reported "within the organization claim, organized per organization" — while the ordinary role claims "already include roles from all groups … regardless". Service accounts and organizations are not documented together. Sender-constrained tokens (DPoP) supported since 26.4. Event signalling (Shared Signals) is experimental and transmit-only; there is no built-in webhook |

### 2.6 Incidents

| Incident | What failed | Lesson for this design |
|---|---|---|
| **ServiceNow "BodySnatcher"** (CVE-2025-12420, disclosed January 2026) | A chat-channel integration shipped "the exact same secret across all" instances and linked accounts with nothing but an e-mail address; "attackers needed only a target's email address" to run agents as that user | A channel must present proof from the user's own sign-in. A user-as-subject model is exactly as strong as the step that says who the user is |
| **Microsoft Entra actor tokens** (CVE-2025-55241) | A legacy API "failed to properly validate the originating tenant" of a token minted elsewhere | Whoever accepts a token checks the tenant in it. An internal token service is a high-value issuer |
| **Storm-0558** (2023) | A stolen signing key forged tokens for other organizations | A signing key is a single point of total compromise: scope it, rotate it, check the token type per audience |
| **Asana's MCP server** (June 2025, from press reports) | A logic error in a new integration showed one organization's objects to another | The tenant check belongs in a layer a tool's author cannot get wrong |
| **A database assistant with a service-role key** (2025, a published demonstration) | An agent holding a credential that bypasses row security was steered by a support ticket into reading private tables | A bypass credential must be unreachable from any path a model drives |
| **A token theft at an integration vendor** (August 2025) | Stored tokens of many customers were stolen and used against a third system | A vault of long-lived delegated credentials is a bulk target; holding none is a position, not an omission |
| **ChatGPT, March 2023** | A cancelled request left a shared cache connection returning another user's data; the fix added "checks to confirm cached data matches the requesting user" | A key prefix is not enough. Check the owner on the value read |
| **Azure Cosmos DB, 2021** | A feature shared by all customers held keys that managed all of them | Shared control planes are where isolation actually fails |

### 2.7 What they have in common

1. **An agent has its own identity, and two modes.** Acting for a user, with the user as subject and the
   agent named beside it; or acting as itself. Nobody lets one borrow the other silently, and the platform
   that documents a silent fallback documents it as a hazard.
2. **The rights are the user's, narrowed.** Role filtering, delegated permissions, data policies that can
   hide rows from an agent the user could see.
3. **Enforcement is outside the agent**, at a gateway or in the data layer, on every call.
4. **Tokens are short and for one audience.** Passing a caller's token downstream is named an antipattern
   in three separate documents.
5. **A credential the tool owns is the pattern being left behind** for third-party systems — and where it
   remains, it is stated as a choice.
6. **Administration has two levels, a ceiling and a second person.**
7. **A policy change is tried against what actually happened** before it is rolled out.
8. **Stronger isolation is another deployment.** No source implements it, or residency, as a setting on a
   shared one.
9. **A deprovisioned account must stop.** Offboarding is first on OWASP's list for machine identities; the
   signalling standards for it are final but unevenly implemented.
10. **Isolation fails in the layer nobody listed** — a cache connection, a legacy API, a new integration.

Three things this design has that most of the products do not: taint as a fact in every decision, an
obligation ("allowed once approved") as a first-class result, and — after this review — a check that runs
against the deployed system. One thing every product has that this design does not: delegated credentials
held for each user to reach third-party systems. That is §3.5.

---

## 3. The step in detail

### 3.1 What is taken from a token

Six checks were specified and stay: algorithm from an allow-list, signature by key id, issuer by exact
string, audience, times, subject. Three are added.

| Addition | Why |
|---|---|
| The calling client (`azp`) is on a list (`AEP_AUTH_ALLOWED_CLIENTS`) or is a registered service client | The audience check proves a token was meant for the platform, not which application obtained it. Two 2026 advisories for the identity provider were about what a client registration can put in a token |
| Roles, groups and attributes are read from the tenant's own entry of the organization claim (§3.2) | The finding of this review |
| The subject is not locked (§3.6) | The platform's own stop |

| Alternative | Verdict |
|---|---|
| Opaque tokens checked at the identity provider on every request | The freshest answer, and a round trip per request to a service whose outage then stops everything. Not adopted; the access token lives five minutes |
| Sender-constrained tokens (DPoP) for the portal | The right hardening for a public client, supported by the identity provider. It adds proof verification to every request. Listed for hardening (WP-10.4); refresh-token rotation, which RFC 9700 accepts as the alternative, is on |
| Trust the gateway in front to have verified | Moves the control out of the code that depends on it |

### 3.2 A role is something a tenant grants

| Option | Effect | Verdict |
|---|---|---|
| A realm-wide roles claim | A member of two organizations has the union of their roles in each | Was the design. Wrong wherever one person can belong to two tenants, and nothing can forbid that |
| A realm per tenant | Roles are per tenant by construction. One realm's worth of clients, keys and configuration for each | Kept as the option for a tenant that requires it; roles are then read from the ordinary claim |
| Role assignments kept in the platform | Independent of the identity provider. A second directory to keep in step with the first, and a joiner-mover-leaver process to build | Rejected as the default: the enterprise directory should stay the one place membership is decided |
| **Groups that belong to one organization, with roles assigned to the groups, read from that organization's entry in the claim** | A role exists in a token only for the organization that granted it. Uses what the identity provider supports | Adopted |

```json
"organization": {
  "acme": {
    "id": "42c3e46f-…",
    "groups": ["/staff", "/collections/analysts", "/teams/early_stage"],
    "realm_access": { "roles": ["employee", "collections_analyst"] }
  }
}
```

- `roles` are `organization[<tenant>].realm_access.roles`; `groups` are `organization[<tenant>].groups`.
- **Attributes come from groups too.** `team` was a user attribute, and a user attribute is as realm-wide as
  a role. A caller's `team` is now the name of the one group they are in under `/teams` in *this*
  organization; in none or in several, they have no team, and a rule that needs one matches nothing.
- The claims at the top of the token are not read, and the realm no longer puts roles or attributes there
  for people — what must not be used is not issued.
- For an identity provider whose tokens are already scoped to one tenant (a realm per tenant; another
  product), `AEP_AUTH_ROLES_SOURCE=claim` reads the ordinary claim. It is a statement by the operator that
  the claim is tenant-scoped.

The enterprise's own directory feeds this through mappers that target one organization's groups, so the
same directory group can mean different things in two tenants.

### 3.3 Machines

A calling application has no organization to pick at sign-in, and whether the identity provider puts the
claim in its token is not documented — WP-0.2 found that Keycloak 26.8 does not, even for a service account
that is a member of the organization. The platform therefore does not depend on it.

- A machine caller is a **registered service client**: a row naming the client id, the one tenant it
  belongs to, and what it is for. A token is a service token when the client that obtained it (`azp`) is
  registered — the platform's own list decides, not the shape of the token — and it must be that client's
  own token (`client_id` equal to `azp`). Its tenant is the registered one. If the token also names an
  organization, the two must agree. A client is an application people sign in through or a machine, never
  both.
- Its permissions come from bindings on `service:<client id>` or on a role its service account holds. The
  registration, not the role, is what ties it to a tenant.
- **A machine does not administer.** A service identity may submit a pack release and read its state (a
  release pipeline, in the operator tenant only), push documents, read audit events and lock an account —
  the things automation exists to do — and no other administrative action. It cannot be bound any other
  platform permission, cannot unlock, and is never an operator acting on another tenant.
- Registering a client is an operator's act: it is the creation of a credential.

| Alternative | Why not |
|---|---|
| A claim hard-coded on the client by a mapper | Works, and makes the identity provider's client configuration the only statement of a machine's tenant. The registry is a second, independent one |
| One shared service account per integration across tenants | The reuse OWASP lists; a confused deputy by construction |

### 3.4 Agents: subject, actor, and the two modes

Unchanged, and now stated against the standards.

- **For a person:** the user is the subject; the agent is the current actor. Policy reads the current
  actor's allow-list and nothing further up the chain — the chain is the record, as RFC 8693 has it.
- **Without a person:** the subject is a service client. This is the design's autonomous mode: a schedule
  or an event calls as a registered machine, is never asked to confirm, needs approval exactly as a person
  would, and can act unattended on outside text only through a bounded output (deep dive 06).
- **There is no fallback between them.** A tool that needs the caller's identity and has none fails. No
  code path substitutes a service credential.

Not adopted: an agent as a principal of its own in the identity provider, with its own grants. It is what
the largest platforms now offer, and it answers a question this design does not have — an agent here can
do nothing its subject cannot.

### 3.5 Carrying identity downstream

| Target | Mechanism | Review |
|---|---|---|
| A first-party service | A transaction token: the caller's identity and tenant-scoped roles, one audience, two minutes | Kept. It is not sender-constrained; what stands in for that is stated — it never leaves the trust domain, the network allows only the gateway to reach its audiences, and production runs mutual TLS between them. The service must check the tenant in it |
| The same, days later | The token is minted from a stored snapshot, with no live credential | A deliberate departure from the draft standard, which ties issuance to an unexpired credential. What bounds it is §3.6 |
| A third-party system | The tool's own credential; the user in the platform's audit | **An exception that must now be stated.** Every user of the capability gets the credential's reach in that system; the platform's policy is the only gate. A tool with its own credential must carry a `sharedAccessBasis` — what the credential can read or change, and why every holder of the permission may have that (rule SF31). The access report lists such capabilities |
| A channel (Teams, Slack) — later | — | The rule is recorded now: an adapter presents a token from the user's own sign-in at the identity provider. It never asserts a user by e-mail address, by the chat platform's user id, or with a secret it shares |

*Added on reading the whole design together (2026-12-25).* The first row needed one more rule. A system
of record decides rows and columns from what the token says the caller is, and "tenant-scoped roles" are
the tenant's own names: a pack whose semantic model keyed on `collections_team_lead` worked only for a
tenant that called its team leads that, and the pack's sensitive permission — granted with a second
person, reviewed each quarter — opened nothing, because the downstream rule never looked at it. A tool may
now declare which downstream group each of its pack's permissions stands for, and the token carries those
groups (02 §18; 08 §5). What a caller reaches downstream is then decided by the tenant's role bindings,
which is where this review put the controls.

| Alternative for third-party systems | Why not now |
|---|---|
| A vault of each user's delegated tokens | What the agent platforms ship. A store of long-lived credentials for every user and system: consent flows, refresh, revocation, and the target of the 2025 token theft. A design of its own |
| An identity assertion exchanged at the target (the cross-application grant) | The cleaner answer: nothing stored. A draft; the identity provider implements only the receiving half, experimentally |
| Token exchange at the identity provider | Supported for services inside one realm; no actor claim; nothing on the durable path. Stays an optional connector mode |

### 3.6 How fast a change takes effect

| Change | On a request | On work already running |
|---|---|---|
| A user is disabled or signs out at the identity provider | Within the access token's life: 5 minutes | Not seen — the snapshot is not a session. Hence the lock |
| **An account is locked in the platform** | Within 30 seconds; at once in the process that set the lock | At its next step, read from the lock itself and not from a cache: refused, nothing written |
| A role or group is removed at the identity provider | At the next token | When the user is next seen: running work keeps only the roles the snapshot and the latest token share |
| A binding is removed or a pack default suppressed | Within 5 seconds | At the next step |
| A pack is disabled or a capability switched off for a tenant | Within 5 seconds | At the next step |
| A capability is suspended for everyone | Within 5 seconds | At the next step |
| A tenant is suspended | Within 60 seconds | At the next step |
| A service client is disabled | Within 30 seconds | At the next step |
| An approver loses the role | At the decision | — |

Three mechanisms are behind the middle column.

- **The lock.** A person with access administration, an operator, or an automation with one narrow
  permission locks a subject. It needs nothing from the identity provider and works while it is down. The
  person who locks cannot be the one who unlocks. This is what a leaver process calls.
- **The subject record.** The platform keeps, per tenant, who it has seen, with which roles, and when. It is
  what narrows running work when a mover's roles change, and what an access review reads.
- **The window.** A snapshot still expires — seven days by default, one hour at the least.

| Alternative | Verdict |
|---|---|
| Ask the identity provider before every durable step | Was the hardening item. Couples every workflow to an administrative interface and still misses a role change. Replaced by a job that copies "disabled" into a lock (WP-10.4) |
| Receive the identity provider's events (Shared Signals) | The right long-term feed. Experimental and transmit-only in the provider today; the lock is the receiving end it will need |
| Keep the user's refresh token for running work | What one large platform does. Long-lived user credentials at rest inside the platform |
| Ask the user again in mid-task | Right for a high-impact step, and already there: a fresh approval by a signed-in approver, a confirmation by the requester |
| Shorten the window to hours | Breaks approvals that wait over a weekend, for no gain the lock does not give |

### 3.7 Two planes of administration

| Plane | Acts on | Who |
|---|---|---|
| **Operator** | What every tenant shares: pack releases, the kill switch, tenants themselves, service clients | Members of one designated tenant (`AEP_OPERATOR_TENANT`). An operator permission bound anywhere else has no effect, and cannot be bound there |
| **Tenant** | One tenant's settings, switches, role bindings, locks, reviews | That tenant's administrators — split in two: `platform.tenant.admin` for settings and switches, `platform.access.admin` for who may do what |

- A path that names a tenant must name the caller's own. Another tenant's id is a `404`, as everywhere else.
- **An operator decides what a tenant can reach; a tenant can always reduce it.** Enabling a pack connects a
  tenant to systems of record and is the operator's act. Disabling it, switching one capability off, and
  suppressing a binding the pack seeded are the tenant's.
- An administrative change by a person needs a sign-in no older than fifteen minutes, as a tier R3 approval
  does.
- Operators administer tenants; they do not read them (§3.13).

| Alternative | Why not |
|---|---|
| A separate realm for operators | Cleanest separation of credentials; a second sign-in configuration to run. Compatible with this design: the operator tenant can be the only organization of its own realm |
| Operator actions only from a command line with database access | Removes the interface and with it the policy decision, the second person and the audit event |
| Just-in-time elevation built into the platform | Belongs to the identity provider, which grants the group for a time. The platform sees a role appear and go |

### 3.8 What an administrator can grant

1. **A ceiling.** A binding may name a permission of a pack enabled for the tenant, or a tenant-plane
   platform permission. Nothing else exists to grant.
2. **Sensitive permissions.** Every platform permission, data clearances, any wildcard, anything a pack
   marks, and — computed, not declared — any permission that gates a tier R3 capability or one classified
   `restricted`. A sensitive permission cannot be bound to a principal the tenant lists as broad
   ("every employee").
3. **Two people to open, one to stop.** A sensitive grant, and a change that loosens a security setting,
   takes effect when a second administrator confirms it — never the one who asked. Removing a grant,
   suppressing a default, tightening a setting, locking an account, switching a capability off: one person,
   at once. For a tenant with one administrator, an operator may be the second. The same rule covers the
   two things an operator can do to a tenant that open or destroy: enabling a pack whose defaults grant a
   sensitive permission (confirmed by the tenant's access administrator, or a second operator) and purging
   the tenant (a second operator).
4. **The last administrator cannot be removed, and a lock-out is never silent.** What is counted is people
   the platform has seen — a binding on a group nobody is in is not an administrator, and neither is a
   machine. A lock is different from a binding: it is never refused, because the leaver process must be
   able to lock the last administrator; when one leaves a tenant with nobody who can administer it, the
   operator is told, and an operator can always unlock. Every binding a tenant has, whoever wrote it, the
   tenant can switch off.
5. **A change is made against a version.** Two administrators editing at once do not overwrite each other.
6. **What a change would do is shown before it is confirmed**: how many people seen in the last thirty days
   would gain or lose each permission.

| Alternative | Why not |
|---|---|
| "You cannot grant what you do not hold" | The rule for a hierarchy of roles. A tenant's access administrator should not hold business permissions at all |
| A second person for every change | The lesson of deep dive 05: a confirmation asked for everything is given unread |
| Changes only through reviewed files in a repository | Good practice for an operator's own tenant, and compatible — the interface is what a pipeline calls. Not something to require of every tenant |
| Suspend a binding when a release makes its permission sensitive | Closes the gap completely, and makes a pack upgrade an outage for whoever was using it. Chosen instead: record it in the tenant's trail, put it at the head of the access report as never confirmed, and rely meanwhile on what gates the capability itself — approval for tier R3, clearance for restricted data |

**What the second person does not cover.** Sensitivity is decided when a binding is made. A release can
later put a dangerous capability behind a permission that one person bound when it was harmless. That
binding stays, visibly. It is the one place where this section's rule is detective and not preventive, and
the reader should know it.

### 3.9 The policy engine

Open Policy Agent stays. The reasons it was chosen hold: obligations as part of a decision, rules a pack
can only tighten, a test runner, signed bundles, a sidecar that fails closed.

| Alternative | Verdict |
|---|---|
| Cedar | Its analysis — "does the new policy permit anything the old one did not" — is what Rego lacks. It has no obligation; "allowed once approved" would become a second decision. Not a reason to move; a reason for §3.10 |
| A relationship store beside it | For a source whose permissions are a graph. Unchanged from ADR-006: added when such a source is onboarded |
| AuthZEN as the interface | The input already follows its model. The standard returns a boolean; the obligations stay this platform's own |

What changes is small: three rules (an operator action outside the operator tenant, a machine attempting
administration, a person confirming their own change), one fact in the input (whether the subject is an
operator), and the two reason codes the platform itself produces before asking — a suspended tenant, a
locked subject.

### 3.10 Changing the policy, and showing who can do what

- **The input of a decision is kept for thirty days**, beside its hash. It holds identifiers, roles and the
  few arguments a capability exposes to policy — never content.
- **`aep policies replay`** runs a candidate bundle over those inputs and reports the decisions that would
  change, by rule and capability. A bundle is released with that report; an unexplained change stops it.
- **`aep access report`** prints, for a tenant: its administrators; each role and group with its
  permissions and the capabilities they open; who holds each sensitive permission; accounts not seen for
  ninety days; service clients; capabilities that act with a shared credential; bindings never used in the
  period; and every change in the period with who asked and who confirmed. A reviewer's sign-off on it is
  an audit event.
- **`aep access explain`** evaluates one capability for one person or one set of roles without running
  anything, and shows which binding supplied the permission or which is missing.

A change of bindings is not a change of policy — it changes the input — so the replay never sees it. That
is what the preview in §3.8 is for.

### 3.11 What tenants share, and what "stronger" means

In one deployment, tenants share: the database server and schema, the workers, the workflow engine's
namespace, the policy sidecars, the cache server, the model gateway and the provider account behind it —
with that account's prompt cache — the semantic layer's processes, the telemetry store, the object bucket
and the token-signing key. Each has its own separation, listed in 04 §5. None is a wall.

**A cell** is one complete deployment in one region. A tenant lives in exactly one.

- A tenant that needs stronger separation gets its own cell. That is the only form of it the design claims.
- **Residency is the cell's region.** A tenant whose residency is not `any` can be created only in a cell
  of that region. The field no longer decides anything by itself; where a model call is processed is the
  model profile's residency, checked as before.
- A token for a tenant presented to the wrong cell finds no such tenant.

| Alternative | Why not |
|---|---|
| A database per tenant, chosen at run time | Leaves every other shared component shared, and adds connection and migration fan-out |
| A schema per tenant | Catalogue growth for little more than row security gives |
| A provider account or workspace per tenant inside a shared cell | The one control for provider-side cache scope. Not available in the open-source gateway at scale; it is what a single-tenant cell is given |

### 3.12 A tenant's life

`provisioning → active ⇄ suspended → offboarding → purged`

- **Provisioning is one procedure with a checklist**: the id has never been used; residency fits the cell;
  settings validate; the model-gateway key exists; the first administrators are bound — the procedure warns
  when only one group or role is named, and cannot count the people in it before any of them has signed in;
  the isolation check passes for the new tenant. Only then is it `active`, and nothing but this procedure
  makes it so for the first time.
- **Suspension stops everything and deletes nothing.**
- **Offboarding** starts a grace period and makes an export available: the audit trail with its hashes,
  approval records, bindings, settings, usage.
- **Purging** is authorised, once the grace period has passed, by two signed-in operators — one asks,
  another confirms — and only then will the command that deletes run. It runs as a database role used for
  nothing else, whose credentials no running service holds, and which row security admits only to the
  tenant being removed and only while that tenant's own row says it is offboarding, due, and authorised:
  the standing maintenance role cannot delete an audit row, the purge cannot touch a second tenant, and the
  purge role's credential alone can delete nothing. It
  deletes the tenant's rows from every table in a maintained list, its objects, its cache keys, its gateway
  key, its service clients; ends its workflows; and returns a report: counts per store, the hash of the
  export, who asked, who confirmed, who ran it, when. The live audit rows go; the exported, write-once copy
  is kept for the period the contract states.
- **The report says what it did not delete**: backups until they age out, telemetry until it expires, the
  policy engine's decision log (masked of who the subject was) and the gateway's spend records, what the
  model provider retains, the semantic layer's cache and the warehouse, the organization in the identity
  provider, workflow histories until the engine's retention passes.
- **A tenant id is never used again.** The row remains, empty, as `purged`.

The list of stores is code, and a test fails when a table with a tenant column is missing from it.

### 3.13 What an operator can see

- No interface returns one tenant's content to a member of another, the operator tenant included. Operator
  endpoints return what administering a tenant needs: its status, settings, packs, service clients, the
  accounts the platform has seen and their locks, changes waiting for a second person, usage totals.
- The paths that do cross tenants are the database roles for maintenance, audit export and migration, and
  the command-line tool, which runs with them. They exist for jobs.
- A person uses them under conditions the operator must put in place: a named account, a reason and a
  ticket, a second person's approval, a time limit, and a database audit log that goes where the same
  people cannot edit it.
- Opening such access to one tenant's data is recorded in *that tenant's* audit trail
  (`aep support open`), where the tenant's own auditor reads it.
- The command line is not an identity: the name it records is the one the person typed. Nothing
  irreversible rests on it alone.

The platform cannot make a database administrator record what they do. It can make the record part of the
procedure, visible to the customer, and a criterion for going live.

### 3.14 Knowing that isolation holds

Two checks, both against a running system.

| Check | Asserts |
|---|---|
| **The audit** (`aep isolation audit`) — from the database catalogue | Every table with a tenant column has row security enabled *and* forced, and every policy on it is on the tenant setting — a second policy that is true for everyone would undo the first; the request-path roles cannot bypass it and are members of no role that can; no function runs with its owner's rights; every view over tenant data runs with its caller's; the server carries the 2024 fix; every such table is in the list of stores |
| **The check** (`aep isolation check`) — with two canary tenants | As one canary, every tenant table shows no row of any other tenant; with no tenant set, none at all; a row for another tenant cannot be inserted; a vector search does not return the other canary's passage; a request, conversation, workflow or approval of the other is not found; a cache value written for one is not read for the other, and a value whose stored owner differs from its key is discarded and counted; the object store refuses a key outside the caller's prefix |

They run daily, after every deployment, and for each new tenant. A failure pages — and so, eventually,
does silence: the job records when it last ran, because a check that has stopped looks healthy. A zero
proves something only where another tenant's row exists, so the row check says which tables it could not
exercise instead of counting them. And the checks are themselves tested: with one control removed at a time
— a policy not forced, a second policy added that is true for everyone, a filter dropped — the matching
check must fail.

Not covered by them, and said so: the semantic layer and the warehouse behind it (checked per model, as
before), the provider's cache, and anything an operator does by hand.

### 3.15 Noisy neighbours

Per-tenant request rates and budgets existed. Added: a ceiling on a tenant's concurrent durable workflows
— one tenant's batch cannot occupy the workers — the workflow engine's fairness key set to the tenant
where the server supports it, and a statement timeout on the request path's database connections.

### 3.16 What is deliberately not here

| Not adopted | Why |
|---|---|
| Stored delegated credentials for third-party systems | §3.5 |
| An agent as a principal with grants of its own | §3.4 |
| A relationship-based permission service | Until a source needs it |
| A key per tenant for encryption, held by the tenant | Meaningful in a single-tenant cell, where it is the storage layer's feature. In a shared database it would cover a fraction of where the data is |
| A user directory in the platform | The subject record is what was seen, not who exists |
| Automatic deprovisioning from the identity provider | The receiving end is here; the feed is the provider's, and experimental |

---

## 4. Before and after

| | Before | After |
|---|---|---|
| Where roles are read | A realm-wide claim | The tenant's own entry of the organization claim |
| `team` and other attributes | A user attribute, the same in every tenant | The caller's group in this organization |
| Which applications may call | Any with the audience | A list; machines registered to one tenant |
| A machine's tenant | Assumed from a claim nobody tested | The platform's registry |
| Stopping one account | At the identity provider, within five minutes; seven days for running work | A lock: thirty seconds, and the next step of anything running |
| A mover's running work | Kept the old roles | Keeps only what the old and the current roles share |
| Platform-wide actions | Any tenant's administrator | Members of the operator tenant |
| Another tenant's id in an admin path | Unspecified | `404` |
| What an administrator can grant | Anything | Permissions of enabled packs and tenant-plane permissions; sensitive ones need a second person and not a broad principal |
| A pack's seeded binding | Could not be narrowed | Can be suppressed |
| The last administrator | Removable | Not |
| Security settings | No endpoint, no audit | An endpoint; loosening needs a second person; every change audited |
| One capability for one tenant | A table | A switch |
| A decision's input | A hash | Kept thirty days; a new policy is replayed over it |
| Who can do what | Nobody could say | A report, an explanation, a recorded review |
| A tool with its own credential | Silent | States what the credential reaches and why that is acceptable |
| Stronger separation | "A configuration choice" | A cell |
| Residency | A field compared in a rule | The cell's region, enforced when a tenant is created |
| Removing a tenant | A status value | Export, grace period, a purge two signed-in operators authorise and a confined database role carries out, a report |
| Isolation | Hand-written tests per layer | A catalogue audit and a canary check on the deployed system, themselves tested |
| A cached value | Trusted by its key | Carries its owner, checked on read |
| An operator's view of a tenant | Unstated | No interface; cross-tenant roles under stated conditions, recorded in the tenant's trail |
| One tenant's batch | Bounded by request rate | And by concurrent workflows |

```mermaid
flowchart TD
    T[Token] --> V[Verify: signature, issuer, audience, times]
    V --> C{Calling client}
    C -- allowed application --> O[Tenant from the organization claim]
    C -- registered service client --> R[Tenant from the registry]
    C -- anything else --> X1[401]
    O --> P[Roles, groups, attributes<br/>from this organization's entry]
    R --> P2[Roles of the service account<br/>+ service principal]
    P --> L{Tenant active?<br/>Subject locked?}
    P2 --> L
    L -- no / yes --> X2[403]
    L -- ok --> S[Seen: subject record updated]
    S --> B[Permissions from the tenant's bindings<br/>operator permissions only in the operator tenant]
    B --> D[Policy decision<br/>input kept 30 days]
    D --> G[Gateway] --> TT[Transaction token:<br/>tenant-scoped roles, one audience, 2 min]
    subgraph DUR["Durable step, days later"]
      SN[Snapshot] --> PF{Tenant active? Locked? Expired?}
      PF -- ok --> IN[Roles = snapshot ∩ latest seen] --> B
    end
```

---

## 5. Who must be involved

| Role | Decides or supplies | Cannot be delegated because |
|---|---|---|
| **Identity owner** (the enterprise's identity team) | Which directory groups map to which groups of the organization, and which roles those groups carry; the groups that stand for `team`; that leaving, moving and joining reach the platform — the leaver process calls the lock; sign-in strength and how recent "recent" is; which applications may call | Membership is decided in their system. The platform reads what they configure and cannot check it |
| **Access owner of each tenant** (the business) | Who holds each role; the second person for sensitive grants; the periodic review and its sign-off | Whether a person should have an access is a business fact |
| **Owner of each system of record** | The row and column rules that key on roles and team; for a tool with its own credential, what that credential may reach and the sentence that says why that is acceptable | It is their data that a shared credential exposes |
| **Security owner** | Who is an operator; the conditions for cross-tenant access; approval of a policy change on its replay report; custody of the signing key; where the isolation alerts go | These are the boundary and the acceptance of residual risk |
| **Data protection and legal** | Residency per tenant, including where model calls are processed; the grace period, export and retention on offboarding; how long subject records and decision inputs are kept | Contract and law, not design |
| **Internal audit or compliance** | What evidence is asked for, and how often | They are the reader of §3.10 |
| **Pack developer** | Permissions with sensitive ones marked; the few arguments exposed to policy; the stated basis for a shared credential | — |
| **Platform engineer** | The realm configuration and its test; the checks and their alerts; the procedures | — |

---

## 6. Putting it into service

1. **Name the operator tenant** and move operator roles to it. Give no operator a business role in the same
   account.
2. **Build each tenant's groups with the identity owner**: one group per job function with its role, the
   groups that stand for team or department, a group for administrators. Map the directory to them.
3. **Run the token test** (WP-0.2): a member of two organizations gets each organization's roles only; a
   person cannot change their own groups; a service client's token is accepted for its tenant and no other.
4. **Register each machine caller** with its tenant and purpose, and bind it the one permission it needs.
5. **Review each pack's seeded bindings** with the tenant's access owner. Suppress what does not fit; add
   bindings on the tenant's own groups.
6. **List the broad principals.** Read the list of sensitive permissions the platform computed.
7. **For every tool with its own credential**, read the stated basis with the system's owner.
8. **Wire the leaver process to the lock.** Test it with a workflow waiting for approval.
9. **Write down the conditions for cross-tenant access**, and send the database's audit log where operators
   cannot edit it.
10. **Run the isolation audit and check.** Route their alert to the security owner.
11. **Decide residency and offboarding terms** per tenant before creating it.
12. **Schedule the access review** and the first replay of the policy bundle in the release pipeline.

| Go-live criterion | Evidence |
|---|---|
| Roles are tenant-scoped | Scenario T23 on the deployment's own identity provider |
| No operator permission is effective outside the operator tenant | Scenario S66; `aep access report` for every tenant shows none |
| Each tenant has at least two people who can administer it | The tenant's first `aep access report` after its administrators have signed in — the platform cannot know before |
| Every machine caller is registered and holds no administrative permission | `aep access report`, service clients section |
| Every shared credential has a basis its system's owner accepted | The review record of the pack release (rule SF31) |
| A locked account stops within the stated times | Scenario T24 |
| The leaver process reaches the lock | A drill with the identity owner |
| The isolation audit and check pass | `aep_isolation_check_ok` for every check; the alert is routed |
| A policy change is replayed before release | The report attached to the bundle's release |
| The access review has an owner and a date | The first `access.review_attested` event |
| A tenant can be removed | Scenario S75 in pre-production |
| Cross-tenant access has its conditions | The operator's procedure; one `operator.access` event from a drill |

---

## 7. Worked example: collections

- **Groups.** In the organization `acme`: `/collections/analysts`, `/collections/team-leads` and
  `/collections/managers`, each carrying the role of that name; `/teams/early_stage` and
  `/teams/late_stage`, carrying nothing; `/data/stewards`. The directory's "Collections – Early Stage" group
  maps to two of them.
- **A consultant** works for `acme` as an analyst and for `globex` in HR. In an `acme` token she is an
  analyst. Before this review she was also HR staff there, and a restricted HR document of `acme` would
  have been hers to read.
- **A team lead** sees her own team's rows unmasked because Cube's rule reads `team` from the transaction
  token, and the token's `team` is her group in `acme`. She cannot edit it; her directory does.
- **A mover.** An analyst moves from early to late stage on Monday. A data-load workflow she started on
  Friday is still waiting for approval. When it resumes, it runs with the team of her latest sign-in.
- **A leaver.** A team lead leaves on Friday afternoon. The identity team's leaver workflow disables the
  account and calls the lock. A data load she requested is approved on Monday; its next step is refused,
  nothing is loaded, and the approver sees why. Approvals routed to her role are still decidable by the
  others who hold it — `aep approvals check` says whether enough remain.
- **The grant that matters.** `collections.pii.read` opens unmasked personal data — it is the permission
  that puts a caller at the team-lead level in the token sent to the semantic layer (usecases/02 §3) — so
  the pack marks it sensitive. Binding it to a new group needs a second access administrator, who sees that eleven people
  would gain it. Binding it to `role:employee` is refused.
- **The pipeline** that pushes the policy library is the service client `kb-sync-acme`, registered to
  `acme`, bound to `platform.knowledge.ingest` and nothing else.
- **The quarterly review.** The report lists three people with `collections.pii.read` who have not signed
  in for ninety days. The collections manager removes two and signs.
- **A shared warehouse.** If `globex` is given the pack over the same warehouse, Cube needs the tenant in
  its orchestrator and application ids as well as in a row filter, or the two share cached results; where
  that is not acceptable, each gets its own Cube deployment — or its own cell.

---

## 8. Failure modes

| Failure | Seen as | Response |
|---|---|---|
| The identity provider stops reporting roles inside the organization entry (a mapper removed, an upgrade) | Everyone has no roles: "you do not have permission" for everything | Closed, and loud. The token test in the deployment pipeline catches it first |
| A directory group is mapped to the wrong organization's group | A person holds a role nobody meant them to | The access report by person; the review. The platform cannot see intent |
| An administrator in the identity provider re-parents a group | Different group paths in tokens | A defect of this kind was fixed in the provider in late 2026: stay patched; treat provider administrators as operators |
| A person in two organizations picks the wrong one at sign-in | They see the other tenant's assistant | Correct behaviour; the portal shows the tenant |
| A service client's secret leaks | Calls as that machine | One tenant, one permission, no administration. Disable the client: thirty seconds |
| The operator tenant's administrator is compromised | Platform-wide actions | A recent sign-in is required; a kill-switch reversal and a release approval need a second person; every action is audited outside any tenant's reach |
| A tenant's only two administrators collude | A sensitive grant | Recorded with both names; the review; the operator sees the tenant's change log only on request |
| Nobody confirms a pending change | It expires after three days | Asked again. An operator may be the second person |
| The lock is not called for a leaver | Running work continues to the snapshot's expiry | The window is seven days at most; a job copies "disabled" from the provider where it is deployed |
| An account is locked by mistake | Its user is refused | A different administrator, or an operator, unlocks; both events audited |
| The list of locks cannot be refreshed | The request path keeps the last list it loaded; a process that never loaded one refuses requests | Not open. Durable steps read the lock itself and are unaffected |
| Someone inside a tenant locks every administrator | The locks are set; the last one is reported to the operator | An operator can always unlock. Refusing the last lock was considered and rejected: it is the leaver process that must not fail |
| A release makes an already-bound permission sensitive | The binding stays active | Audited in the tenant's trail, at the head of the access report until removed or accepted |
| A new table is added without a row policy | The audit fails in the pipeline | Not deployable |
| A repository method forgets its tenant filter | Nothing, in production — row security returns nothing else | The canary check does not see it either; the unit test of the repository does. Two layers, one of them silent by design |
| A cache client returns the wrong connection's reply | A value whose owner does not match | Discarded, counted, paged |
| A policy change denies what it should not | The replay report lists the decisions | Stopped before release |
| A binding change removes access people were using | The preview said how many | Confirmed knowingly, or not |
| A tenant asks for its data to be deleted from backups now | Not possible | The report says when the backups expire |
| A purged tenant's id is requested for a new tenant | Refused | Ids are not reused |
| Two tenants need different regions | — | Two cells |
| One tenant starts a thousand workflows | Its own are queued | The ceiling; others are unaffected up to the workers' capacity |
| The provider's prompt cache leaks timing between tenants in a cell | Nothing | Accepted in a shared cell; a single-tenant cell with its own provider workspace is the control |
| The model gateway is compromised | Every tenant's provider credentials | One boundary: reachable only from the platform's pods, patched on its own schedule, releases verified |
| An operator reads a tenant's rows without recording it | The database's audit log | The log is outside their reach, or the control does not exist |

---

## 9. Left open

- **Delegated credentials for third-party systems.** A design of its own: a vault or the cross-application
  grant. Until then, the stated basis.
- **Receiving the identity provider's signals.** When Shared Signals is supported there, "account disabled"
  and "session revoked" should set and lift locks without a polling job.
- **Sender-constrained tokens** for the portal, and mutual TLS made a requirement and not a deployment note.
- **Permissions narrower than a tenant** — an administrator of one pack, a reviewer of one source. Asked
  for in three earlier reviews. It needs a scope on a binding.
- **Limits by value over time** (deep dive 06): counters as facts in a decision.
- **An analysis of the policy**, as Cedar has: replay shows what changed for what happened, not what could.
- **The semantic layer in the isolation check.** Today per model, by its own test.
- **A provider workspace per tenant** in a shared cell.
- **Moving a tenant between cells.**
- **Settled by WP-0.2 against Keycloak 26.8.4** (and 26.8.2 before it), by reading real tokens (04 §2.1 lists
  the details): a role
  assigned to an organization's group appears at `organization.<alias>.realm_access.roles` and the group at
  `organization.<alias>.groups`, and organization roles do not leak into the top-level `realm_access`, contrary to
  the vendor's guide; organizations, their groups, the role on each group and every membership survive export
  and import, so the import file holds them and `bootstrap.py` only guards against drift (07 §3.4); a service
  token carries `client_id` equal to `azp`, no person's token carries `client_id`, and a service token never
  carries the organization claim — not even when the service account is made a member of the organization and
  asks for it (04 §3.8); a person cannot change their own groups or organizations through the account console or
  the account REST API.
- **Found by WP-0.2, and decided:** a password-grant token carries no `auth_time`, and no protocol mapper of
  Keycloak 26.8 can add one, so the platform would count it as a sign-in too old for an administrative write or
  a fresh-sign-in approval; browser sign-ins carry it. No client of the realm accepts the password grant:
  `aep-dev-cli` is a public client with PKCE, and `make aep-token` and the end-to-end tests sign in through it
  with a scripted browser flow (`aep.devtools.dev_token`, 04 §2.1).
- **Not read directly:** Salesforce's documentation; the NIST concept paper; ISO/IEC 27001 and the SOC 2
  criteria (their expectations here are from secondary sources and are not quoted); several 2026 incident
  reports, which are therefore not in §2.6; the press reports on the Asana incident stand in for a primary
  notice that could not be read. Quotations were taken through a fetching tool that may paraphrase; treat
  them as close, not exact.
- **No system was exercised.** The thirty seconds, the sixty, the fifteen minutes, the thirty days, the
  ceiling of twenty workflows and the three days a change waits are starting values.

---

## Sources

- Microsoft, Entra Agent ID: overview, on-behalf-of flow, agent users, Conditional Access for agents — https://learn.microsoft.com/en-us/entra/agent-id/identity-platform/what-is-agent-id , https://learn.microsoft.com/en-us/entra/agent-id/identity-platform/agent-on-behalf-of-oauth-flow , https://learn.microsoft.com/en-us/entra/agent-id/agent-users , https://learn.microsoft.com/en-us/entra/identity/conditional-access/agent-id
- Okta, Agent SSO announcement — https://www.okta.com/newsroom/press-releases/okta-brings-first-class-identity-to-ai-agents-with-agent-sso/ ; Auth0 for AI Agents — https://auth0.com/blog/auth0-for-ai-agents-generally-available/
- AWS, Bedrock AgentCore Identity and Policy — https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity.html , https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy.html
- Google Cloud, agent identity — https://docs.cloud.google.com/agent-builder/agent-engine/agent-identity
- Databricks, agent authentication — https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication
- Snowflake, Cortex Agents setup and agent identity — https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agents-setup , https://docs.snowflake.com/en/user-guide/agent-identity
- ServiceNow, AI agent security — https://www.servicenow.com/docs/r/intelligent-experiences/enable-ai-experiences/aia-security-implementation.html ; AppOmni, BodySnatcher — https://appomni.com/ao-labs/bodysnatcher-agentic-ai-security-vulnerability-in-servicenow/
- Glean, agent identity — https://docs.glean.com/administration/agent-identity/overview
- IETF, OAuth Transaction Tokens (draft) — https://datatracker.ietf.org/doc/draft-ietf-oauth-transaction-tokens/ ; Identity Assertion JWT Authorization Grant (draft) — https://datatracker.ietf.org/doc/draft-ietf-oauth-identity-assertion-authz-grant/ ; WIMSE AI identity (draft) — https://datatracker.ietf.org/doc/html/draft-ietf-wimse-aims
- RFC 8693 — https://www.rfc-editor.org/rfc/rfc8693.html ; RFC 9700 — https://www.rfc-editor.org/rfc/rfc9700.html ; RFC 7644 (SCIM) — https://www.rfc-editor.org/rfc/rfc7644.html
- Model Context Protocol, authorization, security practice and the enterprise-managed extension — https://modelcontextprotocol.io/specification/draft/basic/authorization , https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices , https://modelcontextprotocol.io/extensions/auth/enterprise-managed-authorization
- OpenID, Authorization API 1.0 — https://openid.net/specs/authorization-api-1_0.html ; Shared Signals, CAEP and RISC final — https://openid.net/press-release-openid-foundation-finalizes-global-standards-for-real-time-identity-security/
- OWASP, agentic applications ASI03 — https://genai.owasp.org/agentic-applications-2026/asi03-identity-and-privilege-abuse/ ; non-human identities top ten — https://owasp.github.io/www-project-non-human-identities-top-10/2025/top-10-2025 ; Authorization Cheat Sheet — https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html
- NIST SP 800-53 AC-5 and AC-6 — https://csf.tools/reference/nist-sp-800-53/r5/ac/ac-5/ , https://csf.tools/reference/nist-sp-800-53/r5/ac/ac-6/ ; NCCoE, software and AI agent identity and authorization — https://www.nccoe.nist.gov/projects/software-and-ai-agent-identity-and-authorization
- Open Policy Agent: releases, the 2025 note to the community, bundles, decision logs — https://github.com/open-policy-agent/opa/releases , https://openpolicyagent.org/blog/note-from-teemu-tim-and-torin-to-the-open-policy-agent-community-2dbbfe494371 , https://www.openpolicyagent.org/docs/management-bundles , https://www.openpolicyagent.org/docs/management-decision-logs
- Cedar — https://docs.cedarpolicy.com/overview/terminology.html , https://aws.amazon.com/blogs/opensource/introducing-cedar-analysis-open-source-tools-for-verifying-authorization-policies ; OpenFGA — https://www.cncf.io/projects/openfga/ , https://openfga.dev/docs/interacting/relationship-queries ; SpiceDB consistency — https://authzed.com/docs/spicedb/concepts/consistency
- Google, Policy Simulator and Policy Troubleshooter — https://docs.cloud.google.com/policy-intelligence/docs/simulate-iam-policies , https://docs.cloud.google.com/iam/docs/troubleshoot-policies ; AWS, Access Analyzer custom checks and permissions boundaries — https://docs.aws.amazon.com/IAM/latest/UserGuide/access-analyzer-custom-policy-checks.html , https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html
- Snowflake, access control considerations — https://docs.snowflake.com/en/user-guide/security-access-control-considerations ; Microsoft, Privileged Identity Management and administrative units — https://learn.microsoft.com/en-us/entra/id-governance/privileged-identity-management/pim-configure , https://learn.microsoft.com/en-us/entra/identity/role-based-access-control/administrative-units ; Kubernetes RBAC — https://kubernetes.io/docs/reference/access-authn-authz/rbac/
- Microsoft, Customer Lockbox — https://learn.microsoft.com/en-us/purview/customer-lockbox-requests ; Google, Access Approval — https://docs.cloud.google.com/assured-workloads/access-approval/docs/overview
- AWS, tenant isolation — https://docs.aws.amazon.com/whitepapers/latest/saas-architecture-fundamentals/tenant-isolation.html , https://docs.aws.amazon.com/wellarchitected/latest/saas-lens/tenant-isolation.html
- Microsoft, multitenant architecture: approaches, tenant life cycle, noisy neighbour — https://learn.microsoft.com/en-us/azure/architecture/guide/multitenant/approaches/overview , https://learn.microsoft.com/en-us/azure/architecture/guide/multitenant/considerations/tenant-life-cycle , https://learn.microsoft.com/en-us/azure/architecture/antipatterns/noisy-neighbor/noisy-neighbor ; Microsoft 365 Copilot, data and residency — https://learn.microsoft.com/en-us/copilot/plan/microsoft-365-copilot-privacy
- PostgreSQL, row security and the two defects — https://www.postgresql.org/docs/19/ddl-rowsecurity.html (the page read; the behaviour described is the same in 16) , https://www.postgresql.org/support/security/CVE-2024-10976/ , https://www.postgresql.org/support/security/CVE-2023-2455/ ; PgBouncer features — https://www.pgbouncer.org/features.html ; pgvector — https://github.com/pgvector/pgvector/blob/master/README.md
- Temporal, multi-tenant patterns and task-queue fairness — https://docs.temporal.io/production-deployment/multi-tenant-patterns , https://docs.temporal.io/develop/task-queue-priority-fairness
- Cube, multitenancy and context — https://docs.cube.dev/embedding/multitenancy , https://docs.cube.dev/docs/data-modeling/access-control/context
- LiteLLM, virtual keys, caching, security notices — https://docs.litellm.ai/docs/proxy/virtual_keys , https://docs.litellm.ai/docs/proxy/caching , https://docs.litellm.ai/blog/tags/security
- Anthropic, prompt caching — https://platform.claude.com/docs/en/build-with-claude/prompt-caching ; OpenAI, prompt caching — https://developers.openai.com/api/docs/guides/prompt-caching ; Auditing Prompt Caching in Language Model APIs — https://arxiv.org/abs/2502.07776
- Keycloak 26.8: server administration (organizations, organization groups, user profile, events), release notes, token exchange, DPoP, Shared Signals, MCP — https://www.keycloak.org/docs/latest/server_admin/index.html , https://www.keycloak.org/docs/latest/release_notes/index.html , https://www.keycloak.org/securing-apps/token-exchange , https://www.keycloak.org/securing-apps/dpop , https://www.keycloak.org/securing-apps/ssf-support , https://www.keycloak.org/securing-apps/mcp-authz-server ; tracker items on organization roles and service accounts — https://github.com/keycloak/keycloak/issues/40585 , https://github.com/keycloak/keycloak/issues/31164
- GDPR Article 28 — https://gdpr-info.eu/art-28-gdpr/
- Incidents: OpenAI, March 2023 — https://openai.com/index/march-20-chatgpt-outage/ ; Wiz, ChaosDB — https://www.wiz.io/blog/chaosdb-explained-azures-cosmos-db-vulnerability-walkthrough ; Entra actor tokens — https://dirkjanm.io/obtaining-global-admin-in-every-entra-id-tenant-with-actor-tokens/ ; CSRB on the 2023 intrusion — https://www.cisa.gov/sites/default/files/2024-04/CSRB_Review_of_the_Summer_2023_MEO_Intrusion_Final_508c.pdf ; Asana's MCP server (press) — https://theregister.com/2025/06/18/asana_mcp_server_bug/ ; the service-role demonstration — https://simonwillison.net/2025/Jul/6/supabase-mcp-lethal-trifecta/ ; the 2025 integration token theft — https://cloud.google.com/blog/topics/threat-intelligence/data-theft-salesforce-instances-via-salesloft-drift
