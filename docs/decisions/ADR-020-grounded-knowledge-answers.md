# ADR-020 — Knowledge answers: verified quotes, a calibrated relevance gate, and permissions that follow the source

**Status:** Accepted · 2026-12-13 · extends [ADR-007](./ADR-007-knowledge-provider.md)

**Scope.** The platform serves English only — documents, questions and answers. That is a stated requirement,
and the keyword index below is built for it.

## Context

ADR-007 chose the store: PostgreSQL with pgvector, hybrid retrieval, tenant and ACL predicates inside the
search statement. That part holds. A review of the step against leading platforms and published evidence
([deep dive 03](../deep-dives/03-knowledge-answers.md)) found that the parts around the store would produce
answers nobody can rely on, and a platform that cannot be pointed at a real document estate:

1. **The keyword half of retrieval was weak for English and inconsistent with itself.** The index used the
   `simple` configuration — no stemming, no stop-words — chosen for a second language that is not required.
   `eligibility` did not find `eligible`, and a question beginning "what is the" matched every chunk on those
   three words. The query was also folded in Python while PostgreSQL tokenised the index its own way, so the
   two sides could disagree without any error.
2. **"Nothing found" almost never fired.** Nearest-neighbour search always returns the nearest chunks, however
   unrelated. The only thing standing between an off-topic question and an answer was the answering model's
   own judgement — the weakest check available: published measurements show models answer wrongly far more
   often when handed insufficient context than when handed none.
3. **A citation proved nothing.** The model returned label numbers for the answer as a whole. The check was
   "was this label offered", so the gate `citation validity = 1.0` passed by construction and no test could
   tell a supported sentence from an invented one.
4. **Follow-up questions were searched literally.** "And for part-time staff?" went to the index as written.
5. **Reranking reordered the six chunks already chosen**, which changes nothing; and the six chunks were
   400-token fragments with no surrounding text.
6. **Only Markdown files inside a pack could be indexed**, with permissions typed into the manifest. There was
   no contract for documents that live in a source system, for permissions that change there, or for what
   happens when the copy of those permissions goes stale.
7. **Nothing said who keeps the content right**: no expiry, no owner to send people to, no approved answers,
   no measurement of faithfulness, no minimum for the test set.

## Decision

**Retrieval**

- Each chunk is indexed under its document title, heading path and — optionally — a generated one-sentence
  context, in both halves of the hybrid search. The stored `content` is the passage alone, and the chunks of a
  document partition its text, so neighbours can be joined back together.
- The keyword index and the keyword query both use PostgreSQL's built-in `english` configuration — stemming
  and stop-word removal — and the query is built in SQL from the raw search text. The application does no
  tokenising, folding or stemming of its own, so the two sides cannot drift apart.
- `ModelGateway.embed` takes `input_type` (`query` or `document`); a model profile may carry a prefix for
  each. Embedding models that need the distinction are otherwise silently worse.
- A search returns 50 candidates, not 6. An optional reranker scores all of them; the top 8 are kept, at most
  3 per document, each widened by its neighbouring chunks up to a token budget.
- **Query planning.** When the conversation has earlier turns, one small-model call rewrites the message into
  a standalone question and up to three search texts. `queryPlanning: always` extends that to first messages
  (compound questions are split into one search text per part). The rewritten question is shown
  to the user as the interpretation of what was searched.

**Deciding whether to answer** — four checks, each cheap to add and none trusted alone

1. **Relevance gate, before any generation.** With a reranker: chunks below `min_relevance` are dropped. Without
   one: the answer is not attempted when the best cosine similarity is below `min_similarity`. Nothing left →
   the nothing-found reply, with no model call.
2. **Thresholds are calibrated, per deployment, from the pack's own test cases** by `aep knowledge calibrate`
   and stored per tenant, capability and model-profile version (`knowledge.calibrations`). They are not
   numbers in a manifest, because they are properties of the embedding and reranker models in use; a changed
   profile has no row and so runs ungated, visibly, until it is calibrated.
3. **The model must show its evidence.** Its output is a list of statements, each with one or more citations
   of the form *(passage label, verbatim quote)*, plus a `sufficient` flag and a `missing` note.
4. **The platform verifies every quote** by normalised substring match against the passage the label names. A
   statement with no verified quote is removed. All removed, or `sufficient: false` → nothing-found. Some
   removed, or something `missing` → the answer is marked `partial` and says so.

A capability may add a fifth: `verify: quotes_and_judge`, one small-model call that checks each statement
follows from its quotes. The same prompt produces the offline `faithfulness` metric.

**Content that someone answers for**

- A document may carry `validUntil`; after that date it is not retrieved. Citations show when the source was
  last updated.
- **Approved answers**: a document of `kind: approved_answer` — questions, an answer, who verified it, when,
  until when. It is one chunk in the same index, matched on its questions, cited like any passage and labelled
  as approved. It is how a domain expert fixes a question the documents answer badly.
- A source names a `contact`; the nothing-found reply points there — the same reply whether the document is
  absent or forbidden.

**Sources and permissions**

