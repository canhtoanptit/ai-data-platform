# Deep dive 05 — Actions that change something

How the platform handles a request that changes state in another system — "create a purchase order for 50
units", "record a promise to pay of 500 for case 7001", "load this file". This document compares the step with
how leading platforms and established controls handle it, lays out the alternatives for every sub-step, and
records what changed in the design as a result.

- **Reviewed:** 2026-12-15, against vendor documentation, standards and published measurements (sources at
  the end).
- **Scope:** English only. From the moment a request is understood as a write to the moment its outcome is
  known: preparation, the requester's confirmation, approval by others, execution exactly once, an unknown
  outcome, undoing, and how an agent's finding becomes an action. Content that tries to steer an action
  (injection, taint) is the next review; who a caller is and what policy allows is the one after.
- **Decision record:** [ADR-022](../decisions/ADR-022-governed-actions.md), extending
  [ADR-016](../decisions/ADR-016-one-execution-model.md) and [ADR-021](../decisions/ADR-021-multi-step-requests.md).
- **Authoritative design after this review:** [02 §5.7, §11.4, §11.7, §12 and §13](../platform/02-contracts.md),
  [03 §6 and §8](../platform/03-data-model.md), [04 §4.3, §6 and §12](../platform/04-security-governance.md),
  [05 §2.2, §6.6–§6.8, §8 and §9](../platform/05-runtime-design.md), [06 §8](../platform/06-observability-evaluation.md),
  [07 §7](../platform/07-deployment-operations.md),
  [08 §4.3, §5, §6, §7 and §12](../platform/08-domain-pack-sdk.md), [usecases/01 §2](../usecases/01-sample-pack.md),
  [usecases/02 §8](../usecases/02-collections-pack.md).
- **Work packages affected:** WP-1.2, WP-2.1, WP-3.1, WP-3.2, WP-4.1, WP-4.2, WP-5.1, WP-5.2, WP-5.3, WP-7.1,
  WP-7.4, WP-8.2, WP-9.5, WP-9.6, and the new WP-5.5 (the requester's confirmation), WP-5.6 (unknown
  outcomes), WP-5.7 (notifications, escalation and the approvals report) and WP-5.8 (proposed actions).

---

## 1. Findings in brief

1. **The core control was right.** An approval is a structured record bound by a hash to the exact payload,
   checked again at the one place the action can happen, with the requester barred from approving. That is
   the same idea payment regulation calls dynamic linking, and it is stronger than what most agent frameworks
   offer. It stays.
2. **Nobody confirmed what they asked for.** A write requested in a sentence ran with the values the platform
   had extracted — the case, the amount, the date — and the person who typed the sentence never saw them
   resolved. Where no second person was required, the action simply ran. Every agent platform reviewed has a
   confirmation by the requester; this design had only approval by someone else, which is a different control
   answering a different question.
3. **An approver had no way to find out there was something to approve.** There was no notification, no
   reminder and no escalation; a request waited until someone happened to look, and expired after a day.
   A control nobody is told about is a queue that times out.
4. **Who approves could not depend on what is being approved.** Approvers were one fixed list per capability.
   Every organisation that approves anything has a table — this amount, that level — and the design could
   not express one.
5. **The dangerous failure was reported as a safe one.** A write that timed out was recorded as `failed`.
   It may have happened. A user told "it failed" asks again, and the second purchase order, payment or
   message is the classic duplicate. Durable-execution vendors are explicit that an activity "may be executed
   multiple times"; the design had idempotency keys for upstreams that support them and nothing for those
   that do not.
6. **Approvals wear out.** One vendor reports that users accepted 93 % of permission prompts and names the
   result approval fatigue; regulation tells overseers to stay aware of automation bias; guidance on
   over-reliance warns that confirmation dialogs can backfire. The design asked for approval by tier and
   offered the approver a summary and a payload — no evidence, no reason to slow down on the cases that
   matter, and no measure of whether approvers were reading.
7. **"Agents read and propose" had no way to propose.** The previous review left a question open: may
   model-sequenced work end in a write? The answer is that it ends in a *proposal* — an inert, validated,
   stored description of one action — which the user turns into a governed request by pressing it.
8. **The domain experts this step needs are the people who own the control and the system being changed.**
   The control owner (risk, compliance or internal audit) supplies the approval table, the evidence an
   approver must see and what they must acknowledge. The owner of the system of record supplies an
   idempotency key, a way to ask "did it happen?", and a way to undo. Without the second, no amount of
   platform design makes a write safe.
