# ADR-018 — Intents are declared by description and examples; open entities are resolved from data

**Status:** Accepted · 2026-12-06

> **Amended 2026-12-13 by [ADR-021](./ADR-021-multi-step-requests.md).** The classifier model also returns
> the request reworded to stand alone and, when a message holds several requests, its parts. A deterministic
> hint sends a message that looks like several requests to the model even when a fast path had settled it;
> if the model finds one request, the fast path's result stands.

## Context

The first design classified a request with regular-expression patterns first and a small model second, and took
entity values from static files shipped in a pack. A review against leading platforms
([deep dive 01](../deep-dives/01-understanding-requests.md)) found that this would not survive a real use case:
patterns can be written only by developers and break on paraphrase and on a second language; real entities
(customers, suppliers, employees) live in systems of record; and the loop by which a use case improves from
real questions was described but not designed.

The same review confirmed the parts worth keeping. Every platform examined is a hybrid: a language model
chooses among declared jobs, and deterministic logic governs what happens next.

## Decision

- An intent is declared by a **description, example sentences, and an optional statement of what it is not
  for**. Regular-expression `patterns` remain as an optional fast path.
- Classification is a **cascade**: pattern or exact-example match (no model) → similarity to examples (one
  embedding call; selects candidates and few-shot examples) → a small model that chooses among at most fifteen
  candidates.
- The model's output stays **constrained**: an enumerated choice among candidate ids or `none`, and entity
  *text* copied from the message. It never supplies a normalised value.
- Accepting a classification on similarity alone is a **per-tenant option, off by default**.
- Entity types gain a **`lookup` extractor**: the mention is resolved by a read-only capability the pack
  declares, executed through the capability invoker as the caller. Several matches become a clarifying question.
- A tenant may configure a **fallback intent** (a read-only knowledge or agent intent) for requests nothing else
  matched. The default remains an honest refusal.
- **Feedback and review are part of the platform**: a rating endpoint, an opt-in review queue of requests that
  were not understood, and an export that turns reviewed items into dataset lines and suggested examples. Changes
  reach production only through a pack release and its evaluation gate.
- **Coverage rules** (K1–K4 at the time of this decision; later reviews added to them — 08 §12 has the
  current list) are validation warnings that the release reviewer must clear.

## Alternatives

| Option | Why not |
|---|---|
| Keep patterns as the primary mechanism | Developer-only authoring; brittle; the reason classic chatbots needed constant maintenance |
| Remove the intent layer and let a model choose directly among all capabilities | Loses the place where a use case's wording, entities and clarifying questions live; accuracy degrades as the catalogue grows; the deterministic routing table would have nothing to test |
| Train a small classifier per pack and send only uncertain cases to the model | Best latency at high volume, but needs a training pipeline and labelled data per pack; not justified at the volume of an internal assistant. Revisit on volume. |
| Accept on embedding similarity by default | Thresholds are specific to the embedding model; similarity is blind to negation and near-miss wording |
| Let the model return normalised entity values | Cheapest to build; produces invented identifiers |
| Resolve entities from a synchronised value index | Faster than a live search, but duplicates data and its access rules into the platform. A later option for large, non-sensitive lists. |
| Let curators edit examples live in a console | What leading platforms offer; here it would bypass review and the evaluation gate. Deferred until a console exists and the governance for it is designed. |

## Consequences

- A domain expert can write and review an intent. A use case needs one — see the onboarding procedure in the
  deep dive.
- One embedding call is added to requests that no fast path settles; requests settled by a pattern or an exact
  example still make no model call.
- A `lookup` entity adds a tool call during routing, bounded to three per request and two seconds each.
- A pack with open entities must ship a search capability for each.
- The platform stores user ratings and, for tenants that opt in, lets authorised reviewers read questions that
  were not understood.

## Security implications

- The model still cannot select anything outside the tenant's installed, enabled intents, and still cannot
  supply an argument value.
- Lookup runs with the caller's identity through the invoker and the tool gateway, so policy, tenant isolation,
  audit and rate limits apply. Clarification options can only contain records the caller may see. Lookup
  capabilities must be read-only and at most tier R1 (validation rule SF15).
- Examples and descriptions are pack content: reviewed, signed and versioned with the release. A malicious
  example can misroute a request only among capabilities the caller is already authorised for.
- The review queue exposes user questions to reviewers. It is off by default, needs
  `platform.understanding.review`, returns redacted text, stores no copy of the text, and every read is audited.

## Revisit when

- Request volume makes the classifier call a material cost or latency item (consider a trained classifier).
- A tenant runs more than about a hundred intents (re-measure candidate retrieval).
- A console exists (consider governed live curation). A console exists since [ADR-026](./ADR-026-one-console.md); live editing remains rejected there (deep dive 09 §3.16).
- An entity list is too large or too slow to search live (consider a synchronised value index).
