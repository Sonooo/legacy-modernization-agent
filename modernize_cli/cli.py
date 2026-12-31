"""Unified `modernize` CLI for Python/pip installs matching the npm CLI feature set.

Pure-Python engine commands run natively via the current interpreter.
Node-backed commands (`scan`, `init`, `data`, `workspace`, `config`, `history`)
delegate to the bundled `bin/modernize.cjs` when Node.js is available, with
native Python fallbacks for `init --example`, `init --defaults`, `status`,
`doctor`, and `setup`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys

from . import __version__

USAGE = f"""modernize {__version__} (Python CLI)  |  Run from your project directory

  scan [dir] [--json]  Inspect source technologies without writing files
  init                 Guided setup in a terminal (starter config when piped)
  init --wizard        Force guided setup, including scripted answers
  init --example       Create the order demo in an empty directory
  init --defaults      Write a starter COBOL configuration without prompts
  data --help          Check connections, discover schemas, profile, plan or stage migrations
  dashboard            Open the local progress dashboard [--port PORT] [--no-open] [--enable-operations]
  workspace            Show project, configuration and output locations
  config show|check    Inspect or validate project settings
  config set KEY VALUE Update a supported setting without overwriting other keys
  history [ID] [--json] Browse previous attempts and stage outcomes
  setup [--node-deps|--browser] Prepare optional Node DB/AST dependencies or Chromium
  doctor               Check Python, bundled engine files, Node.js and optional dependencies
  run                  Plan, pause for review, then build and validate
  resume [RUN_ID]      Recheck inputs and reuse verified stages
  verify RUN_ID        Verify archived evidence
  audit                Inspect a configured application
  parity               Compare scenarios against a build
  validate             Evaluate coverage and release checks
  review ...           Guided business review (list, show, answer, map, deprecate, approve)
  governance ...       SBOM, manifest signing, verification, redacted audit export & retention
  status               Show the latest release decision

