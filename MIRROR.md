# Mad Holdem — public audit mirror

This repository is a single-commit snapshot of the private source tree at tag
`v0.9.1-audit` (commit `e3e4e8510faf19aeaf0a17ee4454c17de0cdb609`), published for an external audit.

- Start with `docs/AUDIT-SCOPE.md` (scope, invariants, reproduction) and `docs/THREAT-MODEL.md`.
  Section 0 lists what changed since `v0.9.0-audit` (IMD-1..7, ADR-0021).
- Finding status lives in `audit/FINDINGS.tsv`.
- `lib/forge-std` is vendored (no submodule), so `forge build && forge test` works from a fresh clone.
- Omitted from the snapshot: internal agent dispatch briefs and raw command-evidence logs under
  `verify/tracks/*/evidence/`. No contract, test, ledger or scope file is omitted.
