# Bounded Workspace semantic retrieval — Stage 05C

This stage implements offline retrieval and review preparation. Native PostgreSQL
execution, real query-model acceptance, quality, performance and production
deployment remain unverified. No RAG answers are generated.

Stage 05C-1 independent review returned CONDITIONAL PASS. The current 05C-2R
revision addresses three P2 and two P3 findings and awaits independent re-review.

## API, identity and privacy

`POST /api/v1/workspaces/{workspace_id}/search` uses the existing HS256 Bearer JWT,
active account check and RESOURCE_READ permission. Owner, Admin, Editor and Viewer
may search. All responses have Cache-Control: no-store.

```json
{"query":"Which methods forecast solar irradiance?","top_k":5,"document_ids":null}
```

Only these three fields are allowed. Query is a strict nonblank string of at most
2048 UTF-8 bytes, without NUL or invalid Unicode. Its original whitespace is sent
unchanged. top_k is a strict integer 1..20, default 5; bool/float/string values
are rejected. document_ids omitted or null means the entire Workspace; [] means
no documents. Raw lists are limited to 32 entries before UUID deduplication and
sorting; at most 32 distinct IDs are allowed. Unknown fields are rejected.

Enabling retrieval sends **only the user's query** to the configured supplier.
It does not resend papers or candidate chunks, parse PDFs, generate missing
vectors, repair sources, or persist queries, query vectors, history or caches.
Credentials come only from existing server settings. The module does not log
query text, source text, vectors or raw supplier errors. Deployment APM/access
logging must respect the same privacy boundary.

```json
{
  "workspace_id":"123e4567-e89b-12d3-a456-426614174000",
  "top_k":5,
  "hits":[{
    "document_id":"123e4567-e89b-12d3-a456-426614174001",
    "chunk_id":"123e4567-e89b-12d3-a456-426614174002",
    "ordinal":0,"page_number":1,"text":"Source text.",
    "start_offset":0,"end_offset":12,"truncated":false,
    "chunk_result_version":"123e4567-e89b-12d3-a456-426614174003",
    "embedding_result_version":"123e4567-e89b-12d3-a456-426614174004",
    "cosine_distance":0.125
  }]
}
```

Version fields retain UUID types. Offsets are zero-based, half-open Python Unicode
code points within a physical page. Text equals page[start_offset:end_offset].
Chunks up to 1536 UTF-8 bytes are returned whole. Longer chunks return the largest
valid UTF-8 prefix within that budget, truncated=true and its exact excerpt end
offset. Cosine distance is finite, lower means closer; it is not confidence,
probability or validated relevance. The mathematical range is 0..2; a 1e-6
rounding tolerance is accepted. Raw vectors, parse run IDs, storage keys, private
deployment information, physical paths and credentials are never returned.

## Source validity and limits

Validation reuses the Stage 05B snapshot and semantic identity: trusted complete
ready parsing metadata, bounded persisted pages and source fingerprints, current
parse/splitter/config lineage, complete chunk counts, contiguous ordinals, page
slices and versions; embedding input fingerprint, generation counts and complete
provider/model/revision/dimensions/config identity. The config hash includes
region, supplier workspace, request mode and preprocessing. Equal dimensions
alone do not imply comparable spaces. Search additionally counts all embedding
rows and exact chunk-identity joins to reject missing/extra/orphan/misassociated
rows before ranking. The existing FK and CHECK constraints remain required.

Stale, unparsed, missing and zero-row generations are excluded. Explicit stale
documents may yield successful empty hits, without widening scope. Missing or
cross-Workspace explicit IDs, including mixed accessible/inaccessible selections,
return the existing hidden-resource 404. Empty candidates call the provider zero
times. No source or generation is repaired by a search.

| Resource | Search limit |
| --- | ---: |
| query UTF-8 bytes | 2048 |
| top_k | 20 |
| raw and unique document IDs | 32 |
| scoped documents, including stale documents | 32 |
| stored vectors in scope, including stale rows | 8192 |
| cumulative actual source pages in scope | 4096 |
| cumulative actual source Unicode code points in scope | 8,000,000 |
| streamed body bytes before JSON parsing | 16384 |
| serialized response bytes | 262144 |
| UTF-8 excerpt bytes per hit | 1536 |

Counts precede candidate materialization. No silent candidate truncation, paging
bypass or unbounded production .all() is used. Existing per-document Chunk and
Embedding ceilings also apply. Page/chunk validation runs one document at a time;
only IDs, versions and fingerprints leave the transaction. Even conservative JSON
escaping and 1024 metadata bytes per hit give
20 * (6 * 1536 + 1024) + 256 = 205056 bytes, below 256 KiB. Actual serialized
response size is checked inside the final transaction. Clients receiving
search_scope_limit must narrow document_ids. The actual request stream is
counted, including when Content-Length is absent or misleading.

Both transactions execute a scoped database aggregate of actual DocumentPage
count and sum(length(text)) before any full source/page materialization. All
selected documents' pages count, including stale sources and documents without
an embedding generation. Only aggregate scalars reach Python for this preflight;
declared parse_page_count is not used as a substitute for actual stored counts.
Existing complete page/count/lineage/fingerprint and exact slice validation still
runs afterwards, so corrupt metadata cannot become proof of valid material.
Exceeding either cumulative budget returns search_scope_limit (413); explicit
document_ids can narrow the scope. An initial overflow calls the provider zero
times. Source growth during provider wait can overflow the final preflight after
the single query call; it returns 413 without ranking or another provider call.

