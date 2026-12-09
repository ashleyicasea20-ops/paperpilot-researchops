# Frontend research workbench (Stage 06)

The existing Next.js application is extended rather than replaced. Next 16.4.6, React 19.3.0,
TypeScript and Playwright 1.58.2 remain pinned. No new dependency or backend migration is required.
The original library component is retained at `/legacy-library` only when `NEXT_PUBLIC_TEST_MODE=mock`.
Unflagged production builds temporarily redirect (HTTP 307) that route to `/library`; its independent session is never exposed in production.

## Routes and API map

| Page | API / capability | Contract and permission |
| --- | --- | --- |
| Sign in / registration on protected routes | POST `/api/v1/auth/register`, POST `/api/v1/auth/login`, GET `/api/v1/auth/me` | Existing email/password policy; register then sign in; strict memory-only access token |
| Dashboard | GET `/api/v1/workspaces`, GET `/documents?limit=5&offset=0` | Server `total` is the workspace count, never the recent-page length; recent list only, no fabricated embedding totals |
| Workspace shell / Settings | GET/POST `/api/v1/workspaces`, GET/PATCH/DELETE `/api/v1/workspaces/{id}` | Effective role from server; rename owner/admin, deletion owner with confirmation; paginated list and creation |
| Members | GET/POST `/workspaces/{id}/members`, PATCH/DELETE `/members/{user_id}` | Existing user UUID only; no invitation emails. Owner may manage admin/editor/viewer; admin may manage editor/viewer; no self/owner changes |
| Library | GET/POST `/workspaces/{id}/documents`, GET/DELETE `/documents/{did}` | Multipart `file`, 20 MiB conservative client cap, server remains authoritative. Read all four roles; create/update owner/admin/editor, delete owner/admin |
| Text / processing | POST `/documents/{did}/parse`, GET `/pages`, GET/POST `/chunks`, GET/POST `/embeddings` | Explicit steps only; current status/versions, manual refresh; no automatic paid requests or retries |
| Search | POST `/workspaces/{id}/search` | `query`, `top_k`, `document_ids`; actual SearchHit contract |
| AI Assistant | POST `/workspaces/{id}/qa` | `question`, `top_k`, `document_ids`; `status`, `answer`, `citations`, no stream or saved conversation |
| Citation / PDF | Server Citation extends SearchHit; GET `/documents/{did}/download` | Authorized fetch with header, memory Blob URL, page fragment, exact excerpt/offset/version display |
| Settings system status | GET `/api/v1/health` | Public API health only, no database readiness request or private deployment/credential interface |

Paths below `/workspaces` above have prefix `/api/v1`. All document access remains scoped to the selected
workspace. Citations use server `text`, `chunk_result_version`, `embedding_result_version` names.
Backend ownership, source identity, native rank and version checks are not reimplemented in the browser.

## Local setup

From `worktrees/paperpilot-stage-06/frontend`:

```powershell
npm.cmd ci
npm.cmd run dev -- --hostname 127.0.0.1 --port 3100
```

The default API base is `http://localhost:8000`. `NEXT_PUBLIC_API_BASE_URL` is a public API origin,
not a provider endpoint. Configure backend CORS for the actual frontend origin. A public value is embedded
at build time; rebuild after changing it. No supplier keys or database credentials belong in frontend environment.
Normal production compilation omits `NEXT_PUBLIC_TEST_MODE` entirely.

```powershell
npm.cmd run typecheck
npm.cmd run lint
npm.cmd run build
npm.cmd run start -- --hostname 127.0.0.1 --port 3100
```

The production build validates compilation, not a live backend or model integration.
Formal end-to-end backend integration requires an independently authorized running development API/database
and any new model budget; historical acceptance cluster 55435 and consumed 05B/05C/05D budgets must not be used.

## Isolated Mock preview and browser tests

Terminal A, from the same frontend directory:

```powershell
node tests/mock-api.mjs
```

Terminal B:

```powershell
$env:NEXT_PUBLIC_API_BASE_URL='http://127.0.0.1:8766'
$env:NEXT_PUBLIC_TEST_MODE='mock'
npm.cmd run dev -- --hostname 127.0.0.1 --port 3100
```

Open `http://127.0.0.1:3100`. A persistent **ISOLATED MOCK API · SYNTHETIC DATA ONLY** banner identifies
this mode. Test login: `owner@example.test` / `Synthetic-Only-Password`; `viewer@example.test` is read only.
The legacy fixture also accepts its prior test-only password. Mock code lives only under `tests/` and is never
imported by application code. It binds 127.0.0.1, has no database/model client and generates only synthetic data.
The mock lifecycle is not an actual PDF parsing, JWT verification or provider acceptance test.
For English synthetic fixture titles, tests call the separate `/__test__/research-mode` endpoint after reset.

Terminal C:

```powershell
npm.cmd run test:e2e
```

Tests use an existing installed Edge, desktop and iPhone 13-sized emulation. The tests do not install browsers.
Set `PAPERPILOT_E2E_REPORT` to a separate report directory to keep output outside the business checkout.
Stop servers with Ctrl+C in their own terminals. The task's acceptance runner uses a separate Windows Job to
own and terminate only its servers/browser children, and verifies ports 3100/8766 close afterward.

## Architecture and state isolation

`library-api.ts` remains the shared transport: one scoped client, no-store, header-only Bearer auth,
credentials omitted, no-referrer, AbortController/deadline and generation checks, fixed errors, no retries.
Its existing public constructor remains compatible; a callback setter and cancellable blob options support
provider lifecycle ordering and document previews.

