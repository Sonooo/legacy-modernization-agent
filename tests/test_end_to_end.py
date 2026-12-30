"""Paired disposable checkout servers with real HTTP, SQLite and Chrome."""
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agents.parity_agent import ParityAgent
from core.assurance import application_checks


class Checkout(BaseHTTPRequestHandler):
    def end_headers(self):
        revision = hashlib.sha256(json.dumps({"a": "hash"}, sort_keys=True).encode()).hexdigest()
        self.send_header("X-Application-SHA256", revision)
        super().end_headers()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<input id="qty"><button onclick="buy()">Buy</button><output></output>
          <script>async function buy() {
            const r = await fetch('/orders/1', {method:'POST',body:JSON.stringify({qty:+qty.value})});
            document.querySelector('output').innerText=(await r.json()).message;
          }</script>""")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        denied = self.headers.get("X-Role") == "guest"
        fault = self.server.fault
        if not denied and fault != "noop":
            with sqlite3.connect(self.server.db) as conn:
                conn.execute("INSERT INTO orders(qty) VALUES (?)", (body["qty"] + (fault == "db"),))
                conn.execute("INSERT INTO outbox(message) VALUES ('email')")
        self.send_response(403 if denied else 202 if fault == "status" else 201)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Version", "2" if fault == "header" else "1")
        self.end_headers()
        self.wfile.write(json.dumps({"message": "wrong" if fault == "body" else
                                     "denied" if denied else "ordered"}).encode())


@pytest.fixture
def pair(tmp_path):
    servers = []
    targets = {"isolated": True}
    for side in ("legacy", "modern"):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Checkout)
        servers.append(server)
        server.db = tmp_path / (side + ".db")
        server.fault = None
        with sqlite3.connect(server.db) as conn:
            conn.executescript("CREATE TABLE orders(id INTEGER PRIMARY KEY, qty INTEGER);"
                               "CREATE TABLE outbox(id INTEGER PRIMARY KEY, message TEXT);")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        targets[side] = {"api": f"http://127.0.0.1:{server.server_port}",
                         "database": {"sqlite": str(server.db)}}
    fixtures = tmp_path / "cases"
    fixtures.mkdir()

    def run(*cases):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"parity": {"end_to_end": targets, "fixtures": str(fixtures)},
                                    "output": {"outputs_dir": str(tmp_path)}}))
        (fixtures / "cases.json").write_text(json.dumps(cases))
        return ParityAgent(path).run(new=tmp_path).records[0]

    try:
        yield run, servers, targets
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def order(role="user"):
    change = "none" if role == "guest" else "insert"
    return {"id": role, "rule_ids": ["r1"], "role": role,
            "request": {"method": "POST", "path": "/orders/1", "body": {"qty": 2},
                        "headers": {"X-Role": role, "Authorization": "secret-canary"}},
            "expected_status": 403 if role == "guest" else 201, "headers": ["X-Version"],
            "database": [{"table": "orders", "key": "id", "change": change},
                         {"table": "outbox", "key": "id", "change": change, "integration": "sendEmail"}]}


def browser():
    return {"id": "checkout", "rule_ids": ["page"], "database": order()["database"],
            "browser": {"path": "/cart", "steps": [{"fill": "#qty", "value": "2"},
                                                    {"click": "button"},
                                                    {"expect": "output", "text": "ordered"}]}}


def test_paired_checkout_and_release_evidence(pair, tmp_path):
    run, _, targets = pair
    report = run(order(), order("guest"), browser())
    assert report["status"] == "passed", report["observations"]
    assert "secret-canary" not in json.dumps(report)
    assert report["observations"]["checkout"]["assertions"] == ["/cart"]
    assert report["observations"]["user"]["legacy"]["before"] != report["observations"]["user"]["legacy"]["after"]
    drill = tmp_path / "drill.json"
    config = {"application": {"release_evidence": str(drill)}, "parity": {"end_to_end": targets}}
    data = {"sources": {"api.js": "hash"}, "classifications": {"api.js": "logic"},
            "analysis": {"workflows": [{"id": "buy", "side_effects": [
                {"mutation": True}, {"role": "integration", "callee": "sendEmail"}]}]}}
    app = {"files": {"a": "hash"}, "projects": {
        side: {step: {"passed": True} for step in ("test", "build")} for side in ("backend", "frontend")},
        "capabilities": [{"name": "POST /orders/:id", "kind": "api", "workflow": "buy", "status": "matched",
                          "targets": [{"path": "/orders/:id", "guards": ["Auth"]}]},
                         {"name": "PAGE /cart", "kind": "page", "status": "matched", "targets": [{"path": "/cart"}]}]}
    failures = {}

    def evaluate():
        failures.clear()
        return application_checks(lambda code, label, issues: failures.update({code: issues}) if issues else None,
                                  data, app, report, config)

    release = evaluate()["release"]
    assert set(failures) == {"COV-022"}
    drill.write_text(json.dumps({**release, "reviewed_by": "QA", "deployment": {"passed": True, "run_id": "a"},
                                 "rollback": {"passed": True, "run_id": "b"}}))
    evaluate()
    assert not failures
    response = report["observations"]["user"]["modern"]
    response["revision"] = None
    evaluate()
    assert set(failures) == {"COV-022"}
    app["files"]["a"] = "changed"
    app["projects"]["frontend"].pop("test")
    data["classifications"].clear()
    app["capabilities"][0]["status"] = "partial"
    report["observations"].pop("guest")
    report["observations"].pop("checkout")
    report["observations"]["user"]["changes"] = []
    evaluate()
    assert set(failures) == {f"COV-0{i}" for i in (13, 14, 16, 17, 18, 19, 21, 22)}
    report["observations"]["user"]["modern"]["path"] = "/unrelated"
    evaluate()
    assert "COV-015" in failures


@pytest.mark.parametrize("fault,reason", [("header", "headers"), ("status", "status"), ("body", "body"),
                                          ("db", "database state"), ("noop", "unexpected change in orders")])
def test_contract_and_effect_drift(pair, fault, reason):
    run, servers, _ = pair
    servers[1].fault = fault
    if fault == "noop":
        servers[0].fault = fault
    report = run(order())
    assert report["status"] == "failed" and not report["verified_rules"]
    assert reason in report["observations"]["user"]["failures"]


def test_browser_failure_is_not_credited(pair):
    run, servers, _ = pair
    servers[1].fault = "body"
    report = run(browser())
    assert not report["verified_rules"]
    assert report["observations"]["checkout"]["failures"] == ["browser timeout"]


def test_refuse_shared_remote_and_duplicate_scenarios(pair):
    run, servers, targets = pair
    assert run(order(), order())["errors"]
    targets["modern"]["api"] = "https://example.com"
    assert run(order())["mismatches"]
    targets["modern"] = targets["legacy"]
    assert run(order())["mismatches"]
    with sqlite3.connect(servers[0].db) as conn:
        assert not conn.execute("SELECT * FROM orders").fetchall()


def test_deprecation_needs_individual_signoff_and_preflight_cannot_release(tmp_path):
    from agents.coverage_agent import CoverageAgent
    from core.coverage_gate import evaluate_coverage_gate

    agent = CoverageAgent()
    agent.outputs_root = tmp_path
    rule = {"id": "old", "coverage_status": "deprecated", "provenance": {"source_path": "old.js"}}
    assert evaluate_coverage_gate([rule], [])["decision"] == "READY_FOR_VALIDATION"
    path = tmp_path / "rules/rules.json"
    path.parent.mkdir()
    for approved in (False, True):
        if approved:
            rule["deprecation"] = {"approved_by": "Owner", "approved_at": "2026-12-30", "reason": "Retired"}
        path.write_text(json.dumps({"rules": [rule]}))
        checks = agent.run().metadata["report"]["checks"]
        assert next(c["passed"] for c in checks if c["id"] == "COV-020") is approved


def test_seed_mismatch_prevents_mutating_requests(pair):
    run, servers, _ = pair
    with sqlite3.connect(servers[1].db) as conn:
        conn.execute("INSERT INTO orders(qty) VALUES (5)")
    report = run(order())
    assert report["observations"]["user"]["failures"] == ["database seed mismatch"]
    with sqlite3.connect(servers[0].db) as conn:
        assert not conn.execute("SELECT * FROM orders").fetchall()
