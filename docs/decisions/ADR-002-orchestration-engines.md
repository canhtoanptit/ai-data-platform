# ADR-002 — One orchestration core, two engines; LangGraph and Temporal each in one place

**Status:** Accepted · 2026-12-06

## Context

The specification asks for an explicit boundary between LangGraph and Temporal, forbids duplicating workflow
logic in both, and warns against adding Temporal "as a decorative dependency". It also requires deterministic,
test-covered state transitions, approval waits that survive restarts, and a first slice that runs with no
extra infrastructure.

Three kinds of execution exist: short read-only plans answered within a request; anything that writes or waits
for a person; and a bounded reasoning loop inside a single task.

## Decision

1. **A pure orchestration core** (`aep.orchestration.core`): plan in, events in, effects out. No I/O, no clock,
   no randomness. All transition, scheduling, retry and cancellation rules live here and nowhere else.
2. **Two engines drive the same core.**
   - *Inline engine*: asyncio, in the API process, for plans with no side effect, no approval and a short runtime.
   - *Temporal engine*: one generic workflow interprets any validated plan; activities perform the I/O.
     Used for every write, every approval, every wait and every `async` request.
3. **LangGraph is used in exactly one place**: the control flow of a bounded, read-only agent loop. Nodes are
   plain functions calling the platform's model gateway and capability invoker. No LangChain model or tool
   wrappers, no LangGraph checkpointer, no LangGraph interrupts.
4. **Agents read and propose; workflows write.** An agent's allow-list may contain only side-effect-free
   capabilities. Human approval is a workflow concern.
5. The platform never downgrades a write to the inline engine. If durable execution is needed and not
   configured, the request fails with a typed error.

## Alternatives

| Option | Why not |
|---|---|
| Temporal for everything | Adds a network round-trip and a hard dependency to a weather lookup; prevents a zero-infrastructure first slice |
| A database-backed job table instead of Temporal | Re-implements timers, retries, replay, visibility and worker leasing — the parts that are hard to get right |
| LangGraph with a Postgres checkpointer as the durable engine | Durability is tied to the agent framework; approval and retry semantics would live in graph code rather than one tested core; weaker operational tooling for long waits |
| Temporal's LangGraph plugin (graph nodes as activities) | Splits one short agent loop into many activities and requires conditional edges to be deterministic workflow code; no benefit for a read-only loop that can simply be re-run |
| A hand-written agent loop, no LangGraph | Viable — the loop is small. LangGraph is kept because it is the specification's baseline, gives a tested graph runner with a recursion limit, and is widely understood. The port makes it replaceable in one file. |
| Agents that perform writes with in-loop approval | Puts the highest-risk decision inside the least deterministic component |

## Consequences

- Retry, ordering and cancellation behave identically in both engines and are tested without Temporal.
- Temporal is required for milestone 5 onward; milestones 0–4 run without it.
- Activities use `maximum_attempts=1` for task execution; business retries are the core's decision.
- Only identifiers travel through Temporal; plans and outputs stay in Postgres.

## Security implications

The only component able to change enterprise state is a deterministic workflow step that has passed policy
and, where required, approval. A manipulated model can at worst produce a wrong answer or a plan that fails
validation.

A library that runs the loop must not become a second way out for what the loop reads. LangGraph runs on
`langchain-core`, which sends every node's input and output to a LangSmith endpoint when environment
variables turn tracing on. The agent runtime disables that tracing in code, whatever the environment says,
and a test holds it to that (05 §8): prompts, the user's words and tool results leave the process only
through the model gateway.

## Revisit when

- A use case needs an agent to take approved write actions mid-reasoning (then: durable agent runs with
  workflow-level approval, as a new ADR).
- Inline executions regularly approach the synchronous time limit.
- A second durable engine becomes an organisational standard.
