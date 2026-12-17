# ADR-0016 — HandEval is a deployed library, not inlined code

**Status:** accepted · 2026-12-12
**Decision:** `HandEval.score7(uint8,uint8,uint40)` is `external` and lives in its own contract.
`PromptTable` reaches it by DELEGATECALL and links the address at deploy time.

## Context

EIP-170 caps a contract at 24,576 bytes of runtime code. `PromptTable` was at **23,704** — 872
bytes of headroom — with three changes already accepted and not yet paid for:

| item | measured cost |
|---|---|
| D3-01 (escape must not brick `settle`) | ~15 bytes |
| D3-02 (game-end / stuck bond) | ~40 bytes |
| ADR-0015 signature binding at anchor | **1,474 bytes** |

Together they do not fit. The panel priced every structural option in
`audit/panel/seat-1-decomposer.md`; moving the evaluator is the only one that frees bytes without
touching the turn path:

| option | bytes freed | gas cost |
|---|---|---|
| **`HandEval` external, packed board** | **2,137** | **0 per turn**, +3,594 per showdown |
| `Showdown` external library (settlement split) | 4,235 | +19,194 per showdown (+738k per game) |
| delete `showCard` | 412 | 0, and it deletes a product rule |

The evaluator is called once per live seat at showdown and never on the turn path, so it is the
cheapest code to move: the hot path (`act`) is untouched.

## Decision

1. **`score7(uint8 c0, uint8 c1, uint40 packed)` is `external`.** On a library, `external` is what
   makes the function a DELEGATECALL to the deployed library instead of inlined bytecode; `internal`
   functions are inlined into every caller. The board is passed as a single static word
   (`PromptTable._packBoard`: card *i* in byte *i*, low byte first) rather than an ABI-encoded
   `uint8[5]` — three static arguments do not need a length word and five memory words.
2. **`PromptTable._resolveHand` calls `HandEval.score7(c0, c1, _packBoard(b))`.** The scoring rule,
   the packed score format and the settle path are unchanged; only the address of the code moves.
3. **The `score7(uint8,uint8,uint8[5])` internal overload and `score(uint8[7])` are retained.** They
   are inlined into the *harnesses* that call them (never into the table, since the table calls only
   the packed entry), cost the table no bytecode, and are the reference implementation the production
   entry is tested against: `HandEval.t.sol::testPackedEntryMatchesArrayOverloadOnEveryVector`
   scores all 500 fixture vectors through both and asserts equality.
4. **Every deployment links the library.** `e2e/run_e2e.py` deploys `HandEval` first, asserts its
   code exists, substitutes the 20-byte `__$…$__` placeholder in `PromptTable`'s creation bytecode,
   and only then predicts the table/referee/vault CREATE addresses — so the library deploy must
   happen before that nonce is read. Foundry auto-links the library in `forge test`.

## Measurements (this tree, `forge build --sizes` / `forge test --gas-report`)

| | before | after |
|---|---|---|
| `PromptTable` runtime | 23,704 (margin 872) | **21,567 (margin 3,009)** on the pre-D3-01 tree; **21,598 (margin 2,978)** with D3-01's +31 |
| `HandEval` runtime | — (inlined) | 2,662 |
| table deploy | — | **−428,731 gas** |
| library deploy | — | ~+563,000 gas (one-time) |
| net deploy | — | **≈ +134,000 gas, once** |
| `showdown` median | 367,775 | 371,369 (**+3,594**) |
| `act` | unchanged (evaluator is not on the turn path) | |
| forged tests | 155 | 156 (the equivalence test) |

The panel's pre-build estimate of +2,406 per showdown measured low: a delegatecall to a library that
has not been touched yet in the transaction pays the cold-account charge (2,600) as well as the call
itself, and each showdown is its own transaction. 45 showdowns × 3,594 ≈ **+162k per 45-hand game**,
against 84.68M measured on the last full run — 0.19% of the game, ~7% of the 2.2M headroom the fee
gate leaves. Cheaper than the estimate matters less than the number being the measured one.

## Consequences

- **A deployment now has a link step, and a wrong address is silent.** A table linked to a stale or
  wrong library keeps accepting turns and prices hands differently. Mitigations: the deploy refuses
  a bytecode still carrying a placeholder, asserts `get_code(library) != 0` before linking, and
  prints the library address beside the table's. The commit that lands a new library address is the
  commit that must be redeployed.
- **The compile-time wall is closer than the byte limit.** `_resolveHand` already sits at via-IR's
  stack limit (one extra local produced `Stack too deep` while the split was measured). New locals in
  that function must be traded for existing ones, not added.
- **The guard now covers the code that moved.** GP-05 (settlement) hashes `contracts/PromptTable.sol`
  and `contracts/lib/HandEval.sol` and its `spec_version` moves to 8. Before this, the gate could not
  see a Solidity change at all — settling a rewrite of settlement on a green gate would have been
  using a hole, not passing a check. ADR-0003 §4 is why the guard addition is recorded here.
- **The internal overload is not dead code, and it is not production.** If a future batch removes the
  harnesses' need for it, delete it and the equivalence test together; leaving it while the table
  calls the packed entry is the arrangement this ADR prices.

## Related

- `audit/panel/seat-1-decomposer.md` — the option table, the measured variants, and the recommendation.
- `docs/CONTRACT-V2-BATCH-LOG.md` — the numbers this batch measured on this tree.
- ADR-0008 — proofs run the real code; the two table-level harnesses now call the deployed library,
  so a divergence between the inlined overload and the shipped evaluator cannot hide.
