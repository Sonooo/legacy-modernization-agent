"""Full-stack application generation, safe adoption and ownership regressions."""

import json
from pathlib import Path

import pytest

from agents.approval_agent import ApprovalAgent
from agents.build_agent import BuildAgent
from agents.design_agent import DesignAgent
from agents.inventory_agent import InventoryAgent
from agents.planning_agent import PlanningAgent
from agents.rule_extraction_agent import RuleExtractionAgent
from core import application_build
from core.application import application_files, application_root, compare, hashes, inspect, specification
from core.application_build import build_application
from core.fullstack import resources


def config(tmp_path, mode="generate"):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "model.js").write_text(
        "const categorySchema = new mongoose.Schema({name:{type:String,required:true,maxlength:32}});"
    )
    app = {"mode": mode}
    if mode == "generate":
        app["resources"] = [{"name": "Category", "path": "categories",
                             "schema": "categorySchema", "fields": ["name"]}]
    else:
        for side in ("backend", "frontend"):
            folder = tmp_path / "app" / side
            (folder / "src").mkdir(parents=True)
            (folder / "package.json").write_text('{"scripts":{"build":"tsc"}}')
            (folder / ".env.local").write_text("PRIVATE=not-for-export")
        (tmp_path / "app/backend/src/controller.ts").write_text("""
        @Controller('api') class Orders {
            @Get('orders/:id') @UseGuards(OwnerGuard) read(){return this.orders.find();}
        }""")
        (tmp_path / "app/frontend/src/page.tsx").write_text("export const Manual = () => <main/>;")
    return {"target": {"backend": "NestJS", "frontend": "Next.js", "database": "MongoDB"},
            "legacy": {"language": "MERN", "source_paths": [str(legacy)]},
            "application": app, "output": {"outputs_dir": str(tmp_path / "out"),
                                          "modernized_dir": str(tmp_path / "app")}}


def planned(tmp_path, cfg):
    file = tmp_path / "project.json"
    file.write_text(json.dumps(cfg))
    for agent in (InventoryAgent, RuleExtractionAgent, DesignAgent, PlanningAgent):
        assert agent(file).run().ok
    design = json.loads((tmp_path / "out/designs/design_all.json").read_text())
    return file, design


@pytest.fixture
def fast_build(monkeypatch):
    def validate(files, offline):
        return {side: {"install": {"passed": True}, "build": {"passed": True}}
                for side in ("backend", "frontend")}, {}
    monkeypatch.setattr(application_build, "validate", validate)


def test_real_full_stack_generation_and_compilation(tmp_path):
    cfg = config(tmp_path)
    file, design = planned(tmp_path, cfg)
    assert design["application"]["resources"][0]["fields"]["name"]["maxlength"] == 32
    agent = BuildAgent(file)
    with pytest.raises(PermissionError):
        agent.run()
    assert not (tmp_path / "app").exists()
    assert ApprovalAgent(file).run(approve=True, by="Test client").ok
    result = agent.run()
    report = json.loads(Path(result.outputs[0]).read_text())
    assert result.ok, report["projects"]
    assert result.records[0]["tests"]["passed"]
    assert report["projects"]["frontend"]["build"]["passed"]
    assert report["projects"]["frontend"]["test"]["passed"]
    assert report["projects"]["backend"]["test"]["passed"]
    assert len(report["inventory"]["endpoints"]) == 5
    assert (tmp_path / "app/frontend/src/app/categories/page.tsx").exists()
    assert (tmp_path / "app/backend/src/categories.module.ts").exists()


def test_adoption_preserves_existing_files_and_omits_secrets(tmp_path, fast_build):
    cfg = config(tmp_path, "adopt")
    _, design = planned(tmp_path, cfg)
    root = application_root(cfg)
    before = hashes(application_files(root))
    report = build_application(cfg, design, tmp_path / "out")
    assert not report["errors"]
    assert report["changes"] == ["frontend/src/lib/modernization-api.ts"]
    assert all(report["files"][name] == digest for name, digest in before.items())
    assert not any(".env" in name for name in report["files"])
    assert "not-for-export" not in json.dumps(report)
    endpoint = report["inventory"]["endpoints"][0]
    assert endpoint["guards"] == ["OwnerGuard"]
    assert endpoint["calls"] == ["orders.find"]
    assert "GET /api/orders/:id" in (root / report["changes"][0]).read_text()


