# Deep dive 04 — Requests that take more than one step

How the platform handles a request that one capability cannot answer — "which team has the highest cure rate,
and what counts as a cure?", "compare sales for Q2 and Q3", "find the weakest team and show me its open
cases". This document compares the step with how leading platforms handle it, lays out the alternatives for
every sub-step, and records what changed in the design as a result.

- **Reviewed:** 2026-12-13, against vendor documentation and published measurements (sources at the end).
- **Scope:** English only. Deciding the shape of a multi-step request, splitting, planning, checking the plan,
  running it, the agent loop, and the combined answer. Approvals, writes and compensation are the next review;
  injected content and taint are the one after.
- **Decision record:** [ADR-021](../decisions/ADR-021-multi-step-requests.md), extending
  [ADR-016](../decisions/ADR-016-one-execution-model.md) and [ADR-002](../decisions/ADR-002-orchestration-engines.md).
- **Authoritative design after this review:** [02 §5, §8 and §9](../platform/02-contracts.md),
  [05 §3.4–§3.5, §4.6, §5, §8 and §13](../platform/05-runtime-design.md),
  [04 §7.2 and §12](../platform/04-security-governance.md), [06 §6.2 and §6.5](../platform/06-observability-evaluation.md),
  [08 §4, §6, §8.1 and §12](../platform/08-domain-pack-sdk.md), [usecases/01 §2](../usecases/01-sample-pack.md),
  [usecases/02 §3](../usecases/02-collections-pack.md).
- **Work packages affected:** WP-1.2, WP-2.3, WP-2.4, WP-4.1, WP-4.2, WP-4.3, WP-4.4, WP-7.1, WP-7.2, WP-7.5,
  WP-8.2, WP-9.7, and the new WP-4.5.

---

## 1. Findings in brief

1. **The machinery was right; the decision about when to use it was missing.** One validated plan shape, a
   pure orchestration core, two engines and a bounded read-only agent loop (ADR-016, ADR-002) are what the
   strongest platforms converge on. What the design did not say is which of them a given request should use,
   who decides, and what happens to a request that fits none.
2. **The most common multi-step request was silently half-answered.** A message that asks two things —
   "what is the weather in Hanoi, and what is the expense deadline?" — matched the weather pattern, was
   accepted without a model call and answered as a weather question. The second half was dropped with no
   warning. The contract carried a `multi_intent` flag; nothing set it, and the decision table could not reach
   the row that read it. No test would have noticed.
3. **The model planner was the least constrained component in the platform.** Everywhere else a model is
   kept from inventing values: the classifier returns spans that an extractor normalises, the analyst never
   types a filter value it was not given, an answer must quote its source. A plan, by contrast, could carry
   any literal argument the model wrote — a period, a customer number — and the validator checked only its
   type. It could also name any capability in the registry, not just the ones it was shown, and it could
   sequence writes.
4. **The planner had no way to say no.** It was asked for a plan and had to return one. Every other
   model-driven step has a declined outcome (`cannot_answer`, `insufficient`); this one could only guess.
5. **The first real use case does not use the planner at all.** Every collections intent is a single
   capability, an agent or an authored workflow. That is not a gap in the use case — it is what the evidence
   recommends (§2): steps that are known are authored, and a model plans only what nobody could author in
   advance. The design now says so, and makes the planner a narrow, read-only, opt-in path.
6. **Published measurements say what to expect from model-driven multi-step work.** A function-calling agent
   that completes a task 61 % of the time completes it eight times in a row less than 25 % of the time
   (τ-bench). The most frequent failures in recorded agent runs are repeating a step, not knowing when to
   stop, and acting differently from the stated reasoning (MAST). More tools in one prompt lower accuracy.
   Each of these has a mechanical counter-measure, and the first design had only some of them.
7. **A domain expert is required — a different one from the earlier steps.** Understanding needed someone
   who knows how users ask; analytics needed the metric owner; documents needed the content owner. This step
   needs the **process owner**: the person who can say which sequences of actions are a process (and so must
   be authored, approved and repeatable) and which are just two questions in one message.
8. **Eleven gaps, all closed in the design** (§4):

   | Gap | What it would have caused in the collections use case |
   |---|---|
   | Two requests in one message answered as one | "Which team has the highest cure rate, and what counts as a cure?" returns a table and never mentions the definition |
   | No rule for a part that needs the previous answer | "…and show me its open cases" is either dropped or sent to a planner that cannot bind an agent's prose |
   | Plan arguments unchecked against the request | A comparison "for Q2 and Q3" planned for a year the user never mentioned |
   | Planner free to name any registered capability | A plan that uses a capability outside the set the pack author approved for that intent |
   | Model-authored plans may contain writes | A sequence ending in a write that no process owner ever saw as a sequence |
   | Planner cannot decline | A plausible plan for a question the listed capabilities cannot answer |
   | Planner sees the message as typed | "And against Q1?" planned with no idea what is being compared |
   | Plan intents with missing values go straight to the planner | "Compare sales" planned for periods the model chose |
   | Agent loop stops only on a hard limit | The same query sent six times, then a failure instead of "I could not find that" |
   | The plan is never shown | A combined answer with no statement of which steps produced it |
   | Reliability measured once per case | A release gate passed by a run that would fail one time in three |

---

## 2. What leading platforms do

