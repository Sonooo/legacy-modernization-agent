"""Read-only application adoption audit. Writes reports outside the application."""

import argparse
from collections import Counter
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.inventory_agent import InventoryAgent
from agents.rule_extraction_agent import RuleExtractionAgent
from core.application import application_files, application_root, client_source, hashes, specification
from core.application_build import check_projects, validate
from core.run_history import dump, now, save


def audit(cfg, compile_projects=False, offline=False):
    inventory = InventoryAgent(cfg)
    config = inventory.config
    output = inventory.outputs_root / "application"
    root = application_root(config)
    with TemporaryDirectory() as tmp:
        extractor = RuleExtractionAgent(cfg)
        inventory.outputs_root = extractor.outputs_root = Path(tmp)
        scan = inventory.run()
        if not scan.ok:
            raise ValueError(scan.errors)
        extraction = extractor.run()
        if not extraction.ok:
            raise ValueError(extraction.errors)
        catalog = extractor._read_json(Path(extraction.outputs[0]))
        graph = catalog["analysis"]
        report = specification(config, extraction.records, graph["workflows"])
    report["generated_at"] = now()
    report["review_issues"] = graph["issues"]
    report["open_questions"] = len(extraction.questions)
    report["legacy_sources"] = catalog["sources"]
    report["rule_count"] = len(extraction.records)
    preview = None
    if report["mode"] == "adopt" and report["inventory"]["endpoints"]:
        preview = client_source(report["inventory"])
        save(output / "modernization-api.ts", preview)
    report["projects"] = {}
    report["errors"] = []
    report["validation"] = "not run"
    if compile_projects:
        files = application_files(root)
        if not files:
            raise ValueError("No existing application to validate")
        if preview:
            files.setdefault("frontend/src/lib/modernization-api.ts", preview.encode("utf-8"))
        results, _ = validate(files, offline=offline)
        report["projects"] = results
        report["errors"] = check_projects(results)
        if report["files"] != hashes(application_files(root)):
            report["errors"].append("Application inputs changed during validation")
        report["validation"] = "failed" if report["errors"] else "passed"
    report["summary"] = dict(Counter(c["status"] for c in report["capabilities"]))
    dump(output / "modernization-manifest.json", report)
    lines = ["# Application adoption review", "", f"Application — {root}", "",
             f"Project builds — {report['validation']}", "",
             "Static matches need behavioral verification. Partial page matches may be in-page views.", "",
             "| Legacy capability | Status | Evidence |", "|---|---|---|"]
    for c in report["capabilities"]:
        locations = sorted({f"{t['file']}:{t.get('line', 1)}" for t in c["targets"]})
        lines.append(f"| {c['name']} | {c['status']} | {', '.join(locations) or '—'} |")
    lines.extend(["", "## Route review", ""])
    lines.extend(f"- {item['message']}" for item in graph["issues"])
    save(output / "adoption.md", "\n".join(lines) + "\n")
    print(output / "adoption.md", report["summary"], report["validation"])
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", default="project.config.mern.json")
    cli.add_argument("--validate", action="store_true")
    cli.add_argument("--offline", action="store_true")
    args = cli.parse_args()
    raise SystemExit(int(bool(audit(args.config, args.validate, args.offline)["errors"])))