9. **Ten gaps, all closed in the design** (§4):

   | Gap | What it would have caused in the collections use case |
   |---|---|
   | No confirmation by the requester | "Record a promise of 500 for case 7010" recorded against 7001, because that is what was extracted; the team lead approves a well-formed request for the wrong case |
   | Approvers are never told | A promise to pay waits a day and expires; the collector records it by hand in the old system |
   | One approver list per capability | A 50 and a 50,000 write-off go to the same people with the same single approval |
   | The approver sees a payload and a sentence | Approval without the case's current status or existing promises — the facts that make it right or wrong |
   | Nothing checks who is at the keyboard | An approval made from a session left open since the morning |
   | A reject needs no reason | The requester does not know what to change |
   | A timed-out write is "failed" | The collector repeats it; the customer has two promises on file |
   | Compensation may itself wait for approval | A failed workflow stuck half-undone until an approver wakes up |
   | An agent cannot hand over an action | The analyst finds twelve broken promises and the user retypes each case number |
   | Nothing measures the control | Nobody notices that one approver approves everything within three seconds |

---

## 2. What leading platforms do

| Platform | Who is asked, and how | Notable detail |
|---|---|---|
| **LangChain / LangGraph** — human-in-the-loop middleware | Whoever resumes the run: approve, edit, reject or respond, configured per tool, optionally by a predicate on the arguments | Needs a persistent checkpointer. Edits replace the call; the documentation says to edit "conservatively" and not to use "respond" to deny a side-effecting tool, because it reads as a successful result |
| **OpenAI Agents SDK** | The application's user: a tool sets `needsApproval` to true or to a function of its arguments; the run returns interruptions and a serialisable state | "Always approve" for the rest of the run is offered |
| **Amazon Bedrock Agents** | The end user: a confirm-or-deny question per action | Stated purpose: "safeguard your application from malicious prompt injections" |
| **Google ADK** | The user: a yes/no pause, or a structured confirmation; the need can be a function of the arguments (`amount > 1000`) | Not supported with the database-backed session service; experimental in three languages |
| **Microsoft Agent Framework** | The caller receives the pending function call and answers approve or not | Guidance: "validate and authorize them before application code performs side effects" |
| **Microsoft Copilot Studio / Power Automate** — approvals | Named approvers: everyone-must-approve, sequential stages, custom responses; from e-mail, an approvals centre or the mobile app | An *AI approval* stage exists in preview, with the advice to "exercise care … for highly sensitive approvals"; humans can follow it |
| **Salesforce Agentforce** | The user: "Require user confirmation" per action; the agent restates the intended change and waits | Salesforce's own workshop turns it on for every write action |
| **ServiceNow** | A designated person: an agent step in a flow runs *supervised* (waits for review) or *autonomous* | The choice is made per step by the flow's author |
| **Model Context Protocol** — elicitation | The user, through the client: accept, decline or cancel | "Servers MUST NOT use elicitation to request sensitive information"; clients should show which server asks |
| **Camunda** | A user task: assignee, candidate groups, due date; errors that retries cannot fix become incidents that "require human intervention" | Job handlers run at least once; the guidance is business idempotency or a caller-supplied id |
| **Temporal** | A signal while the workflow waits at no cost; compensations registered before each step and run in reverse | "The Activity may be executed multiple times"; idempotency key = run id plus activity id |
| **Stripe** — idempotent requests | — | The first result for a key is stored and replayed, "including 500 errors"; the same key with different parameters is an error; keys live at least 24 hours |

Standards and measurements that drove the design:

| Source | What it says | Consequence here |
|---|---|---|
| Payment regulation (EU 2018/389, Art. 5, dynamic linking) | The payer is made aware of the amount and the payee; the authentication code is specific to them; any change invalidates it | The existing payload hash, kept; now applied to the requester's confirmation as well |
| NIST SP 800-53 AC-5 and AC-3(2) | Separation of duties reduces abuse "without collusion"; dual authorization reduces insider risk, with a caveat about delay where an immediate response is needed | Requester may not approve; dual control stays optional and per route; escalation exists so a control does not become an outage |
| EU AI Act Art. 14 | Overseers must be able to understand, to "remain aware of … automation bias", to override, and to stop | Evidence and acknowledgements for the approver; a measure of approval behaviour; the existing kill switch |
| OWASP LLM06 Excessive Agency; Agentic ASI02, ASI09 | "Require a human to approve high-impact actions"; "implement authorization in downstream systems rather than relying on an LLM"; confirmations for destructive actions; beware "blind approval" | Approval is enforced at the gateway and the system of record, never by a model; proposals are inert |
| Anthropic, on permission prompts | "Users accept 93% of them anyway" — approval fatigue. A classifier standing in for the approver missed 17 % of over-eager actions in their own test, "the honest number" | Ask less, and only where it changes an outcome; no model as approver |
| Microsoft, over-reliance guidance | Friction and confirmation dialogs are mitigations that "can backfire"; explanations "can increase user trust even when they are incorrect" | The preview is rendered from templates and data, not written by a model; acknowledgements are few and specific |
| RFC 9470 | A resource can demand a fresh or stronger authentication: `insufficient_user_authentication`, `max_age`, `acr_values` | Decisions on high-impact actions require a recent sign-in |
| Temporal; Camunda; Stripe | At-least-once execution is normal; the caller makes it safe with a key the upstream honours | Every write carries a key; an upstream without key support must offer a lookup instead |

