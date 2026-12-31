"""Modernization workspace dashboard (read-only by default; P16 ops optional)."""

import argparse
import hashlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import time
import sys
from urllib.parse import parse_qs, urlsplit
import webbrowser

if __package__:
    from .operations import OperationsController
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from operations import OperationsController


STAGES = {
    "inventory": "Source inventory", "rules": "Business rules", "docs": "Documentation",
    "design": "Target architecture", "plan": "Migration plan", "approval": "Client approval",
    "build": "Build and tests", "parity": "Behavioral parity", "coverage": "Release checks",
}
RUN = re.compile("[a-f0-9]{32}")
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


def read(root, file):
    try:
        if file.resolve().is_relative_to(root) and file.is_file():
            data = json.loads(file.read_bytes())
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def count(value):
    return value if type(value) is int and value >= 0 else None


def entries(root, folder):
    if folder.resolve().is_relative_to(root) and folder.is_dir():
        return [p for p in folder.iterdir() if not p.is_symlink() and RUN.fullmatch(p.stem)]
    return []


def migrations(root):
    result = []
    for file in entries(root, root / "data/runs"):
        if file.suffix != ".json":
            continue
        data = read(root, file)
        if data.get("id") != file.stem:
            continue
        counts = data.get("counts", {})
        metrics = data.get("metrics") or {}
        result.append({
            "id": file.stem, "updated": data.get("updated"), "status": data.get("status"),
            "phase": data.get("phase"), "batches": count(data.get("batches")),
            "loaded": sum(count(v) or 0 for v in counts.values()) if isinstance(counts, dict) else None,
            "verified": len(data.get("reconciled") or []),
            "total": count(data.get("expectedDocuments")),
            "throughput": metrics.get("eventsPerSec") if isinstance(metrics, dict) else None,
            "lagMs": metrics.get("lagMs") if isinstance(metrics, dict) else None,
            "lastPosition": data.get("lastPosition") or data.get("scn"),
            "paused": bool(data.get("paused")),
            "pauseReason": data.get("pauseReason"),
            "failure": data.get("failure"),
        })
    return sorted(result, key=lambda item: str(item["updated"]), reverse=True)


def review_items(root, query="", status=""):
    rules = read(root, root / "rules/rules.json").get("rules", [])
    questions = read(root, root / "rules/business_questions.json").get("questions", [])
    needle = query.strip().lower()
    st = status.strip().lower()
    out_rules = []
    for r in rules if isinstance(rules, list) else []:
        if not isinstance(r, dict):
            continue
        rstatus = str(r.get("review_status") or r.get("coverage_status") or "pending").lower()
        if st and rstatus != st:
            continue
        hay = " ".join([str(r.get("id", "")), str(r.get("type", "")), str(r.get("description", "")),
                        str((r.get("provenance") or {}).get("source_path", ""))]).lower()
        if needle and needle not in hay:
            continue
        out_rules.append({
            "id": str(r.get("id", "")), "type": str(r.get("type", "")),
            "source": str((r.get("provenance") or {}).get("source_path", "")),
            "line": (r.get("provenance") or {}).get("line_start"),
            "status": rstatus, "modern": str(r.get("modern_equivalent") or ""),
        })
    out_q = [
        {"id": str(q.get("id", "")), "status": str(q.get("status", "open")),
         "question": str(q.get("question", ""))}
        for q in (questions if isinstance(questions, list) else [])
        if isinstance(q, dict) and (not needle or needle in str(q.get("question", "")).lower())
    ]
    return {"rules": out_rules[:100], "questions": out_q[:100]}


