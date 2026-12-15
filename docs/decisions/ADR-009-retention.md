# ADR-009 — Conversation and task state retention

**Status:** Accepted · 2026-12-06

## Context

The platform stores conversation text, task inputs and outputs, tool arguments, model usage, policy decisions,
approvals and audit events. These have opposite needs: content should live as briefly as usefulness allows;
accountability records must outlive disputes and audits. The specification forbids silently turning chat into
long-term memory.

## Decision

Two classes, treated differently.

| Class | Records | Default | Changeable by |
|---|---|---|---|
| **Content** | Conversations, messages, request text and results, task outputs, redacted tool arguments | 30–90 days (table in 03 §13) | Tenant, within platform limits (minimum 1 day, maximum 365) |
| **Accountability** | Audit events, approvals and decisions, policy decisions, model-call usage | 400 days for decisions and usage; 7 years for approvals and audit | Platform only |

Rules:

- Content is **redacted before it is stored**; raw content is never persisted.
- A user can delete a conversation at any time; deletion is immediate and audited.
- Accountability records contain identifiers, hashes, counts and reason codes — never message text — so they can
  be kept without keeping personal content.
- Task state for a durable workflow is kept at least until the workflow is terminal plus the content period.
- **No implicit long-term memory.** Preferences exist only by explicit user action. Agent long-term memory is
  not offered in this version.
- A daily worker job enforces all of this with the maintenance database role; each sweep is itself audited with counts.

## Alternatives

| Option | Why not |
|---|---|
| Keep everything indefinitely | Privacy exposure, storage cost, and a larger breach radius for no operational benefit |
| Store raw content encrypted alongside the redacted form | A second copy to protect and to delete; only justified by a specific investigative requirement |
| No conversation storage at all | Follow-up questions and durable workflows stop working |
| Per-capability retention | More precise, far more configuration; revisit if a domain needs it |

## Consequences

- Old conversations disappear; users who need a record export it.
- Debugging an incident older than the content period relies on accountability records and traces.
- Evaluation datasets cannot be mined from expired content — sampling for evaluation happens within the window
  and only where content capture is allowed.

## Security implications

Shorter content retention directly reduces what a compromise can expose. Keeping accountability records free of
content is what allows them to be long-lived and still satisfy an erasure request.

## Revisit when

- A regulator or a domain (for example customer disputes in collections) mandates a longer or shorter period.
- A governed long-term memory capability is proposed.
- Legal hold is required — that is an explicit per-tenant override, not a change of defaults.