What these have in common:

1. **The need for a human is declared on the action**, often as a function of its arguments — not decided by a
   model in the moment.
2. **Two different controls are often confused.** Agent frameworks ask the *user* to confirm what they meant;
   workflow products ask *someone else* to approve what is allowed. A platform for enterprise writes needs
   both, and should not use one where the other is meant.
3. **What is approved must be what runs.** Any edit after approval is a new request.
4. **The run pauses durably** and resumes from stored state; nothing holds a connection open.
5. **Prompts that are always accepted stop being read.** Calibrate by risk; measure.
6. **Authorization is enforced downstream**, in the gateway and the system of record.
7. **Execution is at least once.** Safety comes from idempotency, and from being honest when the outcome is
   not known.
8. **A model as approver is offered only with warnings**, and its measured miss rate supports the warnings.

---

## 3. The step in detail

### 3.1 Where a request to change something comes from

Four origins, now recorded on every request and visible to policy:

| Origin | Example | Who chose the values |
|---|---|---|
| `text` | "Record a promise of 500 for case 7001 on Friday" | The platform, by extraction from a sentence |
| `invoke` | A form or button in a channel sends the capability and its arguments | The person, in a structured screen |
| `proposal` | The user presses an action an agent proposed (§3.12) | A model, from tool results, checked by the platform |
| `service` | A scheduled job with a service identity | A program |

The distinction matters because the right control differs. Values a person entered in a form have already been
seen by that person. Values extracted from a sentence or written by a model have not.

### 3.2 How much control an action needs

Tiers stay as they are (04 §6.1): R2 a reversible write, R3 a high-impact one, R4 never. What changes is that
three separate questions are now answered separately, each by declaration:

| Question | Answered by | Default |
|---|---|---|
| Must the requester confirm the resolved action? | `confirmation.mode` on the capability: `auto`, `always`, `never` | `auto`: yes when the origin is `text` or `proposal`; no for `invoke` and `service` |
| Must someone else approve? | Policy, as before: tier R3, a tenant setting for R2, the manifest's `approval.mode: always`, a tainted run, or a pack rule | — |
| Who, and how many? | `approval.routes` on the capability: an ordered list of conditions on the arguments, each naming approver principals and a number of approvals | The capability's `approverPrincipals`, one approval |

`never` is accepted only for a tier R2, reversible capability (rule SF21): it exists so that "add a note to the
case" does not earn a prompt that everyone learns to click through. It never covers an action an agent
proposed — values a model chose are always shown to the person who presses the button — and a channel can
ask for a confirmation the origin would not have triggered (`options.confirm`).

A route table is the organisation's delegation of authority written where a reviewer can read it:

```yaml
approval:
  routes:
    - when: [ { argument: amount, op: gt, value: 10000 } ]
      approverPrincipals: ["role:collections_manager"]
      minApprovals: 2
    - when: [ { argument: amount, op: gt, value: 1000 } ]
      approverPrincipals: ["role:collections_manager"]
    - approverPrincipals: ["role:collections_team_lead"]
```

A route decides who approves and may raise how many; it never decides whether approval is needed. That stays
with policy — the tier, the tenant's settings, and pack rules over the few arguments a capability exposes to
them — so the question "does this need a second person at all?" has one home.

| Alternative | Why not |
|---|---|
| Confirm every write, always | The configuration measured to produce habitual approval. A form already is a confirmation |
| Let the model decide when to ask | The model is the component whose mistakes the control exists to catch |
| Approvers computed by policy code | Policy answers *whether*; a table of who approves what is data that a control owner signs, and belongs in the manifest |
| "The requester's manager" as approver | Needs a directory attribute the first release does not carry. Left open (§9) |
| Auto-approval below a threshold | Already expressible for a tier R2 action: a pack policy rule that demands approval only above an amount. Tier R3 is always approved, by definition of the tier |

### 3.3 Preparing: knowing everything before anything changes

A governed action is a workflow, even when it is one write (decision table row 8). Its read-only steps run
first — look up the case, validate the order, describe the staged file — and only then does the first
side-effecting step reach preflight with its arguments fully resolved. Confirmation and approval both happen
there, on that payload.

Two practices make the payload worth approving:

