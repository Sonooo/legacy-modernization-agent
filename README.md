# Legacy Modernization AI Agent

[![Documentation](https://img.shields.io/badge/Docs-GitHub%20Pages-5546d9)](https://sonooo.github.io/legacy-modernization-agent/)
[![PyPI](https://img.shields.io/pypi/v/legacy-modernization-dashboard)](https://pypi.org/project/legacy-modernization-dashboard/)
[![npm](https://img.shields.io/npm/v/legacy-modernization-agent)](https://www.npmjs.com/package/legacy-modernization-agent)
[![License: MIT](https://img.shields.io/badge/License-MIT-0a8f6f.svg)](https://github.com/Sonooo/legacy-modernization-agent/blob/main/LICENSE)
[![Node.js](https://img.shields.io/badge/Node.js-24%2B-339933.svg)](https://nodejs.org/)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](https://www.python.org/)
[![Status](https://img.shields.io/badge/Phases-P0--P19%20Complete-0a8f6f.svg)](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/roadmap.md)

Turn legacy source files and SQL scripts into a reviewable modernization plan, enhance UI/UX and architecture without changing business logic, migrate databases with incremental CDC, and verify every claim with archived SHA-256 evidence. The tool runs locally. A reviewer decides how to handle each rule, and a client approves the exact plan fingerprint before the build starts.

**[Interactive Documentation &amp; Lifecycle Visualizer →](https://sonooo.github.io/legacy-modernization-agent/)**

[Quick start](#quick-start) · [Lifecycle](#how-a-run-works) · [Features (P0–P19)](#capabilities-p0-p19) · [Dashboard](#open-the-progress-dashboard) · [Databases &amp; Oracle CDC](#database-verification-and-oracle-cdc) · [Architecture](#system-architecture) · [Walkthrough](#walkthrough-from-source-to-release-report) · [Publishing](#publishing-npm-and-pypi-packages) · [Troubleshooting](#troubleshooting)

## Quick start

```bash
# Option A: Install from npm (Node.js 24+ and Python 3.10+)
npm install -g legacy-modernization-agent
modernize doctor && mkdir order-demo && cd order-demo
modernize init --example && modernize run

# Option B: Full CLI + dashboard from PyPI (Python 3.10+, feature parity with npm)
pip install legacy-modernization-dashboard
modernize doctor && modernize init --example && modernize run
modernize setup --node-deps   # optional: enables DB drivers, JS AST & Playwright E2E
modernize-dashboard --project ./order-demo --port 8765 --no-open

# Option C: Offline bundled-Python CLI from GitHub Releases
# https://github.com/Sonooo/legacy-modernization-agent/releases
npm install -g --offline --ignore-scripts ./legacy-modernization-agent-<os>-<arch>-0.2.0.tgz

# Option D: From source checkout
python -m venv .venv && .\.venv\Scripts\Activate.ps1
python -m pip install pytest build && npm ci
npm test && python -m pytest -q
```

Both `legacy-modernization-agent` (npm) and `legacy-modernization-dashboard` (PyPI) expose the exact same 18 `modernize` commands (`scan`, `init`, `data`, `dashboard`, `workspace`, `config`, `history`, `setup`, `doctor`, `run`, `resume`, `verify`, `audit`, `parity`, `validate`, `review`, `governance`, `status`) plus `modernize-dashboard`.

## Capabilities (P0–P19)

| Phases | Capability | Key Modules |
| --- | --- | --- |
| P0–P6 | Static AST & rule extraction (COBOL, SQL, JS/TS/JSX, MERN), workflow graphs & v3 provenance | `core/parser.py`, `core/javascript_ast.cjs`, `core/workflows.py` |
| P7–P11 | Service generation (NestJS/Node, FastAPI/Python), NestJS + Next.js adoption/generation & paired E2E checks | `core/generation.py`, `core/fullstack.py`, `core/end_to_end.cjs` |
| P12–P13 | Read-only DB discovery, profiling, exact-decimal planning, Flashback `AS OF SCN` / PG staging & MongoDB replica-set loads | `core/database.cjs`, `core/migration.cjs`, `core/staging.cjs`, `core/mongo-stage.cjs`, `core/oracle-load.cjs` |
| P14 | Incremental CDC sync (PG logical `test_decoding`, hardened Oracle LogMiner/GoldenGate/Flashback, dedup, PK changes, Mongo rebuilds) | `core/incremental.cjs`, `core/postgres-cdc.cjs` |
| P15 | Guided business review with search/filters, conflict checks, provenance & plan-fingerprint approval invalidation | `core/business_review.py`, `scripts/business_review.py` |
| P16 | Read-only workspace dashboard & opt-in `--enable-operations` RBAC/CSRF control plane with SSE, pause/resume/retry & evidence export | `modernize_dashboard/server.py`, `modernize_dashboard/operations.py` |
| P17 | Cutover checklists, shadow traffic thresholds, pre-write vs post-write reverse-sync rollback & signed drill evidence | `core/cutover.py` |
| P18 | Cross-platform release matrix, HMAC-SHA256 manifests, SBOM, secret URI refs & offline upgrade/downgrade verification | `core/governance.py`, `scripts/governance.py`, `.github/workflows/release-matrix.yml` |
| P19 | Adapter contracts & conformance fixtures (`MySqlAdapter`, `SqlServerAdapter`, analysis vs codegen separation) | `core/adapters.py`, `tests/conformance/adapter_conformance.json` |

## Open the progress dashboard

![Modernize dashboard overview](https://raw.githubusercontent.com/Sonooo/legacy-modernization-agent/main/docs/assets/dashboard-overview.png)

| Data migrations | Business review |
| :---: | :---: |
| ![Data migrations tab](https://raw.githubusercontent.com/Sonooo/legacy-modernization-agent/main/docs/assets/dashboard-migrations.png) | ![Business review tab](https://raw.githubusercontent.com/Sonooo/legacy-modernization-agent/main/docs/assets/dashboard-review.png) |

Run either command from a configured workspace. Both packages serve the same read-only local interface. The npm CLI includes the modernization engine. The pip package is a standalone viewer for existing workspaces and requires Python 3.10+.

| Installation | Launch command |
| --- | --- |
| Installed npm CLI | `modernize dashboard` |
| pip from this checkout with `python -m pip install .` | `modernize-dashboard` |
| Python wheel installed with `python -m pip install dist/legacy_modernization_dashboard-0.1.0-py3-none-any.whl` | `python -m modernize_dashboard` |

The dashboard opens a browser on 127.0.0.1. Use `--no-open --port 8765` to choose a fixed port and open the printed URL yourself. Press Ctrl+C to stop it. Example for a custom workspace:

```bash
modernize dashboard --project ./shop --config project.config.mern.json
modernize-dashboard --project ./shop --config project.config.mern.json
```

Choose one launcher. Run the migration CLI in another terminal. The visible dashboard refreshes every four seconds. Use the selector for archived attempts and **Data migrations** for staging jobs across the workspace.

- Lifecycle percentage is the number of passed or reused stages divided by nine, rounded to the nearest percent. A first approval pause normally shows 56%. A blocked run can still have completed stages. Check the release decision separately.
- Parity percentage measures matching scenarios. Reports without stage history show parity and available checks without inventing lifecycle progress.
- Database cards show batches, loaded records and reconciled tables or collections. New MongoDB runs show a progress bar once the expected root document count is available. PostgreSQL runs show committed counts without estimating a total.
- The server reads status data locally without executing project code. Keep it on a trusted computer. The interface does not require login and does not expose file browsing or write controls.

See the [next phases and implementation checklist](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/roadmap.md).

## Install the npm CLI

Use Node.js 24, npm and the system `tar` command. Install a trusted tarball for your OS and CPU. The CLI includes CPython 3.13.18 and its Node dependencies. No system Python or pip installation is needed for the CLI. The following example uses the Windows x64 build.

```bash
npm install -g --offline --ignore-scripts ./dist/legacy-modernization-agent-win32-x64-0.1.0.tgz
modernize doctor
mkdir order-demo
cd order-demo
modernize init --example
modernize run
modernize status
```

Expect a pause for review. Follow steps 3–5 of the walkthrough below. Replace `python scripts/run_lifecycle.py` with `modernize run` when using the installed CLI.

### Set up your own project

From the project directory, run the following commands in order.

```bash
modernize scan
modernize init
modernize run
```

1. **Inspect the scan.** File extensions indicate languages. Dependencies in package.json suggest frameworks and databases. Detection never executes project modules. Use `modernize scan ./legacy --json` for machine-readable results. Database detection does not connect to or migrate data.
2. **Choose the source directory.** Press Enter to accept a default. Select a focused source tree, especially for mixed-language repositories. The wizard skips hidden files, dependency and common output directories during discovery. Review sensitive paths before running the lifecycle.
3. **Confirm or correct the detected language.** COBOL and SQL use service generation. For JavaScript, TypeScript or MERN, select an existing NestJS and Next.js workspace with backend and frontend directories, or generate a local CRUD application. For generation supply a resource such as `Product` and fields such as `name:String,stock:Number`. Add further resources to the configuration before approval.
4. **Review the output and fixture paths.** Supply a dedicated application directory outside the legacy source. Review the JSON preview and type `y` to save. Enter declines by default. Type `:quit` at any prompt to cancel.
5. **Generate the plan.** Review the resulting rules and questions before approval. For application releases configure [paired test targets](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/end-to-end.md).

Running `modernize` in an unconfigured interactive terminal also opens setup. Existing configurations are preserved. Use `modernize init --defaults` for a starter configuration without questions. Piped `init` retains this behavior unless you pass `--wizard`.

| Command | Purpose |
| --- | --- |
| `modernize --help` | List commands. Use `modernize run --help` for lifecycle options. |
| `modernize doctor` | Verify the packaged interpreter and resolve Node dependencies. |
| `modernize audit --config project.config.mern.json` | Inspect an application using your own MERN configuration. |
| `modernize resume` | Resume the latest run, retaining approval and evidence checks. |
| `modernize verify RUN_ID` | Check the integrity of an archived run. |
| `modernize parity --old examples --new outputs/code/antigravity` | Repeat fixture comparisons. |
| `modernize validate` | Evaluate coverage using existing evidence. |
| `modernize status --config project.config.json` | Print the latest decision and report path. |

The first engine command verifies the embedded archive against the pinned SHA-256 digest and extracts it to `~/.modernize/runtimes/<digest>`. Later commands reuse the private interpreter. Chrome, application dependencies and test databases remain separate prerequisites for application checks. Only run trusted configurations and generated code.

### Manage workspaces and dependencies

Run these commands with the installed CLI. Setup prepares the bundled Python runtime, checks the pinned Node modules and tests Python SSL and SQLite imports. It leaves the project's npm dependencies alone.

```bash
modernize setup
modernize workspace
modernize config check
modernize history
```

For browser tests, use installed Chrome or run `modernize setup --browser` to download Chromium into the Playwright cache. An explicit `parity.end_to_end.executable` takes priority, followed by cached Chromium and then Chrome. Browser installation requires network access.

**Choose a project.** Workspace commands look for the nearest `project.config.json` starting in the working directory and stop at a Git boundary. Run `modernize workspace` to see the resolved project, configuration and output locations. Use `--project DIR` for a specific root. Explicit `--config FILE` paths and their relative settings use the selected working directory, preserving existing CLI behavior.

```bash
modernize --project ../orders workspace
modernize --project ../orders run --config migration.json
modernize --project ../orders history --config migration.json --json
```

**Change configuration.** Inspect the settings locally with `modernize config show`. Common credential fields are masked, but custom fields can still contain sensitive data. Use `config set` for a single supported setting. Source path lists take a JSON array. Use the JSON file for advanced settings.

```bash
modernize config set target.backend FastAPI
modernize config set legacy.source_paths '["./legacy"]'
modernize config check
```

Review changes before approving a new plan. Each configuration needs a dedicated output directory. On its first write the CLI records the project and configuration paths in `<outputs>/.modernize.json`. Choose a fresh directory with `modernize config set output.outputs_dir outputs-orders` when switching projects. This changes where future runs go. Prior archives stay in place.

**Review history.** Use `modernize history RUN_ID` for stage outcomes and resume ancestry. Use `modernize verify RUN_ID` to check archived hashes. History reads manifests and flags changes to configuration bytes. It does not certify the current source or build. `modernize resume RUN_ID` creates a new attempt.

The npm CLI locks the configuration and output directory during writes. After an interruption, check the PID in the reported lock file and ensure the engine has stopped before removing a stale lock. Direct Python scripts bypass these CLI locks. Avoid running them concurrently on the same project.

### Assess a database before migration

Use `modernize data` to inspect Oracle, PostgreSQL and MongoDB independently of application generation. Run this only against a database you are authorized to read. Use a dedicated read-only account. Supply credentials through your environment or secret manager. Keep them out of configuration, shell history and version control.

Add the following section to your project configuration. For a database-only workspace, save the entire example as `project.config.json` in a separate directory. Configure only the sources you need.

```json
{
  "output": {"outputs_dir": "./outputs"},
  "data": {
    "sources": {
      "orders": {"engine": "oracle", "schema": "ORDERS", "env": "ORDERS_ORACLE"},
      "warehouse": {"engine": "postgres", "schema": "public", "env": "WAREHOUSE_URL"},
      "catalog": {"engine": "mongodb", "database": "catalog", "env": "CATALOG_URL"}
    }
  }
}
```

The Oracle variable holds a JSON object with string fields `user`, `password` and `connectString` (for example `host:1521/service`). Use the exact catalog spelling of the Oracle schema. The bundled Oracle driver uses Thin mode. PostgreSQL expects a PostgreSQL connection URI with a hostname and MongoDB expects a MongoDB URI. Use the connection and TLS settings approved for your deployment.

```bash
modernize data check --source orders
modernize data inspect --source orders
modernize data profile --source warehouse --sample 200
modernize data assess --source orders --target postgres
modernize data assess --source catalog --target postgres --json
```

- **check** opens a connection, runs a probe and disconnects. It does not certify schema access.
- **inspect** lists accessible relational objects, columns, keys, indexes and selected programmable objects. MongoDB discovery reads documents to infer top-level field names and types.
- **profile** adds sample counts, missing and null values, blanks, distinct non-null values and maximum string lengths. The default is 100 rows per table or collection, with a permitted range of 1–1,000. The tool requests one extra record to detect truncation. Samples are unordered and may miss rare issues. Views and selected complex SQL types are skipped.
- **assess** profiles the source and flags migration risks for the selected target engine (`oracle`, `postgres` or `mongodb`). It does not connect to the target, copy data or authorize cutover. **BLOCK** exits 1 for issues such as missing stable keys or no accessible tables. **REVIEW** flags mapping and sampling limitations. **READY_FOR_PLANNING** means no configured checks raised findings. Both exit 0. Connection or configuration errors exit 1.

Use `--json` for automation. Apart from connection checks, successful operations save a separate JSON file under `<outputs_dir>/data/`, including blocked assessments. Reports contain schema names, sample statistics and a configuration hash. Treat these as sensitive metadata. Row values and connection strings are omitted. Database reports are separate from application release history.

### Plan schema and data conversion

Run `modernize data plan --report REPORT_ID --target postgres` with a saved report, or use `--source orders` for a fresh profile. Review the generated field mappings, relationships, load order and staging schema. See [Migration planning](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/migration-planning.md) for mapping overrides, MongoDB validators, blocked plans and synthetic row previews.

### Rehearse an Oracle-to-PostgreSQL migration

After reviewing a migration plan, use `modernize data migrate` to load a new staging schema. `modernize data resume` continues from transactional batch checkpoints. `modernize data verify` compares staged rows with the Oracle snapshot. `modernize data rollback` removes the run's staging objects. Read the [staging runbook](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/oracle-postgres.md) for permissions, confirmation flags, unsupported data types and recovery limits before executing.

### Rehearse a migration into MongoDB

Plan with `modernize data plan --source shop --target mongodb --mapping mapping.json`. Choose references or bounded embedded relationships. The loader supports PostgreSQL and Oracle sources, transactional MongoDB bulk writes, checkpoint recovery and BSON reconciliation. See the [MongoDB staging runbook](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/relational-mongodb.md) for setup, mapping examples, commands and rollback limits.

### Build a distributable from source

```bash
npm ci
npm test
npm run pack:cli
npm run test:package
```

The build targets the current OS and CPU. It downloads a pinned [Python standalone build](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215) to `dist/` on first use and stages production dependencies from the npm lockfile. Distribute only the resulting `.tgz`. The repository package is private and no registry publication is required. Runtime pins cover x64 and arm64 Windows, macOS and glibc Linux. Validate each target on its own host before distribution. The installed-package test uses a disposable workspace and synthetic approvals.

## Choose a starting point

| Goal | Configuration | What you get |
| --- | --- | --- |
| Try the bundled order example | `project.config.json` | COBOL and SQL analysis, a TypeScript service and fixture comparisons |
| Generate a Python service | Copy the example and set `target.backend` to `FastAPI` | Python rule functions, a service and a JSON runner |
| Assess an existing MERN migration | `project.config.mern.json` with `application.mode` set to `adopt` | A report comparing legacy workflows with an existing NestJS and Next.js application |
| Create a local CRUD application | A separate configuration with `application.mode` set to `generate` | A NestJS API, MongoDB persistence and Next.js forms for selected resources |

The bundled example needs no live database or model credentials. The MERN profile expects separate legacy and modern application directories. Check those paths before using it.

## How a run works

```mermaid
flowchart TD
    A[Inventory source files and SQL] --> B[Extract rules, branches and workflows]
    B --> C[Document legacy behavior]
    C --> D[Map rules to a target design and plan]
    D --> E{Current client approval?}
    E -->|No| P[PAUSED · exit 2]
    P --> R[Review questions, coverage decisions and plan]
    R -->|Rerun with authorized approval| D
    E -->|Yes| F[Generate or adopt code]
    F --> G{Build successful?}
    G -->|No| X[BLOCK · exit 1]
    G -->|Yes| H[Execute parity scenarios]
    H --> I{Tests, coverage and evidence pass?}
    I -->|No| X
    I -->|Yes| J[RELEASE · exit 0]
    P -.-> K[Versioned run and release report]
    X -.-> K
    J -.-> K
```

A pause is expected on a fresh project. An earlier stage can also block the run, for example when a source file cannot be parsed. `RELEASE` means the configured checks passed. Deployment remains a separate operation.

## System architecture

```mermaid
flowchart LR
    subgraph Inputs
        CFG[Project JSON]
        SRC[Legacy code and SQL]
        FIX[Scenario fixtures]
    end
    subgraph Pipeline
        CLI[scripts/run_lifecycle.py]
        ANA[Inventory and extraction agents]
        PLAN[Documentation, design and planning agents]
        SIGN[Approval agent]
        BUILD[Build agent]
        PAR[Parity agent]
        COV[Coverage agent]
    end
    subgraph Execution
        SVC[TypeScript or Python service]
        APP[NestJS and Next.js workspace]
        PAIR[Isolated legacy and modern servers]
        DB[(Separate test databases)]
    end
    CFG --> CLI
    CLI --> ANA
    SRC --> ANA
    ANA -->|Rules and workflows| PLAN
    PLAN --> SIGN
    Client[Client reviewer] --> SIGN
    SIGN -->|Approved plan| BUILD
    BUILD --> SVC
    BUILD --> APP
    APP -.->|Operator starts test deployment| PAIR
    PAIR --> DB
    FIX --> PAR
    SVC -->|Output and trace| PAR
    PAR <-->|HTTP, Playwright and snapshots| PAIR
    PAR --> COV
    ANA -->|Source references| COV
    BUILD -->|Build record| COV
    CLI --> ARCH[(Run archive)]
    COV -->|Checks and traceability| ARCH
```

The Python CLI coordinates the agents through files under `output.outputs_dir`. Shared code in `core/` parses languages, reconstructs workflows, generates code and checks evidence. Node.js runs the TypeScript parser and the paired browser and database checks. The application workspace lives separately under `output.modernized_dir`.

| To inspect or extend | Start here |
| --- | --- |
| Stage order, exit codes and archived evidence | [Lifecycle CLI](https://github.com/Sonooo/legacy-modernization-agent/blob/main/scripts/run_lifecycle.py) and [run history](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/run_history.py) |
| Language support and cross-file analysis | [Parsers](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/parser.py), [JavaScript AST](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/javascript_ast.cjs) and [workflows](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/workflows.py) |
| Service and application generation | [Service adapters](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/generation.py), [application templates](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/fullstack.py) and [staged builds](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/application_build.py) |
| Behavior and release checks | [Parity](https://github.com/Sonooo/legacy-modernization-agent/blob/main/agents/parity_agent.py), [paired execution](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/end_to_end.cjs), [coverage](https://github.com/Sonooo/legacy-modernization-agent/blob/main/agents/coverage_agent.py) and [application assurance](https://github.com/Sonooo/legacy-modernization-agent/blob/main/core/assurance.py) |

## Walkthrough from source to release report

### 1. Set up the development environment (source checkout only)

Run commands from the repository root. Use Python 3.10+, Node.js 24 and npm. Install Chrome for browser tests. The full test suite builds temporary applications and can require network access for npm packages.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install pytest
npm ci
```

On macOS or Linux, replace the activation line with `source .venv/bin/activate`. Use `python -m pytest -q` to run the complete regression suite.

### 2. Choose inputs and a baseline

For the first run, use [the example configuration](https://github.com/Sonooo/legacy-modernization-agent/blob/main/project.config.json) unchanged. Compare [the COBOL decision](https://github.com/Sonooo/legacy-modernization-agent/blob/main/examples/ORDER-VALIDATION.cbl) with [the fixture cases](https://github.com/Sonooo/legacy-modernization-agent/blob/main/tests/fixtures/order_validation.json). The threshold is strictly greater than 10,000. A change to greater than or equal would break the middle case.

| Scenario | Order amount | Eligible | Final amount |
| --- | ---: | :---: | ---: |
| OV-001 | 15,000 | Y | 13,500 |
| OV-002 | 10,000 | N | 10,000 |
| OV-003 | 500 | N | 500 |

For your own project, copy the configuration and change the following values before planning. Pass the same configuration path to every command.

| Setting | What to supply |
| --- | --- |
| `legacy.language`, `legacy.encoding` | The parser language and source encoding |
| `legacy.source_paths`, `legacy.db_script_paths` | Lists of directories containing code and exported database scripts |
| `target.backend` | A supported adapter from the service reference below |
| `output.outputs_dir` | A dedicated directory per migration to keep approvals and history separate |
| `parity.fixtures` | A directory of JSON scenarios with independently verified expected results. Defaults to `./tests/fixtures` |
| `application`, `output.modernized_dir` | For full-stack work, select a mode and a separate application directory |

### 3. Generate the plan

```bash
python scripts/run_lifecycle.py --config project.config.json
```

On a fresh example run, expect exit code 2. Open the following files in order. Paths are relative to `outputs/` for this example.

| File | Review task |
| --- | --- |
| `inventory/SUMMARY.md` | Check that every intended source and database script was found. |
| `docs/LEGACY_ARCHITECTURE.md` and `docs/LEGACY_FUNCTIONALITIES.md` | Compare the inferred architecture and behavior with what maintainers know. |
| `rules/rules.json` and `rules/workflows.json` | Follow source locations, conditions, actions and dependencies. |
| `rules/business_questions.json` | Resolve ambiguities with the business owner. |
| `designs/design_all.md` | Check implementation mappings and branch coverage. |
| `plan/MODERNIZATION_PLAN.md` | Review scope, gaps and proposed work with the client. |

### 4. Record decisions and refresh the plan

Edit the generated JSON records in the working output directory. Leave archived runs untouched.

1. In `rules/rules.json`, review each rule against its source. Set `coverage_status` to `covered`, `migrated` or `deprecated` only when justified. For a retired rule include a `deprecation` object with `reason`, `approved_by` and `approved_at`. Preserve IDs and provenance.
2. In `rules/business_questions.json`, record each agreed `answer`, `answered_by` and `answered_at` and change its `status` from `open` to `answered`. Leave unresolved items open.
3. Add tests for missing outcomes. For example, verify both sides of the discount threshold. Keep expected results independent of generated code.
4. Repeat the command in step 3. Inspect the refreshed design and plan before asking for approval. Changes to reviewed inputs can invalidate an earlier approval.

### 5. Record approval and run verification

Only after the client approves the refreshed plan, replace the placeholder with the actual approver's name.

```bash
python scripts/run_lifecycle.py --config project.config.json --approve --by "<client-name>"
```

The approval record is stored in `outputs/plan/client_approval.json`. The build runs automatically. Check `outputs/code/antigravity/build_record.json` for compilation and test results. The default output folder name comes from `--ai-tool`.

### 6. Read the result

Start with `outputs/reports/release.md`. For a successful example, look for three matching parity cases in `reports/parity.json` and follow the discount rule through `traceability` in `reports/coverage_all.json`. If a stage stops early, later reports may be absent. Use the [troubleshooting table](#troubleshooting) to find the first failure.

## Service generation reference

### Generate and verify services

Set `target.backend` before planning. NestJS, Node and Express targets use the TypeScript adapter. FastAPI and Python targets use the Python adapter. Both produce a framework-independent `ModernizationService.execute`, a named function per rule, a JSON runner and automated tests. The built-in adapters require no model credentials.

The supported subset includes assignments, arithmetic, comparisons, nested branches and procedure orchestration. Inputs are JSON objects. Field names use lowercase underscores and omit the legacy WS-, p_ and v_ prefixes. Each program runs on a fresh input copy. Calculation targets form the result. Conflicting outputs stop execution. Unsupported calls, database operations or unmapped behavior require an implementation before release.

Review `outputs/rules/rules.json`, record coverage decisions and resolve open questions. Only approve reviewed inputs. An approved build never marks pending rules migrated. Exit 0 requires parity and coverage, 1 indicates failure and 2 indicates pending approval.

The default lifecycle writes to `outputs/code/antigravity/`. TypeScript compiles under strict checking to `dist/`. Python uses `py_compile`. Run `python generated_tests.py` from that output directory to repeat export checks and fixture comparisons. Inspect `build_record.json` for compiler diagnostics, test results, generator origins and artifact hashes. Rebuilds preserve edited rule files and stop before replacing edited service files. Compiled output is disposable.

### Optional integrations

A custom `parity.runner` argument list replaces the generated service runner. It runs from the build directory and reads one JSON input from stdin. Return the actual JSON result on stdout. Supply `rule_ids` and `branch_ids` on fixtures for this mode. Export checks run during build and the custom adapter executes during parity.

For an external generator, explicitly configure a trusted local command such as `"generation": {"commands": {"local": ["python", "tools/my_generator.py"]}}` and select `--ai-tool local`. Each invocation receives JSON containing `version` (1), `language` and the approved `mapping` on stdin. Return JSON with the matching `rule_id` and module `source`. The named function must update the state object and append executed rule and branch IDs to the trace. Generated code runs locally during testing. Review the command and its data handling before enabling it.

### Structured rules and traceability

The version 3 rule catalogue keeps source ranges, original text and deterministic IDs. COBOL IF/EVALUATE and procedural SQL IF/ELSIF/CASE decisions contain ordered branches. Each branch lists its direct action IDs. Nested decisions are actions themselves. Missing ELSE clauses have an implicit outcome. Assignments retain the target and expression, including SQL declaration initializers. SQL CASE expressions inside assignments remain intact as expressions.

1. Inspect the generated design Markdown for branch IDs, actions, filenames and expected named exports.
2. Review each generated module and implement unsupported rules in their designated files. The build record links the source range and branch IDs to the file and symbol.
3. Add a fixture for each outcome. For example, a positive case might use `"rule_ids": ["RULE-a", "RULE-b"], "branch_ids": ["RULE-a:1"]` where RULE-b is the action of the first branch. Use the actual IDs from your design. Include the decision and its direct actions together.
4. Inspect `traceability` in the coverage JSON. COV-005 checks branch mappings and passing scenarios. COV-009 checks consistency across the source, design, build and scenario records.

Built-in runners record executed rule and branch IDs at runtime. Custom runners use fixture declarations. Decisions without structured arms need review before the branch gate can pass. Unchanged source files keep reviewed coverage decisions, modern equivalents and question answers across extraction runs.

### JavaScript and MERN analysis

Install the pinned TypeScript compiler with `npm ci`. Set `legacy.language` to `MERN`, `JavaScript` or `TypeScript` and include each source root. Run `python scripts/run_lifecycle.py --config project.config.mern.json` to analyze and plan. The parser reads source text through stdin and never loads the legacy modules. Files with JSX are supported even when named `.js`.

- `rules/rules.json` records classifications, source ranges, condition dependencies, ordered branch actions and implicit outcomes. Empty files are classified explicitly. Syntax errors and unclassified JavaScript block extraction.
- `rules/workflows.json` contains imports, calls, Express workflows, candidate client links and review issues. Follow each route's mount IDs, parameter resolvers, middleware, handlers and side effects back to rule IDs. The graph includes React navigation and API calls through their rule references. Unresolved routes and dependencies generate business questions.
- `plan/MODERNIZATION_PLAN.md` lists request workflows in execution order. The JSON plan and design carry the structured details. Changing an imported module invalidates dependent review decisions.

This is static analysis. URL matching based on template variables is an inference. Dynamic imports, runtime-generated routes, aliased framework APIs and asynchronous execution order may require manual review. Protect generated artifacts as sensitive source material. The deterministic domain generator rejects JavaScript rules until an application adapter or reviewed implementation handles them.

## Full-stack generation and adoption

Application mode supports a NestJS API, Mongoose persistence and a Next.js App Router frontend. Leave out `application` for the domain-only pipeline. The MERN configuration selects `adopt` and targets the existing `modernized/mern-ecommerce/` workspace.

### Inspect the existing application

```bash
python scripts/application.py --config project.config.mern.json --validate
```

The audit reads the existing project and runs extraction in a temporary workspace. It writes `adoption.md`, `modernization-manifest.json` and an API client preview under `outputs/mern/application/`. Omit `--validate` for analysis alone. Add `--offline` to require cached npm packages. Validation runs trusted project build and test scripts in a temporary copy without local environment files or existing dependencies. The temporary copy isolates files. Project scripts still run with your user permissions. Use trusted projects and a development environment without production credentials.

- The inventory links literal Nest controller routes, guards, service calls, schemas, Next pages, in-page views and client requests to extracted capabilities. Static matches need runtime verification. Partial matches require review. Use `application.aliases` to record reviewed path changes, for example `{"PUT /api/order/:orderId/status:userId": "/api/order/:orderId/status/:userId"}`.
- Run `python scripts/run_lifecycle.py --config project.config.mern.json` to review the design before approving changes. After approval the adoption build adds the typed request helper at `frontend/src/lib/modernization-api.ts`. Existing pages, controllers and client calls are left alone. Adoption does not automatically implement missing business workflows.
- Review `modernization-manifest.json` in the selected build output. Configure `parity.end_to_end` before approval. Release requires tests for both projects, paired API and browser evidence, database checks for writes, and deployment and rollback records. See [the setup guide](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/end-to-end.md).

### Generate a new local application

Use a separate config and fresh directory. Keep the MERN target and point `legacy.source_paths` at the reviewed inputs. For example, the legacy category schema supports this scope:

```json
{
  "output": {"outputs_dir": "./outputs/catalog", "modernized_dir": "./modernized/catalog"},
  "application": {
    "mode": "generate",
    "resources": [
      {"name": "Category", "path": "categories", "schema": "categorySchema", "fields": ["name"]}
    ]
  }
}
```

Select only fields approved for the local CRUD API. For explicit models omit `schema` and provide `"fields": {"name": {"type":"String","required":true}, "stock":"Number"}`. Scalar String, Number and Boolean fields are supported. Unsupported constraints stop generation. The generator creates Nest modules, repositories, services, controllers, validation, HTTP smoke tests, Next record pages, forms and an API client. It does not infer authentication, payment flows or custom transactions. The generated local workspace is unauthenticated and must not be exposed publicly.

Both projects must build before publishing changes. Run `npm ci`, `npm run build` and `npm start` in each generated project with a local MongoDB running. Open http://localhost:3000. Backend tests use an in-memory repository and require no live database.

Keep `application-ownership.json` with the selected build output. Only unchanged generator-owned files may be replaced. Edited files are preserved. Conflicting updates are written under `proposals/` and block publication. Removed resources are not automatically deleted. Re-plan after application edits. Generated files and the existing app are ignored by this framework repository, so version them separately.

## Run history and release decisions

Read `outputs/reports/release.md` for the latest decision and `release.json` for its evidence. Use the configured output root if different. Each attempt, including a pause or a failed build, gets its own `runs/<run-id>/` directory. Its manifest records UTC stage times, input hashes, checkpoint reuse, and SHA-256 hashes for archived artifacts. The release report is the final decision. A passing coverage report alone is insufficient.

Run these commands from the project root, adding the original `--config` and `--ai-tool` options when needed.

```bash
python scripts/run_lifecycle.py --resume
python scripts/run_lifecycle.py --resume <run-id>
python scripts/run_lifecycle.py --verify-run <run-id>
```

Resume creates a new version. It reuses completed stages while their archived and working files, source inventory, configuration and pipeline code match. The first changed stage and its dependents run again. Changed fixtures invalidate the build. Approval, parity, reconciliation, timing checks and coverage are evaluated again on every eligible attempt. Resume does not restore old files over local edits. Run one lifecycle at a time per output root.

Verification returns 1 for missing or altered evidence. Local hashes help detect changes but do not authenticate the manifest. Store archived runs in access-controlled storage for independent review. They can contain source snippets, fixture data and test diagnostics. History is retained until removed by the project owner.

### Optional data and performance gates

Add these top-level sections to the project configuration before approval. Replace the illustrative paths and timing values with independent exports and measured baselines.

```json
{
  "reconciliation": {
    "legacy": "./snapshots/legacy.json",
    "modern": "./snapshots/modern.json",
    "key": ["account_id", "order_id"],
    "tolerances": {"amount": 0.01}
  },
  "performance": {
    "baseline_ms": {"OV-001": 120, "OV-002": 115, "OV-003": 110},
    "max_regression_percent": 10,
    "samples": 3
  }
}
```

- **COV-011** compares two nonempty JSON arrays or CSV files by a single key or composite key. Each key must be present and unique. Row order is ignored. Numeric tolerances are absolute and inclusive. Other fields must match exactly. The report summarizes missing, extra and changed rows, field counts and input hashes without copying records.
- **COV-012** measures wall-clock milliseconds per scenario, including runner startup and I/O. Supply a positive baseline for every scenario ID or one number for all cases. The median of 1–20 samples (default 1) must stay within the percentage limit. Use comparable environments and repeatable, side-effect-safe fixtures. Inconsistent results or traces fail parity.
- Omitted checks appear as skipped. Invalid configured checks block release. See `reports/reconciliation.json` and `reports/performance.json` for details.

## Application release assurance

Application mode requires paired local API, database, and browser evidence. See
[End-to-end validation](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/end-to-end.md) for the fixture format, isolated test
targets, revision header, and deployment and rollback records. The domain fixture
runner remains available for non-application projects.

## Tool integrations

See `tools/` for how to run this agent inside Claude Code, GitHub Copilot, Cursor, OpenCode, and Antigravity. Each adapter maps the agent's output to that tool's instructions/context so AI-assisted development stays aligned with the extracted business rules.

## Troubleshooting

| Symptom | What to check | Next action |
| --- | --- | --- |
| Exit 2 or stale approval | Compare the plan, sources and configuration with the approved version. | Review changes with the client and record renewed approval when authorized. |
| Extraction stops | Inspect inventory errors, source encoding and parser diagnostics. | Correct the input or extend the parser, then rerun analysis. |
| Build fails | Read the compiler and test output in `build_record.json`. | Install required dependencies and resolve unsupported rules or conflicting edits. |
| A manual edit conflicts with generation | Compare the working file with the proposal under `proposals/`. | Merge reviewed changes manually and regenerate the plan. |
| Parity fails | Find the scenario ID in `reports/parity.json`. | Reproduce the case, check the legacy baseline and fix the implementation or test environment. |
| Parity passes but coverage blocks | Inspect failed check IDs and rule links in `reports/coverage_all.md` and its JSON counterpart. | Add missing branch, capability or release evidence and rerun the lifecycle. |
| Deployment evidence is stale | Compare the runtime revision header with the application digest in `reports/release.json`. | Test the reviewed revision and supply its actual drill records. |

To investigate a single module after a build, run the coverage check with a module name that matches the source path or object.

```bash
python scripts/coverage_gate.py --config project.config.json --module ORDER-VALIDATION --fail-on-gap
```

For a regression check without granting approval to a real project, run the isolated example tests.

```bash
python -m pytest -q tests/test_generation.py tests/test_end_to_end.py
```

## Database verification and Oracle CDC

All live checks ran against disposable loopback Docker containers (zero production databases touched):

| Engine | Image | Result | Verified Capabilities |
| --- | --- | --- | --- |
| PostgreSQL 17 | `postgres:17-alpine` | PASS | Discovery, snapshot cursor, staging, live `wal_level=logical` + `test_decoding` CDC (schema filter, quote unescape, `TIMESTAMPTZ`, PK-only `UPDATE`/`DELETE`), replay dedup & reconciliation. |
| Oracle AI Database 26ai Free (`23.26.4.0.0`) | `gvenzl/oracle-free:23-slim-faststart` | PASS | Discovery (incl. sequence), planning, Flashback `AS OF SCN` isolation, UTC conversion, 22-digit `NUMBER(22,2)`, Unicode, batch paging, verify, rollback & capability preflight. |
| MySQL 8.4 | `mysql:8.4` | PASS | `MySqlAdapter` catalog, `DECIMAL(26,6)`, `utf8mb4`, `TIMESTAMP(3)`, composite PK, FK cycle & `ENUM` diagnostic. |
| SQL Server 2022 | `mcr.microsoft.com/mssql/server:2022-latest` | PASS | `SqlServerAdapter` catalog, `DECIMAL(26,6)`, `NVARCHAR`, `DATETIMEOFFSET(3)`, composite PK, FK cycle, `HIERARCHYID` diagnostic & resumable verify. |
| MongoDB 7.0.14 | Loopback Replica Set | PASS | Transactional bulk writes, embedded parent rebuild on move/re-key/delete, BSON precision, validators & orphan rejection. |

Oracle Free defaults to `NOARCHIVELOG`, no supplemental logging, and `undo_retention=900`s. To prepare for licensed `ARCHIVELOG` Oracle instances without local installation, `core/postgres-cdc.cjs` includes `parseOracleMajorVersion`, `compareScn`, `classifyOracleCdcError` (`ORA-01555`, `ORA-01291`, `ORA-01466`, `ORA-01031`, `ORA-03113`), `ORACLE_CAPABILITY_SQL`, `probeOracleCapabilities`, `buildLogMinerRangeSql`, `parseOracleLogMinerRow`, and `collectOracleLogMinerChanges` (`CSF=1` continuation merging, `ROWID` stripping, rollback discard, foreign schema filtering, DDL drift detection, and PDB/CDB/supplemental-logging/GoldenGate/Flashback validation).

## Publishing npm and PyPI packages

Both packages include production metadata (`LICENSE`, `CHANGELOG.md`, repository/docs URLs, explicit file allowlists) and automated GitHub Actions workflows:

- **GitHub Pages Docs:** `.github/workflows/pages.yml` deploys `docs/` automatically on pushes to `main`.
- **Cross-Platform Matrix:** `.github/workflows/release-matrix.yml` builds and tests Windows, Linux, and macOS artifacts on tags `v*`.
- **Publish Workflow:** `.github/workflows/publish.yml` builds Python wheels + sdists (`twine check`) and npm tarballs, creates GitHub Releases on `v*` tags, and publishes when enabled:
  - **PyPI (`legacy-modernization-dashboard`):** Configure PyPI Trusted Publishing for this repo and set repository variable `ENABLE_PYPI_PUBLISH=true`, or run locally with `python -m build && python -m twine upload dist/legacy_modernization_dashboard-*.whl dist/legacy_modernization_dashboard-*.tar.gz`.
  - **npm (`legacy-modernization-agent`):** Authenticate (`npm login`) or add `NPM_TOKEN` secret + set repository variable `ENABLE_NPM_PUBLISH=true`, then push a `v*` tag (or run `npm publish --access public`). Note: self-contained bundled-Python platform tarballs (`dist/legacy-modernization-agent-<os>-<arch>-0.1.0.tgz`, ~30 MB) are intended for GitHub Releases or offline distribution.

## Further reading

- [Interactive Documentation &amp; Lifecycle Visualizer](https://sonooo.github.io/legacy-modernization-agent/)
- [Contributor guide](https://github.com/Sonooo/legacy-modernization-agent/blob/main/AGENTS.md)
- [Changelog](https://github.com/Sonooo/legacy-modernization-agent/blob/main/CHANGELOG.md)
- [Roadmap (P0–P19)](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/roadmap.md)
- [Business questionnaire](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/BUSINESS_QUESTIONNAIRE.md)
- [Architecture notes](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/ARCHITECTURE.md)
- [Oracle → PostgreSQL runbook](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/oracle-postgres.md)
- [Relational → MongoDB runbook](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/relational-mongodb.md)
- [End-to-end validation and release records](https://github.com/Sonooo/legacy-modernization-agent/blob/main/docs/end-to-end.md)