def test_manual_changes_survive_and_conflicting_update_is_proposed(tmp_path, fast_build):
    cfg = config(tmp_path)
    output = tmp_path / "out"
    _, design = planned(tmp_path, cfg)
    assert not build_application(cfg, design, output)["errors"]
    relative = "backend/src/categories.module.ts"
    path = tmp_path / "app" / relative
    manual = path.read_text() + "\n// hand-maintained policy\n"
    path.write_text(manual)
    _, design = planned(tmp_path, cfg)
    assert not build_application(cfg, design, output)["changes"]
    assert path.read_text() == manual
    (tmp_path / "legacy/model.js").write_text(
        "const categorySchema = new mongoose.Schema({name:{type:String,required:true,maxlength:60}});"
    )
    _, design = planned(tmp_path, cfg)
    report = build_application(cfg, design, output)
    assert report["conflicts"] == [relative]
    assert (output / "proposals" / (relative + ".proposed")).exists()
    assert path.read_text() == manual


def test_stale_design_waits_for_review(tmp_path, fast_build):
    cfg = config(tmp_path, "adopt")
    _, design = planned(tmp_path, cfg)
    (tmp_path / "app/frontend/src/page.tsx").write_text("new manual content")
    with pytest.raises(ValueError, match="changed since design"):
        build_application(cfg, design, tmp_path / "out")


def test_failed_build_does_not_publish(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    _, design = planned(tmp_path, cfg)
    monkeypatch.setattr(application_build, "validate", lambda *a: ({}, {}))
    report = build_application(cfg, design, tmp_path / "out")
    assert report["errors"]
    assert not (tmp_path / "app").exists()


def test_unmanaged_collision_is_never_overwritten(tmp_path, fast_build):
    cfg = config(tmp_path, "adopt")
    manual = tmp_path / "app/frontend/src/lib/modernization-api.ts"
    manual.parent.mkdir()
    manual.write_text("export const custom = 1;")
    _, design = planned(tmp_path, cfg)
    assert build_application(cfg, design, tmp_path / "out")["conflicts"]
    assert manual.read_text() == "export const custom = 1;"


def test_capability_comparison_distinguishes_candidates_and_missing():
    app = inspect({"backend/src/orders.ts": b"""
       @Controller('api') class Orders {
         @Put('orders/:id/status/:user') update(){}
         @Get('orders') list(){}
       }""", "frontend/src/app/page.tsx": b"const go = () => setView('cart')"})
    def flow(method, path):
        return {"trigger": {"method": method, "path": path}, "id": path, "route_id": path, "steps": []}
    rules = [{"id": "cart", "javascript": {"role": "navigation", "props": {"path": "/cart"}}}]
    caps = compare(app, rules, [flow("GET", "/api/orders"), flow("PUT", "/api/orders/:id/status:user"),
                                flow("GET", "/api/missing")], {})
    assert [c["status"] for c in caps] == ["matched", "partial", "missing", "partial"]


@pytest.mark.parametrize("path", ["../orders", "users/x", "Orders", ""])
def test_resource_names_cannot_escape_project(path):
    with pytest.raises(ValueError):
        resources({"resources": [{"name": "Order", "path": path, "fields": {"name": "String"}}]}, [])


def test_rejects_unsupported_schema_before_writing(tmp_path):
    cfg = config(tmp_path)
    cfg["application"]["resources"] = [{"name": "X", "path": "x", "fields": {"photo": "Buffer"}}]
    with pytest.raises(ValueError, match="Unsupported type"):
        specification(cfg, [], [])
    assert not (tmp_path / "app").exists()


def test_lifecycle_still_blocks_unverified_adoption(tmp_path, fast_build, monkeypatch):
    import sys
    from scripts.run_lifecycle import main

    cfg = config(tmp_path, "adopt")
    path = tmp_path / "project.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setattr(sys, "argv", ["run_lifecycle", "--config", str(path)])
    assert main() == 2
    sys.argv.extend(["--approve", "--by", "Test client"])
    assert main() == 1
    report = json.loads((tmp_path / "out/reports/release.json").read_text())
    assert report["application"]["mode"] == "adopt"
    assert report["decision"] == "BLOCK"
    assert report["parity"]["status"] == "failed"
    assert not report["build"]["tests"]["passed"]
    failed = {c["id"] for c in report["checks"] if not c["passed"]}
    assert {"COV-015", "COV-021", "COV-022"} <= failed


def test_removed_owned_source_is_not_silently_recreated(tmp_path, fast_build):
    cfg = config(tmp_path)
    _, design = planned(tmp_path, cfg)
    output = tmp_path / "out"
    assert not build_application(cfg, design, output)["errors"]
    path = tmp_path / "app/frontend/src/app/client.ts"
    path.unlink()
    _, design = planned(tmp_path, cfg)
    report = build_application(cfg, design, output)
    assert report["conflicts"] == ["frontend/src/app/client.ts"]
    assert not path.exists()
