"""End-to-end 6-stage HITL modernization lifecycle runner.

Lifecycle stages:
  1. Parsing & extracting logic from legacy (InventoryAgent + RuleExtractionAgent)
  2. Documentation of architecture & functionalities (DocumentationAgent)
  3. Planning modernized app architecture (DesignAgent)
  4. Create plan document: architecture, design, epics, stories (PlanningAgent)
  5. Confirmation from client — Human-in-the-Middle gate (ApprovalAgent)
  6. Proceed with development of modernized application (BuildAgent + ParityAgent + CoverageAgent)

Usage:
    python scripts/run_lifecycle.py --config project.config.mern.json
    python scripts/run_lifecycle.py --config project.config.mern.json --approve --by "Saurabh"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.run_history import Run, sha, sources, verify  # noqa: E402
from agents.approval_agent import ApprovalAgent  # noqa: E402
from agents.build_agent import BuildAgent  # noqa: E402
from agents.coverage_agent import CoverageAgent  # noqa: E402
from agents.design_agent import DesignAgent  # noqa: E402
from agents.documentation_agent import DocumentationAgent  # noqa: E402
from agents.inventory_agent import InventoryAgent  # noqa: E402
from agents.parity_agent import ParityAgent, fixture_digest, snapshot  # noqa: E402
from agents.planning_agent import PlanningAgent  # noqa: E402
from agents.rule_extraction_agent import RuleExtractionAgent  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 6-stage HITL modernization lifecycle")
    parser.add_argument("--config", default="project.config.json")
    parser.add_argument("--ai-tool", default="antigravity")
    parser.add_argument("--approve", action="store_true", help="Record client approval at Stage 5")
    parser.add_argument("--by", default=None, help="Client approver name")
    parser.add_argument("--notes", default=None, help="Client approval notes")
    parser.add_argument("--resume", nargs="?", const="latest", metavar="RUN_ID",
                        help="Reuse verified checkpoints from the latest or a specified run")
    parser.add_argument("--verify-run", metavar="RUN_ID", help="Check archived hashes without running agents")
    args = parser.parse_args()

    inventory = InventoryAgent(config_path=args.config)
    root = inventory.outputs_root
    try:
        if args.verify_run:
            if not (len(args.verify_run) == 32 and all(c in "0123456789abcdef" for c in args.verify_run)):
                raise ValueError("Invalid run ID")
            damaged = verify(root / "runs" / args.verify_run)
            print(f"Changed or missing artifacts: {damaged}")
            return int(bool(damaged))
        run = Run(inventory, args.ai_tool, args.resume)
    except (ValueError, OSError, KeyError) as exc:
        print(f"Cannot open run: {exc}")
        return 1
    try:
        for filename in ("coverage_all.json", "coverage_all.md", "parity.json", "performance.json",
                         "reconciliation.json", "release.json", "release.md"):
            (root / "reports" / filename).unlink(missing_ok=True)
        code = execute(run, inventory, args)
    except KeyboardInterrupt:
        run.summary["error"] = "Interrupted"
        run.finish(1)
        return 130
    except Exception as exc:
        print(f"Lifecycle failed: {exc}")
        run.summary["error"] = type(exc).__name__
        code = 1
    return run.finish(code)


def execute(run, inventory, args):
    cfg = args.config
    root = run.root
    for name, agent in [
        ("inventory", inventory), ("rules", RuleExtractionAgent(cfg)),
        ("docs", DocumentationAgent(cfg)), ("design", DesignAgent(cfg)), ("plan", PlanningAgent(cfg)),
    ]:
        if name == "design" and inventory.config.get("application"):
            run.reusable = False  # Refresh the current application before approval.
        result = run.stage(name, agent.run)
        if result is not None and not result.ok:
            return 1

    approval = run.stage("approval", lambda: ApprovalAgent(cfg).run(
        approve=args.approve, by=args.by, notes=args.notes))
    record = approval.records[0]
    run.summary["approval"] = {k: record.get(k) for k in
                               ("status", "approved_by", "approved_at", "plan_digest")}
    if not approval.ok:
        return 2

    folder = root / "code" / args.ai_tool
    parity = ParityAgent(cfg)
    fixtures = Path(inventory.config.get("parity", {}).get("fixtures", "./tests/fixtures"))
    inputs = {"fixtures": fixture_digest(parity.load_scenarios(fixtures)),
              "approval": record["plan_digest"]}
    build_path = folder / "build_record.json"
    if run.reusable and build_path.is_file():
        if snapshot(folder) != json.loads(build_path.read_text(encoding="utf-8")).get("files"):
            run.reusable = False
    build = run.stage("build", lambda: BuildAgent(cfg).run(ai_tool=args.ai_tool), inputs)
    metadata = json.loads(build_path.read_text(encoding="utf-8"))
    run.summary["build"] = {k: metadata[k] for k in ("language", "compilation", "tests")}
    if metadata.get("application"):
        app = json.loads((folder / "modernization-manifest.json").read_text(encoding="utf-8"))
        run.summary["application"] = {k: app.get(k) for k in ("mode", "root", "changes", "conflicts")}
    if build is not None and not build.ok:
        return 1
    comparison = run.stage("parity", lambda: parity.run(new=folder))
    run.summary["parity"] = {k: comparison.records[0][k] for k in
                             ("status", "matching", "scenarios_compared", "fixture_digest", "observations", "errors")}
    coverage = run.stage("coverage", CoverageAgent(cfg).run)
    report = coverage.metadata["report"]
    run.summary.update({k: report[k] for k in ("checks", "assurance", "reconciliation", "performance", "total_rules")})
    if (sources(inventory) != run.manifest["source_sha256"]
            or sha(Path(cfg).read_bytes()) != run.manifest["config_sha256"]):
        run.summary["error"] = "Inputs changed during execution"
        return 1
    if comparison.ok and coverage.ok:
        changed = run.changed_artifacts()
        if changed:
            run.summary["error"] = "Evidence changed during execution"
            run.summary["changed_artifacts"] = changed
            return 1
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
