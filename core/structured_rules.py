"""Structured, ordered control flow shared by COBOL and procedural SQL."""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any

Rule = dict[str, Any]


def assignment(rule: Rule, target: str, expression: str) -> None:
    rule["target"] = target.strip()
    rule["expression"] = expression.strip()
    rule["description"] = f"Set {rule['target']} to {rule['expression']}"


class ControlFlow:
    """Each arm owns direct actions. Nested decisions are actions in the outer arm."""

    def __init__(self) -> None:
        self.stack: list[Rule] = []
        self.occurrences: dict[str, int] = {}

    def attach(self, rule: Rule) -> None:
        # A single source line may repeat identical statements in separate arms.
        rid = rule["id"]
        self.occurrences[rid] = self.occurrences.get(rid, 0) + 1
        if self.occurrences[rid] > 1:
            rule["id"] = f"{rid}-{self.occurrences[rid]}"
        if self.stack:
            parent = self.stack[-1]
            if not parent["branches"]:
                parent["review_reason"] = "Action before first WHEN"
                return
            branch = parent["branches"][-1]
            branch["action_ids"].append(rule["id"])
            rule["parent_branch_id"] = branch["id"]

    def start(self, rule: Rule, kind: str, condition: str) -> None:
        self.attach(rule)
        rule.update(control=kind, condition=condition, branches=[])
        rule["description"] = f"{kind} {condition}".strip()
        self.stack.append(rule)
        if kind == "IF":
            self.arm("then", condition, rule["provenance"]["line_start"])

    def arm(self, kind: str, condition: str | None, line: int) -> None:
        if not self.stack:
            return
        decision = self.stack[-1]
        arms = decision["branches"]
        if arms:
            arms[-1]["line_end"] = max(arms[-1]["line_start"], line - 1)
            if arms[-1]["kind"] == "else":
                decision["review_reason"] = "Unexpected branch after ELSE"
        arms.append({
            "id": f"{decision['id']}:{len(arms) + 1}",
            "kind": kind, "condition": condition, "line_start": line,
            "line_end": line, "action_ids": [], "implicit": False,
        })

    def close(self, line: int, *, incomplete: bool = False) -> None:
        if not self.stack:
            return
        decision = self.stack[-1]
        arms = decision["branches"]
        if any(not arm["action_ids"] for arm in arms):
            decision["review_reason"] = "Empty or unsupported conditional arm"
        if incomplete or not arms:
            decision["review_reason"] = "Incomplete conditional block"
        if not arms or arms[-1]["kind"] != "else":
            self.arm("else", None, line)
            arms[-1]["implicit"] = True
            arms[-1]["outcome"] = "CASE_NOT_FOUND" if decision["control"] == "CASE" else "fallthrough"
        else:
            arms[-1]["line_end"] = line
        decision["provenance"]["line_end"] = line
        self.stack.pop()

    def finish(self, line: int, *, incomplete: bool = False) -> None:
        while self.stack:
            self.close(line, incomplete=incomplete)


_COBOL_VERB = re.compile(
    r"(?<![\w-])(?:END-IF|END-EVALUATE|ELSE|WHEN|IF|MOVE|COMPUTE|ADD|SUBTRACT|"
    r"MULTIPLY|DIVIDE|PERFORM|CALL|DISPLAY|CONTINUE|GOBACK|EXIT)(?![\w-])", re.I
)


def cobol_parts(text: str):
    masked = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"",
                    lambda m: "x" * len(m[0]), text)
    comment = masked.find("*>")
    if comment >= 0:
        text, masked = text[:comment], masked[:comment]
    starts = [m.start() for m in _COBOL_VERB.finditer(masked)]
    if not starts or starts[0] != 0:
        yield text.strip()
        return
    for start, end in zip(starts, starts[1:] + [len(text)]):
        yield text[start:end].strip()