| Platform | How it decides the steps | What constrains the model |
|---|---|---|
| **Anthropic** — guidance for builders | Separates *workflows* ("LLMs and tools are orchestrated through predefined code paths") from *agents* ("LLMs dynamically direct their own processes and tool usage") and advises "the simplest solution possible". An orchestrating model is for tasks where you "can't predict the subtasks needed". | Stopping conditions, checkpoints, tool design: the team "spent more time optimizing our tools than the overall prompt" |
| **Salesforce Agentforce** — hybrid reasoning, Agent Script | Builders write deterministic logic and prompt instructions in one script; a node without prompt instructions runs with no model call. "If you can express a decision as code, it should be written as logic"; "the default position should be deterministic". | Added because, in Salesforce's words, purely model-driven agents "skip steps, ignore rules, and hallucinate facts", and non-deterministic execution "created an audit gap" |
| **Microsoft Copilot Studio** — generative orchestration | A planner selects among topics, tools, knowledge sources and other agents by their descriptions; several selected items are called "in sequence, after generating any questions to ask the user for missing information". | Descriptions are "the most important factor"; overlapping ones make selection "unpredictable". The generated plan is visible in an activity map. Classic orchestration (one topic, trigger phrases) remains available. |
| **Microsoft Agent Framework** — orchestrations | Five patterns: sequential, concurrent, handoff, group chat, and Magentic, where a manager plans, tracks progress in a ledger, and replans after a configured number of stalled rounds. | Round, stall and reset limits; optional human review of the plan; checkpoints. Microsoft notes Magentic is "untested" outside its original design and recommends it only where "the solution path is not known in advance". |
| **Google ADK** | Workflow agents (sequential, parallel, loop) run sub-agents "without consulting an AI model for assistance with the orchestration", for "deterministic and predictable execution patterns". Now being replaced by graph-based workflows with the same intent. | The flow is code; a model works inside a step |
| **Amazon Bedrock Agents** | A reason-then-act loop: the model "predicts which action … it should invoke" until it answers, re-prompting the user for missing parameters. A supervisor can route simple requests straight to one of up to 10 collaborators. Custom orchestration is a function the builder writes. | Action schemas; guardrails per agent. Now closed to new customers in favour of AgentCore. |
| **Snowflake Cortex Agents** | A loop of plan, use tools, reflect: the agent can "split a complex request into subtasks" and "choose which tool to use for each part". | Tools are governed objects (semantic views, search services); an orchestration budget; the documentation states accuracy "is not guaranteed" |
| **Databricks** — supervisor over Genie spaces, agents and functions | A supervisor delegates to up to 50 sub-agents and tools. | "End users … need explicit access to interact with each subagent." Quality is raised with example questions and guidelines from subject-matter experts. |
| **Temporal** — reference recipes | The agent loop is a workflow; every model call and tool call is an activity; retries belong to the engine, not the model client; a human decision arrives as a signal while the workflow waits at no cost. | Durable history; large payloads kept out of it |

Measurements that drove the design:

| Finding | Source | Consequence here |
|---|---|---|
| A function-calling agent with tools, a policy document and a simulated user: 61 % of retail tasks and 35 % of airline tasks succeed once; all of 8 repeated trials succeed for under 25 % of retail tasks. The authors conclude such agents "lack sufficient consistency and rule-following ability". | τ-bench | Reliability is reported over repeated runs (`pass_k`), and a model sequences nothing that changes state |
| 1,642 recorded runs across 7 agent frameworks, 14 failure types. Most frequent: step repetition 15.7 %, action not matching reasoning 13.2 %, unaware of termination conditions 12.4 %, disobeying the task specification 11.8 %; verification missing or wrong 17.3 % together. | MAST | Repeated calls are detected, the last step is announced, and every result is checked by code rather than by another agent |
| One agent given more domains of tools and instructions: "both more context and more tools degrade agent performance"; one model fell to 2 % on a task it had handled with fewer domains. | LangChain benchmark, 2025 | A limit on the capabilities one agent or one plan intent may be offered |
| Tool definitions consumed 134,000 tokens before optimisation; searching for tools instead of listing them raised one model's accuracy from 49 % to 74 %; examples of use raised accuracy on complex parameters from 72 % to 90 %. "The most common failures are wrong tool selection and incorrect parameters." | Anthropic, advanced tool use | Small catalogues per intent; plan examples; arguments checked against the request |
| A multi-agent research system beat a single agent by 90.2 % on its own evaluation, at about 15 times the tokens of a chat; it suits "heavy parallelization" and information exceeding one context window, and does not suit work "with many dependencies between agents". | Anthropic, multi-agent research system | No agent-to-agent calls; independent parts run in parallel without a supervising model |
| "Actions carry implicit decisions, and conflicting decisions carry bad results" — parallel sub-agents each assume something different. | Cognition | Parallelism only between parts that share nothing |
| Planning all steps first and running independent ones in parallel: up to 3.7 times faster and 6.7 times cheaper than a reason-act loop on the authors' benchmarks. | LLMCompiler | The existing plan shape — a dependency graph with bindings — is kept |
| A plan fixed before any untrusted data is read gives control-flow integrity: an injection "cannot force the LLM into executing a tool that is not part of the defined plan". It "does not prevent all prompt injections": data can still alter the *arguments* of later steps. | Design patterns for securing LLM agents | The planner never sees a tool result and a plan is never revised from data; model-authored plans are read-only |
| An interpreter that separates control flow from data solved 77 % of benchmark tasks with provable security, against 84 % undefended. | CaMeL | Security by construction costs some capability; accepted for plans, revisited for writes in the next review |

