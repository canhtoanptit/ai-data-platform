# ADR-019 — Analytics questions are served by a platform semantic query service over a curated model

**Status:** Accepted · 2026-12-13 · Extends [ADR-012](./ADR-012-semantic-layer.md)

## Context

ADR-012 decided that agents query a semantic layer and never write SQL. The first design then left everything
else to each use case: the collections pack shipped its own two Python tools for Cube and an agent prompt.
A review against leading platforms ([deep dive 02](../deep-dives/02-analytical-questions.md)) found that this
would produce wrong answers in a real deployment, for reasons that have nothing to do with the choice of Cube:

- The agent saw member **names** but not member **values**. A user says "over 90 days"; the stored value is
  `90+ dpd`. The filter silently matches nothing and the user reads an empty table as "none".
- There was no notion of a **verified** question — the device every leading product uses to anchor its most
  asked questions and to tell a user which answers a person has checked.
- Dates, period comparisons and shares were left to the model: it had to know today's date, and any difference
  it computed had no evidence behind it.
- Nothing showed the user **what was actually run**.
- The quality bar was "80 % of results correct", with no separate limit on confidently wrong numbers.
- All of it lived in one pack, so the second analytics use case would have rebuilt it.

Every platform reviewed treats this as a product in its own right (Databricks Genie, Snowflake Cortex Analyst,
Looker conversational analytics, Power BI's "prep data for AI", ThoughtSpot Spotter), with the same parts:
a small curated model, vocabulary, values grounded in data, verified queries, benchmarks, a feedback loop.

## Decision

- Asking numbers of a governed model is a **platform service**: `aep.semantic` plus a fourth tool adapter,
  `semantic`, with three fixed operations — `describe`, `values`, `query`. Packs write no code for it.
- A pack declares a **`SemanticModel`**: an allow-list of members of one governed view, the words users use for
  them, how each dimension's values are found (`enumerate`, `search`, `none`), value aliases, and
  **verified queries** with the person who verified them.
- **Values are grounded in the caller's own data.** Enumerated values and value searches are ordinary queries
  through the semantic layer, run with the caller's token and cached per caller. A filter value that does not
  exist is an error with the closest matches, never an empty result.
- **The platform does the arithmetic.** Relative dates are resolved to absolute dates in the user's timezone;
  period comparisons and shares of a total are computed by the tool and returned as columns.
- **What ran is stated.** Every result carries a deterministic, localised sentence describing the query and its
  dates, surfaced as `output.interpretation`, and a `verified` mark when it matches a verified query.
- **Context before generation.** Agents may declare `context` calls that run before the first model turn; the
  analyst loads the model's description, the matched values and the nearest verified queries that way.
- **Curation has no instruction field.** A rule belongs in the semantic layer, then in a verified query, and
  only then in the agent prompt.
- **Evaluation separates "declined" from "wrong".** New gated metrics: `wrong_answer_rate` (≤ 5 %) and
  `decline_accuracy` (≥ 90 %), with `result_accuracy` raised to ≥ 90 % on a live profile; at least thirty
  benchmark questions per model.
- Semantic tools must authenticate **as the caller** (validation rule SF16).

## Alternatives

| Option | Why not |
|---|---|
| Keep the tools in each pack | Every use case would re-implement value checking, dates and comparison, each slightly differently; packs would need the trusted in-process tier just to ask a question of Cube |
| Add a new execution type beside `tool`, `retrieval`, `agent`, `workflow` | The calls would bypass the tool gateway or duplicate it. As an adapter, every call keeps policy, rate limits, egress control, caller tokens and audit for free. |
| Sample column values once and share them with all users (the common product design) | Fast, but collected with one identity and shown to all: a row-filtered user sees values outside their scope. Leading products exclude row-filtered tables from sampling for exactly this reason, which removes grounding where it is most needed. |
| Synchronise values into a platform search index | Right for very large value sets, but copies data and its access rules into the platform. Deferred; `search` runs live through the semantic layer. |
| Let the model compute differences and percentages | Cheapest; produces figures with no evidence, which the numeric-grounding guard then flags |
| Pass relative dates through to Cube's own parser | Ties results to one parser's reading of "last quarter" and hides the dates from the user |
| Model-written SQL against the semantic layer's SQL interface, or against the warehouse for questions the model cannot express | Published benchmarks agree that free SQL answers more questions and gives plausible wrong answers on some of them; a semantic layer answers fewer and fails explicitly. For governed business metrics the second failure is the acceptable one. Uncovered questions become modelling work. |
| Keep curation in Cube's `meta` | One place for everything, but it has no fields for values or verified queries, and it would release assistant behaviour with the data model instead of with the reviewed, signed, evaluated pack |
| A trained or fine-tuned text-to-query model | Needs labelled data per domain; published results show the curated context, not the model, accounts for most of the accuracy |

## Consequences

- A second analytics use case is a manifest, a verified-queries file and a benchmark — no Python.
- The collections pack loses its Python tools; its Cube tools become three declarative manifests, and the
  pack drops from the trusted in-process tier to the default isolated tier: no pack code runs in the platform.
- One extra tool call (no model) at the start of each analytics request, and one embedding call to rank
  verified queries; in exchange the common question needs two model calls instead of three.
- Up to three extra lightweight queries per request to check values on `search` dimensions.
- The domain expert and the analytics engineer have defined deliverables — the metric inventory, vocabulary,
  value policy, verified queries, benchmark — and a go-live gate (deep dive 02 §5–§6).
- A question the model cannot express is declined and appears in the review queue as `not_answered`, which
  makes the modelling backlog visible instead of hiding it behind approximate answers.

## Security implications

- The semantic layer always receives the caller's identity; no value, row or member can be read that the
  caller could not read directly. Per-caller caches mean a wider-scoped user's results are never reused
  (scenarios S30, S31).
- Dimension values declared `enumerate` enter model prompts. That is a per-dimension decision recorded in a
  reviewed manifest; text written by outsiders cannot be enumerated and taints the run when queried.
- Verified queries, synonyms and aliases are signed pack content. They can misdirect a question; they cannot
  widen what a caller may see.
- The query grammar grew (segments, comparison, share, relative dates) but remains a closed, typed object.
  No field accepts an expression.
- Small-group suppression is not provided; a model with measures that are sensitive at low counts must not be
  exposed until it is (04 §9.7).

## Revisit when

- A second semantic layer is adopted (add a `SemanticProvider`; consider importing models in the Apache Ossie
  interchange format once it is stable).
- A dimension is too large or too slow to search live (a synchronised value index).
- Review shows a class of legitimate questions the grammar cannot express and modelling cannot reasonably add.
- A console exists (governed live editing of synonyms and verified queries, as leading products offer). A console exists since [ADR-026](./ADR-026-one-console.md); live editing remains rejected there (deep dive 09 §3.16).
- A pack needs measures that are sensitive at small counts (minimum group size).