- **Put the state you relied on into the arguments.** The ingest workflow already does: the file's checksum
  is an argument of the load step, so a file replaced after approval no longer matches the hash. The general
  form is a version, an `etag` or a checksum of the record being changed, which the system of record checks
  when it writes. It turns "the world moved between approval and execution" from a silent wrong write into a
  refused one.
- **Bulk is one action with a list**, not a loop: one tool call, a bounded list, totals in the summary, the
  list in the payload — so that one approval covers exactly the set that will change.

### 3.4 The requester confirms

Before the first side-effecting step of a run whose origin is `text` or `proposal`, the platform stops and
shows the requester what it is about to do: the summary and consequences rendered from the capability's
templates, the resolved arguments, whether it can be undone, and who will be asked to approve next. The
request is `waiting_confirmation`.

- **It is the same record, one stage earlier.** The authorization record for the step starts in
  `awaiting_confirmation`; the requester's decision moves it to `pending` (approvers are then told) or, when
  no one else must approve, straight to `approved`. One record, one hash, one check at the gateway.
- **Bound to the payload.** A confirmation carries the payload hash, like an approval.
- **Only the requester can give it**, and only for fifteen minutes.
- **In a text channel a reply works, deterministically.** The requester's next message is compared, after
  folding, with two short fixed lists — "confirm", "yes" … and "cancel", "no" …. A match confirms or cancels,
  but only when the confirmation was the last thing that happened in that conversation: a "yes" typed after
  another question answers that question, not this one. Any other message is handled as an ordinary message
  and leaves the pending action as it is — still confirmable with its button until it lapses. No model
  interprets a confirmation.
- **One at a time.** A newer request awaiting confirmation in the same conversation cancels the older one, so
  there is never a question of which action a "yes" refers to.
- **Approvers are not disturbed by requests nobody confirmed.** They are notified when the requester
  confirms, not before.
- **Once per run.** A workflow with several writes is confirmed at its first, where the requester is also
  shown the steps that follow; approval is still demanded step by step, on each step's own payload.

| Alternative | Why not |
|---|---|
| Treat the approver as the check on extraction | The approver judges whether the action is allowed, not whether it is what the requester meant, and cannot know the second |
| Ask the model to restate the action for confirmation | The restatement is then model text that may differ from the payload; a template over the payload cannot |
| Let a model read "yes, but make it 60" | An edit is a new request with a new payload; it gets its own preview |
| Execute, then offer undo, for low-risk writes | A better experience where undo is real. Left open (§9); `never` covers the simplest cases now |

### 3.5 Who approves

- **Routes** choose approvers and the number of approvals from the arguments (§3.2). The matched route is
  stored on the record.
- **Separation of duties** is unchanged: the requester cannot approve; with two approvals they are two
  different people.
- **Any holder of an approver principal may decide** — provided the tenant has given that role the right to
  decide approvals at all. A route makes a principal eligible; the tenant's own role bindings make it able,
  so a pack cannot appoint approvers by itself, and a command checks that every route can be satisfied.
  Leave and absence are handled by putting more than one person in a role, which is also why delegation is
  not a platform feature yet.
- **Escalation.** A route or capability may name principals who become eligible after a stated time. The
  record says when it was escalated and to whom.
- **Expiry** stays: 24 hours by default, at most 7 days. An expired approval fails the step; nothing changed.

### 3.6 What the approver sees

| Shown | Source |
|---|---|
| What will happen, in one sentence, and its consequences | The capability's templates over the payload |
| The exact arguments | The payload, with redaction for display only |
| The facts the action rests on — the validation result, the case's current status, the file's row count | `approvalEvidence` on the workflow step: named references to earlier steps' outputs |
| The requester, their words, and the origin | The request |
| Why approval was demanded, and which route matched | The policy rule and the route |
| Whether the run read untrusted content, and from where | Taint sources |
| Whether it can be undone, and by what | The step's compensation |
| What the approver must acknowledge | `approval.acknowledgements`: at most five specific statements |

All of it is rendered from stored data by templates. An approver never relies on a sentence a model wrote.

Acknowledgements are the one deliberate piece of friction: a short list the control owner writes — "The
customer agreed to this amount on a recorded call" — each to be ticked before approving. They are for tier R3,
they are few, and they name the thing that is most often wrong.

### 3.7 Deciding

- **A recent sign-in for decisions that matter.** For tier R3 and for tainted runs, a decision is refused when
  the approver's authentication is older than the tenant's limit (15 minutes by default), with the standard
  challenge that tells the client to re-authenticate. The decision records when and how the approver signed
  in.
- **A rejection carries a reason**, which the requester sees.
- **An approver cannot edit.** A different payload is a different request; the requester submits it and
  confirms it. Editing would make the approver the author of what they approve.
