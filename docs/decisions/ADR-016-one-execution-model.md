# ADR-016 — One execution model: workflow manifests compile to plans

**Status:** Accepted · 2026-12-06

> **Extended 2026-12-13 by [ADR-021](./ADR-021-multi-step-requests.md).** There is a fourth source,
> `compound` — the plan the platform builds from the runnable parts of a message that holds several requests.
> A `planner` or `compound` plan may contain no side-effecting task; a planner plan may use only the
> capabilities offered to the planner, and its literal arguments must be traceable to the request.
>
> **Extended 2026-12-15 by [ADR-022](./ADR-022-governed-actions.md).** A side-effecting step waits on one
> authorization record that carries the requester's confirmation and the approval of others; an undo task
> carries neither; a step whose write was sent and not answered ends with an unknown outcome and stops the
> workflow without compensation unless it can be replayed or looked up.

## Context

The specification distinguishes a deterministic *workflow* from a planner-produced *plan*, and requires domain
packs to contribute workflows without touching the orchestrator. Two execution paths would mean two sets of
rules for dependencies, retries, approvals, cancellation and audit — and two places for them to drift.

## Decision

There is one executable shape: the **`Plan`**.

- A model-written plan comes from the planner (`source = planner`).
- A human-written workflow is a `Workflow` manifest compiled to a `Plan` (`source = workflow_manifest`).
- A single governed tool call is a one-task plan (`source = direct`).

All three pass through the same validator and are driven by the same orchestration core under the same engine
selection rule. Workflow manifests may use three things planners may not: `when` conditions, `poll` waits and
`compensation`. The validator rejects them in a planner-sourced plan.

Approval is not a step type. It arises from policy on the capability a step invokes, so a workflow author cannot
forget it and cannot remove it.

The workflow language is deliberately small: steps, dependencies, whole-value references, simple conditions,
polling, compensation. No loops, no expressions, no embedded code.

## Alternatives

| Option | Why not |
|---|---|
| Pack-authored Temporal workflow classes | Maximum flexibility; but pack code would run inside the workflow sandbox with engine privileges, and each pack would re-implement policy and approval calls |
| A BPMN engine for deterministic workflows | A second engine and modelling language beside Temporal; justified only where business users must draw processes |
| A general expression language in manifests | Turns configuration into a programming language and an injection surface |
| Separate executors for workflows and plans | Duplicated semantics and tests |

## Consequences

- Everything proven about plans (ordering, concurrency, retry, cancellation, approval binding) holds for workflows.
- A process too complex for the manifest language becomes several workflows or a tool — or, for a first-party
  need, a platform feature. The escape hatch is a platform change, on purpose.
- The portal can show any execution the same way: a task list with statuses.

## Security implications

One validator and one invoker mean one place to enforce policy before action. No pack-supplied code decides
control flow. Planners cannot emit waits or conditions, which removes a class of resource-holding and
branch-on-content tricks.

*Note, 2026-12-25 (review of the whole design).* Which engine runs a plan no longer depends on how long the
plan may take. The earlier rule sent a plan to the durable engine when its runtime budget exceeded the time
a synchronous call waits; with the default budget (120 s) above the default wait (25 s) that sent every plan
there, and an agent that needed forty seconds was timed out. Now only what a plan *does* selects the engine
— a side effect, an approval, a workflow, a polling step, or an explicit request — and a read that outlasts
the caller's wait is answered `202` and finishes in the process, bounded by the request budget
(02 §5.1, §10.6; 05 §2.2, §6.5). Such a run belongs to the process, not to the call: a client that
disconnects cancels nothing, the cancel endpoint reaches it through its row, and a subject may have only a
few of them going at once. A run's deadline is fixed by where its plan came from, and is moved out when an
approval it waits for would outlast it (02 §10.3).

## Revisit when

- Several use cases need iteration over a collection (consider a bounded `forEach` with a maximum).
- A long-lived entity process (for example a case that lives for months and reacts to events) is needed — that
  is a different workflow shape and deserves its own design.
