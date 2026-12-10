# PaperPilot ResearchOps Architecture

## Stage 07C-1 admission boundary

PostgreSQL owns invitation redemption, demo qualifications, fixed-window rate buckets, user/day and global/day/lifetime counters, persistent model gates and the attempt ledger. Short transactions serialize admission before any provider invocation; the external await holds no database transaction. A committed possibly-sent attempt cannot be refunded on ambiguity. QA reserves both stages before the first attempt. Existing JWT, Workspace RBAC, bounded retrieval, citation revalidation and private storage remain authoritative. See [accounting, schema and operational contracts](production-admission.md) / [中文](production-admission-zh.md).

`manage.py` selects an explicit environment mode consistently for every operation and takes a cross-process OS lock by canonical checkout/project. Restore verifies immutable snapshots and archive contents before pausing writers, repeats empty-target checks after pausing, migrates to head, and leaves model gates disabled for external budget reconciliation.

The restore transaction boundary is backed by a host-owned, atomically written/fsynced recovery record outside both restored volumes, bound to the canonical deployment/project identity and read-only in runtime. `restoring`/`failed` block bootstrap, business HTTP, enable and send; only complete revision/row/file/closed-gate verification writes `verified`. Explicit host reconciliation then releases the additional account/model-admission hold without enabling any DB gate. A single parsed namespace supplies both the cross-mode OS lock and actual Compose project. This does not make PostgreSQL and PDF storage atomic or introduce a distributed recovery platform.

## Stage 05C bounded retrieval

Stage 05C-1 received CONDITIONAL PASS in independent review. Stage 05C-2R
addresses its three P2 and two P3 findings; independent re-review is pending.

The authenticated search router enforces a streamed 16 KiB body limit before
JSON parsing and uses strict public request/response schemas. The service checks
RESOURCE_READ and scoped counts under User → Workspace → Member → sorted Document
locks, reuses full Stage 05B source/chunk/embedding validation and records only
bounded IDs, result versions and input fingerprints. Sessions/connections close
before the singleton query embedding runs through the shared bounded provider
runtime and its two-owner admission lease.

Before full source validation in each transaction, a scoped database aggregate
of actual DocumentPage row count and sum(length(text)) caps cumulative source
work at 4096 pages and 8,000,000 Unicode code points. This includes stale sources
and documents with no embedding generation; no page text is fetched to count it.
Declared parse metadata alone cannot bypass this preflight. Existing per-document
count/lineage/fingerprint/slice checks still run for scopes within the budget.
Overflow is fixed search_scope_limit (413), without silent scope truncation.

The final short transaction repeats authorization and source checks, fences scope
and semantic configuration changes, then executes a Workspace-bound native
pgvector cosine-distance statement restricted to exact document/version tuples.
SQL orders and limits before response materialization. No production Python
ranking fallback exists. Traceable excerpts have exact code-point offsets and
strict UTF-8/serialized response bounds. Errors use ProtectedRoute redaction and
no-store responses. No new table, migration, query persistence or ANN index exists.
See [semantic search](semantic-search.md) for all limits and error codes.

Current evidence is offline ASGI/SQLite/Fake Provider/MockTransport and production
SQL compilation. Native search execution/locking, real query embedding, retrieval
quality, performance and deployment require future explicit acceptance. Stage
05B's historical native and real-document-embedding evidence is separate.

Search-level interruption tests exercise the real provider worker and two-owner
lease, with no final transaction after foreground interruption. The synchronous
HTTP route has no disconnect-to-worker cancellation mechanism: an ASGI disconnect
available after body parsing need not be consumed while the sync handler runs.
Started work remains bounded by the existing provider deadline/admission rules;
no immediate disconnect cancellation or OS hard deadline is promised.

## Stage 02C status: local database infrastructure complete

Stage 01 completed the frontend/backend foundation. Stage 02A established synchronous PostgreSQL connectivity, Settings, session lifecycle management, and readiness. Stage 02B added User, Workspace, and WorkspaceMember ORM definitions. Stage 02C completed Alembic configuration and initial revision 20261120_0001 and recorded an approved local migration and isolated rehearsal. Stage 03A added registration, Stage 03B added login, Stage 03C-1 added identity/RBAC, and Stage 03C-2 added production Workspace CRUD. Stage 03C-3 adds member list/add/role-change/remove APIs using that same schema. Stages 03C-2/3 do not inspect or mutate the actual PostgreSQL environment. Ownership transfer, invitations/acceptance, mailbox verification and PDF/resource isolation remain future work.

## Runtime topology

```text
Browser (localhost:3000)
  |
  | GET /api/v1/health
  | Origin: http://localhost:3000
  v
Next.js 16 application                FastAPI application
frontend/                             backend/app/
  - App Router                          - versioned /api/v1 routes
  - React client status widget          - explicit CORS allowlist
  - NEXT_PUBLIC_API_BASE_URL            - typed health response
          |                                      ^
          +----------- HTTP :8000 ---------------+
                                                 |
                                      GET /api/v1/ready
                                      SELECT 1 via SQLAlchemy
                                                 |
                                                 v
                                  PostgreSQL 17 (127.0.0.1:5432)
                                  database: paperpilot_dev
```

The homepage is mostly a React Server Component. Only the health-status widget is a Client Component because it needs browser lifecycle state and a cross-origin HTTP request.

## Repository boundaries

- `frontend/` owns the browser application, presentation, and public runtime configuration.
- `backend/app/` owns HTTP APIs and application behavior.
- `backend/app/core/config.py` validates separate database and JWT settings and builds a safe SQLAlchemy URL.
- `backend/app/db/session.py` owns the synchronous engine, connection pool, session factory, and connectivity check.
- `backend/app/db/base.py` owns the shared declarative metadata and UUID/timestamp mixins.
- `backend/app/models/` owns identity, workspace ownership, and collaborator mappings.
- `backend/app/api/v1/auth.py` owns the registration route and its validation/dependency error boundaries.
- `backend/app/api/v1/login.py` owns the login and current-account routes and their separate error boundary.
- `backend/app/api/dependencies.py` provides verified JWT subjects, current identities, and workspace permission dependencies.
- `backend/app/api/protected_route.py` translates service errors into safe HTTP responses on opted-in routers.
- `backend/app/schemas/auth.py` defines shared email validation, authentication input, token output, and the public user response.
- `backend/app/core/security.py` owns password policy and reusable Argon2id hashing/verification primitives.
- `backend/app/core/token.py` issues and verifies fixed-policy JWT access tokens.
- `backend/app/core/authorization.py` owns the explicit role matrix and member-management policy.
- `backend/app/services/registration.py` owns user creation, commit/rollback, and precise duplicate classification.
- `backend/app/services/authentication.py` looks up stored users and verifies credentials through read-only queries.
- `backend/app/services/workspace_access.py` resolves account and workspace access through a caller-owned Session.
- `backend/alembic.ini` and `backend/alembic/` own migration configuration, the environment, the revision template, and immutable schema history.
- `backend/tests/` owns API, model, configuration, and offline migration checks.
- `docs/` records architecture decisions that apply across both runtimes.

The Python virtual environment and Node.js dependencies remain local build artifacts and are excluded from Git.

## API contract

`GET /api/v1/health` is a liveness check that does not depend on PostgreSQL:

```json
{
  "status": "ok",
  "service": "paperpilot-api",
  "version": "0.1.0"
}
```

`GET /api/v1/ready` executes `SELECT 1` against PostgreSQL. It returns HTTP 200 with `{"status":"ok","database":"ready"}` when the database is available, or HTTP 503 with a generic message otherwise. Database exceptions and connection URLs are not exposed through the API.

The `/api/v1` prefix creates room for future non-breaking additions and an explicit migration path for breaking API changes.

### Stage 03A registration contract

`POST /api/v1/auth/register` accepts JSON email/password and returns 201 with only id, normalized email, is_active, created_at, and updated_at. A synthetic request/response example is in the README. It does not return passwords/hashes, tokens, cookies, or internal exception details. Registration does not establish a login session or verify mailbox ownership.

Error responses contain a generic detail: 409 for the recognized email unique-index conflict, 422 for invalid input, 503 for unavailable database/configuration, and 500 for unexpected internal failures. A registration-specific APIRoute wrapper sanitizes RequestValidationError before FastAPI can serialize input, ctx, or exception messages. An outer route boundary also covers dependency cleanup outside the inner handler; function-scoped Session cleanup occurs before the response. Errors are handled without recording raw exceptions. Health/readiness behavior is retained, and CORS adds POST to GET while preserving the Origin allowlist and disabled credentials.

Email input must be a string: trim surrounding whitespace, validate using EmailStr/email-validator without DNS checks, then lowercase and enforce ASCII plus the 320-character storage limit. The library's stricter syntax/length rules still apply. Both input and normalized output must be ASCII; display-name addresses and internationalized email are rejected in V1. Plus tags and dots remain intact. No provider-specific comparison rule is introduced; the database lower(email) index remains authoritative.

Passwords contain 15 through 128 Unicode code points and at most 1024 UTF-8 bytes. No trimming, case conversion, or composition rules are applied. With valid Unicode the 128-code-point cap is already stricter than the byte cap; both checks are retained. Invalid Unicode and non-string values are rejected before hashing. Request password fields use SecretStr and are excluded from repr. pwdlib[argon2] 0.4.2 uses PasswordHash.recommended() and Argon2id with library-managed random salt; email-validator is pinned at 2.4.0. No custom hash or encryption is implemented. The stored hash fits String(255), and the response schema has an explicit public field allowlist.

The synchronous route reuses get_db_session. The service hashes the validated password, adds the existing User model, flushes server-generated values, constructs the public response, and commits. Constructing the response before commit allows validation failures to roll back. Other failures attempt rollback; the existing dependency always attempts close. SQLAlchemy engine parameters are hidden, and application code does not log passwords, hashes, request bodies, or raw driver errors. External logging/APM must retain equivalent redaction.

There is no uniqueness prequery: concurrent insertion is arbitrated by uq_users_email_lower. PostgreSQL mapping requires both SQLSTATE 23505 and the exact diagnostic index name; SQLite tests recognize only its specific unique-index error code and message. Other integrity/programming errors produce 500, not 409. Database connection errors produce 503, including dependency setup failures. A network failure during commit can make the result uncertain; rollback cannot undo an already acknowledged server commit, so a later client retry may encounter 409. Registration idempotency, account recovery, and rate limiting are future work.

### Registration test safety

New tests use only an isolated SQLite in-memory Engine with foreign keys and dependency_overrides. Sessions and Engines are released, and PostgreSQL connection attempts are blocked in the API tests. Tests cover real Argon2id, input/response secrecy, real SQLite rollback, and simulated PostgreSQL diagnostics. They do not prove PostgreSQL two-connection race behavior. The existing real PostgreSQL integration test remains SELECT 1 only.

paperpilot_auth_test is a reserved future database name, not a created or configured database. No new PostgreSQL registration write test is enabled. Future write testing requires explicit approval, a separate database, an opt-in such as PAPERPILOT_AUTH_PG_TESTS=1, actual identity/schema/revision checks, and rejection of paperpilot_dev and paperpilot_migration_test. An outer Connection transaction with SAVEPOINT isolation (for example Session join_transaction_mode="create_savepoint") must allow service-level commit to be undone by the outer rollback. Concurrent two-connection behavior needs a separately approved test design. No schema change or migration belongs to Stage 03A.

### Stage 03B login and current-account contract

`POST /api/v1/auth/login` accepts JSON with `email` and `password`. It reuses registration's ASCII normalization and queries users through `lower(email)`, matching the existing unique expression index. Login accepts a nonempty string up to 1024 UTF-8 bytes, preserves every character, and verifies it against the stored Argon2id hash. A precomputed Argon2id hash supplies the same verification operation for unknown or disabled users. Database access and hash parameters can still cause timing differences.

