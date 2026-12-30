# End-to-end validation

Use Node.js 24, `npm ci`, and installed Chrome. Run `python -m pytest tests/test_end_to_end.py -q`
for a self-contained example with two HTTP servers, independent SQLite databases,
and a real browser. Playwright Core does not download a browser.

## Prepare disposable targets

Start both applications on distinct loopback ports. Seed **separate disposable
databases** with identical synthetic data and stable keys, dates, and IDs. Replace
email and payment services with local fakes that write an outbox. Deny server
egress in the test environment. The runner restricts HTTP targets and browser
traffic, but cannot control outbound requests made by application servers.
Never point a server at live credentials or production storage.

Merge these keys into a local project configuration, preserving the existing
application mode, output, and source settings.

```json
{
  "application": {"mode": "adopt", "release_evidence": "local/drills.json"},
  "parity": {
    "fixtures": "local/checkout",
    "end_to_end": {
      "isolated": true,
      "legacy": {"api": "http://127.0.0.1:4100", "web": "http://127.0.0.1:3100",
                 "database": {"mongo": "mongodb://127.0.0.1:27017/legacy_test"}},
      "modern": {"api": "http://127.0.0.1:4200", "web": "http://127.0.0.1:3200",
                 "database": {"mongo": "mongodb://127.0.0.1:27017/modern_test"}}
    }
  }
}
```

Omit `web` for same-origin applications. Set `end_to_end.executable` for a different
Chromium executable. SQLite targets take `{"sqlite":"local/test.db"}`. The runner
reads up to 10,000 records per declared table or collection. It compares all fields
by unique key before and after each case. It never resets data. Reseed before each
run, including resumed runs. Use one performance sample to avoid replaying writes.

## Write fixture scenarios

Place JSON files in the configured fixtures folder. Files run in name order and
array entries run in sequence. Replace sample rule and branch IDs with reviewed
IDs. Keep credentials and customer data out of fixtures.

```json
[
  {
    "id": "create", "role": "customer", "rule_ids": ["RULE-001"],
    "branch_ids": ["RULE-001:then"],
    "request": {"method": "POST", "path": "/orders/1",
                "headers": {"X-Test-Role": "customer"}, "body": {"qty": 2}},
    "expected_status": 201, "headers": ["X-Version"],
    "database": [
      {"table": "orders", "key": "_id", "change": "insert"},
      {"table": "outbox", "key": "_id", "change": "insert", "integration": "sendEmail"}
    ]
  },
  {
    "id": "checkout", "rule_ids": ["RULE-002"],
    "browser": {"path": "/cart", "steps": [
      {"fill": "#qty", "value": "2"}, {"click": "button.buy"},
      {"expect": "output", "text": "Ordered"}
    ]},
    "database": [{"table": "orders", "key": "_id", "change": "insert"}]
  }
]
```

The API comparison includes status, content type, selected response headers, and
the entire JSON or text body. Use `modern_path` alongside `path` for a mapped route.
Browser cases use fresh sessions, CSS selectors, visible text, and matching final
paths. Database change types are `insert`, `update`, `delete`, and `none`. For protected
routes include a second role with a 401 or 403 and `none` for each affected table.
Role labels describe the identity supplied by the test harness. They do not log
the user in. Integration names must match extracted callees. Only declared
collections are observed. Rule and branch IDs are fixture annotations.

## Verify a release

Run `python scripts/run_lifecycle.py --config local/project.json` from the repository
root using the normal approval process. For a previously built project, run
`python scripts/parity_runner.py --config local/project.json --old legacy --new outputs/code/antigravity`
to inspect parity alone. Adjust paths to the actual build.

Application checks COV-013 through COV-022 cover classified sources, capability
mappings, API and database observations, roles, browser workflows, integration
effects, deprecations, tests for both projects, and release drills. Each deprecated
rule needs a `deprecation` object with `reason`, `approved_by`, and `approved_at`.
Metadata preflight alone cannot authorize release.

Have the modern test deployment serve `X-Application-SHA256` on API responses and
HTML documents, including denied responses. Compute it at deployment from the
built application's `modernization-manifest.json` using Python
`hashlib.sha256(json.dumps(manifest["files"], sort_keys=True).encode()).hexdigest()`.
After the deployment and rollback drills, record their actual results in the
configured evidence file using this shape.

```json
{
  "application_sha256": "<built revision>",
  "reviewed_by": "<reviewer>",
  "deployment": {"passed": true, "run_id": "<deployment job>"},
  "rollback": {"passed": true, "run_id": "<rollback job>"}
}
```

The gate checks these attestations and the reported revision. It does not execute
deployments or authenticate CI records. Inspect `reports/release.json` under the
configured outputs directory for scenario digests, timings, capability links,
failed checks, and evidence hashes. Raw responses and database rows stay out of
the paired report.
