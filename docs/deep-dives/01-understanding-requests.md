# Deep dive 01 — Understanding the request

How the platform works out what a user wants (the intent), which values they named (the entities), and what to
do when it is not sure. This document compares the step with how leading platforms handle it, lays out the
alternatives for every sub-step, and records what changed in the design as a result.

- **Reviewed:** 2026-12-06, against vendor documentation and published research (sources at the end).
- **Decision record:** [ADR-018](../decisions/ADR-018-understanding.md).
- **Authoritative design after this review:** [05 §3–§4](../platform/05-runtime-design.md),
  [02 §8](../platform/02-contracts.md), [08 §8.1–§8.2 and §12](../platform/08-domain-pack-sdk.md).
- **Work packages affected:** WP-1.2, WP-2.3, WP-2.4, WP-3.3, WP-7.2, and the new WP-7.5.

---

## 1. Findings in brief

1. **Leading platforms no longer ask builders to write trigger phrases or rules.** A builder describes each job
   in plain language, adds example questions, and a language model picks among the described jobs. Deterministic
   logic is kept for what happens *after* the choice.
2. **Domain experts are required, on every platform.** What changed is their task: they no longer write
   training phrases or rules; they write descriptions, vocabulary, example questions and test questions, and
   they review what real users asked. A use case launched without them fails on vocabulary and scope, not on
   technology.
3. **The first version of this design had the right skeleton and five gaps.** The skeleton — the model may only
   choose from the installed list, it never supplies values, and a deterministic table decides the path — matches
   the hybrid pattern the industry has converged on. The gaps:

   | Gap | Why it would have blocked a real use case |
   |---|---|
   | Regular-expression patterns were the main way to declare an intent | Only developers can write them; they break on paraphrase and on a second language |
   | Entity values came only from static files | Real entities (customers, suppliers, employees, products) live in systems of record and change daily |
   | Candidates were pre-filtered by word overlap | Fails on synonyms and paraphrase once a tenant has many intents |
   | The feedback and review loop was one sentence in the evaluation chapter | No table, no endpoint, no owner: nothing would have been built |
   | No procedure for bringing a use case on board | Nobody was told what the domain expert must deliver, or when the use case is ready |

4. **All five are now closed in the design** (§4). Nothing in the security model was relaxed to do it.

---

## 2. What leading platforms do

| Platform | How it decides what the user wants | What the builder writes | What stays deterministic | How it is tested and improved |
|---|---|---|---|---|
| **Microsoft Copilot Studio** | *Generative orchestration*: a model reads the name, description and parameters of every topic, tool and knowledge source and builds a plan; one message can trigger several. The older *classic* mode matches trigger phrases. | Names and descriptions (the description carries most weight), instructions | Topics with fixed steps; classic mode for strict routing | Test sets (up to 100 cases) written by hand, generated, or drawn from production *themes*; analytics group real questions and show unanswered ones |
| **Salesforce Agentforce** | A router model picks a subagent (formerly "topic") from its *classification description*; inside it, the model picks actions from their names, descriptions and inputs | Classification description, scope ("your job is… you cannot…"), instructions, action descriptions | Six documented "levels of determinism", ending in variables, deterministic actions and a script language | Testing Center: batch tests from CSV with the expected topic and actions per utterance |
| **Google Conversational Agents** | Generative *playbooks* route and handle open tasks; classic *flows* use intents and pages | Playbook goals, instructions and examples; intents for flows | Flows for sequential data collection and validation; a generative agent steers between them | Example conversations and test cases per playbook |
| **Rasa (CALM)** | "Intentless": a model reads the whole conversation and outputs *commands* — start this flow, set this slot. It can only choose flows that exist; only the best-matching flows are put in the prompt. | Flow descriptions and slot descriptions | All business logic lives in flows; the model never improvises a step | End-to-end test conversations |
| **Databricks Genie** | A model answers over a curated space; it matches the question to verified example queries and to sampled column values | Table and column descriptions, synonyms, a small set of instructions, example queries | The verified queries; the catalog's access rules | *Benchmarks* written before building, re-run after each change; a monitoring tab with real questions and down-votes |
| **Snowflake Cortex Analyst** | A model generates a query from a semantic model; a *verified query repository* is reused for similar questions | Semantic model with descriptions and synonyms; verified question–query pairs | The semantic model; role-based access | Suggested verified queries from frequent real questions |
| **Amazon Bedrock AgentCore** | With many tools, a semantic search over tool descriptions returns the few relevant ones before the model chooses | Tool descriptions | — | — |
| **Anthropic tool search** | Tool definitions are deferred and found by search when needed; Anthropic reports tool-selection accuracy on large tool sets rising from 79.5 % to 88.1 % for one model, with far fewer tokens | Tool descriptions | — | — |

