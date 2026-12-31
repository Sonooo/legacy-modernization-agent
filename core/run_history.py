"""Versioned lifecycle artifacts, checkpoint validation and release summaries."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import uuid


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def dump(path, data):
    save(path, json.dumps(data, indent=2, sort_keys=True))


def sources(inventory):
    legacy = inventory.config["legacy"]
    sensitive = [Path(p).resolve() for p in legacy.get("sensitive_data_paths", [])]
    result = {}
    for name in legacy.get("source_paths", []) + legacy.get("db_script_paths", []):
        base = Path(name)
        if not base.is_dir():
            result[name] = None
        for path in base.rglob("*"):
            if (path.is_file() and not inventory._should_ignore(path)
                    and not inventory._is_sensitive(path.resolve(), sensitive)):
                result[path.as_posix()] = sha(path.read_bytes())
    return sha(json.dumps(result, sort_keys=True).encode())


def engine_digest():
    repo = Path(__file__).resolve().parents[1]
    lock = repo / "engine-lock.json"
    paths = [repo / "scripts/run_lifecycle.py", lock if lock.exists() else repo / "package-lock.json"]
    paths.extend(sorted((repo / "core").glob("*.cjs")))
    paths.extend(sorted((repo / "core/app_templates").glob("*")))
    for folder in ("agents", "core"):
        paths.extend(sorted((repo / folder).glob("*.py")))
    return sha(b"".join(p.name.encode() + p.read_bytes() for p in paths))


def artifacts(root, stage, tool):
    if stage == "build":
        base = root / "code" / tool
        path = base / "build_record.json"
        if not path.is_file():
            return []
        record = json.loads(path.read_text(encoding="utf-8"))
        return [path, *(base / name for name in record["files"])]
    names = {
        "inventory": ["inventory/inventory.json", "inventory/SUMMARY.md"],
        "rules": ["rules/rules.json", "rules/workflows.json", "rules/business_questions.json", "rules/business_questions.md"],
        "docs": ["docs/LEGACY_ARCHITECTURE.md", "docs/LEGACY_FUNCTIONALITIES.md"],
        "design": ["designs/design_all.json", "designs/design_all.md"],
        "plan": ["plan/MODERNIZATION_PLAN.json", "plan/MODERNIZATION_PLAN.md"],
        "approval": ["plan/client_approval.json"],
        "parity": ["reports/parity.json"],
        "coverage": ["reports/coverage_all.json", "reports/coverage_all.md",
                     "reports/performance.json", "reports/reconciliation.json"],
    }
    return [root / name for name in names[stage]]


def verify(directory):
    """Compare a version's archived files to its committed manifest."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("run_id") != directory.name or not manifest.get("artifacts")
            or manifest.get("status") not in {"BLOCK", "PAUSED", "RELEASE"}):
        return ["manifest.json"]
    expected = {"reports/release.json", "reports/release.md"}
    for stage in manifest["stages"].values():
        expected.update(stage["files"])
    expected.update(manifest["artifacts"])
    damaged = []
    for name in sorted(expected):
        path = directory / name
        if (not path.resolve().is_relative_to(directory.resolve()) or not path.is_file()
                or sha(path.read_bytes()) != manifest["artifacts"].get(name)):
            damaged.append(name)
    return damaged


