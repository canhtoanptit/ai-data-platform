# ADR-021 — Multi-step requests: split what is independent, author what writes, let a model plan only reads

**Status:** Accepted · 2026-12-13 · extends [ADR-016](./ADR-016-one-execution-model.md) and
[ADR-002](./ADR-002-orchestration-engines.md); amends the classifier contract of
[ADR-018](./ADR-018-understanding.md)

> **Followed up 2026-12-15 by [ADR-022](./ADR-022-governed-actions.md)**, which answers the first item under
> "Revisit when". A model-written plan still contains no write, and no plan is confirmed as a whole. An agent
> may instead return a *proposed action* — checked, stored and inert — which its user starts as a governed
> request of their own, confirmed and approved like any other.

## Context

ADR-016 gave the platform one executable shape, the `Plan`, with a validator in front of it and a pure core
behind it. ADR-002 chose the engines and made an agent a bounded, read-only loop. Those hold. A review of the
step against leading platforms and published measurements
([deep dive 04](../deep-dives/04-planning-and-execution.md)) found that the decisions around them were missing
or too loose:

1. **A message containing two requests was answered as one.** The fast path accepted the first intent that
   matched; the rest of the message was dropped without notice. `ComplexitySignals.multi_intent` existed in
   the contract, nothing set it, and no row of the decision table could act on it.
2. **Nothing said which shape a request should take** — one capability, a workflow, an agent or a plan — or
   who decides.
3. **The planner was less constrained than any other model call.** Its literal arguments were checked for
   type only; the validator accepted any registered capability, not just those offered; a model-written plan
   could contain writes up to tier R3; and the planner could not decline.
4. **The planner received the message as typed**, so a follow-up was planned without its subject, and an
   intent with a missing value was planned with a guessed one.
5. **The agent loop ended only on a hard limit**, with no defence against the failures agents are most often
   measured to have: repeating a call, and not knowing when to stop.
6. **Reliability was measured from one run per case.** Published repeated-trial figures for tool-using agents
   show a large gap between succeeding once and succeeding every time.

## Decision

**One order of preference for the shape of a request**, stated for pack authors (08 §8.1): one capability; a
follow-up conversation; several independent parts in one message; an authored workflow; an agent; a
model-written plan. Two rules enforce it:

- **What a model sequences only reads.** An agent's allow-list (rule SF4) and a plan intent's capability list
  (rule SF19) accept read-only capabilities of tier R0 or R1. A sequence that changes state is an authored
  workflow.
- **A plan intent is declared.** The planner runs only for an intent with `strategy: plan`, over that intent's
  2 to 12 capabilities. The unused `ComplexitySignals` are removed.

**Compound requests** (02 §8.7, 05 §4.6):

- A deterministic hint closes the fast paths to a message that looks like two requests; the classifier model
  then returns `parts`, each reworded to stand alone and marked if it depends on the one before.
- Each part is classified, resolved, authorised and given a mode exactly as a single request would be. An
  entity value found in a part counts only if it can also be found in what the user wrote.
- Read-only parts (direct tool, retrieval, agent) run in parallel as a platform-built plan
  (`source = compound`). A part needing input is asked about and becomes the pending clarification. A governed
  action, workflow, plan, dependent part or part beyond the third is not started; the answer gives the wording
  to send on its own. A refused part gets the standard refusal text.
- Each part keeps the answer its own capability produced; a template joins them. No model rewrites them.
- Tenant setting `routing.compound_requests`: `answer` (default) or `ask` (list the parts and ask for one at a
  time — also the behaviour when no part can run).

**The planner** (02 §9, 05 §5):

- Offered only the intent's read-only capabilities; the validator rejects any capability not offered
  (check 3), any side effect in a planner or compound plan, and anything above tier R1 in a planner plan
  (check 12).
- Its goal is the request reworded to stand alone (`IntentResult.standalone_text`). A plan intent with a
  required entity missing is a clarification first. An entity may be `many: true`; a single-valued entity that
  matches two different values is asked about, not resolved by taking the first.
- **Argument grounding (check 15):** every literal in a planner plan is a value found in the user's own words
  (this message and the user's recent messages — not the model's rewording), a member of a closed list in the
  schema, a boolean, a default, a number that appears in those words, or text for an input the capability
  declares in `planning.freeTextInputs`. Otherwise `plan.ungrounded_argument`.
