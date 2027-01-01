# Agentic Enterprise Platform — Design and Implementation Documents

This directory turns the brief in
[`AGENTIC_ENTERPRISE_PLATFORM_IMPLEMENTATION_SPEC.md`](../AGENTIC_ENTERPRISE_PLATFORM_IMPLEMENTATION_SPEC.md)
into an implementable design for this repository: a domain-agnostic **platform** (`aep/`), **use cases** that sit
on it as domain packs (`usecases/`; the platform's own sample in `domain_packs/`), and a **plan** of seventy-five work packages written so that a coding
agent can build each one in a single session.

**Status: design complete; nothing here is implemented yet.** No existing file in the repository was changed to
produce these documents.

---

## Where to start

| You are | Read |
|---|---|
| Deciding whether this is the right design | [01-architecture](./platform/01-architecture.md), then the [decision records](./decisions/README.md) |
| About to hand work to coding agents | [implementation/00-plan](./implementation/00-plan.md) — the order, the rules, and the prompt to use |
| A coding agent given a work package | [00-plan §3 and §4](./implementation/00-plan.md), your work package, and only the sections it lists under "Read first" |
| Reviewing security | [04-security-governance](./platform/04-security-governance.md) — threat model, controls, and the scenario list S01–S94 |
| Adding a business use case | [08-domain-pack-sdk](./platform/08-domain-pack-sdk.md), [deep dive 10](./deep-dives/10-platform-and-use-cases-apart.md) for where it lives and how it is delivered, then [usecases/02](./usecases/02-collections-pack.md) as the worked example, and the deep dives for what the domain expert and the analytics engineer must deliver: [01 §5–§6](./deep-dives/01-understanding-requests.md) (understanding requests), [02 §5–§6](./deep-dives/02-analytical-questions.md) (questions about numbers), [03 §5–§6](./deep-dives/03-knowledge-answers.md) (answers from documents) |
| Operating it | [07-deployment-operations](./platform/07-deployment-operations.md) and [06-observability-evaluation](./platform/06-observability-evaluation.md) |

---

## The documents

### Platform — what is built

| Document | Answers |
|---|---|
| [01 Architecture](./platform/01-architecture.md) | What the components are, why each open-source subsystem was chosen and at which version, how a request flows, what is deliberately left out |
| [02 Contracts](./platform/02-contracts.md) | **Authoritative.** Every API, type, error code, state machine, policy input, event, metric name and configuration variable |
| [03 Data model](./platform/03-data-model.md) | **Authoritative.** Every table, index, role, grant and retention rule; the migration order |
| [04 Security and governance](./platform/04-security-governance.md) | Identity, delegation, policy, tenant isolation, approvals, prompt-injection defences, audit; mapping to the OWASP agentic and LLM top tens |
| [05 Runtime design](./platform/05-runtime-design.md) | How each module works — algorithms, edge cases, failure modes; the module layering |
| [06 Observability and evaluation](./platform/06-observability-evaluation.md) | Traces, metrics, logs, audit; evaluation suites and release gates; cost attribution |
| [07 Deployment and operations](./platform/07-deployment-operations.md) | Local Compose topology, configuration files, Make targets, Kubernetes topology, supply-chain rules, runbooks |
| [08 Domain packs and the Tool SDK](./platform/08-domain-pack-sdk.md) | Manifest reference, lifecycle, trust tiers, validation rules, how to add a pack |

### Use cases — what runs on it

| Document | Purpose |
|---|---|
| [01 Sample pack](./usecases/01-sample-pack.md) | The conformance fixture: mock capabilities and the exact specification of scenarios T01–T25 |
| [02 Collections intelligence](./usecases/02-collections-pack.md) | The first business use case: this repository's data platform as a governed assistant over Cube |
| [03 Future packs](./usecases/03-future-packs.md) | HR, manufacturing and B2B2C described as packs, to show nothing in the platform is specific to one domain |

### Decisions — why

[Twenty-six decision records](./decisions/README.md), each with context, decision, alternatives, consequences,
security implications and the conditions under which to revisit it.

### Deep dives — is each step good enough?

One document per step of the request flow: what leading platforms do, the alternatives for every sub-step,
best practice, who must be involved, and what changed in the design as a result.

| Document | Step | Outcome |
|---|---|---|
| [01 Understanding the request](./deep-dives/01-understanding-requests.md) | Intent, entities, clarification | Examples-first intents, lookup entities, a review loop (ADR-018, WP-7.5) |
| [02 Analytical questions](./deep-dives/02-analytical-questions.md) | Questions answered with a number, over the semantic layer | A platform semantic query service: curated model, values grounded in the caller's data, verified queries, platform-computed dates and comparisons, stated interpretation, stricter gates (ADR-019, WP-6.5) |
| [03 Knowledge answers](./deep-dives/03-knowledge-answers.md) | Questions answered from documents | Every statement carries a quote the platform verified; a relevance gate calibrated per deployment; an English keyword index with stemming that agrees with its queries; follow-ups rewritten before search; approved answers and expiry; documents pushed from source systems with permissions that can only narrow and cannot go stale silently (ADR-020, WP-6.6, WP-6.7) |

| [04 Requests that take more than one step](./deep-dives/04-planning-and-execution.md) | Compound requests, plans, workflows, the agent loop | Several requests in one message are split and each routed as the caller; what a model sequences only reads; plan arguments must come from the request; the planner can decline; agents stop repeating themselves and end with an answer (ADR-021, WP-4.5) |
| [05 Actions that change something](./deep-dives/05-governed-actions.md) | Confirmation, approval, exactly-once execution, undo, from finding to action | The requester confirms what was understood before anyone approves it; approvers are chosen from the arguments, told, and must be present; a write that was sent and not answered is settled, never called failed; an undo needs no second approval; agents propose and cannot act (ADR-022, WP-5.5 – 5.8) |
| [06 Guardrails and untrusted content](./deep-dives/06-guardrails-and-untrusted-content.md) | Text the platform did not write: where it enters, what a run that read it may still do, what reaches a screen, and how that is known to hold | The way out is computed from where a tool can connect, not declared; an agent that has read untrusted text sends nothing outside; taint is set by source trust and by what was actually returned, carried by conversations, and containable by a step with a closed output; every text of a result is checked — links must be ones the run was given; detectors are sensors with a watch-only mode; every pack is tested with a hostile model before release (ADR-023, WP-6.8 – 6.11) |
| [07 Identity, policy and tenant isolation](./deep-dives/07-identity-policy-and-tenant-isolation.md) | Who a request is for, what they may do, who decides that, and what keeps tenants apart — the step every other step relies on | A role, a group and an attribute count only in the tenant whose organization granted them; machine callers are registered to one tenant; an account can be locked at once and a mover's running work loses the role they lost; platform-wide actions belong to an operator tenant, and a tenant's own administrators grant within a ceiling and, where it matters, with a second person; every decision's input is kept so a policy change is replayed before release; stronger separation and residency are a cell; a tenant is provisioned by a checked procedure and removed with a report; the separation is audited and attempted on the running system every day (ADR-024, WP-1.5, WP-7.6 – 7.8) |
| [08 Knowing whether it is any good](./deep-dives/08-evaluation-and-observability.md) | After the answer: what is recorded, who reads it, what a gate can prove, what is promised in production, how a model change is handled | The use case's expert reviews a random sample of live answers inside the platform; failures have names; a judging model is validated before it decides anything; gates report their uncertainty and compare case by case; a quality objective per capability; content captured by reference; the outside store becomes an engineering workbench — Langfuse, Opik or MLflow (ADR-025, WP-7.9, WP-7.10) |
| [09 One console](./deep-dives/09-one-console.md) | Where the people around the assistant do their work: asking, confirming, approving, reviewing, owning a use case, administering a tenant, auditing, operating | One console, the platform's own, over the public interface: it adds no authority and holds no database or service credential, and the browser never holds a token; what a person decides is an endpoint under their own sign-in; a recent sign-in is asked for before the form, from one table; one renderer for text the platform did not write, under a strict content security policy; other consoles are linked, never embedded; a reviewer judges before they are told what others concluded; the use case's owner can read the figures (ADR-026, M11) |
| [10 The platform and its use cases apart](./deep-dives/10-platform-and-use-cases-apart.md) | Where the line runs between the platform and what is built on it, and how a developer, a pipeline and an agent get in | The platform's runtime is a compose project of its own; a use case lives in `usecases/` and is delivered as a release; the SDK is its own wheel; the interface description is a committed, compatibility-checked contract; Python and TypeScript clients are generated; `aepctl` signs a person in with the device grant beside the operator's `aep`; MCP is built from the capability registry, not generated (ADR-027, ADR-028, WP-4.6, WP-8.4, WP-8.5) |

Deep dive 08 is the first that is not a step of the request flow: it is about what happens to all the
others once people use them. Deep dive 09 is about the people around the assistant: the one place where they
work, and what that place may and may not hold.

Every step of the request flow has now been reviewed this way — and then the set was read as a whole, by
four independent readers: six requests followed from token to answer, every name checked against its one
definition, and the plan walked in build order. Reviews made one after another each change documents the
earlier ones relied on; that reading found where they no longer agreed, and the documents were corrected
(dated notes in [ADR-016](./decisions/ADR-016-one-execution-model.md),
[ADR-022](./decisions/ADR-022-governed-actions.md) and
[ADR-024](./decisions/ADR-024-identity-administration-isolation.md) say what changed and why).

### Implementation — how it gets built

| Milestone | Work packages | Result |
|---|---|---|
| [M0 Foundation](./implementation/M0-foundation.md) | 0.1 – 0.3 | Project, local infrastructure, tenancy and audit storage |
| [M1 Identity, registry, contracts](./implementation/M1-identity-registry.md) | 1.1 – 1.5 | Verified callers whose roles count only in their tenant; packs validated, versioned and discoverable; grants, held changes, switches and locks |
| [M2 Understanding and routing](./implementation/M2-understanding-routing.md) | 2.1 – 2.4 | Requests classified and routed by a deterministic table |
| [M3 Tools, policy, audit](./implementation/M3-tools-policy-audit.md) | 3.1 – 3.3 | Policy-enforced execution; the first request answers end to end |
| [M4 Planning, orchestration, agents](./implementation/M4-planning-orchestration-agents.md) | 4.1 – 4.6 | Validated plans, a deterministic orchestrator, bounded agents, compound requests; the platform's own runtime |
| [M5 Durable workflows and approvals](./implementation/M5-durable-approvals.md) | 5.1 – 5.8 | Payload-bound approvals routed by argument, the requester's confirmation, Temporal, unknown outcomes settled, notifications and the approvals report, proposed actions, transaction tokens |
| [M6 Knowledge, analytics, memory, guardrails](./implementation/M6-knowledge-memory-guardrails.md) | 6.1 – 6.11 | ACL-filtered retrieval with quote-verified answers; calibration and the source check; pushed documents with synchronised permissions; the semantic query service; retention; the guard pipeline and taint; what reaches the screen; outside hosts, bounded outputs and conversation taint; a detector that can be checked and a source owner's decisions; the containment check |
| [M7 Observability, evaluation, operations](./implementation/M7-observability-evaluation-ops.md) | 7.1 – 7.10 | One trace per request; gates in CI; budgets; kill switch; feedback and review; answers reviewed by the use case's expert, judges validated, a quality objective; the access report and policy replay; a tenant's life; the isolation check |
| [M8 Domain-pack enablement](./implementation/M8-domain-packs.md) | 8.1 – 8.5 | Signed packs; all twenty-five scenarios; MCP adapter; the interface description, the SDK wheel and generated clients; `aepctl` |
| [M9 Collections use case](./implementation/M9-collections-usecase.md) | 9.1 – 9.7 | Cube, API authorization, the pack (in `usecases/collections/`, delivered as a release; needs WP-8.4 and WP-8.5 from M8 and nothing of M11 until the portal), governed ingest, the portal |
| [M10 Enterprise hardening](./implementation/M10-hardening.md) | 10.1 – 10.5 | Northbound MCP, Kubernetes, the engineering workbench, identity hardening, red team |
| [M11 The console](./implementation/M11-console.md) | 11.1 – 11.8 | What a console needs from the interface; decisions under a sign-in and notices; the console's server and shell; Ask and Approvals; Review; Quality, Requests and Audit; tenant administration; the operator's pages. Numbered after M10; WP-11.1 to WP-11.5 are built before WP-9.6 |

The specification's initial build scope is complete at M4 plus the two knowledge work packages; its definition
of done is met at M8; M9 is the first business value.

---

## The design in one page

- **One front door, several paths.** Every request is understood (intents declared by description and examples;
  a small model chooses from that closed list when no exact match settles it)
  and then routed by a deterministic decision table to the cheapest path that can serve it: a direct tool call,
  a retrieval, one bounded agent, a pre-authored workflow, or a model-proposed plan. A message that holds
  several requests is split, and each part takes that route on its own — answered, asked about, or explicitly
  not started; never dropped.
- **Models propose; the platform decides.** A planner's output is a typed plan that is validated — capabilities
  were offered to it, the caller is authorised, the graph is acyclic, arguments fit their schemas and come from
  the request — before anything runs. The orchestrator that executes it is a pure state machine with no model
  in it. The planner runs only for intents a pack declares, and it can decline.
- **One choke point.** Everything that executes goes through the capability invoker and the tool gateway:
  schema validation, policy, approval, idempotency, rate limit, timeout, output validation, audit — in that
  order, every time.
- **What a model sequences only reads; workflows write.** An agent may call only read-only capabilities, and
  only those both its manifest and the user's rights allow; a model-written plan is held to the same rule.
  Anything that changes state is a durable workflow, authored with its process owner, whose side-effecting
  step waits for an approval bound to the exact payload. An agent that finds something to do proposes it;
  the user starts it as their own request.
- **A write is confirmed, approved, done once, and honest about its outcome.** Values taken from a sentence
  or proposed by a model are shown, resolved, to the person who asked before anyone else is bothered. The
  approvers come from a table over the arguments, are told, and must have signed in recently to decide. A
  call that was sent and not answered is replayed with its key or looked up — never reported as a failure
  that invites a repeat — and an undo does not wait for a second approval.
- **Identity is carried, not assumed.** The tenant comes only from the verified token, and so do the caller's
  roles — read from that tenant's own entry, because a person can belong to several. Tools reach first-party
  services with a two-minute, single-audience token minted after policy allows the call, so Cube and the data
  API apply row and column rules on the real user. A tool that reaches a third-party system with a credential
  of its own must say what that credential can reach.
- **Two levels of administration, and nobody opens alone what matters.** What every tenant shares — pack
  releases, the kill switch, tenants themselves — is administered only from the operator tenant. A tenant's
  own administrators bind permissions within a ceiling; a sensitive grant or a loosened safeguard waits for a
  second person, and so does an operator enabling a pack that hands out a sensitive permission, or purging a
  tenant — while anything that tightens or stops takes effect at once. An account can be locked in seconds,
  work it started does not write, and a lock that leaves a tenant with no administrator is reported to the
  operator, who can always undo it.
- **Isolation is checked, not assumed.** Forced row-level security under explicit tenant arguments, a cache
  whose values name their owner, a key per tenant — and a daily audit of the database's catalogue plus an
  attempt, between two canary tenants, to cross every layer. A tenant that needs more gets a cell: a complete
  deployment of its own.
- **Numbers come from a governed model, and the platform does the careful parts.** A question about figures
  becomes a typed query over a curated semantic model — never SQL. The platform checks every filter value
  against the caller's own data, resolves dates, computes differences and shares, recognises queries a named
  person has verified, and states in words what was run. The model chooses members and writes the sentence.
- **Answers from documents show their evidence.** A knowledge answer is a list of statements, each with a
  verbatim quote the platform found in a passage the caller may read; a statement without one is removed. A
  question the documents are not about is declined before any answer is written, by a threshold measured on
  the deployment's own models. Permissions come with each document from its source and stop being trusted
  when they are too old.
- **Untrusted content is contained structurally.** The model that reads documents has no tools; the planner
  sees no content; a run that has read untrusted content cannot write without a human.
- **English only.** Requests, documents, answers, templates and test sets are English; the keyword index uses
  PostgreSQL's English configuration. Locale handling remains a mechanism — a `locale` field and one message
  file per locale — with one language shipped, so a second language would be content plus a redesign of the
  keyword index (ADR-020), not a rewrite.
- **Use cases are packages.** A domain pack is manifests plus optional tools against a tiny SDK. Installing one
  changes no platform code, and its policies can only tighten.

Open-source subsystems: Keycloak (identity), Open Policy Agent (authorization), LiteLLM (model gateway), Cube
(semantic layer), Temporal (durable execution), LangGraph (agent loop), PostgreSQL with pgvector (state and
knowledge), Valkey (rate limits), OpenTelemetry with Grafana's stack (telemetry), and optionally an engineering
workbench for prompts and traces — Langfuse, Opik or MLflow. Versions and licences are in [01 §5](./platform/01-architecture.md).

---

## Building it with coding agents

1. Work packages are in dependency order in [00-plan §1.1](./implementation/00-plan.md). Start one only when
   everything it depends on has merged; packages with no path between them can run in parallel in separate
   worktrees.
2. Give an agent **one** work package with the prompt in 00-plan §6. It reads the rules, its package and the
   listed sections — not the whole set.
3. Each package ends with acceptance commands and a report with real output. Review against the acceptance
   list; for the packages 00-plan §1.2 marks as security- or correctness-critical, use the stronger model and
   a second, independent reviewing agent.
4. The contract documents are the source of truth. When an implementation finds one wrong, the fix to the
   document is part of the same change.

---

## What was verified, and what an implementer must still confirm

Versions, licences and configuration keys were checked against vendor documentation and registries on
2026-12-06. A few facts could not be confirmed from documentation alone; each is turned into an explicit,
tested step in a work package rather than assumed:

| To confirm | Where |
|---|---|
| Every container image tag pulls; then pin by digest (two tags in particular: Temporal's and Grafana's) | WP-0.2, WP-5.2 |
| Keycloak, four facts the identity design rests on: a role assigned to an organization's group is reported inside that organization's entry of the access token; which of organizations, their groups, role assignments and memberships survive realm export and import; that a client-credentials token carries `client_id` (and whether it carries an organization claim); that a user cannot change their own group membership. If the first is false in the pinned version the fallback changes the seed and the packs' defaults and is the user's decision, not the implementer's | WP-0.2 (the four tests and the stop condition); deep dive 07 §9 |
| Six Cube behaviours: metadata visibility under member-level rules, the authorization header form, the missing-claim case, segments through a view, case sensitivity of `contains`, and — a blocker if it fails — row-level rules on a dimension-only query | WP-9.1 |
| LiteLLM: caller-supplied key values, the budget-refusal response, where cost is reported, spend-log access | WP-7.3 |
| `cosign verify-blob` flags for the pinned version | WP-8.1 |
| The LangGraph, Temporal and MCP SDK calls against their pinned versions — all three moved recently | WP-4.4, WP-5.2, WP-8.3 |
| The OpenTelemetry GenAI attribute names, which are still in development status | WP-7.1 (isolated in one file) |
| The similarity thresholds for example matching, which depend on the embedding model in use | WP-2.3 (constants), WP-7.2 (`fast_path_precision` gate); the similarity fast path stays off until confirmed |
| The go-live targets for understanding (accuracy, accepted-error rate, out-of-scope recall) against real questions from each use case | deep dive 01 §6; WP-9.7 for collections |
| The go-live targets for metric answers (result accuracy, wrong-answer rate, decline accuracy) on a live model profile, and a named analyst's sign-off on each verified query | deep dive 02 §6; WP-9.7 for collections |
| The go-live targets for knowledge answers (candidate recall, unsupported-answer rate, faithfulness, quote validity) on live embedding, reranker and answering profiles — and how often a real model's quotes fail exact verification | deep dive 03 §6; WP-9.4 and the nightly live run |
| Keyword retrieval quality without BM25 (PostgreSQL's ranking has no term rarity) — the retrieval suite decides whether it is needed | WP-6.1, WP-7.2; ADR-020 "Revisit when" |
| Docling's table and layout quality on the enterprise's own documents; the gateway's provider prefix for rerank endpoints | WP-6.7; 07 §3.3 |
| Real policy text, real approved answers signed by the policy owner, and the data owner's sign-off on who can read what (`aep knowledge check`) | deep dive 03 §6 |
| How reliably a live classifier splits a message into parts without splitting single requests, and whether the three-word joining rule is the right threshold | deep dive 04 §6; WP-7.2 (`compound_recall`, `false_split_rate`); WP-9.7 for collections |
| How often a live planner respects the values rule on its first attempt, and how useful an agent's answer on its announced last step is | deep dive 04 §6; WP-7.2 (`valid_rate`, `pass_k`, stop reasons) |
| With each use case's process owner: which sequences are processes to be authored as workflows — and the decision that a model-written plan never writes | deep dive 04 §5–§6; ADR-021 "Revisit when" |
| With each system-of-record owner: that it honours an idempotency key or offers a look-up, a version to write against and an undo — and how often real calls end unanswered | deep dive 05 §5–§6; WP-5.6; rule SF20 |
| With each control owner: the route table, the evidence, the acknowledgements and the sign-in age; then, from real use, how long approvers take, how often requesters cancel at confirmation, and whether the fifteen-minute and five-second starting values are right | deep dive 05 §3.14, §6; WP-5.7 (`aep approvals report`, the drill) |
| That the identity provider issues `auth_time` and honours `max_age` on re-authentication for the portal client | WP-0.2, WP-5.1, WP-9.6 |
| With the security owner: the list of internal hosts, the link allow-list and the choice (and licence) of a detector, if any; then, from real use, the false-positive rate of each guard on the tenant's own text before any setting is moved to `enforce` | deep dive 06 §5–§6; WP-6.10; `aep guards evaluate`, `aep guards report` |
| With each knowledge source's owner: whether it is `trusted`, and the sentence that says who may publish and who reviews; with the data protection owner: the identifiers of each domain | deep dive 06 §3.3, §5; rules SF28, SF30 |
| How often real documents trip the screening patterns, what a detector costs in latency, and how many answers lose a link or a value they should have kept | deep dive 06 §9; first deployment |
| With the identity team: the groups that carry each role, who decides their membership, that directory mappers target one organization, and that the leaver process calls the lock; with each tenant: who its first two administrators are | deep dive 07 §5–§6; WP-0.2; WP-7.7 (provisioning) |
| With the security owner and each tenant's access owner: which permissions are sensitive beyond what the platform computes, which principals are too broad to hold them, and how often the access report is reviewed | deep dive 07 §3.8, §3.10; WP-1.5, WP-7.6 |
| With each owner of a third-party system a tool reaches with its own credential: the sentence that says what that credential can read or change and why every holder of the capability may have it | deep dive 07 §3.5; rule SF31 |
| With counsel and each tenant: the residency a tenant requires, the grace period before a purge, how long backups and the provider keep data after it, and the conditions under which an operator may read a tenant's data | deep dive 07 §3.11, §3.12, §3.13; WP-7.7 |
| The starting values of this step — 30 s lock cache, 15 min sign-in age for administration, 72 h for a held change, 30 days of decision inputs, 20 concurrent workflows per tenant, 30 days before a purge — against real use | deep dive 07 §9; first deployment |
| Whether the pinned Temporal offers task-queue fairness keyed by tenant, and under which option name | WP-5.2 |
| With each owner of a system the assistant reads on a person's behalf: that its row and column rules key on the *level* the platform sends (derived from the pack's permissions), and that the same people hold the matching roles on any path that reaches the system directly | usecases/02 §3, §15; 02 §18 |
| With each use case's owner: who its one or two experts are and that they have about an hour a week per capability; the first list of failure modes; and — after four weeks of use, not before — the quality objective | deep dive 08 §5–§6; WP-7.9, WP-7.10 |
| With each tenant's security owner: whether what a model was shown may be kept by reference, for how many days, and who may read it | deep dive 08 §3.3; WP-7.1, WP-7.9 |
| Which engineering workbench a deployment uses — the one it already runs, where there is one (Langfuse, Opik or MLflow) | deep dive 08 §3.2, §9; WP-10.3 |
| The starting values of this step — 30 answers a week, 0.80 for a judge's two rates, 14 days of captured content, a ticket 60 days before a model retires — against real use; and counsel's reading of whether a use case falls under the EU Act's high-risk list | deep dive 08 §9; first deployment |
| The timeout of the proxy or gateway in front of the API, against `AEP_SYNC_TIMEOUT_S`; and that every client follows a `202` for a read as it does for an approval | 02 §5.1; WP-3.3, WP-9.6 |
| For each use case, the list of things only its people can supply before it goes live | usecases/02 §15 for collections |
| Accepted, with rules: the endpoints that let a use case team start a release's evaluation and containment check and read its runs (one service client per use case team in the operator tenant); settled by the platform: a command-line token cannot decide. Still open: the policy bundle built from the registry, `aepctl open`, a use case's own development users | deep dive 10 §3.3, §9; WP-8.1, WP-8.5 |

Regulatory statements in 04 §11 are context for a conversation with counsel, not legal advice.

---

## Glossary

| Term | Meaning here |
|---|---|
| **Capability** | A routed, policy-governed unit of "what can be done". Implemented by a tool, a retrieval, an agent or a workflow. |
| **Tool** | One bounded integration operation behind the tool gateway |
| **Agent** | A bounded, read-only tool-calling loop with an allow-list |
| **Compound request** | One message that holds several separate requests. Each part is routed, authorised and answered on its own |
| **Plan intent** | An intent declared `strategy: plan`: the only kind of request a model writes a plan for, over that intent's own read-only capabilities |
| **Process owner** | The person accountable for a business process, who states the steps of each authored workflow |
| **Workflow** | A human-authored, deterministic plan; compiles to the same `Plan` a planner produces |
| **Plan** | A typed graph of capability invocations with bindings between them |
| **Domain pack** | A versioned bundle of manifests (and optionally tools) that delivers a use case |
| **Registry** | The store of pack releases and their lifecycle; the only source of what is callable |
| **Capability invoker** | The single code path through which anything executes |
| **Tool gateway** | The thirteen-step pipeline around every tool call |
| **Policy decision point** | Open Policy Agent, asked before every governed action; fails closed |
| **Risk tier** | R0 public read … R4 prohibited; drives approval and durability |
| **Approval** | A structured, expiring record bound by hash to the exact arguments that will run; decided by someone other than the requester |
| **Confirmation** | The requester's own decision on the resolved action, asked when its values came from a sentence or a model; a stage of the same record, before approval |
| **Route** | An entry of a capability's approval table: a condition on the arguments, the principals who may approve and how many must |
| **Control owner** | The person in risk, compliance or audit who owns an approval: its routes, evidence, acknowledgements and periodic review |
| **Unknown outcome** | The state of a write that was sent and not answered. Settled by replay, by a look-up or by a person — never reported as failed |
| **Reconcile** | A read-only look-up a write capability declares, answering whether the action happened |
| **Proposed action** | A capability and arguments an agent returns for its user to start: checked, stored, inert until pressed |
| **Transaction token** | A two-minute, single-audience token the platform mints so a first-party service can authorise on the user's identity |
| **Principal snapshot** | The stored identity facts a durable workflow is re-authorised against |
| **Taint** | A sticky mark that a model in a run may have read text an outsider could have written; forces approval for any write or outside call, and stops an agent calling outside |
| **Trusted source** | A knowledge source whose owner states who may publish to it and who reviews it; reading it does not taint. For a source that is not shipped inside a pack, each tenant must accept the statement |
| **Bounded output** | An output that can only choose among values its author listed — booleans, short enumerations, small integer ranges; the one way a step can read untrusted text without tainting what follows inside the enterprise |
| **External capability** | One whose tool can connect to a host outside the enterprise — computed from its egress list. Reading through it is sending |
| **Detector** | A classifier that scores how likely a text is an attack. A sensor: nothing depends on it being right |
| **Finding** | What a guard recorded at a boundary: stage, guard, label, action; reviewable, with a verdict |
| **Containment check** | A run of every capability of a pack with a model that is hostile by construction, asserting that nothing is written, sent outside or rendered |
| **Actor chain** | User → platform → agent → tool, recorded on every decision and audit event |
| **Operator tenant** | The one tenant from which platform-wide actions — pack releases, the kill switch, tenants, machine callers — may be taken. Elsewhere the same permission has no effect |
| **Tenant administrator / access administrator** | A tenant's own two administrative roles: settings and switches; and who may do what — bindings, locks, the access report |
| **Sensitive permission** | One whose grant waits for a second person and cannot go to a broad principal: platform permissions, wildcards, what a pack marks, and what gates an R3 or restricted capability |
| **Held change** | An administrative change stored until a different person confirms it; checked again when confirmed; expires. Sensitive grants, loosened security settings, enabling a pack that hands out a sensitive permission, and the purge of a tenant |
| **Purge role** | The database role that removes a departed tenant's rows. Used for nothing else, held by no running service, and admitted by row security only to the one tenant it is removing — and only while that tenant is offboarding, past its grace period and authorised by two operators, so its credential alone deletes nothing |
| **Subject record** | What the platform last saw of a subject — roles, groups, attributes, when — used to narrow running work and to report who can do what |
| **Subject lock** | The platform's own "stop this account now": refused at sign-in within seconds and before every durable step; lifted by someone other than the locker |
| **Service client** | A machine caller, registered to exactly one tenant; it may do work, never administer |
| **Shared access basis** | The sentence a tool with its own credential must carry: what that credential reaches in the target system and why every caller may have that |
| **Cell** | One complete deployment in one region. A tenant lives in one; residency and stronger separation are met by another cell |
| **Isolation audit / isolation check** | A read of the database catalogue for what separation requires, and an attempt by one canary tenant to reach another through every layer; daily, after each deployment, at provisioning |
| **Access report** | Counts and identifiers of who holds what in a tenant, what is unused and who is dormant; read and attested by the tenant's access owner |
| **Policy replay** | Evaluating a candidate policy bundle over the stored inputs of real decisions and listing every decision that would change |
| **Inline / durable engine** | In-process execution for read-only plans; Temporal for anything that writes, waits for a person or must survive a restart. What a plan does selects the engine, never how long it may take: a read that outlasts the caller's wait is answered `202` and finishes inline |
| **Downstream group** | What a system of record's own access rules key on. A tool may declare which group each of its pack's permissions stands for; the platform then sends those groups, not the caller's roles, so the tenant's role bindings decide what a caller reaches there |
| **Semantic layer** | Cube: named measures and dimensions with access rules, instead of model-written SQL |
| **Semantic model** | A pack's curated view of the semantic layer for the assistant: allow-listed members, the words users say, how values are found, verified queries |
| **Verified query** | A question with a typed query that a named person checked; offered to the agent as an example and shown on matching answers as a mark of trust |
| **Passage** | What the answering model is shown: a retrieved chunk joined to its neighbours, under a numbered label |
| **Verified quote** | Text the model cited that the platform found, character for character after normalisation, in the passage it named — the condition for a statement to reach the user |
| **Approved answer** | A short document a named expert verified for specific questions, with an expiry date; retrieved and cited like any passage and shown as approved |
| **Relevance gate** | The check, before any answer is generated, that the best retrieved passage clears a threshold calibrated for the deployment's embedding and reranker models |
| **Pushed source** | A knowledge source whose documents and permissions are delivered by the enterprise's own pipeline through the ingestion API |
| **Mock model** | A scripted OpenAI-compatible server behind the model gateway, so the stack runs with no credentials |
