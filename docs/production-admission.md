# Production admission and operations (Stage 07C-1)

[中文](production-admission-zh.md). This guide supersedes earlier stage-specific admission and migration instructions. Local Linux acceptance uses isolated Fake Providers. No cloud host, public HTTPS, real supplier connectivity or current supplier pricing has been validated.

## Identity and schema

Revision `20261210_0007`, parent `20261203_0006`, adds `admission_invites`, `admission_accounts`, `admission_counters`, `admission_controls`, `model_calls`, and `admission_rates`. It leaves existing users/data intact. Existing users receive normal member limits; demo grants restrict a user without granting any Workspace permission. Each demo invite creates an individual account; create a separate Workspace through normal RBAC. Expiry/revocation is rechecked on authenticated access, login and model admission, including old JWTs. Downgrade removes only the six new tables and loses their budget/audit history; never use it to reset a live budget.

Registration defaults to `closed`; `invite_only` requires a random one-use code. `open` and disabled controls are permitted only for explicit development tests and rejected in production. Invitations store only a SHA-256 digest. Redemption and user creation share one transaction and a row lock. The maintenance CLI prints the code only after its transaction commits; deliver it privately and do not record the command's output in logs, reports or URLs. Registration accepts it only in the JSON body; the UI does not persist it. A demo qualification expires by default after seven days and has independently bounded daily limits (defaults embedding 5/chat 2), further capped by normal user policy. Revocation does not delete private data or grant an operator cross-Workspace rights.

## Limits and configuration

The Compose names below map to `PAPERPILOT_ADMISSION_*` process settings shown in `backend/.env.example`; `.env.production.example` is the safe Compose template. Process settings do not automatically load a real dotenv file.

| Compose variable | Default / meaning |
| --- | --- |
| REGISTRATION_MODE / REAL_MODELS_ENABLED | closed / false |
| USER_EMBEDDING_CALLS / USER_CHAT_CALLS | 20 / 5 per user, UTC day |
| GLOBAL_EMBEDDING_CALLS / GLOBAL_CHAT_CALLS | 200 / 30, UTC day |
| LIFETIME_MODEL_CALLS | 1000 total reserved provider attempts, never daily reset |
| DAILY_MODEL_INPUT_BYTES | 2000000 global reserved UTF-8 bytes, UTC day |
| MODEL_INPUT_BYTES / MODEL_OUTPUT_TOKENS | 65536 bytes per attempt / 512 maximum chat output tokens |
| MODEL_CONCURRENT_CALLS | 2 active-reservation admission threshold; sequential QA exception described below |
| RATE_WINDOW_SECONDS / RATE_MAX_ROWS | 60-second fixed buckets / 10000 rows |
| RATE_REGISTER / RATE_LOGIN | 3 / 10 per source and bucket |
| RATE_UPLOAD / RATE_PARSE / RATE_EMBEDDING | 5 / 5 / 5 per authenticated user and bucket |
| RATE_SEARCH / RATE_QA | 15 / 5 per authenticated user and bucket |
| APP_SUBNET / CADDY_APP_IP | 172.30.71.0/24 / 172.30.71.10; choose nonoverlapping values per project |

All numeric settings are finite and validated; zero/unbounded budgets fail startup. Model enablement requires the provider's enabled setting, `REAL_MODELS_ENABLED=true`, and both persistent `all` and kind gates. Migration and restore leave gates false. Startup rejects unsafe production policy, retry settings and enabled chat output limits exceeding the admission bound. Fake runtime is available only in the separate acceptance image, never as a production provider.

Caddy overwrites `X-PaperPilot-Client-IP` using the actual remote peer and removes client forwarding headers. The backend accepts that one header only from the configured exact Caddy app-network `/32`; it ignores untrusted X-Forwarded-For/X-Real-IP. Do not add an unconfigured CDN/proxy. Rate keys are keyed hashes of normalized source/user/category, with no raw IP retention. PostgreSQL serializes shared counters across processes. Limits return 429 and Retry-After; unavailable admission storage fails closed. The rate mutex bounds rows and prunes old buckets during admission. CLI `prune` removes expired rate buckets, daily counters older than 90 days and eligible settled ledger rows older than 180 days; it retains lifetime, pending and reconciliation records. Schedule this maintenance using the same deployment identity; no scheduler was added.

## Model accounting contract

API requests, chunks, provider HTTP attempts, UTF-8 bytes, maximum output tokens and supplier usage are distinct. Every embedding batch, Search query embedding, RAG query embedding and chat attempt needs a durable reservation. QA reserves both stages before either provider is called; chat reserves its maximum request/output bounds even if actual text is smaller. A no-evidence QA can release the provably unused chat reservation. A document with several batches consumes several attempts. Production adapter retries are zero, and the low-level transports require an internal one-use permit. No database transaction remains open across the external provider request.

