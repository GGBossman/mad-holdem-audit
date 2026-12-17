# decisions

## D-V01 canonical gate interpreter
- Options: `python3 ci/gate.py` (as PROMPT §1 writes it) vs `.venv/bin/python ci/gate.py`.
- Evidence: in the Hermes shell `python3` resolves to Hermes's own venv, which lacks `treys`; gate.py runs proofs with `sys.executable`, so GP-10 fails on import. `.venv/bin/python` -> GATE PASSED 11/11.
- Choice: `.venv/bin/python ci/gate.py --report` everywhere in this mission (baseline, matrix rechecks, briefs).
- Revert: none needed; doc note only. Production-gap candidate: gate should fail fast with an interpreter message rather than a GP-10 import traceback.

## D-V02 Owner approved fix campaign against 0294bf2 (2026-12-15T15:18Z, Discord msg 1582416098425307199)
- D1-1 / R-05: ACCEPTED by owner, final. Rationale: per-turn hashes anchored on chain, full bodies + sigs published to 0G, bundleRef=keccak(bundle) anchored per hand, settle() refuses a hand without bundleRef, pp-verify SIGNER recovers every sig to TEE_SIGNER and checks keccak(sig)==anchored sigHash. On-chain ecrecover (14-19M gas/table) rejected. DO NOT RE-RAISE.
- Contract batch (one redeploy): P-01 CANRAISE-1, P-03 settleAbandoned clears inProgress, P-04 PromptVault.open refuses a table its referee does not govern (bytecode), P-10 TURN_SECONDS_MIN = 30 s.
- Script/verifier fixes (clearly beneficial, no payer change): P-11 pp-verify uses --verifier, P-05 deploy.py bond-vs-escrow refusal with explicit --eth-price, P-06 token-probe skip fatal for a real --token.
- Process: P-24 audit/FINDINGS.tsv, P-25 GP-12 register_lint in gate, P-26 strike ADR-0015 closure bullets, P-27 re-baseline live register (R-06/R-09/R-13 dispositions), P-28 doc numbers, P-29 AUDIT-SCOPE.md, P-30 THREAT-MODEL.md, P-12 register edit, P-08/P-09 residual dispositions.
- Method: 2 children in separate git worktrees on branches fix/contracts and fix/verifier-deploy, parent merges, bumps spec_version, relocks, runs all 3 green commands. Commits local only (no push). Redeploy to Galileo = handoff (needs gas).
- Revert: `git reset` is not used; each merge is a merge commit, revertable with `git revert -m 1 <merge>`.

## D-V03 P-04 and P-10 parameters (parent call, reversible)
- P-04: script-level guard (deploy.py --check refuses two registries sharing a PromptVault; deploy refuses an existing vault). Bytecode option rejected: PromptVault.open runs inside the table constructor while deploy.py uses predicted mutually-referential addresses, so calling REFEREE.TABLE() there can hit an undeployed referee; many test referees are mocks without TABLE(). Revert: drop the check function.
- P-10: TURN_SECONDS_MIN = 30 (the original cap; live deploys use 90; measured p50 6.9 s). Revert: change the constant.
- P-05: enforces the existing owner rule (12-14, abae4fd: bond = entry_fee x SEATS) for token tables via explicit --eth-price; no new payer.

## D-V04 Finalize for audit (2026-12-15T15:25Z, Discord msg 1582418159946694790)
- Owner: finish all work and finalize the tree for audit; an AI external audit follows the internal one.
- Scope: merge the fix batches; process/doc batch (FINDINGS.tsv, GP-12 register_lint, register + ADR corrections, AUDIT-SCOPE.md, THREAT-MODEL.md, doc numbers); P-23 runner publishes a hand's bundle before anchoring it (no objection to the recommendation); G5 planted violation; re-run the claim matrix on the merged HEAD; fresh-clone check; local annotated tag v0.9.0-audit + archive bundle.
- Not in scope (new builds, listed in AUDIT-SCOPE.md as out of scope / post-audit): prover service, seat payment API, UI, second TEE listing, indexer hosting, production-chain deploy rehearsal.
- Tag is created LOCALLY only (reversible: `git tag -d v0.9.0-audit`). Push and the Galileo redeploy stay human handoffs (H-01, H-02).

## D-V05 P-23 timing corrected (parent, 2026-12-15T17:08Z)
- Problem: uploading at hand end publishes all six prompts from hand 1 (bundles carry prompts) - contradicts owner decision 2026-12-12 (prompts private while live).
- Choice: anchor keccak(bundle) at hand end (hash only, binds bytes early); upload every bundle immediately before settle(); if any upload fails, do not settle (fail closed: vault refund path still works). Keeps the intent of P-23 (no payout before the record is fetchable) and the 12-12 privacy rule.
- Revert: revert the P-23 rework commit on fix/docs.

## D-V06 No-degradation check updated for GP-12 (2026-12-15T17:39Z)
- tests/test_gate_catches_bugs.py's fixture list is a hand-maintained copy of the tree; it must now carry audit/ and .git because GP-12 resolves commit/test proofs. Verified by hand: a copy of the tree + .git passes the gate 12/12.
- The fixture is still a maintenance point: anything a gate check reads must be added there. Noted for P-37 (CI must run the full suite with DSN).
