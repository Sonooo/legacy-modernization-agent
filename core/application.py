"""Application discovery and comparison with legacy capabilities."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from .fullstack import resources


def digest(data):
    return hashlib.sha256(data).hexdigest()


def application_root(config):
    value = config["output"].get("modernized_dir")
    if not value:
        raise ValueError("Specify output.modernized_dir")
    root = Path(value).resolve()
    outputs = Path(config["output"]["outputs_dir"]).resolve()
    if (root == Path.cwd() or root in Path.cwd().parents or root.is_relative_to(outputs)
            or outputs.is_relative_to(root)):
        raise ValueError("Keep the modern application separate from framework and output directories")
    legacy_config = config.get("legacy", {})
    for folder in legacy_config.get("source_paths", []) + legacy_config.get("db_script_paths", []):
        legacy = Path(folder).resolve()
        if root.is_relative_to(legacy) or legacy.is_relative_to(root):
            raise ValueError("Application and legacy source must be separate")
    return root


def application_files(root):
    """Only project inputs, never installed packages, local environment or build folders."""
    files = {}
    for side in ("backend", "frontend"):
        base = root / side
        if base.is_symlink():
            raise ValueError(f"Unexpected linked project {side}")
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in
                             {"dist", "node_modules", "coverage", "build"} and not (Path(folder) / d).is_symlink())
            for name in sorted(names):
                p = Path(folder) / name
                if (name.startswith(".") or p.is_symlink() or name.endswith(".tsbuildinfo")
                        or p.suffix in {".pem", ".key", ".pfx"}):
                    continue
                if p.parent == base and not (name in {"package.json", "package-lock.json", "next-env.d.ts"}
                        or name.startswith(("tsconfig", "next.config.", "postcss.config.", "tailwind.config."))
                        or ".test." in name):
                    continue
                files[p.relative_to(root).as_posix()] = p.read_bytes()
    return files


def hashes(files):
    return {name: digest(content) for name, content in files.items()}


def inspect(files):
    sources = {k: v.decode("utf-8") for k, v in files.items()
               if k.endswith((".ts", ".tsx", ".js", ".jsx")) and not k.endswith(".d.ts")}
    script = Path(__file__).with_name("application_ast.cjs")
    process = subprocess.run(["node", str(script)], input=json.dumps(sources),
                             capture_output=True, encoding="utf-8", timeout=90)
    if process.returncode:
        raise ValueError("Application analysis failed. Check Node and npm ci.")
    return json.loads(process.stdout)


def shape(path):
    return re.sub(r":\w+", ":param", path.rstrip("/"))


def compare(inventory, rules, workflows, aliases):
    capabilities = []
    for flow in workflows:
        t = flow["trigger"]
        name = t["method"] + " " + t["path"]
        target = aliases.get(name, t["path"])
        matches = [e for e in inventory["endpoints"] if e["method"] == t["method"]
                   and shape(e["path"]) == shape(target)]
        corrected = False
        if not matches:
            normalized = re.sub(r"(?<=[^/]):(?=\w)", "/:", target)
            matches = [e for e in inventory["endpoints"] if e["method"] == t["method"]
                       and shape(e["path"]) == shape(normalized)]
            corrected = bool(matches)
        clients = [c for c in inventory["clients"] if c["method"] == t["method"]
                   and shape(c["path"]) == shape(target)]
        ids = {flow["route_id"], *flow.get("mount_ids", [])}
        for step in flow["steps"]:
            ids.update(step["rule_ids"])
            ids.add(step["registration_id"])
        ids.update(c["rule_id"] for c in flow.get("clients", []))
        status = "missing" if not matches else "matched"
        if matches and (corrected or len(matches) != 1 or (flow.get("clients") and not clients)
                        or any(not step["resolved"] for step in flow["steps"])):
            status = "partial"
        capabilities.append({"kind": "api", "name": name, "status": status, "workflow": flow["id"],
                             "rule_ids": sorted(ids), "targets": matches, "clients": clients})
    for rule in rules:
        js = rule.get("javascript", {})
        if js.get("role") != "navigation" or not js.get("props", {}).get("path"):
            continue
        path = js["props"]["path"].strip("'\"")
        target = aliases.get("PAGE " + path, path)
        pages = [p for p in inventory["pages"] if shape(p["path"]) == shape(target)]
        segments = set(path.lower().split("/"))
        candidates = [v for v in inventory["views"] if v["symbol"].lower() in segments]
        if not pages and segments & {"signin", "signup"}:
            candidates.extend(c for c in inventory["components"]
                              if c["symbol"].lower().removesuffix("form") in segments)
        status = "matched" if len(pages) == 1 else "partial" if candidates else "missing"
        capabilities.append({"kind": "page", "name": "PAGE " + path, "rule_ids": [rule["id"]],
                             "status": status, "targets": pages or candidates})
    return capabilities


def specification(config, rules, workflows):
    app = config["application"]
    if app["mode"] not in {"generate", "adopt"}:
        raise ValueError("Choose generate or adopt")
    target = config.get("target", {})
    if not (target.get("backend", "").lower().startswith("nestjs")
            and target.get("frontend", "").lower().startswith("next")
            and "mongo" in target.get("database", "").lower()):
        raise ValueError("Application mode requires NestJS, Next.js and MongoDB targets")
    root = application_root(config)
    files = application_files(root)
    inventory = inspect(files)
    if app["mode"] == "adopt" and any(f"{side}/package.json" not in files for side in ("backend", "frontend")):
        raise ValueError("Adoption requires existing backend and frontend package.json files")
    selected = resources(app, rules)
    if app["mode"] == "generate" and not selected:
        raise ValueError("Select application.resources for generation")
    if app["mode"] == "adopt" and selected:
        raise ValueError("Use generate in a separate directory for new CRUD modules")
    return {"mode": app["mode"], "root": str(root), "resources": selected, "files": hashes(files),
            "inventory": inventory, "capabilities": compare(inventory, rules, workflows, app.get("aliases", {}))}


def client_source(inventory):
    """A separate API helper for adopters. Never edit existing imports or pages."""
    endpoints = sorted({e["method"] + " " + e["path"] for e in inventory["endpoints"]})
    if not endpoints:
        raise ValueError("No static NestJS endpoints detected")
    return """// Generated endpoint registry. Supply application-specific headers in init.
export const endpoints = """ + json.dumps(endpoints, indent=2) + """ as const;
export type Endpoint = typeof endpoints[number];
export function callEndpoint(origin: string, endpoint: Endpoint,
  params: Record<string, string>, init: RequestInit = {}) {
  const [method, route] = endpoint.split(' ');
  const path = route.replace(/:(\\w+)/g, (_, name: string) => {
    if (!Object.hasOwnProperty.call(params, name)) throw new Error('Missing parameter ' + name);
    return encodeURIComponent(params[name]);
  });
  return fetch(new URL(path, origin), { ...init, method });
}
"""
