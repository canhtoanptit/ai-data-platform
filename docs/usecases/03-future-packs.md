# Use Case 03 — Blueprints for Future Packs

Three domains the specification names as future extensions. None is built in the first release. Each blueprint
shows that the domain fits the existing extension contracts — the "final design test" — and flags what would
need care. A real pack starts from the walkthrough in [08-domain-pack-sdk.md](../platform/08-domain-pack-sdk.md) §13.

A capability table here uses the same columns as a manifest: execution type, risk tier, and the system it
reaches. If a row could not be expressed that way, that would be a platform gap; none was found.

---

## 1. HR pack (`hr_pack`)

| Capability | Type | Tier | Reaches |
|---|---|---|---|
| `hr.policy.search` | retrieval | R1 | Policy repository, ACLs synchronised from the source |
| `hr.leave.balance.read` | tool | R1 | HR system, **the caller's own record only** |
| `hr.leave.request.create` | workflow | R2 | HR system; manager approval is the HR system's own step, not the platform's |
| `hr.onboarding.start` | workflow | R3 | HR system, IT service management, facilities — several writes with compensation |
| `hr.candidate.summary` | agent | R1 | Applicant tracking system, read-only |
| `hr.compensation.read` | tool | R1, `restricted` | Requires `data.clearance.restricted` |

What needs care:

- **Self-service scoping.** "My leave balance" must resolve to the caller, never to a name in the sentence. The
  tool takes no employee identifier; the HR system derives it from the transaction token's subject. A separate
  capability with a separate permission serves managers reading a report's record.
- **Document ACLs come from the source.** A loader for the policy repository must synchronise permissions on
  every run and propagate removals within one cycle. Hand-maintained ACLs are not acceptable for HR content.
- **Employment decisions are high-risk use.** Candidate ranking or screening is not in this blueprint. Summarising
  a candidate's submitted material for a recruiter is; anything that scores or filters people needs a dedicated
  assessment and human decision records before a manifest is written.
- **Residency.** HR data usually has a residency requirement: capabilities declare `residency`, the tenant
  declares its own, and model profiles for this pack are restricted to in-region deployments.

Platform features exercised: document-level ACLs, `restricted` clearance, residency rules, multi-step workflow
with compensation, self-scoped tools.

---

## 2. Manufacturing pack (`manufacturing_pack`)

| Capability | Type | Tier | Reaches |
|---|---|---|---|
| `mfg.yield.query` | agent | R1 | Semantic layer over production marts |
| `mfg.quality.investigate` | planned multi-step | R1 | Yield metrics + quality records + maintenance history + procedure knowledge |
| `mfg.sop.search` | retrieval | R1 | Standard operating procedures, versioned |
| `mfg.maintenance.workorder.create` | workflow | R2 | Maintenance system |
| `mfg.production.schedule.change` | workflow | R3, dual control | Manufacturing execution system |
| `mfg.equipment.setpoint.change` | — | **R4** | Declared so it is visible as prohibited; never executed by the platform |

"Find why production yield decreased and recommend next steps" — scenario T04 — becomes a planned request once
this pack is installed: read yield by line and shift, read defect records for the affected window, read
maintenance events, retrieve the relevant procedures, then synthesise. Four reads in parallel, one synthesis
step, no writes. The recommendation is text; acting on it is a separate, approved workflow.

What needs care:

- **Operational technology is out of reach.** The platform talks to business systems (MES, maintenance,
  quality), never to control systems. Set-point changes are tier R4. This is a safety boundary, not a policy
  preference.
- **Procedure versions matter.** Retrieval must return the procedure version in force for the line and date.
  `validUntil` removes a superseded procedure from retrieval the day it lapses, and citations show each
  document's version and update date; a question about what applied on a *past* date needs effective-date
  ranges as metadata filters, which this pack would be the first to require
  ([deep dive 03 §9](../deep-dives/03-knowledge-answers.md)).
- **Time-series volume.** Sensor data is queried through pre-aggregated measures in the semantic layer, with
  bounded windows. No tool returns raw telemetry.
