# Architecture Document

## 1. Agent Pipeline Architecture

```
┌─────────────┐     ┌──────────────────┐     ┌─────────────────┐
│   Legacy    │────▶│ Inventory Agent  │────▶│  Rule Extraction│
│    Source   │     │  (discover all)  │     │   (extract rules│
│   + DB      │     │                  │     │   + questions)  │
└─────────────┘     └──────────────────┘     └─────────────────┘
                                                    │
                                                    ▼
┌─────────────┐     ┌──────────────────┐     ┌─────────────────┐
│ Parity Agent│◀────│   Build Agent    │◀────│   Design Agent  │
│ (old vs new)│     │ (generate code)  │     │ (map to modern) │
└─────────────┘     └──────────────────┘     └─────────────────┘
                                                    │
                                                    ▼
                                     ┌──────────────────────┐
                                     │   Coverage Agent     │
                                     │  (no-logic-left-     │
                                     │   behind gate)       │
                                     └──────────────────────┘
```

## 2. Core Components

| Component | Responsibility |
|---|---|
| `InventoryAgent` | Discovers legacy files, DB objects, jobs, interfaces |
| `RuleExtractionAgent` | Extracts business rules with provenance |
| `CoverageAgent` | Validates no logic is left behind; blocks release |
| `DesignAgent` | Maps legacy rules to modern stack equivalents |
| `BuildAgent` | Generates modern code per AI tool |
| `ParityAgent` | Compares legacy vs modern behaviour |

## 3. Data Flow

1. Legacy source + DB scripts → Inventory JSON
2. Inventory → Rules JSON + Business Questions JSON
3. Rules + Questions → Coverage Gate (PASS/FAIL)
4. Rules → Design mappings (modern layer equivalents)
5. Design → Generated code (per AI tool target)
6. Legacy + Generated code → Parity report

## 4. Coverage Gate Requirements

A module is blocked from release unless all checks pass:
- COV-001: Every rule cites source provenance
- COV-002: Every rule has coverage status
- COV-003: No open business questions without sign-off
- COV-004: Parity tests exist for migrated rules
- COV-005: Every legacy branch accounted for

## 5. Integration Points

Each AI dev tool (Claude Code, Copilot, Cursor, OpenCode, Antigravity) reads:
- `outputs/rules/rules.json`
- `outputs/designs/design_<module>.json`
- `outputs/reports/coverage_<module>.json`