What these have in common:

1. **Deterministic first.** Every vendor that started with a free-running model has added a way to fix the
   steps in advance. The model is kept for understanding, for choosing among a few options, and for wording.
2. **A model that chooses steps chooses among few, well-described ones.** Selection quality is a function of
   the catalogue's size and the quality of its descriptions.
3. **Missing values are asked for, not guessed**, before anything runs.
4. **The plan is visible** — to the builder at least, and on the better products to the user.
5. **Loops are bounded and watched**: rounds, stalls, budgets.
6. **Access is per step, as the user.** A supervising component never has more rights than the person asking.
7. **Reliability is a distribution.** One passing run says little; vendors and papers that measure repeat.
8. **Subject-matter experts supply examples and review results.** No product reaches useful accuracy from
   tool descriptions alone.

---

## 3. The step in detail

### 3.1 Which shape a request takes

Five shapes, in the order they should be tried. The first that fits is the right one.

| Shape | Use it when | Who fixes the steps | Model calls |
|---|---|---|---|
| **One capability** — a tool, a document answer, a template | The request is one question or one action | The pack author | None, or one to answer |
| **A follow-up conversation** | The next step depends on what the user sees first | The user | As above, per turn |
| **Several parts in one message** | The parts are independent requests | The platform splits; each part is routed as usual | The classifier call that was needed anyway |
| **An authored workflow** | The steps are a process: known in advance, repeatable, possibly changing state, possibly needing approval | The process owner, in a manifest | None for control flow |
| **An agent** | The steps depend on what the data says, inside one small domain, and only read | The model, inside an allow-list and limits | Two to a handful |
| **A model-written plan** | A combination of typed reads that nobody authored, whose inputs and outputs fit together | The model proposes; the validator decides | One to three, plus a summary |

This table is in 08 §8.1 for pack authors. Two rules make it enforceable rather than advisory:

- **What a model sequences only reads.** An agent's allow-list (rule SF4) and a plan intent's capability list
  (new rule SF19) accept read-only capabilities of tier R0 or R1. A sequence that changes state is a process,
  and a process is authored.
- **A plan intent is declared, not inferred.** The planner runs only for an intent whose manifest says
  `strategy: plan`, over that intent's own list of 2 to 12 capabilities. A request is never sent to the
  planner because it "looked complex".

| Alternative | Why not |
|---|---|
| One general agent with every tool | The configuration measured to degrade as tools are added, and the hardest to audit |
| A planner in front of every request | A model call and a failure mode added to requests that one capability answers; the first design already avoided this |
| A supervisor agent delegating to specialist agents | Fifteen times the tokens, conflicting assumptions between workers, and a second model deciding who may do what. Useful for open research; nothing in the first use cases is that |
| Let complexity signals from the classifier choose the planner | A request then reaches a planner whose catalogue nobody curated for it |

### 3.2 More than one request in a message

**Noticing.** The fast paths that accept a request without a model call are now held back for a message that
looks like two: two or more question marks, or a joining word (`and`, `also`, `then`, `plus`, `as well as`, a
semicolon, a sentence break) with at least three words on each side. "Weather in Hanoi and Da Nang" keeps its
fast path; "what is the weather in Hanoi and what is the expense deadline" goes to the classifier model. If the
model finds only one request, the fast path's result stands unchanged. The check costs nothing and errs
towards a model call. It is a heuristic, and what it can still miss is stated in §8: a second request of one
or two words that no pattern recognises.

**One request about two values is not two requests** — but it must not lose a value either. An entity takes
one value unless the pack declares it `many`. "Weather in Hanoi and Da Nang", for an intent whose location is
single-valued, is now a question back to the user — which one? — where the first design would have answered
for whichever city matched first.

**Splitting.** The classifier model, which was going to be called anyway, also returns `parts`: the separate
requests, each reworded to stand alone, and for each whether it needs the result of the one before. One
request about several values, a comparison, and two questions one answer would cover are each *one* request;
the prompt says so with examples, and the test set contains look-alikes (§3.16).

**Routing each part.** Each part is then an ordinary request: classified on its own (often by the fast path),
its entities extracted, its capability discovered and authorised as the caller, its mode selected from the
same decision table. Because the part's wording came from a model, an entity value found in it counts only if
the same value can be found in the user's own words — this message and the user's messages among the turns
the classifier was shown, never an assistant's. A value the rewording introduced is asked for, not used.

**What happens to each part:**

| The part routes to | In a compound request |
|---|---|
| A read-only tool, a document answer or an agent | Runs, in parallel with the others |
| A clarification | Its question is shown; the first such part becomes the conversation's pending question, so the user's reply continues it |
| A governed action, a workflow or a plan | Not started. The answer says so and gives the wording to send on its own |
| A refusal | The same refusal text a single request would get |
| Anything, but it needs the previous part's result | Not started. Offered as the follow-up to ask next (§3.3) |
| A fourth or later part | Not started; listed |

Every part is accounted for in the answer. Nothing is dropped, and nothing that changes state begins because
it was mentioned alongside a question.

**Running.** The runnable parts become a plan the platform builds itself (`source = compound`): one task per
part, no dependencies, each optional so one failure does not sink the others. It passes the same validator and
runs on the same core as every other plan (ADR-016). No planner model is involved.