- Loaders are a port with two first-release adapters: `local_files` (pack content, permissions declared in the
  manifest) and `push` (an ingestion API the enterprise's own pipeline calls).
- A pushed document **must carry its ACL**. Principals are platform principals — including the new
  `email:<address>`, matched against a verified e-mail claim — or source names mapped by the source manifest.
  An unmapped principal matches nobody; a document left with no readers is not indexed. Access is never
  widened by a mapping failure.
- **Permissions have a freshness limit.** A pushed source records when its last complete synchronisation
  finished; a source older than `aclSync.maxAgeHours` is not searched. A permission-only change is a cheap
  call that rewrites ACLs without re-embedding.
- **Oversharing is checked, not assumed away.** A confidential or restricted document readable by a broad
  principal is quarantined at ingestion, and `aep knowledge check` reports who can read what before go-live.
- Parsing is a port: Markdown and plain text built in; Docling (MIT) as an optional adapter for PDF and Office
  documents, run in the worker with size, page and time limits.

**Measuring**

- `retrieval` suites gain `candidate_recall`; `grounding` suites gain `quote_validity`,
  `unsupported_answer_rate` and `faithfulness`, and attribute every failed case to the stage that lost it
  (not retrieved, ranked out, not used, declined). Coverage warning K8 sets a floor for the test set; K9
  flags approved answers about to lapse.

## Alternatives

| Option | Why not |
|---|---|
| Keep answer-level citations and trust the model's `insufficient_context` | It is the configuration measured to fail: models rarely abstain when given loosely related text, and a label number cannot be checked against a claim |
| A model-judged groundedness score on every answer (the managed-service default) | A second model call on every answer, a threshold that also needs calibrating, and a verdict that cannot be explained to the reader. Kept as an opt-in on top of quote verification, and as the offline metric |
| A provider's native citation feature (for example Anthropic's Citations) | Guarantees valid pointers, but ties answering to one provider and cannot be combined with structured output. The platform's check gives the same guarantee for any model behind the gateway; an adapter may use the native feature later |
| Thresholds as numbers in the capability manifest | They belong to the embedding and reranker models, which differ between the mock stack, staging and production. A manifest number is right for at most one of them |
| No relevance gate; rely on the later checks | Pays for a generation call on every off-topic question and leaves the hardest case — real quotes about the wrong subject — to the model |
| BM25 through `pg_textsearch` or ParadeDB | Better ranking than `ts_rank_cd`, which has no inverse document frequency. `pg_textsearch` needs PostgreSQL 17 (this repository runs 16) and computes statistics across rows hidden by row-level security; ParadeDB is AGPL. Revisit on the next PostgreSQL upgrade |
| A language-neutral keyword index (the `simple` configuration, or tokens made by the application, indexed with and without diacritics) | What a second language would need. With English as the only requirement it gives up stemming and stop-words for nothing, and puts a tokeniser in the application that must be kept identical on both sides |
| Accent-insensitive English (`unaccent` in front of the stemmer) | Finds a name written with an accent from a query typed without one. A small custom configuration; add it when such names must be found by keyword — the vector half finds them meanwhile |
| Whole small corpus in the prompt, no retrieval | The most accurate option below roughly 200 000 tokens, but the cost is paid on every question and per-document permissions would have to be enforced in prompt assembly rather than in SQL |
| An iterative "search again" loop inside the answering model | Gives the model that reads untrusted documents a tool. Multi-step search stays what it was: several capability calls made by an agent or a plan |
| Pull connectors (SharePoint, Confluence, Drive) in the first release | Each is a product in itself — change feeds, throttling, nested groups. The push contract lets the enterprise's existing pipeline deliver documents with permissions today, and is the contract a connector will be written against |
| A query-time permission check against the source | The only way to have no revocation lag; it needs a per-user delegated credential for every source and a live call per result. Left as a later adapter for sources where a 24-hour lag is unacceptable |
| A ready-made open-source assistant (Onyx, RAGFlow) | Useful references. Permission synchronisation is a paid feature in one and absent in the other; neither shares this platform's policy, audit and tenant model |

## Consequences

- An answer costs up to three model calls instead of one (planning on follow-ups, generation, an optional
  judge), plus a reranker call when enabled. The retrieval objective moves from "p95 < 6 s" to a budget per
  stage (06 §8).
- The reranker needs a GPU or a hosted endpoint to be fast. Without it the similarity gate is coarser, and
  the documents say so.
- Every pack with a knowledge source must ship test questions with expected documents and declined cases;
  calibration and the coverage rules depend on them. This is the domain expert's work and cannot be generated.
- A deployment that changes its embedding or reranker profile must recalibrate. Until it does, answers are
  ungated on relevance, and a metric and `aep knowledge check` say so.
- A pushed source that stops synchronising goes dark after `maxAgeHours`. That is the intended failure:
  unavailable rather than answering from permissions nobody has confirmed.
- Statements with quotes make answers plainer — one or two sentences per point, each followed by its sources.
  That is the trade: less fluent prose for claims that can be checked.

## Security implications

- Quote verification is an integrity control: a model steered by a poisoned passage can still only emit text
  that sits next to a verbatim quote from a passage the caller was authorised to read.
- The query planner reads conversation history, which may include text derived from documents. Its output is
  at most three search strings, used only inside the caller's own authorised sources.
- The generated chunk context is used for indexing only and is never shown to the answering model, so a
  document cannot use it to plant instructions.
- The push API is a write path into what users are told is true. It needs its own permission
  (`platform.knowledge.ingest`), a service identity per pipeline, audit of every ACL change, and a guard
  against a pipeline fault deleting a source (a synchronisation that would remove more than 30 % is refused).
- `email:` principals are matched only when the identity provider marks the address verified.
- Document parsing handles untrusted files: worker only, no network, bounded size, pages and time.

## Revisit when

- The retrieval suite shows the keyword half is the limiting factor → BM25 after a PostgreSQL upgrade.
- A second language becomes a requirement → the keyword index is the part to redesign (a configuration per
  language, or a language-neutral index); embeddings, the gate, verification and permissions do not change,
  provided the embedding model covers the language.
- A source needs revocations to take effect in minutes → a query-time check or an event-driven ACL feed.
- Scanned documents or images carry the answers → OCR or a vision parser behind the parser port.
- Quote verification rejects many correct answers for a model → accept elided quotes, or use that provider's
  native citations.