### What they have in common

1. **The unit a builder declares is a described job** — a name, when to use it, when not to, example questions
   and typed inputs. Not a regular expression, not a trained classifier.
2. **A language model does the choosing, from a closed list.** No platform lets the model invent a job.
3. **With many jobs, candidates are retrieved first** (by meaning, not by word overlap) and only those are
   shown to the model.
4. **Values come from data.** Low-variety values are listed or sampled; high-variety values are found by
   searching the real column or system. The model does not make them up.
5. **Deterministic logic is kept for the process after the choice** — collecting inputs, validation, approvals.
   Every vendor now describes its product as a hybrid.
6. **A test set of real questions exists before go-live** and is re-run on every change.
7. **Someone who knows the domain curates continuously**: they read what users actually asked, especially the
   failures, and add descriptions, examples and verified answers.

---

## 3. Step by step — alternatives, best practice, and what this design does

### 3.1 Declaring what can be asked

| Option | Strength | Weakness |
|---|---|---|
| Regular expressions and keyword rules | Free, instant, exact | Developer-only; brittle to paraphrase; one set per language |
| Trained classifier on labelled phrases (classic NLU) | Fast and cheap at run time | Needs hundreds of phrases per intent and retraining; poor on unseen wording |
| Description plus examples, chosen by a model | Authored in plain language by a domain expert; robust to paraphrase and language | One model call when no fast path applies; quality depends on distinct descriptions |
| No intent layer: the model sees every tool and picks | Least authoring | No place for domain wording, clarifying prompts or scope; degrades with many tools; harder to test |

**Best practice.** Description plus examples, with rules as an optional accelerator for unmistakable phrasings.
Descriptions must be distinct: overlapping jobs are the main cause of misrouting on every platform reviewed.

**This design.** An `Intent` manifest (08 §8.1) now needs a description and examples. `notFor` states the
nearest confusion ("questions about one case go to case lookup"). `negativeExamples` are sentences that look
similar but belong elsewhere. `patterns` are optional. The intent layer is kept — it is where the use case's
wording, its entities and its clarifying questions live, and it maps to Agentforce's subagent and Rasa's flow.

### 3.2 Normalising the text

Lower-casing, Unicode normalisation and diacritic folding are applied only for *matching* (rules, aliases,
exact examples); the model and the embedding receive the original text. It keeps a name typed with or without
an accent, or in a different case, from being treated as two values. Unchanged from the first design (05 §3.1).

### 3.3 Fast paths that need no model

| Path | When it applies |
|---|---|
| Structured invocation (`invoke`) | A button or form in a channel: no language to understand. Writes that must never start from a sentence use only this. |
| Pattern match | Unmistakable phrasings and identifiers ("case 7001") |
| Exact example match | The message equals an example after folding — typical of suggestion chips in the portal |

**Best practice.** Keep them, but never depend on them for coverage. Measured as `fast_path_share`; their
precision is gated (`fast_path_precision` ≥ 0.99).

### 3.4 Finding candidates

| Option | Strength | Weakness |
|---|---|---|
| Send every intent to the model | Simple; fine up to a few dozen | Cost and accuracy degrade as the list grows |
| Word-overlap pre-filter | No extra call | Fails on synonyms and paraphrase |
| Embedding similarity to example sentences | Works across paraphrase and synonyms; one cheap call | Blind to negation and near-miss wording; thresholds depend on the embedding model |
| Trained small classifier with uncertainty | Fastest; research reports within 2 % of a large model's accuracy at half the latency when only uncertain cases go to the model | Needs training data and retraining per pack |