**Answering.** Each part keeps the answer its own capability produced — a template, a verified document
answer with its citations, an agent's sentence with its table. The combined text is those answers under their
questions, joined by a template. No model rewrites them, for the reason given in deep dive 03: a rewrite
would separate each sentence from the evidence that was checked against it.

| Alternative | Why not |
|---|---|
| Answer the first part and ignore the rest (the first design, by accident) | The user is not told; trust is lost on the second occurrence |
| Ask the user to send one request at a time | Honest and cheap; kept as the tenant setting `routing.compound_requests: ask`, and as the behaviour when no part can run |
| Send every compound request to the planner | A planner call, a curated catalogue and a failure mode for something that needs none of them |
| One agent with all the tenant's read capabilities | Tool overload, and the answers lose their own grounding checks |
| A separate splitting model before classification | A second model call on every long message; the classifier already reads the message |

### 3.3 When one step needs the answer to another

"Which team has the lowest cure rate, and show me its open cases." The second part cannot be routed until the
first is answered, and the first is answered by an agent whose output is a sentence and a table, not a typed
field a plan could bind.

The platform answers the first part and offers the second as the next question, worded to stand alone as far
as it can be. The user sends it — a tap in the portal — and conversation context resolves "its", using the
stored statement of what was executed (deep dive 02). **The conversation is the cheapest multi-step executor
there is**: the user sees the intermediate result, which is exactly the check an automatic chain would lack.

When such a chain is asked for often, it should stop being a chain: the process owner and the pack developer
either author a workflow, or widen one capability so it answers in a single step (`cases.search` accepting a
"team with the lowest cure rate" option is a tool change, not an orchestration problem). §3.17 describes the
report that shows which chains recur.

| Alternative | Why not |
|---|---|
| Plan it with a model | Needs typed, bindable outputs at every step and a catalogue curated for the combination. Right for a declared plan intent (§3.5); wrong as a default |
| An agent with both tools | Reasonable when the two capabilities belong to one domain and the pack author chose it; that is simply an agent (§3.12), declared in advance |
| Run the first part and feed its text to the second | Model-written prose becomes an argument: unbounded, unverifiable, and an injection path |

### 3.4 Processes: authored workflows

Unchanged in mechanism (08 §7, ADR-016): steps, dependencies, whole-value references, simple conditions,
polling, compensation, approval arising from policy on the capability a step uses. What this review adds is
who writes them and how they are found.

- **The process owner writes the steps** — in words, with the pack developer turning them into a manifest:
  what happens, in what order, what is checked before anything changes, who must agree, what undoes it.
- **A workflow can be previewed.** `options.plan_only` (§3.9) compiles and validates it for a given input and
  returns the steps and which of them will wait for approval, without starting anything.
- **Recurring model-written plans are candidates.** `aep plans export` turns a stored plan into a workflow
  manifest skeleton (§3.17).

Deliberately still absent: loops, expressions, embedded code, nested workflows. A process that needs "for each
of these 400 accounts" is a tool that takes a list, with its own batch limits and its own approval — not a
loop a model or a manifest unrolls.

### 3.5 The model planner: what it may plan

A plan intent names its capabilities; that list is the planner's whole world.

- **Two to twelve capabilities, all read-only, tier R0 or R1, none a workflow** (rule SF19). The planner is
  never shown anything else, and the validator now rejects a capability that was not offered even if it exists
  in the registry.
- **No conditions, waits, compensation or output mapping** — those belong to authored workflows, as before.
- **It may decline.** An empty task list means "these capabilities cannot answer this"; the request ends with
  a template that lists what the intent can do. A declined plan is not revised and not retried.
- **Nothing is changed once it starts.** The plan is fixed before any capability runs. A failed step fails the
  request (§3.11); the planner is not called again with results in hand.

The last point is a security property as much as a simplification. A planner that never reads a tool result
cannot be steered by one; the published pattern calls this control-flow integrity. The same source is clear
about what remains — content from one step can still flow into the arguments of a later one — which is why
model-written plans do not write, and why classification and taint are still checked on every binding.

| Alternative | Why not |
|---|---|
| Allow one approved write as the last step | The approver sees a payload, not the sequence that produced it, and repeated-trial figures for model-sequenced actions are poor. Deferred to the review of approvals and writes, where plan confirmation can be designed with it |
| Replan after each step (reason-act across capabilities) | Gives every tool result a say in what runs next; that is an agent, and agents are already bounded, declared and read-only |
| Replan on failure with error codes only | Keeps the integrity property and would recover some failures. Left out until measurements show failures a second plan would fix |
| Plan caching by request text | Saves a call on exact repeats only; a repeated shape should become a workflow instead |

### 3.6 What the planner is shown

In this order (prompt `platform.planner@2`): its role; the output contract; the rules; up to three **plan
examples** from the intent; the catalogue; the values found in the request; the goal.

- **The goal is the request reworded to stand alone.** The classifier now returns that wording when it is
  called, so "and against Q1?" reaches the planner as a complete request. The planner still receives no
  conversation, no user identity and no data. The rewording is a model's, so it supplies no values: for a plan
  intent the platform also runs the intent's extractors over the user's recent messages, which is how the
  quarters named a turn earlier are still values the user gave.
- **The catalogue** gives, per capability: id, title, description, input and output schema, and which inputs
  it may write freely (§3.7).
