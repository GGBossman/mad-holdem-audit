# PHASE 1 AUDIT SCOPE — Mad Holdem, commit 7eeaa0d

Written by the orchestrator before any lens is dispatched. Every child inherits the standing rules
verbatim; nothing here is negotiable per-lens.

## 1. Baseline, re-run this session (2026-12-11)

| Gate | Result |
|---|---|
| Commit under audit | `7eeaa0d` (clean tree, all work committed) |
| `forge test` | **120 passed, 0 failed**, 9 suites |
| `ci/gate.py --report` | **GATE PASSED**, 10 golden paths, GP-09 to-build |
| 3-hand e2e | 22 turns, `pp-verify: 10 checks, 1 failed`, `VERDICT: FRAUD (MOVE)` |
| 45-hand e2e | **79,045,515 gas**, 452 turns, 150s, fraud caught, payers refunded |
| Slither (this run) | 73 findings: **0 High, 0 real Medium**, 4 Medium-shaped (3× `incorrect-equality` on uint8 sentinels, 1× `locked-ether` in a mock), 1× `uninitialized-local` (`chain = 0`), rest Low/Info |
| Gas facts | `act` median 79,217; `showdown` 367,683; `startHand` 142,245; table ≈79–82M |

Owed debts paid before dispatch: every fix in this batch carries a regression test
(`HeldPayout.t.sol`, `AnchorCost.t.sol`, the F2–F4 slash suite); D-18's three corrections are tested
or documented.

## 2. Audit surface

| File | Lines | What it owns |
|---|---:|---|
| `contracts/PromptTable.sol` | 978 | seats, seal, deal, betting rules, side pots, showdown, hand anchor, settle gate |
| `contracts/ReceiptVerifier.sol` | 408 | table bond, leaf-list chain rebuild, F2–F4, forfeit, treasury claim |
| `contracts/PromptVault.sol` | 317 | entry escrow, consent, held payout, release, confiscate, escape |
| `contracts/lib/HandEval.sol` | 192 | packed hand evaluation |
| `contracts/lib/Cards.sol` | 42 | deck derivation |
| `contracts/interfaces/Types.sol` | 87 | seam |
| `runner.py`, `pp-verify`, `canon.py` | — | off-chain parity with the above |

Measured on-chain facts children must respect (do not restate them from memory):
- A turn is ONE transaction (`act`). There is no `beginTurn`, `postReceipt`, `publishBody`.
- The hand anchor is a rolling hash chain: `chain = keccak(chain, leaf)`, `leaf = keccak(abi.encode(reqHash, respHash, MODEL_ID, PARAMS_HASH, turn, seat, kind, size))`. Timeouts ARE leaves (kind 5, size 15, zero hashes).
- `digestOf` covers `(reqHash, respHash, modelHash, hand, turn, seat)`.
- `settle()` reverts `ErrHandNotAnchored` for any hand with `chainOf[h] == 0`.
- The bond is per table (`ENTRY_FEE × SEATS`), forfeited whole on a proven F2–F4; 5% to the prover, 95% to `penalties[TREASURY]`.
- F1 is retired. There is no F5 and no `voidHand`.
- The payout to the operator is held until `settledAt + FRAUD_WINDOW`, then `release` credits it; `confiscate` refunds payers instead.

## 3. Standing rules — verbatim in every brief

1. **Read-only on source.** Do not edit `contracts/`, `runner.py`, `pp-verify`, `canon.py`, `docs/`,
   or any tracked file. Your only writable paths are `test/attack/audN/` and `audit/AUD-N.md` inside
   YOUR worktree. `git status --short` in your worktree, at the end, must show only those paths.
2. **No git state changes**: no commit, no checkout, no branch deletion, no `git clean`.
3. **No keys, no network, no deploys.** Local Foundry only.
4. **Polarity — get this right or your whole report is void.** A blocked attack is written with
   `vm.expectRevert(<named error>)` and **PASSES**. A genuine finding is the only test that may
   fail, must be named `test_BUG_<short>`, and must state in `AUDIT.md` the violated invariant and
   the value at risk. The rest of the suite must be green. A failing `test_BUG_` means the bug
   EXISTS; a passing `test_BUG_` means your claim is refuted — say so.
5. **No speculative findings.** Every finding needs: a file:line, the mechanism, a PoC or a
   step-by-step that a reviewer can replay, and the value at risk in the deposit token or ETH.
   If you cannot demonstrate it, write it in "unproven hypotheses", not in findings.
6. **One root cause = one finding**, with every lens ID that saw it.
7. **Cite only names that exist in THIS tree.** Read the file before quoting it.
8. Incremental writes: append to `audit/AUD-N.md` as you go; do not buffer a giant report.

## 4. Lenses

| Lens | Surface | Seed hypotheses |
|---|---|---|
| AUD-1 | `ReceiptVerifier` | forged/reordered leaf list reproducing a root; class check bypassed by a leaf not in the chain; bond forfeit accounting; `_send` griefing; treasury claim reachability; `slash` when the table is codeless |
| AUD-2 | `PromptTable` rules + clock | clock removed from `beginTurn` — can a turn be replayed, skipped or double-acted? side-pot/odd-chip arithmetic; all-in freeze; settle gate interaction with a hand that ends by elimination; `actTimeout` griefing |
| AUD-3 | `PromptVault` | consent replay/consume; held-payout release vs confiscate vs escape interleavings (any order that pays twice or strands); payer list growth; refund after partial settlement |
| AUD-4 | Economic/incentive | can the operator profit from a lie? is every claim in the docs backed by a check? what is unpriced (anchor omission, timeout forcing, seat relabelling)? bond vs value-at-risk |
| AUD-5 | Off-chain parity | `runner`/`pp-verify`/`canon` vs contracts: any field compared off-chain but not anchored on-chain, or vice versa; bundle completeness; TEE_SIGNER path; digest drift |
| AUD-6 | Cross-cutting | access control on every external function; reentrancy; DoS/gas griefing; deployment order and codeless companions; immutables that can never be changed; event/ABI completeness for an indexer |

## 5. Round plan and exit gate

- Dispatch 6 lenses in parallel, each in its own `git worktree` with `lib` symlinked.
- Each returns `audit/AUD-N.md` + PoCs in `test/attack/audN/`.
- Orchestrator then: verifies `git status` isolation, re-runs the full suite in each worktree,
  runs every headline PoC with `-vv`, reads the logged numbers, dedupes into ONE register
  (`R-nn | Sev | Finding | Source IDs | Status`), and reproduces the top findings in the main tree.
- Exit gate: every finding is either reproduced by the orchestrator or moved to
  "unproven/refuted" with the reason. Clean lenses are reported WITH their artifact (invariant
  runs, revert counts), not as "no findings".

## 6. Out of scope

GP-09 (spectator surface) does not exist yet. The UI, the inference model quality, and the 0G
registry integration are not audited here.
