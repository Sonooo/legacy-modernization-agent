"""Real compiler and runtime tests in isolated project directories."""

import json
from pathlib import Path
import sys

import pytest

from agents.build_agent import BuildAgent
from agents.coverage_agent import CoverageAgent
from agents.parity_agent import ParityAgent
from core.expressions import expression
from scripts import run_lifecycle


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def prepare(tmp_path, monkeypatch, backend):
    config = read(Path("project.config.json"))
    config["target"]["backend"] = backend
    root = tmp_path / "out"
    config["output"] = {"outputs_dir": str(root)}
    cfg = tmp_path / "config.json"
    write(cfg, config)
    monkeypatch.setattr(sys, "argv", ["run_lifecycle", "--config", str(cfg)])
    assert run_lifecycle.main() == 2
    rules = read(root / "rules/rules.json")
    for rule in rules["rules"]:
        rule["coverage_status"] = "migrated"
    write(root / "rules/rules.json", rules)
    sys.argv.extend(["--approve", "--by", "Test client"])
    return cfg, root


@pytest.mark.parametrize("backend,lang,service", [
    ("NestJS", "typescript", "dist/service.js"),
    ("FastAPI", "python", "service.py"),
])
def test_generated_order_service_compiles_runs_and_traces_both_sources(
        tmp_path, monkeypatch, backend, lang, service):
    cfg, root = prepare(tmp_path, monkeypatch, backend)
    assert run_lifecycle.main() == 0
    folder = root / "code/antigravity"
    record = read(folder / "build_record.json")
    assert record["language"] == lang
    assert record["compilation"]["passed"]
    assert record["tests"]["passed"] and record["tests"]["count"] == 4
    assert len(record["rules"]) == 14
    assert (folder / service).exists()
    report = read(root / "reports/parity.json")
    assert report["matching"] == 3
    assert set(report["verified_rules"]) == set(record["rules"])
    for rid, trace in record["rules"].items():
        assert (folder / trace["file"]).exists()
        for branch in trace["branch_ids"]:
            assert any(branch in case["branch_ids"] for case in report["evidence"][rid])
    assert CoverageAgent(cfg).run().ok
    with (folder / service).open("a") as f:
        f.write("\n")
    assert not CoverageAgent(cfg).run().ok
    assert not ParityAgent(cfg).run(new=folder).ok


def test_compiler_rejects_type_error_and_preserves_manual_edit(tmp_path, monkeypatch):
    cfg, root = prepare(tmp_path, monkeypatch, "NestJS")
    assert run_lifecycle.main() == 0
    folder = root / "code/antigravity"
    rule = next(folder.glob("RULE-*.ts"))
    text = rule.read_text() + "\nconst broken: number = 'wrong';\n"
    rule.write_text(text)
    result = BuildAgent(cfg).run(ai_tool="antigravity")
    assert not result.ok
    assert "TS2322" in result.records[0]["compilation"]["output"]
    assert not result.records[0]["tests"]["passed"]
    assert rule.read_text() == text
    assert not CoverageAgent(cfg).run().ok


def test_generated_tests_block_incorrect_result(tmp_path, monkeypatch):
    cfg, root = prepare(tmp_path, monkeypatch, "FastAPI")
    assert run_lifecycle.main() == 0
    folder = root / "code/antigravity"
    for path in folder.glob("RULE_*.py"):
        path.write_text(path.read_text().replace("0.1)", "0.2)").replace(" = 0.1\n", " = 0.2\n"))
    result = BuildAgent(cfg).run(ai_tool="antigravity")
    assert not result.ok
    assert result.records[0]["compilation"]["passed"]
    assert "AssertionError" in result.records[0]["tests"]["output"]


def test_unsupported_backend_stops_before_parity(tmp_path, monkeypatch):
    _, root = prepare(tmp_path, monkeypatch, "UnknownStack")
    assert run_lifecycle.main() == 1
    record = read(root / "code/antigravity/build_record.json")
    assert "Unsupported backend" in record["errors"][0]
    assert not (root / "reports/parity.json").exists()


@pytest.mark.parametrize("python", [True, False])
def test_expression_subset_rejects_calls_and_handles_subtraction(python):
    assert expression("p_total-v_tax", python, False) == '(s["total"] - s["tax"])'
    with pytest.raises(ValueError):
        expression("arbitrary_call(p_total)", python, False)


