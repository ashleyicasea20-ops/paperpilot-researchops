# Stage 05B: document embeddings

Stage 05B generates source-bound, dense vectors from current persisted chunks.
It provides no query embedding, search, Top-K, RAG, LLM answer, ANN index, or new UI.
External generation is disabled by default. No PDF is reopened or text reparsed.

## Provider and vector contract

Production uses DashScope's OpenAI-compatible HTTPS endpoint and
`text-embedding-v4`, explicitly requesting `dimensions=1024` and
`encoding_format=float` with an array of exact chunk texts. The provider protocol
exposes `identity` and asynchronous `embed_batch(texts)`. The service injects the
production provider; a deterministic fake exists only in tests. There is no
production fake setting, fallback, SDK, or background worker.

The official API documents 10 inputs per batch and 8192 tokens per input. The
application additionally caps each chunk at **8192 UTF-8 bytes**. Bytes are a
conservative application policy, not measured model tokens. Existing chunks may
contain 20000 code points; such a chunk can be valid for Stage 05A and rejected by
Stage 05B. Rejection never truncates, silently splits, or edits source text.
A provider input-limit rejection is a sanitized 422. Operators must deliberately
adjust chunk configuration and regenerate when necessary.

Responses must declare exactly `text-embedding-v4` (the documented response
identity; arbitrary aliases/suffixes are rejected). The data/object structure,
item count and integer indices are validated; indices restore input order and
cannot be boolean, duplicate, missing or outside the batch. Each vector has
exactly 1024 numeric, non-boolean values. NaN, infinity, float32 overflow, zero
vectors, and vectors underflowing to zero after float32 conversion are rejected.
The actual float32 values are stored without additional normalization. Equal
vector dimensions do not make different model spaces comparable.

`model_revision=app-v1` is an application-managed semantic version, not a claim
that the supplier guarantees immutable model weights. On a known model change,
change it and regenerate. The SHA-256 configuration fingerprint uses canonical
JSON of provider/model/revision/dimensions, region, supplier workspace, request
mode and preprocessing version. API keys, enabled state, timeouts, limits and
retry settings are excluded because they do not define vector semantics.

## Configuration and privacy

Embedding settings are lazy, frozen Pydantic Settings. They read the **process
environment only**, not backend/.env. Existing registration/PDF/chunk settings
retain their original behavior. Bad or absent embedding configuration does not
prevent application startup or health checks. Export settings through the
operator's approved process secret/environment mechanism; template entries alone
do not enable anything. Never commit a key.

All following names use `PAPERPILOT_EMBEDDING_`, except `DASHSCOPE_API_KEY`:

| Suffix | Default | Absolute limit / allowed values |
| --- | --- | --- |
| ENABLED | false | opt-in |
| PROVIDER | dashscope | dashscope only |
| MODEL | text-embedding-v4 | fixed |
| DIMENSIONS | 1024 | fixed |
| MODEL_REVISION | app-v1 | 1-64 safe identifier characters |
| REGION | cn-beijing | cn-beijing, cn-hongkong, ap-southeast-1 |
| PROVIDER_WORKSPACE_ID | empty | single lowercase DNS label, 1-63 characters |
| BATCH_SIZE | 10 | 1-10 |
| MAX_CHUNKS | 256 | 1-512 |
| MAX_INPUT_BYTES | 8192 | 1-8192 |
| MAX_TOTAL_INPUT_BYTES | 1048576 | 1-2097152; at least MAX_INPUT_BYTES |
| MAX_RESPONSE_BYTES | 1048576 | 1024-2097152 |
| REQUEST_TIMEOUT_SECONDS | 15 | >0 and <=30 |
| TOTAL_DEADLINE_SECONDS | 120 | >0 and <=180 |
| MAX_RETRIES | 0 | 0 or 1 |
| DASHSCOPE_API_KEY (no prefix) | empty | SecretStr; required for enabled POST |

The endpoint is constructed as
`https://{workspace}.{region}.maas.aliyuncs.com/compatible-mode/v1/embeddings`.
Only the three documented regions above are accepted. No arbitrary URL or user
headers are configurable. TLS verification remains on, redirects are disabled,
`trust_env=False` rejects implicit proxy routing, and compressed responses are
rejected after requesting identity encoding. The code never logs headers, paper
text, vectors, keys, raw upstream exceptions, or upstream response bodies.

**Enabling remote embeddings sends paper chunk text to the configured supplier.**
Do not enable automatic sending of unpublished papers or sensitive research
materials without appropriate authority and a suitable supplier data policy.
Supplier language support is not evidence of this project's retrieval quality.