- **The hash is submitted with the decision**, as before, and verified again when the action runs.

### 3.8 Telling people

The platform now has a notifier: a port with one job, called when an approver is needed, reminded or added by
escalation, and when the requester's action is decided or expires.

- The built-in implementation posts a signed message to a tenant-configured endpoint — a chat or mail bridge
  the enterprise already runs. It carries the action's title, who asked, when it expires and a link, and the
  rendered summary only if the tenant turns that on. It never carries the payload.
- Delivery is an outbox with retries, sent through the same egress control as any tool call: a URL a tenant
  configures is otherwise a way to make the platform call anything.
- A channel's inbox reads `GET /v1/approvals?scope=assigned`; the portal gains that page (usecases/02 §11).
- One reminder at half the lifetime by default; escalation where declared.

### 3.9 Executing exactly once

Unchanged in principle: every write carries an idempotency key derived from the workflow, the task and the
arguments; the gateway returns the recorded result for a key it has already completed; the key is forwarded
to the upstream. What this review adds is a requirement on the upstream:

| The system of record offers | Then |
|---|---|
| An idempotency key it honours | A retry is safe and the orchestrator may retry |
| No key, but a way to look the action up | The capability declares `reconcile`: a read-only capability that answers "was this done?" |
| Neither | Allowed for tier R2 with a warning; refused for tier R3 (rule SF20) |

### 3.10 When the outcome is not known

A write that times out, or whose connection drops after the request was sent, has an **unknown** outcome. It
is recorded as `unknown`, never as `failed`.

| Situation | What happens |
|---|---|
| The upstream honours the key | Retried with the same key; the upstream's stored answer settles it |
| The capability declares `reconcile` | The lookup runs three times — 5 seconds after the unanswered call, then 30 seconds later, then 2 minutes later — and the write is never re-sent. Found: the step succeeded, once, with the output the lookup returned. Not found three times: the step did not happen and fails as such, and earlier steps are undone |
| Neither | The step fails with `tool.outcome_unknown`. The workflow stops **without compensating** — undoing earlier steps around an action that may have happened can make things worse. An alert is raised; a person checks the system of record and records what they found |

The user is told the truth in each case. For the last: "I could not confirm whether this was done. Do not
repeat it — the owner has been alerted." That sentence is the difference between an incident and a duplicate.

### 3.11 Undoing

Compensation works as before (05 §6.6): declared per workflow step, run in reverse completion order when a
later step fails. Two clarifications:

- **A compensation is authorised by the action it undoes.** It needs the permission, it is audited, and it
  does not wait for a new approval or confirmation — whoever confirmed and approved the original step was
  shown how it is undone. A failed workflow must not sit half-reversed waiting for a person. So that this is
  not a way round approval: the capability used as an undo must itself declare which capability it reverses,
  so "this is an undo" is a reviewed statement and not a label a workflow author attaches; it may not be of
  a higher tier; its inputs come only from the step it reverses; and only the platform creates undo tasks,
  for steps that ran.
- **A step whose outcome was reconciled as done is compensated like any other.** A step whose outcome is
  still unknown stops everything (§3.10).

### 3.12 An agent's finding becomes an action

Agents stay read-only. An agent whose manifest lists capabilities under `mayPropose` may return up to three
**proposed actions** with its answer: a capability and its arguments.

- **Checked like a plan argument.** The capability must be on the list and permitted to the user; the
  arguments must fit its schema; and every value must come from the user's own words, from a result of a
  tool call in that run, from a closed list in the schema, or be text for a declared free-text input. A
  proposal that fails is dropped and counted; the answer stands.
- **Stored, then shown.** The platform keeps the proposal and returns its id, its title and the same
  template-rendered summary an approver would see. The model's wording is not what the user presses.
- **Pressing it is a new request**, by that user, naming the proposal id. The client cannot change the
  arguments. Its origin is `proposal`, so the requester confirms it (§3.4).
- **Taint travels with it.** A proposal made in a run that read untrusted content is marked, and the request
  it starts is tainted too — so policy demands approval by another person, as for any tainted write.

This answers the question the previous review left open: model-sequenced work never ends in a write; it may
end in a proposal.

| Alternative | Why not |
|---|---|
| Let agents call write capabilities with approval | The approval prompt becomes the only thing between a steered model and an action, shown many times a day |
| Return proposals as plain suggestions the user retypes | Loses the values the agent found; invites transcription errors |
| Send the arguments to the client and accept them back | A client, or an attacker in the page, can alter them; and the taint is lost |

### 3.13 Actions with no person behind them

A scheduled job calls with a service identity. There is no requester to confirm, so confirmation does not
apply; approval applies exactly as policy says, and an approval requested by a service is one any eligible
approver may decide. A tenant that wants no unattended high-impact writes sets tier R3 capabilities to
`approval.mode: always`, which is already the default treatment.

