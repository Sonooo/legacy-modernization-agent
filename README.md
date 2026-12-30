# Legacy Modernization AI Agent

Turn legacy source files and SQL scripts into a reviewable modernization plan, then generate or adopt an implementation and check its behavior. The tool runs locally. A reviewer decides how to handle each rule, and a client approves the plan before the build starts.

[Workflow](#how-a-run-works) · [Architecture](#system-architecture) · [First run](#walkthrough-from-source-to-release-report) · [Application modes](#full-stack-generation-and-adoption) · [Release evidence](#run-history-and-release-decisions) · [Troubleshooting](#troubleshooting)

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
| Stage order, exit codes and archived evidence | [Lifecycle CLI](scripts/run_lifecycle.py) and [run history](core/run_history.py) |
| Language support and cross-file analysis | [Parsers](core/parser.py), [JavaScript AST](core/javascript_ast.cjs) and [workflows](core/workflows.py) |
| Service and application generation | [Service adapters](core/generation.py), [application templates](core/fullstack.py) and [staged builds](core/application_build.py) |
| Behavior and release checks | [Parity](agents/parity_agent.py), [paired execution](core/end_to_end.cjs), [coverage](agents/coverage_agent.py) and [application assurance](core/assurance.py) |

## Walkthrough from source to release report

### 1. Set up the environment

Run commands from the repository root. Use Python 3.10+, Node.js 24 and npm. Install Chrome for browser tests. The full test suite builds temporary applications and can require network access for npm packages.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install pytest
npm ci
```

On macOS or Linux, replace the activation line with `source .venv/bin/activate`. Use `python -m pytest -q` to run the complete regression suite.

### 2. Choose inputs and a baseline

For the first run, use [the example configuration](project.config.json) unchanged. Compare [the COBOL decision](examples/ORDER-VALIDATION.cbl) with [the fixture cases](tests/fixtures/order_validation.json). The threshold is strictly greater than 10,000. A change to greater than or equal would break the middle case.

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
- Review `modernization-manifest.json` in the selected build output. Configure `parity.end_to_end` before approval. Release requires tests for both projects, paired API and browser evidence, database checks for writes, and deployment and rollback records. See [the setup guide](docs/end-to-end.md).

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
[End-to-end validation](docs/end-to-end.md) for the fixture format, isolated test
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

## Further reading

- [Contributor guide](AGENTS.md)
- [Business questionnaire](docs/BUSINESS_QUESTIONNAIRE.md)
- [Architecture notes](docs/ARCHITECTURE.md)
- [End-to-end validation and release records](docs/end-to-end.md)
