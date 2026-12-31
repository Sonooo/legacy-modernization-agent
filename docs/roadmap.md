# Modernization roadmap

## Available now

All phases **P0 through P19** are implemented with regression tests covering synthetic and disposable local environments (PGlite, loopback MongoDB 7.0.14 replica set, Chrome Playwright, and isolated npm/pip packaging) plus live disposable Docker database checks (PostgreSQL 17 `test_decoding` logical CDC, MySQL 8.4, SQL Server 2022, and Oracle AI Database 26ai Free `23.26.4.0.0` Flashback `AS OF SCN`). Live production databases remain untouched; external CI/cloud targets (LogMiner/GoldenGate on licensed ARCHIVELOG Oracle instances and macOS/Linux runners) are explicitly flagged below.

## Delivery sequence

| Phase | Feature | Dependency | Completion test | Status |
| --- | --- | --- | --- | --- |
| P14 | Incremental data synchronization | P12 and P13 staging | Replay a change stream twice and reconcile identical results | Implemented (`core/incremental.cjs`, `core/postgres-cdc.cjs`, `packaging/sync.test.cjs`) |
| P15 | Guided business review | Existing rules, questions and approval fingerprints | A reviewer can resolve an item, see its impact and invalidate stale approval | Implemented (`core/business_review.py`, `scripts/business_review.py`, `tests/test_business_review.py`) |
| P16 | Migration operations dashboard | Read-only dashboard and P14 events | Recover an interrupted staging job from the UI without duplicate writes | Implemented (`modernize_dashboard/operations.py`, `server.py`, `app.js`, `tests/test_operations_dashboard.py`) |
| P17 | Cutover and recovery | P14, P15 and P16 | Rehearse a switch and a rollback with writes on both sides | Implemented (`core/cutover.py`, `tests/test_cutover.py`) |
| P18 | Enterprise distribution and governance | Package and workspace boundaries | Run a signed, offline installation through a full audit | Implemented (`core/governance.py`, `scripts/governance.py`, `.github/workflows/release-matrix.yml`, `tests/test_governance.py`) |
| P19 | Additional database and language adapters | Stable adapter contracts | A new adapter passes the same conformance suite as existing adapters | Implemented (`core/adapters.py`, `tests/conformance/adapter_conformance.json`, `tests/test_adapters.py`) |

Keep the monitoring interface read-only unless `--enable-operations` is passed with operator tokens. Require a successful P17 rehearsal before production traffic changes.

## P14 · Incremental synchronization

- [x] Establish a consistent snapshot boundary and persist source identity, schema version and last acknowledged change position.
- [x] Implement PostgreSQL logical change capture first. Validate the chosen Oracle capture method against database version, privileges, licensing and log retention. *(Verified live against disposable PostgreSQL 17 `wal_level=logical` / `test_decoding` slot with replay deduplication and reconciliation, and against disposable Oracle AI Database 26ai Free `23.26.4.0.0` for Flashback `AS OF SCN` staging/verify/rollback and `validateOracleCapture()` preflight. Oracle CDC LogMiner/GoldenGate/Flashback paths are hardened with `probeOracleCapabilities`, `buildLogMinerRangeSql`, `collectOracleLogMinerChanges`, and `classifyOracleCdcError` with regression tests; Oracle Free defaults `NOARCHIVELOG`/no supplemental logging/`undo_retention=900`, so live LogMiner/GoldenGate execution on a licensed `ARCHIVELOG` instance remains external.)*
- [x] Apply inserts, updates and deletes in transaction order. Deduplicate replayed events and handle primary key changes.
- [x] Rebuild impacted MongoDB parents when embedded children change or move. Preserve reference integrity (including updating child FK fields when a parent primary key changes).
- [x] Track lag, throughput and retry counts. Pause on schema drift, missing logs or failed reconciliation.
- [x] Test disconnects, partial commits, duplicate events, deletes, expired positions, transient retries and resnapshot recovery.

## P15 · Business review

- [x] Add search and filters by module, rule type, review status and unresolved question.
- [x] Show source lines, branch outcomes, proposed target behavior and related tests side by side.
- [x] Save answers, mapping edits and deprecation reasons with reviewer identity, timestamps and conflict checks.
- [x] Separate review from approval. Require authorization, record the exact plan fingerprint and invalidate stale sign-off.
- [x] Test competing edits, unauthorized decisions, missing evidence and review preservation after unrelated source changes.

## P16 · Operations dashboard

- [x] Add authenticated operator roles before exposing write actions. Keep monitoring available separately.
- [x] Stream per-job row totals, verified totals, throughput, change lag and last successful checkpoint (`GET /api/events` SSE + polling).
- [x] Add job details, filtered failure summaries and redacted evidence exports.
- [x] Support pause, resume and retry with idempotent requests and workspace locks.
- [x] Test reconnects, browser refresh, duplicate commands, stale sessions, mobile layout and keyboard navigation.

## P17 · Cutover and recovery

- [x] Define a checklist for write freezes, outstanding changes, backup verification, health checks and explicit owner sign-off.
- [x] Require matching data, API, authorization and browser evidence for the deployed revision.
- [x] Rehearse shadow traffic and a small controlled rollout. Define thresholds that stop expansion.
- [x] Implement separate recovery paths before and after the first destination write. Reconcile reverse changes before restoring source traffic.
- [x] Record recovery time, accepted loss limits, measured loss and signed drill evidence. Staging cleanup is never a production rollback.

## P18 · Enterprise distribution and governance

- [x] Define clean npm and pip installation CI matrix on Windows, macOS and Linux across supported architectures (`.github/workflows/release-matrix.yml`; executed locally on Windows x64).
- [x] Produce signed manifests (HMAC-SHA256), checksums, license inventory and dependency inventory (`scripts/governance.py`).
- [x] Integrate managed secrets (`env://`, `file://`, `vault://`), least-privilege account checks, configurable retention and redacted audit exports.
- [x] Verify a complete offline upgrade and downgrade without losing historical evidence or manual edits.

## P19 · Adapter ecosystem

- [x] Specify contracts for discovery, planning, conversion, resumable execution and verification.
- [x] Publish fixtures covering precision, Unicode, time zones, composite keys, cycles and invalid data (`tests/conformance/adapter_conformance.json`).
- [x] Prioritize SQL Server and MySQL connectors using project demand. Evaluate Java and .NET analysis separately from code generation. *(Adapter catalog/type/cycle/diagnostic smoke-tested live against disposable `mysql:8.4` and `mcr.microsoft.com/mssql/server:2022-latest` Docker containers.)*
- [x] Require confidence reporting, unsupported-case diagnostics and adapter compatibility tests before advertising support.
