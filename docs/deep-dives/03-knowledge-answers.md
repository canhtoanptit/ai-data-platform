# Deep dive 03 — Answers from documents

How the platform answers a question whose answer is in a document — "when is a customer eligible for
hardship support", "and after a broken promise?", "who can approve a write-off?". This document compares the step with
how leading platforms handle it, lays out the alternatives for every sub-step, and records what changed in the
design as a result.

- **Reviewed:** 2026-12-13, against vendor documentation and published measurements (sources at the end).
- **Scope:** English only — documents, questions and answers. An earlier draft of this review also designed
  for Vietnamese; that is not a requirement and has been removed.
- **Decision record:** [ADR-020](../decisions/ADR-020-grounded-knowledge-answers.md), extending
  [ADR-007](../decisions/ADR-007-knowledge-provider.md).
- **Authoritative design after this review:** [02 §14, §15 and §3.1](../platform/02-contracts.md),
  [03 §10](../platform/03-data-model.md), [05 §10](../platform/05-runtime-design.md),
  [04 §7 and §9.8](../platform/04-security-governance.md), [06 §6.2 and §8](../platform/06-observability-evaluation.md),
  [08 §4.1, §8.3 and §12](../platform/08-domain-pack-sdk.md), [usecases/02 §7](../usecases/02-collections-pack.md).
- **Work packages affected:** WP-1.1, WP-1.2, WP-2.2, WP-6.1, WP-6.2, WP-7.1, WP-7.2, WP-7.4, WP-7.5, WP-9.4,
  WP-9.6, and the new WP-6.6 and WP-6.7.

---

## 1. Findings in brief

1. **The store was right; almost everything around it was not enough.** PostgreSQL with pgvector, hybrid
   search and permissions enforced inside the query (ADR-007) is what the managed products do too. But the
   design stopped at "retrieve six chunks and ask a model", and that is the part that decides whether an answer
   can be relied on.
2. **Two defects would have shipped.**
   - *The keyword half of the search was poor for English.* It used a language-neutral index with no stemming
     and no stop-words: `eligibility` did not find `eligible`, and a question starting "what is the" matched
     every chunk on those three words. The query was also normalised in Python while PostgreSQL tokenised the
     index its own way. No test would have noticed, because the vector half still returned something.
   - *"Nothing found" almost never happened.* A nearest-neighbour search always returns the nearest chunks,
     however unrelated. Whether to answer was left entirely to the answering model.
3. **Leaving that decision to the answering model is the configuration measured to fail.** A Google study
   found one model's share of incorrect answers rose from 10.2 % with no context to 66.1 % with context that
   did not contain the answer: loosely related text makes a model *more* willing to answer wrongly, not less.
   Every managed product therefore adds a check outside the answering model — a relevance threshold, a
   grounding score, or both.
4. **A citation in the first design proved nothing.** The model returned label numbers for the whole answer and
   the check was "was that label offered". The release gate "citation validity = 1.0" could not fail.
5. **Permissions are where enterprise assistants actually leak** — not through the model, but through a copy
   of permissions that is wrong or out of date, or through documents that were shared too widely in the source
   and that nobody found until an assistant made them findable. The first design could only index Markdown
   files inside a pack with permissions typed into a manifest. It had no contract for documents that live in
   another system.
6. **A domain expert is required, and so is whoever owns the permissions.** The expert decides which documents
   are authoritative, writes the answers the documents give badly, and writes the test questions with the
   passage that answers each. The data owner decides who may read what and how old a copy of that decision may
   get. Neither can be delegated to the pack developer, and on every platform reviewed neither is.
7. **Ten gaps, all closed in the design** (§4):

   | Gap | What it would have caused in the collections use case |
   |---|---|
   | Keyword index without stemming or stop-words, tokenised differently from its query | "Eligibility for hardship" misses the section headed "Who is eligible"; common words drown the one term that matters, such as a policy number |
   | No relevance gate | "What is the policy on company cars?" answered from the contact-frequency policy, with a citation |
   | Citations at answer level, unchecked | A fluent sentence about write-off limits with a `[1]` after it and nothing in document 1 that says so |
   | Follow-ups searched as typed | "And after a broken promise?" retrieves whatever mentions promises; the hardship context is lost |
   | Six 400-token fragments, reranking over those six | The step of a procedure that continues in the next chunk is never seen; the reranker has nothing to choose from |
   | Embedding API with no query/passage distinction | Silent loss of quality with any embedding model that needs it |
   | Thresholds would have been constants | Right for one embedding model at most; wrong in the mock stack, in staging, or after an upgrade |
   | No expiry, no approved answers, nobody to ask | Last year's hardship criteria served indefinitely; the question agents ask every day answered from three partial passages |
   | Markdown in a pack only; permissions in a manifest | The real policies — Word and PDF in a document system, with their own groups — cannot be used at all |
   | No measure of faithfulness, twelve test questions | No way to know the rate of unsupported answers before users find them |

---

## 2. What leading platforms do

