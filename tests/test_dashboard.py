"""Progress must come from the selected attempt, never from another run or project."""
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import threading

import pytest

from modernize_dashboard.server import STAGES, serve, snapshot

ROOT = Path(__file__).resolve().parents[1]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "project.config.json"
    save(config, {"project": {"name": "Checkout modernization"}, "token": "never-export",
                  "output": {"outputs_dir": "out"}})
    return config


def attempt(project, digit, status, completed):
    run_id = digit * 32
    folder = project.parent / "out/runs" / run_id
    states = {key: {"status": "passed" if i else "reused"} for i, key in enumerate(list(STAGES)[:completed])}
    if status == "BLOCK" and completed == 8:
        states["parity"] = {"status": "failed"}
    if completed < len(STAGES):
        states[list(STAGES)[completed]] = {"status": {"PAUSED": "paused", "BLOCK": "failed"}.get(status, "running")}
    save(folder / "manifest.json", {"run_id": run_id, "started_at": f"2026-01-0{digit}T12:00:00Z",
                                    "config_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
                                    "status": status, "stages": states, "private": "never-export"})
    save(folder / "rules/rules.json", {"total_rules": 42, "rules": [{"body": "never-export"}]})
    save(folder / "rules/business_questions.json", {"questions": [{"status": "open"}]})
    return folder


def test_progress_isolated_across_runs(project):
    assert snapshot(project)["percent"] == 0
    attempt(project, "1", "RELEASE", 9)
    attempt(project, "2", "PAUSED", 5)
    paused = snapshot(project)
    assert paused["status"] == "PAUSED" and paused["percent"] == 56
    assert paused["open"] == 1 and paused["rules"] == 42
    assert snapshot(project, "1"*32)["percent"] == 100
    assert "never-export" not in json.dumps(paused)
    attempt(project, "3", "BLOCK", 6)
    assert snapshot(project)["percent"] == 67
    with pytest.raises(ValueError):
        snapshot(project, "../foreign")
    save(project.parent / "out/.modernize.json", {"project": "/other"})
    with pytest.raises(ValueError):
        snapshot(project)


def test_legacy_reports_are_not_release_evidence(project):
    save(project.parent / "out/reports/parity.json", {"matching": 3, "scenarios_compared": 4})
    state = snapshot(project)
    assert state["percent"] is None and state["status"] == "REPORTS"
    assert state["matched"] == 3
    attempt(project, "1", "running", 2)
    assert snapshot(project)["matched"] is None


def test_dashboard_in_chrome(project):
    attempt(project, "1", "PAUSED", 5)
    folder = attempt(project, "2", "BLOCK", 8)
    save(folder / "reports/parity.json", {"matching": 11, "scenarios_compared": 12})
    save(folder / "reports/coverage_all.json", {"checks": [
        {"id": "COV-001", "name": "Every rule cites source provenance", "passed": True},
        {"id": "COV-004", "name": "Behavioral parity", "passed": False},
        {"id": "COV-010", "name": "Compilation and tests", "passed": True}]})
    save(project.parent / "out/data/runs" / ("a"*32 + ".json"),
         {"id": "a"*32, "counts": {"orders": 300}, "expectedDocuments": 400,
          "status": "RUNNING", "phase": "load", "token": "never-export"})
    server = serve(project, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = http.client.HTTPConnection(*server.server_address)
        for url, headers, status in [("/project.config.json", {}, 404), ("/api/status", {"Host": "other"}, 403),
                                     ("/api/status?run=../secret", {}, 400)]:
            client.request("GET", url, headers=headers)
            assert client.getresponse().status == status
        client.close()
        script = r"""
const {chromium} = require('playwright-core');
const fs = require('node:fs');
const assert = require('node:assert/strict');
(async()=>{
  const browser = await chromium.launch(fs.existsSync(chromium.executablePath()) ? {executablePath:chromium.executablePath()} : {channel:'chrome'});
  try {
    const page=await browser.newPage({viewport:{width:1280,height:960}});
    page.setDefaultTimeout(6000);
    page.on('pageerror',console.error);
    await page.goto(process.argv[1]);

    await page.getByText('78%',{exact:true}).waitFor();
    assert.equal(await page.locator('#parity').innerText(),'92%');
    assert.equal(await page.locator('.check').count(),3);
    if (process.env.DASHBOARD_PREVIEW) await page.screenshot({path:process.env.DASHBOARD_PREVIEW,fullPage:true});
    await page.selectOption('#runs','1'.repeat(32));
    await page.getByText('56%',{exact:true}).waitFor();
    await page.setViewportSize({width:375,height:812});
    assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
    await page.click('#data');
    await page.locator('progress').waitFor();
    assert.equal(await page.locator('progress').getAttribute('value'),'300');
    assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});"""
        subprocess.run(["node", "-e", script, f"http://127.0.0.1:{server.server_port}/"],
                       cwd=ROOT, check=True, timeout=50)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