`ResearchFrame` renders the App Shell once from the root layout. The root pathname explicitly gates inactive route content so Next 16 cached Activities cannot retain duplicate workbenches. Protected pages opt out of instant-navigation validation with documented `instant=false`, as their contents depend on client-only authentication.

`research-state.tsx` provides memory-only session and workspace selection across Next client navigation.
API activation happens in layout effects before child passive fetches. Session-key-bound 401 callbacks cannot
expire a later login. Logout synchronously disposes both clients and clears user/workspace state. Workspace
switch synchronously disposes the old scoped client and remounts the keyed workspace/page subtree, discarding
library details, questions, answers, citations and Blob previews. In-flight requests receive abort and stale
results are rejected even if transport ignores abort. No browser storage, service worker or persistent cache
holds tokens or research results. Refreshing the browser requires signing in again.

Resources are bound to their exact API path. Forms use synchronous in-flight locks and disposable request
identity guards, preventing rapid duplicate submits. Cancel waiting aborts the client wait and invalidates its
result; the UI explicitly states the provider/server may still be working. Nothing claims immediate remote cancellation.
Refresh permissions reloads the authoritative workspace role. Buttons reflect backend RBAC; server authorization
is always required, including when a role changes during a request.

## Research workflow and safe output

1. Upload or drag a PDF into Library. Client checks extension, MIME, nonzero size and conservative 20 MiB cap;
   the server performs actual file validation and may enforce a lower configured cap.
2. Open details, parse PDF, build chunks, then explicitly confirm embedding generation. Each stage displays
   the server result. Current summaries are read with GET; no render/refresh triggers generation. No percentages
   are invented. Refresh after failures, unknown outcomes or version changes rather than automatically retrying.
3. Search or ask an independent question. Query/question must be nonblank, NUL-free valid Unicode and <=2048
   actual UTF-8 bytes. Top-K is integer 1–20. `document_ids=null` means whole authorized workspace, while `[]`
   means no selected documents; selection never expands automatically. Max 32 explicitly selected IDs.
4. Inspect answer citations. The browser checks presentation shape/mapping, but the backend owns trusted sources
   and validates authorization/version. Unknown or malformed citations fail the presentation entirely, rather than
   guessing a source. Model content and document text render as React text, without HTML/Markdown execution,
   active untrusted URLs or external images. No `dangerouslySetInnerHTML` or Markdown library is used.
5. A citation opens the server-returned document ID/page in an authenticated PDF snapshot and source text panel.
   No token appears in a URL. Every Blob URL is revoked on close/change/unmount; refresh reauthorizes access.
   A previously fetched copy cannot be retroactively revoked. Native PDF page-fragment navigation is best effort;
   verified source page/excerpt/offsets remain visible. No character-level highlight is fabricated.

The Assistant is non-streaming and stateless. It holds the current question/result only in page memory, does not
simulate typing or reasoning, and sends no previous messages as context. Navigating away clears that page result.
Clipboard access may be restricted by the browser; failure falls back to selecting the visible answer text.

## Known limits

No refresh tokens, email invitations, ownership transfer, OCR, persistent chat, SSE, Agent tools, model picker,
character-level PDF highlights, system-wide provider configuration, automatic factual entailment or production deployment.
Member management uses known existing user UUIDs because the backend exposes no safe user search/invite API.
Dashboard omits global embedding metrics because there is no reliable paginated aggregate endpoint.
Library status filtering explicitly applies only to the current page. Preparing a document can invalidate older
sources; backend 409 responses instruct the user to refresh. Search distance is displayed as distance, never a
probability or confidence percentage. Mock desktop/mobile tests are not real-model or live-database integration.

## Stage 06B review remediation

Workspace refresh first lists 100 entries and verifies an off-page selection with the existing authorized
workspace detail endpoint. Only explicit 403/404 causes fallback; network/service failures preserve selection.
Newly created workspaces are selected and then verified. Pagination uses a synchronous lock, raw server offset,
and list generation/abort guards, so refresh or session replacement rejects obsolete pages. Preserved selections
are not counted as another server page item. Real workspace switches still dispose the old research API scope.

The formal `/library` page now uses the legacy last-valid-offset rule, with at most one automatic recovery per
explicit navigation or refresh. A second concurrent shrink shows an error requiring manual refresh rather than
looping. Abort and workspace unmount fencing cover both the original and recovery request. Regression cases run
against both formal and legacy pages; legacy results alone are not evidence for the formal page.

Dashboard links carry both document and workspace IDs. The Library reads the current Next navigation search
parameters under Suspense and only applies a matching workspace link. Actual workspace switches/logout replace
the current URL to remove those parameters without adding a history entry; no backend authority is assumed.

Chunk GET `409 chunk_not_generated` alone is a normal empty state. Other chunk errors, and embedding permission,
service or network failures, appear as explicit errors next to that stage. Embedding normal summary states remain
server-derived. Manual refresh is available; no automatic retry or paid generation was added.

Additional Mock regressions: `tests/remediation.spec.ts`, `tests/research-pagination.spec.ts`.
Unflagged production-route checks: `playwright.production.config.ts`, `tests-production/routes.spec.ts`.
Run the latter against an unflagged `next build` / `next start`; browser API interception uses the loopback
synthetic API only. These checks do not demonstrate live backend authentication or database/model integration.
