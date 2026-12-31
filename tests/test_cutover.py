"""Regression tests for P17 cutover checklist, rollout gates, and recovery drills."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.cutover import (
    evaluate_cutover_checklist,
    evaluate_rollout,
    plan_recovery,
    reconcile_reverse_changes,
    record_drill_evidence,
    verify_revision_evidence,
)


def test_cutover_checklist_and_revision_evidence_fail_closed():
    rev = "a" * 64
    blocked = evaluate_cutover_checklist({
        "write_freeze_active": False, "outstanding_changes": 3,
        "backup": {"verified": False}, "health_checks_passed": True,
    })
    assert blocked["ready"] is False
    assert len(blocked["failures"]) == 4

    ready = evaluate_cutover_checklist({
        "write_freeze_active": True, "outstanding_changes": 0,
        "backup": {"verified": True, "backup_id": "bk-1", "sha256": "b" * 64},
        "health_checks_passed": True,
        "owner_signoff": {"owner": "Release Manager", "signed_at": "2026-12-31T00:00:00Z", "revision": rev},
    })
    assert ready["ready"] is True

    stale = verify_revision_evidence(rev, {
        "data": {"passed": True, "revision": rev},
        "api": {"passed": True, "revision": "f" * 64},
        "authorization": {"passed": True, "revision": rev},
        "browser": {"passed": False, "revision": rev},
    })
    assert stale["passed"] is False
    assert any("api" in f for f in stale["failures"])
    assert any("browser" in f for f in stale["failures"])

    valid = verify_revision_evidence(rev, {
        k: {"passed": True, "revision": rev} for k in ("data", "api", "authorization", "browser")
    })
    assert valid["passed"] is True


def test_shadow_and_canary_rollout_halt_on_threshold_breach():
    limits = {"max_error_rate": 0.01, "max_mismatch_rate": 0.0, "max_p95_ms": 250}
    ok = evaluate_rollout("shadow", {"error_rate": 0.002, "mismatch_rate": 0.0, "p95_ms": 120}, limits)
    assert ok["decision"] == "EXPAND" and ok["next_stage"] == "canary_5"

    halted = evaluate_rollout("canary_5", {"error_rate": 0.02, "mismatch_rate": 0.001, "p95_ms": 180}, limits)
    assert halted["decision"] == "HALT"
    assert halted["next_stage"] is None
    assert len(halted["breaches"]) == 2


def test_switch_and_rollback_rehearsal_with_writes_on_both_sides(tmp_path):
    # Staging cleanup is never a production rollback
    with pytest.raises(ValueError, match="never a production rollback"):
        plan_recovery({"action": "staging_cleanup", "destination_writes": 0})

    # Pre-write recovery restores traffic directly
    pre = plan_recovery({"destination_writes": 0})
    assert pre["path"] == "pre_write_rollback" and pre["can_restore_source"] is True

    # Post-write recovery blocks until reverse changes are reconciled
    blocked = plan_recovery({"destination_writes": 2, "reverse_sync_reconciled": False})
    assert blocked["path"] == "post_write_rollback" and blocked["can_restore_source"] is False

    # Reconcile concurrent writes on BOTH sides (source added #2, destination added #3 and updated #1 newer)
    source_rows = [
        {"id": 1, "total": 100, "updated_at": "2026-12-31T10:00:00Z"},
        {"id": 2, "total": 50, "updated_at": "2026-12-31T10:02:00Z"},
    ]
    dest_rows = [
        {"id": 1, "total": 125, "updated_at": "2026-12-31T10:05:00Z"},
        {"id": 3, "total": 75, "updated_at": "2026-12-31T10:06:00Z"},
    ]
    rec = reconcile_reverse_changes(source_rows, dest_rows, "id")
    assert rec["reconciled"] is True
    assert rec["reverse_writes_needed"] == 2
    assert {r["id"] for r in rec["merged_rows"]} == {1, 2, 3}
    assert next(r for r in rec["merged_rows"] if r["id"] == 1)["total"] == 125

    # Conflicting update where source is newer blocks automatic merge
    conflict = reconcile_reverse_changes(
        [{"id": 1, "total": 200, "updated_at": "2026-12-31T10:09:00Z"}],
        [{"id": 1, "total": 125, "updated_at": "2026-12-31T10:05:00Z"}],
        "id",
    )
    assert conflict["reconciled"] is False and len(conflict["conflicts"]) == 1

    # Once reconciled, post-write rollback is cleared & signed drill evidence recorded
    cleared = plan_recovery({"destination_writes": 2, "reverse_sync_reconciled": True})
    assert cleared["can_restore_source"] is True

    drill = record_drill_evidence(tmp_path / "outputs", {
        "drill_id": "drill-001", "revision": "a" * 64, "mode": "post_write_rollback",
        "recovery_time_seconds": 48, "rto_limit_seconds": 300,
        "accepted_loss_rows": 0, "measured_loss_rows": 0,
        "rollback_verified": True, "signed_by": "SRE Lead",
    })
    assert drill["passed"] is True and drill["rto_met"] is True and drill["rpo_met"] is True
    saved = json.loads(Path(drill["path"]).read_text(encoding="utf-8"))
    assert saved["evidence_sha256"] == drill["evidence_sha256"]