- Up to three **plan examples** per intent, validated with the pack, shown in the prompt.
- It may **decline** with an empty task list: `plan.not_possible`, a template reply, no revision.
- The plan is fixed before anything runs. It is not revised from results or after a failure.

**Showing the plan.** `output.interpretation` of a planned request lists the executed steps by template.
`options.plan_only` returns the validated plan and executes nothing.

**The agent loop** (05 §8): a call identical to an earlier successful one is not executed again, and two
duplicates end the run as `no_progress`; on the last permitted step only `final_answer` is offered and the
model is told so; every run records its stop reason; an allow-list holds at most 12 capabilities. Agents still
cannot call agents or start workflows.

**Measurement** (06 §6.2): compound cases in routing suites; planner suites with argument accuracy, declines
and expected plans; stop reasons for agents; `repeat` and `pass_k` for live runs of any suite that involves a
model. Coverage warnings K10 and K11.

**Improvement.** `aep plans report` groups stored plans by shape; `aep plans export` writes a workflow
skeleton from one.

## Alternatives

| Option | Why not |
|---|---|
| One general agent holding every capability | Accuracy falls as tools and instructions are added; the answers lose each capability's own grounding check; hardest to audit |
| A supervisor agent over specialist agents | About fifteen times the tokens of a chat, conflicting assumptions between workers, a model deciding delegation. Suited to open research, which no current use case is |
| The planner for every compound request | A planner call, a curated catalogue and a failure mode for requests that need none |
| Ask for one request at a time, always | Kept as a setting and as the fallback. As the only behaviour it makes the common case a two-message chore |
| Run a dependent part automatically from the previous part's text | Model-written prose becomes an argument: unbounded, unverifiable, an injection path |
| A model-written plan may end in one approved write | The approver sees a payload, not the sequence that led to it, and repeated-trial figures for model-sequenced actions are poor. To be reconsidered with approvals and governed writes |
| Replan after each step, or after a failure | The first is an agent, which already exists with limits. The second is plausible with error codes only; not built until measurements show failures it would fix |
| Trust the schema for plan arguments | Type-correct and wrong is the failure that looks most like success |
| A second model to verify plans or agent answers | A probabilistic check where exact ones are available: schema, grounding, cited calls, numeric match |
| Each agent step as its own durable activity | The recommended shape for long-lived agents. For a read-only loop of at most five minutes, restarting is simpler |

## Consequences

- A message recognised as holding two requests gets two answers or an explicit statement about each, and
  nothing that changes state starts because it was mentioned next to a question. Recognition rests on a
  heuristic hint plus the classifier; a very short second request that no pattern matches can still be missed
  (05 §3.5), and the routing suite measures how often.
- The planner is narrower than before: it cannot write, cannot leave its catalogue and cannot invent a value.
  Some requests the first design would have attempted are now declined or asked about.
- A compound-looking message costs one classifier call even when the rules could have settled it.
- The classifier's output contract grows (`standalone`, `parts`); its prompt version changes.
- Pack authors have more to declare for a plan intent — examples, required values, free-text inputs — and
  nothing more for the common shapes.
- The first use case ships no plan intent. The planner path is exercised by the sample pack only until a use
  case declares one.
- Work packages: WP-4.5 is new; WP-1.2, 2.3, 2.4, 4.1–4.4, 7.1, 7.2, 7.5, 8.2 and 9.7 change.

## Security implications

- The planner never sees a tool result and a plan is never revised from one, so retrieved or returned content
  cannot change which capabilities run. Content can still reach the arguments of later tasks through
  bindings; classification (check 14) and taint (04 §7.4) continue to apply, and model-written plans cannot
  write.
- Part texts and the standalone wording are model output derived from the user's message and recent turns.
  They pass the input guards, they cannot introduce entity values, and each part is authorised separately as
  the caller.
- A refused part uses the same text as a refused request and reveals nothing more.
- New scenarios S38–S42 (04 §12).

## Revisit when

- Approvals and governed writes are reviewed: plan confirmation by the user, and whether a model-written plan
  may end in a write.
- The plans report shows dependent chains common enough to run automatically, or failures a second plan would
  fix.
- A use case needs open-ended research across many sources.
- Agents become long-running or need to write.
