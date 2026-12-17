# Phase 2 audit lenses (12-13): source reports, archived 12-14

The original lens reports and attack tests from the phase-2 audit rounds, copied verbatim
from the scratch worktrees `~/projects/mad-holdem-audit/p2aud{1,2,3,5}` before those were deleted.
Lenses 4 and 6 wrote no report file; their findings were relayed in chat and registered directly.

- AUD-1, AUD-3 audited `b9f0225`; AUD-2, AUD-5 audited `5ffef79`. Both commits are superseded.
- Every finding here is triaged in `audit/OPEN-FINDINGS.md` (live) or
  `audit/archive/OPEN-FINDINGS-2026-12-13.md`. Read those for status. This folder is provenance.
- `AUD-n-attack-tests/` are Foundry probes written against the pre-ADR-0017 tree (they use the
  deleted seat-secret commit-reveal). They are outside `foundry.toml`'s `test = tests/contracts`,
  so they do not build or run with the suite, and they will not compile against HEAD.
- Historical, do not quote as current.
