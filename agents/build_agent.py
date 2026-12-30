"""Generate, compile and test approved domain services."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path

from core.application_build import build_application
from core.build_validation import compile_project, run_step, test_source
from core.generation import ADAPTERS, backend_language, generate_with_tool, symbol as rule_symbol
from core.structured_rules import implementation
from .parity_agent import ParityAgent, snapshot
from .approval_agent import ApprovalAgent
from .base import AgentResult, BaseAgent


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_placeholder(content: str) -> bool:
    return not content.strip() or bool(re.search(
        r"\bTODO\b|not (?:yet )?implemented|\bFIXME\b|\bplaceholder\b", content, re.I
    ))


def exports_symbol(content: str, symbol: str, python: bool = False) -> bool:
    """Recognize named declarations and CommonJS assignments in rule modules."""
    if python:
        try:
            return any(isinstance(n, ast.FunctionDef) and n.name == symbol
                       for n in ast.parse(content).body)
        except SyntaxError:
            return False
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", content, flags=re.S)
    name = re.escape(symbol)
    return bool(re.search(
        rf"^\s*(?:export\s+(?:async\s+)?(?:const|let|var|function|class)\s+{name}\b"
        rf"|(?:module\.)?exports\.{name}\s*=(?!=)"
        rf"|export\s*\{{\s*{name}\s*[,}}])", code, re.M
    ))


class BuildAgent(BaseAgent):
    """Generate modern code from design mappings."""

    def _application_build(self, design, output, plan_digest):
        errors = []
        try:
            app = build_application(self.config, design, output)
            errors = app["errors"]
        except (OSError, KeyError, ValueError) as exc:
            errors = [str(exc)]
            app = {"errors": errors, "projects": {}}
            self._write_json(output / "modernization-manifest.json", app)
        checks = [s["test"] for s in app["projects"].values() if "test" in s]
        manifest = output / "modernization-manifest.json"
        record = {
            "language": "NestJS/Next.js", "application": True, "plan_digest": plan_digest,
            "generated_runner": False, "generated_at": self._now_iso(),
            "compilation": {"passed": not errors},
            "tests": {"passed": len(checks) == 2 and all(t["passed"] for t in checks), "count": len(checks)},
            "files": {manifest.name: digest(manifest)}, "errors": errors,
        }
        self._write_json(output / "build_record.json", record)
        return AgentResult(ok=not errors, errors=errors, agent="build_agent", inputs=[],
                           outputs=[manifest.as_posix()], records=[record])

    def run(self, **kwargs) -> AgentResult:
        design_path = Path(kwargs.get("design", self.outputs_root / "designs" / "design_all.json"))
        ai_tool = kwargs.get("ai_tool", "claude_code")

        gate = ApprovalAgent(config_path=str(self.config_path))
        gate.outputs_root = self.outputs_root
        approval = gate.run(design=design_path)
        if not approval.ok:
            raise PermissionError(approval.errors[0])

        if not design_path.exists():
            raise FileNotFoundError(f"Design not found: {design_path}")

        design = json.loads(design_path.read_text(encoding="utf-8"))
        mappings = design.get("rule_mappings", [])

        if not re.fullmatch(r"[A-Za-z0-9_-]+", ai_tool):
            raise ValueError("Invalid tool name")
        command = self.config.get("generation", {}).get("commands", {}).get(ai_tool)
        output_dir = self.outputs_root / "code" / ai_tool
        output_dir.mkdir(parents=True, exist_ok=True)

        if self.config.get("application"):
            return self._application_build(design, output_dir, approval.records[0]["plan_digest"])

        language = design.get("language") or backend_language(design["target_stack"])
        adapter_class = ADAPTERS.get(language)
        traces, errors = {}, []
        files, exports = [], []
        manifest = output_dir / "build_record.json"
        previous = self._read_json(manifest) if manifest.is_file() else {}
        owned = dict(previous.get("owned", {}))
        compilation = {"passed": False, "output": "Skipped"}
        tests = {"passed": False, "output": "Skipped"}
        generated = not self.config.get("parity", {}).get("runner")
        commonjs = False

        def write(name, content):
            path = output_dir / name
            current = path.read_text(encoding="utf-8") if path.is_file() else None
            if current != content:
                if current is not None and owned.get(name) != digest(path):
                    raise ValueError(f"Preserved edited file {name}. Reconcile it before rebuilding.")
                path.write_text(content, encoding="utf-8")
            owned[name] = digest(path)
            files.append(path.as_posix())

        def generate(mapping, path):
            if command is None:
                return adapter.rule(mapping), "builtin"
            prior = previous.get("rules", {}).get(mapping["rule_id"], {})
            if (path.is_file() and not previous.get("errors") and prior.get("origin") == ai_tool
                    and previous.get("plan_digest") == approval.records[0]["plan_digest"]):
                return path.read_text(encoding="utf-8"), ai_tool
            return generate_with_tool(command, language, mapping), ai_tool

        try:
            if not mappings:
                raise ValueError("No rule mappings to implement")
            if not adapter_class:
                raise ValueError(f"Unsupported backend: {design['target_stack'].get('backend')}")
            for mapping in mappings:
                rule_symbol(mapping["rule_id"])
            adapter = adapter_class(mappings)
            for mapping in mappings:
                rid = mapping["rule_id"]
                target = implementation(rid, language)
                name, symbol = target["file"], target["symbol"]
                if mapping.get("implementation") != target:
                    raise ValueError(f"Regenerate design for {rid}")
                path = output_dir / name
                if path.exists() and owned.get(name) != digest(path):
                    origin = "manual"
                    content = path.read_text(encoding="utf-8")
                    files.append(path.as_posix())
                else:
                    try:
                        content, origin = generate(mapping, path)
                    except ValueError as exc:
                        errors.append(f"Unimplemented rule {rid}: {exc}")
                        continue
                    write(name, content)
                implemented = not is_placeholder(content) and exports_symbol(content, symbol, adapter.python)
                if not implemented:
                    errors.append(f"Unimplemented rule or missing export: {rid}")
                traces[rid] = {
                    **target, "origin": origin, "source": mapping["source_provenance"],
                    "branch_ids": [b["id"] for b in mapping["logic"].get("branches", [])],
                    "parent_branch_id": mapping["logic"].get("parent_branch_id"),
                    "implemented": implemented,
                }
                if adapter.python:
                    exports.append(f"from {symbol} import {symbol}")
                elif re.search(r"^\s*(?:module\.)?exports\.", content, re.M):
                    commonjs = True
                    exports.append(f"export const {symbol} = require('./{rid}').{symbol};")
                else:
                    exports.append(f"export {{ {symbol} }} from './{rid}';")

            if not errors:
                write("index.py" if adapter.python else "index.ts", "\n".join(exports) + "\n")
                if commonjs:
                    write("legacy.d.ts", "declare const exports: Record<string, (x: any) => any>;\n"
                          "declare function require(name: string): any;\n")
                if generated:
                    for name, content in adapter.service().items():
                        write(name, content)
                suffix = ".py" if adapter.python else ".ts"
                names = [Path(path).name for path in files if path.endswith(suffix)]
                compilation = compile_project(output_dir, names, adapter.python)
                if not compilation["passed"]:
                    errors.append("Compilation failed: " + compilation["output"])
                else:
                    fixtures = self.config.get("parity", {}).get("fixtures", "./tests/fixtures")
                    cases = ParityAgent.load_scenarios(Path(fixtures)) if generated else []
                    if any("input" not in c or "expected_output" not in c for c in cases):
                        raise ValueError("Missing input or expected_output in baseline")
                    write("generated_tests.py", test_source(adapter, traces, cases, generated))
                    tests = run_step(output_dir, [sys.executable, "generated_tests.py"])
                    tests["count"] = 1 + len(cases)
                    if not tests["passed"]:
                        errors.append("Generated tests failed: " + tests["output"])
        except (OSError, ValueError) as exc:
            errors.append(str(exc))

        record = {
            "language": language, "generated_runner": generated,
            "compilation": compilation, "tests": tests, "owned": owned,
            "files": snapshot(output_dir), "rules": traces, "errors": errors,
            "plan_digest": approval.records[0]["plan_digest"],
            "generated_at": self._now_iso(), "ai_tool": ai_tool,
            "design": design_path.as_posix(), "total_files": len(files), "files_generated": files,
        }
        self._write_json(manifest, record)
        return AgentResult(ok=not errors, errors=errors, agent="build_agent",
                           inputs=[design_path.as_posix()], outputs=files, records=[record])



if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run build agent")
    parser.add_argument("--config", default="project.config.json")
    parser.add_argument("--design", default=None, help="Path to design JSON")
    parser.add_argument("--ai-tool", default="claude_code", help="AI tool target")
    args = parser.parse_args()

    agent = BuildAgent(config_path=args.config)
    kwargs = {}
    if args.design:
        kwargs["design"] = args.design
    kwargs["ai_tool"] = args.ai_tool
    result = agent.run(**kwargs)
    print(f"Build agent: {'OK' if result.ok else 'FAILED'}")
    print(f"Errors: {result.errors}")
    print(f"Files: {len(result.outputs)}")
    print(f"Outputs: {result.outputs}")
    raise SystemExit(0 if result.ok else 1)
