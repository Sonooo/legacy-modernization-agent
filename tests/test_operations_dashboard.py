"""Regression tests for P16 authenticated operations dashboard."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import subprocess
import threading
import time

from modernize_dashboard.operations import OperationsController
from modernize_dashboard.server import serve

ROOT = Path(__file__).resolve().parents[1]


def _setup(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    (out / "data/runs").mkdir(parents=True)
    (out / "rules").mkdir(parents=True)
    cfg = tmp_path / "project.config.json"
    cfg.write_text(json.dumps({
        "project": {"name": "Ops demo"},
        "output": {"outputs_dir": "out"},
    }), encoding="utf-8")
    run_id = "b" * 32
    job_file = out / "data/runs" / f"{run_id}.json"
    job_file.write_text(json.dumps({
        "id": run_id, "status": "FAILED", "phase": "load",
        "updated": "2026-12-31T10:00:00Z", "counts": {"orders": 150},
        "expectedDocuments": 300, "batches": 3, "reconciled": [],
        "metrics": {"eventsPerSec": 42.5, "lagMs": 120, "retries": 1},
        "lastPosition": "0/1A", "failure": "load", "pauseReason": "disconnect",
        "password": "never-export", "connectionUri": "postgres://u:secret@host/db",
    }), encoding="utf-8")
    (out / "rules/rules.json").write_text(json.dumps({
        "total_rules": 1,
        "rules": [{"id": "RULE-1", "type": "decision", "description": "Order gate",
                   "provenance": {"source_path": "orders.cbl", "line_start": 4},
                   "coverage_status": "migrated"}],
    }), encoding="utf-8")
    (out / "rules/business_questions.json").write_text(json.dumps({
        "questions": [{"id": "Q-1", "status": "open", "question": "Confirm limit?"}]
    }), encoding="utf-8")
    return cfg, out, run_id, job_file


def _req(server, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection(*server.server_address)
    hdrs = dict(headers or {})
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=payload, headers=hdrs)
    res = conn.getresponse()
    data = res.read()
    resp_headers = dict(res.getheaders())
    conn.close()
    return res.status, resp_headers, data


def test_readonly_default_blocks_writes_and_streams_sse(tmp_path, monkeypatch):
    cfg, _, run_id, _ = _setup(tmp_path, monkeypatch)
    server = serve(cfg, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, _ = _req(server, "POST", f"/api/jobs/{run_id}/resume")
        assert status == 403
        status, hdrs, body = _req(server, "GET", "/api/events?limit=2")
        assert status == 200
        assert "text/event-stream" in hdrs["Content-Type"]
        text = body.decode("utf-8")
        assert text.count("event: snapshot") == 2
        assert "0/1A" in text
        assert "never-export" not in text
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_rbac_csrf_idempotency_lock_stale_session_and_redacted_export(tmp_path, monkeypatch):
    cfg, out, run_id, job_file = _setup(tmp_path, monkeypatch)
    calls = []

    def on_action(rid, action, record):
        calls.append((rid, action))
        return {"status": "RUNNING" if action in ("resume", "retry") else "PAUSED",
                "paused": action == "pause", "failure": None if action != "pause" else record.get("failure")}

    ops = OperationsController(
        out,
        tokens=[
            {"token": "tok-viewer", "role": "viewer", "name": "Viewer"},
            {"token": "tok-op", "role": "operator", "name": "Operator"},
        ],
        session_ttl_seconds=1,
        on_action=on_action,
    )
    server = serve(cfg, 0, operations=ops)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Invalid login
        status, _, _ = _req(server, "POST", "/api/auth/login", {"token": "wrong"})
        assert status == 401

        # Viewer login can read/export redacted data, cannot write
        status, hdrs, body = _req(server, "POST", "/api/auth/login", {"token": "tok-viewer"})
        assert status == 200
        v_cookie = hdrs["Set-Cookie"].split(";")[0]
        v_csrf = json.loads(body)["csrf"]
        status, _, _ = _req(server, "POST", f"/api/jobs/{run_id}/resume", {},
                            {"Cookie": v_cookie, "X-CSRF-Token": v_csrf, "Idempotency-Key": "k1"})
        assert status == 403

        # Redacted export & filtered failures
        status, hdrs, body = _req(server, "GET", f"/api/jobs/{run_id}/export")
        assert status == 200
        assert "attachment" in hdrs["Content-Disposition"]
        exported = body.decode("utf-8")
        assert "never-export" not in exported
        assert "secret@host" not in exported
        status, _, fbody = _req(server, "GET", f"/api/jobs/{run_id}/failures?phase=load&reason=disconnect")
        assert status == 200 and json.loads(fbody)["total"] == 1
        status, _, fempty = _req(server, "GET", f"/api/jobs/{run_id}/failures?phase=missing")
        assert status == 200 and json.loads(fempty)["total"] == 0

        # Operator login: missing CSRF blocked
        status, hdrs, body = _req(server, "POST", "/api/auth/login", {"token": "tok-op"})
        assert status == 200
        cookie = hdrs["Set-Cookie"].split(";")[0]
        csrf = json.loads(body)["csrf"]
        status, _, _ = _req(server, "POST", f"/api/jobs/{run_id}/resume", {},
                            {"Cookie": cookie, "Idempotency-Key": "k2"})
        assert status == 403

        # Workspace lock conflict returns 409
        (out / ".modernize.lock").write_text("{}", encoding="utf-8")
        status, _, _ = _req(server, "POST", f"/api/jobs/{run_id}/resume", {},
                            {"Cookie": cookie, "X-CSRF-Token": csrf, "Idempotency-Key": "k-lock"})
        assert status == 409
        (out / ".modernize.lock").unlink()

        # Idempotent resume executes once even when sent twice
        status, _, b1 = _req(server, "POST", f"/api/jobs/{run_id}/resume", {},
                             {"Cookie": cookie, "X-CSRF-Token": csrf, "Idempotency-Key": "k-idem"})
        assert status == 200 and json.loads(b1)["duplicate"] is False
        status, _, b2 = _req(server, "POST", f"/api/jobs/{run_id}/resume", {},
                             {"Cookie": cookie, "X-CSRF-Token": csrf, "Idempotency-Key": "k-idem"})
        assert status == 200 and json.loads(b2)["duplicate"] is True
        assert calls == [(run_id, "resume")]
        assert json.loads(job_file.read_text(encoding="utf-8"))["status"] == "RUNNING"

        # Stale/expired session returns 401
        time.sleep(1.1)
        status, _, _ = _req(server, "POST", f"/api/jobs/{run_id}/pause", {},
                            {"Cookie": cookie, "X-CSRF-Token": csrf, "Idempotency-Key": "k-expired"})
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_operations_dashboard_ui_recovery_keyboard_and_mobile(tmp_path, monkeypatch):
    cfg, out, run_id, job_file = _setup(tmp_path, monkeypatch)
    ops = OperationsController(out, tokens=[{"token": "tok-ui", "role": "operator", "name": "OpsLead"}])
    server = serve(cfg, 0, operations=ops)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        script = r"""
