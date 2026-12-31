# npm distribution and database migration proposal

The [npm CLI](../README.md#install-the-npm-cli) now ships a bundled interpreter in a platform-specific tarball. The packaging notes below describe the original design. Database migration remains a proposal.

## One install for users

Ship a Node CLI through npm. Keep the existing Python engine initially and ship a private interpreter alongside it for each supported OS and CPU. Users would install Node and npm, with no pip step. A strict JavaScript-only requirement would instead require porting the lifecycle, parsers, generators, approval, validation and audit code.

The current package is private, lacks a version and CLI entry point, and declares its execution libraries as development dependencies. A dry run of npm pack fails before creating a file list. Do not publish the repository root.

| Approach | User requirement | Tradeoff |
| --- | --- | --- |
| Thin Node launcher | Node and compatible system Python | Fastest prototype, additional setup |
| npm CLI with platform runtime packages | Node on a supported platform | Recommended. Larger download and recurring interpreter patching |
| TypeScript rewrite | Node | Removes Python from orchestration. Generated Python applications still require Python to run |

### Packaging proof of concept

1. Create a dedicated distribution directory with a version, bin entry, explicit file allowlist and production dependencies. Include templates, helpers and lockfiles. Exclude credentials, local projects and reports.
2. Select a version-matched runtime package by OS, CPU and Linux libc where relevant. Handle omitted optional dependencies in the doctor command. Verify redistribution licenses and maintain signed checksums and a patch schedule.
3. Resolve bundled assets from the installation and project paths from the selected workspace. Keep the installation read-only. Run the engine with its bundled interpreter. Preserve subprocess exit codes and cancellation.
4. Test the installed tarball outside the repository with Python absent from PATH. Run the order example through the approval pause, then exercise an isolated test approval, compilation, generated tests, parity and archive verification. Repeat on Windows, macOS and Linux before claiming platform support.
5. Report missing Chrome, database connectivity and optional Oracle Client libraries separately. Never install a database server or modify project dependencies during CLI installation.

The existing Python subprocess calls in agents/build_agent.py, core/build_validation.py and core/generation.py depend on sys.executable. A frozen executable points back to the application. It cannot directly replace the interpreter for generated scripts. See [PyInstaller runtime behavior](https://pyinstaller.org/en/stable/runtime-information.html) and [npm package metadata](https://docs.npmjs.com/cli/v11/configuring-npm/package-json/).

## Data migration lifecycle

Treat data migration as a separate, approved workstream under the same project. Existing snapshot reconciliation and paired scenario checks do not copy production data.

```mermaid
flowchart TD
    A[Read-only Oracle discovery] --> B[Profile data and dependencies]
    B --> C[Review mappings and exceptions]
    C --> D[Rehearse on an isolated target]
    D --> E[Reconcile and run application workflows]
    E --> F{Ready for cutover?}
    F -->|No| C
    F -->|Yes| G[Authorize cutover and pause writes]
    G --> H[Apply final changes and reconcile]
    H --> I{Checks pass?}
    I -->|No| J[Keep source authoritative]
    I -->|Yes| K[Switch traffic and monitor]
```

### Proposed user workflow

```bash
modernize data inspect --source oracle
modernize data plan --target postgres
modernize data rehearse --plan migration.json
modernize data verify --run RUN_ID
modernize data resume --run RUN_ID
```

Discovery uses read-only access. Store secret references in configuration and resolve credentials at runtime. Bind approvals to the plan digest, source identity, target identity and schema versions. Keep production writes behind separate authorization. A routine lifecycle resume must never trigger cutover.

### Start with Oracle to PostgreSQL

Use [node-oracledb](https://node-oracledb.readthedocs.io/en/latest/user_guide/installation.html) Thin mode for supported Oracle 12.1+ environments. Older installations may require compatible Oracle Client libraries. Inventory tables, dependencies, keys, sequences, constraints, LOBs, views, jobs, triggers and PL/SQL. Flag unsupported behavior for review before loading.

| Oracle source | PostgreSQL candidate | MongoDB candidate | Verification |
| --- | --- | --- | --- |
| NUMBER(p,s) | numeric(p,s) | Decimal128 if representable | Preserve precision without passing through JS Number |
| DATE | timestamp without time zone | BSON date under an agreed timezone policy | Test time of day and timezone assumptions |
| VARCHAR2 | text or bounded varchar | string | Check byte limits, nulls and empty strings |
| BLOB and CLOB | bytea and text where appropriate | Binary, string or external storage | Compare byte lengths and content hashes |
| Sequences and triggers | Identity, sequence or reviewed function | Explicit ID generation and application logic | Test the first new insert after migration |

Use a consistent source snapshot for each rehearsal. Load deterministic key ranges into staging with [PostgreSQL COPY FROM STDIN](https://www.postgresql.org/docs/current/sql-copy.html). Commit batch markers with target writes. Bind checkpoints to the snapshot and mapping digest. Replaying a completed range must not duplicate rows. Block automatic resume when the snapshot expires or a stable key is unavailable. Validate constraints, reset sequence positions and test application writes.

### Add MongoDB as a separate target adapter

Model documents around application reads and writes. For example, embed bounded order lines in orders and reference customers by stable ID. Keep unbounded histories separate. Obtain approval for the document shape, indexes and update behavior. Compare canonical orders reconstructed from both sides, including item counts, amounts and customer links. Table counts alone cannot validate a many-to-one transformation.

### Release evidence and rollback

Start with planned downtime. For the production run, pause writes before taking the final snapshot and repeat the verified load into a clean target. A rehearsal snapshot cannot be promoted while source changes are unaccounted for. Add change data capture later for shorter outages, with explicit delete handling, transaction ordering and lag checks.

Block cutover on missing keys, unexplained differences, rejected rows, orphaned references, failed business totals or failed application parity. Archive counts, hashes, mapping versions, snapshot identifiers and reviewer decisions without raw customer records. Test duplicate retries, interrupted loads, schema drift, decimal overflow, timestamps, large objects and rollback.

Before target writes begin, rollback can keep the source authoritative. After writes begin, stop writes and reconcile new transactions using a rehearsed reverse-sync or recovery plan before switching back. Record recovery time and accepted data-loss limits before approval.
