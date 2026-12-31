"""Cutover checklist, revision evidence, rollout gates, and recovery drills (P17).

Enforces strict separation between staging cleanup and production rollback,
requires matching data/API/authorization/browser evidence for the exact deployed
revision, and blocks restoring source traffic after destination writes until
reverse changes are reconciled.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def evaluate_cutover_checklist(checklist: dict[str, Any]) -> dict[str, Any]:
    """Validate mandatory pre-cutover gates before shifting production traffic."""
    failures: list[str] = []
    if checklist.get("write_freeze_active") is not True:
        failures.append("Write freeze is not active")
    if checklist.get("outstanding_changes") != 0:
        failures.append("Outstanding replication changes remain")
    backup = checklist.get("backup") or {}
    if not (backup.get("verified") is True and backup.get("backup_id") and backup.get("sha256")):
        failures.append("Verified backup with ID and SHA-256 digest is required")
    if checklist.get("health_checks_passed") is not True:
        failures.append("Target health checks have not passed")
    signoff = checklist.get("owner_signoff") or {}
    if not (isinstance(signoff.get("owner"), str) and signoff["owner"].strip()
            and signoff.get("signed_at") and signoff.get("revision")):
        failures.append("Explicit owner sign-off with timestamp and revision is required")
    return {
        "ready": not failures,
        "status": "READY_FOR_CUTOVER" if not failures else "BLOCK",
        "failures": failures,
    }


def verify_revision_evidence(revision: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """Require matching data, API, authorization and browser checks for one exact revision."""
    if not isinstance(revision, str) or not revision.strip():
        return {"passed": False, "failures": ["Missing deployed revision digest"]}
    required = ("data", "api", "authorization", "browser")
    failures: list[str] = []
    for category in required:
        item = evidence.get(category)
        if not isinstance(item, dict):
            failures.append(f"Missing {category} evidence")
            continue
        if item.get("passed") is not True:
            failures.append(f"{category} check did not pass")
        if item.get("revision") != revision:
            failures.append(f"{category} evidence revision mismatch")
    return {"passed": not failures, "revision": revision, "failures": failures}


def evaluate_rollout(
    stage: str,
    metrics: dict[str, float],
    thresholds: dict[str, float],
) -> dict[str, Any]:
    """Gate shadow traffic and controlled canary rollout against explicit stop thresholds."""
    if stage not in ("shadow", "canary_5", "canary_25", "full"):
        raise ValueError(f"Unsupported rollout stage: {stage}")
    breaches: list[str] = []
    for metric, limit_key in (
        ("error_rate", "max_error_rate"),
        ("mismatch_rate", "max_mismatch_rate"),
        ("p95_ms", "max_p95_ms"),
    ):
        if metric not in metrics or limit_key not in thresholds:
            breaches.append(f"Missing {metric} or {limit_key}")
            continue
        if float(metrics[metric]) > float(thresholds[limit_key]):
            breaches.append(f"{metric}={metrics[metric]} exceeded limit {thresholds[limit_key]}")
    next_stage = {
        "shadow": "canary_5",
        "canary_5": "canary_25",
        "canary_25": "full",
        "full": "complete",
    }[stage]
    return {
        "stage": stage,
        "decision": "EXPAND" if not breaches else "HALT",
        "next_stage": next_stage if not breaches else None,
        "breaches": breaches,
    }


def reconcile_reverse_changes(
    source_rows: list[dict[str, Any]],
    destination_rows: list[dict[str, Any]],
    key_field: str,
) -> dict[str, Any]:
    """Reconcile concurrent writes on source and destination before post-write rollback."""
    src = {str(r[key_field]): r for r in source_rows}
    dst = {str(r[key_field]): r for r in destination_rows}
    to_source: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    merged: dict[str, dict[str, Any]] = dict(src)

    for key, dst_row in sorted(dst.items()):
        src_row = src.get(key)
        if src_row is None:
            to_source.append(dst_row)
            merged[key] = dst_row
        elif src_row != dst_row:
            src_ts = str(src_row.get("updated_at", ""))
            dst_ts = str(dst_row.get("updated_at", ""))
            if src_ts and dst_ts and dst_ts > src_ts:
                to_source.append(dst_row)
                merged[key] = dst_row
            else:
                conflicts.append({"key": key, "source_updated_at": src_ts, "destination_updated_at": dst_ts})
    return {
        "reconciled": len(conflicts) == 0,
        "reverse_writes_needed": len(to_source),
        "reverse_writes": to_source,
        "conflicts": conflicts,
        "merged_rows": [merged[k] for k in sorted(merged)],
    }


def plan_recovery(state: dict[str, Any]) -> dict[str, Any]:
    """Choose the correct rollback path based on whether destination writes occurred."""
    if state.get("action") == "staging_cleanup":
        raise ValueError("Staging cleanup is never a production rollback")
    dest_writes = int(state.get("destination_writes", 0))
    if dest_writes == 0:
        return {
            "path": "pre_write_rollback",
            "can_restore_source": True,
            "steps": [
                "Route traffic back to source",
                "Lift write freeze on source",
                "Archive cutover attempt evidence",
            ],
        }
    reconciled = bool(state.get("reverse_sync_reconciled"))
    return {
        "path": "post_write_rollback",
        "can_restore_source": reconciled,
        "steps": [
            "Freeze writes on destination and source",
            "Capture delta written after first destination write",
            "Reconcile and apply reverse changes to source",
            "Verify bidirectional row/key parity",
            "Restore source traffic and unfreeze source",
        ],
        "blocked_reason": None if reconciled else "Reverse changes must be reconciled before restoring source traffic",
    }


def record_drill_evidence(outputs_root: Path, drill: dict[str, Any]) -> dict[str, Any]:
    """Persist signed cutover/rollback drill metrics and check RTO/RPO acceptance limits."""
    required = ("drill_id", "revision", "mode", "recovery_time_seconds", "rto_limit_seconds",
                "accepted_loss_rows", "measured_loss_rows", "signed_by")
    for field in required:
        if field not in drill or drill[field] in (None, ""):
            raise ValueError(f"Missing drill field: {field}")
    rto_ok = float(drill["recovery_time_seconds"]) <= float(drill["rto_limit_seconds"])
    rpo_ok = int(drill["measured_loss_rows"]) <= int(drill["accepted_loss_rows"])
    passed = rto_ok and rpo_ok and bool(drill.get("rollback_verified"))
    record = {
        "drill_id": str(drill["drill_id"]),
        "revision": str(drill["revision"]),
        "mode": str(drill["mode"]),
        "recovery_time_seconds": float(drill["recovery_time_seconds"]),
        "rto_limit_seconds": float(drill["rto_limit_seconds"]),
        "accepted_loss_rows": int(drill["accepted_loss_rows"]),
        "measured_loss_rows": int(drill["measured_loss_rows"]),
        "rto_met": rto_ok,
        "rpo_met": rpo_ok,
        "rollback_verified": bool(drill.get("rollback_verified")),
        "signed_by": str(drill["signed_by"]).strip(),
        "signed_at": _now(),
        "passed": passed,
    }
    record["evidence_sha256"] = hashlib.sha256(
        json.dumps(record, sort_keys=True).encode("utf-8")
    ).hexdigest()
    out_path = Path(outputs_root) / "cutover" / f"drill_{record['drill_id']}.json"
    _atomic_write(out_path, record)
    return {**record, "path": out_path.as_posix()}