Successful login returns HTTP 200 with `access_token`, `token_type` (`bearer`), and `expires_in` (`900`). PyJWT 2.15.1 signs with HS256 and a 32-byte key. Verification uses a fixed algorithm allowlist, issuer `paperpilot-researchops`, and exact audience `paperpilot-api`. Signed `sub`, `iat`, `nbf`, `exp`, `iss`, `aud`, and `token_type` are required. The subject must parse as a UUID, type must be `access`, and the integer timestamps must be in order and observe the 900-second lifetime. The issued claims contain account identity and token metadata. Passwords, hashes and credentials stay outside the token.

`GET /api/v1/auth/me` receives `Authorization: Bearer <ACCESS_TOKEN>`. A dependency verifies the JWT before opening a database Session. The service loads the current database record by `sub` and checks `is_active`, so disabling or removing the user rejects an existing token. A successful response contains only `id`, `email`, `is_active`, `created_at`, and `updated_at`. Both successful responses set `Cache-Control: no-store`.

Bad credentials return 401 with `Invalid credentials`. Unusable tokens, including tokens for disabled or missing users, return 401 with `Invalid access token`. Both responses add `WWW-Authenticate: Bearer`. Invalid login input returns 422 with `Invalid login input`. Missing or invalid signing configuration returns 503 with `Authentication is unavailable`; database connectivity failures return 503 with `Database is unavailable`. Unexpected failures, including internal parser errors and Session cleanup failures, return a generic 500 before headers are sent. Logs contain fixed messages without raw exceptions, passwords, complete tokens, or SQL parameters.

The routes use a distinct authentication request boundary and share FastAPI body-error recognition and database outage classification with registration. Login copies the ID, active flag and password hash from a single read, then closes the Session before Argon2 verification or token issuance. Account state can change between that read and issuance. `/me` checks the current account on every request, requires one unambiguous `Authorization` header, and builds the public response within its own read-only Session. Both endpoints finish cleanup before returning success. On failure the Session attempts rollback and close, with invalidation as a fallback if close fails. Cleanup errors are logged with fixed messages and the primary rejection or database error is preserved. Invalidation is a best-effort fallback. Registration retains its separate write transaction and post-commit cleanup behavior.

### Stage 03B verification and deployment boundaries

Authentication API tests use synthetic accounts, an isolated in-memory SQLite database, and HTTPX's ASGI transport. They block PostgreSQL connection attempts and use an independent test key. Tests cover real Argon2id verification, signed JWT validation, a full register-login-current-account flow, and error simulations. JWT unit tests construct expired or future claims without sleeping. PostgreSQL authentication with a prepared test user needs a separately authorized verification.

Initial Stage 03B verification passed 240 non-integration tests, including 77 new authentication tests. The first security-fix regression passed 257 non-integration tests. The existing PostgreSQL `SELECT 1` test was excluded from both runs. `pip check` passed in both runs.

Refresh tokens, OAuth, logout revocation, mailbox verification, password recovery, workspace authorization, and tenant isolation are separate features. Before public deployment, configure HTTPS, request size limits, rate limits, Argon2 concurrency limits, and redaction in SQLAlchemy pool logs and at the proxy and APM layers. Use separately generated keys per environment and document key rotation and incident response. Replacing the current key invalidates tokens signed by the previous key after the new configuration is loaded.

Stage 03C-4C resolves the reproduced stored-hash parameter errors for zero memory, time and parallelism through the existing dummy-hash rejection path. Allocation/runtime failures still produce 500. Bounding arbitrary stored-hash work factors remains deployment work; this is not a resource-limit implementation.

### Stage 03C-1 workspace authorization

Authentication establishes the current account. `TokenSubject` validates a single Bearer credential and extracts the signed UUID. `CurrentIdentity` additionally queries the active account and returns an immutable `AuthenticatedIdentity` containing only `user_id`. `/me` shares the token dependency and checks the active account while building the public profile.

Authorization grants a specific operation for one workspace. `workspace_permission(Permission.WORKSPACE_READ)` can protect a route on `APIRouter(route_class=ProtectedRoute)` with a `workspace_id` path parameter. The dependency checks the current account and workspace within the same read Session, finishes cleanup, and returns an immutable `WorkspaceAccessContext` with `workspace_id`, `owner_id`, `user_id` and `effective_role`. The required permission is selected by the route. The subject comes from the verified Token, and a membership is selected by both workspace and user ID. Ownership uses `Workspace.owner_id` before membership lookup, including when the owner also has a membership row. Unknown membership roles fail closed. Contexts are server-side values with request or transaction scope. Role checks read the database on each request.

| Permission | Owner | Admin | Editor | Viewer |
| --- | --- | --- | --- | --- |
| `workspace:read`, `resource:read`, `member:read` | Yes | Yes | Yes | Yes |
| `resource:create`, `resource:update` | Yes | Yes | Yes | — |
| `workspace:update`, `resource:delete`, `member:manage_basic` | Yes | Yes | — | — |
| `workspace:delete`, `workspace:transfer`, `member:manage_admin` | Yes | — | — | — |

`can_manage_member` checks the actual target ID, the stored role and proposed role. Owners may manage admin, editor and viewer members. Admins may add, update or remove editor and viewer members, with both roles required to satisfy the policy. The predicate rejects operations targeting the owner or the acting user, and rejects `owner` or unrecognized values as either ordinary member role. A missing role represents an absent membership or a removal, according to the operation. The caller must look up actual stored roles when using this policy. Resource and transfer permissions provide future policy entries. Workspace CRUD, membership writes, ownership transfer, and PDF isolation are outside this stage.

`ProtectedRoute` supplies route-scoped, non-cacheable responses. Invalid authentication returns 401 with `WWW-Authenticate: Bearer`. An absent workspace and an inaccessible workspace both return 404 with `Workspace not found`. A user who has workspace access but lacks the operation permission receives 403. Database outages return 503, and unexpected failures return a sanitized 500. An authorization result is returned only after successful cleanup. An already determined rejection survives a cleanup fault under the existing read-session rules. Registration retains its own write-transaction and error handling.

For written changes, `require_workspace_permission(session, subject, workspace_id, permission)` checks the active account and current authorization using the supplied business transaction. Pass the verified `TokenSubject`; the caller owns Session lifetime and commit. Authorization queries suppress autoflush. A standalone read dependency gives a point-in-time result, and account, ownership and membership can change afterward. Future writers must recheck within their business transaction and choose locking or conditional writes appropriate to the mutation. Stage 03C-1 provides neither transaction-level revocation guarantees nor workspace-scoped conditions for future resource queries.

Tests run permission and member-policy checks in Python and exercise authorization through a separate FastAPI app, in-memory SQLite and synthetic JWTs. They cover cross-workspace role differences, immediate role changes on subsequent requests, input spoofing, fail-closed role handling and Session errors. Stage 03C-1 passed 389 non-integration tests, including 132 new cases. The existing PostgreSQL integration test was excluded, and the authentication fixture blocks PostgreSQL connections. Native PostgreSQL transaction and cross-user concurrency tests require separate authorization.

### Stage 03C-2 production Workspace APIs

`backend/app/api/v1/workspaces.py` registers five production operations through a small ProtectedRoute subclass. `TokenSubject` verifies the credential; the service rechecks the active account and authorization rather than trusting client user IDs, JWT roles or a previous read dependency. The existing role matrix is unchanged.

| Endpoint | Authorization | Response |
| --- | --- | --- |
| POST `/api/v1/workspaces` | Active account; server assigns ownership | 201 WorkspaceResponse |
| GET `/api/v1/workspaces` | Active account; SQL-filtered owner/valid memberships | 200 WorkspaceListResponse |
| GET `/api/v1/workspaces/{workspace_id}` | workspace:read | 200 WorkspaceResponse |
| PATCH `/api/v1/workspaces/{workspace_id}` | workspace:update; owner/admin | 200 WorkspaceResponse |
| DELETE `/api/v1/workspaces/{workspace_id}` | workspace:delete; owner only | 204, empty body |

Create/update accept exactly one required strict string field `name`, length 1–150. Unicode whitespace-only strings, NUL, malformed Unicode, unknown fields and empty PATCH bodies are rejected. Valid whitespace around a nonblank name is preserved. Output is constructed from an explicit whitelist: id, name, owner_id, created_at, updated_at, effective_role. No ORM entity, password/hash, member profile or credential is serialized. Creating a workspace does not insert an owner membership.

Scoped reads outer-join only the caller's membership and filter ownership OR admin/editor/viewer in SQL. The composite membership key prevents duplicate joins; owner role takes precedence. Details also apply the scope predicate to their data query, after the shared permission check. Lists default to limit=20/offset=0, require limit 1–100 and offset 0–9223372036854775807 (2**63-1), sort ascending by created_at/id, and count only the same scoped query. The route and response schema share MAX_OFFSET. Invalid offsets receive a redacted 422 before a database Session or SQL query is started. Count and page statements are not a frozen pagination snapshot under concurrent changes. Reads are point-in-time checks, not transaction-level revocation guarantees.

Errors preserve the existing 401/403/404/422/503/500 policy. Inaccessible and missing spaces have the same 404 body. Workspace input/internal errors use fixed details. All protected responses carry no-store; the shared boundary now also covers method-not-allowed while preserving HTTPException headers such as Allow. CORS adds PATCH/DELETE to GET/POST without changing origins or enabling credentials.

### Workspace writes and the PostgreSQL locking protocol

`backend/app/db/workspace_session.py` exclusively owns each Workspace write Session, begin, commit, rollback and close. It is separate from registration, never uses REGISTRATION_COMMITTED and does not change auth_read_session. PostgreSQL connections explicitly request READ COMMITTED before the first statement and apply SET LOCAL lock_timeout='5s' and statement_timeout='15s'. Connection options reset on return to the pool. SQLite ignores the row-lock clauses and cannot validate this concurrency protocol.

The service locks the actor's User row FOR SHARE, then checks active status. PATCH/DELETE lock the Workspace row FOR UPDATE, then the actor's existing membership row FOR UPDATE, then call require_workspace_permission with that same Session. Scalar authorization queries read persisted values without autoflush/identity-map shortcuts. POST locks/rechecks the account and creates a workspace owned by that verified UUID. Pending business changes must be explicitly flushed before any authorization that is intended to observe them.

The intended serialization points are:

- If disable/remove/downgrade/transfer commits before the relevant lock is acquired, the subsequent READ COMMITTED authorization must observe it and deny as appropriate.
- If this writer acquires its locks first, an account UPDATE/DELETE, Workspace ownership UPDATE/DELETE, or existing membership UPDATE/DELETE needs a conflicting lock and must wait for this writer's transaction to finish. This orders the operations; it is not retroactive cancellation of an already authorized transaction.
- Concurrent Workspace mutations serialize on the Workspace row. Missing memberships do not receive a gap lock: a denied nonmember transaction performs no write. Ownership is read while the Workspace lock is held.

Future member-management, transfer and multi-entity transactions must use a shared order: all required User rows in UUID order, then all Workspace rows in UUID order, then membership rows in user UUID order. Lock actor/target users before Workspace; never lock a member then wait for its Workspace, or upgrade a User lock after acquiring Workspace. Account-management code touching workspaces must follow the same protocol. A writer holding a member lock and then requesting Workspace can deadlock with Workspace deletion/cascade; mixed orders are forbidden. Deadlock, serialization and timeout errors are not automatically retried. The lock/statement timeouts bound individual PostgreSQL waits, not the whole HTTP request duration.

These are implemented PostgreSQL-compatible statements and protocol assumptions, not native execution evidence. Real two-connection tests must separately verify account disable, downgrade/removal, transfer, concurrent deletion, waits, deadlocks and commit acknowledgement loss in an explicitly approved isolated database. No PostgreSQL connection was made for Stage 03C-2 development.

### Workspace commit and cleanup outcomes

