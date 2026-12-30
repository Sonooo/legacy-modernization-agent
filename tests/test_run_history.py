"""Snapshot reconciliation, performance budgets and versioned lifecycle resumes."""

import json
from pathlib import Path
import sys

import pytest

from core.release_checks import performance, reconcile
from core.run_history import verify
from scripts import run_lifecycle


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def snapshots(tmp_path):
    legacy, modern = tmp_path / "old.json", tmp_path / "new.json"
    write(legacy, [{"id": 1, "amount": 10}, {"id": 2, "amount": 20}])
    write(modern, [{"id": 2, "amount": 20}, {"id": 1, "amount": 10.01}])
    return {"legacy": str(legacy), "modern": str(modern), "key": "id", "tolerances": {"amount": 0.01}}


def test_reconciliation_tolerance_and_missing_extra_changes(snapshots):
    assert reconcile(snapshots)["status"] == "passed"
    write(Path(snapshots["modern"]), [{"id": 1, "amount": 10.02}, {"id": 3, "amount": 30}])
    report = reconcile(snapshots)
    assert report["status"] == "failed"
    assert report["extra"] == report["missing"] == report["changed"] == 1
    assert report["field_mismatches"] == {"amount": 1}
    assert "10.02" not in json.dumps(report)


@pytest.mark.parametrize("bad", [[], [{"id": 1}, {"id": 1}], [{"amount": 1}], [{"id": None}], None])
def test_invalid_or_missing_snapshot_blocks(snapshots, bad):
    path = Path(snapshots["modern"])
    if bad is None:
        path.unlink()
    else:
        write(path, bad)
    assert reconcile(snapshots)["status"] == "failed"


def test_csv_composite_key(tmp_path):
    left, right = tmp_path / "left.csv", tmp_path / "right.csv"
    left.write_text("tenant,id,n\na,1,3.00\nb,1,4\n")
    right.write_text("tenant,id,n\nb,1,4\na,1,3\n")
    config = {"legacy": str(left), "modern": str(right), "key": ["tenant", "id"],
              "tolerances": {"n": 0}}
    assert reconcile(config)["status"] == "passed"


def test_performance_median_inclusive_boundary_and_missing_evidence():
    cfg = {"baseline_ms": {"one": 100}, "max_regression_percent": 10, "samples": 3}
    parity = {"scenarios_compared": 1, "timings": [{"scenario": "one", "samples_ms": [110, 1000, 99]}]}
    report = performance(cfg, parity)
    assert report["status"] == "passed"
    assert report["scenarios"]["one"]["regression_percent"] == 10
    parity["timings"][0]["samples_ms"][0] = 111
    assert performance(cfg, parity)["status"] == "failed"
    assert performance(cfg, {})["status"] == "failed"
    for key, value in [("baseline_ms", 0), ("baseline_ms", {"other": 20}), ("samples", 2),
                       ("samples", False), ("max_regression_percent", -1)]:
        assert performance({**cfg, key: value}, parity)["error"]


@pytest.fixture
def project(tmp_path, monkeypatch, snapshots):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "inc.cbl").write_text("COMPUTE RESULT = X + 1.")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    write(fixtures / "one.json", {"id": "one", "input": {"x": 2}, "expected_output": {"result": 3}})
    config = read(Path("project.config.json"))
    config["legacy"].update(source_paths=[str(legacy)], db_script_paths=[])
    config["target"]["backend"] = "FastAPI"
    config["output"] = {"outputs_dir": str(tmp_path / "out")}
    config["parity"] = {"fixtures": str(fixtures)}
    config["reconciliation"] = snapshots
    config["performance"] = {"baseline_ms": {"one": 30000}, "max_regression_percent": 0, "samples": 2}
    path = tmp_path / "config.json"
    write(path, config)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["run_lifecycle", "--config", str(path), *args])
        return run_lifecycle.main()

    return tmp_path / "out", run


def reviewed(root, run):
    assert run() == 2
    path = root / "rules/rules.json"
    payload = read(path)
    payload["rules"][0]["coverage_status"] = "migrated"
    write(path, payload)


