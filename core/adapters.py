"""Adapter ecosystem contracts, SQL Server/MySQL connectors, Java/.NET analyzers, and conformance runner (P19)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from typing import Any


class DatabaseAdapterContract(ABC):
    """Unified contract for discovery, planning, conversion, resumable execution and verification."""

    name: str
    unsupported_types: set[str] = set()
    confidence: float = 0.0

    @abstractmethod
    def discover(self, raw_catalog: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def plan(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def convert(self, field: dict[str, Any], value: Any) -> Any:
        raise NotImplementedError

    @abstractmethod
    def execute_resumable(self, rows: list[dict[str, Any]], checkpoint: int = 0,
                          batch_size: int = 2) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def verify(self, expected: list[dict[str, Any]], actual: list[dict[str, Any]],
               key_fields: list[str]) -> dict[str, Any]:
        raise NotImplementedError


class RelationalDatabaseAdapter(DatabaseAdapterContract):
    """Shared strict relational adapter implementation covering precision, Unicode, TZ, composite keys and cycles."""

    type_map: dict[str, str] = {}

    def discover(self, raw_catalog: dict[str, Any]) -> dict[str, Any]:
        diagnostics: list[dict[str, str]] = []
        objects = []
        for obj in raw_catalog.get("objects", []):
            columns = []
            for col in obj.get("columns", []):
                ctype = str(col.get("type", "")).upper()
                if ctype in self.unsupported_types:
                    diagnostics.append({
                        "severity": "UNSUPPORTED",
                        "object": f"{obj['name']}.{col['name']}",
                        "reason": f"Unsupported {self.name} type: {ctype}",
                    })
                columns.append({**col, "normalized_type": self.type_map.get(ctype, "manual")})
            objects.append({
                "name": obj["name"],
                "columns": columns,
                "keys": obj.get("keys", []),
            })
        return {"engine": self.name, "objects": objects, "diagnostics": diagnostics}

    def plan(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        issues: list[str] = []
        edges: dict[str, list[str]] = {}
        for obj in snapshot.get("objects", []):
            name = obj["name"]
            if not any(k.get("kind") == "primary" and k.get("columns") for k in obj.get("keys", [])):
                issues.append(f"Missing primary key on {name}")
            for col in obj.get("columns", []):
                if col.get("normalized_type") == "manual":
                    issues.append(f"Manual conversion required for {name}.{col['name']}")
            for key in obj.get("keys", []):
                if key.get("kind") == "foreign" and key.get("reference"):
                    edges.setdefault(name, []).append(key["reference"])

        # Detect reference cycles explicitly.
        cycles: list[str] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(node: str) -> None:
            if node in visiting:
                cycles.append(node)
                return
            if node in visited:
                return
            visiting.add(node)
            for nxt in edges.get(node, []):
                dfs(nxt)
            visiting.remove(node)
            visited.add(node)

        for node in edges:
            dfs(node)
        return {
            "engine": self.name,
            "status": "BLOCK" if issues else ("REVIEW" if cycles else "READY"),
            "issues": issues,
            "cycles": sorted(set(cycles)),
        }

    def convert(self, field: dict[str, Any], value: Any) -> Any:
        if value is None:
            if field.get("nullable", True):
                return None
            raise ValueError(f"Null value in non-nullable field {field['name']}")
        kind = self.type_map.get(str(field.get("type", "")).upper(), "manual")
        if kind == "decimal":
            if isinstance(value, bool):
                raise ValueError("Boolean is not a valid decimal")
            try:
                dec = Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid decimal: {value}") from exc
            if not dec.is_finite():
                raise ValueError("Non-finite decimal")
            return format(dec, "f")
        if kind == "text":
            if not isinstance(value, str):
                raise ValueError(f"Expected text for {field['name']}")
            max_len = field.get("length")
            if max_len is not None and len(value) > int(max_len):
                raise ValueError(f"Text exceeds length {max_len}")
            return value
        if kind == "timestamp_utc":
            text = str(value)
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", text):
                raise ValueError(f"Expected timezone-qualified ISO timestamp for {field['name']}")
            return text
        if kind == "integer":
            if isinstance(value, bool) or not re.fullmatch(r"-?\d+", str(value)):
                raise ValueError(f"Invalid integer for {field['name']}")
            return str(int(str(value)))
        raise ValueError(f"Unsupported conversion type for {field['name']}")

    def execute_resumable(self, rows: list[dict[str, Any]], checkpoint: int = 0,
                          batch_size: int = 2) -> dict[str, Any]:
        if checkpoint < 0 or batch_size < 1:
            raise ValueError("Invalid checkpoint or batch_size")
        staged: list[dict[str, Any]] = []
        offset = checkpoint
        while offset < len(rows):
            batch = rows[offset:offset + batch_size]
            staged.extend(batch)
            offset += len(batch)
        return {"staged": staged, "checkpoint": offset, "total": len(rows)}

    def verify(self, expected: list[dict[str, Any]], actual: list[dict[str, Any]],
               key_fields: list[str]) -> dict[str, Any]:
        def index(rows: list[dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
            out: dict[tuple[Any, ...], dict[str, Any]] = {}
            for row in rows:
                k = tuple(row[f] for f in key_fields)
                if k in out:
                    raise ValueError(f"Duplicate key: {k}")
                out[k] = row
            return out

        left, right = index(expected), index(actual)
        mismatches = [k for k in left.keys() | right.keys() if left.get(k) != right.get(k)]
        return {"matched": not mismatches, "expected": len(left), "actual": len(right), "mismatches": len(mismatches)}


class PostgresReferenceAdapter(RelationalDatabaseAdapter):
    name = "postgres"
    confidence = 0.95
    unsupported_types = {"GEOMETRY", "XML"}
    type_map = {
        "NUMERIC": "decimal", "DECIMAL": "decimal", "BIGINT": "integer", "INTEGER": "integer",
        "TEXT": "text", "VARCHAR": "text", "TIMESTAMPTZ": "timestamp_utc",
    }


class SqlServerAdapter(RelationalDatabaseAdapter):
    name = "sqlserver"
    confidence = 0.88
    unsupported_types = {"HIERARCHYID", "SQL_VARIANT", "GEOGRAPHY"}
    type_map = {
        "DECIMAL": "decimal", "NUMERIC": "decimal", "MONEY": "decimal", "BIGINT": "integer",
        "INT": "integer", "NVARCHAR": "text", "VARCHAR": "text", "DATETIMEOFFSET": "timestamp_utc",
    }


class MySqlAdapter(RelationalDatabaseAdapter):
    name = "mysql"
    confidence = 0.86
    unsupported_types = {"ENUM", "SET", "GEOMETRY"}
    type_map = {
        "DECIMAL": "decimal", "BIGINT": "integer", "INT": "integer",
        "VARCHAR": "text", "TEXT": "text", "TIMESTAMP": "timestamp_utc",
    }


class LanguageAdapterContract(ABC):
    """Language adapter strictly separating analysis from code generation readiness."""

    name: str
    analysis_supported: bool = True
    analysis_confidence: float = 0.0
    generation_supported: bool = False
    generation_confidence: float = 0.0

    @abstractmethod
    def analyze(self, source_text: str, source_path: str) -> dict[str, Any]:
        raise NotImplementedError

    def capabilities(self) -> dict[str, Any]:
        return {
            "language": self.name,
            "analysis": {"supported": self.analysis_supported, "confidence": self.analysis_confidence},
            "generation": {"supported": self.generation_supported, "confidence": self.generation_confidence},
        }


class JavaAnalysisAdapter(LanguageAdapterContract):
    """Analysis-only Java / Spring adapter (code generation intentionally unadvertised)."""

    name = "java"
    analysis_supported = True
    analysis_confidence = 0.78
    generation_supported = False
    generation_confidence = 0.0

    def analyze(self, source_text: str, source_path: str) -> dict[str, Any]:
        classes = re.findall(r"\bclass\s+(\w+)", source_text)
        endpoints = re.findall(r"@(?:Get|Post|Put|Delete|Request)Mapping\(\s*\"([^\"]+)\"", source_text)
        decisions = len(re.findall(r"\b(?:if|switch|case)\b", source_text))
        diagnostics = []
        if "reflection" in source_text.lower() or "Class.forName" in source_text:
            diagnostics.append("Dynamic reflection requires manual review")
        return {
            "path": source_path, "classes": classes, "endpoints": endpoints,
            "decision_count": decisions, "diagnostics": diagnostics,
            "capabilities": self.capabilities(),
        }


class DotNetAnalysisAdapter(LanguageAdapterContract):
    """Analysis-only .NET / C# adapter (code generation intentionally unadvertised)."""

    name = "dotnet"
    analysis_supported = True
    analysis_confidence = 0.76
    generation_supported = False
    generation_confidence = 0.0

    def analyze(self, source_text: str, source_path: str) -> dict[str, Any]:
        classes = re.findall(r"\bclass\s+(\w+)", source_text)
        endpoints = re.findall(r"\[Http(?:Get|Post|Put|Delete)\(\s*\"([^\"]+)\"\s*\)\]", source_text)
        decisions = len(re.findall(r"\b(?:if|switch|case)\b", source_text))
        diagnostics = []
        if "dynamic " in source_text or "unsafe " in source_text:
            diagnostics.append("Dynamic or unsafe C# construct requires manual review")
        return {
            "path": source_path, "classes": classes, "endpoints": endpoints,
            "decision_count": decisions, "diagnostics": diagnostics,
            "capabilities": self.capabilities(),
        }


