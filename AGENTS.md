# Repository Guidelines

## Project Structure & Module Organization

Each module in `agents/` implements a modernization stage or shared agent behavior. Start with `scripts/run_lifecycle.py` to see how the stages interact. Keep reusable parsers, database extraction, rule storage, and coverage checks in `core/`. Store Markdown prompt templates in `core/prompts/`.

Use `examples/` for sample COBOL and SQL inputs and `tests/fixtures/` for parity cases. See `docs/` for architecture and requirements and `tools/` for AI development tool instructions.

## Build, Test, and Development Commands

Run commands from the repository root with Python 3.10+ and an active virtual environment.

- `npm ci` installs TypeScript, Playwright Core, and the MongoDB driver. Use Node.js 24 and installed Chrome for the full suite.
- `python -m pip install pytest` installs the test runner.
- `python -m pytest -q` runs the full suite.
- `python scripts/run_lifecycle.py --config project.config.mern.json` runs the MERN workflow and checks for client approval before building. Review the configured input and output paths first.
- `python scripts/run_lifecycle.py --resume` reuses verified checkpoints. Check `outputs/reports/release.md` for the final decision.
- `python scripts/coverage_gate.py --fail-on-gap` checks generated rule and question files under `outputs/rules/` and exits nonzero on failure.

Only pass `--approve --by "Approver Name"` to the lifecycle script after receiving client approval. This records the decision and allows the build, coverage, and parity stages to proceed.

## Coding Style & Naming Conventions

Use four-space indentation, type hints, and short module docstrings. Use `snake_case` for modules and functions and `PascalCase` for classes. Follow the pairing in `agents/inventory_agent.py` and `InventoryAgent`. No repository-wide formatter or linter is configured.

## Testing Guidelines

Name files `tests/test_*.py` and functions `test_*`. Add regression cases for parser changes and verify source paths and line numbers. Use `python -m pytest tests/test_coverage_gate.py -q` for focused gate checks. The gate evaluates business-rule coverage, including source citations and unresolved questions. No Python line-coverage threshold is configured.

## Commit & Pull Request Guidelines

History mixes short summaries with a `feat:` prefix. Use a concise, action-oriented subject such as `feat: extract SQL procedure parameters`.

In pull requests, describe the affected stages, link related issues, and report test results. Include a sanitized before-and-after example for changes to generated artifacts. Keep private inputs, credentials, and generated files out of commits. Check tracked configuration files for local values before staging.