A monotonic provider wait budget covers startup, HTTP batches, retries, reads
and cleanup. The synchronous service waits on a managed job, rather than calling
asyncio.run on its request thread: that function can wait for default-executor
shutdown after coroutine timeout. The owned loop uses one idempotent cancellation timer, shared with caller
interruption, and a post-validation clock check. It disables the inner coroutine
cancellation timer for managed calls so a second timeout cannot interrupt cleanup;
standalone coroutine calls keep their original timeout behavior. Each HTTP request has its own timeout.
These are application limits subject to scheduling/GIL behavior, not an OS-level
hard deadline. Retry is off by default;
when enabled, only 429, 408, 500/502/503/504 and transport/timeout failures receive
one additional attempt after 0.1 seconds. Auth failures, redirects, input errors
and malformed output are not retried. Retry-After is not allowed to extend work.
Two non-waiting generation slots bound each process, including snapshot,
publication and any provider drain after the caller times out. A two-owner lease
releases admission only after both the foreground and real provider resources
finish. Timed-out callers never enter publication, and late results are discarded.
Each admitted job owns one worker thread and one default executor with at most one
operation; overlapping submissions fail closed instead of entering a waiting
queue. At most two provider workers and two default-executor workers can be active.
Excess generation requests receive embedding_generation_busy (429), including
while previous timed-out jobs are still draining. There is no detached unlimited
executor, per-timeout slot release, or application job queue.

The worker requests task cancellation, lets HTTP stream/client context managers
close, cancels and awaits remaining tasks, shuts down async generators, closes its
owned loop and waits for the actual executor operation to end. That wait occurs
off the request thread while retaining the same slot. Executor-shutdown failure
cannot prove drain and therefore retains admission rather than falsely freeing it.
Caller interruption also requests cancellation and uses the same ownership rule.
Normal synchronous FastAPI client-disconnect behavior is unchanged; this is not
a new disconnect-notification mechanism.

Python cannot kill a running OS resolver call or force a cancellation-resistant
finalizer to finish. A permanently stuck operation retains its slot; two such
operations make generation fail closed until operational recovery. A C extension
holding the GIL, OS scheduling stalls, synchronous thread startup and graceful
process exit (which may await non-daemon/executor threads) have no hard wall-clock
guarantee. This change does not add forced thread/process termination or a new
application shutdown policy. This is not a distributed/global limit.
Database lock/statement limits remain the existing independent 5/15-second
transaction settings; the provider budget does not bound authentication, database
waits, publication or HTTP scheduling. It is not an end-to-end response SLA.

## Storage, migration and trust

`document_embedding_generations` has one row per document and records chunk and
embedding result UUIDs, model identity, semantic configuration and input SHA-256,
1024 dimensions, equal chunk/embedding counts, and generation time. A zero-chunk
success has a real generation with zero counts and makes no provider call.

`document_chunk_embeddings` has one primary key per chunk and binds
(chunk_id, document_id, chunk_result_version) to its actual chunk and
(document_id, chunk_result_version, embedding_result_version) to its generation.
Migration `20261203_0006` follows `20261203_0005` and introduces the required
unique chunk identity/version key. It does not rewrite migrations 0001-0005.
A document_id index supports bounded integrity checks; there is no HNSW/IVFFlat
index. PostgreSQL columns use schema-qualified **public.VECTOR(1024)** from
pgvector-python, with dimension/nonzero-norm checks. PostgreSQL never falls back
to JSON or TEXT.

Before an authorized real upgrade, an operator must separately install and enable
pgvector in trusted `public`, verify version/role compatibility, and ensure
untrusted roles cannot create objects there. The migration does not install,
upgrade or remove the extension. Its executable PostgreSQL DO block checks the
extension's catalog-owned vector type, its public schema, no PUBLIC CREATE
privilege, and the migration role's schema USAGE/CREATE. It fixes the local
search_path to public,pg_catalog, and qualifies vector type/functions. It does
not audit every independently granted role; trusted-role administration remains
an explicit deployment prerequisite. Missing/wrong extension/schema/permissions
fail instead of substituting a storage type. Offline SQL contains the same
precheck block; compiling it is not executing or validating it on PostgreSQL.

SQLite uses an explicit JSON test adapter with the same Python float32 validator
and a dimension check. Its unique parent index avoids rebuilding a referenced
chunk table; foreign_keys stays ON through upgrade/downgrade/re-upgrade. SQLite
cannot establish native vector storage, SQL vector functions, PostgreSQL catalog
checks, or row-lock semantics. Direct untyped SQLite SQL can bypass Python's
finite/nonzero checks; that is not a production storage path.

Downgrade removes embedding children, generations, document index and the newly
added chunk key. It retains users, workspaces, documents, pages, chunks and
cleanup tasks, and leaves the shared extension intact. Re-upgrade yields no
embeddings until an authorized POST regenerates them.

## API, source consistency and transactions

`POST /api/v1/workspaces/{workspace_id}/documents/{document_id}/embeddings`
requires RESOURCE_UPDATE (Owner/Admin/Editor). Body is absent, null or `{}`;
extra fields are 422. No client controls provider/model/URL/key/dimensions.

`GET` at the same path requires RESOURCE_READ (all four roles). It never calls or
constructs a provider and never returns raw vectors. Both routes use the existing
JWT/active-account checks and workspace/document isolation (nonmembers and wrong
ownership are 404). POST/GET materialize only safe metadata:

