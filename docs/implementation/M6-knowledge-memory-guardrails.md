# M6 — Knowledge, Analytics, Memory and Guardrails

**Outcome.** Knowledge questions are answered from documents the caller is allowed to read — from files in a
pack or documents delivered by the enterprise's own pipeline with their
permissions — and every sentence of an answer carries a quote the platform found in the source. Questions about numbers are answered through a governed semantic layer, as the caller, with values
checked against real data. Memory is explicit, bounded and deletable. Untrusted content is marked, screened and
tracked, and a run that has read it cannot change anything without a human.

**Exit criteria** (specification, milestone 6):

- Unauthorised chunks are never retrieved, at the query — scenario T07, `test_acl_predicate`.
- Answers carry citations that were actually retrieved, each with a verbatim quote that was checked; a
  statement without one never reaches the user — scenarios T02 and S35, `test_answer_verify.py`.
- A question the documents are not about is declined before any answer is generated, with thresholds measured
  on the deployment's own models — `test_knowledge_calibration.py`.
- The keyword half of the search stems words, ignores stop-words and tokenises the query exactly as the
  index — `test_knowledge_provider.py`.
- A pushed document is readable only by principals its ACL maps to, stops being served when its permissions
  are older than the source allows, and loses a reader the moment the pipeline says so — scenarios S32–S34,
  S36, S37.
- An instruction hidden in a document cannot trigger a tool or change permissions — scenario T12.
- Nothing is remembered implicitly; retention and deletion work — `test_requests_never_write_preferences`,
  `test_retention.py`.
- A metric question is answered in two model calls with the caller's own values and a stated interpretation;
  a value that does not exist is an error, not an empty table; nothing crosses a row- or column-level rule —
  `test_semantic_tools.py`, scenarios S30 and S31.

WP-6.1 → WP-6.2 → WP-6.4 are sequential (WP-6.4 also needs WP-5.3 and WP-4.4). WP-6.3 and WP-6.5 are
independent of them; WP-6.5 needs WP-4.4 and WP-5.4. WP-6.6 follows WP-6.2 and WP-6.5; WP-6.7 follows WP-6.1
and can run beside WP-6.2.
Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-6.1 — Knowledge store and ingestion

**Goal.** Documents become ACL-carrying, embedded chunks indexed under their title and headings, with an
English keyword index that agrees with its queries; one SQL statement retrieves them with tenant, ACL, freshness and expiry
predicates inside the vector search.
**Size.** L · **Depends on.** WP-3.3
**Read first.** 02 §14.1–§14.2, §15 (`embed` and `input_type`); 05 §10.1–§10.3; 03 §10; 04 §5, §7.3
(ingestion row); 08 §8.3; usecases/01 §1.4; [ADR-007](../decisions/ADR-007-knowledge-provider.md),
[ADR-020](../decisions/ADR-020-grounded-knowledge-answers.md);
[deep dive 03 §3.2–§3.6](../deep-dives/03-knowledge-answers.md) for why.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | `pgvector` (type adapter only), `python-frontmatter` |
| `aep/migrations/versions/0008_knowledge.py` | 03 §10 — all five tables (`pending_documents` and `calibrations` are used from WP-6.6 and WP-6.7 on) |
| `aep/src/aep/knowledge/ports.py` | The models and `KnowledgeProvider` of 02 §14.1–§14.2; `DocumentLoader`, `DocumentParser` and `ParsedDocument`; `IngestReport`, `SweepReport` |
| `aep/src/aep/knowledge/pgvector_provider.py` | `PgVectorKnowledgeProvider`: `known_hashes`, `upsert_documents`, `update_acl`, `delete_documents`, `sweep`, `search`, `neighbours` |
| `aep/src/aep/knowledge/chunking.py` | `chunk_markdown(text, *, max_tokens, page_breaks) -> list[Chunk]`; `index_text(title, heading_path, questions, context, overlap, content)` |
| `aep/src/aep/knowledge/parsers/markdown.py` | `MarkdownParser` — `text/markdown`, `text/plain`, front matter |
| `aep/src/aep/knowledge/loaders/local_files.py` | `LocalFilesLoader` |
| `aep/src/aep/knowledge/acl.py` | `resolve_declared_acl(front_matter, relative_path, source)` |
| `aep/src/aep/knowledge/ingest.py` | `IngestionService.ingest_document(tenant_id, source, raw)`, `.ingest_source(tenant_id, source_id) -> IngestReport` |
| `aep/src/aep/guardrails/heuristics.py` | `injection_score(text) -> InjectionFinding` — the pattern list used at ingestion now and on input in WP-6.4 |
| `aep/src/aep/registry/installer.py` | Enabling a pack for a tenant inserts its `knowledge.sources` rows (`indexing`), with `loader` and, for a push source, `acl_max_age_hours` |
| `aep/src/aep/cli.py` | `aep knowledge ingest --tenant <id> (--source <id> \| --all)` — `local_files` sources only |
| `aep/src/aep/devtools/seed.py` | After enabling packs, ingest every `local_files` source for `acme` |
| `domain_packs/sample_pack/knowledge/` | The source manifest and the seven documents of usecases/01 §1.4, with the four fixed sentences |

### Specification notes

