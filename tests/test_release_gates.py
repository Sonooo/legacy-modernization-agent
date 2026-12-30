"""Release checks use only temporary inputs, approvals and generated files."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from agents.approval_agent import ApprovalAgent
from agents.build_agent import BuildAgent
from agents.coverage_agent import CoverageAgent
from agents.parity_agent import ParityAgent
from agents.rule_extraction_agent import RuleExtractionAgent
from core.coverage_gate import evaluate_coverage_gate
from scripts import run_lifecycle


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def project(tmp_path, monkeypatch):
    config = read(Path("project.config.json"))
    source = tmp_path / "legacy"
    source.mkdir()
    (source / "add.cbl").write_text("       COMPUTE TOTAL = AMOUNT + 1.\n")
    config["legacy"].update(source_paths=[str(source)], db_script_paths=[])
    config["output"] = {"outputs_dir": str(tmp_path / "out")}
    config["parity"] = {
        "fixtures": str(tmp_path / "fixtures"),
        "runner": [sys.executable, "-c", "import json,sys; print(json.load(sys.stdin)+1)"],
    }
    cfg = tmp_path / "config.json"
    write(cfg, config)
    monkeypatch.setattr(sys, "argv", ["run_lifecycle", "--config", str(cfg)])
    return cfg


def test_empty_extraction_blocks_release(project):
    root = project.parent / "out"
    write(root / "rules/rules.json", {"rules": []})
    write(root / "rules/business_questions.json", {"questions": []})
    assert evaluate_coverage_gate([], [])["decision"] == "BLOCK"
    result = CoverageAgent(project).run()
    assert result.metadata["report"]["decision"] == "BLOCK"
    assert "Empty rule set" in next(c for c in result.metadata["report"]["checks"]
                                    if c["id"] == "COV-006")["details"]


@pytest.mark.parametrize("problem", ["missing", "unparsed", "inventory_error", "unreadable"])
def test_incomplete_extraction_blocks_even_with_other_rules(project, problem):
    base = project.parent
    bad = base / "bad.cbl"
    if problem == "unparsed":
        bad.write_text("unsupported syntax")
    if problem == "unreadable":
        bad.write_bytes(b"\xff")
    artifacts = [{"path": str(base / "legacy/add.cbl"), "type": "code"}]
    if problem != "inventory_error":
        artifacts.append({"path": str(bad), "type": "code"})
    write(base / "inventory.json", {"artefacts": artifacts,
          "errors": ["scan failed"] if problem == "inventory_error" else []})
    result = RuleExtractionAgent(project).run(inventory=base / "inventory.json")
    assert result.records and result.errors and not result.ok
    assert read(base / "out/rules/rules.json")["errors"] == result.errors
    assert not CoverageAgent(project).run().ok


def test_inventory_failure_stops_lifecycle(project):
    (project.parent / "legacy/add.cbl").unlink()
    assert run_lifecycle.main() == 1
    assert not (project.parent / "out/plan").exists()


def test_changed_plan_revokes_approval_and_blocks_direct_build(project):
    assert run_lifecycle.main() == 2
    gate = ApprovalAgent(project)
    assert gate.run(approve=True, by="Test client").ok
    assert run_lifecycle.main() == 1  # Unchanged plan, unfinished implementation
    assert gate.run().ok
    plan = gate.outputs_root / "plan/MODERNIZATION_PLAN.json"
    write(plan, {**read(plan), "epics": []})
    assert not gate.run().ok
    with pytest.raises(PermissionError):
        BuildAgent(project).run(require_approval=False)


def test_placeholder_stops_build_before_parity(project):
    assert run_lifecycle.main() == 2
    root = project.parent / "out"
    rid = read(root / "rules/rules.json")["rules"][0]["id"]
    path = root / "code/antigravity" / (rid + ".ts")
    path.parent.mkdir(parents=True)
    path.write_text("export function " + rid.replace("-", "_") + "() { throw Error('Not yet implemented'); }")
    sys.argv.extend(["--approve", "--by", "Test client"])
    assert run_lifecycle.main() == 1
    root = project.parent / "out"
    record = read(root / "code/antigravity/build_record.json")
    assert "Unimplemented rule" in record["errors"][0]
    assert not (root / "reports/parity.json").exists()


@pytest.mark.parametrize("case", ["empty", "missing_app", "no_runner", "mismatch", "missing_expected", "crash"])
def test_parity_cannot_pass_without_observed_match(project, case):
    modern = project.parent / "app"
    if case != "missing_app":
        modern.mkdir()
    agent = ParityAgent(project)
    scenario = {"id": "one", "mode": "baseline", "input": 1, "expected_output": 2}
    if case == "mismatch":
        scenario.update(expected_output=9, actual_output=9)
    if case == "missing_expected":
        del scenario["expected_output"]
    if case == "no_runner":
        del agent.config["parity"]["runner"]
    if case == "crash":
        agent.config["parity"]["runner"] = [sys.executable, "-c", "exit(1)"]
    if case != "empty":
        write(project.parent / "fixtures/add.json", scenario)
    result = agent.run(new=modern)
    assert not result.ok
    if case == "mismatch":
        assert result.records[0]["mismatches"][0]["actual"] == 2


@pytest.mark.parametrize("failure", ["coverage", "parity", None])
def test_lifecycle_release_requires_current_parity_and_coverage(project, failure):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for executable rule test")
    config = read(project)
    config["parity"]["runner"] = [node, "-e", """
        const fs = require('fs');
        const file = fs.readdirSync('.').find(name => name.startsWith('RULE-'));
        const apply = Object.values(require('./' + file))[0];
        console.log(JSON.stringify(apply(JSON.parse(fs.readFileSync(0, 'utf8')))));
    """]
    write(project, config)
    assert run_lifecycle.main() == 2
    root = project.parent / "out"
    rules_path = root / "rules/rules.json"
    data = read(rules_path)
    rule = data["rules"][0]
    if failure != "coverage":
        rule["coverage_status"] = "migrated"
        write(rules_path, data)
    implementation = root / "code/antigravity" / (rule["id"] + ".ts")
    implementation.parent.mkdir(parents=True)
    symbol = rule["id"].replace("-", "_")
    implementation.write_text(f"exports.{symbol} = x => x + 1;")
    write(project.parent / "fixtures/add.json", {
        "id": "one", "input": 1, "expected_output": 3 if failure == "parity" else 2,
        "rule_ids": [rule["id"]],
    })
    sys.argv.extend(["--approve", "--by", "Test client"])
    assert run_lifecycle.main() == (1 if failure else 0)
    report = read(root / "reports/coverage_all.json")
    assert report["decision"] == ("BLOCK" if failure else "RELEASE")
    checks = {c["id"]: c["passed"] for c in report["checks"]}
    assert checks["COV-004"] == (failure != "parity")
    assert checks["COV-002"] == (failure != "coverage")
    if not failure:
        assert CoverageAgent(project).run(module="add.cbl").ok
        implementation.write_text(f"exports.{symbol} = x => x + 2;")
        assert not CoverageAgent(project).run().ok


@pytest.mark.parametrize("artifact", ["designs/design_all.json", "rules/business_questions.json",
                                      "plan/MODERNIZATION_PLAN.md", "source"])
def test_changes_to_reviewed_inputs_invalidate_approval(project, artifact):
    assert run_lifecycle.main() == 2
    gate = ApprovalAgent(project)
    assert gate.run(approve=True, by="Test client").ok
    path = gate.outputs_root / artifact
    if artifact == "source":
        (project.parent / "legacy/add.cbl").write_text("       COMPUTE TOTAL = AMOUNT + 2.")
    elif path.suffix == ".md":
        path.write_text("Revised scope")
    else:
        write(path, {**read(path), "revision": 2})
    assert not gate.run().ok


def test_missing_questions_blocks_release(project):
    assert run_lifecycle.main() == 2
    (project.parent / "out/rules/business_questions.json").unlink()
    result = CoverageAgent(project).run()
    checks = {c["id"]: c["passed"] for c in result.metadata["report"]["checks"]}
    assert not result.ok and not checks["COV-006"]


def test_json_numbers_and_booleans():
    from agents.parity_agent import equivalent

    assert equivalent({"amount": 13500}, {"amount": 13500.0})
    assert not equivalent([True], [1])


def test_branch_evidence_and_build_trace(project):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for executable rule test")
    (project.parent / "legacy/add.cbl").write_text(
        "IF AMOUNT > 0\n MOVE 1 TO RESULT\nELSE\n MOVE 0 TO RESULT\nEND-IF."
    )
    config = read(project)
    config["parity"]["runner"] = [node, "run.cjs"]
    write(project, config)
    assert run_lifecycle.main() == 2
    root = project.parent / "out"
    path = root / "rules/rules.json"
    payload = read(path)
    decision, positive, other = payload["rules"]
    directory = root / "code/antigravity"
    directory.mkdir(parents=True)
    snippets = [
        f"x => x > 0 ? require('./{positive['id']}.ts').{positive['id'].replace('-', '_')}()"
        f" : require('./{other['id']}.ts').{other['id'].replace('-', '_')}()",
        "() => 1", "() => 0",
    ]
    for rule, snippet in zip(payload["rules"], snippets):
        rule["coverage_status"] = "migrated"
        symbol = rule["id"].replace("-", "_")
        (directory / f"{rule['id']}.ts").write_text(f"exports.{symbol} = {snippet};")
    write(path, payload)
    (directory / "run.cjs").write_text(
        f"const apply = Object.values(require('./{decision['id']}.ts'))[0];\n"
        "console.log(JSON.stringify(apply(JSON.parse(require('fs').readFileSync(0, 'utf8')))));"
    )
    scenarios = [
        {"id": name, "input": value, "expected_output": value,
         "rule_ids": [decision["id"], child["id"]], "branch_ids": [branch["id"]]}
        for name, value, child, branch in zip(
            ("positive", "zero"), (1, 0), (positive, other), decision["branches"]
        )
    ]
    fixtures = project.parent / "fixtures/add.json"
    write(fixtures, scenarios)
    sys.argv.extend(["--approve", "--by", "Test client"])
    assert run_lifecycle.main() == 0
    report = read(root / "reports/coverage_all.json")
    trace = report["traceability"][decision["id"]]
    assert trace["source"]["line_end"] == 5
    assert trace["file"] == decision["id"] + ".ts"
    assert trace["symbol"] == decision["id"].replace("-", "_")
    assert [case["scenario"] for case in trace["scenarios"]] == ["positive", "zero"]
    record_path = directory / "build_record.json"
    record = read(record_path)
    record["rules"][decision["id"]]["file"] = "other.ts"
    write(record_path, record)
    result = CoverageAgent(project).run()
    assert not result.ok
    checks = {c["id"]: c for c in result.metadata["report"]["checks"]}
    assert checks["COV-009"]["details"] == [decision["id"]]

    scenarios[1]["branch_ids"] = []
    write(fixtures, scenarios)
    assert run_lifecycle.main() == 1
    checks = {c["id"]: c for c in read(root / "reports/coverage_all.json")["checks"]}
    assert checks["COV-004"]["passed"]
    assert checks["COV-005"]["details"] == [decision["branches"][1]["id"]]
