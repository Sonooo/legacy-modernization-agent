# Legacy Modernization AI Agent

Automated analysis, extraction, and modernization of legacy applications into a modern tech stack, with business-logic coverage validation that ensures nothing is left behind.

## What this project contains

```
legacy-modernization-agent/
├── README.md                      # This file
├── project.config.json            # Project and stack configuration
├── agents/                        # Core AI agent implementations
│   ├── __init__.py
│   ├── base.py                    # Base agent class
│   ├── inventory_agent.py         # Legacy code + database inventory
│   ├── rule_extraction_agent.py   # Business rule extraction from code/procs
│   ├── coverage_agent.py          # Coverage & gap validation agent
│   ├── design_agent.py            # Modern architecture design
│   ├── build_agent.py             # Code generation orchestration
│   └── parity_agent.py            # Old vs new parity comparison
├── core/                          # Shared libraries
│   ├── __init__.py
│   ├── parser.py                  # Legacy language parsers (pluggable)
│   ├── db_extractor.py            # Stored procedure / job extraction
│   ├── rule_store.py              # Business rule repository
│   ├── coverage_gate.py           # No-logic-left-behind gate
│   └── prompts/                   # Agent prompt templates
│       ├── inventory.md
│       ├── rule_extraction.md
│       ├── coverage.md
│      └── design.md
├── tools/                         # Integration adapters for AI dev tools
│   ├── claude_code.md
│   ├── github_copilot.md
│   ├── cursor.md
│   ├── opencode.md
│   └── antigravity.md
├── scripts/                       # Automation scripts
│   ├── bootstrap.py               # Project bootstrap
│   ├── coverage_gate.py           # CLI coverage gate
│   └── parity_runner.py           # Old vs new parity test runner
├── tests/                         # Agent and parity tests
│   ├── __init__.py
│   ├── test_coverage_gate.py
│   └── test_rule_extraction.py
├── docs/                          # BRD, architecture, tech spec
│   ├── BRD.md
│   ├── ARCHITECTURE.md
│   ├── EPIC_USER_STORIES.md
│   ├── BUSINESS_QUESTIONNAIRE.md
│   ├── EDGE_CASES.md
│   └── TECH_SPEC.md
├── examples/                      # Sample legacy inputs and expected outputs
│   └── sample_legacy/
└── outputs/                       # Generated artifacts (gitignored)
    ├── inventory/
    ├── rules/
    ├── designs/
    ├── code/
    └── reports/
```

## Prerequisites

- Python 3.10+
- Access to the target legacy codebase and database
- Approved AI model endpoint (Claude, GPT, or local)
- Target modern stack defined (e.g. Next.js + NestJS + PostgreSQL)

## Quick start

```bash
# 1. Configure the project
cp project.config.json.example project.config.json
# Edit project.config.json with your legacy language, DB type, and target stack

# 2. Run the agent pipeline
python -m agents.inventory_agent
python -m agents.rule_extraction_agent
python scripts/coverage_gate.py --rules ./outputs/rules/rules.json --fail-on-gap
python -m agents.design_agent
python -m agents.build_agent --ai-tool claude_code
python scripts/parity_runner.py --old ./examples --new ./outputs/code --report ./outputs/reports/parity.json

# 3. Review generated business questions
cat ./outputs/rules/business_questions.md
```

## Tool integrations

See `tools/` for how to run this agent inside Claude Code, GitHub Copilot, Cursor, OpenCode, and Antigravity. Each adapter maps the agent's output to that tool's instructions/context so AI-assisted development stays aligned with the extracted business rules.

## Coverage gate (no logic left behind)

The coverage agent blocks module release until:
- Every legacy module and stored procedure is inventoried
- Every extracted business rule cites its source code location
- Every branch in legacy code is accounted for in the modern design
- Business-signoff is recorded for open clarification questions
- Parity tests pass for released modules

Run standalone:

```bash
python scripts/coverage_gate.py --rules ./outputs/rules/rules.json --module orders --fail-on-gap
```

## Outputs

All generated artefacts go under `outputs/` and are safe to commit for review. Do not commit raw legacy source containing sensitive data.