Writes flush/refresh data and validate a public DTO before commit. The transaction manager performs an explicit final flush before entering the commit phase. Operation or explicit flush failures occur before commit is called, attempt rollback, and retain the original redacted error classification. This includes database-confirmed DML/constraint rejection before commit. Only a normal return from commit acknowledges success and permits 201/200/204. Post-acknowledgement cleanup faults log only fixed warnings and retain the actual success result. Rollback/close failures never replace a primary rejection or UNKNOWN result. Close falls back to Session.invalidate, then retained Connection.invalidate/close with no unbounded retries. The application cannot force physical release if every underlying driver cleanup operation is broken; this terminal condition needs operational intervention.

Once Session.commit() starts, any ordinary exception is conservatively COMMIT UNKNOWN, reported as a redacted 503 with `Workspace commit outcome is unknown; reconcile before retrying`. This manager does not collect reliable evidence identifying a rejection from the main physical commit. IntegrityError, OperationalError or SQLSTATE 40001/40P01 alone cannot supply that evidence: an after_commit callback may raise the same error after data is durable. A before_commit callback can also add pending changes that fail in commit's implicit flush; that non-applied outcome is still UNKNOWN to this manager. Classification uses the manager's own pre-commit/commit control flow, not SQLAlchemy private attributes, Session.is_active, in_transaction() or connection closure as proof of physical outcome.

The original UNKNOWN exception context is discarded. No automatic retry or claim of successful rollback is made: a server commit may already have happened, and rollback cannot undo it. If commit returned normally, later Session.close failure preserves acknowledged success. Tests distinguish actual database state from what the application can prove by querying a separate Session after each fault. Clients must reconcile the current state before retrying POST/PATCH/DELETE; names are not unique, and no idempotency-key facility is claimed.

### Workspace test and deletion boundaries

The shared auth fixture now explicitly enables SQLite foreign keys. New Workspace fixtures use a unique SQLite shared-memory URI and independent keeper connection, so invalidating the single pooled connection does not erase the database and conceal cleanup/commit outcomes. They retain one pooled connection, enable foreign keys on every checkout-created connection, and assert no checked-out connections at teardown. Real PostgreSQL calls are blocked and synthetic credentials are used.

Tests exercise the production ASGI app, six isolated users, role filtering, pagination, invalid inputs, downgraded/removed/deleted users, error redaction, acknowledged/unknown/rejected commits, rollback and multiple cleanup failures. Offline PostgreSQL compilation checks the actual lock statement order and mocks inspect transaction options; neither proves native row-lock behavior. Existing authentication/RBAC tests are retained.

Deletion relies on the existing WorkspaceMember CASCADE foreign keys and never deletes User records. SQLite tests assert memberships disappear, users and other spaces remain, failure rolls data back, and 204 has no body. Future PDF/experiment tables and external object storage require a separately designed transactional relationship, deletion/retention policy and recoverable external cleanup (for example a reviewed durable cleanup workflow); current Workspace deletion is not proof of future file deletion consistency. No member-writing, ownership-transfer, PDF, RAG, Agent or deployment features are introduced here.

The initial 2026-11-25 development baseline was 566 non-integration cases with one integration case deselected. The first independent review then reproduced commit-classification and offset-overflow failures. On 2026-11-26, 42 new targeted regression cases ran against the original implementation: 25 failed and 17 passed. The implementation fix made all 42 pass; three additional cases cover database rejection combined with rollback/close failures, for 45 added cases in this repair.

Final Python 3.11.6 results are 36 commit-focused cases, 9 offset cases, 89 transaction cases, 78 CRUD cases, 55 isolation cases, 311 existing authentication/RBAC cases, and 611 non-integration cases overall with one integration case deselected. Final commands, pip check and git diff --check exited 0, with no final failures or skips. New after_commit tests exercise POST/PATCH/DELETE with IntegrityError, OperationalError carrying 40001/40P01, and RuntimeError, with and without cleanup faults. They record the callback phase and the same exception propagating from the real Session.commit(), assert one commit/one HTTP response, and independently verify durable data. SQLite-only triggers provide actual pre-commit database rejection; offset tests verify 0, 1, the int64 maximum and invalid inputs without opening a database Session.

Test processes block real .env reads and Psycopg connections. No real PostgreSQL network interruption, row-lock contention, concurrency, migration or Workspace writes were exercised. SQLite fault injection and offline compilation are not native PostgreSQL evidence. These repairs subsequently passed the second independent Stage 03C-2 review and were merged; native concurrency acceptance remains outstanding.

### Stage 03C-3 production membership management

Four production operations are added under `/api/v1/workspaces/{workspace_id}/members`: GET list (200), POST add (201), PATCH `/{user_id}` (200), and DELETE `/{user_id}` (204, empty body). They use TokenSubject and a small WorkspaceRoute subclass, preserving strict JWT/current-account checks, no-store, 405 Allow, redacted errors, and the existing UNKNOWN 503. No separate authentication, role matrix, Engine or commit-classification mechanism is introduced.

POST requires exactly user_id UUID and role; PATCH requires exactly role. Only admin/editor/viewer literals are accepted; unknown fields, malformed UUIDs/roles and empty PATCH return fixed 422 `Invalid member input`. Public MemberResponse is exactly user_id, role, joined_at. Email, hashes and account internals are never serialized. The Owner appears as one virtual owner entry with joined_at=null, derived solely from Workspace.owner_id. Redundant owner membership rows and invalid stored roles are excluded from the ordinary member branch. The API never inserts an owner membership.

| Actor | List | Add | Change existing roles | Remove |
| --- | --- | --- | --- | --- |
| Owner | Yes | admin/editor/viewer | Between all three ordinary roles | All ordinary roles |
| Admin | Yes | editor/viewer | editor/viewer only, checking both old/new values | editor/viewer only |
| Editor/Viewer | Yes | No | No | No |
| Nonmember | 404 | 404 | 404 | 404 |

All member writes reject the real Owner and the actor's own UUID, including same-role requests. An authorized same-role PATCH returns 200 without UPDATE and retains joined_at; repeat DELETE returns member 404. Direct addition targets an already registered, active account. Inactive existing members may still be changed or removed by a qualified manager. No invitation confirmation, user search, account creation, leave or ownership transfer is implemented; direct addition is a separate product choice from invitation acceptance.

List authorization requires member:read. The SQL reuses the existing scoped Workspace query in both count and page, UNION ALLs one virtual owner with valid ordinary members, excludes owner duplicates and sorts owner first, then joined_at/user_id. Pagination defaults to 20/0, limit is 1–100 and offset 0–2**63-1. Total includes the virtual owner and cannot count other workspaces. Count/page remain separate point-in-time reads; concurrent pagination is not a frozen snapshot. The historical OpenAPI response-maximum floating-point representation P3 remains open; actual request and Pydantic bounds are exact.

A read-only preliminary management check prevents unauthorized target-account lookups and locks. Missing/inaccessible workspaces remain indistinguishable 404s; insufficient privileges return 403 before target account status is examined. Authorized managers see fixed member 404 for absent/inactive add targets or missing member targets. Duplicate addition is 409 only if the manager can manage both the existing and requested role; an Admin targeting another Admin still receives 403. No raw database diagnostic or target email is exposed.

The shared `lock_active_accounts` and `lock_workspace_permission` functions were extracted into workspace_access; existing CRUD retains its one-user lock semantics. Member writers acquire all participating User FOR SHARE rows in UUID order, then Workspace FOR UPDATE, then actor/target membership FOR UPDATE rows in user UUID order. Only after these locks are acquired does the service re-read the active actor, authoritative owner and actor role. It reads the target's actual role using a scalar row query, evaluates can_manage_member with both role values, and performs a workspace/user/old-role-scoped mutation in the same transaction. The preliminary context is never the write authority. No target User lock is acquired after Workspace, no role cache/identity-map shortcut is used, and the helpers neither commit nor close their caller's Session.