**Best practice.** Retrieve by meaning, then let the model decide. Use similarity alone to *accept* only where
measured precision is very high.

**This design.** An in-memory index of every enabled intent's examples (05 §3.6). The message is embedded once;
the nearest examples select at most 15 candidate intents and become the few-shot examples in the prompt.
Accepting on similarity alone is available per tenant but **off by default**, because the threshold must be
calibrated for the embedding model in use. A trained classifier is not used: the volume of an internal
assistant does not justify a training pipeline per pack.

### 3.5 Choosing

A small, fast model receives the candidates — id, title, description, `notFor`, the nearest examples — and
returns up to three choices, the entity text it found, and whether the request needs several steps.

Constraints kept from the first design, because they are what make the step safe:

- the output schema restricts the choice to the candidate ids plus `none`;
- the prompt contains no data and no capability internals;
- entity output is **text copied from the message**, never a value.

### 3.6 Confidence, and when to ask

| Option | Note |
|---|---|
| Trust the model's stated confidence | Simple; stated confidence is only loosely calibrated |
| Agreement between independent signals | More robust, but two weak signals disagreeing causes needless questions |
| Thresholds validated on a test set | The practical answer: measure how often an accepted choice is wrong and tune |

**Best practice.** Fixed thresholds, checked against real questions; ask one precise question instead of
guessing; show the user how the request was understood.

**This design.** Thresholds unchanged (accept at 0.80, unknown below 0.50, ask when the top two are within
0.15). Two new gated metrics check that they hold: `accepted_error_rate` (accepted and wrong; target ≤ 2 %) and
`out_of_scope_recall` (out-of-scope questions correctly declined; target ≥ 90 %). The response already carries
`routing.intent` and `routing.entities`, so a channel can show "Understood as: …".

### 3.7 Entities — find the text, resolve the value, disambiguate

| Kind of value | Examples | Best practice | This design |
|---|---|---|---|
| Closed, small | Status, bucket, region | List with aliases | `enum`, `gazetteer` (pack file) |
| Patterned | Case number, SKU, email | Pattern | `regex` |
| Numbers and dates | "50 units", "last quarter", "Q2" | Deterministic parser in the user's timezone | `number`, `quantity`, `date_expression` |
| Open, from a system of record | Customer, supplier, employee, product | Search the real data, as the user | **New:** `lookup` |
| Values inside an analytical question | "cure rate for the late-stage team" | Sample or search column values | Handled by the analyst agent, not here (see §9) |

How `lookup` works (05 §4.5): the model or a mention pattern supplies the *text* ("Acme"); routing passes it to
a read-only search capability the pack declares, executed through the normal invoker **as the caller**. One
match resolves the entity. Several matches produce a question with the matching labels as options. No match is
reported back in the user's own words. Because the search runs with the caller's rights, a user can never be
shown — or disambiguate between — records they may not see.

Rejected alternative: letting the model return a normalised value. It is the cheapest to build and the reason
assistants invent customer ids.

### 3.8 Out of scope

| Option | Note |
|---|---|
| Refuse and list what is supported | Honest; right default for a governed platform |
| Fall back to a general knowledge search | Helpful for "anything" questions; vague questions never get a clarifying question |
| Fall back to a general chat model | Answers anything, grounded in nothing; not acceptable here |

**This design.** Refusal with the caller's real catalogue stays the default. A tenant may now set
`routing.fallback_intent` to a read-only knowledge or agent intent (02 §3.4); it is used only when nothing else
matched. Research is consistent that out-of-scope detection is where both small and large models are weakest,
which is why every routing dataset must contain out-of-scope sentences.

### 3.9 Follow-ups

The last two turns are given to the model so "and for Da Nang?" resolves. A reply to a clarifying question is
matched first against the options or the missing entity only, without a model. Unchanged.

### 3.10 Measuring

Three suite types cover this step (06 §6.2): `intent`, `entity`, `routing`. Each case names the user it runs
as, so authorisation is part of the measurement. New rules:

