# Rehearse a relational migration into MongoDB

Use a dedicated MongoDB staging database with transaction support. The loader creates new collections named `modernize_RUN_ID_<collection>` and a checkpoint collection under the same prefix. Existing application collections and traffic stay untouched. Keep the staging namespace private and free of concurrent writers until verification finishes.

## 1. Configure a source and destination

Use Node.js 24. Configure both profiles before planning. Set the environment variables outside the repository. Use a read-only PostgreSQL URI, or the Oracle connection JSON described in [Oracle staging](oracle-postgres.md). The MongoDB URI must point to a replica set or a transaction-capable cluster that permits transactional collection and index creation. Standalone MongoDB is unsupported. Use primary reads, and grant the staging user permission to list, create, index, read, write and drop staging collections.

```json
{
  "output": {"outputs_dir": "./outputs"},
  "data": {"sources": {
    "shop": {"engine": "postgres", "schema": "public", "env": "SHOP_SOURCE"},
    "stage": {"engine": "mongodb", "database": "shop_stage", "env": "SHOP_STAGE"}
  }}
}
```

Run `modernize data inspect --source shop`. Check the foreign key names and column pairs in the saved report.

## 2. Choose references or embedding

By default each table produces a collection. Foreign keys retain the mapped parent key values. Single primary keys become `_id`. Composite keys produce a deterministic subdocument `_id` in key order. A temporary SQLite database indexes transformed BSON records and resolves relationships, including composite foreign keys. Plan temporary disk capacity for the dataset and protect the operating system's temporary storage. The loader closes the temporary database on completion or error.

To embed order items, create `mapping.json` using the exact child table and foreign key names from inspection.

```json
{
  "items": {
    "embed": {"foreignKey": "belongs", "as": "items", "maxItems": 50}
  }
}
```

Each order receives an `items` array sorted by child primary key. Orders without items get an empty array. A unique child foreign key produces an optional single object. Embedded rows retain their keys and do not get separate collections. One embedding parent per child is supported. Use references for unbounded relationships. Cycles, missing parent keys, orphaned rows, conflicting names, excessive cardinality and oversized documents stop planning or loading.

Exact decimals use Decimal128 where possible. Review string fallbacks for high precision. For an unzoned timestamp known to use UTC, set `"fields": {"created_at": {"convert": "utc"}}` on the corresponding table. Unspecified wall-clock conversions and sub-millisecond precision loss are rejected. Complex SQL types, LOBs and binary streaming require separate handling.

```bash
modernize data plan --source shop --target mongodb --mapping mapping.json
```

Review `plan.md`, `plan.json` and `collections.json`. Check document sizes, arrays, relationship semantics, validators and index choices. Preview converts a single row only. Use the staging run to verify assembled documents.

## 3. Load and verify

After approval, replace PLAN_ID twice with the reviewed UUID. Omit `--mapping` from both planning and loading if no overrides were used.

```bash
modernize data migrate --plan PLAN_ID --destination stage --mapping mapping.json --batch 250 --confirm PLAN_ID --by "Reviewer"
modernize data verify --run RUN_ID
```

Batches are capped by document count and bytes. MongoDB commits ordered bulk inserts and checkpoint increments together. The local record at `outputs/data/runs/RUN_ID.json` includes source row counts, document counts, a transformed source digest and reconciliation results. Verification checks every staged document by ID against the assembled BSON, including nested field values, field order, types and child array order. Extra or missing documents fail reconciliation. A verified rehearsal does not promote collections or synchronize subsequent changes.

## 4. Resume or remove staging

```bash
modernize data resume --run RUN_ID --confirm RUN_ID --by "Reviewer"
modernize data rollback --run RUN_ID --confirm RUN_ID --by "Reviewer"
```

Resume and verification reread the source to rebuild the temporary index. Oracle reuses the original flashback SCN. PostgreSQL uses a fresh read-only repeatable-read transaction and requires an identical transformed source digest. If source data changed or the Oracle snapshot expired, start a new reviewed run. A failed attempt before checkpoint creation also requires a new run.

Rollback checks the run marker and collection UUIDs and drops only the recorded staging collections, checkpoint last. Drops are sequential. Retry interrupted cleanup with the same run ID. Never repurpose staged collections because rollback removes their contents, including manual edits.

## Test prerequisites

`npm test` starts a disposable loopback MongoDB 7.0.14 replica set. The test helper downloads the binary when absent. Set `MONGOMS_SYSTEM_BINARY` to a compatible local executable for offline tests. This helper is a development dependency and is excluded from the distributed CLI.