`reserved` is committed before transport, then `possibly_sent` is committed immediately before invocation. Success becomes `succeeded`. Known provider failures become `failed_may_bill`; timeout, cancellation, ambiguous failures become `reconcile`. A crash or failed settlement leaves `possibly_sent` durable. None of these sent/uncertain cases refund limits. Only a provably unused `reserved` attempt becomes `released_unsent` and returns its exact reserved counters. The restart never clears reservations or automatically retries a charged operation. Pending entries continue to consume concurrency and budget until an operator stops workers and reconciles them. Valid bounded supplier token usage can be stored as optional metadata; missing/invalid usage is unknown. The reserved bounds are not reduced to reported usage. There is no fabricated currency fee, price table or exact invoice reconciliation.

UTC quota windows use each attempt's **reservation time**, not transport or settlement time. Crossing midnight does not move or refund a reservation; a QA crossing midnight can have stages reserved on different days. This is an admission ledger, not the supplier's billing calendar.

The QA slot exception is narrow: only its second, sequential chat reservation excludes its own validated first reservation during admission. The two provider stages never run in parallel in one QA. Other callers count all `reserved`/`possibly_sent` rows, including both QA rows; this conservative policy can temporarily underutilize capacity and is not a general one-row-per-QA grouping guarantee. At threshold 1 a QA can pre-reserve its two rows but no ordinary call or second QA can enter. At threshold 2 an ordinary operation and a QA can share execution capacity; if the pair reserved both rows first, another call waits until a stage settles. Mixed real-PostgreSQL concurrency and phase-boundary tests enforce these semantics without changing the reviewed accounting design.

User quota API `GET /api/v1/admission/me` returns only that user's embedding/chat limits, used values, enabled state and UTC reset time; it never exposes global budget or another user. `GET /api/v1/auth/policy` returns the public registration mode. The UI refreshes quota after work, supports manual refresh, discards stale account/workspace results and displays safe 429/disabled messages without automatic paid retries.

## Unified operator entry

Run all commands from this checkout. Use the same exact project, env file and mode every time. Production always selects both base and production Compose files for config/build/start/status/logs/migrate/backup/restore/stop/clean. Development is the explicit default for old local workflows. Acceptance is separate. Production `--local-simulation` adds the loopback HTTP overlay for testing only; omit it for an authorized real domain/ACME deployment. It does not prove public TLS.

```text
python deploy/manage.py config --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py build --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py start --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py status --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py logs --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py migrate --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py backup --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG --backup-dir NEW_PRIVATE_BACKUP
python deploy/manage.py restore --mode production --project DIFFERENT_NEW_PROJECT --env-file NEW_PRIVATE_CONFIG --backup-dir VERIFIED_BACKUP --confirm DIFFERENT_NEW_PROJECT
python deploy/manage.py stop --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
```

Use the same host entry for maintenance so the parsed project, project lock, derived deployment identity, Compose files and env file stay identical (replace placeholders, do not paste secrets). There is no public administration endpoint and no role escalation for the runtime user. `--cli` must be last; everything following it belongs to the maintenance CLI:

```text
python deploy/manage.py admission --mode production --project paperpilot-YOUR_PROJECT --env-file PRIVATE_CONFIG --cli invite-create --purpose demo --hours 24 --uses 1 --demo-days 7 --embedding 5 --chat 2
```

Use the same prefix for `invite-list`, `invite-revoke INVITE_UUID`, `demo-revoke USER_UUID`, `status`, `calls`, and `prune`. Do not log `invite-create` output. Emergency: run `models all disable`; kind-specific `models embedding disable` / `models chat disable` also persist. This rejects new admission and rechecks before invocation, but cannot retract a provider request already admitted/sent. To end in-flight activity, stop writers and inspect unsettled ledger entries.

After restore, keep model gates disabled. Reconcile supplier/out-of-band usage since backup, then run `reconcile-lifetime --at-least CONSERVATIVE_TOTAL` to raise (never lower) the lifetime floor. Reconcile daily usage and demo/invite eligibility against post-backup activity as well; the CLI does not reconstruct lost external facts. Wait for a fresh UTC day or apply a separately reviewed policy if the restored daily snapshot understates usage. With all model workers stopped, `reconcile-call CALL_UUID --workers-stopped` clears active admission to conservative `reconcile` without refund. After the verified restore has also been acknowledged with the host recovery-confirm command below, and after verifying finite budget/configuration and qualifications, explicitly run `models embedding enable --reconciled`, `models chat enable --reconciled`, then `models all enable --reconciled`. The flag acknowledges operator reconciliation; it is not automatic proof that external bills match.

## Backup/restore and locks

Each `manage.py` operation parses arguments once, rejects repeated value options (including duplicate identical projects) and ambiguous abbreviations before locking, and supports `--project=paperpilot-name`. The same validated project obtains the lock and constructs Compose commands; rendered project, deployment identity and read-only state bind are verified again. The OS advisory lock is keyed by canonical checkout root/project across modes; different projects are independent. Windows uses msvcrt and Linux flock. Process death releases the kernel lock; an inert lock file is safe. Always use the canonical entry; raw Docker, another checkout/host and external DB writers are outside that lock. Raw backend startup/enable/provider paths still enforce the recovery barrier independently.

## Durable recovery barrier

