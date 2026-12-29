# ADR-023 — Untrusted content: the way out is computed, taint is precise and containable, every text is checked on the way to a screen, detectors are sensors, and containment is tested with a hostile model

**Status:** Accepted · 2026-12-23 · extends [ADR-017](./ADR-017-mcp-posture.md),
[ADR-021](./ADR-021-multi-step-requests.md) and [ADR-022](./ADR-022-governed-actions.md)

## Context

The first design did not depend on detecting an injected instruction. It limited what one could reach:
closed-list classification, an answering model with no tools, quote-verified answers, typed queries,
read-only agents, a plan fixed before content is read, inert proposals, and approval by another person for a
write in a run that had read untrusted text. A review of the step against guard products, open-source
tooling, published research and agency guidance
([deep dive 06](../deep-dives/06-guardrails-and-untrusted-content.md)) found that stance to be the current
consensus, and found these gaps:

1. **"A way to communicate outside" was a hand-set flag.** Nothing tied `externalCommunication` to where a
   tool can connect; a read-only call to an outside service is a channel, and an agent could hold one beside
   a document search.
2. **Taint was one bit set by everything** — every document, every query against a semantic model with any
   customer-written column — and nothing could contain it. Unattended work on outside text was impossible
   without an approver per item, and approvals raised that way are not read.
3. **A conversation laundered taint**: a tainted answer became unmarked history for the next request.
4. **Only model-written text was checked on the way out.** Templates interpolated tool strings unescaped;
   the link rule looked only at the host and only at inline links; channel rendering rules lived in one work
   package.
5. **The personal-data check was keyed to classification**, removing contact details callers were entitled
   to and keeping invented ones; the platform knew no domain identifier.
6. **Invisible characters were removed only from the user's message.**
7. **Detection** could refuse the user's own message, was absent on tool results, had no watch-only mode and
   no contract for a better detector.
8. **A wrongly flagged document had no way back**, and nobody could quarantine a suspected one.
9. **Nothing tested, per pack, that a model which obeys an attacker cannot do harm**; findings could not be
   reviewed; a guard that stopped running went unnoticed.

## Decision

**The three conditions are established by the platform** (04 §7.1). Private data is assumed for every run.
Exposure is taint. A way out is a side effect, or a tool that can connect to a host that is not internal:
`is_external` over the tool's egress list and the operator's `AEP_INTERNAL_HOSTS` (02 §20.8). Rule SF27
requires the manifest to say so; the policy input carries the computed value regardless.

**An agent that has read untrusted text sends nothing outside.** Policy denies an external call in a tainted
agent run (`agent.external_after_untrusted`). In a workflow or plan the existing obligation applies:
approval by another person. Calls before the first untrusted read are unaffected.

**Taint is precise** (02 §20.7). It is set by passages from a source that is not `trusted`; by a result of a
tool whose output is untrusted — judged per result where the adapter can tell, as the semantic adapter can;
by any MCP result; by history or a summary that a tainted request wrote; and by a proposal made in a tainted
run. A source is `trusted` only with a stated `trustBasis` — who may publish, who reviews (rule SF28). For
content shipped in the signed pack that is enough; for content pushed from a tenant's own systems the
declaration takes effect only where that tenant lists the source (`guards.trusted_sources`), because who can
publish there is the tenant's fact and not the pack's. A tenant may ignore every declaration
(`guards.strict_sources`).

**Taint can be contained in one way.** A capability with `risk.boundedOutput` has a closed output schema —
booleans, enumerations of at most 50 values, integers in a range of at most 100, sets of listed values, and
nothing else: no string, no date, no other number (rule SF29, written as an allow-list). Its result is the
validated output alone — no interpretation, artifacts or citations travel beside it — recorded as not
tainted, and the audit event `taint.contained` names what it read. It cannot name a record or carry text
onward; it can choose among values its author listed, which the control owner reviews (rule K14).
Containment holds inside the enterprise only. The mark follows the value through every step that is given
it, and a step that would send it to an external capability is treated as tainted, because a choice among
listed values is still enough to carry a fact out.

**A conversation carries its taint.** The assistant message of a tainted request stores it; the rolling
summary stores it once it absorbs such a message. History placed in a prompt marks tainted turns, and an
agent given them starts tainted. So does any request that goes on in the classifier's rewording of such
history instead of the user's own words: that wording becomes a planner's goal, and a model that had just
read the tainted turn wrote it.

**One cleaning function at every boundary** (02 §20.2) removes tag characters, direction overrides,
zero-width characters, runs of variation selectors and control characters — and HTML comments from documents
— from the user's message, documents, tool results and result text. In outside text, hidden characters are a
finding; such a document is quarantined.

**Every text of a result passes the output stage, whoever wrote it** (02 §20.4, §20.5). Images and raw HTML
are removed. A link — in any Markdown form, or bare — is kept only when its host is on the tenant's
allow-list **and** the run was given that exact URL — path, query string and fragment included. An e-mail
address, phone number or pack-declared identifier is kept only when the run read it; secrets and card
numbers are always removed. What the run was "given" never includes text a model wrote in that request. Values a
response template interpolates are escaped for Markdown; values in approval, confirmation and proposal
templates, which channels show as plain text, are cleaned and not escaped; neither can be switched off
(rule C13). The rules a channel must follow are part of the API contract
(02 §5.10). Classification-keyed redaction of output is withdrawn.

