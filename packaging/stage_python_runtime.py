"""Stage allowlisted engine files into `modernize_cli/runtime/` before building the Python package."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "modernize_cli" / "runtime"

EXTRA_FILES = [
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "package.json",
    "package-lock.json",
    "bin/modernize.cjs",
    "bin/workspace.cjs",
    "bin/data.cjs",
    "bin/load.cjs",
    "bin/plan.cjs",
    "bin/discovery.cjs",
    "bin/onboarding.cjs",
    "scripts/application.py",
    "scripts/bootstrap.py",
    "scripts/business_review.py",
    "scripts/coverage_gate.py",
    "scripts/governance.py",
    "scripts/parity_runner.py",
    "scripts/run_lifecycle.py",
    "modernize_dashboard/__init__.py",
    "modernize_dashboard/__main__.py",
    "modernize_dashboard/server.py",
    "modernize_dashboard/operations.py",
    "modernize_dashboard/index.html",
    "modernize_dashboard/style.css",
    "modernize_dashboard/app.js",
    "examples/__init__.py",
    "examples/ORDER-VALIDATION.cbl",
    "examples/db/VALIDATE_ORDER.sql",
    "tests/fixtures/order_validation.json",
    "docs/end-to-end.md",
    "docs/migration-planning.md",
    "docs/oracle-postgres.md",
    "docs/relational-mongodb.md",
    "docs/roadmap.md",
]


def stage() -> int:
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True, exist_ok=True)
    engine_files = json.loads((ROOT / "packaging" / "engine-files.json").read_text(encoding="utf-8"))
    files = list(dict.fromkeys([*engine_files, *EXTRA_FILES]))
    for rel in files:
        src = ROOT / rel
        if not src.is_file():
            raise FileNotFoundError(f"Expected regular file: {rel}")
        dest = TARGET / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    print(f"Staged {len(files)} files into {TARGET}")
    return len(files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", action="store_true", help="Remove staged runtime files")
    args = parser.parse_args()
    if args.clean:
        if TARGET.exists():
            shutil.rmtree(TARGET)
            print(f"Removed {TARGET}")
        return 0
    stage()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