- **Shift handover as a channel.** A scheduled summary is a workflow started by a service principal on a timer —
  the same request API, `subject_type = service`.

Platform features exercised: planner with parallel reads, R4 visibility, dual control, metadata-filtered
retrieval, service-principal callers.

A note on the planner for every future pack: declare a plan intent only for a combination of typed reads that
nobody could author in advance, with plan examples and a planner suite (08 §8.1, rules SF19 and K11). A
sequence that changes state is a workflow written with its process owner, and two independent questions in
one message need nothing declared at all ([deep dive 04 §3.1](../deep-dives/04-planning-and-execution.md)).

---

## 3. B2B2C pack (`b2b2c_pack`)

Partners (the "B2B" side) and their end customers (the "C" side) use capabilities offered by the enterprise.

| Capability | Type | Tier | Caller |
|---|---|---|---|
| `partner.catalog.search` | retrieval | R0 | Partner staff, end customers |
| `partner.order.status.read` | tool | R1 | End customer — own orders only |
| `partner.case.create` | workflow | R2 | End customer or partner agent |
| `partner.refund.request` | workflow | R3 | Partner agent; approval by enterprise staff |
| `partner.onboarding.assist` | agent | R1 | Partner administrator |

What needs care:

- **Two levels of tenancy.** The partner is the tenant (a Keycloak organization). The partner's end customers are
  subjects *within* that tenant with a customer-scoped role and an `account_id` attribute. Tools for end
  customers take no account identifier — it comes from the token, exactly like HR self-service.
- **External identities.** End customers authenticate through the partner's identity provider, federated per
  organization. The platform still sees one issuer and one token shape.
- **Anonymous callers do not exist.** A pre-sign-in assistant is a separate, public-data-only deployment with
  its own tenant and only R0 capabilities enabled.
- **Stricter defaults for external callers.** Lower rate limits and budgets per subject; content capture
  off; every reply through the output guards; refusals reveal nothing about what exists.
- **Channel policy.** A pack rule denies R2+ capabilities from channels the partner has not enabled.
- **Abuse.** External traffic will probe. The safety suite for this pack is larger, and a gate on it blocks
  activation.

Platform features exercised: organization-per-partner tenancy, identity federation, subject-scoped tools,
per-subject limits, pack policy by channel, northbound MCP for partners' own assistants.

---

## 4. What every future pack reuses unchanged

| Need | Already provided by |
|---|---|
| Sign-in, tenant, roles | Keycloak + `aep.auth` |
| "May this user do this?" | Role bindings + the baseline policy |
| "Must a human agree?" | Risk tier → approval obligation → payload-bound approval |
| Calling a system of record safely | Tool gateway: schemas, egress allow-list, idempotency, audit |
| Carrying the user's identity downstream | Transaction tokens |
| Answering from documents with citations | Knowledge service: a pack adds `KnowledgeSource` manifests, documents or a pushed source with its permission mapping, approved answers and test questions — no code. Every statement in an answer carries a quote the platform verified (08 §8.3, ADR-020) |
| Governed analytics | Semantic layer + the platform's semantic query service: a pack adds a `SemanticModel` manifest, verified queries and a benchmark — no code (08 §8.6) |
| Long-running, restart-safe processes | Workflow manifests on the durable engine |
| Cost control and attribution | Model gateway keys, execution budgets, `usage_daily` |
| Proof it works and keeps working | Evaluation suites and gates |
| Proof of what happened | Audit chain, traces |

The pattern that was first written inside the collections pack — two Python tools for Cube — has been lifted
into the platform as the semantic query service (ADR-019), because the parts that decide whether a number is
right are the same in every domain. `mfg.yield.query` is therefore a `SemanticModel` over the production
marts, its verified queries, a benchmark, and a copy of the reference analyst prompt. Two things these packs
need that the first release does not provide, and must not work around: a **minimum group size** for measures
that identify a person at small counts (HR pay and performance), and a **default period** on every
manufacturing model so that no question scans years of sensor aggregates (`defaults.dateRange`, which exists).
