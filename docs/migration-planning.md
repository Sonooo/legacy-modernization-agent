# Plan a database migration

Use a P10 report for offline planning or take a fresh read-only source profile. Run the commands from the configured workspace. Replace REPORT_ID with the UUID in the report filename.

```bash
modernize data plan --report REPORT_ID --target postgres
modernize data plan --source orders --target mongodb --mapping mappings.json --json
```

Choose `postgres`, `oracle` or `mongodb`. Planning never connects to the destination. Each attempt writes `<outputs_dir>/data/plans/<plan-id>/plan.md` and `plan.json`. Inspect the load order, field types, transformation rules, relationship pairs, manual tasks and input hashes. Configuration changes or older reports missing referenced columns require fresh discovery.

| Outcome | Next step |
| --- | --- |
| DRAFT | Review the schema and rehearse it on an isolated database. |
| REVIEW | Resolve issues such as decimal range, timezone policy, indexes, cycles or limited sampling. |
| BLOCK | Correct ambiguous fields, collisions, missing keys or unresolved references. Exit 1, no schema file. |

SQL drafts in `schema.sql` use quoted identifiers and create foreign keys after table definitions. Separate those statements for post-load validation. MongoDB drafts in `collections.json` include validators and unique index field lists. A single primary key becomes `_id`. Composite keys retain their columns and need a unique compound index. Declared relationships use references by default. See [MongoDB staging](relational-mongodb.md) for bounded embedding and explicit UTC conversion. Name-based suggestions never add constraints on their own.

## Override a mapping

Use exact source names in `mappings.json`. Rename tables and fields with `name`. An optional `convert` accepts `text` or `boolean`. Other fields retain inferred mappings.

```json
{
  "ORDERS": {
    "name": "sales_orders",
    "fields": {
      "CLIENT_ID": {"name": "customer_id"},
      "IS_PAID": {"name": "paid", "convert": "boolean"}
    }
  }
}
```

## Preview a synthetic record

Put one JSON object in `row.json` with the original field names, for example `{"ID":"42","CLIENT_ID":"7","IS_PAID":"Y"}`. Supply exact decimals and large integers as strings. Preview prints converted values to stdout without storing them. Keep customer data out of this command.

```bash
modernize data preview --plan PLAN_ID --table ORDERS --row row.json
```

MongoDB previews use Extended JSON for typed values. Preview rejects unsupported conversions such as binary streaming or wall-clock timestamps without a timezone policy for MongoDB. Verify defaults, check constraints, cascade rules, generated values, indexes and database-specific logic separately. Planning does not copy records, apply DDL or authorize migration.
