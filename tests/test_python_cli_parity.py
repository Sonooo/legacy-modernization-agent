"""Tests verifying feature parity between the Python/pip CLI and the npm CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

from modernize_cli.cli import USAGE, main as cli_main, runtime_root

REPO = Path(__file__).resolve().parents[1]
EXPECTED_COMMANDS = (
    "scan", "init", "data", "dashboard", "workspace", "config", "history",
    "setup", "doctor", "run", "resume", "verify", "audit", "parity",
    "validate", "review", "governance", "status",
)


def test_npm_and_python_cli_expose_matching_commands() -> None:
    node_cli = (REPO / "bin" / "modernize.cjs").read_text(encoding="utf-8")
    for cmd in EXPECTED_COMMANDS:
        assert cmd in USAGE, f"Missing command in Python CLI USAGE: {cmd}"
        assert cmd in node_cli, f"Missing command in npm CLI: {cmd}"


def test_python_cli_lifecycle_review_governance_and_scan(tmp_path: Path) -> None:
    demo = tmp_path / "demo"
    demo.mkdir()
    old_cwd = Path.cwd()
    try:
        os.chdir(demo)
        assert cli_main(["doctor"]) == 0
        assert cli_main(["init", "--example"]) == 0
        assert (demo / "project.config.json").is_file()

        # Run Stages 1-5 -> pauses cleanly at Client Approval Gate (exit 2)
        assert cli_main(["run"]) == 2
        assert cli_main(["status"]) == 0

        py_env = {**os.environ, "PYTHONPATH": str(REPO)}
        # Guided business review & governance run via unified CLI
        review = subprocess.run(
            [sys.executable, "-m", "modernize_cli", "review", "list"],
            cwd=str(demo), env=py_env, capture_output=True, text=True, check=True,
        )
        assert "rules" in json.loads(review.stdout)

        gov = subprocess.run(
            [sys.executable, "-m", "modernize_cli", "governance", "sbom"],
            cwd=str(demo), env=py_env, capture_output=True, text=True, check=True,
        )
        assert "dependencies" in json.loads(gov.stdout) or "python" in gov.stdout.lower()

        # Node delegation works for `scan`
        if shutil.which("node"):
            scan = subprocess.run(
                [sys.executable, "-m", "modernize_cli", "scan", "./examples", "--json"],
                cwd=str(demo), env=py_env, capture_output=True, text=True, check=True,
            )
            assert json.loads(scan.stdout)["language"] == "COBOL"

        # Verify archived run hash
        latest = (demo / "outputs" / "runs" / "latest").read_text(encoding="utf-8").strip()
        assert cli_main(["verify", latest]) == 0
    finally:
        os.chdir(old_cwd)


def test_staged_python_wheel_contains_engine_without_polluting_site_packages(tmp_path: Path) -> None:
    assert runtime_root() == REPO
    stage_script = REPO / "packaging" / "stage_python_runtime.py"
    try:
        subprocess.run([sys.executable, str(stage_script)], check=True)
        dist = tmp_path / "dist"
        subprocess.run([sys.executable, "-m", "build", "--wheel", "--outdir", str(dist)], cwd=str(REPO), check=True)
        wheels = list(dist.glob("legacy_modernization_dashboard-*.whl"))
        assert len(wheels) == 1
        with zipfile.ZipFile(wheels[0]) as zf:
            names = set(zf.namelist())
        assert "modernize_cli/cli.py" in names
        assert "modernize_dashboard/server.py" in names
        assert "modernize_cli/runtime/scripts/run_lifecycle.py" in names
        assert "modernize_cli/runtime/bin/modernize.cjs" in names
        assert "modernize_cli/runtime/core/postgres-cdc.cjs" in names
        assert "modernize_cli/runtime/package-lock.json" in names
        # Ensure top-level site-packages namespaces are not polluted.
        assert not any(n.startswith(("agents/", "core/", "scripts/")) for n in names)
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
    finally:
        subprocess.run([sys.executable, str(stage_script), "--clean"], check=True)
