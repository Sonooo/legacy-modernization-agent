# Design Agent Prompt Template

Map every extracted legacy business rule to an explicit component in the target modern architecture.

## Requirements
- Respect the configured target stack (`frontend`, `backend`, `database`, `auth`, `messaging`).
- Preserve the original `rule_id` and `source_provenance` on every mapping.
- Account for every decision branch (`IF`/`ELSE`, `EVALUATE`/`WHEN`, `CASE`).
- Keep rule-to-layer mappings concrete and testable (domain service, guard, repository, configuration, or DB function).