| Platform | Finding and ranking | Deciding whether to answer, and citing | Permissions | The expert's role |
|---|---|---|---|---|
| **Azure AI Search** (behind Microsoft 365 Copilot and Foundry) | Hybrid keyword + vector, then a semantic ranker over the top 50. "Agentic retrieval": a model plans sub-queries from the conversation history, they run in parallel, each is reranked, results are merged | Answer synthesis with references; the ranker's score is the usual threshold | Permission metadata ingested with content; the user's token passed at query time; Microsoft notes a lag before permission changes are recognised | — |
| **Microsoft 365 Copilot** | Microsoft Graph and SharePoint search | Grounds in "data users already have permission to access" | Source permissions as they are — hence a published *oversharing* programme: find overshared sites, apply sensitivity labels, review access before rollout. Restricted SharePoint Search, an allow-list of at most 100 sites, was offered as a temporary measure and is being retired | Site owners review access |
| **Glean** | Index of every connected source; knowledge graph | Answers "only from content the querying user is authorized to access"; a document the user cannot open "can't be used as context, returned as a search result, or surfaced as a citation" | Mirrors ACLs, groups and roles from each source at crawl time and evaluates them at query time. An unknown group "matches nobody". Its SDK: "Never index sensitive content with an allow-all ACL 'for now'". Optional live retrieval from SharePoint under the user's own delegated token | Content owners mark documents *verified* or *deprecated* |
| **Amazon Bedrock Knowledge Bases / Q Business** | Hybrid or semantic search; query decomposition; reranker models; metadata filters; hierarchical chunks (child matched, parent returned) | Citations as spans of the answer mapped to retrieved references; *contextual grounding check* scores grounding and relevance and blocks below a threshold | Q Business crawls ACLs by default, maps source users and groups to identities in a user store, and refreshes them on each crawl | — |
| **Google Vertex AI** (Search, RAG Engine) | Hybrid search, LLM reranker | *Check grounding*: a support score per answer and per sentence, with citations above a threshold (default 0.6) | Per-source access control | — |
| **Databricks** (Vector Search, Agent Bricks Knowledge Assistant) | Hybrid search with reranking; an "instructed retriever" | Answers with citations to a document URI | Unity Catalog | Experts label answers in a review app; quality is tuned from the labels; judges for groundedness and chunk relevance are calibrated on expert feedback |
| **Snowflake Cortex Search** | Vector + keyword + semantic reranking in one service | — | Snowflake roles | — |
| **Anthropic** (model provider) | *Contextual retrieval*: a generated sentence of context prepended to each chunk before embedding and keyword indexing; reranking | *Citations*: the API returns the exact cited text and guarantees the pointers are valid — but cannot be combined with structured output | — | — |
| **Onyx, RAGFlow** (open source) | Hybrid index, agentic search (Onyx, now on OpenSearch); layout-aware parsing and chunking templates (RAGFlow) | Citations | Onyx: synchronising permissions from sources is a paid feature — in the Community Edition "connector documents are public to every user". RAGFlow: none documented per user | — |

### What the measurements say

| Source | Finding | Caveat |
|---|---|---|
| Google Research, "Sufficient context" (ICLR 2025) | A model's incorrect answers rose from 10.2 % with no context to 66.1 % with insufficient context. A separate rater judged sufficiency correctly at least 93 % of the time against 115 expert-labelled examples | One model family named; research setting |
| Anthropic, contextual retrieval | Share of questions whose answer was not in the top 20 chunks: 5.7 % with embeddings alone; 3.7 % with contextual embeddings; 2.9 % adding contextual keyword search; 1.9 % adding a reranker. Top 20 chunks worked better than 10 or 5. Below about 200 000 tokens of corpus, skip retrieval and put everything in the prompt | Vendor's own datasets and models |
| Microsoft, Azure AI Search | On a customer benchmark (NDCG@3): keyword 40.6, vector 43.8, hybrid 48.4, hybrid + semantic ranker 60.1, with 512-token chunks and 25 % overlap. A later post reports a further 22 points from query rewriting with a newer ranker | Vendor-run; different embedding models in the two posts |
| Snowflake, Cortex Search | NDCG@10: keyword 0.22, vector 0.49, hybrid 0.53, hybrid + reranker 0.59 | Vendor-run |
| Barnett et al., "Seven failure points" (2024) | Missing content · missed the top-ranked documents · not in context · not extracted · wrong format · incorrect specificity · incomplete. "Validation of a RAG system is only feasible during operation"; robustness "evolves rather than designed in at the start" | Three case studies |
| Chroma, "Context rot" (2025) | Across 18 models, reliability falls as the input grows, and distractor passages hurt more the longer the input | A research report by a vector-database vendor |

### What they have in common

1. **Hybrid search, then a reranker.** Every product combines keyword and vector search, and every published
   comparison shows the reranker adding as much again as hybrid added over vector alone.
2. **Many candidates in, few passages out.** Fifty (Azure) to 150 (Anthropic) candidates are ranked; five to
   twenty reach the model.
3. **The question is rewritten before it is searched** when there is a conversation, and split when it is
   compound.
4. **A check outside the answering model decides whether to answer** — a ranker threshold, a grounding score,
   or both. None relies on the model saying "I don't know".
5. **Citations point at text, not just at documents**: sentence- or span-level references that a reader, or a
   program, can check.
6. **Permissions are copied from the source with the content and enforced at query time**, and each vendor
   admits a lag between a change in the source and its effect. The careful ones fail closed on what they
   cannot map.
7. **Content preparation precedes rollout.** Microsoft's oversharing guidance, Glean's verification, Databricks'
   labelling sessions: all are work for people who own the content, done before and after launch.
8. **Evaluation is continuous and uses the organisation's own questions.**

Where this design differs on purpose: it verifies citations deterministically rather than by a second model
(§3.9), and it treats the relevance thresholds as measurements of a deployment rather than as settings (§3.7).

---

## 3. Step by step — alternatives, best practice, and what this design does

### 3.1 Which documents, and whose permissions

