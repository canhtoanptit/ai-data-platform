# ADR-022 — Governed actions: the requester confirms, approvers are routed and told, an unknown outcome is never called a failure, and agents propose

**Status:** Accepted · 2026-12-15 · extends [ADR-016](./ADR-016-one-execution-model.md) and
[ADR-021](./ADR-021-multi-step-requests.md)

## Context

The first design bound an approval to the exact payload with a hash, verified it again at the tool gateway,
barred the requester from approving and rendered what the approver reads from templates. A review of the step
against agent platforms, workflow products, control standards and published measurements
([deep dive 05](../deep-dives/05-governed-actions.md)) found those choices sound and the following missing:

1. **No confirmation by the requester.** A write asked for in a sentence ran on extracted values the requester
   never saw resolved. Approval by another person answers "is this allowed", not "is this what was meant".
2. **Approvers were never notified**, reminded or escalated to.
3. **Approvers could not depend on the arguments.** One list per capability; no table of amounts and levels.
4. **The approver saw a summary and a payload** — not the facts the action rests on — and nothing checked
   how recently they had signed in, required a reason for rejecting, or measured whether approvals were read.
5. **A write that timed out was recorded as failed**, inviting the repeat that creates a duplicate. Upstreams
   without idempotency keys had no alternative.
6. **A compensation was subject to approval like any action**, so a failed workflow could wait half-undone.
7. **Agents could not hand over an action.** ADR-021 left open whether model-sequenced work may end in a
   write.

## Decision

**Origin.** Every request records where it came from — `text`, `invoke`, `proposal`, `service` — in
`RequestContext.origin` and in the policy input.

**One authorization record per side-effecting step, with two stages** (02 §13).

- *Confirmation by the requester*: status `awaiting_confirmation`; decided only by the requester, with the
  payload hash, within `AEP_CONFIRMATION_TTL_S` (900 s); in a text channel by a reply matched against fixed
  word lists — accepted only when the confirmation was the last thing that happened in that conversation —
  never interpreted by a model. One per conversation: a request that needs confirming cancels an older one
  of another workflow. Asked once per run, at its first side effect. Required by the policy obligation
  `require_confirmation`, for the first side-effecting step of a run, when any of these holds: the origin is
  `proposal`; the capability's `confirmation.mode` is `always`; it is `auto` and the origin is `text`; the
  caller set `options.confirm` and the mode is not `never`. `never` is allowed only for tier R2 reversible
  capabilities and never covers a proposal. The confirmation state reaches policy from stored records
  through one verifier, at the invoker and again at the gateway; and `origin`, the confirm flag and a
  request's starting taint are stored on the request row so a durable workflow sees them when it resumes.
- *Approval by others*: as before, now with `approval.routes` — an ordered list of conditions on the
  arguments, each with approver principals and `minApprovals` (1–3) — optional `escalation`, and
  `acknowledgements` an approver must tick. A route decides who and may raise how many; whether approval is
  needed stays with policy. A route makes a principal eligible; deciding also needs the tenant's
  `platform.approvals.decide` binding, and `aep approvals check` reports a route nobody can satisfy. A rejection requires a comment. For tier R3 and tainted runs the
  approver's authentication must be no older than the tenant's `approvals.decision_max_auth_age_seconds`
  (900); otherwise the standard step-up challenge is returned.
- The approver's view adds `approvalEvidence` (named references to earlier steps' outputs, declared on the
  workflow step), the origin, the matched route and how the step is undone. Everything shown is rendered from
  stored data.

**Notification** (02 §13.6). A `Notifier` port, called for requested, reminder, escalated, decided and
expired. The built-in implementation posts a signed message — never the payload — to a tenant-configured
endpoint.

**Unknown outcomes** (02 §11.7, 05 §6.8). A side-effecting call that times out or loses its connection after
the request was sent is recorded as `unknown` with error `tool.outcome_unknown`. If the upstream honours the
idempotency key it is retried with the same key. If the capability declares `reconcile` — a read-only
capability answering whether the action happened — that runs three times, after waits of 5 s, 30 s and
120 s, and the write is not re-sent: found means succeeded once; not found three times means it did not
happen. Otherwise the workflow stops **without compensating**, raises an alert, and a person records the
outcome. A tier R3 capability must have one of the first two (rule SF20), and a capability that claims to be
idempotent must say how — the upstream replays by key, or the operation is naturally repeatable (rule SF26) —
because the platform repeats an unanswered call on that claim. An engine that loses the activity executing a
write marks the execution unknown before reporting it, so it is never left looking as if it were running.

**Compensation** is authorised by the action it undoes: it needs the permission and is audited, and it does
not require a new confirmation or approval. The exemption is fenced (rule SF24): the undo capability declares
under `risk.undoes` what it reverses, is not of a higher tier, and binds only to its own step's output; and
the task-id prefix `undo_` is reserved to the tasks the core creates.

