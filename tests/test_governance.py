"""Regression tests for P18 enterprise distribution, signing, SBOM and governance."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from core.governance import (
    apply_retention_policy,
    build_governance_inventory,
    export_redacted_audit,
    generate_checksums,
    least_privilege_check,
    resolve_secret,
    sign_manifest,
    verify_manifest_signature,
    verify_offline_upgrade_downgrade,
)

ROOT = Path(__file__).resolve().parents[1]


def test_signing_checksums_sbom_and_offline_audit(tmp_path):
    art = tmp_path / "pkg.whl"
    art.write_bytes(b"synthetic-wheel-bytes")
    checksums = generate_checksums([art])
    assert "pkg.whl" in checksums
    key = "offline-test-signing-key-2026"
    manifest = {"version": "0.1.0", "checksums": checksums}
    sig = sign_manifest(manifest, key)
    assert verify_manifest_signature(manifest, sig, key) is True
    assert verify_manifest_signature({**manifest, "version": "9.9.9"}, sig, key) is False

    sbom = build_governance_inventory(ROOT)
    assert sbom["npm_locked_count"] > 0
    assert any(d["name"] == "mongodb" for d in sbom["npm_direct"])
    assert isinstance(sbom["license_summary"], dict)

    # Managed secrets never allow workspace-internal files or echo values
    secret_file = tmp_path / "outside.secret"
    secret_file.write_text("top-secret-value\n", encoding="utf-8")
    assert resolve_secret("env://DEMO_KEY", env={"DEMO_KEY": "abc"}) == "abc"
    assert resolve_secret(f"file://{secret_file}", workspace_root=tmp_path / "ws") == "top-secret-value"
    assert resolve_secret("vault://prod/db", vault_provider=lambda p: f"val-{p}") == "val-prod/db"
    with pytest.raises(ValueError):
        resolve_secret(f"file://{secret_file}", workspace_root=tmp_path)
    with pytest.raises(KeyError) as exc:
        resolve_secret("env://MISSING_SECRET_XYZ", env={})
    assert "MISSING_SECRET_XYZ" not in str(exc.value)

    # Least privilege validation
    assert least_privilege_check({"purpose": "discovery", "grants": ["SELECT"]})["passed"] is True
    assert least_privilege_check({"purpose": "discovery", "grants": ["SELECT", "DELETE"]})["passed"] is False
    assert least_privilege_check({"purpose": "staging", "grants": ["ALL"], "dedicated_schema": False})["passed"] is False


def test_retention_redacted_audit_and_offline_upgrade_downgrade(tmp_path):
    out = tmp_path / "outputs"
    (out / "rules").mkdir(parents=True)
    (out / "plan").mkdir(parents=True)
    (out / "data").mkdir(parents=True)
    (out / "rules/rules.json").write_text('{"rules":[{"id":"R1","manual_note":"keep"}]}', encoding="utf-8")
    (out / "plan/client_approval.json").write_text('{"status":"approved"}', encoding="utf-8")
    (out / "data/operator_audit.jsonl").write_text(
        json.dumps({"actor": "ops", "uri": "postgres://u:secret@db/prod", "action": "resume"}) + "\n",
        encoding="utf-8",
    )

    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    for i, (status, age_days, pinned) in enumerate([
        ("BLOCK", 90, False),
        ("RELEASE", 90, False),
        ("BLOCK", 90, True),
        ("BLOCK", 5, False),
    ], start=1):
        rid = str(i) * 32
        d = out / "runs" / rid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({
            "run_id": rid, "status": status, "pinned": pinned,
            "started_at": (now - timedelta(days=age_days)).isoformat(),
            "token": "never-leak",
        }), encoding="utf-8")

    # Retention removes only expired, unpinned, non-RELEASE run ("1"*32)
    ret = apply_retention_policy(out, keep_days=30, keep_latest=1, preserve_release=True, now=now)
    assert "1" * 32 in ret["removed"]
    assert "2" * 32 in ret["kept"]
    assert "3" * 32 in ret["kept"]
    assert "4" * 32 in ret["kept"]

    # Redacted audit export strips tokens and URIs
    bundle_path = tmp_path / "audit.json"
    exported = export_redacted_audit(out, bundle_path)
    text = bundle_path.read_text(encoding="utf-8")
    assert exported["runs"] == 3
    assert "never-leak" not in text
    assert "secret@db" not in text

    # Offline upgrade & downgrade preserve all historical evidence & manual edits
    upgrade = verify_offline_upgrade_downgrade(out, from_version="0.1.0", to_version="0.2.0")
    assert upgrade["passed"] is True
    assert upgrade["evidence_preserved"] is True
    assert upgrade["files_verified"] == 5