| Option | For | Against |
|---|---|---|
| Crawl everything the organisation has, mirror all permissions (Glean, Copilot) | Nothing to curate; broad coverage | Surfaces every permission mistake in the estate at once — the *oversharing* problem; a connector per system is a product in itself |
| A curated source per use case, files inside the pack | Simple; reviewed like code | Only works for content somebody is willing to maintain as Markdown |
| **A curated source per use case, delivered by the enterprise's own pipeline with each document's permissions** | Uses the systems and jobs the enterprise already runs; one contract for every source | The pipeline is the enterprise's work; revocations lag by its interval |
| Ask the source system at query time whether the user may read each result | No lag | A delegated credential per user per source and a live call per result; some sources cannot do it |

**Best practice.** Start narrow and deliberate. Copy permissions with the content. Never widen on a mapping
failure. Bound how stale permissions may be, and say the bound out loud to whoever owns the data.

**This design.** Two loaders behind one port: `local_files` for pack content and `push`, an ingestion API
(02 §14.6). A pushed document must carry its ACL; the source's defaults never apply to it. Entries are platform
principals or source names mapped by the manifest; anything unmapped is dropped, and a document left with no
readers is not indexed. A new principal form, `email:<address>`, matches only a verified e-mail claim —
document systems name people by address. A pushed source records the end of its last complete
synchronisation, and the retrieval query itself refuses a source older than `maxAgeHours`: stale permissions
make a source go dark rather than stay served. A permission-only call changes one document's readers without
re-embedding. Confidential content readable by a broad group is quarantined, and `aep knowledge check` shows
the data owner every principal and how much it can read before go-live.

Two limits are stated rather than hidden. A revocation takes effect at the pipeline's next delivery, not
instantly. And an ACL here is a list of readers: a source with explicit *deny* entries must be resolved by its
pipeline first.

### 3.2 Reading the file

| Option | Notes |
|---|---|
| Markdown and plain text only | No parsing risk; excludes most real policy documents |
| A general converter (MarkItDown) | Light; no layout analysis or OCR |
| **A layout-aware open-source parser (Docling, MIT)** | Keeps headings and tables; runs locally; heavier, and its models have their own licences |
| A hosted document-understanding service | Best on hard layouts; sends documents to another processor |
| A vision model reading page images | Handles scans and figures; cost per page; another model in the trust boundary |

**Best practice.** Convert everything to one structured text form before chunking; keep tables whole; keep
page numbers for citations; treat files as hostile input; look at what the parser produced before trusting it.

**This design.** A parser port with two adapters. `markdown` is built in. `docling` is an optional extra of
the worker image only: it runs in a child process with no network and limits on size, pages and time, turns
PDF, DOCX, PPTX and HTML into Markdown with tables kept as tables, and reports page breaks so a citation can
say "page 4". OCR is off — a scanned document is quarantined with a reason instead of being indexed as empty.
The parser comparisons available are mostly written by vendors of parsers; the honest instruction is to run
`aep knowledge check` on the real documents and read the parsing section.

### 3.3 Chunks, and what is indexed with them

| Option | Notes |
|---|---|
| Fixed windows (300–512 tokens with overlap) | The managed-service default; cuts sentences from their headings |
| **Structure-aware chunks with the heading path** | Follows the author's own divisions; needs structured input |
| Small chunk matched, larger parent returned (Bedrock "hierarchical") | Precise matching, enough context to answer |
| A generated sentence of context per chunk (Anthropic) | The largest published gain; one model call per chunk at ingestion |
| Semantic chunking (split where the topic shifts) | Extra model cost; gains are inconsistent |
| No chunking — whole small corpus in the prompt | Most accurate below ~200 000 tokens; cost on every question; permissions become prompt assembly |

**This design.** Chunks follow headings (400 tokens, never splitting a table or code block). What is
*indexed* for a chunk is more than the chunk: the document title, the heading path, an optional generated
context, and a tail of the previous chunk — in both the embedding and the keyword index, where the first
design had the heading path in the embedding only and the title nowhere. What is *stored and quoted* is the
passage alone, and passages of a document do not overlap, so neighbours can be joined back into continuous
text (§3.8) — the cheap form of "small chunk matched, larger context returned". Generated context is an
option per source, off by default: with titles and headings already indexed, part of its published gain is
already taken, and the retrieval suite will say whether the rest is worth a model call per chunk. The
generated text is used for indexing only and is never shown to the answering model, so a document cannot use
it to carry instructions.

### 3.4 The keyword half, and the embedding model

Vector search finds meaning; keyword search finds the exact term — a policy number, a product code, a
defined phrase. Hybrid search needs both to work, and the keyword half only works if the index and the query
agree on what a word is.

| Option | Notes |
|---|---|
| Rely on the vector half | Misses exact terms — the reason hybrid search exists |
| A language-neutral index (PostgreSQL `simple`: lower-case and split) | What the first design had. No stemming, no stop-words; only worth it for several languages in one index |
| **PostgreSQL's built-in `english` configuration on both sides** | Stemming and stop-words for free; index and query cannot disagree because the same configuration parses both |
| Tokenise in the application | Full control; a tokeniser to keep identical at ingestion and at query time, for no gain in English |
| BM25 (`pg_textsearch`, ParadeDB, OpenSearch) | Proper term weighting. `pg_textsearch` needs PostgreSQL 17+ and computes statistics across rows hidden by row-level security; ParadeDB is AGPL; OpenSearch is another system |