### 3.14 Measuring whether the control works

| Measure | Why |
|---|---|
| Confirmations: confirmed, cancelled, expired | A high cancel rate means extraction is wrong; a zero cancel rate over months means nobody reads |
| Time from request to decision; share that expired unanswered | Whether the control is a control or a delay |
| Time from an approver first opening a request to deciding | The share decided within a few seconds is the nearest available sign of habitual approval |
| Approval rate by capability and by approver | Near 100 % at volume is a reason to revisit the rule or the route, not a success |
| Unknown outcomes and how each was resolved | The count that must stay near zero and never be unresolved |
| Proposals offered, dropped, used | Whether agents propose usefully |

`aep approvals report` prints these per capability for a period, with no payloads — the document a control
owner reviews each quarter. Four alerts: an unresolved unknown outcome (page); notifications failing; a
capability where almost every approval at volume was instant; approvals expiring unanswered (tickets).

Before go-live and periodically afterwards, the control owner runs a **drill** in the pre-production tenant,
against the system of record's test environment, with the people who will approve in production: a handful of
requests, two of which should be rejected on the evidence shown. A control that approves them has been
measured.

### 3.15 Improving

- A route whose approvals are all instant is a candidate for better evidence, for a higher threshold in the
  pack's policy rule, or for the conclusion that this action needs no second person.
- A capability whose confirmations are often cancelled has an understanding problem: its entities and
  examples go back through the loop of deep dive 01.
- An upstream that produces unknown outcomes needs a key or a lookup; the report names it.

---

## 4. Before and after

| Sub-step | First design | After this review |
|---|---|---|
| Origin of a write | Not distinguished | `text`, `invoke`, `proposal`, `service` — recorded and visible to policy |
| Requester confirmation | None | A stage of the authorization record, bound to the payload hash, by structured decision or a fixed-word reply |
| Who approves | One list per capability | Routes by argument, with the number of approvals; escalation |
| What the approver sees | Summary, payload, consequences | Plus evidence from earlier steps, origin, route, undo, acknowledgements |
| Deciding | Hash, separation of duties, expiry | Plus a recent sign-in for high-impact decisions; a reason on rejection |
| Notification | None | A notifier port; signed webhook; reminder; inbox |
| Idempotency | Key forwarded where supported | Plus a rule: tier R3 needs a key the upstream honours or a lookup |
| Timed-out write | `failed` | `unknown`; replay, reconcile, or stop without compensating and alert |
| Compensation | Under the same policy as any action | Authorised by the action it undoes; never waits for a person |
| Agent to action | Not possible | Proposed actions: checked, stored, pressed as a new request, taint carried |
| Measurement | A count of decisions | Confirmation and approval behaviour, unknown outcomes, a report, a drill |

```mermaid
flowchart TD
    O[Request to change something] --> P[Read-only steps run: look up, validate]
    P --> F[First side-effecting step: arguments resolved, payload hashed]
    F --> C{Confirmation required?}
    C -- yes --> CQ[Requester sees summary, consequences, payload]
    CQ -- cancel or 15 minutes --> X1[Stopped. Nothing changed]
    CQ -- confirm with hash --> A
    C -- no --> A{Approval required?}
    A -- yes --> R[Route chosen from the arguments; approvers notified]
    R --> D{Decision: recent sign-in, hash, acknowledgements}
    D -- reject with reason, or expiry --> X2[Stopped. Nothing changed]
    D -- approved --> G
    A -- no --> G[Gateway: policy, record verified against payload, idempotency key]
    G --> E[Tool call]
    E -- success --> S[Recorded once; later steps run]
    E -- explicit failure --> FL[Failed; earlier steps compensated]
    E -- timeout or lost connection --> U{Outcome unknown}
    U -- upstream honours the key --> G
    U -- lookup declared --> L[Reconcile: found or not found]
    L -- found --> S
    L -- not found three times --> FL
    U -- neither --> H[Stop without compensating; alert; a person records the outcome]
```

---

## 5. Who must be involved

| Role | Decides or supplies | Cannot be delegated because |
|---|---|---|
| **Control owner** (risk, compliance or internal audit) | The route table; which actions need two approvals; the evidence an approver must see; the acknowledgements; the sign-in age; the quarterly review of the report and the drill | The control is theirs to design and to attest to |
| **Process owner** | The steps of each workflow; what each action's summary and consequences must say; what "undone" means | Only they know what the action does to the business |
| **Owner of the system of record** | An idempotency key that is honoured, or a lookup; a version or checksum to write against; an undo operation | These are properties of their system; the platform cannot add them from outside |
| **Approvers** | Decisions — with the time to make them | A control assigned to people who cannot spare the time is habitual approval by design |
| **Pack developer** | Manifests, templates, tools, tests | — |
| **Platform engineer** | The notification endpoint, alerts, the runbook for unknown outcomes | — |