DATABASE_ADAPTERS: dict[str, DatabaseAdapterContract] = {
    "postgres": PostgresReferenceAdapter(),
    "sqlserver": SqlServerAdapter(),
    "mysql": MySqlAdapter(),
}

LANGUAGE_ADAPTERS: dict[str, LanguageAdapterContract] = {
    "java": JavaAnalysisAdapter(),
    "dotnet": DotNetAnalysisAdapter(),
}


def run_database_conformance(
    adapter: DatabaseAdapterContract,
    fixtures_path: Path,
    *,
    min_confidence: float = 0.8,
) -> dict[str, Any]:
    """Run the shared conformance fixture suite against any database adapter."""
    fixtures = json.loads(Path(fixtures_path).read_text(encoding="utf-8"))
    passed: list[str] = []
    failed: list[str] = []
    diagnostics: list[dict[str, Any]] = []

    type_for = fixtures["engine_types"][adapter.name]

    # 1. Exact decimal precision
    dec_val = fixtures["precision"]["value"]
    got_dec = adapter.convert({"name": "amount", "type": type_for["decimal"], "nullable": False}, dec_val)
    (passed if got_dec == dec_val else failed).append("precision")

    # 2. Unicode preservation
    uni_val = fixtures["unicode"]["value"]
    got_uni = adapter.convert({"name": "label", "type": type_for["text"], "nullable": False, "length": 32}, uni_val)
    (passed if got_uni == uni_val else failed).append("unicode")

    # 3. Time zone preservation + unzoned rejection
    tz_val = fixtures["timezone"]["valid"]
    got_tz = adapter.convert({"name": "occurred_at", "type": type_for["timestamp"], "nullable": False}, tz_val)
    tz_rejected = False
    try:
        adapter.convert({"name": "occurred_at", "type": type_for["timestamp"], "nullable": False},
                        fixtures["timezone"]["invalid_unzoned"])
    except ValueError:
        tz_rejected = True
    (passed if got_tz == tz_val and tz_rejected else failed).append("timezone")

    # 4. Composite key resumable execution & verification
    comp = fixtures["composite_keys"]
    resumed = adapter.execute_resumable(comp["rows"], checkpoint=1, batch_size=1)
    ver = adapter.verify(comp["rows"][1:], resumed["staged"], comp["keys"])
    (passed if resumed["checkpoint"] == len(comp["rows"]) and ver["matched"] else failed).append("composite_keys")

    # 5. Reference cycle detection
    disc = adapter.discover(fixtures["cycle_catalog"])
    planned = adapter.plan(disc)
    diagnostics.extend(disc["diagnostics"])
    (passed if planned["status"] == "REVIEW" and planned["cycles"] else failed).append("cycles")

    # 6. Invalid data rejected fail-closed
    bad_rejected = False
    try:
        adapter.convert({"name": "amount", "type": type_for["decimal"], "nullable": False},
                        fixtures["invalid"]["decimal"])
    except ValueError:
        bad_rejected = True
    (passed if bad_rejected else failed).append("invalid_data")

    # 7. Unsupported type produces explicit diagnostic
    unsup = adapter.discover({
        "objects": [{"name": "EXTRA", "keys": [{"kind": "primary", "columns": ["ID"]}],
                     "columns": [{"name": "ID", "type": type_for["integer"]},
                                 {"name": "RAWX", "type": type_for["unsupported"]}]}]
    })
    diagnostics.extend(unsup["diagnostics"])
    (passed if unsup["diagnostics"] else failed).append("unsupported_diagnostics")

    advertised_ready = not failed and adapter.confidence >= min_confidence
    return {
        "adapter": adapter.name,
        "confidence": adapter.confidence,
        "advertised_ready": advertised_ready,
        "passed": passed,
        "failed": failed,
        "diagnostics": diagnostics,
    }