def snapshot(config, selected="", ops_enabled=False):
    if selected and not RUN.fullmatch(selected):
        raise ValueError("Invalid run")
    raw = config.read_bytes()
    settings = json.loads(raw)
    root = Path(settings.get("output", {}).get("outputs_dir", "outputs")).resolve()
    owner = root / ".modernize.json"
    if owner.exists():
        identity = read(root, owner)
        if (Path(identity.get("config", "")) != config or
                Path(identity.get("project", "")) != Path.cwd()):
            raise ValueError("Different workspace")
    digest = hashlib.sha256(raw).hexdigest()
    history = []
    for folder in entries(root, root / "runs"):
        if not folder.is_dir() or not RUN.fullmatch(folder.name):
            continue
        item = read(root, folder / "manifest.json")
        if item.get("run_id") == folder.name:
            history.append({"id": folder.name, "started": item.get("started_at"),
                            "status": item.get("status"), "current": item.get("config_sha256") == digest})
    history.sort(key=lambda item: str(item["started"]), reverse=True)
    active = selected or (history[0]["id"] if history else "")
    if active and not any(item["id"] == active for item in history):
        raise ValueError("Unknown run")
    base = root / "runs" / active if active else root
    manifest = read(root, base / "manifest.json") if active else {}
    stages = []
    for key, label in STAGES.items():
        info = manifest.get("stages", {}).get(key, {})
        stages.append({"name": label, "status": info.get("status", "pending"),
                       "start": info.get("started_at"), "end": info.get("finished_at")})
    done = sum(s["status"] in ("passed", "reused") for s in stages)
    coverage = read(root, base / "reports/coverage_all.json")
    parity = read(root, base / "reports/parity.json")
    rules = read(root, base / "rules/rules.json")
    questions = read(root, base / "rules/business_questions.json")
    checks = [{"id": str(c.get("id", ""))[:20], "name": str(c.get("name", ""))[:150],
               "passed": c.get("passed") is True} for c in coverage.get("checks", []) if isinstance(c, dict)]
    available = bool(rules or coverage or parity)
    data = migrations(root)
    return {
        "project": settings.get("project", {}).get("name") or Path.cwd().name,
        "status": manifest.get("status") or ("REPORTS" if available else "EMPTY"),
        "history": history, "active": active, "stages": stages, "done": done,
        "percent": round(done * 100 / len(stages)) if active or not available else None,
        "rules": count(rules.get("total_rules", coverage.get("total_rules"))),
        "open": sum(q.get("status") == "open" for q in questions["questions"])
        if isinstance(questions.get("questions"), list) else count(coverage.get("open_questions")),
        "matched": count(parity.get("matching")), "cases": count(parity.get("scenarios_compared")),
        "checks": checks, "migrations": data, "operationsEnabled": bool(ops_enabled),
    }