- cases must not repeat an intent's examples (that measures memory, not understanding) — validation rule K4;
- at least 10 cases per routable intent and 10 out-of-scope cases before a production activation — rule K3;
- mock mode proves the platform; live mode proves the models and prompts. Thresholds are set in advance.

### 3.11 Improving from real traffic

Before this review the loop was a sentence. It is now specified (WP-7.5):

1. Users can rate an answer (`PUT /v1/requests/{id}/feedback`).
2. For tenants that opt in, a job collects the requests worth a human look: unsupported, ambiguous, answered by
   the fallback, classified while the model was down, rated down, plus a 2 % sample of accepted ones.
3. Identical questions are merged and counted, so the queue is ordered by how often something was asked.
4. A reviewer labels each with the intended intent or "out of scope".
5. Labelled items are exported as dataset lines and suggested examples for the pack. A person commits them; the
   pack is re-released through the normal evaluation gate.

Changes to how requests are understood therefore go through the same review and gate as any other pack change.
Editing examples live in a console, without a release, is deliberately left for later (§9).

---

## 4. What changed in the design

| Area | Before | After | Where |
|---|---|---|---|
| Declaring an intent | Patterns, a few examples | Description and examples required in practice; `notFor`, `negativeExamples`; patterns optional | 08 §8.1 |
| Fast path | Pattern match | Pattern match or exact example match | 05 §3.2 |
| Candidates | Up to 40, word-overlap filter | Up to 15, chosen by example similarity; word overlap only if embeddings are unavailable | 05 §3.4, §3.6 |
| Model prompt | Id, description, first three examples | Id, title, description, `notFor`, nearest three examples, nearest negative examples | 05 §3.4 |
| Model outage | Rules only | Rules, then a unanimous similarity match, flagged as degraded | 05 §3.5 |
| Open entities | Not possible | `lookup` through a read-only capability, as the caller; ambiguous matches become options | 08 §8.2, 05 §4.5, 02 §8.6 |
| Nothing matched | Always refuse | Refuse, or the tenant's fallback intent | 02 §3.4, 05 §3.5 |
| Feedback | Mentioned | Endpoint, table, review queue, export | 02 §5.9, §6; 03 §11; WP-7.5 |
| Readiness | Not defined | Coverage rules K1–K4 as validation warnings a reviewer must clear | 08 §12, §9 |
| Metrics | Accuracy, macro F1, abstention | Plus accepted-error rate, out-of-scope recall, fast-path share and precision, clarification rate | 06 §6.2 |

The cascade after the change:

```mermaid
flowchart TD
    M[Message] --> PC{Reply to a pending question?}
    PC -- "yes, fills the gap" --> RES[Resume the stored intent]
    PC -- no --> RU{One intent by pattern or exact example, required entities found or asked for?}
    RU -- yes --> A1[Accept at 0.95 · no model call]
    RU -- no --> SIM[Embed the message · nearest examples]
    SIM --> FA{Fast accept enabled and unanimous?}
    FA -- yes --> A2[Accept at 0.90 · one embedding call]
    FA -- no --> LLM[Small model chooses among at most 15 candidates and returns entity text]
    LLM --> EX[Extractors turn text into values]
    EX --> FB{Nothing at or above 0.50?}
    FB -- "yes, fallback set" --> A3[Fallback intent]
    FB -- otherwise --> OUT[Intent result]
    A1 --> OUT
    A2 --> OUT
    A3 --> OUT
    RES --> OUT
    OUT --> LK[Routing: resolve lookup entities as the caller]
    LK --> DT[Decision table]
```

---

## 5. Who must be involved

A domain expert is needed for every use case. The table shows who delivers what.

| Role | Delivers | When |
|---|---|---|
| **Domain owner** (the business lead for the use case) | Scope: what the assistant must, may and must not do. Signs the go-live criteria. | Before build; at go-live |
| **Domain expert** (someone who answers these questions today) | The question inventory; the vocabulary; descriptions, examples and clarifying questions for each intent; expected answers for the test set; weekly review of the queue | Throughout |
| **Pack developer** | Manifests, tools, the search capabilities behind `lookup` entities, evaluation suites | Build |
| **Platform team** | The runtime, thresholds, the embedding and classifier profiles, evaluation infrastructure | Once, then per model change |
| **Security and data reviewer** | Permissions, data classification, the review at `security_review → approved` | Per release |