const {chromium} = require('playwright-core');
const fs = require('node:fs');
const assert = require('node:assert/strict');
(async()=>{
  const browser = await chromium.launch(fs.existsSync(chromium.executablePath()) ? {executablePath:chromium.executablePath()} : {channel:'chrome'});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:900}});
    page.setDefaultTimeout(7000);
    page.on('pageerror', e => { throw e; });
    await page.goto(process.argv[1]);
    // Keyboard tab navigation: Overview -> Data migrations -> Business review
    await page.locator('#overview').focus();
    await page.keyboard.press('ArrowRight');
    await page.locator('#database').waitFor({state:'visible'});
    await page.fill('#opToken', 'tok-ui');
    await page.click('#loginForm button[type="submit"]');
    await page.getByText('OpsLead (operator)').waitFor();
    await page.getByRole('button', {name:'Resume'}).click();
    await page.getByText('Job resume: RUNNING').waitFor();
    // Refresh browser and verify state persists
    await page.reload();
    await page.click('#data');
    await page.getByText('Running', {exact:true}).first().waitFor();
    // Navigate to Business review tab via keyboard
    await page.locator('#data').focus();
    await page.keyboard.press('ArrowRight');
    await page.locator('#reviewPanel').waitFor({state:'visible'});
    await page.getByText('RULE-1').waitFor();
    // Mobile layout check
    await page.setViewportSize({width:375,height:812});
    assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});"""
        subprocess.run(["node", "-e", script, f"http://127.0.0.1:{server.server_port}/"],
                       cwd=ROOT, check=True, timeout=60)
        assert json.loads(job_file.read_text(encoding="utf-8"))["status"] == "RUNNING"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