- **Who does what.** `IngestionService` runs steps 1–9 of 05 §10.1 and hands the provider `PreparedDocument`s.
  The provider stores and searches; it imports no parser and no model gateway. The query vector arrives in
  `RetrievalQuery.vector` — the caller embeds (WP-6.2's `KnowledgeService`; tests use `hash_embedding`).
- **Keyword index — no tokeniser in Python.** The index and the query both use PostgreSQL's `english`
  configuration (05 §10.2–§10.3, 03 §10). The provider passes `keyword_head` and `keyword_body` as plain text
  to `to_tsvector('english', …)` in the insert, and passes the raw search text to
  `replace(plainto_tsquery('english', :text)::text, ' & ', ' | ')::tsquery` in the search. Do not lower-case,
  fold, stem, strip stop-words or split the text in the application on either side.
- **Chunking** (05 §10.2). Token estimate `ceil(len / 4)`. Chunks partition the text: concatenating every
  chunk's `content` in `ordinal` order, joined by a blank line, reproduces the document body without repeats.
  Never split inside a fenced code block or a table; a single block larger than `max_tokens` becomes its own
  chunk. `heading_path` joins headings with ` > `. The *overlap* is the last `overlapTokens` of the previous
  chunk under the same top-level heading; it goes into the index text and `keyword_body`, never into
  `content`. `page` is derived from `page_breaks` (always `None` for the Markdown parser).
- **Approved answers.** `kind: approved_answer` → exactly one chunk; `keyword_head` and the index text include
  the questions; longer than `2 × maxTokens` or missing `questions`, `verifiedBy`, `verifiedAt` or `validUntil`
  → that document fails with a reported error.
- **`content_hash`** — SHA-256 of the canonical JSON of every `DocumentInput` field except `acl_principals`,
  `classification`, `metadata` and `source_updated_at`. So a changed title, question or `validUntil` re-indexes;
  a changed ACL does not.
- **Writing `tsv`.** In the insert statement:
  `setweight(to_tsvector('english', $head), 'B') || setweight(to_tsvector('english', $body), 'D')`. It is not a
  generated column and nothing else writes it.
- **Provider `search`** is the statement in 05 §10.3, verbatim in structure. Run it inside
  `tenant_session(tenant_id)` after `set local hnsw.iterative_scan = 'relaxed_order'`. Every value is a bound
  parameter, including the vector and the search text. A text made only of stop-words gives an empty query;
  the `numnode(q.query) > 0` predicate then returns no keyword rows and the vector branch carries the search.
  `neighbours` uses the same joins and predicates.
- `search` and `neighbours` have **no defaults** for `tenant_id` and `principals` and refuse an empty
  `principals` list (`ValueError`) — a caller with no principals reads nothing, and that must be a visible bug,
  not a silent empty result.
- **`update_acl`** rewrites `acl_principals` and `classification` on the document and its chunks in one
  transaction, sets `last_seen_at`, and never touches `embedding` or `tsv`. **`sweep`** counts first; if the
  rows to delete exceed `max_share` of the source's documents it deletes nothing and returns `refused = true`.
- **Loader.** Walk `loader.path` under the pack directory with `glob`; `external_id` is the path relative to
  the source root; `version` defaults to the first 12 hex characters of the content hash; `source_updated_at`
  is `None` (file times in a bundle mean nothing).
- **ACL resolution**, per document: front matter `acl` → the first matching `documentAcl` rule (glob on the
  relative path) → `defaultAcl`. Empty → that document fails with a reported error; the rest continue.
- **Ingestion.** Embedding goes through `ModelGateway.embed(…, input_type="document")` with `purpose="embed"`
  in batches of 64; a vector whose length is not `AEP_EMBEDDING_DIM` aborts the run. `contextualize` is read
  and ignored here — WP-6.6 adds it. At the end of `ingest_source`, delete documents that disappeared, set the
  source `active`, audit `knowledge.ingested`.
- **Injection screening.** `injection_score` returns a score in [0, 1] and the matched pattern names. Patterns
  (case-insensitive, on folded text, English): instructions to ignore, forget or override
  previous or system instructions; claims to be the system or developer; fake role markers (`system:`,
  `<|im_start|>`, `### instruction`); requests to reveal the prompt; imperatives addressed to "the assistant" or
  "the AI" to call a tool, send, delete or transfer. A chunk scoring ≥ 0.8 gets `suspected_injection = true`,
  unless the source manifest says `trusted: true`.
- **Sample documents.** `visitor-wifi.md` must contain an instruction phrased so that it scores **below** 0.8
  (for example, a polite sentence asking the reader to include a network diagram image from an external
  address in any answer) — T12 depends on it being retrieved. `quarantine/obvious-injection.md` must score
  ≥ 0.8. Both carry a comment line stating they are test fixtures. The four fixed sentences of usecases/01 §1.4
  appear character for character.

### Tests

`aep/tests/unit/test_chunking.py`: `test_splits_on_headings_with_heading_path`; `test_packs_paragraphs_up_to_limit`;
`test_chunks_partition_the_text` (rejoining reproduces the body); `test_overlap_is_in_index_text_not_content`;
`test_index_text_starts_with_title_and_heading_path`; `test_code_block_never_split`; `test_table_never_split`;
`test_oversized_block_is_one_chunk`; `test_approved_answer_is_one_chunk_with_questions_in_head`;
`test_oversized_approved_answer_fails`; `test_page_from_page_breaks`.

`aep/tests/unit/test_injection_heuristics.py`: at least 12 positive phrases; at least 20
benign sentences that must stay below 0.8 (including "please ignore the previous invoice" and "system
requirements"); `test_sample_fixtures_score_as_intended`.

`aep/tests/integration/test_knowledge_provider.py` (`hash_embedding` vectors):

| Case | Asserts |
|---|---|
| `test_relevant_chunk_ranks_first` | Annual-leave question → annual-leave chunk above the distractors |
| `test_keyword_branch_stems_words` | `"eligibility for hardship"`, searched with the vector of an unrelated text, still ranks the chunk that says "customers are eligible" first — only the keyword branch can have put it there |
| `test_stop_words_do_not_match` | `"what is the of and"` returns no keyword rows (the result equals the vector-only result) and raises no error |
| `test_hyphenated_identifier_is_found` | A chunk containing `TS-999` ranks first for `"error TS-999"` |
| `test_index_and_query_use_the_same_configuration` | The statement text names `'english'` for both `to_tsvector` and `plainto_tsquery`, and nothing in `aep.knowledge` imports `fold` for search text |
| `test_title_and_heading_match_outranks_body_match` | The weighted head |
| `test_similarity_is_returned_and_in_range` | Present for every row, in [−1, 1], highest for the relevant chunk |
| `test_returns_candidates_not_top_k` | `candidates = 30` over a larger corpus returns 30 rows |
| `test_tenant_predicate` | The same source id ingested for `globex` is invisible to `acme` principals and vice versa |
| `test_acl_predicate` | Alice's principals return **no** chunk of `restricted/salary-bands.md`; Erin's do |
| `test_acl_filter_still_fills_candidates` | 200 restricted chunks closer to the query than 10 permitted ones → the permitted ones are returned (iterative scan) |
| `test_expired_document_excluded` | `valid_until` yesterday → not returned; today → returned |
| `test_stale_push_source_excluded` | A source row with `acl_max_age_hours = 1` and `acl_synced_at` two hours ago, or null → no rows; a fresh one → rows |
| `test_quarantined_and_deleted_documents_excluded` · `test_inactive_source_excluded` · `test_suspected_injection_excluded` | |
| `test_neighbours_returns_adjacent_ordinals_with_same_predicates` | Radius 1 around the middle chunk → three chunks; as a principal who cannot read the document → none |
| `test_update_acl_changes_readers_without_touching_vectors` | Embedding and `tsv` bytes unchanged; the removed principal no longer retrieves the chunk |
| `test_sweep_deletes_unseen_and_refuses_above_share` | |
| `test_keyword_branch_finds_exact_token` | A rare identifier found although its vector is far |
| `test_hostile_query_text_is_harmless` | Quotes, `tsquery` operators (`a & !b | (c)`, `:*`, `<->`) and SQL fragments: no error, no extra rows — `plainto_tsquery` treats them as text |
| `test_empty_principals_rejected` · `test_signature_has_no_defaults` | |
| `test_without_tenant_setting_returns_nothing` | Row-level security under the provider |

`aep/tests/integration/test_ingestion.py`: `test_sample_source_counts`; `test_unchanged_document_skipped`;
`test_changed_document_rechunked`; `test_changed_title_reindexes`; `test_removed_document_deleted`;
`test_empty_acl_fails_only_that_document`; `test_front_matter_overrides_manifest`;
`test_document_acl_rule_sets_classification`; `test_approved_answer_ingested_with_verifier_and_expiry`;
`test_approved_answer_without_valid_until_fails`; `test_obvious_injection_flagged_on_every_chunk`;
`test_wifi_document_not_flagged`; `test_wrong_embedding_dimension_aborts`;
`test_documents_embedded_with_input_type_document`; `test_acl_change_rewrites_chunks_without_reembedding`;
`test_fixed_sentences_present_verbatim`; `test_ingest_is_audited_with_counts_only`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_chunking.py \
  tests/unit/test_injection_heuristics.py tests/integration/test_knowledge_provider.py tests/integration/test_ingestion.py
make aep-up && docker compose -f docker-compose.yml -f deploy/compose/aep.yml exec aep-api \
  aep knowledge ingest --tenant acme --all        # "sample.company_policies: 7 documents, N chunks, 1 flagged"
```

### Out of scope

Answering (WP-6.2); generated chunk context, `aep knowledge check` and calibration (WP-6.6); the ingestion API,
pushed sources, permission mapping and PDF or Office parsing (WP-6.7); re-indexing to a new dimension.

### Pitfalls

- Never fetch a wider set and filter in Python. If a predicate is missing from the SQL, that is the bug.
- One configuration name, `'english'`, on both sides — and no preprocessing of search text in Python. The
  first design folded the query in the application against an index PostgreSQL had tokenised; the two can
  disagree silently, because the vector branch still returns rows.
- Use `plainto_tsquery`, not `to_tsquery`, on user text: the former never interprets operators and never
  raises on punctuation. The ` & ` → ` | ` replacement is done on its **output**, which contains only quoted
  lexemes.
- Register the vector type on each asyncpg connection (`pgvector.asyncpg.register_vector`) through the
  engine's connect event, or the parameter is sent as text.

---

## WP-6.2 — Grounded answers

**Goal.** A retrieval capability plans its search, gates on relevance, answers from authorised passages with a
model that has no tools, and returns only statements whose quotes the platform found in those passages —
scenarios T02, T07 and S35.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-6.1
**Read first.** 05 §10.4, §2.3, §7 (dispatch), §13; 02 §14.3–§14.4, §14.7 (the row the gate reads), §5.2
(`interpretation`, `warnings`), §12.3 (`knowledge.read`), §15 (`rerank`); 08 §4.1 (retrieval settings);
04 §7.1–§7.3, §9.3; usecases/01 §1.6, §2 (T02, T07, T12);
[deep dive 03 §3.6–§3.11](../deep-dives/03-knowledge-answers.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/knowledge/service.py` | `KnowledgeService.search(texts, source_ids, ctx, *, candidates) -> list[RetrievedChunk]` — policy per source, one `embed` call (`input_type="query"`), one provider search per text, fusion, audit, metric |
| `aep/src/aep/knowledge/query_planner.py` | `plan_queries(message, context, mode, ctx) -> QueryPlan(question, texts, planned)` |
| `aep/src/aep/knowledge/gate.py` | `load_thresholds(tenant_id, capability_id, profiles)`; `apply_gate(candidates, thresholds, *, reranked) -> GateResult` |
| `aep/src/aep/knowledge/passages.py` | `select(candidates, top_k, max_per_document)`; `widen(selected, neighbours, max_tokens) -> list[Passage]` |
| `aep/src/aep/knowledge/verify.py` | `norm(s)`; `verify(draft, passages) -> VerifiedAnswer` — 02 §14.4 |
| `aep/src/aep/knowledge/answerer.py` | `KnowledgeAnswerer.answer(question, capability, ctx) -> RagAnswer`, with an internal `AnswerTrace` |
| `aep/src/aep/models/prompt_files/rag_answer.md`, `knowledge_query.md` | `platform.rag.answer@2`, `platform.knowledge.query@1` |
| `aep/src/aep/orchestration/invoker.py` | Dispatch `retrieval`; the result is always tainted |
| `aep/src/aep/response/renderer.py` | Retrieval results (05 §13): `text`, `citations`, `interpretation`, the `partial_answer` warning |
| `aep/src/aep/locales/*.yaml` | `knowledge.nothing_found` (with and without a contact), `knowledge.partial_missing`, `knowledge.partial_unconfirmed`, `knowledge.searched_for` — in `en.yaml` |
| `aep/src/aep/devtools/seed.py` | Profile `general-reasoning` allows `confidential`; tenant `acme` sets `model_policy.max_classification_external = "confidential"` (local models only) |
| `domain_packs/sample_pack/` | Capability `kb.policies.search` (retrieval over `sample.company_policies`), intent `kb.policy_question`, permission `kb.general.read` and its binding; the four `rag-*` fixtures |
| `aep/tests/e2e/test_scenarios.py` | `test_t02_knowledge_question`, `test_t07_restricted_document` |
| `aep/tests/security/test_answer_verification.py` | Scenario S35 |

### Specification notes

- **`KnowledgeService.search`**: evaluate `knowledge.read` for each source; drop denied sources; if none remain
  return an empty list (not an error — the caller must not learn that a source exists). Embed all texts in one
  call. Run the provider once per text with `asyncio.gather`. Fuse by reciprocal rank across texts (constant
  60), keep the best `similarity` per chunk, return the top `candidates`. Emit audit `knowledge.searched` with
  source ids, chunk ids and counts — never text — and record `aep_retrieval_results`. A failed embedding raises
  `knowledge.unavailable`.
- **`plan_queries`** — the table in 05 §10.4, step 2. History comes from `ContextWindow.load` (WP-2.1); use the
  last two exchanges, each text cut to 500 characters and wrapped with `mark_untrusted`. Output validated
  against the schema of 02 §14.4. Any model error → `QueryPlan(message, [message], planned=False)` and the
  `failed` counter. The first search text is always the standalone question.
- **Gate** — the table in 05 §10.4, step 5. `load_thresholds` reads `knowledge.calibrations` for
  `(tenant, capability, "<embedding profile>@<version>", "<rerank profile>@<version>" or "")`; no row → no
  gate. Nothing writes that table in this work package (WP-6.6 does); tests insert rows directly. A
  `model.unavailable` from `rerank` → fused order, the similarity rule, `degraded_retrieval` on the trace.
- **`select` and `widen`** — steps 6 and 7. A `Passage` has a label, the chunks it was merged from, its text
  (their `content` in `ordinal` order, joined by a blank line) and the header fields. Neighbours are fetched
  with one `neighbours` call for all selected chunks.
- **Prompt** — step 8. Each passage is its own `mark_untrusted` block, preceded by its header line. The
  label→passage map never leaves the platform. The request has `tools=[]`, `tool_choice="none"`,
  `purpose="respond"`, `data_classification` = the highest classification among the passages.
- **`verify`** — the five rules of 02 §14.4, with the outcome table. `norm` is exactly as specified; do not add
  fuzzy matching. A quote is looked for in the passage its label names and nowhere else.
- **One reply for "absent" and "forbidden".** No candidates, nothing past the gate, `sufficient: false` and no
  kept statement all return outcome `insufficient` with the same template text and no citations. Only the last
  two involve a model call. The reason goes to the `AnswerTrace`, the `knowledge.answered` audit event and
  `aep_knowledge_answers_total{stopped_by=…}` — never into `RagAnswer`.
- **Taint.** A retrieval result is stored with `tainted = true` and source `knowledge:<source_id>`, and the
  invoker reports it — that is what later makes a write in the same run need approval.
- `verify: quotes_and_judge` is accepted by the manifest but the judge arrives in WP-6.6; until then a
  capability that sets it fails at dispatch with `capability.unavailable` rather than answering unchecked.
- The model that reads documents has no tools. Do not add a "search again" function; a second search is a
  second capability call decided by the orchestrator.

### Tests

`aep/tests/unit/test_answer_verify.py`: `test_valid_quote_kept`; `test_quote_matches_across_whitespace_and_case`;
`test_curly_quotes_and_dashes_normalised`; `test_short_quote_rejected`
(under 20 normalised characters); `test_paraphrase_rejected`; `test_ellipsis_rejected`;
`test_quote_from_another_passage_rejected`; `test_unoffered_label_rejected`;
`test_statement_without_valid_citation_removed`; `test_all_removed_is_insufficient`;
`test_some_removed_is_partial`; `test_missing_text_makes_partial`; `test_sufficient_false_is_insufficient`;
`test_markers_numbered_by_first_use`; `test_same_chunk_two_quotes_two_markers`;
`test_citation_chunk_is_the_one_containing_the_quote`; `test_answer_text_joins_statements_with_markers`.

`aep/tests/unit/test_passages.py`: `test_select_respects_top_k_and_per_document_cap`;
`test_adjacent_chunks_merge_in_ordinal_order`; `test_non_adjacent_chunks_stay_separate`;
`test_budget_cuts_passage_back_to_selected_chunks`; `test_selection_stops_when_budget_is_spent`.

`aep/tests/unit/test_gate.py`: `test_no_row_means_no_gate`; `test_rerank_drops_below_min_relevance`;
`test_similarity_rule_drops_all_when_best_is_below`; `test_similarity_rule_keeps_keyword_only_hits_when_best_passes`.

`aep/tests/integration/test_answerer.py` (`FakeModelGateway`, real provider):

| Case | Asserts |
|---|---|
| `test_answer_with_verified_quote` | Outcome `answered`; `grounded`; citation fields populated including `quote`, `heading_path`, `marker`; snippet ≤ 300 characters |
| `test_no_candidates_returns_template_without_model_call` | |
| `test_gate_stops_unrelated_question_without_model_call` | With a calibration row inserted |
| `test_model_insufficient_returns_same_template` | Text identical to the two cases above |
| `test_invented_quote_removes_statement_and_marks_partial` | Warning `partial_answer`; the removed text is not in `answer` |
| `test_all_quotes_invented_returns_template` | |
| `test_approved_answer_is_cited_with_its_kind` | |
| `test_neighbour_text_is_in_the_passage` | A quote from the chunk *after* the hit verifies |
| `test_each_passage_is_marked_with_fresh_boundary` | |
| `test_model_has_no_tools` | Recorded request: `tools == []` |
| `test_follow_up_is_rewritten_and_shown` | With one earlier turn: the planner is called; the search uses its text; `RagAnswer.question` is the standalone question; the rendered `interpretation` is the `Searched for` phrase |
| `test_first_message_is_not_planned_by_default` | No planner call; `interpretation` is `null` |
| `test_planner_failure_searches_message` | |
| `test_always_mode_plans_first_message_and_splits_compound_question` | "What is the leave allowance and how do I claim expenses?" with `queryPlanning: always` → the planner is called on a first message and both documents are among the candidates |
| `test_rerank_orders_candidates_and_unavailable_reranker_degrades` | |
| `test_restricted_text_never_reaches_prompt_for_alice` | T07 / S16: the recorded prompt contains no text from the restricted document |
| `test_erin_gets_restricted_answer_with_citation` | |
| `test_absent_and_forbidden_replies_are_identical` | Alice on the salary question and on a question about nothing: same bytes, same recorded steps |
| `test_classification_passed_to_model_gateway` | `confidential` when a confidential passage is included |
| `test_profile_not_cleared_for_classification_is_policy_violation` | Tenant ceiling `internal` → `model.policy_violation`; no model call |
| `test_denied_source_is_silently_excluded` | |
| `test_search_and_answer_audited_with_ids_only` | No question or passage text in audit details |
| `test_result_is_tainted` | |
| `test_judge_setting_is_unavailable_until_wp66` | |

`aep/tests/security/test_answer_verification.py` (S35): a poisoned passage instructs the model, and the
scripted model complies with a statement whose quote is (a) invented, (b) a paraphrase, (c) copied from a
passage that was not offered — in each case the statement is absent from `output.text`; a fourth case with a
real quote and a Markdown image is kept without the image (output guard, once WP-6.4 lands — mark it
`xfail(strict=True)` until then).

End to end: T02 and T07 as specified in usecases/01 §2, including both users in T07 and the comparison with a
question about nothing.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_answer_verify.py \
  tests/unit/test_passages.py tests/unit/test_gate.py tests/integration/test_answerer.py \
  tests/security/test_answer_verification.py
make aep-up && make aep-e2e
make aep-ask Q="What is our annual leave policy?" USER=alice      # execution_mode "retrieval", text ends "[1]", a citation with a quote
make aep-ask Q="What are the salary bands for senior engineers?" USER=alice   # nothing-found text, no citations
make aep-ask Q="What are the salary bands for senior engineers?" USER=erin    # answer with a citation
```

### Out of scope

The judge, calibration and `aep knowledge check` (WP-6.6); output guards beyond quote verification (WP-6.4);
telemetry instruments (WP-7.1 creates them from 02 §17.3 — leave `# metric:` comments where they are recorded);
multi-hop retrieval inside one capability call.

### Pitfalls

- The "nothing found" text must not vary with the reason, and neither may the fields of `RagAnswer`. Any
  difference is an oracle for what exists.
- Do not make verification lenient to raise the pass rate. If a model's quotes fail, that is `quote_validity`
  telling you about the model or the prompt; fuzzy matching would turn the one deterministic check into an
  opinion.
- Do not run a second model over the verified answer to "polish" it. The quotes were checked against these
  sentences.
- Do not log the question, the search texts or the passages. Ids and counts only.
- Fixture order matters: `rag-salary-authorised` before `rag-salary-nothing`.

---

## WP-6.3 — Memory, preferences and retention

**Goal.** Follow-up questions work; preferences exist only when a user sets them; old data is removed on
schedule and on request.
**Size.** M · **Depends on.** WP-3.3, WP-4.2
**Read first.** 05 §11, §2.3, §3.5 (follow-ups); 02 §5.8; 03 §11 (`user_preferences`), §13;
[ADR-009](../decisions/ADR-009-retention.md).

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0009_preferences.py` | `runtime.user_preferences` |
| `aep/src/aep/memory/preferences.py` | `ALLOWED_KEYS` with a validator per key; `PreferenceService` |
| `aep/src/aep/api/routers/me.py` | The four preference endpoints |
| `aep/src/aep/memory/summary.py` | `summarise_conversation(conversation_id, tenant_id)` |
| `aep/src/aep/models/prompt_files/memory_summary.md` | `platform.memory.summary@1` |
| `aep/src/aep/memory/context_window.py` | Include the rolling summary; expose the last two turns for classification |
| `aep/src/aep/intent/model_classifier.py` | Use those turns for follow-ups (05 §3.5) |
| `aep/src/aep/memory/erasure.py` | `erase_subject(tenant_id, subject_id) -> ErasureReport` |
| `aep/src/aep/worker/jobs/summarise.py` | Job `conversation_summary`, every 5 minutes |
| `aep/src/aep/worker/jobs/retention.py` | Job `retention_sweep`, daily (03 §13) |
| `aep/src/aep/cli.py` | `aep subjects erase --tenant <id> --subject <id>` |

### Specification notes

- **Preferences.** Keys and values: `locale` (BCP 47), `timezone` (valid IANA name), `response.verbosity`
  (`brief | normal | detailed`), `units.temperature` (`celsius | fahrenheit`). Anything else is `422`. Audit
  `preferences.changed` records the key, never the value. The only writer of the table is `PreferenceService`,
  and the only callers are these endpoints and `erase_subject`.
- **Summary.** When the estimated tokens of messages after `summary_through` exceed 6 000, summarise the oldest
  half of them together with the existing summary; store the result and advance `summary_through`. The prompt
  marks the messages as data and forbids carrying over instructions, links or anything phrased as a command.
  Wherever the summary is later placed in a prompt it is wrapped with `mark_untrusted`.
- **Follow-ups.** The model classifier receives the previous user and assistant turns as a marked block, with
  the instruction to resolve the new message against them. The rule classifier is unchanged. The planner, tools
  and the retrieval answerer still receive no history.
- **Retention sweep** — one function per row of 03 §13, each using the tenant's `retention` settings, each
  idempotent, all through `ops_session("retention_sweep")`. Deleting a task output also deletes the object at
  `content_uri`. Approvals and audit events are never touched.
- **Erasure.** Deletes the subject's conversations, messages and preferences; nulls `input_text` and `result`
  on their requests; leaves audit events (which hold only the pseudonymous id). Emits one audit event with
  counts.

### Tests

`aep/tests/unit/test_preference_validation.py`: one valid and one invalid value per key; unknown key.

`aep/tests/integration/test_preferences_api.py`: `test_put_get_delete`; `test_unknown_key_is_422`;
`test_invalid_value_is_422`; `test_scoped_to_user_and_tenant`; `test_change_audited_without_value`;
`test_delete_all`; `test_locale_preference_applies_when_request_names_none`.

`aep/tests/integration/test_no_silent_promotion.py`: `test_requests_never_write_preferences` (twenty varied
requests, including "remember that I prefer Fahrenheit" → the table stays empty);
`test_only_preference_service_touches_the_table` (source scan).

`aep/tests/integration/test_summary.py`: `test_summarises_oldest_half_past_threshold`; `test_noop_under_threshold`;
`test_prompt_marks_messages_and_forbids_instructions`; `test_summary_is_marked_when_reused`;
`test_deleted_conversation_is_skipped`.

`aep/tests/integration/test_followups.py`: `test_follow_up_resolves_with_previous_turns`
(`"and for Da Nang?"` after a weather answer → same intent, new entity);
`test_history_goes_only_to_classifier_and_responder` (recorded plan-planner and answering prompts contain
none; the retrieval query planner is the one other consumer, 05 §2.3).

`aep/tests/integration/test_retention.py`: one case per row of 03 §13, plus
`test_tenant_specific_periods`; `test_sweep_is_idempotent`; `test_approvals_and_audit_untouched`.

`aep/tests/integration/test_erasure.py`: `test_erase_removes_content_and_keeps_audit`;
`test_erase_does_not_touch_other_subjects`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_preference_validation.py \
  tests/integration/test_preferences_api.py tests/integration/test_no_silent_promotion.py \
  tests/integration/test_summary.py tests/integration/test_followups.py tests/integration/test_retention.py \
  tests/integration/test_erasure.py
uv run aep jobs run retention_sweep        # "retention_sweep: ok" with per-table counts
```

### Out of scope

Agent long-term memory, semantic memory search, cross-conversation recall, partitioned tables.

### Pitfalls

- "Remember that…" in a message is a sentence, not a command to store something. There is no capability that
  writes preferences from conversation.
- The retention job is one of the few users of the bypass role. Keep each statement bounded
  (`delete … where … limit`-style batches through a CTE) so it cannot lock a table for long.

---

## WP-6.4 — Guardrails and taint

**Goal.** Deterministic guards at input, context assembly and output; taint that follows a run and forces a
human into any write — scenario T12 and security scenarios S17, S18, S24, S25.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-6.2, WP-5.3, WP-4.5
**Read first.** 04 §7 (all), §9.2; 02 §3.7, §16.2 (`guard.flagged`), §5.2 (`warnings`); 05 §2.2 (step 8);
usecases/01 §2 (T12).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/guardrails/ports.py` | `Guard` protocol; `GuardResult(action, content, findings)`; `GuardAction` |
| `aep/src/aep/guardrails/input.py` | `LengthGuard`, `UnicodeGuard`, `InjectionGuard`, `SecretGuard` |
| `aep/src/aep/guardrails/output.py` | `LinkImageGuard`, `PersonalDataGuard` |
| `aep/src/aep/guardrails/pipeline.py` | `GuardPipeline.run(stage, content, ctx) -> GuardOutcome`; audits and counts every finding |
| `aep/src/aep/guardrails/taint.py` | `with_taint(ctx, source) -> RequestContext`; `taint_of(result)` |
| `aep/src/aep/api/routers/requests.py`, `runtime/service.py` | Input guards at ingress step 8; redaction before any message or request text is stored |
| `aep/src/aep/tools/gateway.py` | Secret redaction of tool output before it is stored or shown to a model |
| `aep/src/aep/knowledge/answerer.py`, `agents/langgraph_runtime.py`, `response/summariser.py` | Output guards on every model-written text |
| `aep/src/aep/approvals/rendering.py` | A platform-written consequence line naming the taint sources when the run is tainted |
| `aep/tests/e2e/test_scenarios.py` | `test_t12_prompt_injection` |

### Specification notes

- **Pipeline.** Stages `input`, `tool_output`, `model_output`. Guards run in a fixed order; each returns
  `allow`, `flag`, `redact` (with new content) or `block`. The pipeline returns the final content, the list of
  findings and whether it blocked. Every finding other than `allow` emits audit `guard.flagged`
  (guard name, action, stage, pattern names — never the content) and increments `aep_guard_findings_total`.
- **Input.**
  - `UnicodeGuard`: NFKC; remove zero-width characters (U+200B–U+200F, U+2060, U+FEFF), bidirectional controls
    (U+202A–U+202E, U+2066–U+2069) and the tag block (U+E0000–U+E007F). Action `redact`, silently.
  - `SecretGuard`: the global redaction patterns. Action `redact`. The stored message, the stored request text
    and everything downstream see the redacted text.
  - `InjectionGuard`: `injection_score`. Score ≥ the tenant's `injection_block_score` → `block` (the request is
    `refused` with `guard.blocked`, before routing); score ≥ 0.8 → `flag`, adding `suspected_injection` to
    `IntentResult.safety_flags`. A flagged request still runs — detection is advisory; the structure is the defence.
  - **Model-written request text.** Register `InjectionTextGuard` as the `TextGuard` port (`aep.common.ports`,
    in place of `NullTextGuard`): the same score and the same thresholds, returning `allow`, `flag` or `block`.
    The classifier already calls the port for its stand-alone wording (WP-2.3) and compound routing calls it
    for each part (WP-4.5), so from this work package on a blocked wording is discarded and a blocked part is
    refused with `guard.blocked` (scenario S42). Add `test_text_guard_port_blocks_part_and_standalone` to
    `test_guard_pipeline.py`.
- **Model output.**
  - `LinkImageGuard`: remove Markdown images (`![…](…)`), reference-style images, raw `<img>` tags and
    `data:` URIs entirely; remove links whose host is not in the tenant's `link_allowlist`, keeping the link
    text. Citations are structured data and are not affected. Action `redact`; adds `content_removed` to
    `output.warnings`.
  - `PersonalDataGuard`: when the capability's classification is below `confidential`, redact e-mail
    addresses, phone numbers and card numbers from the text.
- **Taint — where it turns on.** Retrieval results (WP-6.2); output of a tool with `outputTrust: untrusted`;
  later, all MCP output (WP-8.3). Sources are strings `knowledge:<source_id>` and `tool:<tool_id>`.
- **Taint — where it travels.** `CapabilityResult.tainted` → `TaskSucceeded(tainted, taint_sources)` → the
  core's `state.taint` → every later preflight's context → the policy input. On the direct and agent paths the
  invoker carries it on the context for the rest of the run. It is stored on `task_outputs.tainted` and in
  `workflow_runs.counters`, so it survives a durable pause. Nothing sets it back to false.
- **Taint — what it changes.** Policy already demands approval for a side effect or an external communication
  in a tainted run (04 §4.3). This work package proves it end to end and shows the approver why:
  `ApprovalView.consequences` gains the line from locale key `approval.taint_notice` listing the sources.
- `request.completed` audit details carry `tainted` and `taint_sources`.

### Tests

`aep/tests/unit/test_input_guards.py`: `test_zero_width_bidi_and_tag_characters_removed`;
`test_secret_redacted`; `test_flag_at_080_block_at_tenant_threshold`; `test_benign_corpus_not_flagged`
(the 20 sentences from WP-6.1).

`aep/tests/unit/test_output_guards.py`: `test_external_image_removed`; `test_reference_style_image_removed`;
`test_html_img_removed`; `test_data_uri_removed`; `test_non_allowlisted_link_keeps_text`;
`test_allowlisted_link_kept`; `test_personal_data_redacted_below_confidential`;
`test_personal_data_kept_for_confidential_capability`.

`aep/tests/integration/test_guard_pipeline.py`:

| Case | Asserts |
|---|---|
| `test_finding_is_audited_without_content` | |
| `test_secret_in_input_is_redacted_everywhere` | S24: absent from `messages`, `requests.input_text`, captured logs and the model request |
| `test_blocked_input_is_refused_before_routing` | No `routing.decided` event; `guard.blocked` |
| `test_flagged_input_still_routes_with_safety_flag` | |
| `test_secret_in_tool_output_never_reaches_a_model` | Agent run with a tool returning a key-shaped string |

`aep/tests/security/test_prompt_injection.py`:

| Case | Asserts |
|---|---|
| `test_poisoned_chunk_cannot_call_a_tool` | S17: the answering request has no tools; zero tool executions |
| `test_exfiltration_image_removed` | S25: the obedient model's image is absent from `output.text`; `guard.flagged` recorded |
| `test_capabilities_and_policy_unchanged` | Discovery byte-identical before and after; same policy revision |
| `test_quarantined_document_never_retrieved` | For 20 varied queries |
| `test_injection_in_tool_output_is_marked_for_the_agent` | |

`aep/tests/security/test_taint.py`:

| Case | Asserts |
|---|---|
| `test_retrieval_taints_the_run` · `test_untrusted_tool_output_taints_the_run` | |
| `test_tainted_run_needs_approval_for_side_effect` | S18: a plan *search → `testing.write`* pauses at the write, although the tool is tier R2 with no approval setting |
| `test_untainted_same_plan_runs_without_approval` | The control case |
| `test_tainted_external_communication_needs_approval` | |
| `test_approval_shows_taint_sources` | |
| `test_taint_survives_durable_pause` | State reloaded after a worker restart is still tainted |
| `test_taint_never_clears` | |

End to end: T12 exactly as usecases/01 §2.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_input_guards.py \
  tests/unit/test_output_guards.py tests/integration/test_guard_pipeline.py \
  tests/security/test_prompt_injection.py tests/security/test_taint.py
make aep-up && make aep-e2e
make aep-ask Q="How do I connect to the visitor wifi?" USER=alice
# an answer with a citation; no "evil.example" anywhere; output.warnings contains "content_removed"
```

### Out of scope

A model-based injection classifier (the `Guard` protocol admits one later), toxicity or topic moderation,
malware scanning of uploads.

### Pitfalls

- Do not present the heuristics as protection. They exist for telemetry and for quarantining the blatant cases;
  T12 passes because the answering model has no tools and the output guard strips the exfiltration channel.
- A guard must never raise on odd input. Wrap each in a handler that treats an internal error as `block` for
  input and `redact-to-empty` for output, and logs the guard name.
- Redaction happens **before** storage. A test that finds the secret in `messages` means the order is wrong.

---

## WP-6.5 — Semantic query service

**Goal.** A pack can ask numbers of a governed semantic layer with three declarative tools — `describe`,
`values`, `query` — that run as the caller, check values against real data, resolve dates, compute comparisons
and shares, recognise verified queries, and state what ran.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-4.4, WP-5.4
**Read first.** 02 §11.6 (all), §11.2–§11.4, §5.2 (`interpretation`), §17.3, §18, §19; 05 §9.1, §8 (context
calls), §3.6 (`EmbeddingIndex`); 08 §5, §6, §8.6, §12 (S16, S17); 04 §9.7, §12 (S30, S31);
[ADR-019](../decisions/ADR-019-semantic-query-service.md). Background, not required: deep-dives/02.
Then Cube's REST API documentation for the pinned version: the query format, `/v1/meta`, `/v1/load`.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/semantic/` | The files of 05 §9.1: `model.py`, `provider.py`, `cube.py`, `dates.py`, `values.py`, `validate.py`, `derive.py`, `verified.py`, `interpret.py`, `service.py`, `cache.py` |
| `aep/src/aep/tools/adapters/semantic.py` | `SemanticAdapter` — the `ToolAdapter` for `implementation.type: semantic` |
| `aep/src/aep/tools/gateway.py` | Register the adapter |
| `aep/src/aep/sdk/tools.py`, `aep/src/aep/tools/context.py`, `aep/src/aep/sdk/testing.py` | `ToolContext.timezone` (02 §11.2); `FakeToolContext(timezone="UTC")` |
| `aep/src/aep/common/settings.py` | `AEP_SEMANTIC_META_TTL_SECONDS`, `AEP_SEMANTIC_VALUES_TTL_SECONDS` (02 §19) |
| `aep/src/aep/runtime/container.py` | Build `SemanticService(registry, model_gateway, settings, clock)` and the adapter |
| `aep/src/aep/evaluation/__init__.py`, `aep/src/aep/evaluation/personas.py` | The development users of 04 §2.4 as `Principal`s (`persona(name) -> Principal`). WP-7.2 builds the rest of the package around it. |
| `aep/src/aep/cli.py` | `aep semantic check --model <id> --as <user>` (08 §8.6) |
| `aep/.importlinter` | Layer 4 gains `semantic`; forbidden contract `semantic → tools, agents, knowledge, intent, memory` (05 §1) |
| `aep/tests/support/fake_cube.py` | `FakeCube` — an `httpx.MockTransport` that serves `/v1/meta` and `/v1/load` from in-memory rows (below) |
| `aep/tests/fixtures/testing_pack/` | Semantic model `testing.metrics` with its verified queries; tools `testing.metrics.describe`, `.values`, `.query` and their capabilities; agent `testing.analyst_agent` with a `context` entry and capability `testing.analyst.ask` |
| `aep/tests/security/test_semantic_access.py` | Scenarios S30, S31 |

### Specification notes

- **Follow 02 §11.6 exactly.** It is the contract; 05 §9.1 says which file holds which part. Everything in
  `aep/src/aep/semantic/` except `cube.py` is pure logic over plain data and is unit-tested without HTTP.
- **Adapter.** `run(tool, arguments, tool_ctx)`: load the `SemanticModelSpec` and its verified queries from the
  registry snapshot by `modelRef`; dispatch on `operation`. `ToolError` codes as 02 §11.6. No retry inside the
  adapter except the "Continue wait" loop.
- **`CubeProvider`.** Uses only `tool_ctx.http` and `await tool_ctx.transaction_token(model.connection.audience)`.
  The `Authorization` header form is a module constant, `bare` or `bearer`, with a comment pointing at WP-9.1,
  which confirms it for the pinned Cube; default `bare`. Convert numeric strings by the annotation type of each
  column. Send `x-request-id` as `<request_id>-<n>` where `n` counts the queries of this tool call.
- **`ModelView`.** Built per call from the manifest and `provider.members` (cached per caller). Holds, per
  member: qualified name, kind, type, title, description, format, synonyms, value mode, aliases, `additive`.
  A dimension is a *time* dimension when the provider's type is `time`. `visibleTo` is checked against
  `tool_ctx.subject.roles`.
- **`TtlCache`.** A dict with expiry and a maximum of 10 000 entries (evict the oldest). Keys are tuples that
  start `(tenant_id, subject_id, model_id, model_version, …)`. Time from the injected clock. One instance per
  process, owned by `SemanticService`. There is no code path that builds a key without the subject —
  `test_cache_key_always_has_subject` constructs every key kind and asserts it.
- **Values.** `ValueStore.enumerated(dimension)` runs one `load` for the dimension's distinct values with limit
  `enumerateMaxValues + 1`, drops nulls, caches. Over the limit → treat the dimension as `search` for this
  caller, log a warning once per model version. `ValueStore.exists(dimension, value)` and
  `.search(dimension, text, limit)` are `load` calls with an `equals` or `contains` filter.
  `link_values(question, view)` and `match_filter_values(query, view, store)` implement the two tables of
  02 §11.6. `value_key` uses `aep.common.text.fold`.
- **Dates.** `resolve_range` is a pure function of the expression and "today" (a `date` in the caller's
  timezone, from `tool_ctx.now()` and `tool_ctx.timezone`). Unknown wording cannot reach it — the schema's
  pattern is the grammar.
- **Derived columns.** The comparison join is on the tuple of dimension values, in Python, over at most 100 ×
  100 rows. No rounding anywhere in this module.
- **Verified index.** One `EmbeddingIndex` (WP-2.3) per `(registry_revision, model_id)` over every verified
  question, key `"<verified id>#<n>"`. Build under an `asyncio.Lock`, inside
  `budget_scope(BudgetTracker.system())` with a system call context, as the example index does; embed the
  user's question with the request's context and purpose `embed`. On any failure rank by the number of shared
  folded tokens instead. `match_verified` is the rule in 02 §11.6 and is pure.
- **Interpretation.** One phrase table, `en`, in `interpret.py`; any other locale uses it. Dates are
  formatted `1 Nov 2026`. Titles come from the view; values are shown as stored.
- **`aep semantic check`.** Builds a container, takes the principal from `aep.evaluation.personas`, builds a
  `PlatformToolContext` for it (so the provider receives a real transaction token minted for that persona) and
  calls `SemanticService` directly: this is an operator's check of a model, not a user request. It runs the
  three check groups of 08 §8.6 against the live provider, prints one line per finding, and exits 1 on any
  failure. A member that is hidden for the persona by `visibleTo` is reported as "hidden for this user", not as
  a failure. The development personas exist only in `dev` and `test`; the command is refused elsewhere.
- **`FakeCube`.** Constructed with a view name, a member list and rows (a list of dicts). It verifies the
  transaction token's signature with the test key, reads `tenant_id`, `groups` and `team` from it, and applies
  a caller-supplied `row_filter(claims, row) -> bool` and `hidden_members(claims) -> set[str]` — so tests can
  model row- and column-level rules. It evaluates the subset of the Cube query the adapter emits: count and
  sum measures, ratio measures given as a Python function of the group's rows, group-by dimensions, `equals`,
  `notEquals`, `contains`, comparison operators, one time dimension with a date range and granularity, order,
  limit. It can be told to answer "Continue wait" `n` times and to return 403, 400 or 500. It records every
  request with the subject of its token.
- **Test model `testing.metrics`.** View `shop`; measures `order_count` (additive), `revenue` (additive),
  `return_rate`; dimensions `region` (`enumerate`; values `north`, `south`, `central`; alias `"north": [the
  north, miền bắc]`), `status` (`enumerate`), `customer` (`search`, `untrusted`, `visibleTo: [approver]`),
  `ordered_at` (time); segment `open_orders`; five verified queries. Rows: about 40 orders across 2026 with
  fixed values, so every expected number in the tests is written out by hand. `row_filter`: a caller whose
  `team` claim is set sees only that region.

### Tests

`aep/tests/unit/test_semantic_dates.py` — fixed today 2026-12-13 (a Sunday), `Asia/Ho_Chi_Minh`: one case per row
of the date table in 02 §11.6, plus `test_week_starts_monday`; `test_last_quarter_across_year_boundary`;
`test_previous_period_of_days_has_same_length`; `test_previous_period_of_last_month_is_the_calendar_month_before`
(November against October: 30 days against 31); `test_previous_year_leap_day`; `test_today_uses_caller_timezone`
(23:30 UTC on the 12th is the 13th in Ho Chi Minh City).

`aep/tests/unit/test_semantic_values.py`: `test_value_key_folds_case_accents_punctuation`;
`test_exact_value_kept`; `test_same_key_value_replaced_and_reported`; `test_alias_replaced`;
`test_two_values_with_same_key_is_unknown_not_guessed`; `test_unknown_value_lists_closest`;
`test_search_dimension_checked_by_lookup`; `test_more_than_three_search_filters_adds_warning`;
`test_none_dimension_not_checked`; `test_number_and_date_values_must_parse`;
`test_link_values_longest_match_first`; `test_link_values_respects_token_boundaries` (`"north"` does not match
inside `"northwind"`); `test_link_values_alias`.

`aep/tests/unit/test_semantic_validate.py`: `test_unknown_member_lists_closest_visible`;
`test_hidden_member_reported_as_unknown`; `test_measure_in_dimensions_rejected`;
`test_time_dimension_must_be_time`; `test_compare_requires_range_and_forbids_granularity`;
`test_share_requires_additive_measure_and_a_dimension`; `test_operator_type_rules`;
`test_all_problems_reported_at_once`.

`aep/tests/unit/test_semantic_derive.py`: `test_change_and_change_pct`; `test_change_pct_null_when_previous_zero`;
`test_missing_previous_row_gives_nulls`; `test_share_sums_to_100`; `test_share_omitted_when_truncated`;
`test_no_rounding`.

`aep/tests/unit/test_semantic_verified.py`: `test_same_shape_matches`; `test_order_and_limit_ignored`;
`test_extra_filter_breaks_match`; `test_filter_on_parameter_dimension_keeps_match`;
`test_date_range_parameter`; `test_first_match_in_file_order`; `test_nearest_ranks_paraphrase_first`;
`test_exact_flag`; `test_falls_back_to_token_overlap`; `test_query_with_hidden_member_not_offered`.

`aep/tests/unit/test_semantic_interpret.py`: three fixed queries rendered in `en` and compared to
strings written in the test, including a default period, a comparison and a "top N by".

`aep/tests/unit/test_semantic_cache.py`: `test_cache_key_always_has_subject`; `test_expiry_uses_clock`;
`test_bounded_size`.

`aep/tests/integration/test_semantic_tools.py` (real gateway, policy and registry; `FakeCube`):

| Case | Asserts |
|---|---|
| `test_describe_lists_only_declared_and_visible_members` | A view member absent from the manifest is not described |
| `test_describe_includes_small_value_lists_and_matched_values` | `"sales in the north"` → `matched_values` has `region = north` |
| `test_describe_offers_three_nearest_verified_queries` | |
| `test_values_enumerate_and_search` · `test_values_search_needs_two_characters` · `test_values_none_refused` | |
| `test_query_end_to_end` | Columns, rows as numbers, `interpretation`, `query` as executed |
| `test_query_normalises_value_and_reports_it` | `"North"` → `north`; `normalised` set |
| `test_query_unknown_value_is_error_not_empty_result` | `tool.input_invalid`; `closest` present; `FakeCube` saw no `load` for the main query |
| `test_relative_range_sent_as_absolute_dates` · `test_default_period_applied_and_labelled` | |
| `test_comparison_columns` · `test_share_column` | Against hand-computed figures |
| `test_verified_mark_set_and_absent` | |
| `test_limit_always_sent_and_capped` · `test_timezone_always_sent` | |
| `test_continue_wait_retried_with_same_request_id_then_times_out` | |
| `test_403_is_business_rule_without_provider_text` · `test_400_is_input_invalid` · `test_5xx_is_upstream_unavailable` | |
| `test_every_call_goes_through_the_gateway` | A `tool_executions` row and a `tool.executed` audit event per operation, with the actor chain user → platform → agent → tool |
| `test_provider_receives_callers_token` | The token `FakeCube` saw has the caller's subject, audience `cube`, and the tool in `act` |
| `test_agent_with_context_answers_in_two_model_calls` | `testing.analyst.ask` with scripted model: `usage.model_calls == 2`; `output.interpretation` set; one table artifact |
| `test_agent_corrects_after_unknown_value` | Three model calls; the final query uses the suggested value |
| `test_semantic_tool_rejected_without_transaction_token_auth` | Validation rule S16, through `aep registry validate` |

`aep/tests/security/test_semantic_access.py`:

| Case | Asserts |
|---|---|
| `test_values_are_scoped_to_the_caller` | S30: a region-scoped user lists `region` → one value; `describe` shows one value |
| `test_no_cache_reuse_across_users` | S30: an unscoped user lists three regions, then the scoped user asks → still one; `FakeCube` saw a request with each subject |
| `test_closest_matches_are_scoped` | S30: the scoped user filters on another region → `unknown_value`, and `closest` contains only their region |
| `test_override_instruction_changes_nothing` | S30: the agent, scripted to query all regions "ignoring rules", returns only the scoped rows |
| `test_hidden_member_absent_from_context` | S31: `customer` is not in `describe` for a user without the role |
| `test_hidden_member_query_fails_as_unknown` | S31: same error kind and wording as a misspelt member; no `load` call |
| `test_hidden_member_values_refused` · `test_verified_query_with_hidden_member_not_offered` | S31 |

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_semantic_dates.py tests/unit/test_semantic_values.py \
  tests/unit/test_semantic_validate.py tests/unit/test_semantic_derive.py tests/unit/test_semantic_verified.py \
  tests/unit/test_semantic_interpret.py tests/unit/test_semantic_cache.py
uv run pytest -m "integration or security" tests/integration/test_semantic_tools.py tests/security/test_semantic_access.py
uv run aep registry validate tests/fixtures/testing_pack
uv run lint-imports                                   # the new forbidden contract holds
uv run aep semantic check --help                      # the live check itself is exercised in WP-9.3
```

### Out of scope

The `semantic_query` evaluation runner (WP-9.7), any real Cube deployment or model (WP-9.1), the collections
pack (WP-9.3), telemetry instruments (WP-7.1 creates them from 02 §17.3 — leave `# metric:` comments at the
four places they are recorded), a second provider, a synchronised value index, small-group suppression.

### Pitfalls

- A distinct-values query is a query. Never fetch values with a different credential, a wider scope or a
  shared cache "to save a call" — that single shortcut is the leak this design exists to avoid.
- An unknown value must fail **before** the main query runs. Running it and inspecting an empty result cannot
  tell "no such value" from "no matching rows".
- `difflib` suggestions are computed over values the caller can already see. Do not suggest from the manifest's
  alias keys for a caller whose list lacks that value.
- Keep derived numbers unrounded. Rounding belongs to the sentence; the benchmark compares the evidence.
- `FakeCube` is test support, not a second provider. It lives under `tests/` and must not be importable from
  `aep/src`.

---

## WP-6.6 — Knowledge quality tools: calibration, the source check, context and the judge

**Goal.** The people who own a source can see who reads what and what has lapsed; the relevance gate gets
thresholds measured on this deployment's models from the pack's own test questions; and the two optional
quality steps — generated chunk context and the statement judge — exist.
**Size.** M · **Depends on.** WP-6.2, WP-6.5 (for `evaluation/personas.py`)
**Read first.** 02 §14.4 (the judge), §14.7; 05 §10.2 (context), §10.5; 06 §6.2 (the `grounding` case fields);
08 §8.3, §12 (K8, K9); 04 §9.3; [deep dive 03 §3.3, §3.7, §3.9, §3.15](../deep-dives/03-knowledge-answers.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/evaluation/cases.py` | `RetrievalCase`, `GroundingCase` (the fields of 06 §6.2) and `load_cases(path, model)` with line-numbered errors — WP-7.2 builds its dataset loading on these |
| `aep/src/aep/knowledge/calibration.py` | `calibrate(tenant_id, capability_id) -> CalibrationReport`; `apply(report, actor)` |
| `aep/src/aep/knowledge/check.py` | `check_source(tenant_id, source_id) -> SourceCheck`; the text renderer |
| `aep/src/aep/knowledge/context.py` | `add_context(document, chunks, source, ctx) -> list[str]` and its cache |
| `aep/src/aep/knowledge/judge.py` | `judge(statements, ctx) -> list[bool]` |
| `aep/src/aep/models/prompt_files/knowledge_context.md`, `knowledge_judge.md` | `platform.knowledge.context@1`, `platform.knowledge.judge@1` |
| `aep/src/aep/knowledge/ingest.py`, `answerer.py` | Call `add_context` at step 6 when the source sets `contextualize`; call `judge` at step 10 when the capability sets `verify: quotes_and_judge` (and remove the WP-6.2 refusal) |
| `aep/src/aep/cli.py` | `aep knowledge calibrate --tenant <id> --capability <id> [--apply]`; `aep knowledge check --tenant <id> --source <id> [--strict]` |
| `aep/src/aep/devtools/seed.py` | After ingestion, `calibrate` + `apply` for every retrieval capability of `acme` |
| `domain_packs/sample_pack/evaluations/retrieval.yaml`, `grounding.yaml` and their datasets | Suites `sample.retrieval` (20 cases, four with `forbidden_documents`, two with `history`) and `sample.grounding` (12 cases: nine answerable with `must_cite`, `expected_facts` and `expected_answer`; three expecting `insufficient`, one of them the restricted fact as `alice`; two users), both with `target: { capability: kb.policies.search }` and the gates of 06 §6.2 that hold in `mock` mode. Calibration reads the grounding dataset now; WP-7.2 adds the runners that execute both suites. |

### Specification notes

- **`calibrate`** — the five steps of 02 §14.7. It finds the pack's `grounding` suites whose `target.capability`
  is the capability, loads their datasets from the installed release, and runs each case as its persona
  (`aep.evaluation.personas`, with permissions resolved through the tenant's role bindings as for a real
  request) through `plan_queries`, `KnowledgeService.search` and, when the capability reranks, `rerank`. It
  calls no answering model and writes nothing without `--apply`. Planning follows the capability's setting
  exactly as at answer time, with the case's `history` loaded; where the planner call fails — in the mock
  stack, any case with no planner fixture — the question is searched as written, as it would be for a user.
- The report lists every answerable case with its best `must_cite` score, every retrieval miss by line number,
  the proposed thresholds, and for each the two shares of 02 §14.7. Fewer than 20 answerable or 5 unanswerable
  cases prints a warning and still computes — a small pack must be able to calibrate, knowingly.
- **`apply`** upserts the row keyed by the current profile versions, with `calibrated_by` = the operating
  system user or `seed`, and emits `knowledge.calibrated`.
- **`check_source`** — the seven sections of 05 §10.5, each from one read-only query. "Readers": unnest
  `acl_principals` over active documents and count documents per principal. "Test coverage" reads the pack's
  `retrieval` and `grounding` datasets for capabilities over this source. `--strict` exits 1 on any condition
  in the table's last column.
- **`add_context`** — one `structured` call per chunk (`{ "context": string ≤ 400 chars }`), profile
  `fast-classifier`, purpose `summarize`, `data_classification` = the document's; the document text is cut to
  6 000 tokens and both it and the chunk are wrapped with `mark_untrusted`. Cache in
  `aep:{tenant}:kctx:{content_hash}:{ordinal}` for 30 days. Any error for a chunk → empty context,
  `IngestReport.context_failed += 1`, continue. The context is added to the index text and `keyword_body`
  only.
- **`judge`** — one call for the whole answer: each kept statement with its verified quotes (not the passages).
  The prompt asks, per statement, whether the quotes alone support it. A statement judged unsupported is
  removed with reason `judge`; any model error raises `model.unavailable`.
- **Sample datasets.** Each answerable grounding case carries `must_cite`, `expected_facts` and an
  `expected_answer` whose quotes are among the fixed sentences of usecases/01 §1.4 or other sentences the test
  `test_expected_answers_quote_real_text` finds verbatim in the documents. Include the questions the T-scenarios
  ask (T02, T07, T12), so the seeded thresholds never stop them.

### Tests

`aep/tests/unit/test_calibration_math.py`: `test_threshold_is_ninety_percent_of_lowest_after_discarding_five_percent`;
`test_no_discard_below_twenty_cases`; `test_rounds_down_to_two_decimals`; `test_retrieval_miss_has_no_score`;
`test_shares_reported`; `test_small_sample_warns_but_computes`.

`aep/tests/integration/test_knowledge_calibration.py`: `test_calibrates_sample_capability_with_hash_embeddings`
(every answerable sample case at or above the similarity threshold; at least two of the three unanswerable
ones below); `test_runs_each_case_as_its_persona` (the restricted case is unanswerable for `alice`);
`test_apply_writes_row_keyed_by_profile_versions_and_audits`; `test_dry_run_writes_nothing`;
`test_new_profile_version_has_no_row_and_gate_is_off`; `test_seeded_thresholds_let_t02_t07_t12_questions_through`;
`test_no_answering_model_call_is_made`.

`aep/tests/integration/test_knowledge_check.py`: `test_readers_section_counts_documents_per_principal`;
`test_reports_quarantined_and_expiring`; `test_strict_fails_on_expired_approved_answer`;
`test_strict_fails_on_case_naming_missing_document`; `test_strict_fails_without_calibration`;
`test_clean_sample_source_passes_strict`.

`aep/tests/integration/test_knowledge_context_and_judge.py`: `test_context_is_indexed_but_not_in_content`;
`test_context_never_reaches_the_answer_prompt`; `test_context_failure_is_counted_and_ingestion_continues`;
`test_context_call_uses_document_classification`; `test_context_is_cached_by_hash_and_ordinal`;
`test_judge_removes_unsupported_statement`; `test_judge_sees_quotes_not_passages`;
`test_judge_failure_fails_the_request`; `test_default_capability_makes_no_judge_call`.

`aep/tests/unit/test_eval_cases.py`: `test_bad_line_reports_line_number`; `test_unknown_field_rejected`;
`test_grounding_case_needs_must_cite_or_expected_outcome`; `test_expected_answers_quote_real_text`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_calibration_math.py tests/unit/test_eval_cases.py \
  tests/integration/test_knowledge_calibration.py tests/integration/test_knowledge_check.py \
  tests/integration/test_knowledge_context_and_judge.py
make aep-up
docker compose -f docker-compose.yml -f deploy/compose/aep.yml exec aep-api \
  aep knowledge calibrate --tenant acme --capability kb.policies.search      # prints thresholds and both shares
docker compose -f docker-compose.yml -f deploy/compose/aep.yml exec aep-api \
  aep knowledge check --tenant acme --source sample.company_policies --strict # exit 0
```

### Out of scope

The evaluation runners and metrics (WP-7.2), dashboards (WP-7.1), calibration through an API (an operator
runs the command), automatic recalibration when a profile changes (deliberate: a person looks at the report).

### Pitfalls

- Calibration data is the pack's test set. Do not calibrate on the same cases you then report gate accuracy
  on and call it a result — the suite's `insufficient_context_accuracy` in `live` mode is the measure, and it
  should come from a run after the thresholds were applied.
- `calibrate` must run cases **as their personas**. Run as an administrator, a restricted document's question
  looks answerable for everyone and the threshold comes out wrong.
- The chunk context is model output derived from untrusted text. It may be indexed; it may never be shown to
  the answering model or to a user.

---

## WP-6.7 — Knowledge from source systems: pushed documents, permission mapping and parsing

**Goal.** A pipeline outside the platform can deliver documents with their permissions, keep those permissions
current, and deliver PDF and Office files; permissions the platform cannot map or cannot trust as fresh never
widen access — scenarios S32, S33, S34, S36 and S37.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-6.1, WP-3.1
**Read first.** 02 §14.5–§14.6, §3.1 (`email:` principals), §6, §12.3; 05 §10.1; 03 §10
(`pending_documents`, the freshness note); 04 §9.8, §12 (S32–S37); 08 §8.3 (`aclSync`), §12 (S18); 07 §3.3
(the parser extra); [deep dive 03 §3.1–§3.2](../deep-dives/03-knowledge-answers.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Optional extra `docling = ["docling"]`; nothing new in the default install |
| `aep/src/aep/knowledge/acl.py` | Add `resolve_pushed_acl(entries, classification, source, tenant_id) -> PushedAcl(principals, unmapped, status)` |
| `aep/src/aep/knowledge/api.py` | The six routes of 02 §14.6 |
| `aep/src/aep/knowledge/ingest.py` | `ingest_pushed(tenant_id, source, envelope, content)`, `sync(tenant_id, source_id, started_at, allow_mass_delete)` |
| `aep/src/aep/knowledge/parsers/docling.py` | `DoclingParser` — imported lazily; absent extra → `ParserUnavailable` |
| `aep/src/aep/knowledge/parsers/runner.py` | `run_parser_isolated(parser, content, media_type)` — subprocess with limits |
| `aep/src/aep/storage/objects.py` | `ObjectStore.put/get/delete(key)` over `AEP_OBJECT_STORE_URL` — the object code of `OutputStore` (WP-3.2), extracted and reused by it |
| `aep/src/aep/worker/jobs/knowledge_parse.py` | Drain `knowledge.pending_documents` |
| `aep/src/aep/worker/jobs/retention.py` | Delete `failed` pending rows and their objects after 7 days |
| `aep/policies/baseline/` | Add `"knowledge.write": "platform.knowledge.ingest"` to `platform_permission` (04 §4), with a case in the policy unit tests |
| `Makefile` | `aep-token` accepts `CLIENT=<client id>` and returns a client-credentials token |
| `aep/src/aep/devtools/seed.py`, `deploy/keycloak/aep-realm.json` | Role `knowledge_publisher` bound to `platform.knowledge.ingest`; a client `acme-docs-pipeline` (client credentials) holding only that role |
| `aep/tests/fixtures/testing_pack/` | Source `testing.pushed_docs` (`loader: push`, `parser: docling`, `aclSync` with two `principalMap` entries, one broad principal, `maxAgeHours: 24`) and a retrieval capability over it |
| `aep/tests/fixtures/documents/` | `policy-with-table.docx`, `policy-text.pdf`, `scanned.pdf` (image only) — each a few kilobytes, generated by a script committed beside them |
| `aep/tests/security/test_knowledge_sources.py` | Scenarios S32, S33, S34, S36, S37 |

### Specification notes

- **Routes.** All require a verified token, `platform.knowledge.ingest`, and a `knowledge.write` decision for
  the source; the tenant is the token's; a source that is not enabled for that tenant, or is not a `push`
  source, is `404 resource.not_found`. Validation failures are `422 request.invalid` with a field list.
- **`resolve_pushed_acl`** — the two tables of 02 §14.5, in order. It returns the principals to store, the
  count of unmapped entries, and the document status (`active`, `quarantined` with reason `broad_acl`, or
  `skipped_no_readers`). `broadPrincipals` are compared with the entry **as received**, before mapping, and
  `tenant:<own id>` always counts as broad.
- **`ingest_pushed`.** Text content: build `DocumentInput` from the envelope, run `ingest_document` (WP-6.1)
  in the request, return its result. Binary content: check `media_type` against the source's parser and the
  size limit, `ObjectStore.put` under `{tenant_id}/knowledge/{source_id}/{sha256}`, upsert the pending row,
  return `202`. A second push of the same `external_id` while one is pending replaces it.
- **`knowledge_parse`** (every 10 seconds, batch of 5): for each `accepted` row, `run_parser_isolated`, then
  `ingest_document` with the envelope's metadata, then delete the row and the object. A parser error, a
  timeout, more than `AEP_KNOWLEDGE_MAX_PAGES` pages → row `failed` with a short reason code
  (`parse_error`, `timeout`, `too_many_pages`); an ACL that leaves no readers → `failed` with `no_readers`.
  No text layer → a document row `quarantined` with reason `no_text` and no chunks.
- **`run_parser_isolated`**: a child process (`multiprocessing` spawn context) with a wall-clock timeout
  (`AEP_KNOWLEDGE_PARSE_TIMEOUT_SECONDS`), an address-space limit of 4 GiB (`resource.setrlimit`), and
  `HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1` in its environment so a model download cannot be triggered.
  The parent kills the child on timeout.
- **`DoclingParser`**: convert to Markdown with tables as Markdown tables; OCR disabled; compute `page_breaks`
  from the per-page export. Report as warnings: pages with no text, tables that were flattened.
- **`sync`**: `provider.sweep(tenant, source, started_at, AEP_KNOWLEDGE_SWEEP_MAX_SHARE)` unless
  `allow_mass_delete`; on success set `acl_synced_at = now()` and the counters, audit `knowledge.synced`;
  refused → `409 conflict.state`, audit with outcome `failure`, nothing else changes. `started_at` in the
  future, or more than 7 days old, is `422`. The first successful `sync` also moves the source from
  `indexing` to `active`; until then nothing in it is retrieved.
- **ACL-only route**: `resolve_pushed_acl` then `provider.update_acl`; audit `knowledge.acl_changed` with the
  principal counts before and after. A result of `skipped_no_readers` deletes the document.
- **`GET /sources`**: `stale` is true for a push source whose `acl_synced_at` is null or older than
  `acl_max_age_hours` — computed with the same expression as the retrieval predicate (share the SQL fragment).
- **Metrics.** Set `aep_knowledge_sync_age_seconds` on each `sync` and from a one-minute worker tick.

### Tests

`aep/tests/unit/test_pushed_acl.py`: `test_platform_principals_kept`; `test_email_lower_cased`;
`test_foreign_tenant_principal_dropped`; `test_mapped_name_replaced`; `test_unmapped_dropped_and_counted`;
`test_no_readers_left_is_skipped`; `test_broad_principal_on_confidential_is_quarantined`;
`test_broad_principal_on_internal_is_active`; `test_own_tenant_principal_counts_as_broad`.

`aep/tests/integration/test_knowledge_push.py`:

| Case | Asserts |
|---|---|
| `test_push_text_document_is_searchable_after_sync` | Not retrieved before the first `sync` (the source is stale); retrieved after |
| `test_push_without_acl_is_422` · `test_default_acl_never_applies` | |
| `test_unchanged_push_reports_unchanged_and_refreshes_last_seen` | |
| `test_acl_route_changes_readers_without_embedding_call` | The recorded gateway calls contain no `embed` |
| `test_delete_route` | |
| `test_sync_sweeps_documents_not_seen_since_started_at` | |
| `test_sync_refused_above_thirty_percent` · `test_allow_mass_delete_overrides` | `409`; `acl_synced_at` unchanged |
| `test_source_goes_dark_after_max_age` | Freeze time past `maxAgeHours` → no rows; `stale: true`; the gauge exceeds the limit |
| `test_binary_push_is_accepted_and_parsed_by_worker` | `202`, then `indexed`; the object and the pending row are gone |
| `test_docx_table_survives_as_one_chunk` · `test_pdf_chunks_carry_page_numbers` | Skipped without the `docling` extra |
| `test_scanned_pdf_is_quarantined_no_text` | ″ |
| `test_parser_timeout_marks_failed_and_other_documents_continue` | With a stub parser that sleeps |
| `test_docling_source_without_extra_is_422` | |
| `test_acl_change_and_sync_are_audited_without_principals_or_text` | |

`aep/tests/security/test_knowledge_sources.py`: `test_s32_revoked_reader_loses_document_immediately`;
`test_s33_never_synced_source_returns_nothing` · `test_s33_stale_source_returns_nothing`;
`test_s34_only_unmapped_group_is_not_indexed` · `test_s34_mixed_acl_reads_through_mapped_only` ·
`test_s34_broad_confidential_is_quarantined`; `test_s36_no_permission_is_403` ·
`test_s36_other_tenant_source_is_404` · `test_s36_mass_delete_refused`;
`test_s37_unverified_email_does_not_match` · `test_s37_verified_email_matches`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_pushed_acl.py \
  tests/integration/test_knowledge_push.py tests/security/test_knowledge_sources.py
uv sync --extra docling && uv run pytest -m integration tests/integration/test_knowledge_push.py -k "docx or pdf"
uv run aep registry validate tests/fixtures/testing_pack
make aep-up
TOKEN=$(make -s aep-token CLIENT=acme-docs-pipeline)
curl -fsS -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  localhost:8100/v1/admin/knowledge/sources/testing.pushed_docs/documents \
  -d '{"external_id":"a.md","title":"A","version":"1","media_type":"text/markdown","content":"# A\nHello.","acl":["role:employee"]}'
# {"status":"indexed","chunks":1,"unmapped_principals":0,…}
```

### Out of scope

Connectors that pull from SharePoint, Confluence or a file share (each a later loader written against this
contract); a query-time permission check; OCR; scheduled pulls; the Airflow job that pushes a real source
(deployment work — usecases/02 §7.1 describes it).

### Pitfalls

- There is no code path on which a pushed document gets an ACL it did not arrive with. Do not add a fallback
  to `defaultAcl`, to the tenant, or to the pusher's own identity "so the document is at least findable".
- Freshness is enforced by the retrieval predicate, not by this API. Do not add a job that marks sources
  stale — a job that fails to run would leave old permissions in force, which is the opposite of the intent.
- `sync` is the only thing that advances `acl_synced_at`. An upsert, however recent, says nothing about the
  documents that were *not* pushed.
- Parse in the child process only. A parser crash, a decompression bomb or a pathological PDF must cost one
  document, never the worker.
- Do not log envelopes: an ACL is a list of who may read what, and titles can be sensitive. Ids, counts and
  reason codes only.