Expected effort from the domain expert, as a planning estimate: two half-day workshops before build, a day
spread over the build for examples and expected answers, then one to two hours a week reviewing the queue
during the pilot, dropping to monthly once the unsupported rate is stable.

---

## 6. Bringing a use case on board

| Step | What happens | Output |
|---|---|---|
| 1. Collect real questions | 150–300 questions from existing logs, tickets, mailboxes and interviews — not invented by the project team | Question inventory |
| 2. Group into jobs | Cluster by what the user wants done. Typically 5–15 jobs per pack. Mark the clusters that are out of scope and say why. | Intent list with in/out decisions |
| 3. Name the entities | For each job: which values does it need, and which system is the source of truth for each | Entity list with extractor type |
| 4. Write the intents | Description, `notFor`, at least 8 examples per language, clarifying prompt per required entity | `intents/*.yaml`, `entities/*.yaml` |
| 5. Build the test set | Held-out questions from step 1: at least 10 per job, 10 out of scope, near-misses between similar jobs, each with the expected capability | `evaluations/datasets/*.jsonl` |
| 6. Measure and fix | Run the suites; merge jobs that cannot be told apart; split jobs that hide two; add negative examples | Passing gates |
| 7. Pilot | Real users, feedback on, review queue on. Weekly review; examples and test cases added through a pack release. | Trend of unsupported and clarification rates |
| 8. Go live | The criteria below are met and the domain owner signs | Activation in production |

**Go-live criteria** (defaults; a use case may tighten them):

| Measure | Target |
|---|---|
| Capability accuracy on the held-out routing set (live mode) | ≥ 95 % |
| Accepted-error rate | ≤ 2 % |
| Out-of-scope recall | ≥ 90 % |
| Fast-path precision | ≥ 99 % |
| Clarification rate in the pilot | ≤ 15 % of requests |
| Unsupported rate in the pilot, for in-scope questions | ≤ 5 % and falling |
| Coverage warnings K1–K4 | None open |
| A named reviewer for the queue | Yes |

---

## 7. Worked example — collections

| Job (intent) | How users say it | Entities | How the value is found |
|---|---|---|---|
| Metrics question | "cure rate by team last quarter", "which squad cures the most?" | none at this step | The analyst agent picks measures and filters |
| KPI overview | "how are collections doing" | none | — |
| Case lookup | "show case 7001" | `case_id` | `regex` |
| Case search | "open cases over 90 days" | `status`, `bucket` | `enum` with aliases |
| Policy question | "when can we offer hardship terms" | none | The whole message is the question |
| Data question | "where does days past due come from" | none | ″ |
| Pipeline status | "did last night's build pass" | none | — |