def structure_cobol(lines, rules, is_comment, make_rule):
    """Associate parsed COBOL statements with IF and EVALUATE arms."""
    flow = ControlFlow()
    indexed = {r["provenance"]["line_start"]: r for r in rules}
    result = []
    for number, source in enumerate(lines, 1):
        if is_comment(source):
            continue
        initial = indexed.get(number)
        for text in cobol_parts(source.strip()):
            statement = text.removesuffix(".").strip()
            if not statement:
                continue
            parts = statement.split(None, 1)
            verb = parts[0].upper()
            rest = parts[1] if len(parts) > 1 else ""
            rule = initial
            initial = None
            if verb in {"END-IF", "END-EVALUATE"}:
                flow.close(number)
            elif verb == "ELSE" or statement.upper() == "WHEN OTHER":
                flow.arm("else", None, number)
            elif verb == "WHEN" and flow.stack:
                flow.arm("when", rest, number)
            elif verb in {"IF", "EVALUATE"}:
                condition = re.sub(r"\s+THEN$", "", rest, flags=re.I).strip()
                if not rule or rule["raw_snippet"] != text:
                    rule = make_rule("decision", number, text, None)
                flow.start(rule, verb, condition)
                result.append(rule)
            elif rule or flow.stack or verb in {"MOVE", "COMPUTE", "ADD", "SUBTRACT", "MULTIPLY", "DIVIDE"}:
                if not rule or (rule["type"] != "constant" and rule["raw_snippet"] != text):
                    name = flow.stack[-1]["provenance"]["object_name"] if flow.stack else None
                    kind = "calculation" if verb in {
                        "MOVE", "COMPUTE", "ADD", "SUBTRACT", "MULTIPLY", "DIVIDE"
                    } else "process"
                    rule = make_rule(kind, number, text, name)
                raw = rule["raw_snippet"].removesuffix(".")
                move = re.fullmatch(r"MOVE\s+(.+?)\s+TO\s+(.+)", raw, re.I)
                compute = re.fullmatch(r"(?:COMPUTE\s+)?([\w-]+)\s*=\s*(.+)", raw, re.I)
                if move:
                    assignment(rule, move[2], move[1])
                elif compute:
                    assignment(rule, compute[1], compute[2])
                elif verb in {"ADD", "SUBTRACT", "MULTIPLY", "DIVIDE"}:
                    operands = re.fullmatch(r"(.+?)\s+(?:TO|FROM|BY|INTO)\s+([\w-]+)", rest, re.I)
                    if operands:
                        op = {"ADD": "+", "SUBTRACT": "-", "MULTIPLY": "*", "DIVIDE": "/"}[verb]
                        assignment(rule, operands[2], f"{operands[2]} {op} {operands[1]}")
                flow.attach(rule)
                result.append(rule)
            if text.endswith("."):
                flow.finish(number)
    flow.finish(len(lines), incomplete=True)
    return result


# Mask comments and quoted literals before recognizing control keywords. Keep
# offsets intact so a multiline expression points back to its exact source.
_SQL_PART = re.compile(r"'(?:''|[^'])*'|END\s+(?:IF|CASE)\b|--[^\n]*|/\*.*?\*/", re.I | re.S)
_SQL_EVENT = re.compile(
    r"\b(?:END\s+IF|END\s+CASE|ELSIF|ELSEIF|IF|THEN|ELSE|WHEN|BEGIN|CASE)\b|;",
    re.I,
)


def sql_statements(text: str, first_line: int):
    """Yield statement text and inclusive source ranges for a procedure body."""
    clean = list(text)
    masked = list(text)
    for match in _SQL_PART.finditer(text):
        token = match[0]
        if token.upper().startswith("END"):
            continue
        for index in range(*match.span()):
            if text[index] != "\n":
                masked[index] = "x" if token.startswith("'") else " "
                if not token.startswith("'"):
                    clean[index] = " "
    clean = "".join(clean)
    masked = "".join(masked)
    header = None
    if re.match(r"\s*(?:CREATE|REPLACE|DECLARE)\b", masked, re.I):
        header = re.search(r"\b(?:IS|AS|DECLARE)\b", masked, re.I)
    start = header.end() if header else 0
    newlines = [m.start() for m in re.finditer("\n", text)]
    expression_case = False
    for event in _SQL_EVENT.finditer(masked, start):
        keyword = " ".join(event[0].upper().split())
        if keyword == "CASE" and masked[start:event.start()].strip():
            expression_case = True
        if expression_case:
            if keyword != ";":
                continue
            expression_case = False
        if keyword in {"IF", "ELSIF", "ELSEIF", "CASE", "WHEN", "ELSE", "BEGIN", "END IF", "END CASE"}:
            if keyword == "WHEN" and masked[start:event.start()].strip().upper().startswith("CASE"):
                line = first_line + bisect_right(newlines, start)
                yield "CASE", clean[start:event.start()].strip(), line, line
            start = event.start()
            if keyword not in {"ELSE", "BEGIN", "END IF", "END CASE"}:
                continue
        snippet = clean[start:event.start() if keyword == ";" else event.end()].strip()
        if snippet and keyword != "BEGIN":
            offset = clean.index(snippet, start)
            line = first_line + bisect_right(newlines, offset)
            yield keyword, snippet, line, line + snippet.count("\n")
        start = event.end()