---

## 6. Putting a governed action into service

1. **Name the action and its tier** with the process owner. If it cannot be undone, say so in the manifest.
2. **With the owner of the system of record**: agree the idempotency key or the lookup, the version to write
   against, and the undo. If none of the first two exists, the action is at most tier R2 — or the system
   changes first.
3. **Write the workflow**: the read steps that establish the facts, then the write, then its compensation.
4. **With the control owner**: the route table, the evidence, the acknowledgements, the expiry and escalation.
5. **Write the summary and consequence templates** so that someone who has never seen the system understands
   what will change. The control owner reads them.
6. **Test the unhappy paths**: drop the connection during the write; replace the record between approval and
   execution; reject; let it expire; fail the step after the write.
7. **Configure notification** and check an approver receives one.
8. **Run the drill** with the real approvers.
9. **Go live**, with the report reviewed after the first month and quarterly after that.

Suggested go-live criteria:

| Check | Criterion |
|---|---|
| Rule SF20 | Every tier R3 capability has a key-honouring upstream or a `reconcile` |
| `aep approvals check` | Every route and escalation principal can decide in the target tenant |
| Unknown-outcome test | A dropped connection ends in "succeeded once" or in the alert — never in a second execution |
| Stale-state test | A record changed after approval is refused by the gateway or by the system of record |
| Notification | Delivered for request, reminder, decision and expiry in the target environment |
| Drill | Both seeded requests rejected |
| Security scenarios S43–S47 | pass |
| Time to decision | A target agreed with the process owner, and an escalation that fires before it is missed |

---

## 7. Worked example: collections

"Record a promise to pay" is on the collections backlog (usecases/02 §14). With this design:

| Step | What happens |
|---|---|
| The collector types "Record a promise of 500 for case 7001 on Friday" | Understood as the promise intent; the case is found by lookup; the amount and date are extracted |
| Read steps | The workflow reads the case: open, 62 days past due, no promise on file, version 14 |
| Confirmation | The collector sees: "Record a promise to pay of 500.00 due 2026-12-18 on case 7001", "The case leaves the dialling queue until that date", and replies "confirm". Had the case been 7010, this is where it is caught |
| Route | 500 is under 1,000: one approval by a team lead. The team leads' channel gets a message with a link |
| The approver's view | Summary, payload including `case_version: 14`, the case status and promise history as evidence, one acknowledgement: "The customer agreed to this amount on a recorded call" |
| Decision | The team lead signed in forty minutes ago; the client is asked to re-authenticate, then the approval is recorded with the hash |
| Execution | The gateway recomputes the hash, checks the record and sends the write with its request key. The system of record rejects the write if the case is no longer at version 14 |
| The connection drops mid-write | Outcome unknown. This system of record does not replay by key but can list a case's promises, so the capability declares a lookup (08 §4.3): five seconds later the platform finds the promise that was created, and the step succeeds — once. The collector is never told "failed, try again" |
| A later step fails | The promise is cancelled by its compensation, without a second approval |

And from the analyst: "Which accounts broke a promise this week?" returns a table and, because the agent may
propose `collections.followup.create`, up to three proposed follow-ups for cases in that table. Pressing one
starts a governed request for that case, confirmed by the collector like any other.

---

## 8. Failure modes

| Failure | Detection | Behaviour |
|---|---|---|
| The platform extracted the wrong value | The requester, at confirmation | Cancelled; nothing changed; the cancel is counted |
| The requester does not answer | Fifteen-minute limit | Cancelled; the reply says so |
| No approver answers | Reminder, escalation, expiry | The step fails cleanly; the requester is told; counted |
| The payload changes after approval | Hash recomputed at the gateway | `approval.mismatch`; nothing runs (scenario T14) |
| The record changes after approval | Version or checksum in the arguments | The system of record refuses; the step fails; earlier steps are compensated |
| An approver's session is old | Authentication age at decision | Challenge to re-authenticate |
| An approver approves everything instantly | Review-time measure; the drill | A ticket for the control owner |
| The write times out | Unknown outcome | Replay, reconcile, or stop and alert (§3.10) — never "failed, try again" |
| The worker dies after the write was sent | The engine loses the activity | The execution is marked unknown before anything else happens, then handled as above — it is never left looking as if it were still running |
| A route names a role that cannot decide | `aep approvals check`; otherwise an expiry | Caught before go-live by the check |
| The compensation fails | As before | `compensation_incomplete`; alert; a person reconciles |
| An agent proposes a value it invented | Proposal grounding | The proposal is dropped; the answer stands |
| A poisoned document steers a proposal | Taint carried to the request | Approval by another person is required, with the sources shown |
| The notification endpoint is down | Delivery failures | Retried; the inbox still lists the request; an alert after repeated failure |