What the domain expert (a team lead or senior analyst) must supply for this pack: the vocabulary the team
really uses ("DPD", "PTP", "RPC", "roll rate"), the distinction between a metrics
question and a case search ("how many open cases over 90 days" is a metric; "show me the open cases over 90
days" is a search), and the held-out questions. The repository's existing chat log and its golden questions are
the starting inventory.

The existing `/api/chat` remains available during the side-by-side phase (usecases/02 §13), which is the pilot
of step 7: the review queue shows where the new path misunderstands real questions before the old one is removed.

---

## 8. How this step fails in practice

| Failure | Sign | Prevention |
|---|---|---|
| Two jobs that overlap | The model alternates between them; many "which did you mean?" questions | Distinct descriptions, `notFor`, negative examples; merge if users cannot tell them apart either |
| Jobs cut too fine | Dozens of intents per pack | One intent per kind of job; let the agent or the tool's arguments carry the variety |
| No source for an entity | Users name things the assistant "cannot find" | Step 3 of onboarding; a `lookup` capability per open entity |
| Test set written by the project team | High scores, poor pilot | Questions come from real users; held out from examples (K4) |
| No out-of-scope cases | The assistant answers things it should decline | K3; out-of-scope recall is gated |
| Vocabulary drift | Unsupported rate creeps up | Weekly queue review; alert on the rate |
| Nobody owns the queue | Queue grows, examples never change | A named reviewer is a go-live criterion |
| Two packs claim the same wording | Misroutes appear when a second pack is enabled | Run every enabled pack's routing suite together before enabling a pack for a tenant |
| Thresholds copied between embedding models | Fast accept becomes wrong silently | Fast accept is off by default; `fast_path_precision` is gated |

---

## 9. Left open, and what to review next

- **Editing examples without a release.** Leading platforms let a curator add an example in a console and see
  it take effect at once. Here it needs a pack release. This is deliberate for the first release (every change
  to routing is reviewed and gated) and is the first thing to revisit once a console exists.
- **One review permission for all packs of a tenant.** Scoping reviewers to their own pack is a refinement.
- **Discovering new jobs by clustering.** The queue is ordered by frequency and by nearest existing intent.
  Proper clustering of unmatched questions is a later addition.
- **Values inside analytical questions.** "Cure rate for the late-stage team" needs the literal value
  `late_stage`. Databricks samples column values and Snowflake searches them; the analyst agent here sees member
  names but not member *values*. This is the most likely cause of wrong answers in the collections use case and
  belongs to the next deep dive.

Suggested order for the remaining steps of the request flow, by risk to a real deployment:

1. Analytical questions over the semantic layer (the analyst agent, value grounding, verified queries).
2. Knowledge retrieval and grounded answers.
3. Planning and multi-step execution.
4. Approvals and governed writes.
5. Guardrails and untrusted content.
6. Identity, policy and tenant isolation.

---

## Sources

- Microsoft — [Generative orchestration guidance](https://learn.microsoft.com/microsoft-copilot-studio/guidance/generative-orchestration),
  [orchestrate topics and actions](https://learn.microsoft.com/microsoft-copilot-studio/advanced-generative-actions),
  [agent evaluation test sets](https://learn.microsoft.com/microsoft-copilot-studio/analytics-agent-evaluation-create),
  [analytics themes](https://learn.microsoft.com/en-us/microsoft-copilot-studio/analytics-themes)
- Salesforce — [Agentforce reasoning, subagents, instructions and actions](https://www.salesforce.com/agentforce/legacy-guide/),
  [levels of determinism](https://www.salesforce.com/agentforce/levels-of-determinism/),
  [five-step testing strategy](https://trailhead.salesforce.com/content/learn/modules/agentforce-testing-tools-and-strategies/refine-your-agents-using-a-five-step-testing-strategy)
- Google — [Playbook best practices](https://docs.cloud.google.com/dialogflow/cx/docs/concept/playbook/best-practices),
  [general agent design](https://docs.cloud.google.com/dialogflow/cx/docs/concept/agent-design)
- Rasa — [Dialogue understanding](https://rasa.com/docs/learn/concepts/dialogue-understanding/),
  [command generator](https://rasa.com/docs/pro/customize/command-generator)
- Databricks — [Genie best practices](https://docs.databricks.com/aws/en/genie/best-practices),
  [building production-ready Genie spaces](https://www.databricks.com/en/blog/how-build-production-ready-genie-spaces-and-build-trust-along-way)
- Snowflake — [Verified query repository](https://docs.snowflake.com/en/user-guide/views-semantic/verified-query-repository),
  [literal search with Cortex Search](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/cortex-analyst-search-integration)
- AWS — [AgentCore Gateway semantic tool search](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-using-mcp-semantic-search.html)
- Anthropic — [Advanced tool use](https://anthropic.com/engineering/advanced-tool-use),
  [tool search tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool)
- Arora, Jain, Merugu — [Intent Detection in the Age of LLMs](https://arxiv.org/abs/2410.01627) (EMNLP 2024 Industry)
- Microsoft ISE — [Semantic routing using Azure AI Search](https://devblogs.microsoft.com/ise/semantic-routing-using-azure-ai-search/)
- [Gaining Insights into Unrecognized User Utterances](https://arxiv.org/abs/2204.05158)
