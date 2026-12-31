"""Regression tests for P15 guided business review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.business_review import (
    BusinessReviewStore,
    ReviewAuthorizationError,
    ReviewConflictError,
)


def _setup_workspace(tmp_path: Path) -> tuple[Path, BusinessReviewStore]:
    src_dir = tmp_path / "legacy"
    src_dir.mkdir()
    src_file = src_dir / "orders.cbl"
    src_file.write_text(
        "       MAIN-LOGIC.\n"
        "           IF WS-AMOUNT > 1000\n"
        "               COMPUTE WS-FINAL = WS-AMOUNT * 0.9\n"
        "           ELSE\n"
        "               COMPUTE WS-FINAL = WS-AMOUNT\n"
        "           END-IF.\n",
        encoding="utf-8",
    )
    out = tmp_path / "outputs"
    for sub in ("rules", "designs", "plan", "reports"):
        (out / sub).mkdir(parents=True)

    cfg = tmp_path / "project.config.json"
    cfg.write_text(
        json.dumps({
            "project": {"name": "review-demo"},
            "legacy": {"language": "COBOL", "source_paths": [str(src_dir)], "sensitive_data_paths": []},
            "review": {"authorized_reviewers": ["alice", "bob"], "authorized_approvers": ["sponsor"]},
            "output": {"outputs_dir": str(out)},
        }),
        encoding="utf-8",
    )

    rules = {
        "total_rules": 2,
        "rules": [
            {
                "id": "RULE-0001", "type": "decision", "module": "orders",
                "description": "Discount threshold", "raw_snippet": "IF WS-AMOUNT > 1000",
                "provenance": {"source_path": str(src_file), "line_start": 2, "line_end": 2},
                "branches": [{"id": "B-1", "condition": "> 1000", "action_ids": ["RULE-0002"]}],
                "coverage_status": "pending", "modern_equivalent": None,
            },
            {
                "id": "RULE-0002", "type": "calculation", "module": "orders",
                "description": "Apply discount", "raw_snippet": "COMPUTE WS-FINAL = WS-AMOUNT * 0.9",
                "provenance": {"source_path": str(src_file), "line_start": 3, "line_end": 3},
                "coverage_status": "pending", "modern_equivalent": None,
            },
        ],
    }
    questions = {
        "total_questions": 1,
        "questions": [
            {
                "id": "Q-0001", "topic": "discount", "question": "Is 1000 inclusive?",
                "context": "IF WS-AMOUNT > 1000", "related_rules": ["RULE-0001"],
                "status": "open", "source_path": str(src_file),
            }
        ],
    }
    design = {
        "rule_mappings": [
            {"rule_id": "RULE-0001", "modern_layer": "Service", "modern_equivalent": "DiscountGuard"},
            {"rule_id": "RULE-0002", "modern_layer": "Service", "modern_equivalent": "calculateTotal"},
        ]
    }
    (out / "rules/rules.json").write_text(json.dumps(rules), encoding="utf-8")
    (out / "rules/business_questions.json").write_text(json.dumps(questions), encoding="utf-8")
    (out / "designs/design_all.json").write_text(json.dumps(design), encoding="utf-8")
    (out / "plan/MODERNIZATION_PLAN.json").write_text(json.dumps({"epics": []}), encoding="utf-8")
    (out / "plan/MODERNIZATION_PLAN.md").write_text("# Plan\n- **Generated:** 2026-01-01\n", encoding="utf-8")
    (out / "reports/parity.json").write_text(
        json.dumps({"evidence": {"RULE-0001": [{"scenario": "S-1", "branch_ids": ["B-1"]}]}}),
        encoding="utf-8",
    )
    return cfg, BusinessReviewStore(cfg, outputs_root=out)


def test_search_filter_and_side_by_side_detail(tmp_path):
    _, store = _setup_workspace(tmp_path)
    filtered = store.list_items(query="discount", module="orders", rule_type="decision", unresolved=True)
    assert filtered["total_rules"] == 1
    assert filtered["rules"][0]["id"] == "RULE-0001"
    assert filtered["total_questions"] == 1

    detail = store.get_rule_detail("RULE-0001")
    assert detail["source_context"]["available"] is True
    assert any("IF WS-AMOUNT > 1000" in ln["text"] for ln in detail["source_context"]["lines"])
    assert detail["branches"][0]["id"] == "B-1"
    assert detail["target_behavior"]["modern_equivalent"] == "DiscountGuard"
    assert detail["related_tests"][0]["scenario"] == "S-1"


def test_competing_edits_authorization_missing_evidence_and_stale_approval(tmp_path):
    _, store = _setup_workspace(tmp_path)

    # Unauthorized reviewer and approver rejected
    detail = store.get_rule_detail("RULE-0001")
    with pytest.raises(ReviewAuthorizationError):
        store.update_mapping("RULE-0001", "NewSvc", reviewer="intruder", role="reviewer",
                             expected_revision=detail["revision"])
    with pytest.raises(ReviewAuthorizationError):
        store.approve_plan(approver="alice", role="reviewer")
    with pytest.raises(ReviewAuthorizationError):
        store.approve_plan(approver="alice", role="approver")

    # Missing evidence blocks deprecation
    with pytest.raises(ValueError):
        store.deprecate_rule("RULE-0002", "Unused", reviewer="alice",
                             expected_revision=store.get_rule_detail("RULE-0002")["revision"], evidence="")

    # Formal approval records exact plan digest
    approved = store.approve_plan(approver="sponsor", role="approver", notes="Approved v1")
    assert approved["status"] == "approved"
    assert approved["plan_digest"]

    impact = store.compute_impact("RULE-0001")
    assert impact["would_invalidate_approval"] is True

    # Answering question invalidates stale approval & prevents competing overwrite
    q_rev = store.list_items(unresolved=True)["questions"][0]["revision"]
    res = store.answer_question("Q-0001", "Exclusive (> 1000)", reviewer="alice", expected_revision=q_rev)
    assert res["invalidated_approval"] is True
    approval_record = json.loads((store.approval_path).read_text(encoding="utf-8"))
    assert approval_record["status"] == "stale"

    with pytest.raises(ReviewConflictError):
        store.answer_question("Q-0001", "Inclusive", reviewer="bob", expected_revision=q_rev)

    # Mapping edit + deprecation with evidence both record redacted audit entries
    r1_rev = store.get_rule_detail("RULE-0001")["revision"]
    store.update_mapping("RULE-0001", "OrderDiscountPolicy", reviewer="bob", expected_revision=r1_rev)
    with pytest.raises(ReviewConflictError):
        store.update_mapping("RULE-0001", "Other", reviewer="alice", expected_revision=r1_rev)

    r2_rev = store.get_rule_detail("RULE-0002")["revision"]
    dep = store.deprecate_rule("RULE-0002", "Legacy display-only calc", reviewer="alice",
                               expected_revision=r2_rev, evidence="JIRA-101")
    assert dep["rule"]["deprecation"]["approved_by"] == "alice"
    audit_lines = store.audit_path.read_text(encoding="utf-8").splitlines()
    assert len(audit_lines) == 4
    assert "WS-AMOUNT * 0.9" not in "\n".join(audit_lines)


def test_review_preserved_after_unrelated_source_changes(tmp_path):
    _, store = _setup_workspace(tmp_path)
    rev1 = store.get_rule_detail("RULE-0001")["revision"]
    store.update_mapping("RULE-0001", "TieredDiscountPolicy", reviewer="alice", expected_revision=rev1)
    prior = json.loads(store.rules_path.read_text(encoding="utf-8"))["rules"]

    # Re-extraction with rule 1 unchanged (only line shifted) and rule 2 modified
    new_rules = [
        {**prior[0], "provenance": {**prior[0]["provenance"], "line_start": 10}, "modern_equivalent": None, "review_status": "pending"},
        {**prior[1], "raw_snippet": "COMPUTE WS-FINAL = WS-AMOUNT * 0.85", "review_status": "pending"},
    ]
    merged = BusinessReviewStore.preserve_reviews(prior, new_rules)
    assert merged["preserved"] == 1
    assert merged["flagged_changed"] == 1
    assert merged["rules"][0]["modern_equivalent"] == "TieredDiscountPolicy"
    assert merged["rules"][0]["reviewed_by"] == "alice"
    assert merged["rules"][1]["review_status"] == "needs_re_review"