**This design.** English is the only language required, so the index and the query both use PostgreSQL's
`english` configuration, and the query is built in SQL from the raw search text (05 §10.3). The application
does no tokenising or folding of search text at all. Titles and headings weigh more than body text.
PostgreSQL's ranking function has no notion of how rare a term is; this is bounded by stemming and stop-word
removal, by the weighted head, and by the fact that the keyword branch contributes only a rank to the fusion.
Whether that is good enough is an empirical question the retrieval suite answers — and if it is not, BM25 is
the next step (ADR-020, "Revisit when").

For embeddings, the example default stays `bge-m3` (MIT, 1 024 dimensions; its own model card recommends
"hybrid retrieval + re-ranking"). It is a multilingual model and English is well within it; an English-only
model of the same dimension can be substituted, and the retrieval suite — not a public leaderboard — decides.
The gateway's `embed` now takes `input_type`, because several strong models — the Qwen3 embedding family among
them — encode a question differently from a passage, and a gateway that cannot say which it is sending gets
worse results with no error.

### 3.5 Understanding the question

| Option | Notes |
|---|---|
| Search the message as typed | Fails on every follow-up |
| **Rewrite to a standalone question when there is history** | One small-model call, only when needed |
| Decompose compound questions into several searches (Bedrock, Azure) | Better recall on "A and B" questions; more searches |
| Generate a hypothetical answer and search with that (HyDE) | Helps short queries; adds a generation step and its errors |
| Let the answering model search repeatedly | Flexible; gives a tool to the model that reads untrusted text |

**This design.** `queryPlanning` per capability: `off`, `followups` (default) or `always` (05 §10.4). The
planner is one structured call to the small model that returns a standalone question and at most three search
texts. With `always` it also runs on first messages and splits a compound question into one search text per
part. The rewritten question is shown to the user ("Searched for: …"), which is how a follow-up resolved to the wrong
subject gets noticed. If the planner fails, the message is searched as written. Repeated searching stays what
it was: several capability calls made by a plan or an agent, never a loop inside the answering model.

### 3.6 Finding candidates

Unchanged in kind: vector search and keyword search over the same rows, fused by reciprocal rank, with tenant,
source, ACL and status predicates inside both branches. Three changes. The statement returns **50 candidates**
rather than the final six. It returns each row's **cosine similarity**, the one number in the result with an
absolute meaning. And it carries two more predicates: an expired document and a pushed source whose
permissions are too old contribute no rows (05 §10.3). Several search texts are fused the same way.

### 3.7 Ranking, and the gate

| Option | Notes |
|---|---|
| Keep fused order | Free; the weakest ordering |
| **A cross-encoder reranker over all candidates** | The step every comparison credits most; needs a GPU or a hosted endpoint to be fast |
| A general model as reranker | Flexible; slow and costly per question |
| Late-interaction retrieval (multi-vector) | Strong; different index, more storage |

Ranking decides order. Something must also decide **whether anything is good enough to answer from**.