---

## 9. Left open

- **Undo in place of a prompt** for low-risk reversible writes: execute, then offer a timed undo. Better than a
  confirmation where the undo is real; needs a user-initiated compensation.
- **Approver by relationship** — the requester's manager, the record's owner. Needs a directory attribute or a
  lookup at request time.
- **Delegation and out-of-office.** Handled today by roles with several holders.
- **Limits over time** — no more than so many writes per person per hour, or so much value per day.
  *Answered in part, 2026-12-23:* a side-effecting tool may set an hourly limit per account
  ([deep dive 06 §3.14](./06-guardrails-and-untrusted-content.md)). Limits on value still need counters as
  facts for policy.
- **Resuming a stopped workflow** after a person resolves an unknown outcome. Today the resolution is
  recorded and the remaining steps are a manual decision.
- **A model that pre-screens approvals.** Not adopted; the measured miss rate of such a screen on the actions
  that matter is too high for it to replace a person, and it would add one more thing an approver trusts.
- **No system was exercised for this review.** How often real upstreams produce unknown outcomes, how long
  approvers take, and how often confirmations are cancelled are for the first deployment to show. The
  fifteen-minute limits, the reconcile schedule and the "instant approval" threshold are starting values.

---

## Sources

- LangChain, human-in-the-loop — https://docs.langchain.com/oss/python/langchain/human-in-the-loop
- OpenAI Agents SDK, human-in-the-loop — https://openai.github.io/openai-agents-js/guides/human-in-the-loop/
- AWS, Bedrock Agents user confirmation and return of control — https://docs.aws.amazon.com/bedrock/latest/userguide/agents-userconfirmation.html and https://docs.aws.amazon.com/bedrock/latest/userguide/agents-returncontrol.html
- Google, ADK tool confirmation — https://adk.dev/tools-custom/confirmation/
- Microsoft, Agent Framework tool approval — https://learn.microsoft.com/en-us/agent-framework/agents/tools/tool-approval
- Microsoft, Copilot Studio multistage and AI approvals — https://learn.microsoft.com/en-us/microsoft-copilot-studio/flows-advanced-approvals
- Microsoft, Power Automate approvals — https://learn.microsoft.com/en-us/power-automate/modern-approvals
- Microsoft, over-reliance on AI — https://learn.microsoft.com/en-us/ai/playbook/technology-guidance/overreliance-on-ai/overreliance-on-ai
- Salesforce, Agentforce workshop: flow actions and user confirmation — https://developer.salesforce.com/workshops/agentforce-workshop/employee-agents/3-flow-actions
- Salesforce, agentic patterns — https://architect.salesforce.com/docs/architect/fundamentals/guide/agentic-patterns
- ServiceNow, use an AI agent action (supervised and autonomous) — https://www.servicenow.com/docs/r/zurich/build-workflows/workflow-studio/use-an-ai-agent-action.html
- Model Context Protocol, elicitation — https://modelcontextprotocol.io/specification/2025-06-18/client/elicitation
- Camunda, dealing with problems and exceptions; user tasks — https://docs.camunda.io/docs/components/best-practices/development/dealing-with-problems-and-exceptions/ and https://docs.camunda.io/docs/components/modeler/bpmn/user-tasks/
- Temporal, activity definition (idempotency) and saga pattern — https://docs.temporal.io/activity-definition and https://temporal.io/blog/saga-pattern-made-easy
- Stripe, idempotent requests — https://docs.stripe.com/api/idempotent_requests
- Anthropic, Claude Code auto mode — https://www.anthropic.com/engineering/claude-code-auto-mode
- OWASP, LLM06:2025 Excessive Agency — https://genai.owasp.org/llmrisk/llm062025-excessive-agency/
- OWASP, Top 10 for Agentic Applications 2026 (ASI02, ASI09) — https://genai.owasp.org/top-10-for-agentic-applications-2026/
- EU AI Act, Article 14 — https://artificialintelligenceact.eu/article/14/
- NIST SP 800-53 Rev. 5, AC-5 and AC-3(2) — https://csf.tools/reference/nist-sp-800-53/r5/ac/ac-5/ and https://csf.tools/reference/nist-sp-800-53/r5/ac/ac-3/ac-3-2/
- Commission Delegated Regulation (EU) 2018/389, Article 5 — https://www.legislation.gov.uk/eur/2018/389/article/5
- RFC 9470, OAuth 2.0 Step Up Authentication Challenge Protocol — https://www.rfc-editor.org/rfc/rfc9470.html
