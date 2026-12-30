"""Compile exactly the active modules and run their generated tests."""

import json
from pathlib import Path
import subprocess
import sys


def run_step(folder, command):
    try:
        result = subprocess.run(command, cwd=folder, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=60)
        return {"passed": result.returncode == 0, "output": (result.stdout + result.stderr)[-4000:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"passed": False, "output": str(exc)}


def compile_project(folder, names, python):
    if python:
        return run_step(folder, [sys.executable, "-m", "py_compile", *names])
    tsc = Path(__file__).resolve().parents[1] / "node_modules/typescript/bin/tsc"
    if not tsc.exists():
        return {"passed": False, "output": "TypeScript missing. Run npm ci in the repository root."}
    return run_step(folder, ["node", str(tsc), "--target", "ES2020", "--module", "commonjs",
                             "--outDir", "dist", "--noEmitOnError", "--strict", "--skipLibCheck",
                             "--pretty", "false", *names])


def test_source(adapter, traces, cases, generated):
    """Generate a runnable unittest suite with independent expected values."""
    symbols = [trace["symbol"] for trace in traces.values()]
    if adapter.python:
        smoke = "import index\n        for name in names:\n            self.assertTrue(callable(getattr(index, name)))"
    else:
        smoke = """script = "const api = require('./dist/index.js'); for (const n of " + json.dumps(names) + ") if (typeof api[n] !== 'function') throw Error(n);"
        subprocess.run(["node", "-e", script], check=True)"""
    runner = "[sys.executable, 'run.py']" if adapter.python else repr(adapter.runner)
    source = f'''import json
import subprocess
import sys
import unittest


class ServiceTests(unittest.TestCase):
    def test_exports(self):
        names = {symbols!r}
        {smoke}
'''
    if generated:
        for i, case in enumerate(cases):
            source += f'''
    def test_baseline_{i}(self):
        result = subprocess.run({runner}, input={json.dumps(case["input"])!r},
                                text=True, capture_output=True, check=True, timeout=15)
        self.assertEqual(json.loads(result.stdout), {case["expected_output"]!r})
'''
    return source + '\n\nif __name__ == "__main__":\n    unittest.main()\n'