def serve(config, port, operations: OperationsController | None = None):
    def outputs_root():
        settings = json.loads(config.read_bytes())
        return Path(settings.get("output", {}).get("outputs_dir", "outputs")).resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _valid_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def _cookie_sid(self):
            raw = self.headers.get("Cookie", "")
            if not raw:
                return None
            cookie = SimpleCookie()
            cookie.load(raw)
            morsel = cookie.get("modernize_session")
            return morsel.value if morsel else None

        def _send_json(self, status, payload, extra_headers=None):
            content = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra_headers or []):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if not self._valid_host():
                return self.send_error(403)
            url = urlsplit(self.path)
            qs = parse_qs(url.query)
            if url.path == "/api/status":
                try:
                    data = snapshot(config, qs.get("run", [""])[0], ops_enabled=operations is not None)
                    return self._send_json(200, data)
                except (OSError, ValueError, AttributeError, TypeError):
                    return self.send_error(400, "Workspace or run unavailable")
            if url.path == "/api/review":
                try:
                    root = outputs_root()
                    return self._send_json(200, review_items(root, qs.get("q", [""])[0], qs.get("status", [""])[0]))
                except (OSError, ValueError):
                    return self.send_error(400, "Review unavailable")
            if url.path == "/api/auth/me":
                sess = operations.session(self._cookie_sid()) if operations else None
                if not sess:
                    return self._send_json(200, {"authenticated": False, "operationsEnabled": operations is not None})
                return self._send_json(200, {
                    "authenticated": True, "operationsEnabled": True,
                    "user": {"name": sess["name"], "role": sess["role"]}, "csrf": sess["csrf"],
                })
            if url.path == "/api/events":
                try:
                    limit = max(1, min(10, int(qs.get("limit", ["1"])[0])))
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    for idx in range(limit):
                        data = snapshot(config, qs.get("run", [""])[0], ops_enabled=operations is not None)
                        self.wfile.write(f"event: snapshot\ndata: {json.dumps(data)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        if idx + 1 < limit:
                            time.sleep(0.25)
                    return
                except (OSError, ValueError, BrokenPipeError, ConnectionResetError):
                    return
            job_match = re.fullmatch(r"/api/jobs/([a-f0-9]{32})(?:/(failures|export))?", url.path)
            if job_match:
                if operations is None:
                    return self.send_error(403, "Operations disabled")
                run_id, sub = job_match.groups()
                try:
                    if sub == "failures":
                        return self._send_json(200, operations.job_failures(
                            run_id, phase=qs.get("phase", [""])[0], reason=qs.get("reason", [""])[0]))
                    if sub == "export":
                        data = operations.export_evidence(run_id)
                        return self._send_json(200, data, [
                            ("Content-Disposition", f'attachment; filename="job-{run_id[:10]}-evidence.json"')
                        ])
                    return self._send_json(200, operations.job_detail(run_id))
                except FileNotFoundError:
                    return self.send_error(404)
                except ValueError:
                    return self.send_error(400)
            if url.path in STATIC:
                name, mime = STATIC[url.path]
                content = Path(__file__).with_name(name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(content)
                return
            return self.send_error(404)

        def do_POST(self):
            if not self._valid_host():
                return self.send_error(403)
            if operations is None:
                return self.send_error(403, "Read-only dashboard")
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            if length > 65536:
                return self.send_error(413)
            raw_body = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw_body or b"{}")
            except ValueError:
                return self._send_json(400, {"error": "Invalid JSON body"})
            if url.path == "/api/auth/login":
                res = operations.login(str(body.get("token", "")))
                if not res:
                    return self._send_json(401, {"error": "Invalid operator credentials"})
                cookie = f"modernize_session={res['session_id']}; HttpOnly; SameSite=Strict; Path=/"
                return self._send_json(200, {"user": res["user"], "csrf": res["csrf"],
                                             "expires_in": res["expires_in"]}, [("Set-Cookie", cookie)])
            if url.path == "/api/auth/logout":
                operations.logout(self._cookie_sid())
                return self._send_json(200, {"ok": True},
                                       [("Set-Cookie", "modernize_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")])
            cmd_match = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/(pause|resume|retry)", url.path)
            if cmd_match:
                sess = operations.session(self._cookie_sid())
                if not sess:
                    return self._send_json(401, {"error": "Authentication required or session expired"})
                run_id, action = cmd_match.groups()
                status, payload = operations.execute_command(
                    run_id, action, session=sess,
                    csrf_token=self.headers.get("X-CSRF-Token"),
                    idempotency_key=self.headers.get("Idempotency-Key"),
                )
                return self._send_json(status, payload)
            return self.send_error(404)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--enable-operations", action="store_true",
                        help="Enable authenticated operator write actions (pause/resume/retry)")
    args = parser.parse_args()
    import os
    if args.project:
        os.chdir(args.project)
    elif not args.config:
        for folder in (Path.cwd(), *Path.cwd().parents):
            if (folder / "project.config.json").is_file():
                os.chdir(folder)
                break
            if (folder / ".git").exists():
                break
    config = (args.config or Path("project.config.json")).resolve()
    try:
        snapshot(config)
        settings = json.loads(config.read_bytes())
        root = Path(settings.get("output", {}).get("outputs_dir", "outputs")).resolve()
        ops = OperationsController.from_env(settings, root) if args.enable_operations else None
        server = serve(config, args.port, operations=ops)
    except (ValueError, OSError, TypeError, AttributeError, OverflowError):
        parser.error("Check the project configuration, workspace ownership and port.")
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print("Modernize dashboard", url, flush=True)
        if not args.no_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