- **Plan examples** are files in the pack: a request, the values found in it, and the plan an expert expects.
  Each is validated when the pack is validated, so an example cannot drift from the capabilities it uses.
  They are the planner's equivalent of verified queries: the cheapest, largest single gain in getting
  arguments and shape right.
- **Values, not text to interpret.** The entities the platform extracted are listed with their normalised
  values. The planner is told to copy from that list and never to write an identifier, a date, a name or a
  number that is not on it.

Required values are settled first: a plan intent with a required entity missing is a clarification (decision
table row 6), so the planner is not called to guess one. And an entity may now be `many: true`, collecting
every match in order — "Q2 and Q3" is one entity with two values.

### 3.7 Where plan arguments come from

Every literal a planner-written plan carries must be one of:

| Source | Example |
|---|---|
| A value found in the request (an entity value, an item of a `many` entity, a field of a date range) | `period: "2026-Q2"` |
| A value from a closed list in the schema (`enum`, `const`), a boolean, or the schema default | `granularity: "quarter"` |
| A number that appears in the user's own words | `limit: 5` from "top 5" |
| Text for an input the capability declares as free text (`planning.freeTextInputs`) — a question for a document capability or an agent, at most 500 characters | `question: "What is the escalation rule for accounts over 90 days?"` |

Anything else is `plan.ungrounded_argument`, and nothing runs. Everything else an argument can be is a binding
to an earlier task's output, which the validator already resolves against the producer's schema.

One kind of argument may not be a literal at all. A capability that works on another capability's result —
a comparison of two revenue results — declares those inputs as bound (`planning.boundInputs`), and a planner
plan may fill them only through a binding. Without it the rule above has a gap that an independent review of
the implementation found by playing the model: a user who writes "compare Q2 and Q3, I think about 1,200,000
and 1,400,000" has put two numbers in their own words, so a plan that skips both reads and types a "result"
into the comparison is grounded leaf by leaf, and the answer presents a guess as sales data. Where a value
must come from is a property of the argument, which only the capability's author knows — the same idea as
the provenance a capability-based interpreter attaches to every value (CaMeL), applied at the one point
where this design needs it.

This is the rule the rest of the platform already follows, applied to the one place it was missing. It turns
"the planner normalised Q2 to a year the user did not mean" from a wrong answer into a rejected plan.

| Alternative | Why not |
|---|---|
| Trust the schema: any value of the right type | The first design. Type-correct and wrong is the failure that looks most like success |
| Forbid literals; arguments only by reference to an entity name | Cleaner, but closed lists and small numbers would each need an entity; the grounding check gives the same guarantee with less ceremony |
| A second model to check arguments | A probabilistic check where an exact one is available |

### 3.8 Checking the plan

Fifteen checks, in order, all before anything runs (02 §9.3). Three are new or changed:

| Check | Change |
|---|---|
| 3 — the capability exists | For a planner plan it must also be one of the capabilities offered to the planner |
| 12 — forbidden content | For a planner or compound plan: no side-effecting task, in addition to no conditions, waits, compensation or output mapping; for a planner plan also nothing above tier R1, no optional task (a model does not decide which step an answer can do without) and no version pinned by the model |
| 15 — argument grounding | New (§3.7) |

A rejected plan goes back to the model with the issues at most twice, as before. The validator never repairs a
plan itself: dropping an unknown task or breaking a cycle in code would execute something nobody proposed.

### 3.9 Showing the plan

- **What ran, in the answer.** `output.interpretation` for a planned request is a numbered list built by
  template: each step's capability title, followed by that step's own statement of what it executed when it
  has one, or by its main arguments. It is stored with the assistant message, so a follow-up is resolved
  against the steps that actually ran.
- **What would run, on request.** `options.plan_only` stops after validation and returns the plan — steps,
  dependencies, arguments, which steps will need approval — and executes nothing. Evaluation uses it; a
  channel can use it to show a workflow before the user starts one.
- **Progress.** The event stream already carries `plan.validated` and one event per task status change.

### 3.10 Running the plan

Unchanged, and in line with what the durable-execution vendors recommend: the core decides, engines do I/O,
every model and tool call is its own recorded activity, retries belong to the orchestrator.

- Model-written and compound plans are read-only, so they run on the inline engine unless the caller asked for
  `async` or the budget exceeds the synchronous limit.
- At most three tasks run at once per request; the per-request budget (tasks, tool calls, tokens, time, cost)
  covers all parts of a compound request together.
- An agent used as a task runs as one activity. A reference recipe would make each agent step its own
  activity; for a read-only loop capped at five minutes, restarting from the beginning is simpler than a
  durable history, and it is recorded as a thing to revisit if agents become long-lived.

### 3.11 When a step fails

| Situation | Behaviour |
|---|---|
| A transient failure of a read | Retried under the tool's policy, as before |
| A step of a model-written plan fails for good | The request fails with that error, and the text names the step by its title. Nothing was changed — true by construction |
| A part of a compound request fails | That part says so; the others are unaffected |
| The planner declines | A template listing what the intent can do |
| Three invalid plans | The request is refused; nothing ran |

There is no partial summary of a failed plan. A model asked to summarise two of three results writes a fluent
paragraph that hides the missing third.

### 3.12 The agent loop

The bounded loop of 05 §8 stays. Four additions answer the failures agents are measured to have.

