"""Parity agent.

Compares legacy behaviour against modern implementation for a module.
Produces a parity report used by the coverage gate before release.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from time import perf_counter_ns
from pathlib import Path
from typing import Any

from core.release_checks import sample_count
from .approval_agent import ApprovalAgent
from .base import AgentResult, BaseAgent


def equivalent(actual: Any, expected: Any) -> bool:
    """Compare JSON numbers by value while keeping booleans distinct."""
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and actual.keys() == expected.keys()
                and all(equivalent(actual[k], v) for k, v in expected.items()))
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(equivalent(a, b) for a, b in zip(actual, expected)))
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


def snapshot(directory: Path) -> dict[str, str]:
    """Identify generated rule files and local adapters used for comparison."""
    app = directory / "modernization-manifest.json"
    if app.is_file() and (directory / "build_record.json").is_file() and json.loads(
            (directory / "build_record.json").read_text(encoding="utf-8")).get("application"):
        return {app.name: hashlib.sha256(app.read_bytes()).hexdigest()}
    return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [*directory.glob("*"), *directory.glob("dist/*.js")]
            if p.is_file() and p.suffix in {".ts", ".js", ".mjs", ".cjs", ".py"}}


def fixture_digest(scenarios: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(scenarios, sort_keys=True).encode()).hexdigest()


class ParityAgent(BaseAgent):
    """Run old-vs-new parity comparison for a module using JSON fixture scenarios."""

    def run(self, **kwargs) -> AgentResult:
        old_path = Path(kwargs.get("old", "./examples"))
        new_path = Path(kwargs.get("new", self.outputs_root / "code"))
        config = self.config.get("parity", {})
        fixtures_dir = Path(kwargs.get("fixtures", config.get("fixtures", "./tests/fixtures")))
        report_path = Path(
            kwargs.get("report", self.outputs_root / "reports" / "parity.json")
        )

        scenarios = self.load_scenarios(fixtures_dir)
        runner = kwargs.get("runner") or config.get("runner")
        cwd = new_path
        if self.config.get("application"):
            from core.application import application_root
            cwd = application_root(self.config)
        generated = False
        manifest = new_path / "build_record.json"
        if not runner and manifest.is_file():
            from core.generation import ADAPTERS
            build = self._read_json(manifest)
            if (build.get("generated_runner") and not build.get("errors")
                    and build.get("files") == snapshot(new_path)):
                runner = ADAPTERS[build["language"]].runner
                generated = True
        errors = []
        if not scenarios:
            errors.append("No parity scenarios")
        if not new_path.is_dir():
            errors.append(f"Missing modern application directory: {new_path}")
        paired = config.get("end_to_end")
        observations = {}
        if paired is not None:
            names = [s.get("id") for s in scenarios]
            if not all(isinstance(n, str) and n.strip() for n in names) or len(set(names)) != len(names):
                errors.append("End-to-end scenarios require distinct IDs")
            if sample_count(self.config.get("performance")) != 1:
                errors.append("Use one sample per isolated scenario to avoid replaying writes")
            runner = ["node", str(Path(__file__).resolve().parents[1] / "core/end_to_end.cjs")]
            generated = False
            cwd = Path.cwd()
        elif not isinstance(runner, list) or not runner or not all(isinstance(x, str) for x in runner):
            errors.append("Configure parity.runner as an argument list")
        timings = []
        samples = sample_count(self.config.get("performance"))
        matching = 0
        mismatches = []
        verified = set()
        evidence = {}
        files = snapshot(new_path)
        if not errors:
            for scenario in scenarios:
                scenario_id = scenario.get("id", "unknown")
                if paired is None and ("input" not in scenario or "expected_output" not in scenario):
                    errors.append(f"{scenario_id}: missing input or legacy baseline")
                    continue
                try:
                    durations = []
                    payload = json.dumps({"config": paired, "scenario": scenario}
                                         if paired is not None else scenario["input"])
                    for attempt in range(samples):
                        start = perf_counter_ns()
                        process = subprocess.run(
                            runner, cwd=cwd, input=payload, capture_output=True,
                            encoding="utf-8", check=True, timeout=30,
                        )
                        durations.append((perf_counter_ns() - start) / 1_000_000)
                        output = json.loads(process.stdout)
                        if paired is not None:
                            observations[scenario_id] = output
                            durations[-1] = output.get("modern", {}).get("ms", durations[-1])
                            output = output["failures"]
                        trace = json.loads(process.stderr) if generated else []
                        if attempt and (not equivalent(output, actual) or trace != observed):
                            raise ValueError("Inconsistent output or trace across samples")
                        actual, observed = output, trace
                    timings.append({"scenario": scenario_id, "samples_ms": durations})
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    errors.append(f"{scenario_id}: {exc}")
                    continue
                expected = [] if paired is not None else scenario["expected_output"]
                if equivalent(actual, expected):
                    matching += 1
                    ids = scenario.get("rule_ids", [])
                    branches = scenario.get("branch_ids", [])
                    if generated:
                        ids = [i for i in observed if ":" not in i]
                        branches = [i for i in observed if ":" in i]
                    if not all(isinstance(items, list) and all(isinstance(i, str) for i in items)
                               for items in (ids, branches)):
                        errors.append(f"{scenario_id}: invalid rule or branch IDs")
                        continue
                    verified.update(ids)
                    for rid in ids:
                        evidence.setdefault(rid, []).append({"scenario": scenario_id,
                                                             "rule_ids": ids, "branch_ids": branches})
                else:
                    mismatches.append({"scenario_id": scenario_id, "expected": expected, "actual": actual})
        total = len(scenarios)
        status = "failed" if errors or mismatches else "passed"
        if not total:
            status = "no_fixtures"

        gate = ApprovalAgent(config_path=str(self.config_path))
        gate.outputs_root = self.outputs_root
        report = {
            "generated_at": self._now_iso(),
            "old_system": old_path.as_posix(),
            "new_system": new_path.as_posix(),
            "fixtures": fixtures_dir.as_posix(),
            "fixture_digest": fixture_digest(scenarios),
            "scenarios_compared": total,
            "matching": matching,
            "timings": timings,
            "observations": observations,
            "mismatches": mismatches,
            "status": status,
            "errors": errors,
            "files": files,
            "verified_rules": sorted(verified),
            "evidence": evidence,
            "plan_digest": gate.fingerprint(),
        }

        report_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json(report_path, report)

        return AgentResult(
            ok=status == "passed",
            agent="parity_agent",
            inputs=[old_path.as_posix(), new_path.as_posix(), fixtures_dir.as_posix()],
            outputs=[report_path.as_posix()],
            records=[report],
            errors=errors + ([f"{len(mismatches)} parity mismatch(es) detected"] if mismatches else []),
        )

    @staticmethod
    def load_scenarios(fixtures_dir: Path) -> list[dict[str, Any]]:
        if not fixtures_dir.exists():
            return []
        scenarios: list[dict[str, Any]] = []
        for path in sorted(fixtures_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                scenarios.extend(data)
            elif isinstance(data, dict) and "scenarios" in data:
                scenarios.extend(data["scenarios"])
            elif isinstance(data, dict):
                scenarios.append(data)
        return scenarios


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run parity agent")
    parser.add_argument("--old", default="./examples", help="Legacy source path")
    parser.add_argument("--new", default="./outputs/code", help="Modern code path")
    parser.add_argument("--fixtures", default="./tests/fixtures", help="Fixtures directory")
    parser.add_argument("--report", default="./outputs/reports/parity.json")
    args = parser.parse_args()

    agent = ParityAgent()
    result = agent.run(
        old=args.old,
        new=args.new,
        fixtures=args.fixtures,
        report=args.report,
    )
    print(f"Parity agent: {'OK' if result.ok else 'FAILED'}")
    print(f"Report: {result.outputs}")
    raise SystemExit(0 if result.ok else 1)
