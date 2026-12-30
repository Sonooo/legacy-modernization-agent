"""Coverage agent.

Validates that no legacy logic is left behind. Blocks module release until:
- every artefact is inventoried
- every rule cites source provenance
- every branch is accounted for in the modern design
- open business questions are answered or signed off
- executed parity evidence matches the approved plan and implementation

Outputs a coverage report and a pass/fail gate decision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.assurance import application_checks
from core.application import application_files, application_root, hashes
from core.release_checks import performance, reconcile
from core.structured_rules import branch_gaps, implementation, logic

from .approval_agent import ApprovalAgent
from .base import AgentResult, BaseAgent
from .build_agent import exports_symbol, is_placeholder
from .parity_agent import ParityAgent, fixture_digest, snapshot


class CoverageAgent(BaseAgent):
    """Run the no-logic-left-behind coverage gate for a module or the whole project."""

    def run(self, **kwargs) -> AgentResult:
        rules_path = Path(kwargs.get("rules", self.outputs_root / "rules" / "rules.json"))
        questions_path = Path(kwargs.get("questions", self.outputs_root / "rules" / "business_questions.json"))
        module = kwargs.get("module")
        if not rules_path.exists():
            raise FileNotFoundError(f"Rules not found: {rules_path}")

        rules_data = json.loads(rules_path.read_text(encoding="utf-8"))
        rules = rules_data.get("rules", [])
        gaps = list(rules_data.get("errors", []))
        if rules_data.get("total_rules", len(rules)) != len(rules):
            gaps.append("Rule count mismatch")

        if module:
            mod_lower = module.lower()
            rules = [
                r
                for r in rules
                if not r.get("provenance", {}).get("source_path")
                or mod_lower in r.get("provenance", {}).get("source_path", "").lower()
                or mod_lower in (r.get("provenance", {}).get("object_name") or "").lower()
                or mod_lower == (r.get("module") or "").lower()
            ]

        if not rules:
            gaps.append("Empty rule set")
        questions_data = {}
        if questions_path.exists():
            questions_data = json.loads(questions_path.read_text(encoding="utf-8"))
        questions = questions_data.get("questions", [])

        if "questions" not in questions_data or questions_data.get("total_questions", len(questions)) != len(questions):
            gaps.append("Missing or incomplete business questions")
        coverage_cfg = self.config.get("coverage", {})
        require_citation = coverage_cfg.get("require_source_citation", True)
        require_signoff = coverage_cfg.get("require_business_signoff", True)
        require_branch = coverage_cfg.get("require_branch_accounting", True)
        # Module checks can use the project-wide design approved by the lifecycle.
        designs = self.outputs_root / "designs"
        default_design = designs / f"design_{module or 'all'}.json"
        if not default_design.is_file():
            default_design = designs / "design_all.json"
        design_path = Path(kwargs.get("design", default_design))
        design_data = (
            json.loads(design_path.read_text(encoding="utf-8"))
            if design_path.exists()
            else None
        )

        # --- Checks ---
        checks: list[dict[str, Any]] = []

        # 1. Every rule has provenance
        missing_provenance = [
            r for r in rules if not r.get("provenance", {}).get("source_path")
        ]
        checks.append({
            "id": "COV-001",
            "name": "Every rule cites source provenance",
            "passed": (not require_citation) or len(missing_provenance) == 0,
            "total": len(rules),
            "failed": len(missing_provenance),
            "details": [r["id"] for r in missing_provenance],
        })

        # 2. Every rule has a coverage status
        not_covered = [
            r
            for r in rules
            if r.get("coverage_status") not in ("covered", "migrated", "deprecated")
        ]
        checks.append({
            "id": "COV-002",
            "name": "Every rule has a coverage decision (covered/migrated/deprecated)",
            "passed": len(not_covered) == 0,
            "total": len(rules),
            "failed": len(not_covered),
            "details": [r["id"] for r in not_covered],
        })

        # 3. No open questions (if required)
        open_questions = [q for q in questions if q.get("status") == "open"]
        checks.append({
            "id": "COV-003",
            "name": "No open business questions without sign-off",
            "passed": (not require_signoff) or len(open_questions) == 0,
            "total": len(questions),
            "failed": len(open_questions),
            "details": [q["id"] for q in open_questions],
        })

        def check(code: str, name: str, issues: list[str]) -> None:
            checks.append({"id": code, "name": name, "passed": not issues,
                           "total": len(rules), "failed": len(issues), "details": issues})

        check("COV-006", "Complete extraction", gaps)
        gate = ApprovalAgent(config_path=str(self.config_path))
        gate.outputs_root = self.outputs_root
        approval = gate.run(design=design_path)
        parity_path = self.outputs_root / "reports/parity.json"
        parity = json.loads(parity_path.read_text(encoding="utf-8")) if parity_path.is_file() else {}
        current = (
            approval.ok and approval.records[0]["plan_digest"] == parity.get("plan_digest")
            and rules_path.resolve() == (self.outputs_root / "rules/rules.json").resolve()
            and questions_path.resolve() == (self.outputs_root / "rules/business_questions.json").resolve()
        )
        check("COV-007", "Current plan approval and matching inputs",
              [] if current else ["Approval or parity evidence missing or stale"])

        required = {r["id"] for r in rules if r.get("coverage_status") != "deprecated"}
        missing = sorted(required - set(parity.get("verified_rules", [])))
        if parity.get("fixtures"):
            scenarios = ParityAgent.load_scenarios(Path(parity["fixtures"]))
            if not scenarios or fixture_digest(scenarios) != parity.get("fixture_digest"):
                missing.append("Parity fixtures changed")
        else:
            missing.append("Missing parity fixture evidence")
        if (parity.get("status") != "passed" or not parity.get("scenarios_compared")
                or parity.get("matching") != parity.get("scenarios_compared")):
            missing.append("No successful parity run")
        check("COV-004", "Passing parity scenarios for implemented rules", missing)

        folder = Path(parity.get("new_system", self.outputs_root / "code"))
        files = snapshot(folder)
        unfinished = []
        app_mode = bool(self.config.get("application"))
        app = {}
        if app_mode:
            path = folder / "modernization-manifest.json"
            if path.is_file():
                app = self._read_json(path)
            root = application_root(self.config)
            if (not app.get("files") or app["files"] != hashes(application_files(root))
                    or app.get("root") != str(root) or app.get("errors")):
                unfinished.append("Application missing, failed or changed since validation")
            if app.get("inventory", {}).get("diagnostics"):
                unfinished.append("Application analysis needs review")
            unfinished.extend(c["name"] for c in app.get("capabilities", []) if c["status"] != "matched")
        else:
            for rid in sorted(required):
                target = implementation(rid, (design_data or {}).get("language"))
                content = ((folder / target["file"]).read_text(encoding="utf-8")
                           if target["file"] in files else "")
                if is_placeholder(content) or not exports_symbol(content, target["symbol"], target["file"].endswith(".py")):
                    unfinished.append(rid)
        if not files or files != parity.get("files"):
            unfinished.append("Generated files missing or changed since parity")
        manifest = folder / "build_record.json"
        build = self._read_json(manifest) if manifest.is_file() else {}
        invalid = [stage for stage in ("compilation", "tests") if not build.get(stage, {}).get("passed")]
        if app_mode and (not build.get("application") or build.get("plan_digest") != parity.get("plan_digest")):
            invalid.append("Application build does not match approved plan")
        if build.get("files") != files:
            invalid.append("Build artifacts changed")
        check("COV-010", "Compiled and tested build", invalid)
        check("COV-008", "Implemented and unchanged generated files", unfinished)

        if require_branch:
            issues = branch_gaps(rules, design_data)
            for rule in rules:
                rid = rule["id"]
                if rid not in required:
                    continue
                cases = parity.get("evidence", {}).get(rid, [])
                for arm in rule.get("branches", []):
                    if not any(arm["id"] in case["branch_ids"]
                               and set(arm["action_ids"]).issubset(case["rule_ids"]) for case in cases):
                        issues.append(arm["id"])
            check("COV-005", "Branch mappings and passing scenarios", sorted(set(issues)))

        check("COV-020", "Explicit deprecation approvals", [
            r["id"] for r in rules if r.get("coverage_status") == "deprecated"
            and not (isinstance(r.get("deprecation"), dict)
                     and all(isinstance(r["deprecation"].get(k), str) and r["deprecation"][k].strip()
                             for k in ("approved_by", "approved_at", "reason")))])
        assurance = {}
        if app_mode:
            assurance = application_checks(check, rules_data, app, parity, self.config)
            traces, broken = {}, []
            for rid in sorted(required):
                links = [c["name"] for c in app.get("capabilities", [])
                         if rid in c["rule_ids"] and c["status"] == "matched"]
                links.extend(r["path"] for r in app.get("resources", []) if r["schema_rule"] == rid)
                cases = parity.get("evidence", {}).get(rid, [])
                if not links or not cases or (
                    any(link in assurance["capability_scenarios"] for link in links)
                    and not any(case["scenario"] in assurance["capability_scenarios"].get(link, [])
                                for case in cases for link in links)
                ):
                    broken.append(rid)
                traces[rid] = {"capabilities": links, "scenarios": cases}
        else:
            traces, broken = self._trace_rules(rules, design_data or {}, folder, parity)
        check("COV-009", "Source, design, build and scenario links", broken)

        reconciliation = reconcile(self.config.get("reconciliation"))
        speed = performance(self.config.get("performance"), parity)
        for code, label, outcome in [
            ("COV-011", "Data reconciliation", reconciliation),
            ("COV-012", "Performance regression", speed),
        ]:
            if outcome["status"] != "skipped":
                failures = [] if outcome["status"] == "passed" else [outcome.get("error", label + " failed")]
                check(code, label, failures)

        # --- Gate decision ---
        failed_checks = [c for c in checks if not c["passed"]]
        gate_passed = len(failed_checks) == 0

        report = {
            "generated_at": self._now_iso(),
            "module": module,
            "traceability": traces,
            "assurance": assurance,
            "reconciliation": reconciliation,
            "performance": speed,
            "gate_passed": gate_passed,
            "total_rules": len(rules),
            "total_questions": len(questions),
            "open_questions": len(open_questions),
            "checks": checks,
            "decision": "RELEASE" if gate_passed else "BLOCK",
        }

        output_dir = self.outputs_root / "reports"
        output_dir.mkdir(parents=True, exist_ok=True)
        report_path = output_dir / f"coverage_{module or 'all'}.json"
        self._write_json(report_path, report)

        self._write_json(output_dir / "reconciliation.json", reconciliation)
        self._write_json(output_dir / "performance.json", speed)

        # Human readable
        lines = [f"# Coverage Gate Report - {module or 'all modules'}", ""]
        lines.append(f"Decision: **{report['decision']}**")
        lines.append(f"Gate passed: {gate_passed}")
        lines.append(f"Total rules: {len(rules)}")
        lines.append(f"Open questions: {len(open_questions)}")
        lines.append("")
        lines.append("## Checks")
        for c in checks:
            status = "PASS" if c["passed"] else "FAIL"
            lines.append(f"- [{status}] {c['id']} - {c['name']} ({c['failed']}/{c['total']} failed)")
            if c["details"]:
                for d in c["details"][:10]:
                    lines.append(f"    - {d}")
        (output_dir / f"coverage_{module or 'all'}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

        return AgentResult(
            ok=gate_passed,
            agent="coverage_agent",
            inputs=[rules_path.as_posix(), questions_path.as_posix()],
            outputs=[report_path.as_posix()],
            records=rules,
            questions=open_questions,
            errors=[] if gate_passed else [f"Gate failed: {len(failed_checks)} check(s) not passed"],
            metadata={"report": report},
        )

    @staticmethod
    def _trace_rules(rules, design, folder, parity):
        record = folder / "build_record.json"
        build = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
        mappings = {m["rule_id"]: m for m in design.get("rule_mappings", [])}
        traces, broken = {}, []
        for rule in rules:
            rid = rule["id"]
            if rule.get("coverage_status") == "deprecated":
                continue
            mapping = mappings.get(rid, {})
            trace = build.get("rules", {}).get(rid, {})
            cases = parity.get("evidence", {}).get(rid, [])
            traces[rid] = {**trace, "scenarios": cases}
            target = implementation(rid, design.get("language"))
            if (not trace.get("implemented") or not cases or build.get("errors")
                    or build.get("plan_digest") != parity.get("plan_digest")
                    or mapping.get("implementation") != target
                    or any(trace.get(k) != v for k, v in target.items())
                    or trace.get("source") != rule.get("provenance")
                    or mapping.get("source_provenance") != rule.get("provenance")
                    or mapping.get("logic") != logic(rule)
                    or trace.get("branch_ids") != [b["id"] for b in rule.get("branches", [])]
                    or trace.get("parent_branch_id") != rule.get("parent_branch_id")):
                broken.append(rid)
        return traces, broken


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run coverage agent")
    parser.add_argument("--config", default="project.config.json")
    parser.add_argument("--rules", default=None, help="Path to rules.json")
    parser.add_argument("--questions", default=None, help="Path to business_questions.json")
    parser.add_argument("--module", default=None, help="Module name")
    parser.add_argument("--fail-on-gap", action="store_true", help="Fail on gap")
    args = parser.parse_args()

    agent = CoverageAgent(config_path=args.config)
    kwargs = {}
    if args.rules:
        kwargs["rules"] = args.rules
    if args.questions:
        kwargs["questions"] = args.questions
    if args.module:
        kwargs["module"] = args.module
    kwargs["fail_on_gap"] = args.fail_on_gap
    result = agent.run(**kwargs)
    print(f"Coverage agent: {'OK' if result.ok else 'FAILED'}")
    print(f"Errors: {result.errors}")
    print(f"Outputs: {result.outputs}")
    raise SystemExit(0 if result.ok else 1)
