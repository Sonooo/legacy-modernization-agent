"""Authenticated operator controls and redacted telemetry for P16 dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable
import uuid

RUN_RE = re.compile(r"^[a-f0-9]{32}$")
SENSITIVE_KEY_RE = re.compile(
    r"token|password|secret|authorization|cookie|uri|dsn|connection|credential|api[_-]?key|rows|samples",
    re.IGNORECASE,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def redact(value: Any) -> Any:
    """Recursively strip secrets, URIs and raw row samples before returning/exporting."""
    if isinstance(value, dict):
        return {
            k: "[redacted]" if SENSITIVE_KEY_RE.search(str(k)) else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and re.search(r"://[^/\s]*@", value):
        return "[redacted]"
    return value


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class OperationsController:
    """Manages operator auth, sessions, idempotency, workspace locks and job telemetry."""

    def __init__(
        self,
        outputs_root: Path,
        *,
        tokens: list[dict[str, str]] | None = None,
        session_ttl_seconds: int = 1800,
        on_action: Callable[[str, str, dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> None:
        self.outputs_root = Path(outputs_root).resolve()
        self.session_ttl_seconds = session_ttl_seconds
        self.on_action = on_action
        self._lock = threading.Lock()
        self._tokens = [
            {"hash": _sha(entry["token"]), "role": entry["role"], "name": entry["name"]}
            for entry in (tokens or [])
            if entry.get("token") and entry.get("role") in ("viewer", "operator", "admin") and entry.get("name")
        ]
        self._sessions: dict[str, dict[str, Any]] = {}
        self._idempotency: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.audit_path = self.outputs_root / "data/operator_audit.jsonl"
        self.lock_path = self.outputs_root / ".modernize.lock"

    @classmethod
    def from_env(cls, config: dict[str, Any], outputs_root: Path) -> "OperationsController":
        ops_cfg = config.get("operations", {})
        env_name = ops_cfg.get("tokens_env", "MODERNIZE_OPERATOR_TOKENS")
        raw = os.environ.get(env_name, "").strip()
        tokens: list[dict[str, str]] = []
        if raw:
            if raw.startswith("["):
                tokens = json.loads(raw)
            else:
                for entry in raw.split(","):
                    parts = [p.strip() for p in entry.split(":")]
                    if len(parts) == 3:
                        tokens.append({"token": parts[0], "role": parts[1], "name": parts[2]})
        ttl = int(ops_cfg.get("session_ttl_seconds", 1800))
        return cls(outputs_root, tokens=tokens, session_ttl_seconds=ttl)

    def login(self, presented_token: str) -> dict[str, Any] | None:
        if not isinstance(presented_token, str) or not presented_token:
            return None
        digest = _sha(presented_token)
        matched = None
        for entry in self._tokens:
            if hmac.compare_digest(entry["hash"], digest):
                matched = entry
                break
        if matched is None:
            return None
        raw_sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        now_ts = time.time()
        with self._lock:
            self._sessions[_sha(raw_sid)] = {
                "name": matched["name"],
                "role": matched["role"],
                "csrf": csrf,
                "expires_at": now_ts + self.session_ttl_seconds,
            }
        return {
            "session_id": raw_sid,
            "csrf": csrf,
            "user": {"name": matched["name"], "role": matched["role"]},
            "expires_in": self.session_ttl_seconds,
        }

    def session(self, raw_sid: str | None) -> dict[str, Any] | None:
        if not raw_sid:
            return None
        key = _sha(raw_sid)
        with self._lock:
            info = self._sessions.get(key)
            if not info:
                return None
            if info["expires_at"] <= time.time():
                self._sessions.pop(key, None)
                return None
            return dict(info)

    def logout(self, raw_sid: str | None) -> None:
        if not raw_sid:
            return
        with self._lock:
            self._sessions.pop(_sha(raw_sid), None)

    def _job_path(self, run_id: str) -> Path:
        if not RUN_RE.fullmatch(run_id):
            raise ValueError("Invalid job ID")
        path = self.outputs_root / "data/runs" / f"{run_id}.json"
        if not path.resolve().is_relative_to(self.outputs_root) or not path.is_file():
            raise FileNotFoundError("Job not found")
        return path

    def job_detail(self, run_id: str) -> dict[str, Any]:
        raw = json.loads(self._job_path(run_id).read_text(encoding="utf-8"))
        metrics = raw.get("metrics") or {}
        counts = raw.get("counts") or {}
        return redact({
            "id": raw.get("id"),
            "status": raw.get("status"),
            "phase": raw.get("phase"),
            "updated": raw.get("updated"),
            "loaded": sum(v for v in counts.values() if type(v) is int and v >= 0) if isinstance(counts, dict) else 0,
            "counts": counts,
            "total": raw.get("expectedDocuments"),
            "batches": raw.get("batches"),
            "verified": len(raw.get("reconciled") or []),
            "reconciled": raw.get("reconciled") or [],
            "throughput": metrics.get("eventsPerSec"),
            "lagMs": metrics.get("lagMs"),
            "retries": metrics.get("retries"),
            "lastPosition": raw.get("lastPosition") or raw.get("scn"),
            "paused": bool(raw.get("paused")),
            "pauseReason": raw.get("pauseReason"),
            "resnapshotRequired": bool(raw.get("resnapshotRequired")),
            "failure": raw.get("failure"),
            "failures": raw.get("failures") or [],
            "events": raw.get("events") or [],
        })

    def job_failures(self, run_id: str, *, phase: str = "", reason: str = "") -> dict[str, Any]:
        detail = self.job_detail(run_id)
        entries = list(detail.get("failures") or [])
        if detail.get("failure") and not entries:
            entries.append({"phase": detail["failure"], "reason": detail.get("pauseReason") or "failed",
                            "at": detail.get("updated")})
        p = phase.strip().lower()
        r = reason.strip().lower()
        filtered = [
            item for item in entries
            if (not p or p in str(item.get("phase", "")).lower())
            and (not r or r in str(item.get("reason", "")).lower())
        ]
        return {"id": run_id, "total": len(filtered), "failures": redact(filtered)}

    def export_evidence(self, run_id: str) -> dict[str, Any]:
        return {
            "exported_at": _now(),
            "redacted": True,
            "job": self.job_detail(run_id),
        }

    def _audit(self, entry: dict[str, Any]) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now(), **redact(entry)}, sort_keys=True) + "\n")

    def execute_command(
        self,
        run_id: str,
        action: str,
        *,
        session: dict[str, Any],
        csrf_token: str | None,
        idempotency_key: str | None,
    ) -> tuple[int, dict[str, Any]]:
        if session.get("role") not in ("operator", "admin"):
            return 403, {"error": "Operator or admin role required"}
        if not csrf_token or not hmac.compare_digest(session["csrf"], csrf_token):
            return 403, {"error": "Invalid CSRF token"}
        if action not in ("pause", "resume", "retry"):
            return 400, {"error": "Unsupported action"}
        if not idempotency_key or not idempotency_key.strip():
            return 400, {"error": "Idempotency-Key header is required"}
        idem = (run_id, action, idempotency_key.strip())
        with self._lock:
            cached = self._idempotency.get(idem)
            if cached is not None:
                return 200, {**cached, "duplicate": True}

        # Acquire exclusive workspace lock file (matches bin/workspace.cjs convention).
        self.outputs_root.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return 409, {"error": "Workspace busy"}

        try:
            os.write(fd, json.dumps({"pid": os.getpid(), "started": _now()}).encode("utf-8"))
            os.close(fd)
            fd = -1
            path = self._job_path(run_id)
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("status") == "ROLLED_BACK":
                return 409, {"error": "Cannot operate on a rolled-back run"}

            patch: dict[str, Any] = {}
            if self.on_action is not None:
                patch = self.on_action(run_id, action, record) or {}
            elif action == "pause":
                patch = {"status": "PAUSED", "paused": True, "pauseReason": "operator_requested"}
            elif action in ("resume", "retry"):
                patch = {"status": "RUNNING", "paused": False, "pauseReason": None, "failure": None}

            events = list(record.get("events") or [])
            events.append({"action": action, "by": session["name"], "role": session["role"], "at": _now(),
                           "idempotencyKey": idempotency_key.strip()})
            record.update(patch)
            record["events"] = events
            record["updated"] = _now()
            _atomic_write(path, record)
            self._audit({"action": action, "run_id": run_id, "actor": session["name"],
                         "role": session["role"], "idempotency_key": idempotency_key.strip(),
                         "status": record.get("status")})
            result = {"id": run_id, "action": action, "status": record.get("status"),
                      "paused": bool(record.get("paused")), "duplicate": False,
                      "lastPosition": record.get("lastPosition") or record.get("scn")}
            with self._lock:
                self._idempotency[idem] = result
            return 200, result
        except FileNotFoundError:
            return 404, {"error": "Job not found"}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        finally:
            if fd != -1:
                os.close(fd)
            try:
                self.lock_path.unlink()
            except OSError:
                pass