class Run:
    def __init__(self, inventory, tool, resume):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", tool):
            raise ValueError("Invalid tool name")
        self.tool = tool
        self.root = inventory.outputs_root
        self.runs = self.root / "runs"
        self.previous = {}
        if resume:
            if resume == "latest":
                resume = (self.runs / "latest").read_text().strip()
            if not re.fullmatch("[a-f0-9]{32}", resume):
                raise ValueError("Invalid run ID")
            prior = self.runs / resume / "manifest.json"
            self.previous = json.loads(prior.read_text(encoding="utf-8"))
        self.id = uuid.uuid4().hex
        self.directory = self.runs / self.id
        self.directory.mkdir(parents=True)
        self.manifest = {
            "schema_version": 1, "run_id": self.id, "resumed_from": resume,
            "started_at": now(), "status": "running", "tool": tool,
            "config_sha256": sha(inventory.config_path.read_bytes()),
            "source_sha256": sources(inventory), "engine_sha256": engine_digest(),
            "stages": {}, "artifacts": {},
        }
        self.reusable = bool(resume) and all(self.previous.get(k) == self.manifest[k]
            for k in ("schema_version", "tool", "config_sha256", "source_sha256", "engine_sha256"))
        self.summary = {}
        self.checkpoint()
        save(self.runs / "latest", self.id)
        print(f"Run {self.id}")

    def checkpoint(self):
        dump(self.directory / "manifest.json", self.manifest)

    def archive(self, path):
        name = path.relative_to(self.root).as_posix()
        if ".." in Path(name).parts or path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("Invalid artifact path")
        data = path.read_bytes()
        target = self.directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self.manifest["artifacts"][name] = sha(data)
        return name

    def can_reuse(self, stage, extra):
        previous = self.previous.get("stages", {}).get(stage, {})
        if not self.reusable or previous.get("status") not in {"passed", "reused"}:
            return False
        if previous.get("inputs") != extra or not previous.get("files"):
            return False
        if stage != "build":
            expected = {p.relative_to(self.root).as_posix() for p in artifacts(self.root, stage, self.tool)}
            if set(previous["files"]) != expected:
                return False
        for name in previous["files"]:
            if Path(name).is_absolute() or ".." in Path(name).parts:
                return False
            live = self.root / name
            archived = self.runs / self.manifest["resumed_from"] / name
            digest = self.previous["artifacts"].get(name)
            if any(not p.is_file() or sha(p.read_bytes()) != digest for p in (live, archived)):
                return False
        return True

    def stage(self, name, action, extra=None):
        print(f"  {name}")
        entry = {"started_at": now(), "status": "running", "inputs": extra, "files": []}
        self.manifest["stages"][name] = entry
        self.checkpoint()
        try:
            if name not in {"approval", "parity", "coverage"} and self.can_reuse(name, extra):
                entry["status"] = "reused"
                result = None
            else:
                if name != "approval":
                    self.reusable = False
                result = action()
                entry["status"] = "passed" if result.ok else "paused" if name == "approval" else "failed"
                if not result.ok:
                    print(result.errors)
                    entry["errors"] = result.errors
            for path in artifacts(self.root, name, self.tool):
                if path.is_file():
                    entry["files"].append(self.archive(path))
            return result
        except BaseException as exc:
            entry.update(status="failed", errors=[type(exc).__name__])
            raise
        finally:
            entry["finished_at"] = now()
            self.checkpoint()

    def changed_artifacts(self):
        return [name for name, digest in self.manifest["artifacts"].items()
                if any(not path.is_file() or sha(path.read_bytes()) != digest
                       for path in (self.root / name, self.directory / name))]

    def finish(self, code):
        decision = {0: "RELEASE", 1: "BLOCK", 2: "PAUSED"}[code]
        self.manifest.update(status=decision, finished_at=now())
        report = {**self.manifest, **self.summary, "decision": decision,
                  "artifacts": dict(self.manifest["artifacts"])}
        lines = [f"# Release decision — {decision}", "", f"Run \x60{self.id}\x60", "",
                 f"Completed {report['finished_at']}", "",
                 "| Stage | Result |", "|---|---|"]
        for name, stage in report["stages"].items():
            lines.append(f"| {name} | {stage['status']} |")
            for error in stage.get("errors", []):
                lines.append(f"| Reason | {str(error)[:240].replace(chr(10), chr(32))} |")
        approval = report.get("approval", {})
        lines.extend(["", f"Approver — {approval.get('approved_by') or 'none'}",
                      f"Plan digest — {approval.get('plan_digest') or 'unavailable'}", ""])
        if report.get("error"):
            lines.extend([f"Execution error — {report['error']}", ""])
        if report["resumed_from"]:
            lines.append(f"- Resumed from {report['resumed_from']}")
        if "build" in report:
            build = report["build"]
            lines.append(f"- {build['language']} compilation — {build['compilation']['passed']}")
            tests = build["tests"]
            status = "passed" if tests["passed"] else "failed or skipped"
            lines.append(f"- Generated tests — {tests.get('count', 0)} {status}")
        if "parity" in report:
            parity = report["parity"]
            lines.append(f"- Parity — {parity['matching']} of {parity['scenarios_compared']} matched")
            for scenario, result in parity.get("observations", {}).items():
                lines.append(f"- {scenario} — {', '.join(result['failures']) or 'PASS'}")
            release = report.get("assurance", {}).get("release", {})
            for key in ("application_sha256", "deployment", "rollback", "reviewed_by"):
                if key in release:
                    lines.append(f"- {key} — {release[key]}")
        for key in ("reconciliation", "performance"):
            outcome = report.get(key, {})
            lines.append(f"- {key.title()} — {outcome.get('status', 'not run')}")
            if "error" in outcome:
                lines.append(f"  - {outcome['error']}")
            if "changed" in outcome:
                lines.append(f"  - {outcome['missing']} missing, {outcome['extra']} extra, "
                             f"{outcome['changed']} changed rows")
            for scenario, timing in outcome.get("scenarios", {}).items():
                lines.append(f"  - {scenario} — median {timing['median_ms']:.3f} ms, "
                             f"baseline {timing['baseline_ms']} ms, change {timing['regression_percent']}% "
                             f"(limit {outcome['max_regression_percent']}%)")
        lines.extend(["", "## Coverage checks", ""])
        for check in report.get("checks", []):
            lines.append(f"- {check['id']} {check['name']} — {'PASS' if check['passed'] else 'FAIL'}")
        lines.extend(["", "See release.json for evidence and SHA-256 digests."])
        for name, text in [("release.json", json.dumps(report, indent=2)),
                           ("release.md", "\n".join(lines) + "\n")]:
            path = self.root / "reports" / name
            save(path, text)
            self.archive(path)
        self.checkpoint()
        print(f"{decision} — {self.directory / 'reports/release.md'}")
        return code