| Option | Notes |
|---|---|
| Let the answering model decide | The measured failure (§1, finding 3) |
| A fixed threshold in configuration | Right for one model at most |
| **A threshold measured on this deployment's models from the pack's own test questions** | Reproducible; needs a test set — which is needed anyway |
| A separate "is this context sufficient" model call (Google's autorater) | About 93 % accurate in the study; another call on every question |

**This design.** `rerank: true` on a capability scores all candidates with the `reranker-default` profile.
Then the gate: with a reranker, candidates below `min_relevance` are dropped; without one, nothing is
attempted when the best cosine similarity is below `min_similarity`. If nothing is left, the user gets the
nothing-found reply and **no generation call is made**. The thresholds are not in any manifest.
`aep knowledge calibrate` runs the pack's test questions, as each case's user, through planning, search and
reranking; takes the scores of the passages the expert said answer each question; discards the lowest 5 %,
takes 90 % of the lowest remaining; and stores the result for that tenant, capability and model-profile
versions (02 §14.7). The mock stack calibrates its stand-in models the same way. A changed embedding or
reranker profile has no stored row, so its answers run ungated until someone calibrates — visibly: a metric
counts them and `aep knowledge check --strict` fails.

The 5 % and 90 % are this design's starting values, not published constants; the suite's
`insufficient_context_accuracy` and `recall_at_k` after calibration are what justify or change them.

### 3.8 What the model is shown

Six fragments of 400 tokens is less than a page. Anthropic found twenty chunks better than ten or five; Chroma
found reliability falling as the input grows, faster when it contains distractors. Both are true: more
*relevant* text helps, more *marginal* text hurts.

**This design.** After the gate, up to 8 passages are selected, at most 3 from one document so a long
document cannot crowd out the others. Each is widened by its neighbouring chunks and adjacent ones are merged
into continuous text, under a total budget of 6 000 tokens. Every figure is a capability setting with a
bounded range (08 §4.1). Each passage is shown under a header with its title, section and the date it was
last updated in the source — a model cannot prefer the newer of two conflicting policies if it is not told
which is newer.

### 3.9 Writing the answer, and proving it

| Option | Guarantee | Cost |
|---|---|---|
| Ask for citation numbers (the first design) | The number was one that was offered | None — and no meaning |
| A provider's native citations (Anthropic) | The cited text exists in the document | One provider; cannot be combined with structured output |
| A grounding model scoring the answer (Bedrock, Vertex) | A probability that each sentence is supported | A model call per answer; a threshold to calibrate; a verdict the reader cannot inspect |
| **Statements with verbatim quotes, checked by string match** | Every sentence shown stands next to text that is really in a passage the user may read | Plainer prose; a model that paraphrases its quotes loses those statements |
| ″ plus a judge that the sentence follows from the quote | Also catches a real quote under the wrong claim | One small call; opt-in |

**This design.** The answering model has no tools and returns structure, not prose: a `sufficient` flag, a
list of statements each with one or more *(passage label, verbatim quote)* citations, and a note of what was
`missing` (02 §14.4). The platform normalises whitespace, case and typographic punctuation and looks for each
quote in the passage its label names. A citation that fails is dropped; a statement with none left is
removed; the answer is assembled from what survives, each statement followed by its numbered markers. Nothing
re-writes the answer afterwards — a polishing step would separate the sentences from the evidence that was
checked.

What this buys is exact: text can reach the user only beside a real quote from an authorised passage. What it
does not buy is entailment — a true quote can sit next to a claim it does not support. That is what the
optional judge is for (`verify: quotes_and_judge`, recommended where a wrong answer has consequences), and
what the offline `faithfulness` metric measures for every pack with the same prompt.

The quote check is deliberately strict — no fuzzy matching, no ellipses, at least 20 characters. A model whose
quotes often fail shows up as a low `quote_validity`, and the fix is the model or the prompt, not a looser
check. How often current models fail it is not something this review could measure; it is on the list of
things to confirm (README).

### 3.10 When not to answer

Four checks, in order, each catching what the previous cannot:

| Check | Catches | Involves the answering model |
|---|---|---|
| Relevance gate | A question the sources are not about | No |
| The model's `sufficient` flag and `missing` note | Passages on the subject that do not contain the answer | Yes |
| Quote verification | A claim with no text behind it | No |
| Judge (optional) | A real quote that does not support its sentence | No — a different call |

Three outcomes reach the user. **Answered.** **Partial**: some statements were removed, or the model named
something it could not find — the answer says so in a fixed sentence and carries a warning the channel shows.
**Nothing found**: one template, naming the source's `contact` when it has one.

That last reply is the same — same text, same fields, same steps taken — whether the document does not exist
or the user may not read it. This holds by construction: every step runs over the set of chunks the caller
may read, so a forbidden document and an absent one are the same input. Why an answer was declined is
recorded for operators and never returned.

### 3.11 Content that someone answers for

A retrieval system serves whatever it was given, including last year's policy. Glean lets owners mark
documents verified or deprecated; Databricks and Microsoft both put expert review in the loop.

**This design.** Three small mechanisms, all in the hands of the domain expert.

- **Expiry.** A document may carry `validUntil` — typically its next review date. After it, the document is
  not retrieved, and `aep knowledge check` lists what lapses in the next 30 days.
- **Approved answers.** A short document of `kind: approved_answer`: the questions it answers, in the
  wordings people really use, the answer, who verified it, when, until when. It is one chunk in the same index, matched on its
  questions as well as its text, cited like any passage and shown as approved. It is the knowledge counterpart
  of a verified query (deep dive 02): the fastest way for an expert to fix a question the documents answer
  badly, with no engineer involved. It must expire.
- **A contact.** Each source may name whom to ask; the nothing-found reply says so.

### 3.12 Access control, end to end

| Property | Mechanism |
|---|---|
| Nothing unauthorised is ever in application memory | Tenant, ACL, freshness and expiry are predicates of the search statement and of the neighbour statement |
| Absent and forbidden are indistinguishable | One reply, one path (§3.10) |
| A mapping failure narrows | Unmapped principals dropped; no readers → not indexed (§3.1) |
| Stale permissions are not trusted | The freshness predicate |
| A revocation can be immediate | The ACL-only call |
| The pipeline can do one thing | Its own permission, per-source policy, a guard on mass deletion |
| Sensitive content is not sent to a model that may not hold it | The highest classification among the passages is checked against the model profile, at answer time and — for generated context — at ingestion |
| A poisoned document cannot act | The answering model has no tools; its text survives only beside a real quote; links and images are filtered; the run is tainted |

Scenarios S32–S37 test these (04 §12). Not covered: permissions narrower than a document, and detection of
personal data inside documents at ingestion.

### 3.13 Presenting the answer

A citation that shows the first 300 characters of a chunk asks the reader to find the evidence themselves.
**This design** returns, per citation: the marker used in the text, title, section, page when known, the date
the source was last updated, whether it is an approved answer, and the **quote** the statement rests on. The
portal shows the quote as a quotation under the answer (WP-9.6). When the question was rewritten, the line
"Searched for: …" appears under the answer. A partial answer is visibly marked. Thumbs up and down already
exist (deep dive 01).

### 3.14 Speed and cost

| Stage | Calls | Typical time | When |
|---|---|---|---|
| Plan the search | 1 small model | 0.3–0.6 s | Follow-ups only, by default |
| Embed and search | 1 embedding, 1–3 SQL | < 0.3 s | Always |
| Rerank | 1 reranker | < 0.8 s with a GPU or hosted endpoint; seconds on CPU | Where enabled |
| Generate | 1 model, ≤ 6 000 tokens in | 2–5 s | Only past the gate |
| Judge | 1 small model | ~1 s | Where enabled |

An off-topic question now costs an embedding and a query instead of a full generation. The retrieval-path
objective moves from "p95 < 6 s" to 8 s with a budget per stage (06 §8). The times are estimates for sizing;
the stage histogram is what will say.

### 3.15 Measuring

The first design measured whether the right document was in the top six and whether cited labels were valid.

**This design** (06 §6.2) measures retrieval before and after ranking (`candidate_recall`, `recall_at_k`), so
"never found" and "found but ranked out" are different numbers; `acl_leakage`, which must be zero, now over
candidates, passages and citations; `quote_validity`, the share of the model's citations that survived;
`fact_recall`; `insufficient_context_accuracy` on questions that must be declined; `unsupported_answer_rate`
— the harmful failure, gated at 5 % — and, on a live model, `faithfulness`. Every failed case is attributed
to a stage (not retrieved, ranked out, not used, declined, unsupported), which maps onto the failure points of
Barnett et al. and tells the team whether to fix a document, a threshold or a prompt.

Two things make this affordable. Test cases carry the expert's own answer with the quote that supports each
statement, and in mock mode the runner scripts the model from it — so the whole pipeline, including
permissions per user and quote verification, is tested in CI with no model and no fixture files. And coverage
rule K8 puts a floor under the test set: 20 retrieval and 12 answer cases per capability, at least 3
that must be declined, and more than one user.

### 3.16 Improving from real traffic

The review loop of deep dive 01 already collects requests that were routed and not answered. A retrieval
answer that ended `insufficient` or `partial` now lands there, counted by how often it was asked. For a
document owner that list is the backlog: write an approved answer, fix or add a document, or confirm the
question is out of scope. `aep understanding export` writes the questions per capability; a person turns the
frequent ones into test cases. Nothing a reviewer does changes answers directly — content changes go through a
pack release or the source's pipeline, and thresholds through calibration.

---

## 4. What changed in the design

| Area | Before | After |
|---|---|---|
| Keyword index | `to_tsvector('simple', content)` — no stemming, no stop-words; query normalised in Python | PostgreSQL's `english` configuration for index and query; the query built in SQL from the raw text; titles and headings weighted |
| Indexed text | Heading path in the embedding only | Title, heading path, optional context and overlap in both halves; stored passages partition the document |
| Embeddings | `embed(texts)` | `embed(texts, input_type)` with per-profile prefixes |
| Search result | Top 6, a rank score | 50 candidates with cosine similarity; expiry and permission-freshness predicates |
| Question | The message | A standalone question and up to three search texts when there is history, or always |
| Ranking | Optional reranking of the final six | Optional reranking of all candidates; at most 3 passages per document |
| Whether to answer | The model's `insufficient_context` | A calibrated gate before generation, the model's flag, quote verification, an optional judge |
| Thresholds | — | Measured per tenant, capability and model-profile version; `knowledge.calibrations` |
| Context | Six chunks | Up to 8 passages widened by neighbours, 6 000 tokens |
| Answer | Text and label numbers | Statements with verified quotes; outcomes answered, partial, insufficient |
| Citation | Title and the first 300 characters | Marker, section, page, updated date, kind, the supporting quote |
| Content lifecycle | — | `validUntil`; approved answers; a contact |
| Sources | Markdown in the pack | Also documents pushed by the enterprise's pipeline with their permissions; PDF and Office through an optional parser |
| Permissions | Declared in the manifest | Also mapped from the source; `email:` principals; a maximum age; ACL-only updates; quarantine of broad confidential content |
| Tools for owners | — | `aep knowledge check`, `aep knowledge calibrate` |
| Evaluation | Recall, label validity, 12 cases | Stage-separated recall, quote validity, unsupported-answer rate, faithfulness, attribution, coverage rules K8–K9 |
| Security tests | S16, S17 | Plus S32–S37 |

```mermaid
flowchart TD
    Q[Message] --> POL{knowledge.read<br/>per source}
    POL --> PLAN[Plan the search<br/>standalone question, ≤ 3 texts]
    PLAN --> SRCH[Hybrid search, as the caller<br/>tenant · ACL · freshness · expiry in SQL<br/>50 candidates]
    SRCH --> RR[Rerank — optional]
    RR --> GATE{Relevance gate<br/>calibrated thresholds}
    GATE -- nothing passes --> NF[Nothing-found reply<br/>no generation call]
    GATE -- passes --> SEL[Select ≤ 8 passages, ≤ 3 per document<br/>widen with neighbours]
    SEL --> GEN[Answering model, no tools<br/>statements + verbatim quotes]
    GEN --> VER{Verify every quote<br/>string match}
    VER -- none survive --> NF
    VER -- some removed --> PART[Partial answer, marked]
    VER -- all kept --> JUDGE[Judge — optional]
    JUDGE --> ANS[Answer with quoted citations]
    PART --> GUARD[Output guards]
    ANS --> GUARD
    NF --> OUT[Reply]
    GUARD --> OUT
```

---

## 5. Who must be involved

| Role | Decides or delivers | Cannot be delegated because |
|---|---|---|
| **Domain owner** (accountable for the use case) | Which questions the assistant should answer from documents, and which it must not attempt; accepts the go-live figures | Scope is a business decision |
| **Domain expert / content owner** (for collections: the policy owner) | Which documents are authoritative; each one's review date; approved answers for the frequent and the badly-answered questions; the test questions with the passage and facts that answer each; triage of the not-answered list after launch | Only they know what the right answer is and where it is written |
| **Data owner / information security** | Who may read what: ACL rules or the mapping from the source's groups to roles; which groups count as "broad"; the maximum age of permissions; sign-off on the readers report | They carry the consequence of a leak |
| **Source-system owner / data engineer** | The pipeline that delivers documents with their ACLs, and its schedule; the service identity it runs as | They know the source's permission model |
| **Pack developer** | Manifests, retrieval settings, suites; runs `check` and `calibrate` | — |
| **Platform team** | Embedding, reranker and answering profiles; recalibration after any change; alerts on dark sources and ungated answers | — |

A pack developer working alone can produce manifests that validate and a demo that works. They cannot produce
the three things that decide whether the use case can be deployed: the right documents, the right readers and
the right test questions.

---

## 6. Bringing a knowledge use case on board

1. **Collect real questions** — fifty or more, from tickets, chat logs, the people who are asked today. Keep
   the wording.
2. **Sort them** with the domain owner: answerable from documents, answerable from data (deep dive 02), needs a
   person, out of scope.
3. **Choose the sources** with the content owner: only documents someone answers for. Record each one's
   owner and review date. Leave out drafts, duplicates and superseded versions — they are the commonest cause
   of confident wrong answers.
4. **Decide the readers** with the data owner. For files in the pack, ACL rules. For a pushed source, the
   group mapping, the broad groups, and the maximum age of permissions — and tell them what that number means.
5. **Deliver the documents.** Pack files, or the pipeline against the ingestion API. Run `aep knowledge
   check`; read the parsing section with the content owner (tables, headings) and the readers section with
   the data owner.
6. **Write the test set** with the expert: for each answerable question, the document that answers it, the
   facts a correct answer contains, and the sentence that supports each — plus questions that must be declined
   and questions as a user who must not see the answer. At least the K8 floor; thirty to fifty for a use case
   that matters.
7. **Calibrate** (`aep knowledge calibrate --apply`) and read the report: an answerable question that is not
   retrieved at all is a document or wording problem, not a threshold problem.
8. **Run the suites**, mock then live. Fix in the order the attribution suggests: content first, then
   retrieval settings, then the prompt.
9. **Write approved answers** for what the documents still answer badly.
10. **Pilot** with real users and the review loop on; triage the not-answered list weekly at first.

Go-live criteria (starting points; the domain owner may tighten them):

| Criterion | Target |
|---|---|
| `acl_leakage` | 0 |
| `candidate_recall` / `recall_at_k` | ≥ 0.95 / ≥ 0.85 |
| `unsupported_answer_rate` | ≤ 0.05 on a live profile |
| `faithfulness` · `quote_validity` | ≥ 0.95 each, live |
| `insufficient_context_accuracy` | ≥ 0.90 |
| `fact_recall` | ≥ 0.80, live |
| `aep knowledge check --strict` | passes: nothing quarantined unexplained, nothing expired, calibrated for the profiles in use |
| Sign-offs | Content owner on sources and approved answers; data owner on the readers report and the permission age |

---

## 7. Worked example — collections

An agent in the late-stage team asks: *"When is a customer eligible for hardship support?"*

1. Routed to `collections.policy.search`. It is the first message of the conversation, so no planning call is
   made and the question is searched as typed.
2. It is searched as the agent. The vector half finds the eligibility section by meaning; the keyword half
   finds it too, because `eligible` and the heading "Eligibility" stem to the same term. Fifty candidates.
3. The reranker scores them; the hardship policy's eligibility section and an approved answer ("When does a
   case become eligible for hardship?") are far above the stored threshold; the contact-frequency policy is
   below it and is dropped.
4. Three passages go to the model, each with its neighbours. It returns two statements, each with a quote —
   one from the approved answer, one from the policy.
5. Both quotes are found in their passages. The judge confirms each statement follows from its quote.
6. The agent sees the answer with `[1]` and `[2]`; under it, the two quoted sentences, the first marked
   "Approved answer · verified 2026-11-20", the second "Hardship policy — Eligibility · updated 2026-11-02".

Then: *"What about after a broken promise?"* The planner sees the previous exchange and searches "Is a
customer eligible for hardship support after a broken promise to pay?"; the reply shows that line as what
was searched.

Then, as the same agent: *"Who can approve a write-off above 50 million?"* The authority matrix is readable
by managers only. Nothing the agent may read is relevant; the gate stops the request before any model is
called; the reply is the nothing-found template naming the Collections Policy team — exactly what the agent
would see if no such document existed. A manager asking the same question gets the answer with a quote from
the matrix.

---

## 8. How this step fails in practice

| Symptom | Usual cause | What catches it |
|---|---|---|
| A confident answer from last year's policy | Superseded documents indexed beside current ones | Source curation (§6, step 3); `validUntil`; the updated date in citations |
| The right document exists and is never found | Wording gap between how users ask and how the document is written; a title that says nothing | `candidate_recall`; approved answers; contextual indexing |
| Found, but the answer misses the key step | The step is in the next chunk | Neighbour widening; `not_used` attribution |
| An answer to a question the sources are not about | No gate | The calibrated gate; `insufficient_context_accuracy` |
| A plausible sentence nobody wrote | The model filled a gap | Quote verification; `unsupported_answer_rate` |
| A real quote, a wrong conclusion | The model over-generalised | The judge; `faithfulness` |
| A user sees content they should not | A broad group in the source; a stale copy of permissions; a mapping that widened | The readers report; quarantine of broad confidential content; the freshness predicate; mapping that only narrows; `acl_leakage` |
| Good at launch, worse six months on | Documents changed, the test set did not; a model was swapped without recalibration | Nightly live suites; the ungated-answers alert; the review loop |
| A whole topic returns "nothing found" one morning | The pipeline stopped and the source went dark | Intended behaviour; the synchronisation-age alert and runbook (07 §7) |
| Tables answered wrongly | The parser flattened them | The parsing section of `aep knowledge check`; table kept as one chunk |

---

## 9. Left open, and what to review next

- **Revocation lag.** A pushed source is at most `maxAgeHours` stale and typically one pipeline interval. A
  source where that is unacceptable needs a query-time check or an event feed of permission changes.
- **Connectors.** The push contract is what a SharePoint, Confluence or file-share connector would be written
  against; none is built.
- **Scanned documents and images.** OCR and vision parsing fit behind the parser port; neither is enabled.
- **Questions about a past date.** `validUntil` removes what has lapsed; "what applied in March?" needs
  effective-date ranges as filters (first required by the manufacturing pack, usecases/03).
- **Deny entries and permissions below document level.**
- **A second language.** Not required. If it becomes one, the keyword index is the part to redesign; the
  rest of this step carries over as long as the embedding model covers the language (ADR-020).
- **Whole-corpus prompting** for very small sources, and **BM25** for the keyword half —
  each with a stated trigger in ADR-020.
- **Personal data inside documents** is not detected at ingestion beyond secret patterns.
- **Evaluating a pushed source** needs a tenant that holds the same content as production; the harness's
  dedicated tenant only has pack files. A staging tenant fed by the same pipeline is the expected answer and
  is not specified here.
- **Calibration and its accuracy figure share a test set.** The gate is tuned on the same questions that then
  score it. New questions from the review loop are the honest check; a held-out split is worth adding once a
  pack has more than about fifty cases.
- **Calibration is a command**, deliberately: a person reads the report. A console for it belongs with the
  unified operations interface raised earlier.
- **The design's own constants** — the 20-character minimum quote, the 5 % and 90 % of calibration, the 30 %
  sweep limit, 24 hours as the default permission age — are engineering starting points, not published values.

Remaining steps of the request flow, in the agreed order: planning and multi-step execution; approvals and
governed writes; guardrails and untrusted content; identity, policy and tenant isolation.

---

## Sources

Read on 2026-12-13 unless noted. Vendor benchmarks are the vendors' own.

- Google Research — [Deeper insights into retrieval augmented generation: the role of sufficient context](https://research.google/blog/deeper-insights-into-retrieval-augmented-generation-the-role-of-sufficient-context/) (paper: [arXiv 2411.06037](https://arxiv.org/abs/2411.06037))
- Google Cloud — [Check grounding with RAG](https://cloud.google.com/generative-ai-app-builder/docs/check-grounding)
- Anthropic — [Contextual retrieval](https://www.anthropic.com/engineering/contextual-retrieval); [Citations](https://platform.claude.com/docs/en/build-with-claude/citations)
- Microsoft — [Agentic retrieval in Azure AI Search](https://learn.microsoft.com/azure/search/agentic-retrieval-overview); [Outperforming vector search with hybrid retrieval and ranking](https://techcommunity.microsoft.com/t5/azure-ai-foundry-blog/azure-ai-search-outperforming-vector-search-with-hybrid/ba-p/3929167); [Query rewriting and a new ranking model](https://techcommunity.microsoft.com/blog/azure-ai-services-blog/-/4302729) (search summary only); [Restricted SharePoint Search](https://learn.microsoft.com/en-us/sharepoint/restricted-sharepoint-search); [Copilot oversharing blueprint](https://learn.microsoft.com/en-us/copilot/microsoft-365/microsoft-365-copilot-blueprint-oversharing)
- Glean — [Security principles](https://docs.glean.com/security/security-principles); [About connectors](https://docs.glean.com/connectors/about); [SharePoint real-time access](https://docs.glean.com/connectors/native/sharepoint/real-time-access); [Indexing SDK: permissions](https://developers.glean.com/libraries/indexing-sdk/permissions); [How verification works](https://docs.glean.com/user-guide/knowledge/verification/how-verification-works) (search summary only; Glean's "Answers" pages could not be opened)
- AWS — [How content chunking works for knowledge bases](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html); [Contextual grounding check](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-contextual-grounding-check.html); [Query configurations](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-config.html); [RetrieveAndGenerate](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent-runtime_RetrieveAndGenerate.html); [Amazon Q Business connector concepts](https://docs.aws.amazon.com/amazonq/latest/qbusiness-ug/connector-concepts.html)
- Databricks — [Agent Bricks: Knowledge Assistant](https://docs.databricks.com/aws/generative-ai/agent-bricks/knowledge-assistant); [LLM judges in Agent Evaluation](https://learn.microsoft.com/en-in/azure/databricks/generative-ai/agent-evaluation/llm-judge-metrics) (search summaries)
- Snowflake — [Cortex Search: hybrid search for RAG](https://www.snowflake.com/blog/cortex-search-ai-hybrid-search) (search summary)
- Onyx — [repository](https://github.com/onyx-dot-app/onyx); [access controls](https://docs.onyx.app/security/architecture/access_controls.md); [OpenSearch migration](https://docs.onyx.app/admins/advanced_configs/opensearch_document_index_migration.md). RAGFlow — [repository](https://github.com/infiniflow/ragflow)
- Barnett et al. — [Seven failure points when engineering a retrieval augmented generation system](https://arxiv.org/abs/2401.05856)
- Ragas — [Available metrics](https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/)
- Chroma — [Context rot](https://research.trychroma.com/context-rot) (search summary)
- PostgreSQL — [pg_textsearch v1.0 announcement](https://www.postgresql.org/about/news/pg_textsearch-v10-3264/); [pg_textsearch repository](https://github.com/timescale/pg_textsearch)
- Models — [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3); [BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3); [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)
- Document parsing — comparisons of Docling, MarkItDown and Unstructured, all from vendors or individual authors (for example [dev.to](https://dev.to/dmaxdev/markitdown-vs-docling-vs-marker-pdf-to-markdown-for-llms-571o), [LlamaIndex](https://www.llamaindex.ai/agents/best-document-parsers-for-rag-in-2026)); treated as orientation, not evidence
