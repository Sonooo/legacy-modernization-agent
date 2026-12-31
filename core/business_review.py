"""Guided business review engine (P15).

Separates day-to-day review (searching rules, viewing source/branches/target/tests
side by side, answering questions, editing mappings, documenting deprecations)
from formal plan approval. Every write checks reviewer authorization, enforces
optimistic concurrency via item revision digests, appends a redacted audit entry,
and marks existing plan approval stale whenever reviewed content changes.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any
import uuid

from agents.approval_agent import ApprovalAgent


class ReviewConflictError(RuntimeError):
    """Raised when a competing edit modified an item since it was loaded."""


class ReviewAuthorizationError(PermissionError):
    """Raised when a caller is not authorized for a review or approval action."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _item_revision(item: dict[str, Any]) -> str:
    clean = {k: v for k, v in item.items() if k not in ("extracted_at", "created_at")}
    return hashlib.sha256(json.dumps(clean, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _content_signature(rule: dict[str, Any]) -> str:
    prov = rule.get("provenance", {})
    payload = {
        "source_path": prov.get("source_path"),
        "type": rule.get("type"),
        "raw_snippet": rule.get("raw_snippet"),
        "object_name": prov.get("object_name"),
        "branches": [b.get("condition") or b.get("id") for b in rule.get("branches", [])],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


class BusinessReviewStore:
    """File-backed business review workspace bound to one project config."""

    def __init__(self, config_path: str | Path = "project.config.json",
                 outputs_root: Path | None = None) -> None:
        self.config_path = Path(config_path)
        self.config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.outputs_root = (
            Path(outputs_root)
            if outputs_root is not None
            else Path(self.config.get("output", {}).get("outputs_dir", "./outputs"))
        )
        self.rules_path = self.outputs_root / "rules/rules.json"
        self.questions_path = self.outputs_root / "rules/business_questions.json"
        self.design_path = self.outputs_root / "designs/design_all.json"
        self.parity_path = self.outputs_root / "reports/parity.json"
        self.approval_path = self.outputs_root / "plan/client_approval.json"
        self.audit_path = self.outputs_root / "rules/review_history.jsonl"

    def _approval_agent(self) -> ApprovalAgent:
        agent = ApprovalAgent(config_path=str(self.config_path))
        agent.outputs_root = self.outputs_root
        return agent

    def _check_authorized(self, actor: str, role: str, kind: str) -> None:
        if not isinstance(actor, str) or not actor.strip():
            raise ReviewAuthorizationError("Actor identity is required")
        governance = self.config.get("review", {})
        if kind == "approve":
            if role not in ("approver", "admin"):
                raise ReviewAuthorizationError("Approval requires an authorized approver role")
            allowed = governance.get("authorized_approvers")
            if isinstance(allowed, list) and actor not in allowed:
                raise ReviewAuthorizationError(f"Actor '{actor}' is not an authorized approver")
        else:
            if role not in ("reviewer", "approver", "admin"):
                raise ReviewAuthorizationError("Review changes require reviewer, approver or admin role")
            allowed = governance.get("authorized_reviewers")
            if isinstance(allowed, list) and actor not in allowed:
                raise ReviewAuthorizationError(f"Actor '{actor}' is not an authorized reviewer")

    def _append_audit(self, entry: dict[str, Any]) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        # Never write raw legacy source bodies or secrets into the audit trail.
        safe = {
            "at": _now(),
            "action": entry["action"],
            "target_id": entry["target_id"],
            "actor": entry["actor"],
            "role": entry["role"],
            "previous_revision": entry.get("previous_revision"),
            "new_revision": entry.get("new_revision"),
            "invalidated_approval": bool(entry.get("invalidated_approval")),
            "reason": str(entry.get("reason", ""))[:240],
        }
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(safe, sort_keys=True) + "\n")

    def _source_context(self, prov: dict[str, Any], window: int = 3) -> dict[str, Any]:
        source = prov.get("source_path")
        line_start = prov.get("line_start")
        line_end = prov.get("line_end") or line_start
        if not source or not line_start:
            return {"available": False, "reason": "missing_provenance", "lines": []}
        path = Path(source)
        resolved = path.resolve()
        legacy = self.config.get("legacy", {})
        sensitive = [Path(p).resolve() for p in legacy.get("sensitive_data_paths", [])]
        if any(resolved == s or s in resolved.parents for s in sensitive):
            return {"available": False, "reason": "sensitive_source_redacted", "lines": []}
        roots = [Path(p).resolve() for p in legacy.get("source_paths", []) + legacy.get("db_script_paths", [])]
        if roots and not any(resolved == r or r in resolved.parents for r in roots):
            return {"available": False, "reason": "outside_source_roots", "lines": []}
        if not path.is_file():
            return {"available": False, "reason": "source_missing", "lines": []}
        all_lines = path.read_text(encoding=legacy.get("encoding", "utf-8"), errors="replace").splitlines()
        start = max(1, int(line_start) - window)
        end = min(len(all_lines), int(line_end) + window)
        return {
            "available": True,
            "path": path.as_posix(),
            "highlight_start": int(line_start),
            "highlight_end": int(line_end),
            "lines": [{"line": idx, "text": all_lines[idx - 1]} for idx in range(start, end + 1)],
        }

    def list_items(
        self,
        *,
        query: str = "",
        module: str | None = None,
        rule_type: str | None = None,
        review_status: str | None = None,
        unresolved: bool | None = None,
    ) -> dict[str, Any]:
        rules_data = _read_json(self.rules_path, {"rules": []})
        questions_data = _read_json(self.questions_path, {"questions": []})
        questions = questions_data.get("questions", [])
        open_by_rule: dict[str, list[dict[str, Any]]] = {}
        for q in questions:
            if q.get("status") == "open":
                for rid in q.get("related_rules", []):
                    open_by_rule.setdefault(rid, []).append(q)

        needle = query.strip().lower()
        mod = module.strip().lower() if module else None
        rtype = rule_type.strip().lower() if rule_type else None
        rstatus = review_status.strip().lower() if review_status else None

        matched_rules = []
        for rule in rules_data.get("rules", []):
            prov = rule.get("provenance", {})
            src = prov.get("source_path", "")
            status = (rule.get("review_status") or rule.get("coverage_status") or "pending").lower()
            related_open = open_by_rule.get(rule["id"], [])
            if mod and mod not in src.lower() and mod != (rule.get("module") or "").lower():
                continue
            if rtype and (rule.get("type") or "").lower() != rtype:
                continue
            if rstatus and status != rstatus:
                continue
            if unresolved is True and not related_open:
                continue
            if unresolved is False and related_open:
                continue
            if needle:
                haystack = " ".join([
                    rule.get("id", ""),
                    rule.get("description", ""),
                    rule.get("raw_snippet", ""),
                    src,
                    str(rule.get("modern_equivalent") or ""),
                ]).lower()
                if needle not in haystack:
                    continue
            matched_rules.append({
                "id": rule["id"],
                "type": rule.get("type"),
                "source_path": src,
                "line_start": prov.get("line_start"),
                "review_status": status,
                "coverage_status": rule.get("coverage_status"),
                "open_question_ids": [q["id"] for q in related_open],
                "revision": _item_revision(rule),
            })

        matched_questions = []
        for q in questions:
            is_open = q.get("status") == "open"
            if unresolved is True and not is_open:
                continue
            if unresolved is False and is_open:
                continue
            if mod and mod not in (q.get("source_path") or "").lower():
                continue
            if needle:
                haystack = " ".join([
                    q.get("id", ""),
                    q.get("topic", ""),
                    q.get("question", ""),
                    q.get("context", ""),
                ]).lower()
                if needle not in haystack:
                    continue
            matched_questions.append({
                "id": q["id"],
                "topic": q.get("topic"),
                "status": q.get("status"),
                "question": q.get("question"),
                "related_rules": q.get("related_rules", []),
                "revision": _item_revision(q),
            })

        return {
            "rules": matched_rules,
            "questions": matched_questions,
            "total_rules": len(matched_rules),
            "total_questions": len(matched_questions),
        }

    def get_rule_detail(self, rule_id: str) -> dict[str, Any]:
        rules_data = _read_json(self.rules_path, {"rules": []})
        rule = next((r for r in rules_data.get("rules", []) if r["id"] == rule_id), None)
        if rule is None:
            raise KeyError(f"Rule not found: {rule_id}")
        design = _read_json(self.design_path, {"rule_mappings": []})
        mapping = next((m for m in design.get("rule_mappings", []) if m.get("rule_id") == rule_id), None)
        parity = _read_json(self.parity_path, {"evidence": {}})
        tests = parity.get("evidence", {}).get(rule_id, [])
        questions_data = _read_json(self.questions_path, {"questions": []})
        related_questions = [
            q for q in questions_data.get("questions", []) if rule_id in q.get("related_rules", [])
        ]
        return {
            "rule": rule,
            "revision": _item_revision(rule),
            "source_context": self._source_context(rule.get("provenance", {})),
            "branches": rule.get("branches", []),
            "target_behavior": mapping,
            "related_tests": tests,
            "related_questions": related_questions,
            "approval_status": _read_json(self.approval_path, {"status": "pending"}).get("status"),
        }

    def compute_impact(self, rule_id: str) -> dict[str, Any]:
        rules_data = _read_json(self.rules_path, {"rules": []})
        rule = next((r for r in rules_data.get("rules", []) if r["id"] == rule_id), None)
        if rule is None:
            raise KeyError(f"Rule not found: {rule_id}")
        questions_data = _read_json(self.questions_path, {"questions": []})
        linked_q = [q["id"] for q in questions_data.get("questions", []) if rule_id in q.get("related_rules", [])]
        parity = _read_json(self.parity_path, {"evidence": {}})
        tests = [t.get("scenario") for t in parity.get("evidence", {}).get(rule_id, [])]
        approval = _read_json(self.approval_path, {"status": "pending"})
        return {
            "rule_id": rule_id,
            "branch_ids": [b["id"] for b in rule.get("branches", [])],
            "linked_questions": linked_q,
            "linked_scenarios": tests,
            "would_invalidate_approval": approval.get("status") == "approved",
        }

    def _invalidate_approval_if_stale(self, before_fp: str | None, reason: str) -> bool:
        if not self.approval_path.is_file():
            return False
        record = _read_json(self.approval_path, {})
        if record.get("status") != "approved":
            return False
        after_fp = self._approval_agent().fingerprint(self.design_path)
        if before_fp is None or after_fp != before_fp or record.get("plan_digest") != after_fp:
            record["status"] = "stale"
            record["invalidated_at"] = _now()
            record["invalidated_reason"] = reason
            _atomic_write_json(self.approval_path, record)
            return True
        return False

    def answer_question(
        self,
        question_id: str,
        answer: str,
        *,
        reviewer: str,
        role: str = "reviewer",
        expected_revision: str,
    ) -> dict[str, Any]:
        self._check_authorized(reviewer, role, "review")
        if not answer or not answer.strip():
            raise ValueError("Answer text is required")
        before_fp = self._approval_agent().fingerprint(self.design_path)
        data = _read_json(self.questions_path, {"questions": []})
        target = next((q for q in data.get("questions", []) if q["id"] == question_id), None)
        if target is None:
            raise KeyError(f"Question not found: {question_id}")
        prev_rev = _item_revision(target)
        if prev_rev != expected_revision:
            raise ReviewConflictError(f"Conflict on {question_id}: revision changed")
        target.update({
            "status": "answered",
            "answer": answer.strip(),
            "answered_by": reviewer.strip(),
            "answered_at": _now(),
        })
        data["total_questions"] = len(data["questions"])
        _atomic_write_json(self.questions_path, data)
        new_rev = _item_revision(target)
        invalidated = self._invalidate_approval_if_stale(before_fp, f"Question {question_id} updated")
        self._append_audit({
            "action": "answer_question", "target_id": question_id, "actor": reviewer,
            "role": role, "previous_revision": prev_rev, "new_revision": new_rev,
            "invalidated_approval": invalidated,
        })
        return {"question": target, "revision": new_rev, "invalidated_approval": invalidated}

    def update_mapping(
        self,
        rule_id: str,
        modern_equivalent: str,
        *,
        reviewer: str,
        role: str = "reviewer",
        expected_revision: str,
        modern_layer: str | None = None,
    ) -> dict[str, Any]:
        self._check_authorized(reviewer, role, "review")
        if not modern_equivalent or not modern_equivalent.strip():
            raise ValueError("Modern equivalent is required")
        before_fp = self._approval_agent().fingerprint(self.design_path)
        rules_data = _read_json(self.rules_path, {"rules": []})
        rule = next((r for r in rules_data.get("rules", []) if r["id"] == rule_id), None)
        if rule is None:
            raise KeyError(f"Rule not found: {rule_id}")
        prev_rev = _item_revision(rule)
        if prev_rev != expected_revision:
            raise ReviewConflictError(f"Conflict on {rule_id}: revision changed")
        rule.update({
            "modern_equivalent": modern_equivalent.strip(),
            "review_status": "reviewed",
            "reviewed_by": reviewer.strip(),
            "reviewed_at": _now(),
            "content_signature": _content_signature(rule),
        })
        rules_data["total_rules"] = len(rules_data["rules"])
        _atomic_write_json(self.rules_path, rules_data)
        if self.design_path.is_file():
            design = _read_json(self.design_path, {"rule_mappings": []})
            for mapping in design.get("rule_mappings", []):
                if mapping.get("rule_id") == rule_id:
                    mapping["modern_equivalent"] = modern_equivalent.strip()
                    if modern_layer:
                        mapping["modern_layer"] = modern_layer.strip()
            _atomic_write_json(self.design_path, design)
        new_rev = _item_revision(rule)
        invalidated = self._invalidate_approval_if_stale(before_fp, f"Mapping for {rule_id} updated")
        self._append_audit({
            "action": "update_mapping", "target_id": rule_id, "actor": reviewer,
            "role": role, "previous_revision": prev_rev, "new_revision": new_rev,
            "invalidated_approval": invalidated,
        })
        return {"rule": rule, "revision": new_rev, "invalidated_approval": invalidated}

    def deprecate_rule(
        self,
        rule_id: str,
        reason: str,
        *,
        reviewer: str,
        role: str = "reviewer",
        expected_revision: str,
        evidence: str = "",
    ) -> dict[str, Any]:
        self._check_authorized(reviewer, role, "review")
        if not reason or not reason.strip():
            raise ValueError("Deprecation reason is required")
        if not evidence or not evidence.strip():
            raise ValueError("Supporting evidence reference is required for deprecation")
        before_fp = self._approval_agent().fingerprint(self.design_path)
        rules_data = _read_json(self.rules_path, {"rules": []})
        rule = next((r for r in rules_data.get("rules", []) if r["id"] == rule_id), None)
        if rule is None:
            raise KeyError(f"Rule not found: {rule_id}")
        prev_rev = _item_revision(rule)
        if prev_rev != expected_revision:
            raise ReviewConflictError(f"Conflict on {rule_id}: revision changed")
        stamp = _now()
        rule.update({
            "coverage_status": "deprecated",
            "review_status": "deprecated",
            "reviewed_by": reviewer.strip(),
            "reviewed_at": stamp,
            "deprecation": {
                "reason": reason.strip(),
                "evidence": evidence.strip(),
                "approved_by": reviewer.strip(),
                "approved_at": stamp,
            },
            "content_signature": _content_signature(rule),
        })
        rules_data["total_rules"] = len(rules_data["rules"])
        _atomic_write_json(self.rules_path, rules_data)
        new_rev = _item_revision(rule)
        invalidated = self._invalidate_approval_if_stale(before_fp, f"Rule {rule_id} deprecated")
        self._append_audit({
            "action": "deprecate_rule", "target_id": rule_id, "actor": reviewer,
            "role": role, "previous_revision": prev_rev, "new_revision": new_rev,
            "invalidated_approval": invalidated, "reason": reason.strip(),
        })
        return {"rule": rule, "revision": new_rev, "invalidated_approval": invalidated}

    def approve_plan(
        self,
        *,
        approver: str,
        role: str = "approver",
        notes: str = "",
    ) -> dict[str, Any]:
        """Separate formal approval action bound to exact plan fingerprint."""
        self._check_authorized(approver, role, "approve")
        agent = self._approval_agent()
        digest = agent.fingerprint(self.design_path)
        if not digest:
            raise ValueError("Cannot approve plan: missing or invalid plan inputs")
        result = agent.run(approve=True, by=approver.strip(), notes=notes, design=self.design_path)
        record = result.records[0]
        self._append_audit({
            "action": "approve_plan", "target_id": "plan", "actor": approver,
            "role": role, "new_revision": digest[:16], "reason": notes,
        })
        return record

    @staticmethod
    def preserve_reviews(
        previous_rules: list[dict[str, Any]],
        new_rules: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Preserve human review decisions for rules unchanged by unrelated source edits."""
        prior_by_id = {r["id"]: r for r in previous_rules}
        preserved = 0
        flagged_changed = 0
        merged: list[dict[str, Any]] = []
        for rule in new_rules:
            old = prior_by_id.get(rule["id"])
            if not old:
                merged.append(rule)
                continue
            old_sig = old.get("content_signature") or _content_signature(old)
            new_sig = _content_signature(rule)
            if old_sig == new_sig:
                for field in ("review_status", "reviewed_by", "reviewed_at",
                              "modern_equivalent", "coverage_status", "deprecation"):
                    if field in old and old[field] is not None:
                        rule[field] = old[field]
                rule["content_signature"] = new_sig
                preserved += 1
            else:
                rule["review_status"] = "needs_re_review"
                rule["previous_review_by"] = old.get("reviewed_by")
                flagged_changed += 1
            merged.append(rule)
        return {"rules": merged, "preserved": preserved, "flagged_changed": flagged_changed}
