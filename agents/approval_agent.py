"""Human-in-the-Middle (HITL) client approval gate (Lifecycle Stage 5).

Blocks Stage 6 (modernized application development) until a client/stakeholder
explicitly reviews and approves MODERNIZATION_PLAN.md.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .base import AgentResult, BaseAgent


class ApprovalAgent(BaseAgent):
    """Manage and enforce client sign-off for the modernization plan."""

    def fingerprint(self, design: Path | None = None) -> str | None:
        """Bind sign-off to reviewed content, ignoring regenerated timestamps."""
        root = self.outputs_root
        inputs = [
            root / "plan/MODERNIZATION_PLAN.json",
            root / "rules/rules.json",
            Path(design) if design else root / "designs/design_all.json",
            root / "rules/business_questions.json",
        ]
        if not all(path.is_file() for path in inputs):
            return None
        payload = [self.config]
        for path in inputs:
            data = json.loads(path.read_text(encoding="utf-8"))
            data.pop("generated_at", None)
            if path.name == "rules.json" and (data.get("errors") or not data.get("rules")):
                return None
            if path.name == "rules.json":
                for source, expected in data.get("sources", {}).items():
                    try:
                        if hashlib.sha256(Path(source).read_bytes()).hexdigest() != expected:
                            return None
                    except OSError:
                        return None
            for rule in data.get("rules", []):
                rule.pop("extracted_at", None)
            for question in data.get("questions", []):
                question.pop("created_at", None)
            payload.append(data)
        markdown = root / "plan/MODERNIZATION_PLAN.md"
        if not markdown.is_file():
            return None
        payload.append([line for line in markdown.read_text(encoding="utf-8").splitlines()
                        if not line.startswith("- **Generated:**")])
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def run(self, **kwargs: Any) -> AgentResult:
        approval_path = Path(
            kwargs.get("approval_file", self.outputs_root / "plan" / "client_approval.json")
        )
        approve = bool(kwargs.get("approve", False))
        reject = bool(kwargs.get("reject", False))
        actor = kwargs.get("by")
        notes = kwargs.get("notes")

        if approval_path.exists():
            record = json.loads(approval_path.read_text(encoding="utf-8"))
        else:
            record = {
                "status": "pending",
                "approved_by": None,
                "approved_at": None,
                "notes": "No modernization plan approval record found yet.",
            }

        digest = self.fingerprint(kwargs.get("design"))
        if approve and digest:
            if not actor or not actor.strip():
                raise ValueError("--by <client-name> is required to approve the plan")
            record.update(
                {
                    "status": "approved",
                    "plan_digest": digest,
                    "approved_by": actor,
                    "approved_at": self._now_iso(),
                    "notes": notes or "Client approved modernization plan.",
                }
            )
            self._write_json(approval_path, record)
        elif reject:
            record.update(
                {
                    "status": "rejected",
                    "approved_by": actor or "unknown",
                    "approved_at": self._now_iso(),
                    "notes": notes or "Client requested revisions to modernization plan.",
                }
            )
            self._write_json(approval_path, record)

        if not digest or (record.get("status") == "approved" and record.get("plan_digest") != digest):
            record["status"] = "stale" if digest else "missing plan inputs"
        approved = record.get("status") == "approved" and bool(record.get("approved_by"))
        errors = (
            []
            if approved
            else [
                f"Client approval gate BLOCKED (status={record.get('status')}). "
                "Review outputs/plan/MODERNIZATION_PLAN.md and approve before Stage 6."
            ]
        )

        return AgentResult(
            ok=approved,
            agent="approval_agent",
            inputs=[approval_path.as_posix()],
            outputs=[approval_path.as_posix()],
            records=[record],
            errors=errors,
            metadata={"approved": approved},
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Client HITL approval gate")
    parser.add_argument("--config", default="project.config.json")
    parser.add_argument("--approve", action="store_true", help="Approve the modernization plan")
    parser.add_argument("--reject", action="store_true", help="Reject the modernization plan")
    parser.add_argument("--by", default=None, help="Client/approver name")
    parser.add_argument("--notes", default=None, help="Approval/rejection notes")
    args = parser.parse_args()

    res = ApprovalAgent(config_path=args.config).run(
        approve=args.approve,
        reject=args.reject,
        by=args.by,
        notes=args.notes,
    )
    print(f"Approval gate: {'APPROVED' if res.ok else 'BLOCKED'}")
    print(json.dumps(res.records[0], indent=2))
    raise SystemExit(0 if res.ok else 1)