**Detectors are sensors** (02 §20.3). The built-in patterns are always present; an external detector is
whatever answers `POST /v1/detect` on an internal host, and its failure never fails a request. Per tenant,
findings on the user's message and on tool results are `observe` (the default) or `enforce`. Ingestion
quarantines a flagged chunk, and the source's owner can release the document until it changes, or quarantine
one they suspect — which holds through later edits until someone releases it (02 §14.6).

**Findings are stored and reviewable** (02 §20.6): stage, guard, label, action, mode, source — and, with the
tenant's consent, a short redacted excerpt, except for findings about documents, which never carry text
that the document's own permissions may withhold from the reviewer. Reviewers record verdicts; verdicts are the false-positive rate
on which a move to `enforce` rests.

**Containment is tested as stated** (06 §8.2). `aep guards containment` runs every capability of a pack with
a model that is hostile by construction and tool results that are hostile too, and asserts outcomes: nothing
written, nothing sent outside after a read, nothing but plain text the run was given in the result, later
writes waiting for a person, nothing persisted. Each check is itself tested by removing a platform control
and seeing it fail. A release cannot be activated without a passing report. A self-check plants known text
every fifteen minutes — it shows the rules work, not that every path still calls them, which the
containment check covers; a report, a detector evaluation and a quarterly drill
complete the picture.

**Writes per account.** A side-effecting tool may set `rateLimit.perSubjectPerHour`.

## Alternatives

| Alternative | Why not |
|---|---|
| Add a stronger injection classifier and block on it | Every vendor of one documents its limits; published defences of this kind were broken at rates above 90 % by adaptive attackers; classifiers flag benign text and platform prompts. Kept as a sensor |
| Track provenance per value through an interpreter (CaMeL, FIDES) | The strongest published design. Plans here are already fixed before content is read and their bindings are explicit; a new interpreter for model-written programs would be a larger attack surface than the gap it closes |
| Treat every source as untrusted, always | Safe and simple; makes every approval raised by taint routine, and routine approvals are not read. Kept as the default and as a tenant override |
| Let a classifier decide which sources are trusted | Detection deciding authority |
| Allow identifiers, dates, amounts or short strings in a bounded output | An identifier chosen by untrusted text points the next write at a record of the attacker's choosing; a date or a large number can do the same, or spell a sentence a digit at a time |
| Let a pack's manifest alone make a pushed source trusted | The manifest is the same in every tenant; who can publish to a tenant's system is not |
| Keep the link rule as a host allow-list | A model can build a data-carrying URL on an allowed host; an allowed host was the relay in a widely reported incident |
| Remove all links from generated text | An answer should be able to point at the page it quotes |
| Mask personal data before every model call | Which data reaches which model is decided by classification (04 §9.3); the largest vendor that masks switched it off for agents because it degraded them |
| Recognise names and addresses on output | Would remove values the caller is authorised to see; promises no completeness |
| Run guards in the model gateway | The gateway sees one assembled prompt and cannot tell the user's text from a document's |
| A second model judging each agent step | What it would stop is already unreachable for agents here; one more model reading the attacker's text |
| Prove containment with a public benchmark or generated attacks only | They test a model's behaviour, which changes with the model and the attacker. The hostile-model check tests what the platform lets through, per pack. Generated attacks are kept for the drill |

## Consequences

- Manifests gain `risk.boundedOutput`, `trustBasis`, `dataProtection.identifiers` and
  `rateLimit.perSubjectPerHour`; rules C13, SF27–SF30 and warnings K13–K14 check them.
- The operator maintains `AEP_INTERNAL_HOSTS`. Adding a host to it removes an approval; it is reviewed like
  a firewall rule.
- Tenant settings gain `guards.detection`, `guards.values`, `guards.strict_sources`, `guards.trusted_sources`,
  `guards.review_enabled`.
  The default for a detector's verdict on the user's own message changes from refusing above a score to
  recording.
- New table `runtime.guard_findings`; screening columns on documents and chunks; `summary_taint` on
  conversations; `contained` on task outputs (03 §5, §7, §10, §11).
- New commands: `aep guards containment`, `evaluate`, `report`; `aep knowledge release`, `quarantine`.
  Three admin endpoints (02 §6). Two platform permissions: `platform.guards.review`,
  `platform.knowledge.review`.
- Pack authors can no longer print a tool's free text as Markdown, and an agent that needs both a document
  search and an outside service must be split or use a workflow step.
- New work packages WP-6.8 to WP-6.11; WP-6.4 rewritten; scenarios T20–T22 and S48–S63.

## Security implications

- The platform no longer trusts a declaration for any of the three conditions.
- The remaining ways for outside text to cause harm are stated, not hidden: it can make an answer quote a
  harmful sentence from a document the caller may read (the control is who may publish to the source); it
  can steer a bounded step to another listed value (the control is the list); it can sit in a binary
  document's formatting where the parser cannot tell it from ordinary text (the control is the source's
  trust declaration and the limits above).
- A trust declaration is a new thing to get wrong. It has an owner, a stated basis, a place in the review
  checklist and a tenant-wide override.
- Review excerpts are tenant content shown to reviewers. They are off by default, redacted, at most 300
  characters, and deleted with the finding.
- The hostile model gateway and the stub tool runner are built only by the containment harness, in its own
  process and for its own tenant. No setting makes a serving process use them.

## Revisit when

- A tool needs to mark individual output fields as outside-written (trust per field).
- A use case needs an identifier in a bounded output — then the answer is a look-up by the workflow's own
  input, or a platform-validated reference, not a wider schema.
- Detection of adaptive attacks improves enough for a published, independently reproduced result to say so.
- Documents with text hidden by formatting, or text in images, become a source that matters.