def structure_sql(text: str, first_line: int, make_rule) -> list[Rule]:
    flow = ControlFlow()
    rules = []
    for event, raw, line, end in sql_statements(text, first_line):
        if event in {"END IF", "END CASE"}:
            flow.close(end)
            continue
        if event == "ELSE":
            flow.arm("else", None, line)
            continue
        if event in {"THEN", "CASE"}:
            kind, *rest = re.sub(r"\s+THEN$", "", raw, flags=re.I).split(None, 1)
            condition = rest[0] if rest else ""
            if kind.upper() in {"ELSIF", "ELSEIF", "WHEN"}:
                flow.arm("when" if kind.upper() == "WHEN" else "elsif", condition, line)
                continue
            rule = make_rule("db_decision", raw, line, end)
            flow.start(rule, kind.upper(), condition)
        else:
            match = re.fullmatch(r"([\w.:]+)(.*?)\s*:=\s*(.+)", raw, re.S)
            setter = re.fullmatch(r"SET\s+([@\w.]+)\s*=\s*(.+)", raw, re.I | re.S)
            if match:
                rule = make_rule("constant" if match[2].strip() else "calculation", raw, line, end)
                assignment(rule, match[1], match[3])
            elif setter:
                rule = make_rule("calculation", raw, line, end)
                assignment(rule, setter[1], setter[2])
            elif re.match(r"(INSERT|UPDATE|DELETE|SELECT|MERGE)\b", raw, re.I):
                rule = make_rule("data_access", raw, line, end)
            elif flow.stack or re.match(r"(RETURN|RAISE|CALL)\b", raw, re.I):
                rule = make_rule("process", raw, line, end)
            else:
                continue
            flow.attach(rule)
        rules.append(rule)
    flow.finish(first_line + text.count("\n"), incomplete=True)
    return rules


LOGIC_FIELDS = ("javascript", "control", "condition", "branches", "target", "expression", "parent_branch_id")


def logic(rule: Rule) -> Rule:
    return {key: rule[key] for key in LOGIC_FIELDS if key in rule}


def implementation(rule_id: str, language: str = "typescript") -> dict[str, str]:
    if language == "python":
        name = rule_id.replace("-", "_")
        return {"file": f"{name}.py", "symbol": name}
    return {"file": f"{rule_id}.ts", "symbol": rule_id.replace("-", "_")}


def branch_gaps(rules: list[Rule], design: Rule | None) -> list[str]:
    """Validate ordered arms and both directions of each decision/action link."""
    mappings = {m["rule_id"]: m for m in (design or {}).get("rule_mappings", [])}
    indexed = {r["id"]: r for r in rules}
    gaps = []
    for rid, rule in indexed.items():
        if rule.get("type") not in {"decision", "db_decision"} or rule.get("coverage_status") == "deprecated":
            continue
        arms = rule.get("branches", [])
        mapping = mappings.get(rid, {})
        if (len(arms) < 2 or sum(a["kind"] == "else" for a in arms) != 1 or rule.get("review_reason")
                or mapping.get("logic") != logic(rule)):
            gaps.append(rid)
            continue
        for arm in arms:
            if not arm["implicit"] and not arm["action_ids"]:
                gaps.append(arm["id"])
            for child in arm["action_ids"]:
                if child not in mappings or indexed.get(child, {}).get("parent_branch_id") != arm["id"]:
                    gaps.append(child)
    return gaps
