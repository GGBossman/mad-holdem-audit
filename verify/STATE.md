# STATE: Mad Holdem verifier (spec: ~/ideas/mad-holdem-verifier/PROMPT.md)

SESSION-LOCK: 2026-12-15T12:55Z (interactive session; heartbeat stands down while < 3 h old)

- Phase: FIX CAMPAIGN (owner approved 2026-12-15T15:22Z; D1-1/R-05 accepted permanently)
- HEAD: 94ea62d on main (all 4 fix branches merged): forge 243, gate PASSED 12/12
- Green so far: forge 240 passed / 21 suites (exit 0); gate PASSED 11/11 with .venv/bin/python (exit 0)
- Green: pytest 576 passed / 28 skipped (exit 0, 616s)
- Inventory: 153 claims (claims-inventory.tsv); bands B1 25 / B2 26 / B3 55 / B4 47
- Matrix: 153/153 COMPLETE: HOLDS 108, OPEN 23, WEAK 16, CANNOT-TEST 4, REMOVED 2. Closure+guard (136): HOLDS 97, OPEN 17, WEAK 16, CANNOT-TEST 4, REMOVED 2.
- G1: CLOSED (adversarial review applied; 3 corrections made; matrix fit for Phase 2)
- Phase 2: CIRCLE-MAP.md written (8 families + accepted-risk); parent spot-verified key shas
- Crons: mhverify-heartbeat 4694f2b1e252 (2h, local), mhverify-matrix-recheck 722b178ab757 (04:00 UTC, script), mhverify-daily a83e3a78a4df (09:00 HKT)

## Next action
1. On full pytest return (proc_45387c21fab0): record; any failure blocks the tag.
2. Run mhverify_matrix_recheck.py on 94ea62d (128 live HOLDS rows) after pytest frees anvil.
3. Fresh clone of HEAD -> 3 green commands; fill AUDIT-SCOPE counts + sha; commit; tag v0.9.0-audit locally; git archive bundle + address check; H-01 push command; final report.

## Blockers
- none