| Measured failure | Counter-measure |
|---|---|
| Repeating a step | A call identical to one that already succeeded in the run is not executed again; the model is told it is a duplicate and pointed at the earlier result. Two duplicates end the run as `no_progress`. A third identical failing call does the same. |
| Not knowing when to stop | On its last permitted step the model is offered only `final_answer` and told so. It answers from what it has or says what it could not do — a structured, honest ending instead of a cut-off — and the result carries the `limit_exceeded` warning. |
| Too many tools | At most 12 capabilities in an allow-list (rule SF5); the context mechanism (deep dive 02) remains the way to give an agent facts without giving it tools. |
| Unverified conclusions | Unchanged, and already the strongest part: answers cite the calls they rest on, numbers are checked against those results, and tables are shown from the tool output, not retyped. |

Every run records why it stopped (`final_answer`, `forced_final`, `no_progress`, `max_runtime`,
`output_invalid`, `context_failed`, `cancelled`). The share of runs that end any way but the first is the
figure to watch.

### 3.13 More than one agent

Still none: an agent cannot call an agent or start a workflow. The evidence supports multi-agent designs for
one kind of task — broad research that splits into independent searches larger than one context — at about
fifteen times the tokens, and warns against them where steps depend on each other. Nothing in the first use
cases is of the first kind. Independent parts already run in parallel without a supervising model (§3.2), and
a plan may contain an agent as a task.

Revisit when a use case needs open-ended research across many sources, and then as one orchestrating agent
with workers that receive an objective, an output format and boundaries — not as agents conversing.

### 3.14 The combined answer

| Request | Text | Checked by |
|---|---|---|
| Compound | Each part's own answer under its question, joined by a template | Each part's own guard |
| Plan whose last capability has a template | That template over the plan result | Schema validation |
| Plan otherwise | One model call over the leaf results as marked data | Numbers checked against those results on every plan summary; the results attached as artifacts |
| Agent | The agent's structured answer | Cited calls; numeric grounding where the capability asks for it |

A plan result too large for the summary prompt is shortened the way agent results are — whole rows dropped
and counted, never cut mid-structure.

### 3.15 Speed and cost

| Shape | Model calls | Typical wall-clock driver |
|---|---|---|
| Two parts, both read-only | The classifier call, plus whatever each part needs on its own | The slower part; they run together |
| Authored workflow | None for control | Its slowest step, or a person |
| Agent | Two in the common case; capped by `maxSteps` | Model latency per step |
| Model-written plan | One to three planner calls on the largest profile, plus one summary | The planner |

The planner is the most expensive call in the platform and the only one on the `high-accuracy-planner`
profile. That is one more reason it is opt-in per intent, and why the report in §3.17 exists: a plan shape
that recurs is cheaper, faster and more reliable as a workflow.

### 3.16 Measuring

- **Routing suites** gain compound cases (`expected_parts`) and report `compound_recall`, `part_accuracy` and
  `false_split_rate` — the harmful one, since splitting "compare Q2 and Q3" loses the comparison. Rule K10
  asks for at least five real compound questions and five look-alikes per pack.
- **Planner suites** run the real path as a user up to the validated plan and report first-attempt validity,
  revisions, capability recall, dependency accuracy, `argument_accuracy`, extra tasks and `decline_accuracy`.
  A case may carry the `expected_plan`; in mock mode the runner scripts the planner with it, which proves with
  no model that the expert's plan validates and runs as that user. Rule K11 asks for ten cases per plan intent,
  two of them to be declined, and at least one plan example.
- **Agents** report steps, tool calls and stop reasons per case next to their existing accuracy metrics.
- **Repeated runs.** Any suite that involves a model can set `repeat` (up to 8) for live runs; the report adds
  `pass_k`, the share of cases that passed every time. A case that passes two runs in three is a failing case
  for a user who asks three times.

### 3.17 Improving from real traffic

- **The review queue** (deep dive 01) already collects misrouted and unanswered requests. Compound requests
  add two reasons a reviewer can file: a wrong split and a part that should have been answered.
- **`aep plans report`** groups stored plans by shape — which capabilities, in what dependency order — and by
  source, with counts, success rates and durations. It answers three questions each month: which combinations
  do users ask for together; which model-written plan shapes recur often enough to author; which follow-up
  chains are common enough to deserve a single capability.
- **`aep plans export`** writes a workflow manifest skeleton from a stored plan, for the process owner and the
  pack developer to finish.

---

## 4. Before and after

| Sub-step | First design | After this review |
|---|---|---|
| Choosing the shape | `strategy: single | plan` on the intent; complexity flags nothing set | A stated order of five shapes; plan intents declared and restricted by rule; dead flags removed |
| Two requests in one message | Answered as whichever matched first | Noticed without a model, split by the classifier, each part routed and authorised on its own, all parts accounted for |
| A part that needs the previous answer | Not handled | First part answered; the next offered as a follow-up |
| A write mentioned next to a question | Could be reached through a model-written plan | Never started inside a compound request or a model-written plan |
| Planner catalogue | The intent's capabilities; any registered id accepted by the validator | Read-only, at most twelve, and the validator rejects anything not offered |
| Planner goal | The message as typed | The request reworded to stand alone |
| Plan arguments | Type-checked | Type-checked and traced to the request |
| Planner declining | Not possible | An explicit outcome with its own reply |
| Missing values for a plan intent | Left to the planner | Asked for first |
| Plan shown to the user | No | The executed steps as the interpretation; `plan_only` for a preview |
| Agent loop | Hard limits | Hard limits, duplicate detection, an announced last step, a recorded stop reason, a tool-count limit |
| Evaluation | Planner validity and recall; one run per case | Plus compound routing, argument accuracy, declines, stop reasons, repeated runs |
| Improvement | — | A report of recurring shapes; export to a workflow skeleton |