**Proposed actions** (02 §13.7, 05 §8). An agent whose manifest lists `mayPropose` may return up to three
proposals. Each is validated (capability on the list and permitted; arguments fit the schema; every value
traceable to the user's words, a tool result of the run, a closed list, or a declared free-text input),
stored, and returned by id with a template-rendered summary. The user starts it with `invoke.proposal_id`;
the arguments cannot be changed by the client; the origin is `proposal`; the stored taint becomes the new
request's taint. A model-written plan still contains no write (ADR-021 stands): model-sequenced work may end
in a proposal, never in an execution.

**Measurement.** Metrics for confirmations, decision and review times, escalations, unknown outcomes and
proposals; `aep approvals report` and `aep approvals check`; four alerts; a drill with seeded requests that
should be rejected.

## Alternatives

| Option | Why not |
|---|---|
| Confirm every write regardless of origin | Produces habitual acceptance — one vendor measures 93 % of prompts accepted. A form the user filled in is already a confirmation |
| Rely on the approver to catch a misunderstood request | The approver cannot know what the requester meant |
| A model restates the action, or interprets the reply | Model text can differ from the payload; a reply such as "yes, but 60" is an edit, which is a new request |
| A model approves or pre-screens | Offered by one vendor in preview with cautions; another's own test shows a 17 % miss rate on the actions that matter |
| Approvers may edit the payload | The approver becomes the author of what they approve; the hash binding and separation of duties both break |
| Approver selection in policy code | Policy decides whether; the table of who approves what is signed data and belongs in the manifest |
| Record a timeout as failed and let the user retry | The duplicate-write failure. At-least-once execution is the documented norm of every durable engine reviewed |
| Compensate on an unknown outcome | Undoing earlier steps around an action that may have happened can compound the damage |
| A paused "waiting for resolution" task state | Correct in the long run; needs a resumable path through both engines. First release records the resolution and leaves remaining steps to a person |
| Agents call writes behind an approval prompt | The prompt becomes the only barrier between a steered model and an action, many times a day |
| Proposal arguments round-trip through the client | They can be altered, and the taint of the run that produced them is lost |
| Execute then offer undo for low-risk writes | The better experience where undo is real. Left open; `confirmation.mode: never` covers the simplest cases |

## Consequences

- A write requested in a sentence takes one more step by the requester. A write from a form does not.
- The sample scenario T05 gains a confirmation before the approval; T18 (a write whose outcome is unknown)
  and T19 (an agent proposes an action) are new.
- Pack authors declare more for a write: confirmation mode, routes, evidence, acknowledgements, and either
  idempotency or a `reconcile`. Rules SF20–SF26 and C12, and warning K12, check them.
- The owner of each system of record has work to do before a tier R3 action can ship.
- The platform now sends outbound notifications, which is a new egress to configure and monitor.
- Four work packages are new (WP-5.5 the requester's confirmation, WP-5.6 unknown outcomes, WP-5.7
  notifications and the report, WP-5.8 proposed actions); WP-1.2, 2.1, 3.1, 3.2, 4.1, 4.2, 5.1, 5.2, 5.3, 7.1,
  7.4, 8.2, 9.5 and 9.6 change. Fifty-four in all.
- `waiting_confirmation` is reported to callers but is not a stored state: the orchestration core still knows
  one "waiting for a person" status, which keeps the state machine and both engines unchanged.

## Security implications

- Confirmation and approval are both verified at the gateway from the stored record and the recomputed hash;
  neither a model nor a client assertion can stand in for them.
- A text reply confirms only the caller's own pending action in the same conversation, by exact match.
- A proposal cannot widen what a user may do: it is checked against their permissions when made and the
  request it starts is authorised like any other, and is always confirmed. It cannot launder untrusted
  content: taint is stored with it, written to the request it starts, and read back by the durable engine.
- Notifications carry no payload and are signed; the endpoint is tenant configuration, reachable only if its
  host is on the operator's list, with redirects off and a secret from the tenant's own scope.
- A pack cannot appoint approvers: its routes name principals, but only the tenant's role bindings let them
  decide.
- New scenarios S43–S47 (04 §12).

*Note, 2026-12-25 (review of the whole design).* Four rules were added where this decision met the identity
rules of [ADR-024](./ADR-024-identity-administration-isolation.md). A write whose outcome is unknown stays
unknown when the attempt to repeat it or look it up is refused — because its requester was locked, a budget
ran out, an approval lapsed: a refusal to look again does not make "may have happened" into "failed"
(02 §10.2). An undo is not stopped by a lock, a suspension or a closed authorization window, since refusing
it would leave a write standing *because* the account was stopped (04 §3.5). An approval counts only while
the person who gave it is not locked (02 §13.3). And values a capability takes from the request context —
today's date above all — are fixed when a step is first checked, so the action approved overnight is the
action that runs (05 §7).

## Revisit when

- A use case needs approvers by relationship (manager, record owner), delegation, or limits on value over
  time. (A limit on the number of writes per account per hour was added by
  [ADR-023](./ADR-023-untrusted-content.md), 2026-12-23, which also makes the taint that triggers approval
  here more precise.)
- Undo is available for enough writes to replace confirmation for them.
- Unknown outcomes are frequent enough that recording a resolution without resuming is a burden.