Absent memberships have no row/gap lock. Cooperative writers serialize on Workspace; the existing composite PK is the final uniqueness guard. Known PK rejection from the explicit pre-commit INSERT flush maps to 409 (PostgreSQL 23505 plus the exact PK name, or SQLite's native PK rejection), while unrelated constraint errors retain their generic failure classification. Commit errors are never caught by this duplicate handler. All writes reuse workspace_write_session: explicit flush before commit, acknowledged success only after normal commit return, every unproven commit exception UNKNOWN, and confirmed success retained after cleanup faults. Clients must reconcile member state after UNKNOWN instead of automatically repeating a write.

Concurrency expectations requiring native PostgreSQL verification:

| Scenario | Expected serialization under the shared protocol |
| --- | --- |
| Two Admins add one target | Workspace orders writers; the later request re-reads membership and gets 409 if authorized for its current role |
| Owner and Admin change one target | Later authorization uses the latest role; promotion to admin by Owner prevents subsequent Admin management |
| Admin is downgraded/removed during a write | If revocation wins Workspace/member locks, final authorization returns 403/404; if the writer wins, its operation finishes before revocation |
| Workspace deletion versus add | Delete first yields Workspace 404; add first may commit and then be removed by the later Workspace cascade |
| Target disable versus add | User SHARE conflicts with account UPDATE; disable first rejects add, add first completes before disable |
| Opposite actor/target UUID order | Every participant requests User rows in the same sorted order; member locks are also sorted, avoiding an application-level reversed order |

Future account/ownership writers must follow the same global order, including all required users before Workspace. No transaction may first lock a member and then wait for Workspace or upgrade a User lock after acquiring Workspace. These rules do not prove absence of all native deadlocks; the existing 5s lock_timeout, 15s statement_timeout, rollback and no-retry policy still apply.

On 2026-11-26, the existing Python 3.11.6 environment passed 144 membership API cases, 45 isolation cases and 67 transaction cases (256 new), and 867 non-integration cases overall, with one integration case deselected, zero failures/skips and exit code 0. pip check and git diff --check passed. The original 611 tests are retained without changes to their test files; conftest only adds a member-route client fixture. Production ASGI requests use six synthetic users and two memory workspaces with FK enforcement. Separate Sessions verify persisted membership changes, unchanged users/workspaces/other memberships, primary-key rejection, after_commit IntegrityError/40001/40P01/runtime failures, cleanup failures, UNKNOWN responses, single commits and single HTTP responses. A stale precheck test exercises native SQLite PK rejection; it does not claim a real two-writer race.

Tests block real .env reads and Psycopg entry points. PostgreSQL lock clauses and member count/page SQL were compiled offline only. No ORM, revision or dependency changes, native PostgreSQL connections, schema changes or business writes were performed. Final concurrency acceptance needs an explicitly authorized isolated database for two-connection downgrade, removal, duplicate add, Workspace deletion, account disable, timeout, deadlock/rollback, READ COMMITTED visibility and commit acknowledgement/network-loss cases. Neither paperpilot_dev nor paperpilot_migration_test is a substitute write-test target.

Request-size limits, rate limits, Argon2 resource caps, log/APM redaction, key rotation and HTTPS deployment tasks remain open; the reproduced invalid-parameter classification cases are resolved in Stage 03C-4C. Future PDF/document/RAG resources must carry workspace linkage and enforce authorized scope on every query and write. No resource management or Stage 04 functionality is added here. Stage 03C-3 is merged, and its covered native concurrency scenarios passed Stage 03C-4B-2. Stage 03C-4C was delivered and merged through PR #13; its main merge is 57b197b967baa8cfa063a35a7d19d79ad8f877f6.

## Configuration and security

- The frontend reads `NEXT_PUBLIC_API_BASE_URL`; the `NEXT_PUBLIC_` prefix means the value is intentionally visible in the browser bundle.
- The backend reads `CORS_ORIGINS` as a comma-separated allowlist and defaults to `http://localhost:3000` only.
- Pydantic Settings reads `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD` from `backend/.env` or the process environment.
- `DB_PASSWORD` is represented as a Pydantic `SecretStr`. SQLAlchemy `URL.create` receives the raw value directly so reserved characters are handled without manual URL interpolation.
- `JWT_SECRET_KEY` is represented as a Pydantic `SecretStr`, loaded and validated by `AuthSettings` on first authentication use. Set the 64 hexadecimal characters produced by `secrets.token_hex(32)` in the local `backend/.env` or the process environment, then restart the process when changing the key. The validator checks format and rejects obvious repetition. Entropy comes from secure generation. Health, readiness, and Alembic have independent settings paths.
- Real `.env` files are ignored; `.env.example` contains placeholders only. Logs and API responses must not include credentials or full connection URLs.
- CORS restricts browser origins. Workspace data access must separately enforce authorization for the authenticated user.

## Connection lifecycle

The engine and session factory are created lazily and cached once per process. This keeps `/api/v1/health` operational when database configuration is absent while `/api/v1/ready` accurately reports the database dependency. The engine uses `pool_pre_ping`, a five-connection base pool, up to ten overflow connections, a five-second pool wait, a five-second driver connection timeout, and periodic connection recycling.

Application sessions are dependency-scoped generators: successful use closes the session, exceptions trigger rollback, and the connection is returned to the pool. Stage 02A introduced this provider without persistence. Stage 03A registration explicitly uses function scope and owns its service-level commit/rollback; no startup path creates tables or performs migrations.

## Verification boundary

Readiness unit tests mock the connectivity function to exercise HTTP 200 and 503 contracts. The separately marked `integration` test now uses only the verified isolated test Engine and is skipped by default. It never loads the application .env; CLI/environment opt-in and server identity verification are required. Mock tests are never reported as real database verification.

Integration failures report only the exception type and a generic diagnostic message. Driver/configuration exceptions are caught before calling `pytest.fail(..., pytrace=False)` outside the exception handler, preventing pytest from expanding credential-bearing driver frames or chained exception context. Unit regressions cover both driver and settings failures. Connection failures remain failures, rather than being silently skipped.

Stage 02B model tests use an isolated `sqlite+pysqlite:///:memory:` engine with `PRAGMA foreign_keys=ON`. Test fixtures create tables on their isolated in-memory Engines and dispose them afterward. No application startup code, model import, or PostgreSQL integration test runs schema DDL. Model tests do not load local credentials. PostgreSQL DDL is compiled offline, including expression indexes and named constraints; the real integration test remains the existing read-only `SELECT 1`.

SQLite exercises basic constraints and ORM cascades, but it is not a PostgreSQL compatibility proof: its default `lower()` only handles ASCII case, `VARCHAR(n)` does not enforce PostgreSQL's length limit, UUIDs are stored as hex text, timezone-aware timestamp storage differs, and transaction/concurrency behavior differs. Stage 02C-2B separately exercised the real initial migration and 17 groups of native constraint behavior in the isolated PostgreSQL test database. Expected IntegrityError cases used SAVEPOINTs and all synthetic business data was rolled back. That rehearsal is separate from the repository's 79 pytest cases and is not automatically repeated by pytest. Future revisions require their own reviewed migration and recovery validation.

## ORM schema and metadata

All five models (four business tables and one operational outbox) use one `Base(DeclarativeBase)` and `Base.metadata`. Alembic imports `app.models` before supplying `Base.metadata` as `target_metadata`; importing `Base` alone does not discover models. Model imports only register Python mappings and never create an engine or load database settings.

The metadata naming convention generates `pk_<table>`, `fk_<table>_<column>_<target>`, `ck_<table>_<check-name>`, `uq_<table>_<column>`, and `ix_<table>_<column>`. The email expression index has the explicit stable name `uq_users_email_lower`. This makes future migration output reproducible.

| Model / table | Columns (NOT NULL except where specified) | Keys, checks, and secondary indexes |
| --- | --- | --- |
| User / `users` | `id Uuid`, `email String(320)`, `password_hash String(255)`, `is_active Boolean`, `created_at` / `updated_at DateTime(timezone=True)` | UUID PK; unique index on `lower(email)`; nonblank email/hash checks; active defaults to true |
| Workspace / `workspaces` | `id Uuid`, `owner_id Uuid`, `name String(150)`, `created_at` / `updated_at DateTime(timezone=True)` | UUID PK; owner FK to users with RESTRICT; owner index; nonblank name check; names are not unique |
| WorkspaceMember / `workspace_members` | `workspace_id Uuid`, `user_id Uuid`, `role String(16)`, `joined_at DateTime(timezone=True)` | Composite PK `(workspace_id, user_id)`; workspace/user FKs with CASCADE; user index; role CHECK allows admin/editor/viewer only; default viewer |
| Document / `documents` | `id Uuid`, `workspace_id Uuid`, nullable `uploader_id Uuid`, `original_filename String(255)`, `storage_key String(512)`, `file_size BigInteger`, `sha256 String(64)`, `status String(16)`, timestamps | UUID PK; workspace CASCADE/uploader SET NULL; unique workspace/SHA and storage key; five CHECKs; uploader and workspace/time/ID indexes |

`Uuid(as_uuid=True)` maps Python `uuid.UUID` to native PostgreSQL UUID. A shared UUID mixin uses the callable `uuid4`, generating a fresh ID at SQLAlchemy insert time, not when constructing an unsaved object. There is no UUID server default, so direct SQL inserts must supply IDs. WorkspaceMember uses its two FKs as the primary key and has no redundant ID or workspace-only index; the composite primary key already supports workspace-prefix lookups.

The unique email index provides database protection against case variants according to PostgreSQL `lower()` and the database's locale/collation. It does not implement full Unicode case folding, Unicode normalization, whitespace stripping, or email syntax validation. Unicode case behavior may differ across collations and from Python `casefold()`; no universal Unicode-equivalence claim is made. Registration and login enforce the same ASCII-only strip/validate/lower policy. Blank checks for email, password hash, and workspace name trim an explicit shared Unicode White_Space set; they reject empty/whitespace-only strings without modifying stored text. Invisible formatting characters outside that set, such as zero-width space, are not treated as whitespace. Registration writes service-produced Argon2id hashes for login. Mailbox verification is future work. The default model representation omits column values.

## Ownership, relationships, and deletion

`Workspace.owner_id` is the unique authoritative ownership source. An owner does not need a membership row, and deleting or losing a membership cannot change ownership. The resolver grants `owner` only from `Workspace.owner_id`. WorkspaceMember records ordinary collaborators with admin/editor/viewer roles and defaults to viewer.

Relationships use explicit `back_populates`: User.owned_workspaces ↔ Workspace.owner, User.workspace_memberships ↔ WorkspaceMember.user, and Workspace.memberships ↔ WorkspaceMember.workspace. Stage 04A adds Workspace.documents ↔ Document.workspace and User.uploaded_documents ↔ Document.uploader. There are no overlapping direct many-to-many shortcuts. A user may own many workspaces, including several with the same name.

Deleting a user who still owns a workspace is rejected by the owner FK's `ON DELETE RESTRICT`. User.owned_workspaces uses `passive_deletes="all"` with no delete cascade so ORM deletion does not null out owner IDs or delete owned workspaces, even when that relationship is loaded. Workspace and ordinary user deletion remove associated membership rows using `ON DELETE CASCADE`; membership collections also use ORM delete-orphan cascade and passive deletion for unloaded collections.

Database constraints guarantee references, non-null/nonblank values, email uniqueness under the stated case rules, valid member roles, unique member pairs, and the deletion policies. Request authorization also checks the active account, workspace linkage and required permission. Stage 03C-3 member writers prevent redundant owner membership. Future resource endpoints must scope each query or mutation to the authorized workspace. Database row-level security remains outside this stage.

## Timestamp behavior

User, Workspace and Document share non-null `created_at` and `updated_at`; WorkspaceMember has non-null `joined_at`. All use `DateTime(timezone=True)` and database `now()` insert defaults. `updated_at` also has SQLAlchemy `onupdate=func.now()`, applied when an ORM (or SQLAlchemy Core) UPDATE omits an explicit updated_at value. No-op ORM flushes do not issue an UPDATE. Direct SQL bypasses this client-side rule and leaves updated_at unchanged unless the statement sets it. There is no update trigger or automatic database-side update rule; such a requirement would need a later migration. PostgreSQL `now()` is the transaction timestamp, so several updates in one transaction need not have strictly increasing timestamps.

## Intended growth path

Future capabilities should be added behind tested service boundaries. Stage 02C applied the initial schema to the validated local development environment. Stage 03A implements registration, input normalization, and password hashing. Stage 03B verifies identity at `/me`. Stage 03C-1 resolves current workspace roles and permissions, Stage 03C-2 applies them to Workspace CRUD, and Stage 03C-3 extends them to membership management. Stage 04A adds workspace-owned PDF metadata and an additive revision without storage or document endpoints. Ownership transfer, invitations/acceptance, mailbox verification and document API tenant isolation remain separate milestones.

## Alembic configuration and version history

Alembic 1.20.1 is pinned in `backend/requirements.txt`. `backend/alembic.ini` resolves its script directory and Python import path relative to the INI file and contains no database URL. `backend/alembic/env.py` imports `app.models` and supplies the shared `Base.metadata` as `target_metadata` with type comparison enabled. No application startup path imports this environment or invokes migrations.

Offline mode configures the PostgreSQL dialect directly with literal binds. It neither loads Settings nor constructs or connects an engine. From `backend`, run `.\.venv\Scripts\python.exe -m alembic upgrade 20261120_0001 --sql` to preview the initial SQL from base. Keep `--sql` for this preview; an online migration is a separate approved operation. The output includes transactional DDL and version tracking statements without applying them or inspecting a live database. An already migrated database must not receive this initial SQL again. `heads` and `history --verbose` inspect script history without a connection; `current` reads the version of the configured database and requires correct target configuration.

Online mode uses an explicitly supplied `Config.attributes["connection"]` when present; otherwise it reuses `app.db.session.get_engine()` and the existing Settings/credential lifecycle. It does not interpolate passwords into INI strings, configure URL logging, or create a second credential source. Driver and Settings failures become generic Alembic CommandError messages containing only the exception type, with sensitive messages and chained context suppressed. External tooling must also avoid logging connections, locals, or full tracebacks containing credentials.

The sole initial revision is `20261120_0001`, in `backend/alembic/versions/20261120_0001_create_initial_tables.py`, with no parent. It creates users, then workspaces, then workspace_members; the stable PK/FK/CHECK/index names match the ORM. It freezes column types, server defaults, nonblank whitespace checks, the unique lower(email) index, RESTRICT ownership deletion, CASCADE membership deletion, the member pair PK, and allowed roles. It intentionally adds no UUID server default or updated_at trigger. Revision code imports only SQLAlchemy and Alembic, preserving historical schema independently of future models. Stage 04A adds 20261201_0002; Stage 04B adds the independent file_cleanup_tasks table in 20261201_0003; Stage 04C adds 20261203_0004 as the sole source head. Future schema changes require additional revisions rather than editing an already applied revision.

The script head describes available migration history, not the version of every database. The validated local development database has one alembic_version row, 20261120_0001. Every new database or environment has independent migration state: cloning the repository, installing dependencies, or starting FastAPI does not create or upgrade its schema. New environments must verify their identity, existing objects, privileges and version state, review SQL, prepare backups, and obtain explicit approval before applying a pinned revision through a controlled connection. Never stamp existing tables merely to bypass a conflict. Initial downgrade removes all three business tables and data and is not a lossless recovery strategy.

`backend/tests/test_migrations.py` captures real Alembic operations in an offline MigrationContext and compares columns, types, nullability, server defaults, named constraints, FK policies and indexes against the ORM. It checks one base/head, creation order, SQL generation, and reverse downgrade ordering. Connection guards reject real engine/driver connections. Offline tests forbid Settings loading and engine construction; online environment and error tests use mocks only. PostgreSQL DDL is not executed by these tests. Native PostgreSQL upgrade and constraint validation was performed separately in Stage 02C-2B; no real downgrade rehearsal is claimed.

## Controlled migration execution and failure handling

The approved Stage 02C migration used a dedicated Engine built from existing Settings with `URL.set(database=the_verified_target)`; it did not reuse a cached application Engine. The actual Connection was checked for database, user, owner, schema, server address, port, and PostgreSQL version. The outer transaction applied `SET LOCAL search_path TO public` and bounded lock/statement timeouts. Its Connection was supplied through `Config.attributes["connection"]`. Runtime guards verified that env.py configured that exact Connection and blocked the default `get_engine()` fallback and new connections during the upgrade. The migration target was explicitly `20261120_0001` rather than an unreviewed future head.

An outer PostgreSQL transaction enclosed the supported DDL and version insert. Version uniqueness, table/column definitions, defaults, 3 business PKs, 3 FKs, 4 CHECKs and 3 secondary indexes were verified on the same Connection before commit. A new read-only Connection then confirmed persistence, zero business rows, no unexpected objects, and no detectable ORM metadata drift. No synthetic business records were written to the development database.

Failures before commit require transaction rollback, connection closure, and a fresh read-only inspection of actual objects and version state. A lost connection during commit must first be classified COMMIT UNKNOWN; neither successful commit nor successful rollback may be assumed. Inspect persistence after reconnecting and stop if it cannot be determined. Do not automatically retry, stamp, downgrade, delete tables, or rebuild a database to hide failure. The completed local migration received a commit acknowledgement and passed independent persistence checks.

## Backup, restoration, and environment boundaries

Stage 02C produced non-overwriting PostgreSQL custom archives before and after the local migration. Backups and restricted verification records remain outside Git; no credentials, private absolute paths, or archive contents belong in repository documentation. Each archive is identified by timestamp and SHA-256, its source database is checked, and pg_restore listing and SQL rendering validate readability without executing the rendered SQL. Credentials must not appear in command-line arguments, output, or persistent verification logs.

The pre-migration empty development archive was actually restored into an independently created test database with the intended owner. Restoration used an explicit target, `--exit-on-error` and `--single-transaction`, without `--create` or `--clean`; identities and empty-object baselines were checked before migration. This proves only that empty-database recovery workflow. The post-migration archive has been read and rendered but has not been restored in a separate rehearsal. Archive readability is not recovery proof, and future real business data requires representative recovery checks of objects, permissions and data. Applying a migration to one local database does not deploy a cloud environment or migrate any other database.

## Local completion evidence

The Stage 02C-2B/2C-2 execution records report successful isolated rehearsal, 17 native constraint test groups, committed local development migration, 79 passing pytest cases, a clean pip check, and verified post-migration archive readability. These are historical execution results.

During the documentation review on 2026-11-20, fresh read-only checks confirmed PostgreSQL 17.12, public schema, unique revision 20261120_0001, all four expected tables, 3 business PKs/3 FKs/4 CHECKs/3 secondary indexes, zero rows in each business table, and no ORM differences. This review did not apply migrations or repeat write-based constraint tests. After the documentation edits, the project's Python 3.11.6 virtual environment ran the full pytest suite from the backend directory: 79 passed, 0 failed, 0 skipped, exit code 0. A fresh pip check also passed with exit code 0. Read-only structure checks before and after the regression were identical.

### Stage 03A evidence

The Stage 02C records above are preserved historical evidence. On 2026-11-20 the project's Python 3.11.6 environment executed 20 security tests, 54 registration API tests, 152 non-integration tests (1 deselected), and the full 153-test suite including the existing PostgreSQL SELECT 1. Every command exited 0; the full suite had no failures or skips. pip check also passed. The 74 added tests do not replace or remove any of the original 79 tests.

PostgreSQL connections in the test processes were restricted to read-only; registration API tests additionally block PostgreSQL connection attempts. Fresh read-only comparisons before and after validation confirmed unchanged schema/version fingerprints and zero business rows in paperpilot_dev and paperpilot_migration_test. No PostgreSQL registration writes, schema changes, real concurrency test, or new authentication database are executed by this stage.


## Stage 03C-4A audit and Stage 03C-4B-0 test safety

This stage implements test infrastructure and offline verification only. No dedicated PostgreSQL instance, database, roles or environment marker exists as a result of this work. The candidate directory D:\PostgreSQL\paperpilot_concurrency_17 and loopback port 55432 remain proposals. No real PostgreSQL connection, schema operation, native concurrency test or fault injection was performed.

### Review findings and trust boundary

The first independent review was FAIL despite 1017 passing offline tests. F1 trusted a caller-created PgOptIn; F2 missed cached Engines/Sessions/borrowed Connections and the old direct integration entry; F3 missed native exports and retained aliases; F4 installed guards after early pytest hooks; F5 accessed .info before checking invalidation; F6 could preserve an old ticket when preflight and cleanup failed; F7 only stopped new connections; F8 pre-installed the subject guards in startup tests.

The repair distinguishes intent, offline simulation and live runtime permission. These Python mechanisms protect reviewed repository code from accidental or unsupported database access. They are not a sandbox against hostile Python, tampered dependencies, direct ctypes/libpq calls, or previously captured C function references. Private names and immutable values are not security boundaries.

### Trusted process entry and runtime permission

backend/run_pg_tests.py calls the stdlib-only launcher. It validates approved CLI options and repository test paths, removes DB_*, JWT_SECRET_KEY, PYTEST_* and Python-path/startup injection settings, rejects inherited PG* when requesting PG mode, and starts a fresh python -I -B interpreter. Offline mode also removes test credentials. The new process inherits no usable parent Engine, pool, Session or borrowed Connection.

bootstrap installs the .env audit, supported driver/SQLAlchemy guards and database-library log redaction before importing pytest or approved plugins. Plugin auto-loading is disabled. Only the safety plugin and the statically listed _startup_probe audit plugin are accepted; arbitrary -p/-c/-o and paths outside backend/tests are refused. The virtual environment and repository are trusted inputs, not hostile-code containment.

Ordinary pytest remains offline by default. Its backend/conftest.py installs the plugin before application fixtures and skips legacy integration plus postgres_integration, postgres_concurrency and postgres_fault_injection. It cannot outrun arbitrary manually injected early plugins; such execution is outside the ordinary offline trust boundary. Ordinary pytest rejects live/fault options. The recommended offline command is python -B run_pg_tests.py -q; the same controlled entry is mandatory for any future live test.

PgOptIn and preflight validate intent and target only; neither issues a driver permit. runtime binds actual pytest Config, the current marked item, setup/call/teardown phase, process ID and a per-item nonce. It rechecks actual --pg-test and PAPERPILOT_PG_TEST_ENABLE=1; fault access also requires both actual --pg-fault and PAPERPILOT_PG_TEST_FAULT_ENABLE=1. Collection/early hooks and session completion cannot connect. Engines belong to the creating item's runtime and cannot be reused by another test. Technical opt-in does not grant permission to operate any database in this stage.

### Connection factories, caches and native entry points

The live factory requires runtime permission and registers its dedicated bounded Engine. Offline simulations use a separate built-in synthetic DBAPI factory; no injectable native connector and no live-driver permission is available through that factory. Synthetic SQL execution checks a checkout-bound guard whose underlying transport has the exact built-in DBAPI type. Legacy integration and application injection require registered live provenance; reporting unit tests exercise a separate pure SELECT-one formatter with doubles.

At startup, a best-effort heap check rejects pre-existing unregistered PostgreSQL Engines. This supplements fresh-process isolation; it is not a universal object enumeration guarantee. Engine.connect issues a bounded internal acquisition scope; public raw_connection and direct Pool borrowing are refused. SQLAlchemy execution/commit gates and guarded DBAPI handles recheck the current checkout, runtime, lease and fuse. Session/Transaction commits follow the same execution policy; unsupported two-phase transactions are refused separately. Rollback/close cleanup remains possible after revocation. Cleanup and dispose are not treated as proof that borrowed physical connections were closed.

The current Psycopg 3 exports, including psycopg_binary.pq.PGconn and the real generator chain, are guarded. Direct sync, async and PQ access is denied; only the synchronous controlled creator can reach the native driver with exact parameters. Saved Python connect aliases are tested through the real Python implementation rather than a substituted high-level connect method. Captured native/C references cannot reliably be revoked in-process: a formal boundary test deliberately reaches an independent native substitute once. A fresh reviewed process, no application credentials, restricted plugins, and future OS/network target isolation are required; no stronger guarantee is claimed.

### First-connect initialization and server attestation

Acceptance of the future isolated PostgreSQL 17 test instance must verify that the effective `max_prepared_transactions` is `0`, which disables prepared transactions at the server. This remains an unverified acceptance requirement. Client-side guards independently reject two-phase transaction controls.

The live Engine uses READ COMMITTED, four bounded pool slots, connection timeout 5s, lock_timeout 5s and statement_timeout 15s. pool_pre_ping and unnecessary native hstore adaptation are disabled so they cannot add unverified checkout SQL. Full bounded attestation runs on every SQLAlchemy lease.

SQLAlchemy's first-connect dialect initialization precedes engine_connect. A narrowly scoped callback binds Engine, Connection ID and DBAPI ID, checks closed/invalidated before accessing DBAPI properties, and permits only the pinned PostgreSQL dialect's three fixed exec_driver_sql strings: version, current_schema and standard_conforming_strings. Raw dialect isolation-level inspection is a trusted library read. Arbitrary SQL and business commits gain no temporary permission; the context resets immediately. Initialization or driver-creation failure permanently trips that Engine. Formal tests use real create_engine and PGDialect initialization with a synthetic DBAPI; this is not evidence about a real server.

Preflight keeps the exact whitelist: 127.0.0.1 / 55432 / paperpilot_concurrency_test / paperpilot_test_app / canonical UUID4. PgTestSettings has no application defaults, dotenv or file-secret source; password is SecretStr and URL.create constructs the URL. PG* implicit libpq settings are rejected. Test AuthSettings(_env_file=None) uses a synthetic signing key instead of the application JWT key.

Full attestation checks current database, session/current users, server address/port/version 17, explicit/effective search path, restricted role attributes and memberships, database/schema/TEMP/TRUNCATE privileges, object owners, environment marker, sole revision and reflected schema. The marker contract remains test_control.environment(id=1, environment_id UUID, purpose='paperpilot-postgres-tests'), owned by paperpilot_test_owner and immutable to the application test role. Client UUID configuration alone cannot prove the target.

Columns/types/nullability/defaults, named PK/FK/CHECK definitions and indexes must match reviewed metadata. Catalog checks reject invalid/deferred constraints and invalid indexes; partial lower(email) unique indexes do not satisfy the global unique-index contract. SQL normalization preserves string literals. Only revision 20261120_0001 is approved. No identity/schema/privilege check was weakened to repair an entry path.

### Lease, failure and resource lifecycle

A weak registry is the authoritative logical lease source; .info is only a mirror. Closed/invalidated checks precede any property that could reconnect. Reverification first revokes the old registry lease, then performs preflight and read-only bounded attestation. Rollback must end the verification transaction before stamping a fresh Connection/driver-bound lease. All-cleanup-failed paths cannot restore the removed lease.

Fuse/dispose revoke every registered lease before physical cleanup. Already borrowed Connections, Sessions and Transactions must pass the execution/commit gate; a previously good lease cannot override a failed/closed Engine or expired runtime. Checkin removes the mirrored ticket, while close/invalidate/detach revoke logical leases. A new checkout gets a new lease even when its DBAPI connection is reused.

Live-marked test failures stop subsequent tests; fixture teardown disposes the Engine and reports outstanding checkouts. Future concurrency/fault workers must stop, join and return all leases before test completion; these guards do not implement worker orchestration or OS network isolation. Future real concurrent workloads must separately validate resource cleanup and lease-registry behavior under their threading model.

### Stage 03C-4B-2 pool-return compatibility

During Connection.close(), business use is revoked before physical return. A short-lived return scope binds the exact checkout, Engine, guarded driver, owner Connection and thread. Only the real dialect READ COMMITTED reset callback may perform the ordered autocommit=False and isolation-level reset; SQL and commit remain forbidden. Return publication marks the old scope complete before another thread can reborrow, so the old cleanup cannot revoke a new lease. Reset, finalizer and checkin failures discard the record and stop the Engine. Twenty-four offline regressions cover these boundaries; this is a test-guard compatibility repair, not a production business vulnerability.

### Alembic and diagnostic boundaries

prepare_test_migration only prepares a Config bound to an attested Connection, current lease and pinned revision. Test-mode env.py refuses missing/replaced/stale bindings before application Engine fallback. It never invokes an Alembic command. Ordinary non-test Alembic behavior is retained and tested with doubles. Empty-database provisioning needs a separately authorized Owner/Migrator workflow and is not replaced with create_all.

Final exception replacement alone cannot sanitize earlier library logs. The dedicated test process installs a LogRecordFactory wrapper before handlers/queues receive psycopg/sqlalchemy records; it replaces message/arguments and clears exception/stack details. This intentionally suppresses database-library diagnostics at all levels, including DEBUG and Pool cleanup. Application loggers retain their normal behavior. Tests inject synthetic secrets into real Psycopg error handling and real SQLAlchemy Pool cleanup. This does not promise protection from malicious handlers, code dumping locals, or hostile logging-factory replacement.

### Offline repair evidence (2026-11-27)

The final targeted group passed 60 cases; the safety directory passed 210; all non-integration tests passed 1077 with one deselected; default pytest passed 1077 with the legacy integration safely skipped. All four pytest processes exited 0. pip check reported no broken requirements and git diff --check passed. The original 1017 cases remain and 60 new cases were added.

The first 12 formal reproductions were red before implementation and green afterwards. Later tests also reproduced and fixed first-connect PostgreSQL dialect initialization, library-internal secret logging and invalidated initialization callback handling. The old 55 temporary probes were not represented as an unchanged rerun.

Each of the four final pytest runs used an independent native fence before the subject startup. The parent native driver count was zero; aggregate child substitute calls were four: three intentional controlled-runtime/diagnostic cases and one explicit saved-native-reference boundary case. No real native connection occurred. One environment audit event in the safety/full suites was deliberately emitted by the original sys.audit unit test without opening the file; child environment-audit counts were zero. Skipped tests, synthetic PGDialect initialization and driver substitutes are not native database evidence.

Original safety-test names, parametrizations and assertions were compared against the pre-repair sources. Existing 150 safety cases and 867 other cases remain, with positive simulations redirected to the explicit non-native factory. Startup subprocesses never pre-install subject guards; only independent native substitutes precede the real startup chain. These results permit a second independent review, not native PostgreSQL testing or automatic publication.

### G1–G3 repair after the second independent review

The second review found raw DBAPI access, two-phase commits and nested rollback gaps despite passing suites. The current baseline is 1089 non-integration cases: 1077 plus the separate twelve registration-cleanup regressions. Those business changes are outside this repair.

`dbapi.py` wraps the Pool creator before the first dialect callback, then rotates the public guard at each checkout while retaining the physical transport. Engine.connect is the only supported acquisition entry; the scope is registered, Engine-bound and expired in finally. Direct raw/pool acquisition cannot create a new transport or obtain an unverified handle. Checkin expires the old handle, including retained cursors; an old handle cannot roll back the next borrower's transaction. Normal SQLAlchemy Connections still work and receive a full attestation at each checkout. A prior identity-reuse assertion now checks unchanged physical identity plus a distinct public handle and rejection of the old handle.

Guarded cursor execute/executemany, result fetching and commit require the current attested SQLAlchemy owner and full runtime/Engine/lease checks. Cursor.connection returns the guard, never a native connection. Unsupported native extensions and pgconn access are refused. Rollback on the current checkout does not require a live business lease; obsolete handles cannot use this cleanup permission. Native pointer capture or deliberate access to private implementation objects remains outside Python's trust boundary.

The cursor's connection binding is read-only. Custom native row/cursor factories are not supported, so callbacks cannot receive and retain an unguarded native cursor through this interface. Connection configuration is limited to the reviewed transaction flags and requires a completed business lease once an owner has been bound; an in-progress attestation cannot enable autocommit by borrowing the acquisition scope.

During first-connect initialization, the existing three exact SQLAlchemy queries and the fixed raw isolation-level read remain narrowly scoped. During attestation, a registered statement scope binds the actual SQLAlchemy Connection, checkout and actual ExecutionContext. Only fixed attestation controls/identity queries or a compiled SELECT with an unchanged wire statement may reach the DBAPI; the server-side READ ONLY transaction remains mandatory. Raw SQL/commit cannot inherit the general `_verifying` flag. Scopes reset on exceptions; a pending approved statement is single-use. This is not a new general SQL text-prefix bypass.

Two-phase transactions are unsupported. Global SQLAlchemy events, TwoPhaseTransaction.commit, per-Engine dialect methods and DBAPI tpc_begin/tpc_prepare/tpc_commit refuse them before any native begin/prepare/commit. A known local legacy transaction may only roll back under a capability tied to its actual transaction, XID, Connection and checkout; recover/foreign XIDs are refused. Failed legacy rollback invalidates the connection and reports a redacted error. No new prepared transaction is created by this infrastructure.

`cleanup.py` derives one-shot SAVEPOINT rollback permission from the actual current active NestedTransaction, current active root transaction and previously attested checkout. It is issued into a weak registry and cannot be obtained by merely constructing a context object. The policy accepts only that exact RollbackToSavepointClause and its actual compiled execution context/wire SQL, with no parameters or executemany. A single matching DBAPI operation consumes it. It permits no new SELECT, DML, DDL, COMMIT, SAVEPOINT or RELEASE SAVEPOINT after a fuse. Direct text, wrong names, forged capabilities, other Engines and copied expired contexts are refused. Both rollback and nested close use the bounded path; failures revoke permission before invalidation and preserve generic diagnostics.

Formal G1/G2/G3 regressions use real SQLAlchemy APIs, actual PGDialect_psycopg first-connect/transaction paths and synthetic DBAPI counters. Legacy 2PC objects are constructed with a test-only no-op begin implementation restored before assertions; no real or simulated PREPARE is needed. These tests are self-contained in the repository. Independent external native substitutes establish test safety before subject startup; native PostgreSQL, online migrations and instance provisioning remain unapproved.

The third review follow-up restricts DBAPI metadata to reviewed fields. ConnectionInfo is a read-only transaction status snapshot. Reading it requires the current checkout and a verified lease, or the existing first-connect scope before a SQLAlchemy owner is bound. The final guarded cursor path checks plain SQL text after SQLAlchemy compilation and accounts for Psycopg's server-side bind placeholder conversion. It rejects textual two-phase controls, multiple commands and input that it cannot classify safely, such as ordinary string literals with backslashes whose meaning depends on the session setting. Existing exact initialization and SAVEPOINT rollback scopes remain in place.

The final 2026-11-28 offline validation passed 52 targeted cases, 262 security cases, 1141 non-integration cases with one deselected, and 1141 default cases with the single live integration skipped. All exited 0; pip check and git diff --check passed. The first 37 regressions were red before repair (23 failed, 14 passed); fifteen more boundary cases were then added. Collection comparison retains all prior 1090 nodes, including the integration node, and adds 52; none were removed. Comparison normalizes only the existing protected_405 parameter's collection-time uuid4 value, leaving all other identifiers unchanged; raw collection logs are retained.

The targeted process recorded zero independent native substitute calls and zero built-in physical substitute calls. Each final security/non-integration/default run recorded zero independent native substitute calls and four expected built-in physical substitute calls from existing positive/boundary tests. Their one environment audit event was the explicit sys.audit test, not a file read. Actual PostgreSQL connections, actual database SQL and online migrations remained zero. The 49 application/frontend/migration files matched the preceding review fingerprints. These are developer repair results requiring another independent review, not approval for publication or native database operations.

## Stage 03C-4B-2 completed validation (2026-12-01)

The separately authorized PostgreSQL run passed 37 unique business nodes in 47 planned executions. Each of five trusted pytest runs exited 0 and reported startup-guard activation. Real workers used independent Sessions and backend PIDs; the covered lock waits were observed on the server. Every case cleaned its owned rows, completed workers and disposed its Engine with zero checked-out connections. Full schema, role, environment marker and revision contracts were unchanged, all three business tables were empty and the dedicated instance was safely stopped.

Earlier sections retain historical validation boundaries. The completed scope does not prove global deadlock freedom or cover network faults, lost commit acknowledgements or production deployment. See [the runbook and delivery boundaries](postgres-workspace-tests.md) and [the exact 37/47 plan](postgres-workspace-test-plan.json). Stage 03C-4C results follow.

## Stage 03C-4C technical acceptance (2026-12-01)

Baseline: remote main 2ba098b87f5df4c5815a339f6d3926ac9ebf2794. GitHub PR #12 is merged; both 6f217449 and d8a1911c are ancestors of main, whose tree equals the delivered head. Historical registration fixes 9646434 and 68c401b are also ancestors; the original login head 9b930c8 and its main squash 5c2727e have identical trees. Historical test totals do not stand in for this run.

Registration now carries sanitized operation failures through function-scoped dependency teardown and classifies them at the outer route boundary. Rollback or close failure cannot replace a primary error. Close failure always attempts invalidation, including before commit. The acknowledged-commit marker continues to preserve a successful 201 even if close/invalidate fail. Excessively nested JSON maps to 422; explicit unrelated HTTP errors preserve their existing status/headers. No automatic transaction retry is added; a lost commit acknowledgement remains uncertain.

Three actual malformed stored-hash cases (m=0, t=0, p=0) previously returned 500 instead of the unknown-account 401. Their native Argon2 parameter errors now reuse the existing dummy-hash rejection and fixed warning, while resource allocation and unexpected verification faults remain server errors. Existing login cleanup precedence, connection release before verification, duplicate Authorization rejection, JWT claim checks and sanitized configuration error chains were already implemented and remain covered.

The final directed offline run passed 875 tests across 17 files in 35.15 seconds, exit 0, no failures/errors/skips. It covers authentication, JWT, RBAC, Workspace/member authorization and isolation, owner protection, transaction outcome/cleanup, model constraints and offline migration SQL. Fifteen cases are newly delivered: twelve previously untracked registration cleanup/JSON regressions and three added login parameter cases. Initial red runs recorded 9 registration failures and 3 login failures; the final suite includes those cases. Counts from overlapping runs are not summed.

Python 3.11.6 was reused and imports were asserted to belong to the isolated worktree. A temporary offline runner cleared application/PG credential variables, blocked application .env reads and native driver connections before application imports, and denied external socket connections. It recorded zero socket attempts and zero native driver substitute calls. This runner and raw evidence stay outside Git. No PostgreSQL instance was started or connected, and no real migration/write/concurrency rerun occurred.

The 4B-2 37-node/47-execution results remain applicable to their original scope: the production Workspace lock/transaction code, auth_read_session, models, migration and PostgreSQL guards/tests are unchanged. The registration-only request dependency is not used by Workspace/member services. The added hash error codes do not alter successful authentication or account-state checks. Current non-invasive checks confirm no dedicated listener/PID file and a shut-down control state; zero rows and zero pool loans are historical evidence, not fresh SQL observations.

Stage 03C-4C technical status: PASS. Delivery completed: commit 7fa0a7cd4cb0859cdd9c74e5bb53f6377b24f0c0 was pushed and merged through PR #13 as main 57b197b967baa8cfa063a35a7d19d79ad8f877f6. No identified authentication bypass, cross-workspace authorization or consistency blocker remains within the reviewed scope. Request/rate/Argon2 resource limits, deployment logging/APM, HTTPS, key rotation, mailbox verification, refresh/revocation and commit-acknowledgement fault testing remain outside this acceptance. Stage 04A implementation on that merged baseline follows below. The 875-test result above describes the earlier Stage 03C-4C version, not acceptance of the new document schema.

## Stage 04A PDF document metadata and migration (2026-12-01)

The source baseline is main 57b197b967baa8cfa063a35a7d19d79ad8f877f6 after merged PR #13. Application metadata now contains four business tables. The source revision chain is 20261120_0001 -> 20261201_0002, with a single new head; no real database was connected or advanced. The initial revision file is unchanged. Stage 04A was independently reviewed and merged via PR #14 as main ab22bc04fd81611cada61df2efdcda2a862d357d; its native PostgreSQL acceptance remains outstanding.

### Record, identity and uniqueness

Document uses the shared Python UUID primary key and TimestampMixin. Each row has required workspace_id (Workspace FK, CASCADE), nullable uploader_id (User FK, SET NULL), original_filename VARCHAR(255), globally unique storage_key VARCHAR(512), positive file_size BIGINT in bytes, sha256 VARCHAR(64), and status VARCHAR(16). Filename and key have explicit maximum-length and Unicode-whitespace nonblank checks; they are metadata, not filesystem paths. SHA-256 must be exactly 64 lowercase hexadecimal characters: length plus sixteen replace() operations rejects any other character on PostgreSQL and SQLite without dialect-specific regex. No normalization or actual hashing occurs in this model.

Status is restricted to pending, processing, ready and failed, with Python and server default pending. created_at/updated_at use timezone-aware database column types and server now() defaults. updated_at retains SQLAlchemy onupdate behavior; there is no server update trigger. Native FK SET NULL does not retimestamp records. UUID values have no database-generated default.

UNIQUE(workspace_id, sha256) rejects a second row for the same content in the same workspace, regardless of filename; it does not overwrite or automatically return an existing row. Equal SHA values in different workspaces are allowed. UNIQUE(storage_key) requires an independent object reference per document even when content is equal across tenants. This avoids shared-object deletion ownership and global fingerprint conflicts. Future uploads must generate their own keys and reconcile duplicate attempts/temporary objects within the authorized workspace. Explicit indexes are uploader_id and (workspace_id, created_at, id); the composite unique fingerprint index already has a workspace prefix.

A nullable uploader preserves shared content after account deletion and does not authorize anonymous uploads. Future API creation must take the uploader from verified current identity and enforce workspace permissions. A User FK proves only referential existence, not active membership/authorization. PDF-byte validation, server-side hash calculation, storage existence, upload limits, processing transitions, APIs, pages, parsing, embedding and RAG are outside this model stage.

### Deletion and external storage

Workspace.documents uses delete-orphan with passive database cascades; User.uploaded_documents has no delete cascade and uses passive_deletes="all". Deleting a Workspace through loaded/unloaded ORM relationships or the existing bulk DELETE service cascades only its document rows. Deleting an uploader uses SET NULL and preserves document metadata; existing owner RESTRICT behavior remains. Membership removal does not delete documents or change uploader attribution. No ORM hook performs storage I/O.

Database deletion, rollback and downgrade cannot delete or restore external objects. Before accepting persistent uploads, a later stage must establish a durable cleanup/compensation contract, capture object keys before metadata deletion, and define task ownership, retries and reconciliation. Relying on deleted rows after CASCADE loses cleanup keys; deleting an external object inside a database transaction is not reversible by SQL rollback. This stage implements no file store, cleanup worker, outbox or storage lifecycle policy.

### Additive revision and verification

20261201_0002 creates only documents, its named primary/foreign/unique/check constraints and two explicit indexes. Downgrade drops those indexes then documents, leaving the original three tables and existing rows intact. Document metadata is destroyed by downgrade; no external file is deleted. Both revisions are self-contained and do not import application models.

The complete offline backend run passed 1571 tests with zero failures and 38 skipped in 119.84 seconds, exit 0. Skips are the 37 native business nodes and one SELECT 1 node without controlled-process opt-in. Coverage includes document constraints, tenant-local duplicates/cross-tenant equal hashes, loaded/unloaded/bulk deletion, existing Workspace DELETE API authorization/isolation/rollback, PostgreSQL DDL compilation, and actual revision upgrade/downgrade/re-upgrade in ephemeral memory SQLite with pre-existing data. The initial 333-case migration/guard run overlaps the final suite and is not added to its total.

Python 3.11.6 was reused, with application imports asserted to resolve to this worktree. Before imports, independent native-driver/.env and socket fences were installed. External socket attempts were zero. Four subprocess driver-substitute calls and one explicit environment-audit event came from existing guard boundary self-tests, not real connections or application .env reads. This is offline schema/behavior evidence, not native PostgreSQL migration acceptance.

The old native environment remains pinned to revision 20261120_0001, the exact original three-table schema and existing identity/role/SQL/lease/cleanup gates. expected_schema explicitly enumerates that same reviewed set instead of letting an added ORM model expand it. Archived full-schema equality remains covered; documents, its CHECKs and the new revision are explicitly rejected by the old guard. No environment markers, roles, permissions or online migrations are introduced. Historical 37-node/47-execution PostgreSQL acceptance applies only to its original schema and business paths, not the new model or newly expanded Workspace cascade.

Real PostgreSQL upgrade/downgrade, reflected new constraints/indexes/defaults, four-table least privileges, duplicate-insert races, uploader-delete/workspace-delete locks and rollback behavior need separately authorized native acceptance with reviewed new-schema guards and owned cleanup. No existing stopped instance is automatically migrated. At Stage 04A delivery, the following upload scope was deferred to Stage 04B: workspace authorization, trusted uploader assignment, byte/hash validation, conflict handling and recoverable storage deletion. Its implementation and current validation boundary are recorded below.

## Stage 04B PDF upload and recoverable local storage (2026-12-02)

Baseline: merged PR #14, main ab22bc04fd81611cada61df2efdcda2a862d357d. POST /api/v1/workspaces/{workspace_id}/documents uses the existing JWT/active-account/RESOURCE_CREATE policy. Owner/admin/editor may create; viewer receives 403 and nonmembers/inaccessible workspaces share 404. Exactly one multipart file is accepted; server identity, workspace, opaque key, actual bytes, SHA and pending state cannot be supplied as form fields. Public DocumentResponse excludes storage details.

The route performs a short permission read, then holds no DB connection while incrementally parsing multipart, writing at most 64 KiB pieces, hashing and validating. Content-Length is advisory only. File, request, header, disk-byte, object-count, active-upload and elapsed-time limits are enforced. A strict pypdf probe has a wall timeout and memory/process limits; encrypted, invalid or unsupported PDFs are rejected without text extraction. It receives a file handle and stage-only dependencies, not DB/JWT environment values. Direct base-interpreter launch avoids Windows venv redirector grandchildren surviving timeout termination. The service exclusively owns a non-inheritable, unnamed Job with kill-on-close, memory and active-process limits. CreateProcessW JOB_LIST binds the probe atomically before child execution; forced parent death closes the Job and terminates even a blocked probe. The child holds no Job handle. Setup/assignment failure rejects validation without a Popen fallback.

Stage 04B upload storage, PDF validation and maintenance support only Windows 10 / Server 2016 or later. POSIX storage and its link/unlink publication path have been removed; unsupported platforms reject storage construction and validation before object I/O. There is no POSIX recovery claim. Existing POSIX dual-link remnants must be preserved for a separately reviewed recovery procedure; external hardlink checks remain strict.

LocalStorage separates path/lease/quota/publication mechanics from services via a factory boundary. Keys are server UUID hex, filenames never form paths. The dedicated private local root is outside public assets and the checkout. Windows ancestor handles pin directories and reject reparse points; exclusive creation, leaf/hardlink checks and no-overwrite publication protect objects. A global OS gate serializes quota accounting across local processes; per-key OS leases protect in-flight work. Successful and interrupted objects retain tiny durable key journals. Same-account/administrator tampering and unverified network filesystems are outside this local boundary.

The file_cleanup_tasks outbox has storage_key VARCHAR(512) PK, server created_at, nonnegative attempts default0 and nullable fixed last_error. It has no Workspace/Document FK, so CASCADE cannot delete cleanup intent. Migration 0003 creates only this table and named checks; 0001/0002 are unchanged. Downgrade drops all queued cleanup intent, not document rows or external files, and needs prior queue drain/export and file inventory.

Ordering is durable candidate ACK -> streamed part and fsync -> bounded PDF probe -> no-overwrite object publication -> final User/Workspace/Member permission locks -> candidate-row lock -> Document flush/public response construction plus candidate removal -> commit ACK -> 201. Known failures may invoke safe inline reconciliation. Unknown commit responses never delete inline; candidate row upsert/locking during maintenance resolves transaction visibility before a READ COMMITTED reference check. An object is removed only when no Document references its key; referenced missing objects retain metadata and a diagnostic task.

Workspace DELETE now adds every document key to the outbox, in bounded conflict-safe batches, inside the existing locked write transaction before deleting Workspace. Queue insertion and document cascade roll back or commit together. Filesystem work is deferred and does not require storage configuration in that service. Old native Workspace deletion evidence cannot simply be inherited for this changed path.

The explicit app.storage_maintenance CLI combines DB tasks and journal inventory with bounded key cursors. It acquires filesystem key leases before DB cleanup-row locks, preserves active uploads/live references, retries idempotent deletes, rebuilds candidates after process death or uncertain cleanup commits, and reports fixed error codes without physical paths. No scheduler, Redis, Celery, startup cleanup or document list/download API is introduced. Full API, configuration and recovery states are in [the upload/storage runbook](pdf-uploads.md).

Review fix validation (2026-12-02): **79 targeted cases passed; 1656 passed, 0 failed, 38 skipped in 135.19 seconds, exit 0** for the final complete offline suite. The 38 skips are existing PostgreSQL nodes without opt-in; overlapping runs are not added. Ten new cases include actual blocked PDF probes, forced service-parent death during wait and immediately after creation, file-handle release, maintenance recovery, fail-closed Job setup, unsupported-platform rejection and external hardlink preservation. Frozen pre-fix Windows code reproduced a surviving probe, retained file handle and deferred maintenance after 5 seconds. POSIX failure was established by source inspection only; the backend is disabled, with no native POSIX validation claim. Evidence and source fingerprints are in PaperPilot-Workspace/reports/stage-04b/20261202-review-lifecycle.

New dependencies are pinned pypdf 7.2.0 and python-multipart 0.0.34 and installed only in the stage-specific venv. Windows in-memory SQLite and temporary-file tests exercise upload permissions, real PDF probes, byte limits without trusted length, malformed inputs, duplicate competition, lost commit acknowledgements with and without persistence, Workspace delete rollback/outbox, cleanup retries, junction/hardlink rejection and actual process termination recovery. These tests do not validate native PostgreSQL locks, permissions, migrations, concurrent visibility or real network commit loss. Old native guards still authorize only the original three-table/0001 schema and explicitly reject new tables/revisions. The historical37/47 results are not acceptance for this feature.

Native five-table migration/reflection/least-privilege, upsert/row-lock contention, duplicate/revocation/delete races, commit uncertainty, file/disk faults and deployment filesystem durability require separate authorization and acceptance. Production deployment also requires private storage ACLs, one consistent root per DB, backup/restore of DB plus files, operator maintenance scheduling and capacity monitoring. Stage 04B was subsequently merged through PR #15; the following Stage 04C section records the new implementation.

## Stage 04C synchronous PDF text extraction (2026-12-03)

Stage 04B was merged through PR #15. Stage 04C starts from main 2e074123f2910e94b567673d3348b9cc1157a685 in its own feature/pdf-text-extraction worktree.

POST /api/v1/workspaces/{workspace_id}/documents/{document_id}/parse requires RESOURCE_UPDATE and an active JWT account. GET on the corresponding /pages route requires RESOURCE_READ, including viewers, with after_page 0–10000 and limit 1–20 (default 10). All page access is scoped through the authorized workspace Document. Parsing/page response models are independent of upload's pending-only response.

DocumentPage stores original physical page_number (starting at 1) and text under a composite Document/page primary key and CASCADE FK. Blank and image-only pages remain present. Metadata adds page count, has-text, parser version, fixed failure code and a run UUID. Complete no-text extraction is ready with no_text and an OCR recommendation; it does not invoke OCR. Normalization converts CRLF/CR to LF, removes NUL and other C0 controls except TAB/LF, replaces unpaired surrogates, and uses Unicode NFC.

Lock order is filesystem object lease -> existing User/Workspace/Member locks -> Document row. Claim and publication are separate short transactions. The supervised extractor holds no DB connection or row lock. Final authorization and run UUID checks precede one atomic publication of all pages and ready; deletion races never recreate missing metadata. Unknown commits preserve actual pages/status for a later locked retry. A live lease produces conflict; an idle lease permits reclaiming interrupted processing with a new UUID without an age-based takeover. Late UUIDs cannot publish. Complete ready results are reused. Legacy ready rows without extraction metadata return a fixed unavailable response for reads and can be repaired through an authorized parse request.

Extraction reuses pypdf 7.2.0 and the Windows 10+/Server 2016+ parent-owned atomic Job launcher. Only input/NUL/output handles and a minimal system environment reach the worker. Enforced bounds cover wall time, process memory/count, pages, per-page characters, total characters and encoded output. Output is bounded JSONL in a delete-on-close temporary file with parent size monitoring and bounded frame decoding, avoiding an unbounded stdout buffer. Parent death kills blocked workers, releases handles and allows lease-based recovery. POSIX remains disabled.

Revision 20261203_0004 independently adds extraction metadata and document_pages after 0003. Historical revisions are unchanged. Downgrade destroys extracted text and attempt diagnostics and resets documents with parse run IDs to pending, retaining upload metadata, PDF objects and cleanup outbox.

Final accepted offline validation: **143 targeted passed, 0 failed; 1722 passed, 0 failed, 38 skipped**, exit 0. Full pytest time 117.91 seconds (XML 117.899); two SQLite expression-index reflection warnings are retained. The skips require native PostgreSQL authorization. Runs overlap and are not added. Evidence: PaperPilot-Workspace/reports/stage-04c-20261203-000238. Status: PASS_OFFLINE_READY_FOR_INDEPENDENT_REVIEW.

Native PostgreSQL acceptance remains outstanding for six-table migrations/reflection/privileges, atomic page publication, READ COMMITTED visibility, cleanup/Document lock ordering, authorization/deletion races, uncertain commits, cross-process recovery and storage durability. Existing native guards remain pinned to three tables/0001 and reject the new schema. No operational PostgreSQL access or migration was performed. OCR, layout analysis, embeddings, RAG, background platforms and Stage 04D UI/list/download/delete remain outside this stage. Full contracts and recovery instructions are in [the text extraction runbook](pdf-text-extraction.md).

## Stage 04D document library and browser workspace (2026-12-03)

Stage 04C was reviewed and merged via PR #16 as main 6890ebefc514f65b2cf90436928d3a8f89ac799d (delivered feature commit b66d06fa0ed65d02ab9e0b500f09e790c4bafe8a). This stage uses a separate feature/document-library-ui worktree from that main. Six business tables and revision 0004 already suffice; no migration or historical revision changes are needed.

The library GET collection/detail/download routes use RESOURCE_READ, including viewers. DELETE uses RESOURCE_DELETE (owner/admin). All queries revalidate the active account and scope Document by the authorized Workspace. Missing documents, nonmembers and cross-workspace IDs share the existing inaccessible 404 contract. Eager public DTOs admit all four parsing states, omit storage/run details and never load relationships during response serialization. Collection order is created_at/id descending with bounded limit/offset; pages are fetched separately.

Download preparation does an initial authorization read, then acquires directory protection and the exclusive object lease. A second short read revalidates authority and Document identity, holding a shared Document row lock only while opening the protected descriptor. The read session is closed before response delivery. Fixed-size chunks use this descriptor, with metadata size validation, private/no-store PDF headers and an encoded UTF-8 attachment name. Missing/unsafe objects retain their metadata and return fixed 503; active leases return 409. An idempotent, thread-safe close-on-register owner spans synchronous preparation and the entire ASGI response, including cancellation before a response is invoked, header/body send failures and disconnects.

DELETE never waits for a file lease or requires storage configuration. Its short transaction follows User -> Workspace -> Member -> Document locks, records the key in the independent cleanup outbox, and deletes the Document with FK page cascade. Both changes commit or roll back together. Unknown acknowledgement returns fixed 503 without file compensation. Already admitted downloads can finish; new requests after deletion are 404; maintenance preserves active leases. The existing lease-before-cleanup-lock protocol and parse run identity prevent deadlock reversal and resurrection. Actual native PostgreSQL lock behavior still requires acceptance.

The Next.js client implements login/logout, Workspace choice/creation, document metadata, upload, parse/retry, original-page text navigation, download and native-dialog deletion. Official auth endpoints remain responsible for password verification and JWT creation. Sessions/tokens exist only in memory; refresh requires login. User/Workspace/Document scope keys, abort controllers and generation checks discard delayed results and stale unauthorized responses. Role controls are hints; server refusals refresh permissions. Filenames/text use React text rendering. Blob downloads keep JWT in the request header, then revoke the temporary attachment URL. Health checks remain at /status.

Normal builds call the configured NEXT_PUBLIC_API_BASE_URL and display request failures. The separate loopback-only synthetic Node API is used solely by isolated browser tests; explicit mock builds display a test-environment banner. No production fallback imports mock data. Next 16.4.6 and React 19.3.0 remain pinned; installed Next documentation was read before implementation. Playwright 1.58.2 is the only added test dependency.

Validation: 61 library directed tests passed; the final complete backend suite passed 1783, skipped 38 and failed 0 in 142.01 seconds, exit 0, with the two existing SQLite expression-index reflection warnings. Genuine ASGI, memory SQLite, synthetic valid PDFs and temporary Windows storage cover permission matrices, streaming cancellation/failure, outbox atomicity/unknown commits, deletion/parse races, parent-kill recovery and old uploads/cleanup. No PostgreSQL connection or operational maintenance was used.

ESLint, TypeScript and production build pass. Six browser scenarios and two client-scope cases under both real Edge desktop and mobile-emulation configurations yield 16 passed. UI interactions use a clearly identified synthetic API; they do not validate the formal JWT/database implementation. Browser testing caught and fixed an unbound native fetch receiver, then corrected tests which ambiguously matched the Next hidden route announcer. All failed and final logs are retained.

Native acceptance must separately cover six-table schema/least privileges, migrations, READ COMMITTED visibility, shared/exclusive and outbox lock contention, revocation/deletion/parse races, uncertain commits, cross-process service recovery, real network disconnects and deployed storage durability. The old PostgreSQL guards still authorize only three tables/0001. Storage remains Windows 10/Server 2016+ only. OCR, embeddings, LLM/RAG, refresh tokens, background platforms and Stage 05 are excluded. See [the document library runbook](document-library.md) for configuration, API contracts, recovery and downgrade boundaries. Status: PASS_OFFLINE_READY_FOR_INDEPENDENT_REVIEW; Git delivery is not authorized in this round.


## Stage 05A document chunks (2026-12-03)

PR #17 merged Stage 04D at main `297fce2cf0767627b0e26527b1e7f1b548b69693`.
Revision 0005 adds document_chunk_generations and document_chunks, making eight business tables.
A generation row owns the public result UUID, source parse version/internal run UUID,
ordered per-page fingerprints, source/config digests, splitter version, count and generated_at.
Its absence means never generated; a row with count zero is successful empty output.
Validity is derived against current ready source and server settings, without changing Document.status.
Chunks have a composite page FK and generation FK; document/page removal cascades to chunks.
The unique (document_id, ordinal) index supports stable bounded reads.

Generation takes a bounded source snapshot in a short transaction, releases its connection,
splits outside the transaction, then rechecks authority/source/config/result version and
publishes all chunks and metadata in one transaction. GET takes the same existing
User -> Workspace -> Member -> Document locks and materializes its entire bounded DTO
before releasing them, keeping version/count/text/validity consistent at READ COMMITTED.
This serializes same-workspace operations for correctness; native PostgreSQL contention
and lock semantics still require separately authorized acceptance.
A failed commit returns fixed 503 with no compensating deletion; an idempotent locked retry
resolves the actual database state. No file lease or cleanup protocol changes are introduced.

The frontend remains byte-identical to the final Stage 04D pagination review evidence;
its historical 26 browser passes and static/build checks are reused only after fingerprint comparison.
Full contracts, resource rationale and downgrade/rebuild instructions: [document chunks](document-chunks.md).


## Stage 05B embedding publication

`document_embedding_generations` retains one source/model/config-bound result per
document; `document_chunk_embeddings` binds chunk ID + document + chunk version
to that result with composite foreign keys. PostgreSQL uses public.VECTOR(1024),
with explicit SQLite JSON adaptation only in offline tests. Revision 0006 adds
these tables and the necessary unique chunk identity/version key; 0001-0005 are
unchanged. No extension installation or ANN index is automatic.

Generation reuses Stage 05A source validation and User -> Workspace -> Member ->
Document locks. The bounded snapshot is materialized before releasing its
session; opt-in DashScope HTTPS batches run without a DB connection. Final
revalidation and publication are atomic, source/config/result-version fenced,
and commit-unknown failures perform no compensating deletion. Chunk rebuild
invalidates embedding generations in its own transaction, including zero rows.
GET exposes safe metadata and checks source/completeness/config without calling
the provider. Detailed contracts and unverified native/production boundaries are
in [document embeddings](document-embeddings.md).


## Stage 05D stateless trusted RAG

Stage 05C merged in PR #20; baseline main is 90c11102e8ac15496059f5452a4f6d3b66f924a1.
POST /api/v1/workspaces/{workspace_id}/qa reuses production JWT and RESOURCE_READ,
then the existing Search service. An internal snapshot handoff is captured in the
same transaction as ranking; the public Search API remains unchanged.

Search releases its DB connection before query embedding. QA builds a bounded JSON
context and deterministic source mapping, rechecks authority/source/generation/config
in a short transaction, releases it, then runs an independent opt-in DeepSeek JSON
completion. Strict output/citation validation and another short transaction prevent
publication of revoked, deleted, replaced or semantically incompatible sources.
Citations are server-owned SearchHit DTOs; generated metadata is never accepted.

Two process-local chat admission slots reuse the embedding owned-worker drain lease;
timeouts do not release admission before actual provider/executor cleanup. There are
no new tables, migrations, dependencies or persisted questions/answers. Fake provider
and MockTransport tests are offline evidence, not real Chat or PostgreSQL QA acceptance.
Full limits, errors, cancellation boundaries and examples: [RAG API](rag-question-answering.md).


## Stage 06 frontend workbench

Next App Router static pages share a client ResearchProvider for memory-only auth and workspace scope.
The existing scoped ApiClient is reused, with pre-fetch layout-effect activation, generation fences,
per-operation abort/deadline and no retry. Explicit workspace/session changes dispose old clients and
remount keyed page state. No backend, database schema, provider or authorization change is needed.
Library processing uses existing parse/chunks/embeddings APIs. Search and Assistant preserve null versus
empty document scopes and UTF-8 budgets. Server-owned citation mapping links React-text answers to source
metadata and authenticated Blob PDF snapshots with cleanup; no active Markdown or provider credentials.
The original library remains at /legacy-library; test-only loopback fixtures extend its existing Mock API.
See [the frontend runbook](frontend-research-workbench.md) for actual API contracts, role matrix, routing,
state lifetimes, test commands, preview setup and unverified live integration boundaries.
