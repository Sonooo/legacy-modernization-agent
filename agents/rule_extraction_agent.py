"""Rule extraction agent.

Reads the inventory and legacy source, extracts business rules, and records
provenance so every rule can be traced back to code or a stored procedure.
Surfaces clarification questions where legacy intent is ambiguous.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from core.db_extractor import extract_database_objects_from_text
from core.structured_rules import logic, structure_sql
from core.parser import JavaScriptParser, deterministic_rule_id, get_parser
from core.workflows import reconstruct

from .base import AgentResult, BaseAgent, Provenance


class RuleExtractionAgent(BaseAgent):
    """Extract business rules from legacy code and database procedures."""

    def run(self, **kwargs) -> AgentResult:
        inventory_path = Path(kwargs.get("inventory", self.outputs_root / "inventory" / "inventory.json"))
        if not inventory_path.exists():
            raise FileNotFoundError(f"Inventory not found: {inventory_path}")

        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        artefacts = inventory.get("artefacts", [])

        rules: list[dict[str, Any]] = []
        questions: list[dict[str, Any]] = []

        sources, texts = {}, {}
        classifications = {}
        parser = get_parser(self.config.get("legacy", {}).get("language"))
        errors = list(inventory.get("errors", []))
        if len(artefacts) != inventory.get("total_artefacts", len(artefacts)):
            errors.append("Inventory count mismatch")
        for artefact in artefacts:
            path = Path(artefact["path"])
            if not path.is_file():
                errors.append(f"Missing inventory artifact: {path}")
                continue
            try:
                raw = path.read_bytes()
                text = raw.decode(artefact.get("encoding", "utf-8"))
            except (OSError, UnicodeError, LookupError) as exc:
                errors.append(f"Unreadable inventory artifact {path}: {exc}")
                continue

            sources[str(path)] = hashlib.sha256(raw).hexdigest()
            texts[artefact["path"]] = text

        trees = parser.parse_many(texts) if isinstance(parser, JavaScriptParser) else {}
        graph = reconstruct(trees.values(), texts)
        for artefact in artefacts:
            name = artefact["path"]
            if name not in texts:
                continue
            path = Path(name)
            tree = trees.get(name)
            extracted = self._extract_rules_from_text(texts[name], artefact, tree)
            classification = "logic" if extracted["rules"] else "asset"
            if tree:
                classification = tree["classification"]
                for issue in tree["diagnostics"]:
                    errors.append(f"{name}:{issue['line']}: {issue['message']}")
                if classification == "unclassified":
                    errors.append(f"{name}: unclassified JavaScript requires review")
            classifications[name] = classification
            if not tree and not extracted["rules"] and path.suffix.lower() not in {
                ".md", ".txt", ".rst", ".json", ".html", ".css"
            }:
                errors.append(f"No rules extracted from {path}")
            for rule in extracted["rules"]:
                if rule.get("review_reason"):
                    errors.append(f"{path}:{rule['provenance']['line_start']}: {rule['review_reason']}")
            rules.extend(extracted["rules"])
            questions.extend(extracted["questions"])

        for issue in graph["issues"]:
            questions.append(self._make_question(
                topic="dependency", question="Confirm the intended route or dependency mapping.",
                context=issue["message"], related_rules=[], artefact={"path": issue["path"]},
                line=issue["line"],
            ))

        # Deduplicate by deterministic rule id
        seen: set[str] = set()
        unique_rules: list[dict[str, Any]] = []
        for rule in rules:
            rid = rule["id"]
            if rid not in seen:
                seen.add(rid)
                unique_rules.append(rule)

        output_dir = Path(kwargs["output"]) if kwargs.get("output") else self.outputs_root / "rules"
        output_dir.mkdir(parents=True, exist_ok=True)

        if not unique_rules:
            errors.append("No business rules extracted")
        # A change in another file must not discard an unchanged rule's review.
        previous = output_dir / "rules.json"
        if previous.exists():
            prior = self._read_json(previous)
            old = {r["id"]: r for r in prior.get("rules", [])}
            unchanged = {path for path, digest in sources.items()
                         if prior.get("sources", {}).get(path) == digest}
            # Walk old and new graphs to include removed and retargeted imports.
            dependents = {}
            for analysis in (graph, prior.get("analysis", {})):
                for edge in analysis.get("dependencies", []):
                    if edge["target"]:
                        target = str(Path(edge["target"]))
                        dependents.setdefault(target, set()).add(str(Path(edge["source"])))
            pending = list((sources.keys() | prior.get("sources", {}).keys()) - unchanged)
            while pending:
                for dependent in dependents.get(pending.pop(), set()) & unchanged:
                    unchanged.remove(dependent)
                    pending.append(dependent)
            for rule in unique_rules:
                earlier = old.get(rule["id"])
                if (earlier and str(Path(rule["provenance"]["source_path"])) in unchanged
                        and logic(earlier) == logic(rule)):
                    for key in ("coverage_status", "modern_equivalent", "status", "deprecation"):
                        if key in earlier:
                            rule[key] = earlier[key]
            previous_questions = output_dir / "business_questions.json"
            if previous_questions.is_file():
                answers = {q["id"]: q for q in self._read_json(previous_questions).get("questions", [])}
                for question in questions:
                    answer = answers.get(question["id"], {})
                    if (str(Path(question["source_path"])) in unchanged
                            and answer.get("question") == question["question"]):
                        for key in ("status", "answer", "answered_by", "answered_at"):
                            if key in answer:
                                question[key] = answer[key]
        rules_payload = {
            "schema_version": 3,
            "classifications": classifications,
            "analysis": graph,
            "sources": sources,
            "errors": errors,
            "generated_at": self._now_iso(),
            "source_inventory": inventory_path.as_posix(),
            "total_rules": len(unique_rules),
            "rules": unique_rules,
        }
        self._write_json(output_dir / "rules.json", rules_payload)
        self._write_json(output_dir / "workflows.json", graph)

        questions_payload = {
            "generated_at": self._now_iso(),
            "total_questions": len(questions),
            "questions": questions,
        }
        self._write_json(output_dir / "business_questions.json", questions_payload)

        # Human readable question list
        lines = [f"# Business Clarification Questions ({self._now_iso()})", ""]
        if not questions:
            lines.append("No open questions detected.")
        else:
            for q in questions:
                lines.append(f"## {q['id']} - {q['topic']}")
                lines.append(f"- Question: {q['question']}")
                lines.append(f"- Context: {q['context']}")
                lines.append(f"- Related rule(s): {', '.join(q.get('related_rules', []))}")
                lines.append(f"- Suggested answer type: {q.get('answer_type', 'text')}")
                lines.append("")
        (output_dir / "business_questions.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

        return AgentResult(
            ok=not errors,
            errors=errors,
            agent="rule_extraction_agent",
            inputs=[inventory_path.as_posix()],
            outputs=[
                (output_dir / "rules.json").as_posix(),
                (output_dir / "business_questions.json").as_posix(),
                (output_dir / "workflows.json").as_posix(),
            ],
            records=unique_rules,
            questions=questions,
        )

    def _extract_rules_from_text(
        self, text: str, artefact: dict[str, Any], tree: dict | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        rules: list[dict[str, Any]] = []
        questions: list[dict[str, Any]] = []
        path = artefact["path"]
        source_type = artefact["type"]
        lines = text.splitlines()

        if source_type == "db_script":
            return self._extract_db_script_rules(text, lines, artefact)

        # --- Code rule extraction (use registered parser when available) ---
        language = self.config.get("legacy", {}).get("language")
        parser = get_parser(language)
        if hasattr(parser, "parse_text"):
            tree = tree or parser.parse_text(text, path)
            parsed_rules = parser.extract_rules(tree)
            for pr in parsed_rules:
                prov = pr["provenance"]
                rules.append(
                    self._make_rule(
                        rule_type=pr["type"],
                        description=pr["description"],
                        source=path,
                        line=prov["line_start"],
                        line_end=prov.get("line_end"),
                        artefact=artefact,
                        raw=pr["raw_snippet"],
                        object_name=prov.get("object_name"),
                        object_type=prov.get("object_type"),
                    )
                )
                rules[-1]["id"] = pr["id"]
                rules[-1].update(logic(pr))
                if "review_reason" in pr:
                    rules[-1]["review_reason"] = pr["review_reason"]
        else:
            rules.extend(self._extract_generic_code_rules(lines, artefact))

        # Unclear legacy intent markers (skip documentation/asset files)
        _doc_suffixes = {".md", ".txt", ".rst", ".json", ".html", ".css"}
        if Path(path).suffix.lower() not in _doc_suffixes:
            for idx, line in enumerate(lines, start=1):
                upper = line.upper().strip()
                if re.search(r"\b(?:TODO|FIXME|HACK|XXX|TEMP|REVIEW)\b", upper):
                    related = [
                        r["id"]
                        for r in rules
                        if r.get("provenance", {}).get("line_start") == idx
                    ][-3:]
                    questions.append(
                        self._make_question(
                            topic="legacy_intent",
                            question=f"What is the intended business behaviour of line {idx} in {path}?",
                            context="JavaScript review marker" if isinstance(parser, JavaScriptParser) else line.strip(),
                            related_rules=related,
                            artefact=artefact,
                            line=idx,
                        )
                    )

        return {"rules": rules, "questions": questions}

    def _extract_generic_code_rules(
        self, lines: list[str], artefact: dict[str, Any]
    ) -> list[dict[str, Any]]:
        rules: list[dict[str, Any]] = []
        path = artefact["path"]

        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            upper = stripped.upper()
            if not upper:
                continue

            if re.match(r"^(MOVE|COMPUTE|ADD|SUBTRACT|MULTIPLY|DIVIDE)\b", upper):
                rules.append(
                    self._make_rule(
                        rule_type="calculation",
                        description=f"Legacy arithmetic/move at {path}:{idx}",
                        source=path,
                        line=idx,
                        artefact=artefact,
                        raw=stripped,
                    )
                )
            elif re.match(r"^(IF|EVALUATE|WHEN)\b", upper):
                rules.append(
                    self._make_rule(
                        rule_type="decision",
                        description=f"Legacy conditional logic at {path}:{idx}",
                        source=path,
                        line=idx,
                        artefact=artefact,
                        raw=stripped,
                    )
                )
            elif re.match(r"^(PERFORM|CALL)\b", upper):
                rules.append(
                    self._make_rule(
                        rule_type="process",
                        description=f"Legacy program/paragraph invocation at {path}:{idx}",
                        source=path,
                        line=idx,
                        artefact=artefact,
                        raw=stripped,
                    )
                )
            elif re.search(r"\b(EXEC\s+SQL|OPEN|FETCH|CLOSE|INSERT|UPDATE|DELETE|SELECT)\b", upper):
                rules.append(
                    self._make_rule(
                        rule_type="data_access",
                        description=f"Legacy data access at {path}:{idx}",
                        source=path,
                        line=idx,
                        artefact=artefact,
                        raw=stripped,
                    )
                )
        return rules

    def _extract_db_script_rules(
        self, text: str, lines: list[str], artefact: dict[str, Any]
    ) -> dict[str, list[dict[str, Any]]]:
        rules: list[dict[str, Any]] = []
        questions: list[dict[str, Any]] = []
        path = artefact["path"]
        db_objects = extract_database_objects_from_text(text, path)

        if not db_objects:
            db_objects = [{"name": Path(path).stem, "type": "SCRIPT",
                           "line_start": 1, "line_end": len(lines)}]
        for obj in db_objects:
            obj_name = obj["name"]
            obj_type = obj["type"]
            start_line = obj["line_start"]
            end_line = obj["line_end"]

            if obj_type != "SCRIPT":
                rules.append(
                    self._make_rule(
                        rule_type="stored_procedure",
                        description=f"Database {obj_type.lower()} {obj_name} at {path}:{start_line}",
                        source=path,
                        line=start_line,
                        line_end=end_line,
                        artefact=artefact,
                        raw=f"{obj_name} definition",
                        object_name=obj_name,
                        object_type=obj_type,
                    )
                )

            def make_rule(kind: str, raw: str, line: int, end: int) -> dict[str, Any]:
                return self._make_rule(
                    rule_type=kind, description=f"{obj_name}: {raw}", source=path,
                    line=line, line_end=end, artefact=artefact, raw=raw,
                    object_name=obj_name, object_type=obj_type,
                )

            body = "\n".join(lines[start_line - 1:end_line])
            rules.extend(structure_sql(body, start_line, make_rule))
            for line_no in range(start_line, end_line + 1):
                stripped = lines[line_no - 1].strip()
                bupper = stripped.upper()
                if re.search(r"\b(?:TODO|FIXME|HACK|XXX|TEMP|REVIEW)\b", bupper):
                    questions.append(
                        self._make_question(
                            topic="legacy_intent",
                            question=f"What is the intended business behaviour of line {line_no} in {path}?",
                            context=stripped,
                            related_rules=[],
                            artefact=artefact,
                            line=line_no,
                        )
                    )

        return {"rules": rules, "questions": questions}

    def _make_rule(
        self,
        rule_type: str,
        description: str,
        source: str | Path,
        line: int,
        artefact: dict[str, Any],
        raw: str = "",
        object_name: str | None = None,
        object_type: str | None = None,
        line_end: int | None = None,
    ) -> dict[str, Any]:
        source_str = str(source)
        prov = Provenance(
            source_type=artefact["type"],
            source_path=source_str,
            line_start=line,
            line_end=line_end if line_end is not None else line,
            object_name=object_name,
            object_type=object_type,
        )
        return {
            "id": deterministic_rule_id(source_str, line, rule_type, raw),
            "type": rule_type,
            "description": description,
            "raw_snippet": raw,
            "provenance": prov.__dict__,
            "status": "extracted",
            "modern_equivalent": None,
            "coverage_status": "pending",
            "extracted_at": self._now_iso(),
        }

    def _make_question(
        self,
        topic: str,
        question: str,
        context: str,
        related_rules: list[str],
        artefact: dict[str, Any],
        answer_type: str = "text",
        line: int | None = None,
    ) -> dict[str, Any]:
        qid_seed = f"{artefact['path']}:{line or 0}:{topic}:{context}"
        qid = f"Q-{deterministic_rule_id(qid_seed, 0, topic, '').split('-')[1]}"
        return {
            "id": qid,
            "topic": topic,
            "question": question,
            "context": context,
            "related_rules": related_rules,
            "answer_type": answer_type,
            "status": "open",
            "answered_by": None,
            "answered_at": None,
            "created_at": self._now_iso(),
            "source_path": artefact["path"],
        }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run rule extraction agent")
    parser.add_argument("--inventory", default=None, help="Path to inventory.json")
    parser.add_argument("--output", default=None, help="Output directory")
    args = parser.parse_args()

    agent = RuleExtractionAgent()
    kwargs: dict[str, Any] = {}
    if args.inventory:
        kwargs["inventory"] = args.inventory
    if args.output:
        kwargs["output"] = args.output
    result = agent.run(**kwargs)
    print(f"Rule extraction agent: {'OK' if result.ok else 'FAILED'}")
    print(f"Rules: {len(result.records)}")
    print(f"Questions: {len(result.questions)}")
    print(f"Outputs: {result.outputs}")
    raise SystemExit(0 if result.ok else 1)
