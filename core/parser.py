"""Pluggable legacy language parsers.

Implement a real parser per legacy language (COBOL, PL/I, C#, Java, VB6, ...)
and register it here. The inventory and rule agents call the parser for the
configured language instead of the coarse regex heuristics.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from .structured_rules import structure_cobol


def deterministic_rule_id(
    source_path: str, line: int, rule_type: str, raw: str
) -> str:
    """Generate a stable rule ID derived from provenance and snippet."""
    payload = f"{source_path}:{line}:{rule_type}:{raw.strip()}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
    return f"RULE-{digest}"


class LegacyParser(ABC):
    @abstractmethod
    def parse_file(self, path: Path) -> dict[str, Any]:
        """Return structured representation: objects, paragraphs, calls, data access."""
        raise NotImplementedError

    @abstractmethod
    def extract_rules(self, tree: dict[str, Any]) -> list[dict[str, Any]]:
        """Extract business rules with provenance from a parsed file."""
        raise NotImplementedError


class StubParser(LegacyParser):
    """Temporary parser that returns the raw text. Replace with a real parser."""

    def parse_file(self, path: Path) -> dict[str, Any]:
        return {
            "path": str(path),
            "raw_text": path.read_text(encoding="utf-8", errors="replace"),
            "objects": [],
        }

    def extract_rules(self, tree: dict[str, Any]) -> list[dict[str, Any]]:
        return []


class CobolParser(LegacyParser):
    """Structured heuristic parser for COBOL programs.

    Extracts PROGRAM-ID, divisions/sections, paragraphs, WORKING-STORAGE
    constants (including hyphenated names), and business-logic statements
    while skipping comment lines.
    """

    _PROGRAM_ID_RE = re.compile(r"\bPROGRAM-ID\.\s+([A-Z0-9-]+)", re.IGNORECASE)
    _PARAGRAPH_RE = re.compile(r"^([A-Z0-9][A-Z0-9-]*)\.\s*$", re.IGNORECASE)
    _CONSTANT_RE = re.compile(
        r"^\s*(?:01|05|10|77|88)\s+([A-Z0-9-]+)\s+.*?\bVALUE\s+(?:IS\s+)?(.+?)\.\s*$",
        re.IGNORECASE,
    )
    _SKIP_PARAGRAPHS = {
        "IDENTIFICATION",
        "ENVIRONMENT",
        "DATA",
        "PROCEDURE",
        "WORKING-STORAGE",
        "LINKAGE",
        "FILE",
        "CONFIGURATION",
        "INPUT-OUTPUT",
        "END-IF",
        "STOP RUN",
    }

    @staticmethod
    def _is_comment(line: str) -> bool:
        stripped = line.lstrip()
        if not stripped:
            return True
        # Fixed-format COBOL comment indicator in column 7
        if len(line) >= 7 and line[6] in ("*", "/") and not line[:6].strip(" 0123456789"):
            return True
        return stripped.startswith("*>")

    def parse_file(self, path: Path) -> dict[str, Any]:
        text = path.read_text(encoding="utf-8", errors="replace")
        return self.parse_text(text, str(path))

    def parse_text(self, text: str, source_path: str) -> dict[str, Any]:
        lines = text.splitlines()
        objects: list[dict[str, Any]] = []
        program_name: str | None = None
        in_procedure = False

        for idx, line in enumerate(lines, start=1):
            if self._is_comment(line):
                continue
            stripped = line.strip()
            upper = stripped.upper()

            pm = self._PROGRAM_ID_RE.search(stripped)
            if pm:
                program_name = pm.group(1)
                objects.append(
                    {
                        "name": program_name,
                        "type": "program",
                        "line_start": idx,
                        "source_path": source_path,
                    }
                )
                continue

            if "PROCEDURE DIVISION" in upper:
                in_procedure = True
                continue

            if in_procedure:
                # Paragraphs start in Area A (columns 8-11) or line start in free format
                para_match = self._PARAGRAPH_RE.match(stripped)
                if para_match:
                    name = para_match.group(1)
                    if name.upper() not in self._SKIP_PARAGRAPHS and not name.upper().startswith("END-"):
                        objects.append(
                            {
                                "name": name,
                                "type": "paragraph",
                                "line_start": idx,
                                "source_path": source_path,
                            }
                        )

        return {
            "path": source_path,
            "program_id": program_name,
            "raw_text": text,
            "objects": objects,
        }

    def extract_rules(self, tree: dict[str, Any]) -> list[dict[str, Any]]:
        source_path = tree["path"]
        text = tree.get("raw_text", "")
        lines = text.splitlines()
        rules: list[dict[str, Any]] = []
        current_paragraph: str | None = tree.get("program_id")

        for idx, line in enumerate(lines, start=1):
            if self._is_comment(line):
                continue
            stripped = line.strip()
            upper = stripped.upper()

            para_match = self._PARAGRAPH_RE.match(stripped)
            if para_match and para_match.group(1).upper() not in self._SKIP_PARAGRAPHS:
                current_paragraph = para_match.group(1)
                continue

            # Working-storage constants / initial values
            const_match = self._CONSTANT_RE.match(stripped)
            if const_match:
                name, value = const_match.group(1), const_match.group(2).strip()
                raw = f"{name} = {value}"
                rules.append(
                    self._build_rule(
                        "constant",
                        f"Legacy constant/business value {name} at {source_path}:{idx}",
                        source_path,
                        idx,
                        raw,
                        current_paragraph,
                    )
                )
                continue

            if re.match(r"^(MOVE|COMPUTE|ADD|SUBTRACT|MULTIPLY|DIVIDE)\b", upper):
                rules.append(
                    self._build_rule(
                        "calculation",
                        f"Legacy arithmetic/move at {source_path}:{idx}",
                        source_path,
                        idx,
                        stripped,
                        current_paragraph,
                    )
                )
            elif re.match(r"^(IF|EVALUATE|WHEN)\b", upper):
                rules.append(
                    self._build_rule(
                        "decision",
                        f"Legacy conditional logic at {source_path}:{idx}",
                        source_path,
                        idx,
                        stripped,
                        current_paragraph,
                    )
                )
            elif re.match(r"^(PERFORM|CALL)\b", upper):
                rules.append(
                    self._build_rule(
                        "process",
                        f"Legacy program/paragraph invocation at {source_path}:{idx}",
                        source_path,
                        idx,
                        stripped,
                        current_paragraph,
                    )
                )
            elif re.search(r"\b(EXEC\s+SQL|OPEN|FETCH|CLOSE|INSERT|UPDATE|DELETE|SELECT)\b", upper):
                rules.append(
                    self._build_rule(
                        "data_access",
                        f"Legacy data access at {source_path}:{idx}",
                        source_path,
                        idx,
                        stripped,
                        current_paragraph,
                    )
                )

        return structure_cobol(
            lines, rules, self._is_comment,
            lambda kind, line, raw, name: self._build_rule(
                kind, raw, source_path, line, raw, name
            ),
        )

    @staticmethod
    def _build_rule(
        rule_type: str,
        description: str,
        source_path: str,
        line: int,
        raw: str,
        object_name: str | None = None,
    ) -> dict[str, Any]:
        return {
            "id": deterministic_rule_id(source_path, line, rule_type, raw),
            "type": rule_type,
            "description": description,
            "raw_snippet": raw,
            "provenance": {
                "source_type": "code",
                "source_path": source_path,
                "line_start": line,
                "line_end": line,
                "object_name": object_name,
                "object_type": "paragraph" if object_name else None,
            },
        }


class JavaScriptParser(LegacyParser):
    """Batch syntax analysis via the local TypeScript compiler, without executing inputs."""

    suffixes = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}

    def parse_many(self, inputs: dict[str, str]) -> dict[str, dict[str, Any]]:
        batch = [{"path": path, "text": text} for path, text in inputs.items()
                 if Path(path).suffix.lower() in self.suffixes]
        if not batch:
            return {}
        script = Path(__file__).with_name("javascript_ast.cjs")
        try:
            process = subprocess.run(
                ["node", str(script)], input=json.dumps(batch), capture_output=True,
                encoding="utf-8", timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("JavaScript analysis requires Node.js and npm ci") from exc
        if process.returncode:
            raise RuntimeError("AST analysis failed. Check Node.js and npm ci. " + process.stderr[:500])
        return {tree["path"]: tree for tree in json.loads(process.stdout)}

    def parse_file(self, path: Path) -> dict[str, Any]:
        return self.parse_text(path.read_text(encoding="utf-8"), path.as_posix())

    def parse_text(self, text: str, source_path: str) -> dict[str, Any]:
        return self.parse_many({source_path: text}).get(source_path, {
            "path": source_path, "objects": [], "rules": [], "diagnostics": [],
        })

    def extract_rules(self, tree: dict[str, Any]) -> list[dict[str, Any]]:
        return tree["rules"]


PARSERS: dict[str, type[LegacyParser]] = {
    "cobol": CobolParser,
    "javascript": JavaScriptParser,
    "js": JavaScriptParser,
    "mern": JavaScriptParser,
    "node": JavaScriptParser,
    "react": JavaScriptParser,
    "typescript": JavaScriptParser,
    "pl1": StubParser,
    "csharp": StubParser,
    "java": StubParser,
    "vb6": StubParser,
}


def get_parser(language: str | None) -> LegacyParser:
    """Return a parser instance for the configured legacy language."""
    key = (language or "").strip().lower()
    parser_cls = PARSERS.get(key, StubParser)
    return parser_cls()
