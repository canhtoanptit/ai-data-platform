# Agentic Enterprise Platform — Design and Implementation Documents

This directory turns the brief in
[`AGENTIC_ENTERPRISE_PLATFORM_IMPLEMENTATION_SPEC.md`](../AGENTIC_ENTERPRISE_PLATFORM_IMPLEMENTATION_SPEC.md)
into an implementable design for this repository: a domain-agnostic **platform** (`aep/`), **use cases** that sit
on it as domain packs (`domain_packs/`), and a **plan** of fifty work packages written so that a coding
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
| Reviewing security | [04-security-governance](./platform/04-security-governance.md) — threat model, controls, and the scenario list S01–S42 |
| Adding a business use case | [08-domain-pack-sdk](./platform/08-domain-pack-sdk.md), then [usecases/02](./usecases/02-collections-pack.md) as the worked example, and the deep dives for what the domain expert and the analytics engineer must deliver: [01 §5–§6](./deep-dives/01-understanding-requests.md) (understanding requests), [02 §5–§6](./deep-dives/02-analytical-questions.md) (questions about numbers), [03 §5–§6](./deep-dives/03-knowledge-answers.md) (answers from documents) |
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
| [01 Sample pack](./usecases/01-sample-pack.md) | The conformance fixture: mock capabilities and the exact specification of scenarios T01–T17 |
| [02 Collections intelligence](./usecases/02-collections-pack.md) | The first business use case: this repository's data platform as a governed assistant over Cube |
| [03 Future packs](./usecases/03-future-packs.md) | HR, manufacturing and B2B2C described as packs, to show nothing in the platform is specific to one domain |

### Decisions — why

[Twenty decision records](./decisions/README.md), each with context, decision, alternatives, consequences,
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

Still to review, in order: approvals and governed writes, guardrails, identity and policy.

### Implementation — how it gets built

| Milestone | Work packages | Result |
|---|---|---|
| [M0 Foundation](./implementation/M0-foundation.md) | 0.1 – 0.3 | Project, local infrastructure, tenancy and audit storage |
| [M1 Identity, registry, contracts](./implementation/M1-identity-registry.md) | 1.1 – 1.4 | Verified callers; packs validated, versioned and discoverable |
| [M2 Understanding and routing](./implementation/M2-understanding-routing.md) | 2.1 – 2.4 | Requests classified and routed by a deterministic table |
| [M3 Tools, policy, audit](./implementation/M3-tools-policy-audit.md) | 3.1 – 3.3 | Policy-enforced execution; the first request answers end to end |
| [M4 Planning, orchestration, agents](./implementation/M4-planning-orchestration-agents.md) | 4.1 – 4.4 | Validated plans, a deterministic orchestrator, bounded agents |
| [M5 Durable workflows and approvals](./implementation/M5-durable-approvals.md) | 5.1 – 5.4 | Payload-bound approvals, Temporal, transaction tokens |
| [M6 Knowledge, analytics, memory, guardrails](./implementation/M6-knowledge-memory-guardrails.md) | 6.1 – 6.7 | ACL-filtered retrieval with quote-verified answers; calibration and the source check; pushed documents with synchronised permissions; the semantic query service; retention; taint |
| [M7 Observability, evaluation, operations](./implementation/M7-observability-evaluation-ops.md) | 7.1 – 7.5 | One trace per request; gates in CI; budgets; kill switch; feedback and review |
| [M8 Domain-pack enablement](./implementation/M8-domain-packs.md) | 8.1 – 8.3 | Signed packs; all seventeen scenarios; MCP adapter |
| [M9 Collections use case](./implementation/M9-collections-usecase.md) | 9.1 – 9.7 | Cube, API authorization, the pack, governed ingest, the portal |
| [M10 Enterprise hardening](./implementation/M10-hardening.md) | 10.1 – 10.5 | Northbound MCP, Kubernetes, Langfuse, token exchange, red team |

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
  step waits for an approval bound to the exact payload.
- **Identity is carried, not assumed.** The tenant comes only from the verified token. Tools reach first-party
  services with a two-minute, single-audience token minted after policy allows the call, so Cube and the data
  API apply row and column rules on the real user.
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
knowledge), Valkey (rate limits), OpenTelemetry with Grafana's stack (telemetry), Langfuse (optional LLM
engineering). Versions and licences are in [01 §5](./platform/01-architecture.md).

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
| Keycloak places the organization and attribute claims in access tokens as configured | WP-0.2 |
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
| **Approval** | A structured, expiring record bound by hash to the exact arguments that will run |
| **Transaction token** | A two-minute, single-audience token the platform mints so a first-party service can authorise on the user's identity |
| **Principal snapshot** | The stored identity facts a durable workflow is re-authorised against |
| **Taint** | A sticky mark that a run has read untrusted content; forces approval for any write |
| **Actor chain** | User → platform → agent → tool, recorded on every decision and audit event |
| **Inline / durable engine** | In-process execution for short read-only plans; Temporal for anything that writes, waits or must survive a restart |
| **Semantic layer** | Cube: named measures and dimensions with access rules, instead of model-written SQL |
| **Semantic model** | A pack's curated view of the semantic layer for the assistant: allow-listed members, the words users say, how values are found, verified queries |
| **Verified query** | A question with a typed query that a named person checked; offered to the agent as an example and shown on matching answers as a mark of trust |
| **Passage** | What the answering model is shown: a retrieved chunk joined to its neighbours, under a numbered label |
| **Verified quote** | Text the model cited that the platform found, character for character after normalisation, in the passage it named — the condition for a statement to reach the user |
| **Approved answer** | A short document a named expert verified for specific questions, with an expiry date; retrieved and cited like any passage and shown as approved |
| **Relevance gate** | The check, before any answer is generated, that the best retrieved passage clears a threshold calibrated for the deployment's embedding and reranker models |
| **Pushed source** | A knowledge source whose documents and permissions are delivered by the enterprise's own pipeline through the ingestion API |
| **Mock model** | A scripted OpenAI-compatible server behind the model gateway, so the stack runs with no credentials |