These are initial server-owned safety ceilings, not measured optimal product
settings or latency guarantees. Default per-document max_pages=2000 can otherwise
allow up to 32 * 2000 = 64000 per-page reads in one validation pass; this is a
theoretical upper bound, not an observed failure. The 4096-page cap permits two
near-default-size documents while bounding each pass to 4096 actual pages.
8 million code points caps total source text even with raised per-document
ceilings (existing max_total_chars has an absolute 5 million per document).
A successful two-pass search therefore validates at most 8192 pages and 16 million
source code points across the two transactions. Aggregation, locks and SQL work
still have costs; these counts are not an elapsed-time or memory SLA. Clients
cannot override the constants, and unrelated Workspace pages never consume them.

## Transactions, SQL and provider

Both short transactions lock User → Workspace → Member → sorted Documents.
The first validates authorization, counts and complete sources, then ends and
returns its connection before provider construction/call. One logical operation
uses a singleton batch with the original query. Existing response identity/index,
1024 dimensions, nonboolean finite float32 and nonzero norm validators apply.

The final transaction repeats authorization and source validation and compares
the entire scoped ID set, valid candidates, exact versions and input fingerprints.
Workspace-wide additions/deletions, changed eligibility/source/generation or
semantic configuration produce fixed 409; explicit deleted IDs retain 404.
A role change retaining RESOURCE_READ may succeed. Conflicts never retry or
trigger a second embedding. Response text is materialized while locks are held.

Production uses the actual SQLAlchemy pgvector <=> expression with a bound
public.VECTOR(1024) query parameter, Workspace predicate and OR of exact
(document_id, chunk_version, embedding_version) conjunctions. Exact chunk joins
prevent independently mixed version scopes. Ordering is distance ASC, document_id
ASC, ordinal ASC, chunk_id ASC, then LIMIT top_k. No stored vectors are selected
for Python distance calculation. SQLite ranking is injected explicitly by tests;
production refuses SQLite and never falls back. No tables, migration or ANN index
are added; database revision remains 20261203_0006.

Search shares Stage 05B's two non-waiting admission slots and GenerationLease.
Slots release only after foreground and actual provider cleanup both finish,
including timeout/cancellation. A noncooperative finalizer or blocked resolver
can retain admission; Python cannot promise an OS hard deadline. Default provider
configuration is disabled, with verified HTTPS, no redirects, trust_env=False,
max_retries=0. If server max_retries=1 is enabled, one logical query can make two
HTTP attempts. Existing request timeout is 15s (maximum 30), total deadline 120s
(maximum 180), with bounded response reading. Query inputs also obey stricter
server provider limits if configured. Secrets are never accepted from clients.

Search foreground interruption is tested through initial authentication/source
validation, actual provider-worker entry and a simulated caller interruption.
The initial transaction/connection has ended; the interrupted call never starts
ranking/final materialization, and the lease retains admission until the underlying
executor and provider cleanup finish. This is distinct from an HTTP disconnect.
The current synchronous route does not poll disconnect while its handler executes
and does not propagate disconnect into worker cancellation. An offline ASGI test
offers disconnect after the body and confirms the handler can finish and attempt
a normal response; it does not claim delivery to a disconnected real client.
Started work remains constrained by provider timeout and slots. Immediate handler
termination on disconnect and an OS hard deadline are not promised.

## Fixed errors

| HTTP | Meaning/detail |
| --- | --- |
| 200 | Hits or successful empty result |
| 401 | Existing invalid/expired token or disabled account; Bearer challenge |
| 403 | Existing insufficient Workspace permission |
| 404 | Existing Workspace not found, including inaccessible selected documents |
| 409 | search_source_changed |
| 413 | search_body_limit, search_scope_limit, search_response_limit; inherited embedding_input_limit_exceeded for stricter provider limits |
| 422 | Invalid search input or embedding_provider_input_rejected |
| 429 | embedding_generation_busy or embedding_provider_rate_limited |
| 502 | embedding_provider_invalid_response |
| 503 | embedding_configuration_unavailable, embedding_provider_unavailable, search_database_unsupported, search_invalid_distance, search_transaction_unavailable; existing sanitized DB/auth configuration failures |
| 504 | embedding_provider_timeout |
| 500 | Search request failed for unexpected internal failure |

Existing source/config exceptions retain their fixed EmbeddingError categories.
No error echoes query, source text, original upstream body, connection string or
internal exception details. Request body limits are route scoped.

## Validation boundary and future acceptance

Offline tests use signed JWTs, synthetic memory SQLite, a test-only numerical
oracle, Fake Provider/MockTransport, deterministic hooks/events and the actual
production PostgreSQL query compiler. Regressions cover authentication, parsing,
chunks, embeddings, runtime cleanup and original database guards. No real key,
.env, PostgreSQL server, migration or supplier request is used.

Future separately authorized native acceptance must execute this query/API on
PostgreSQL/pgvector with known synthetic vectors, verify parameter binding,
ordering, scope, real locks/contention, revocation, source changes, pool return
and fault cleanup. A separate real-query acceptance must verify singleton query
transmission, provider cleanup, persistence absence and authenticated end-to-end
behavior. Compilation and SQLite do not prove native behavior. Model quality,
cross-language relevance, stress, capacity, latency and deployment are unevaluated.
