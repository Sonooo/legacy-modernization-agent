"""Target adapters for deterministic, dependency-free domain services."""

from collections import defaultdict
import json
import re
import subprocess
import sys

from .expressions import expression, field


def backend_language(stack):
    backend = stack.get("backend", "NestJS").lower()
    if backend.startswith(("fastapi", "python", "django", "flask")):
        return "python"
    if backend.startswith(("nestjs", "node", "express", "typescript", "next.js")):
        return "typescript"
    return "unsupported"


def symbol(rid):
    if not re.fullmatch(r"RULE-[a-zA-Z0-9-]+", rid):
        raise ValueError(f"Invalid rule ID {rid!r}")
    return rid.replace("-", "_")


class ServiceAdapter:
    python = False
    runner = ["node", "run.cjs"]

    def __init__(self, mappings):
        self.mappings = {m["rule_id"]: m for m in mappings}
        groups = defaultdict(list)
        for m in mappings:
            source = m["source_provenance"]
            obj = source.get("object_name") if source.get("source_type") == "db_script" else None
            groups[source["source_path"], obj].append(m)
        self.programs = []
        self.procedures = {}
        for group in groups.values():
            roots = [m["rule_id"] for m in group if not m["logic"].get("parent_branch_id")]
            if roots and self.mappings[roots[0]]["rule_type"] == "stored_procedure":
                self.procedures[roots[0]] = roots[1:]
                roots = roots[:1]
            outputs = sorted({field(m["logic"]["target"]) for m in group
                              if m["rule_type"] == "calculation" and m["logic"].get("target")})
            self.programs.append((roots, outputs))

    def rule(self, mapping):
        rid = mapping["rule_id"]
        name = symbol(rid)
        logic = mapping["logic"]
        if "javascript" in logic:
            raise ValueError("JavaScript requires an application adapter or reviewed implementation")
        source = mapping["source_provenance"]
        cobol = source.get("source_type") != "db_script"
        py = self.python
        imports = []
        lines = []

        def emit(text, level=1):
            lines.append("    " * level + text)

        def call(child, level):
            if child not in self.mappings:
                raise ValueError(f"Missing child mapping {child}")
            fn = symbol(child)
            imports.append(f"from {fn} import {fn}" if py else f"import {{ {fn} }} from './{child}';")
            emit(f"{fn}(s, trace)" + ("" if py else ";"), level)

        def record(key, level):
            emit(f"trace.append('{key}')" if py else f"trace.push('{key}');", level)

        record(rid, 1)
        if rid in self.procedures and self.procedures[rid]:
            for child in self.procedures[rid]:
                call(child, 1)
        elif "target" in logic:
            value = expression(logic["expression"], py, cobol)
            emit(f's["{field(logic["target"])}"] = {value}' + ("" if py else ";"))
        elif logic.get("branches"):
            arms = logic["branches"]
            if len(arms) < 2 or arms[-1]["kind"] != "else":
                raise ValueError("Incomplete decision")
            for index, arm in enumerate(arms):
                if arm["kind"] == "else":
                    emit("else:" if py else "else {")
                else:
                    condition = arm["condition"]
                    if arm["kind"] == "when" and logic["condition"].upper() not in {"", "TRUE"}:
                        condition = f"({logic['condition']}) = ({condition})"
                    test = expression(condition, py, cobol)
                    keyword = "if" if not index else ("elif" if py else "else if")
                    emit(f"{keyword} {test}:" if py else f"{keyword} ({test}) {{")
                record(arm["id"], 2)
                for child in arm["action_ids"]:
                    call(child, 2)
                if arm.get("outcome") == "CASE_NOT_FOUND":
                    emit("raise ValueError('CASE_NOT_FOUND')" if py else "throw new Error('CASE_NOT_FOUND');", 2)
                if not py:
                    emit("}")
        elif mapping["raw_snippet"].upper() not in {"NULL", "CONTINUE"}:
            raise ValueError(f"Unsupported {mapping['rule_type']} at line {source['line_start']}")
        header = (f"def {name}(s: dict, trace: list[str]) -> None:" if py else
                  f"export function {name}(s: Record<string, any>, trace: string[]): void {{")
        return "\n".join([*dict.fromkeys(imports), header, *lines, "" if py else "}", ""])

    def service(self):
        lines = [f"import {{ {symbol(r)} }} from './{r}';" for roots, _ in self.programs for r in roots]
        lines.extend([
            "export class ModernizationService {",
            "  execute(input: Record<string, any>, trace: string[] = []) {",
            "    const result: Record<string, any> = {};",
        ])
        for roots, outputs in self.programs:
            lines.append("    { const s = { ...input };")
            lines.extend(f"      {symbol(r)}(s, trace);" for r in roots)
            lines.append(f"      for (const key of {json.dumps(outputs)}) {{")
            lines.extend([
                "        if (!(key in s)) continue;",
                "        if (key in result && result[key] !== s[key]) throw Error('Conflicting output: ' + key);",
                "        result[key] = s[key];", "      }", "    }",
            ])
        lines.extend(["    return result;", "  }", "}", ""])
        return {"service.ts": "\n".join(lines), "run.cjs": """const fs = require('node:fs');
const { ModernizationService } = require('./dist/service.js');
const trace = [];
const result = new ModernizationService().execute(JSON.parse(fs.readFileSync(0, 'utf8')), trace);
console.error(JSON.stringify(trace));
console.log(JSON.stringify(result));
"""}


class PythonAdapter(ServiceAdapter):
    python = True
    runner = [sys.executable, "run.py"]

    def service(self):
        lines = [f"from {symbol(r)} import {symbol(r)}" for roots, _ in self.programs for r in roots]
        lines.extend(["", "class ModernizationService:", "    def execute(self, inputs, trace=None):",
                      "        trace = [] if trace is None else trace", "        result = {}"])
        for roots, outputs in self.programs:
            lines.append("        s = dict(inputs)")
            lines.extend(f"        {symbol(r)}(s, trace)" for r in roots)
            lines.extend([f"        for key in {outputs!r}:",
                          "            if key not in s:", "                continue",
                          "            if key in result and result[key] != s[key]:",
                          "                raise ValueError('Conflicting output: ' + key)",
                          "            result[key] = s[key]"])
        return {"service.py": "\n".join(lines + ["        return result", ""]),
                "run.py": """import json
import sys
from service import ModernizationService

trace = []
result = ModernizationService().execute(json.load(sys.stdin), trace)
print(json.dumps(trace), file=sys.stderr)
print(json.dumps(result))
"""}


ADAPTERS = {"typescript": ServiceAdapter, "python": PythonAdapter}


def generate_with_tool(command, language, mapping):
    """Invoke an explicitly configured local generator for one approved mapping."""
    if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
        raise ValueError("Generator command must be a nonempty argument list")
    request = {"version": 1, "language": language, "mapping": mapping}
    try:
        process = subprocess.run(command, input=json.dumps(request), capture_output=True,
                                 encoding="utf-8", check=True, timeout=60)
        result = json.loads(process.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Generator failed: {exc}") from exc
    if (not isinstance(result, dict) or result.get("rule_id") != mapping["rule_id"]
            or not isinstance(result.get("source"), str)):
        raise ValueError("Generator returned invalid source or a different rule ID")
    return result["source"]