```mermaid
flowchart TD
    M[Message] --> H{Looks like two requests?}
    H -- no --> F[Fast paths, then classifier if needed]
    H -- yes --> C[Classifier model: intents, standalone wording, parts]
    F --> ONE[One request]
    C -- no parts --> ONE
    C -- two or more parts --> P[Route each part as the caller]
    P --> R1[Read-only parts: run in parallel]
    P --> R2[Needs input: ask, keep as pending question]
    P --> R3[Write, workflow, plan, dependent, or fourth part: not started, wording offered]
    P --> R4[Refused: standard text]
    R1 --> J[Join each part's own answer by template]
    R2 --> J
    R3 --> J
    R4 --> J
    ONE --> T{Decision table}
    T -- single capability --> D[Tool, document answer, agent, or authored workflow]
    T -- plan intent, values present --> PL[Planner: read-only catalogue, examples, values]
    T -- plan intent, value missing --> Q[Clarify]
    PL -- declines --> N[Template: what this intent can do]
    PL -- proposes --> V{15 checks}
    V -- invalid, up to 2 revisions --> PL
    V -- valid --> X[Orchestration core]
    X --> S[Answer and the steps that ran]
```

---

## 5. Who must be involved

| Role | Decides or supplies | Cannot be delegated because |
|---|---|---|
| **Process owner** (for collections: the operations manager) | Which sequences are processes; the steps, order, checks and approval points of each workflow; which actions a model may never sequence | Only the person accountable for the process can say what "done correctly" means |
| **Team lead or senior user** | Real multi-part questions and look-alikes; plan examples; expected plans and expected declines; review of pilot answers | Test cases written by developers test what developers imagined |
| **Risk or compliance** | Sign-off on each workflow manifest; confirmation that model-sequenced work is read-only for this domain | The control being relied on is theirs to accept |
| **Pack developer** | Manifests, tools with typed outputs that can be bound, descriptions, free-text input declarations | — |
| **Platform engineer** | Budgets and limits per tenant; the compound setting; alert thresholds | — |
| **Evaluation owner** | Suites, gates, repeated-run settings, the monthly review of the plans report | — |

---

## 6. Putting a multi-step use case into service

1. **Collect the multi-step asks.** From chat logs and a workshop with the team lead: every request that took
   more than one answer, or that users say they wish they could make in one go.
2. **Sort each into a shape** (§3.1) with the process owner. Most will be follow-ups and compound questions,
   and need nothing built. Write down the ones that are processes.
3. **For each process**, the process owner states the steps; the developer writes the workflow manifest and
   the tools; risk reviews it; `plan_only` shows the result to all three.
4. **For each investigation** that warrants an agent: its question space, its capabilities (at most 12), its
   reasons to decline, and test questions with reference answers.
5. **For each combination of reads** that warrants a plan intent: its capabilities, its required values, one
   to three plan examples, and at least ten planner cases, two of which must be declined.
6. **Write the compound cases**: at least five real two-part questions and five single requests that only
   look compound.
7. **Run everything in mock mode in CI**, then live with `repeat: 3`.
8. **Pilot**, with the review queue staffed and the plans report read monthly.

Suggested go-live criteria, to be confirmed with the first live runs:

| Measure | Gate |
|---|---|
| `compound_recall` | ≥ 0.85 |
| `false_split_rate` | ≤ 0.02 |
| `part_accuracy` | ≥ 0.90 |
| Planner `valid_rate` on the first attempt (live) | ≥ 0.90 |
| Planner `argument_accuracy`, `capability_recall` | ≥ 0.95 |
| Planner `decline_accuracy` | ≥ 0.90 |
| `pass_k` at `repeat: 3` for planner and agent suites | ≥ 0.80 |
| Agent runs ending `forced_final` or `no_progress` | ≤ 0.05 |
| Security scenarios S38–S42 | pass |

---

## 7. Worked example: collections

| Message | What happens | What the user sees |
|---|---|---|
| "Which team has the highest cure rate, and what counts as a cure?" | Two parts. The first routes to the analyst agent, the second to the policy document capability. Both run together, each as the caller. | The sentence, the table, what was run and the verified mark for the first; a quoted, cited definition for the second |
| "Show me the open cases for that team" | A follow-up. Conversation context resolves the team from the stored interpretation of the previous answer. | A case list |
| "Which team has the lowest cure rate, and show me its open cases" | Two parts; the second needs the first. The first is answered. | The answer, then: "This depends on the answer above. Ask it next: «Show the open cases of that team»" |
| "What is the cure rate by team, and load the new payments file" | Two parts. Loading has no chat intent — an upload starts from the Ingest page. | The metric answer, then the standard "I can't help with that here" text for the second part |
| "Compare cure rate for the early and late buckets" | One request. The analyst agent uses the semantic layer's comparison, in one query. | One answer. Not a plan: the tool does the comparison |

The collections pack ships no plan intent. Its multi-step needs are met by follow-ups, compound questions, one
agent and one authored workflow, and the report in §3.17 is what would show a reason to add one.

---

## 8. Failure modes

