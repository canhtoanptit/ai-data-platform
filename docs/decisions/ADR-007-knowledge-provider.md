# ADR-007 — Knowledge provider: pgvector with full-text hybrid retrieval

**Status:** Accepted · 2026-12-06 · extended by [ADR-020](./ADR-020-grounded-knowledge-answers.md) (2026-12-13)

> **Amended 2026-12-13.** The store, the hybrid query and access control in the query stand as decided here.
> ADR-020 changes what surrounds them: the platform serves English only, so the keyword index and query use
> PostgreSQL's `english` configuration instead of `simple`; a search
> returns candidates for a gate and an optional reranker rather than the final six chunks; documents can
> also be pushed from source systems with their permissions; and PDF and Office documents are parsed by an
> optional adapter. Where this record and ADR-020 differ, ADR-020 is current.

## Context

The platform needs retrieval over enterprise documents with tenant and document-level access filtering applied
at query time, source attribution, deletion propagation, and no dependence of the platform data model on a
specific vector product. The repository already runs PostgreSQL 16.

## Decision

- A `KnowledgeProvider` port. First adapter: **PostgreSQL with pgvector** (0.8+), in the platform database.
- **Hybrid retrieval**: HNSW cosine search plus PostgreSQL full-text search (the `english` configuration since ADR-020),
  fused by reciprocal-rank fusion in one SQL statement.
- **Access control in the query**: `tenant_id` and an array-overlap test on `acl_principals` are predicates of
  both ranked sub-queries; row-level security applies as well. `search()` cannot be called without a tenant and
  principals.
- `hnsw.iterative_scan = relaxed_order` on every retrieval so strict filters do not starve the result set.
- **Fixed embedding dimension of 1024.**
- **Index versions**: `index_version` on chunks and sources. Changing model or dimension builds version n+1
  beside n and switches atomically.
- Document parsing in the first release: Markdown and plain text. A `DocumentLoader` port admits richer parsers
  and source connectors later.

## Alternatives

| Option | Why not now |
|---|---|
| A dedicated vector database (Milvus, Qdrant, Weaviate) | Another stateful system, another access-control surface to keep in step with the relational ACLs, no transactional consistency with documents |
| OpenSearch | Strong hybrid search, BM25 and analysers; heavier to run. The likeliest second adapter. |
| Vector search only | Misses exact terms — policy numbers, product codes, names |
| A relationship-based permission service for ACLs | Needed for inherited permissions; array overlap is sufficient for flat ACLs |
| A full ingestion framework | Adds a large dependency for a pipeline that is six steps |

## Consequences

- One system to operate and back up; documents, chunks and ACLs change in one transaction.
- PostgreSQL's ranking function has no notion of how rare a term is (no BM25); the keyword half finds exact
  terms and the vector half carries meaning.
- pgvector's practical ceiling is in the low tens of millions of vectors per index; beyond that, partition by
  tenant or move adapter.
- Copying ACLs onto chunks makes ACL changes a rewrite of that document's chunks.

## Security implications

There is no point at which unauthorised chunks exist in application memory. Chunks flagged for suspected
injection are excluded from retrieval unless the source is marked trusted. Retrieval is audited with source ids
and counts, never content.

## Revisit when

- More than roughly ten million chunks, or p95 retrieval above 300 ms at target recall.
- A source needs inherited permissions or per-paragraph ACLs.
- Keyword retrieval quality becomes the limiting factor in evaluation, or a second language is required.
- Scanned documents or images carry the answers (tables in PDF and Office files are handled by the optional
  parser of ADR-020; documents with no text layer are not).
