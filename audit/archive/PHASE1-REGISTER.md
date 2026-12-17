# PHASE 1 AUDIT REGISTER — merged, deduplicated

Audited commit: `7eeaa0d`. Six lenses, six worktrees. Every row below was reported against that
tree; the **Verified** column says whether I reproduced it myself, not whether a child said so.

| ID | Sev | Finding | Source | Verified |
|---|---|---|---|---|
| R-01 | Critical | F3 accepts any signature over a public digest: a stranger signs with a throwaway key and `slash(3,…)` forfeits an honest table's bond and confiscates its escrow | AUD1-1 | **yes** — `test_BUG_F3_anySignatureSlashesAnHonestTable` fails on the real contracts |
| R-02 | Critical | `withdrawBond` pays `msg.sender`; no depositor is recorded, so after the window any address takes the whole bond | AUD1-2, AUD6-1 | **yes** — code read (`_send(msg.sender, amount)`) + `test_BUG_withdrawBondTakesTheBondForWhoeverCalls` fails |
| R-03 | Critical | `_requiredBond = ENTRY_FEE × SEATS` in token units but paid in wei → a **6,000,000 wei** bond (≈$0.000000018) underwriting a $6 escrow; every fraud is free | AUD4 F-1 | **yes** — running e2e prints "bond forfeited: 6000000 wei" |
| R-04 | High | `PromptVault.FRAUD_WINDOW` and `ReceiptVerifier.DISPUTE_WINDOW` are uncoupled: the payout can release before a proven fraud can confiscate | AUD4 F-3 | PoC fails as claimed; mechanism read, not re-executed |
| R-05 | High | A table can settle on fabricated hashes (`reqHash = respHash = keccak("never sent")`); all three slash classes revert; detection exists, no remedy does | AUD4 F-4 | **ADDRESSED by ADR-0015** (2026-12-13): signature binding at anchor time closes both R-05 and D1-1. `tests/contracts/R05Fabricated.t.sol` reproduces the defect; ADR-0015 implementation will close it. |
| R-06 | Medium | A timeout is the operator's choice and carries no evidence; `TURN_SECONDS` has no minimum | AUD4 F-5 | PoC fails as claimed |
| R-07 | High | `pp-verify` checks 3 of 10 `public_state` fields; `pot = 99_999` verifies. The shipped "clean" fixture is already state-false | AUD5-2 | **yes — and it was still open after the v2 batch.** All 13 fields verified under a planted lie until the `STATE` check landed 2026-12-13 |
| R-08 | Medium | `model`/`params` in the body are never hashed back to the leaf's `MODEL_ID`/`PARAMS_HASH` | AUD5-1 | **yes — closed 2026-12-13**: `MODEL` check, one planted lie per commitment (D.18) |
| R-09 | Low | `--verifier` is mandatory and never called; `pp-verify` and the court use different signer sources | AUD5-3 | lens-reported |
| R-10 | Low | Verified hand set is never compared to `handCount()`; a deleted hand verifies | AUD5-4 | **yes — closed 2026-12-13**: live mode reads `handCount()` and CHAIN fails on a missing or extra hand (D.19) |
| R-11 | Medium | `escape()` mid-game permanently bricks `settle()` and locks the bond | AUD6-2, AUD3 §6 | lens-reported (two lenses agree) |
| R-12 | Low | Orphan pot layer: a short all-in survivor loses the folded layer; chips do not conserve (220 pot paid 180) | AUD-2 F1 | lens-reported |
| R-13 | Low | No code check on companions: a verifier built against a codeless table accepts ETH and strands every value path | AUD6-3 | lens-reported |

## Clean lanes, with their artifacts

- **AUD-3 (vault): 0 findings.** 51 attack tests + 5 invariants at 256 runs × depth 50 = 128,000
  calls, 0 reverts. All 120 permutations of settle/release/confiscate/refund/escape end in exactly
  one terminal state, with `credits + held == deposits` every time.
- **AUD-2 (rules/clock): 1 finding (R-12), 36 tests green.** No same-turn replay, no skipped seat,
  `act`/`actTimeout` disjoint at the deadline, `chainOf` written on every hand-ending path,
  side pots and odd chips exact over 28 conservation hands, and C-1/S-1/B-1 still hold.
- **AUD-1 (verifier, non-signature surface):** reordered/duplicated/zero-padded leaves rejected,
  forged class-2/3/4 bodies rejected, re-entrancy blocked, 3 fuzz properties × 256 runs, 0 failures.
- **AUD-6:** access-control matrix for 30 external functions; a hand root rebuilt from events alone
  equals `HandEnded.receiptChain`.

## Two lessons from this round

1. **A tautological test is worse than none.** The house test `testF3_non_tee_signer_slashes` passes
   by asserting that a non-TEE signature slashes — which is exactly the bug. It gave false assurance
   for a critical hole. Any test asserting "a bad signature is punished" must first assert that a
   *good* signature is not.
2. **"No caller check" hides behind pull payments.** `_send(msg.sender)` looks like a pull pattern;
   it is a public withdrawal of someone else's bond.

All thirteen rows are scheduled into `docs/CONTRACT-V2-SPEC.md`. Nothing here requires touching the
rules engine or the vault beyond R-11.
