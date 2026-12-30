"""Stage application changes, build both projects and preserve manual edits."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .application import application_files, application_root, client_source, compare, digest, hashes, inspect
from .fullstack import render
from .run_history import dump, save


def run_command(cwd, command):
    env = {**os.environ, "NEXT_TELEMETRY_DISABLED": "1", "CI": "1"}
    try:
        p = subprocess.run(command, cwd=cwd, env=env, encoding="utf-8", errors="replace",
                           capture_output=True, timeout=240)
        return {"passed": p.returncode == 0, "output": (p.stdout + p.stderr)[-2000:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"passed": False, "output": str(exc)}


def validate(files, offline=False):
    """Compile a disposable checkout, excluding local secrets and preexisting caches."""
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise ValueError("Install npm to validate both applications")
    results, locks = {}, {}
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for name, data in files.items():
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for side in ("backend", "frontend"):
            folder = Path(tmp) / side
            lock = folder / "package-lock.json"
            command = "ci" if lock.exists() else "install"
            install = run_command(folder, [npm, command, "--offline" if offline else "--prefer-offline",
                                           "--no-fund", "--no-audit", "--ignore-scripts"])
            results[side] = {"install": install}
            if not install["passed"]:
                continue
            if command == "install" and lock.is_file():
                locks[side + "/package-lock.json"] = lock.read_bytes()
            results[side]["build"] = run_command(folder, [npm, "run", "build"])
            scripts = json.loads((folder / "package.json").read_text(encoding="utf-8"))["scripts"]
            if results[side]["build"]["passed"] and "test" in scripts:
                results[side]["test"] = run_command(folder, [npm, "test"])
    return results, locks


def staging(root, files, proposals, previous):
    """Only replace a file if its bytes still match our last write."""
    staged, changes, conflicts = dict(files), {}, []
    for name, content in proposals.items():
        data = content.encode("utf-8")
        path = root / name
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            raise ValueError(f"Unsafe output path {name}")
        current = path.read_bytes() if path.is_file() else None
        prior = previous.get(name)
        if current is None:
            if prior:
                conflicts.append(name)
                continue
        elif prior != digest(current):
            if prior == digest(data) or current == data:
                staged[name] = current
                continue
            conflicts.append(name)
            continue
        if data != current:
            changes[name] = data
        staged[name] = data
    return staged, changes, conflicts


def check_projects(results):
    errors = []
    for side in ("backend", "frontend"):
        steps = results.get(side, {})
        for step in ("install", "build", "test"):
            if step == "test" and step not in steps:
                continue
            if not steps.get(step, {}).get("passed"):
                errors.append(f"{side} {step} failed")
                break
    return errors


def build_application(config, design, output):
    root = application_root(config)
    app = design["application"]
    state = output / "application-ownership.json"
    previous = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    if previous.get("root") != str(root):
        previous = {}
    owned = previous.get("owned", {})
    current = application_files(root)
    if hashes(current) != app["files"] or str(root) != app["root"]:
        raise ValueError("Application changed since design. Re-plan before building.")
    if app["mode"] == "generate":
        proposals = render(app["resources"])
    else:
        proposals = {"frontend/src/lib/modernization-api.ts": client_source(app["inventory"])}
    staged, changes, conflicts = staging(root, current, proposals, owned)
    results, errors = {}, []
    if conflicts:
        for name in conflicts:
            save(output / "proposals" / (name + ".proposed"), proposals[name])
        errors.append("Manual changes preserved. Review proposals for " + ", ".join(conflicts))
    else:
        results, locks = validate(staged, config["application"].get("offline", False))
        errors = check_projects(results)
        if not errors:
            if hashes(application_files(root)) != app["files"]:
                raise ValueError("Application changed during validation")
            if app["mode"] == "generate":
                changes.update(locks)
            for name in changes:
                path = root / name
                if path.exists() and owned.get(name) != digest(path.read_bytes()):
                    raise ValueError(f"Concurrent edit preserved: {name}")
            for name, data in changes.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists():
                    temp = path.with_name(path.name + ".modernizing")
                    with temp.open("xb") as handle:
                        handle.write(data)
                    os.replace(temp, path)
                else:
                    with path.open("xb") as handle:
                        handle.write(data)
                owned[name] = digest(data)
            dump(state, {"root": str(root), "owned": owned})
    final = application_files(root)
    inventory = inspect(final)
    rules = [{"id": m["rule_id"], **m["logic"]} for m in design["rule_mappings"]]
    capabilities = compare(inventory, rules, design["workflows"], config["application"].get("aliases", {}))
    report = {"mode": app["mode"], "root": str(root), "files": hashes(final),
              "changes": sorted(changes) if not errors else [], "conflicts": conflicts,
              "inventory": inventory, "capabilities": capabilities, "projects": results,
              "errors": errors, "resources": app["resources"]}
    dump(output / "modernization-manifest.json", report)
    return report