```json
{
  "document_id": "00000000-0000-0000-0000-000000000001",
  "status": "current",
  "chunk_result_version": "00000000-0000-0000-0000-000000000002",
  "embedding_result_version": "00000000-0000-0000-0000-000000000003",
  "provider": "dashscope",
  "model": "text-embedding-v4",
  "dimensions": 1024,
  "chunk_count": 3,
  "embedding_count": 3,
  "generated_at": "2026-12-03T12:00:00Z",
  "reused": false,
  "generation_enabled": true,
  "usable_for_configured_space": true
}
```

GET states are document_pending/processing/failed, chunk_missing, chunk_stale,
not_generated, empty, current, stale, or configuration_unavailable. An existing
invalid result is stale, including partial deletion. Absent metadata fields are
null. `reused` is null on GET. Disabled POST is 503; GET can still report current
metadata when the configured semantic space is unchanged and enabled=false.
`usable_for_configured_space` describes source/space consistency, not transport
availability or permission to make new external calls. Invalid configuration
returns safe stored metadata with configuration_unavailable and usable=false.

A transaction locks User -> Workspace -> Member -> Document and reuses the
Stage 05A source validation functions. It checks complete current chunks and
bounds counts/lengths before incremental text materialization. Each text also
must equal its trusted page slice, with contiguous ordinal and matching version.
The snapshot fingerprint binds exact chunk IDs, ordinals, page offsets, text
hashes, source digest and chunk result version. Provider processing runs only
after closing the session and releasing its connection. Final publication locks
again, rechecks identity/membership/source/chunks/config/current result version,
and atomically deletes the old generation and inserts every new child. Any
failed batch publishes nothing. A compatible winner is reused; an incompatible
new version fences out late work. Failures before commit roll back, preserving
old results. A commit acknowledgement failure returns 503 and performs no blind
compensating deletion; a subsequent POST resolves actual state idempotently.

Chunk rebuild explicitly deletes its dependent embedding generation within the
same transaction before changing the chunk version, including empty generations.
Document/workspace/chunk-generation deletion cascades. Reparsing/page deletion
cascades children and invalidates trusted-source/completeness checks even if
old generation metadata remains. Metadata existence alone never proves validity.

Concurrent generators may perform duplicate billable upstream work before one
wins publication. Database idempotency is not supplier billing idempotency.
Readers use the existing workspace lock and can limit per-workspace throughput.
No distributed lease, background processing state, or failure task table exists.

| Fixed error | HTTP |
| --- | ---: |
| embedding_configuration_unavailable | 503 |
| embedding_input_limit_exceeded | 413 |
| embedding_provider_input_rejected | 422 |
| embedding_provider_invalid_response | 502 |
| embedding_provider_unavailable | 503 |
| embedding_provider_rate_limited / embedding_generation_busy | 429 |
| embedding_provider_timeout | 504 |
| embedding_source_expired / embedding_version_conflict / embedding_chunk_not_generated | 409 |
| embedding_chunk_source_pending/processing/failed/invalid | 409 |
| embedding_chunk_resource_limit | 413 |
| embedding_chunk_configuration_unavailable / embedding_commit_unknown | 503 |

Inherited 401/403/404, invalid-input 422 and sanitized internal/database failures
retain ProtectedRoute behavior. Errors disclose no supplier body, HTTP request,
API key, internal parse run, storage key, private deployment identity or text.

## Validation boundary and Stage 05C contract

Historical scope: this section records Stage 05B's original offline implementation
boundary. Its "No retrieval API is implemented here" refers to Stage 05B. Current
retrieval and its separate validation limits are documented in
[Stage 05C semantic search](semantic-search.md); later Stage 05B acceptance is
summarized in the README's current status table.

Pinned additions are pgvector==0.4.2 and numpy==2.4.0 in an isolated Python 3.11.6
environment; existing httpx==0.28.1, SQLAlchemy==2.1.8 and psycopg==3.3.9 remain.
No OpenAI SDK or ML framework is introduced. Official pgvector 0.8.2 documents
Postgres 13+ support (which includes 17); 0.8.2 is a compatibility reference, not
an installed or validated extension or a claim to be the latest version.

Offline tests exercise mock HTTP, pure validation, real authenticated ASGI with
memory SQLite, SQLite migration/FK/rollback behavior, PostgreSQL DDL/offline SQL,
controlled interleavings and injected failures. Original-function regression and
historical frontend evidence are reported separately. They do not establish
native PostgreSQL/pgvector behavior, real supplier credentials, model quality,
throughput, latency, billing, native locking/concurrency, TLS deployment or a
production integration. The old native PostgreSQL three-table/revision-0001
allowlist is unchanged and still rejects the new tables and revision.

Stage 05C must lock/check the same source, chunk completeness, generation counts,
and semantic fingerprint before consuming vectors; it must never join all stored
rows indiscriminately or compare different model spaces. No retrieval API is
implemented here.

Official references (verified during development):

- [Compatible API](https://www.alibabacloud.com/help/en/model-studio/embedding-interfaces-compatible-with-openai)
- [Synchronous API and regional endpoints](https://www.alibabacloud.com/help/en/model-studio/text-embedding-synchronous-api)
- [pgvector 0.8.2](https://github.com/pgvector/pgvector/tree/v0.8.2)
- [pgvector-python 0.4.2](https://github.com/pgvector/pgvector-python/tree/v0.4.2)