| Failure | Detection | Behaviour |
|---|---|---|
| A single request is split | `false_split_rate` in the routing suite; a review-queue reason | The parts are answered separately; the user sees two partial answers. The look-alike cases exist to keep this rare |
| A compound request is not split | `compound_recall`; the classifier returned no parts, or the hint missed a very short second request | Answered as one request, as before this review, with no worse outcome than the first design |
| One request names two values for a single-valued entity | Extractor finds two different values | The user is asked which one; neither is dropped |
| The classifier model is unavailable for a message that looks compound | `degraded_classification` | The rules' result is used and the warning is shown |
| A part's wording introduced a value the user did not give | Part grounding against the original text | The value is treated as missing and asked for |
| The planner invents an argument | Check 15 | Plan rejected; revised at most twice; then refused |
| The planner names a capability it was not offered, or one that writes | Checks 3 and 12 | Plan rejected; nothing runs |
| The planner cannot build a plan | Empty task list | The decline template; counted |
| An agent repeats itself | Duplicate detection | Duplicate not executed; run ends `no_progress` |
| An agent runs out of steps | Last-step rule | A structured answer from what it has, with a warning |
| One part fails | Task failure | That part reports it; others unaffected |
| A plan step fails for good | Task failure | Request fails; the text names the step |

---

## 9. Left open

- **A write as the last step of a model-written plan.** Excluded here. Examined on 2026-12-15 with approvals
  and governed writes ([deep dive 05 §3.12](./05-governed-actions.md), ADR-022): it stays excluded. An agent
  may return a *proposed action*, which its user starts as a governed request of their own; no plan is
  confirmed as a whole.
- **Replanning after a failure**, using error codes only. Not built; wait for failures it would fix.
- **A part that depends on the previous one, run automatically.** Possible where the first part's capability
  has a typed output and the second has a matching input. Not built; the follow-up is the safer default.
- **An agent as several durable activities.** Not needed while agents are short and read-only.
- **Multi-agent research.** No use case yet (§3.13).
- **The joining-word rule and its three-word threshold** are starting values. The routing suite's look-alike
  cases are how they are tuned. A second request of one or two words, or two requests on separate lines with
  no punctuation, can still be missed when the first matches a pattern and the second matches none.
- **No model was run for this review.** How reliably a classifier splits, how often a planner respects the
  values rule on the first attempt, and how often the last-step rule produces a useful answer are for the
  first live evaluation to show.

---

## Sources

- Anthropic, "Building effective agents" — https://www.anthropic.com/engineering/building-effective-agents
- Anthropic, "How we built our multi-agent research system" — https://www.anthropic.com/engineering/multi-agent-research-system
- Anthropic, "Advanced tool use" — https://www.anthropic.com/engineering/advanced-tool-use
- Salesforce, "Hybrid reasoning with Agentforce Builder and Agent Script" — https://architect.salesforce.com/docs/architect/fundamentals/guide/hybrid-reasoning-agentforce-builder-agent-script
- Salesforce, "A practical guide to reliable AI agents" — https://www.salesforce.com/agentforce/resources/reliable-ai-agents-guide/
- Microsoft, Copilot Studio generative orchestration — https://learn.microsoft.com/en-us/microsoft-copilot-studio/advanced-generative-actions
- Microsoft, Agent Framework orchestrations and Magentic — https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/ and https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/magentic
- Microsoft Research, Magentic-One — https://www.microsoft.com/en-us/research/articles/magentic-one-a-generalist-multi-agent-system-for-solving-complex-tasks/
- Google, Agent Development Kit workflow agents — https://adk.dev/agents/workflow-agents/
- AWS, how Bedrock Agents work, custom orchestration, multi-agent collaboration — https://docs.aws.amazon.com/bedrock/latest/userguide/agents-how.html, https://docs.aws.amazon.com/bedrock/latest/userguide/agents-custom-orchestration.html, https://docs.aws.amazon.com/bedrock/latest/userguide/agents-multi-agent-collaboration.html
- Snowflake, Cortex Agents — https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agents
- Databricks, supervisor agent — https://docs.databricks.com/aws/en/generative-ai/agent-bricks/multi-agent-supervisor
- Temporal, AI cookbook: agentic loop and human in the loop — https://docs.temporal.io/ai/cookbook/agentic-loop-tool-call-claude-python and https://docs.temporal.io/ai/cookbook/human-in-the-loop-python
- LangChain, workflows and agents — https://docs.langchain.com/oss/python/langgraph/workflows-agents
- LangChain, "Plan-and-execute agents" — https://www.langchain.com/blog/planning-agents
- LangChain, "Benchmarking single agent performance" — https://www.langchain.com/blog/react-agent-benchmarking
- Cognition, "Don't build multi-agents" — https://cognition.com/blog/dont-build-multi-agents
- Yao et al., "τ-bench: a benchmark for tool-agent-user interaction in real-world domains" — https://arxiv.org/abs/2406.12045
- Cemri et al., "Why do multi-agent LLM systems fail?" — https://arxiv.org/abs/2503.13657
- Kim et al., "An LLM compiler for parallel function calling" — https://arxiv.org/abs/2312.04511
- Beurer-Kellner et al., "Design patterns for securing LLM agents against prompt injections" — https://arxiv.org/abs/2506.08837
- Debenedetti et al., "Defeating prompt injections by design" (CaMeL) — https://arxiv.org/abs/2503.18813