Use --project DIR to select a workspace, or --config FILE for a custom profile.
Use modernize run --help for lifecycle flags. Exit 2 means approval pending on a valid run."""

PY_SCRIPTS = {
    "run": "run_lifecycle.py",
    "resume": "run_lifecycle.py",
    "verify": "run_lifecycle.py",
    "audit": "application.py",
    "parity": "parity_runner.py",
    "validate": "coverage_gate.py",
    "review": "business_review.py",
    "governance": "governance.py",
}
NODE_COMMANDS = {"scan", "init", "data", "workspace", "config", "history"}
NODE_DEPS_HOME = Path.home() / ".modernize" / "node"


def runtime_root() -> Path:
    """Locate the packaged runtime inside the wheel, or fall back to a source checkout."""
    bundled = Path(__file__).resolve().parent / "runtime"
    if (bundled / "scripts" / "run_lifecycle.py").is_file():
        return bundled
    repo = Path(__file__).resolve().parents[1]
    if (repo / "scripts" / "run_lifecycle.py").is_file():
        return repo
    raise FileNotFoundError("Packaged Modernize engine files were not found.")


def _option_value(args: list[str], flag: str) -> str | None:
    for idx, item in enumerate(args):
        if item == flag and idx + 1 < len(args):
            return args[idx + 1]
        if item.startswith(flag + "="):
            return item.split("=", 1)[1]
    return None


def _discover_config(args: list[str]) -> Path | None:
    explicit = _option_value(args, "--config")
    if explicit:
        return Path(explicit).resolve()
    cwd = Path.cwd()
    for folder in (cwd, *cwd.parents):
        candidate = folder / "project.config.json"
        if candidate.is_file():
            return candidate.resolve()
        if (folder / ".git").exists():
            break
    return None


def _node_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHON", sys.executable)
    paths: list[str] = []
    for candidate in (root / "node_modules", NODE_DEPS_HOME / "node_modules"):
        if candidate.is_dir():
            paths.append(str(candidate))
    if paths:
        existing = env.get("NODE_PATH")
        env["NODE_PATH"] = os.pathsep.join([*paths, *([existing] if existing else [])])
    return env


def _py_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _find_node() -> str | None:
    return shutil.which("node")


def _find_npm() -> str | None:
    return shutil.which("npm")


def _run_node_cli(root: Path, argv: list[str]) -> int:
    node = _find_node()
    if not node:
        print(
            "modernize: Node.js is required for this command. "
            "Install Node.js 24+ (or use pure-Python commands: run, resume, verify, audit, "
            "parity, validate, review, governance, dashboard, status, init --example, doctor).",
            file=sys.stderr,
        )
        return 1
    script = root / "bin" / "modernize.cjs"
    if not script.is_file():
        print(f"modernize: missing bundled CLI script: {script}", file=sys.stderr)
        return 1
    res = subprocess.run([node, str(script), *argv], env=_node_env(root))
    return res.returncode


def _init_fallback(root: Path, args: list[str]) -> int:
    if args not in (["--example"], ["--defaults"]):
        return _run_node_cli(root, ["init", *args])
    demo = args == ["--example"]
    config = {
        "legacy": {
            "language": "COBOL",
            "source_paths": ["./examples" if demo else "./legacy"],
            "db_script_paths": ["./examples/db"] if demo else [],
            "sensitive_data_paths": [],
            "encoding": "utf-8",
        },
        "target": {"backend": "NestJS"},
        "parity": {"fixtures": "./tests/fixtures"},
        "output": {"outputs_dir": "./outputs"},
    }
    if demo:
        files = [
            "examples/ORDER-VALIDATION.cbl",
            "examples/db/VALIDATE_ORDER.sql",
            "tests/fixtures/order_validation.json",
        ]
        top_names = ["project.config.json", *sorted({f.split("/")[0] for f in files})]
    else:
        files = []
        top_names = ["project.config.json"]
    for name in top_names:
        if Path(name).exists():
            print(f"modernize: Already exists: {name}. Use a fresh directory.", file=sys.stderr)
            return 1
    for name in files:
        dest = Path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, dest)
    Path("project.config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    hint = "" if demo else "Edit paths, language and target. "
    print(f"Created project.config.json. {hint}Next: modernize run")
    return 0


def _status(args: list[str]) -> int:
    cfg = _discover_config(args)
    if not cfg or not cfg.is_file():
        print("modernize: No project.config.json found. Run modernize init --example first.", file=sys.stderr)
        return 1
    settings = json.loads(cfg.read_text(encoding="utf-8"))
    outputs = Path(settings.get("output", {}).get("outputs_dir", "outputs")).resolve()
    report_path = outputs / "reports" / "release.json"
    if not report_path.is_file():
        print("modernize: No release report. Start with modernize run.", file=sys.stderr)
        return 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    import hashlib
    cfg_hash = hashlib.sha256(cfg.read_bytes()).hexdigest()
    note = "" if report.get("config_sha256") == cfg_hash else "(previous config)"
    print(report.get("decision"), report_path, note)
    return 0


def _setup_or_doctor(root: Path, cmd: str, args: list[str]) -> int:
    want_node_deps = cmd == "setup" and "--node-deps" in args
    want_browser = cmd == "setup" and "--browser" in args
    unknown = [a for a in args if a not in ("--node-deps", "--browser")]
    if unknown or (cmd == "doctor" and args):
        print("Usage: modernize doctor | setup [--node-deps] [--browser]", file=sys.stderr)
        return 1

    print(f"modernize {__version__} (Python CLI)")
    print("Python", sys.version.split()[0], f"(ssl={ssl.OPENSSL_VERSION}, sqlite={sqlite3.sqlite_version})")
    print("Engine root", root)
    node = _find_node()
    if node:
        ver = subprocess.run([node, "-v"], capture_output=True, text=True).stdout.strip()
        print("Node", ver)
    else:
        print("Node: not found (optional; needed for JS AST, DB drivers, scan/wizard/data)")

    pkg_file = root / "package.json"
    lock_file = root / "package-lock.json"
    deps: dict[str, str] = json.loads(pkg_file.read_text(encoding="utf-8")).get("dependencies", {}) if pkg_file.is_file() else {}

    if want_node_deps:
        npm = _find_npm()
        if not node or not npm:
            print("modernize: Node.js and npm are required for setup --node-deps.", file=sys.stderr)
            return 1
        NODE_DEPS_HOME.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pkg_file, NODE_DEPS_HOME / "package.json")
        if lock_file.is_file():
            shutil.copy2(lock_file, NODE_DEPS_HOME / "package-lock.json")
        print(f"Installing pinned Node dependencies into {NODE_DEPS_HOME} ...")
        res = subprocess.run(
            [npm, "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=str(NODE_DEPS_HOME),
        )
        if res.returncode != 0:
            return res.returncode

    if want_browser:
        if not node:
            print("modernize: Node.js is required for setup --browser.", file=sys.stderr)
            return 1
        code = (
            "const path=require('node:path');"
            "const cli=path.join(path.dirname(require.resolve('playwright-core/package.json')),'cli.js');"
            "require('node:child_process').execFileSync(process.execPath,[cli,'install','chromium'],{stdio:'inherit'});"
        )
        res = subprocess.run([node, "-e", code], env=_node_env(root))
        if res.returncode != 0:
            return res.returncode

    search_roots = [root / "node_modules", NODE_DEPS_HOME / "node_modules"]
    for dep, expected in deps.items():
        found = next((base / dep / "package.json" for base in search_roots if (base / dep / "package.json").is_file()), None)
        if found:
            actual = json.loads(found.read_text(encoding="utf-8")).get("version")
            print(dep, actual if actual == expected else f"{actual} (expected {expected})")
        else:
            print(f"{dep}: not installed (optional; run `modernize setup --node-deps` for DB/AST/E2E features)")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    project = _option_value(raw, "--project")
    if project:
        os.chdir(project)

    if not raw or raw[0] in ("help", "--help", "-h"):
        print(USAGE)
        return 0
    if raw[0] == "--version":
        print(__version__)
        return 0

    cmd, args = raw[0], raw[1:]
    root = runtime_root()

    if cmd == "dashboard":
        from modernize_dashboard.server import main as dashboard_main
        old_argv = sys.argv
        try:
            sys.argv = ["modernize-dashboard", *args]
            dashboard_main()
            return 0
        finally:
            sys.argv = old_argv

    if cmd in ("setup", "doctor"):
        return _setup_or_doctor(root, cmd, args)

    if cmd == "status":
        return _status(args)

    if cmd == "init" and args in (["--example"], ["--defaults"]):
        return _init_fallback(root, args)

    if cmd in NODE_COMMANDS:
        return _run_node_cli(root, [cmd, *args])

    if cmd not in PY_SCRIPTS:
        print("modernize: Unknown command. Try modernize --help", file=sys.stderr)
        return 1

    forwarded = list(args)
    if cmd == "verify":
        if not forwarded or not re.fullmatch(r"[a-f0-9]{32}", forwarded[0]):
            print("Usage: modernize verify RUN_ID", file=sys.stderr)
            return 1
        forwarded.insert(0, "--verify-run")
    elif cmd == "resume":
        forwarded.insert(0, "--resume")

    help_flag = "--help" in forwarded or "-h" in forwarded
    if not help_flag and cmd != "governance" and "--config" not in forwarded:
        cfg = _discover_config(forwarded)
        if cfg:
            if cmd == "review":
                forwarded = ["--config", str(cfg), *forwarded]
            else:
                forwarded.extend(["--config", str(cfg)])

    script = root / "scripts" / PY_SCRIPTS[cmd]
    res = subprocess.run([sys.executable, str(script), *forwarded], env=_py_env())
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
