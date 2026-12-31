# Oracle to PostgreSQL staging runbook

This command writes to PostgreSQL. Use a dedicated rehearsal database. It creates an isolated schema for each attempt and never switches application traffic, replaces destination tables or writes to Oracle.

## Prepare the profiles

Configure both entries **before** discovery. Changing the project file invalidates the plan. Supply the Oracle connection JSON and PostgreSQL URI through environment variables as described in the [database setup](../README.md#assess-a-database-before-migration).

```json
{
  "output": {"outputs_dir": "./outputs"},
  "data": {"sources": {
    "orders": {"engine": "oracle", "schema": "ORDERS", "env": "ORDERS_ORACLE"},
    "stage": {"engine": "postgres", "env": "STAGING_URL"}
  }}
}
```

Use a read-only Oracle user with catalog visibility, access to `DBMS_FLASHBACK.GET_SYSTEM_CHANGE_NUMBER` and flashback query permissions on the selected tables. Allow enough undo retention for extraction, interruptions and a second full comparison. The PostgreSQL URI must include a host and database. Use a dedicated account with permission to create schemas in that database. The CLI chooses the staging schema even when a profile specifies a discovery schema.

## Plan and authorize

```bash
modernize data plan --source orders --target postgres --mapping mappings.json
```

Inspect `plan.md`, `plan.json`, `schema.sql` and the source report. Resolve blockers and review all findings with the owner. Supply the same mapping file at execution, or omit `--mapping` from both commands. The loader regenerates the plan from the report, validates hashes and checks live catalog metadata. It never executes the SQL file. LOBs, complex types and binary streaming need separate handling. Plan a dedicated conversion for unsupported columns before proceeding.

After authorization, replace both occurrences of PLAN_ID with the reviewed UUID and supply the actual reviewer.

```bash
modernize data migrate --plan PLAN_ID --destination stage --mapping mappings.json --batch 250 --confirm PLAN_ID --by "Reviewer"
```

The confirmation records an operator assertion. It does not authenticate a reviewer. Batch size defaults to 250 and accepts 1 through 1,000. The loader caps parameters for wide tables.

## Monitor and resume

The CLI prints a 32-character RUN_ID. Keep `outputs/data/runs/RUN_ID.json` private. It contains the snapshot SCN, input hashes, mappings, progress, reviewer history and comparison counts. It contains no row samples. Do not edit it or the staging objects.

Oracle reads use one SCN and primary-key ordering. PostgreSQL inserts each batch and advances the offset in the same transaction. The authoritative checkpoint is `modernize_RUN_ID._modernize_checkpoint`. If a batch fails, earlier commits remain isolated. Resume skips committed rows at the original SCN. An expired snapshot requires a fresh attempt. If staging creation itself rolled back, start a new run. After a hard interruption check for stale workspace locks as described in the README.

```bash
modernize data resume --run RUN_ID --confirm RUN_ID --by "Reviewer"
modernize data verify --run RUN_ID
```

Reconciliation rereads the pinned snapshot, transforms each batch and compares all fields using primary keys and null-safe PostgreSQL comparisons. It also checks table counts against the source and checkpoint. Foreign keys are installed after all tables reconcile. `VERIFIED` means the staged rows matched at the snapshot. It does not validate subsequent changes, application behavior, sequences, triggers or business totals. Use `verify` to recheck a completed staging run while the snapshot is available.

## Remove a rehearsal

**Rollback deletes the run's staging tables and schema.** Preserve required evidence first. It does not require Oracle access or an unexpired snapshot. Keep the original run record and PostgreSQL profile available.

```bash
modernize data rollback --run RUN_ID --confirm RUN_ID --by "Reviewer"
```

The command checks the run binding and table identities, then removes named staging objects in one transaction using RESTRICT. Additional tables or external dependencies block removal. Never repurpose the staging tables for other data. Rollback removes all rows in those tables, including manual updates. It cannot undo a separate cutover or recover later application writes.