def test_versions_resume_failed_gate_and_verify(project, snapshots):
    root, run = project
    reviewed(root, run)
    paused = read(root / "reports/release.json")
    assert paused["decision"] == "PAUSED"
    modern = Path(snapshots["modern"])
    original = modern.read_bytes()
    write(modern, [{"id": 4, "amount": 3}])
    assert run("--resume", "--approve", "--by", "Test client") == 1
    blocked = read(root / "reports/release.json")
    assert blocked["stages"]["inventory"]["status"] == "reused"
    assert blocked["stages"]["rules"]["status"] == "passed"
    assert blocked["decision"] == "BLOCK"
    assert blocked["reconciliation"]["status"] == "failed"
    archived = root / "runs" / blocked["run_id"]
    assert verify(archived) == []
    modern.write_bytes(original)
    assert run("--resume") == 0
    release = read(root / "reports/release.json")
    assert release["resumed_from"] == blocked["run_id"]
    assert release["approval"]["approved_by"] == "Test client"
    assert release["performance"]["status"] == "passed"
    assert release["reconciliation"]["status"] == "passed"
    assert release["stages"]["build"]["status"] == "reused"
    for stage in ("approval", "parity", "coverage"):
        assert release["stages"][stage]["status"] == "passed"
    assert len(read(root / "reports/parity.json")["timings"][0]["samples_ms"]) == 2
    assert read(archived / "reports/release.json") == blocked
    assert run("--verify-run", blocked["run_id"]) == 0
    (archived / "rules/rules.json").write_text("tampered")
    assert run("--verify-run", blocked["run_id"]) == 1
    assert run("--resume", blocked["run_id"]) == 0
    assert read(root / "reports/release.json")["stages"]["rules"]["status"] == "passed"


def test_resume_invalidates_changed_source_and_approval(project):
    root, run = project
    reviewed(root, run)
    assert run("--approve", "--by", "Test client") == 0
    (root.parent / "legacy/inc.cbl").write_text("COMPUTE RESULT = X + 2.")
    assert run("--resume") == 2
    report = read(root / "reports/release.json")
    assert report["approval"]["status"] == "stale"
    assert report["stages"]["inventory"]["status"] == "passed"
    assert "build" not in report["stages"]
    assert not (root / "reports/coverage_all.json").exists()


def test_resume_rechecks_changed_fixtures_and_reports_build_failure(project):
    root, run = project
    reviewed(root, run)
    assert run("--approve", "--by", "Test client") == 0
    write(root.parent / "fixtures/one.json", {"id": "one", "input": {"x": 2}, "expected_output": 42})
    assert run("--resume") == 1
    report = read(root / "reports/release.json")
    assert report["decision"] == "BLOCK"
    assert report["stages"]["build"]["status"] == "failed"
    assert "parity" not in report["stages"]


def test_performance_regression_blocks_even_when_parity_passes(project):
    root, run = project
    cfg = root.parent / "config.json"
    config = read(cfg)
    config["performance"]["baseline_ms"] = 0.000001
    write(cfg, config)
    reviewed(root, run)
    assert run("--approve", "--by", "Test client") == 1
    release = read(root / "reports/release.json")
    assert release["parity"]["status"] == "passed"
    assert release["performance"]["status"] == "failed"
    assert [c["id"] for c in release["checks"] if not c["passed"]] == ["COV-012"]


def test_unconfigured_checks_are_explicitly_skipped(project):
    root, run = project
    cfg = root.parent / "config.json"
    config = read(cfg)
    del config["performance"], config["reconciliation"]
    write(cfg, config)
    reviewed(root, run)
    assert run("--approve", "--by", "Test client") == 0
    release = read(root / "reports/release.json")
    assert release["performance"]["status"] == release["reconciliation"]["status"] == "skipped"


def test_interrupted_run_resumes_at_incomplete_stage(project, monkeypatch):
    root, run = project

    def interrupt(self):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run_lifecycle.DesignAgent, "run", interrupt)
        assert run() == 130
    stopped = read(root / "reports/release.json")
    assert stopped["error"] == "Interrupted"
    assert stopped["decision"] == "BLOCK"
    assert stopped["stages"]["design"]["status"] == "failed"
    assert run("--resume") == 2
    stages = read(root / "reports/release.json")["stages"]
    assert stages["docs"]["status"] == "reused"
    assert stages["design"]["status"] == "passed"


def test_evidence_edit_during_release_blocks(project, monkeypatch):
    root, run = project
    reviewed(root, run)
    original = run_lifecycle.CoverageAgent.run

    def edit_after_validation(self):
        result = original(self)
        (root / "docs/LEGACY_ARCHITECTURE.md").write_text("unexpected edit")
        return result

    monkeypatch.setattr(run_lifecycle.CoverageAgent, "run", edit_after_validation)
    assert run("--approve", "--by", "Test client") == 1
    release = read(root / "reports/release.json")
    assert release["changed_artifacts"] == ["docs/LEGACY_ARCHITECTURE.md"]
    assert release["decision"] == "BLOCK"


def test_reconciliation_rejects_same_file(snapshots):
    snapshots["modern"] = snapshots["legacy"]
    assert reconcile(snapshots)["status"] == "failed"