def test_explicit_tool_contract_reuses_unchanged_source(tmp_path, monkeypatch):
    config = read(Path("project.config.json"))
    legacy = tmp_path / "src"
    legacy.mkdir()
    (legacy / "calc.cbl").write_text("COMPUTE TOTAL = AMOUNT + 1.")
    config["legacy"].update(source_paths=[str(legacy)], db_script_paths=[])
    config["target"]["backend"] = "FastAPI"
    config["output"] = {"outputs_dir": str(tmp_path / "out")}
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    write(fixtures / "sample.json", {"id": "add", "input": {"amount": 8},
                                    "expected_output": {"total": 9}})
    config["parity"] = {"fixtures": str(fixtures)}
    generator = tmp_path / "tool.py"
    generator.write_text("""import json, sys
from pathlib import Path
req = json.load(sys.stdin)
assert req["version"] == 1 and req["language"] == "python"
mapping = req["mapping"]
rid = mapping["rule_id"]
name = mapping["implementation"]["symbol"]
source = f"def {name}(s, trace):\\n    trace.append('{rid}')\\n    s['total'] = s['amount'] + 1\\n"
print(json.dumps({"rule_id": rid, "source": source}))
with Path(__file__).with_suffix(".log").open("a") as log:
    log.write("called")
""")
    config["generation"] = {"commands": {"local": [sys.executable, str(generator)]}}
    cfg = tmp_path / "config.json"
    write(cfg, config)
    monkeypatch.setattr(sys, "argv", ["run_lifecycle", "--config", str(cfg), "--ai-tool", "local"])
    assert run_lifecycle.main() == 2
    assert not generator.with_suffix(".log").exists()
    path = tmp_path / "out/rules/rules.json"
    data = read(path)
    data["rules"][0]["coverage_status"] = "migrated"
    write(path, data)
    sys.argv.extend(["--approve", "--by", "Test client"])
    assert run_lifecycle.main() == 0
    assert BuildAgent(cfg).run(ai_tool="local").ok
    assert generator.with_suffix(".log").read_text() == "called"


def test_unsupported_logic_blocks_instead_of_emitting_placeholder(tmp_path, monkeypatch):
    cfg, root = prepare(tmp_path, monkeypatch, "FastAPI")
    legacy = tmp_path / "src"
    legacy.mkdir()
    (legacy / "legacy.cbl").write_text("CALL 'PRICE-SERVICE'.")
    config = read(cfg)
    config["legacy"].update(source_paths=[str(legacy)], db_script_paths=[])
    write(cfg, config)
    assert run_lifecycle.main() == 1
    record = read(root / "code/antigravity/build_record.json")
    assert "Unsupported process" in record["errors"][0]
    assert not record["compilation"]["passed"]
    assert not (root / "reports/parity.json").exists()


def test_generated_nested_tariff_decisions_use_actual_inputs(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "tariff.sql").write_text("""CREATE PROCEDURE tariff IS
BEGIN
 IF p_units > 37 THEN
   IF p_exempt = 1 THEN p_fee := 0;
   ELSE p_fee := (p_units-37) * 3; END IF;
 ELSE p_fee := 2;
 END IF;
END tariff;""")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    write(fixtures / "tariff.json", [
        {"id": str(i), "input": {"units": units, "exempt": exempt}, "expected_output": {"fee": fee}}
        for i, (units, exempt, fee) in enumerate([(37, 0, 2), (38, 1, 0), (46, 0, 27)])
    ])
    config = read(Path("project.config.json"))
    config["legacy"].update(source_paths=[], db_script_paths=[str(legacy)])
    config["target"]["backend"] = "FastAPI"
    config["output"] = {"outputs_dir": str(tmp_path / "out")}
    config["parity"] = {"fixtures": str(fixtures)}
    cfg = tmp_path / "config.json"
    write(cfg, config)
    monkeypatch.setattr(sys, "argv", ["run_lifecycle", "--config", str(cfg)])
    assert run_lifecycle.main() == 2
    path = tmp_path / "out/rules/rules.json"
    data = read(path)
    for rule in data["rules"]:
        rule["coverage_status"] = "migrated"
    write(path, data)
    sys.argv.extend(["--approve", "--by", "Test client"])
    assert run_lifecycle.main() == 0
    report = read(tmp_path / "out/reports/parity.json")
    assert report["matching"] == 3
    inner = next(r for r in data["rules"] if "parent_branch_id" in r and "branches" in r)
    assert [e["scenario"] for e in report["evidence"][inner["id"]]] == ["1", "2"]
