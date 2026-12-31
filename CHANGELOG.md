# Changelog

All notable changes to this project are documented in this file.

## [0.2.0] - 2027-01-01

### Added
- **Full npm ↔ Python/pip CLI parity:** Added `modernize_cli` (`modernize` entry point + `python -m modernize_cli`) and `packaging/stage_python_runtime.py` so `legacy-modernization-dashboard` ships the full engine under `modernize_cli/runtime/` without polluting top-level `site-packages`.
- **18 matching CLI commands across both packages:** Added `review` (P15 guided business review) and `governance` (P18 SBOM, signing, verification, redacted audit export & retention) to `bin/modernize.cjs` and `modernize_cli/cli.py`.
- **`modernize setup --node-deps`:** Opt-in installation of pinned Node DB/AST/E2E dependencies into `~/.modernize/node` for pip installs (pure-Python lifecycle, review, governance, dashboard, `init --example`, and `status` work with zero Node deps).
- Added `tests/test_python_cli_parity.py` and updated `.github/workflows/publish.yml` and `.github/workflows/release-matrix.yml` to stage `modernize_cli/runtime/` before wheel/sdist builds.

## [0.1.1] - 2027-01-01

### Fixed
- **PyPI & npm README screenshots and links:** Converted relative image paths (`docs/assets/*.png`) to absolute `https://raw.githubusercontent.com/Sonooo/legacy-modernization-agent/main/docs/assets/*.png` URLs and relative documentation/source links to absolute GitHub URLs so screenshots and links render properly on PyPI and npm.
- Updated Quick Start with direct `npm install -g legacy-modernization-agent` and `pip install legacy-modernization-dashboard` commands and live registry badges.

## [0.1.0] - 2026-12-31

### Added
- **P0–P13 Modernization Lifecycle & Data Staging:** Static parsers for COBOL, procedural SQL, JavaScript, TypeScript, JSX, and MERN; deterministic v3 rules & workflow extraction; client approval gate (`exit 2`); NestJS/FastAPI/Next.js generation & adoption; read-only database discovery/profiling/planning; transactional PostgreSQL and MongoDB staging with Oracle Flashback `AS OF SCN` and rollback.
- **P14 Incremental Data Synchronization:** `core/incremental.cjs` and `core/postgres-cdc.cjs` with committed transaction ordering, deduplication, PK-change handling, MongoDB embedded parent rebuilds, drift/expiry pausing, transient retries, and stock PostgreSQL `test_decoding` support (schema filtering, quote unescaping, `TIMESTAMPTZ` normalization, PK-only `UPDATE`/`DELETE` `before` images).
- **Oracle CDC Hardening:** Added `parseOracleMajorVersion`, `compareScn`, `classifyOracleCdcError`, `ORACLE_CAPABILITY_SQL`, `probeOracleCapabilities`, `buildLogMinerRangeSql`, `parseOracleLogMinerRow`, and `collectOracleLogMinerChanges` (`CSF=1` continuation reassembly, `ROWID` stripping, rollback discard, foreign schema filtering, DDL drift detection, and PDB/CDB/supplemental-logging/GoldenGate/Flashback validation).
- **P15 Guided Business Review:** `core/business_review.py` and `scripts/business_review.py` with search/filters, conflict checks, reviewer provenance, and plan-fingerprint approval invalidation.
- **P16 Operations Dashboard:** Read-only by default (`modernize_dashboard`), with opt-in `--enable-operations` RBAC/CSRF auth, SSE `/api/events`, job details/failures/redacted exports, and idempotent pause/resume/retry with workspace locking.
- **P17 Cutover & Recovery:** `core/cutover.py` checklist gates, shadow rollout thresholds, pre-write vs post-write reverse-sync rollback paths, and signed drill records.
- **P18 Enterprise Distribution & Governance:** `core/governance.py`, `scripts/governance.py`, HMAC-SHA256 signed manifests, SBOM export, managed secret refs (`env://`, `file://`, `vault://`), offline upgrade/downgrade checks, and cross-platform CI matrix.
- **P19 Adapter Ecosystem:** `core/adapters.py` (`MySqlAdapter`, `SqlServerAdapter`, analysis contracts) and shared conformance fixtures under `tests/conformance/adapter_conformance.json`.
- **GitHub Pages Documentation Site:** Interactive 9-stage lifecycle explorer, CDC flow diagram, real 2x dashboard screenshots, Oracle CDC readiness selector, searchable CLI reference, and `.github/workflows/pages.yml`.

### Verified
- `npm test`: 45/45 passing (including live-discovered PostgreSQL `test_decoding` and Oracle CDC hardening regression tests).
- `pytest`: 130/130 passing.
- Live disposable Docker containers verified: PostgreSQL 17 (`wal_level=logical`/`test_decoding`), Oracle AI Database 26ai Free (`23.26.4.0.0` Flashback `AS OF SCN`), MySQL 8.4, SQL Server 2022, plus loopback MongoDB 7.0.14 replica set.