`manage.py initialize` (or first `start`) creates `.runtime/recovery/PROJECT/state.json` only after proving the project's database/PDF volumes do not exist. The host owns this protected directory (Windows ACL or POSIX write protection); backend mounts it read-only at `/run/paperpilot-recovery`. `PAPERPILOT_DEPLOYMENT_PROJECT`, the derived canonical-checkout/project `PAPERPILOT_DEPLOYMENT_ID` and `PAPERPILOT_RECOVERY_STATE_DIR` are internal deployment settings, not supplier secrets. `manage.py` supplies the identity and validates the binding. Do not set it to an arbitrary value, copy another deployment's state, or delete/recreate it. Missing/malformed/mismatched state fails closed. An existing data volume or initialized directory cannot be silently adopted after state loss; preserve evidence and use a different empty project.

Before pausing writers or any destructive restore/downgrade, restore atomically writes and flushes `restoring` outside the database and private PDF volume. Stage updates identify pg_restore, migration, model disabling, PDF import and consistency verification. Caught faults persist `failed`; hard termination leaves `restoring` and the last completed stage marker. Old dumps cannot replace this file. It survives application/container recreation. Ordinary `start` never clears it. Backend bootstrap and every business HTTP request, model CLI enable, reservation, pre-send transition and real transport permission check reject unfinished recovery. A live health endpoint alone does not indicate business readiness.

Windows atomic replacement retries only sharing/access violations for at most eight attempts with bounded waits. Permanent failure retains the previous durable barrier and fails closed; it never substitutes an in-memory success or removes state. The diagnostic stage is the last durably recorded stage, not proof that the interrupted command completed.

Only successful DB restore, migration, PDF import, revision/row/file consistency and a fresh query proving all three model gates false allow the host to persist `verified`. This permits a controlled business start; it does not enable models. Registration is forced closed and model enable/send remains blocked until explicit host admission acknowledgment. No automatic rollback deletes the source, backup or partial target. PostgreSQL and PDF storage are not an atomic cross-media transaction.

Diagnose interrupted recovery with `python deploy/manage.py recovery-status --mode production --project PROJECT --env-file PRIVATE_CONFIG`, then scoped `logs`/`status`. Keep failed targets stopped and retain their state/data. Acknowledge is refused for `restoring`/`failed`; do not remove state or use normal `start` to retry a partial target. Fix the cause and restore the verified backup into a different newly initialized empty project. Normal restore performs the complete verification before writing `verified`, after which `start` is allowed with models still false.

Keep ingress private/restricted while reconciling accounts. Old backups can roll back invite uses, revoked invitations, demo revocations/expiry changes and user state in addition to spend. Compare with retained out-of-band audit records; revoke every restored invite/demo whose validity cannot be established, issue fresh individual invitations only after review, and retain `REGISTRATION_MODE=closed` where uncertainty remains. Check supplier/out-of-band usage and raise lifetime floors; reconcile daily usage or wait for a new UTC window as described above. The application cannot reconstruct lost external facts.

When all three model gates are still closed and both budget and account admission have been reconciled, execute:

```text
python deploy/manage.py recovery-confirm --mode production --project PROJECT --env-file PRIVATE_CONFIG --confirm PROJECT --reconciled
```

This only acknowledges a **verified** restore and releases the additional registration/model-admission hold; it keeps DB model gates false. Explicit per-kind/all `models ... enable --reconciled` is still required through `manage.py admission ... --cli`. The acknowledgment asserts operator work, not automatic supplier reconciliation. Preserve the state directory across deployments/backups of deployment configuration. Scoped `clean` does not clear it, and deleting state is not a supported recovery action. These are local Linux fault tests, not public production incident acceptance.

Restore validates exact confirm, identity, strict manifest, regular input files, streaming SHA-256, private verified snapshots, full read-only PDF archive and available space before stopping business writers. Snapshot space uses exact source sizes plus 64 MiB; private and DB target checks use five times archive/dump sizes plus 64 MiB each. DB expansion is estimated and concurrent disk consumers can still exhaust space. Empty DB/volume checks run before stop and again after stop; only the four disabled bootstrap control rows are tolerated. Existing archive limits (100 MiB/object, 2 GiB total, 100000 objects) and no-link/path rules remain enforced.

Restoring a schema-6 backup into an empty schema-7 target first removes only the target's new empty tables after both empty checks, restores old data, then upgrades to revision 7. Partial admission schema manifests are rejected before stopping. New backups preserve ledger/counters. Both cases forcibly disable all model gates after migration. Database/PDF consistency verifies object hashes, row counts and revision, allowing only new empty tables/four disabled controls when restoring an old backup. Failures after destructive restore record partial state and keep services stopped. Backup also leaves writers stopped; explicit start is required. Never use an old backup to reset spend. Retain offline evidence and recheck budgets/qualification before enablement.

Before public deployment: authorize host/domain/DNS/TLS work, set independent strong secret files, configure actual limits and provider output bounds, establish supplier-side spending controls, reconcile budgets, prepare invitations, validate real pricing/connectivity with separate authorization, and arrange scheduled backup/retention/monitoring. This stage performed no real model calls.
