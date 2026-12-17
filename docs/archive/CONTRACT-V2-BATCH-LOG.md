# CONTRACT V2 — batch log

The work order is `docs/CONTRACT-V2-SPEC.md` (§A–G, 31 numbered items). This file records what a
batch actually did, in the same order as the spec, because the spec is a plan and this is the
record. `docs/BUILD-DECISIONS.md` holds the calls the spec left open.

---

## Batch 1 — contract v2 (§A–C, §F contract side) — 2026-12-12

Base `5f66970`. Every item below is implemented with the test named beside it; `forge test` and
`ci/gate.py --report` are the two commands that decide whether the batch landed.

| Spec | Change | Test |
|---|---|---|
| A.1 | F3 verifies 0G's EIP-191 over `"<reqHash hex>:<respHash hex>"`; `digestOf` deleted | `testF3_*`, `test_BUG_F3_forgedSignatureCannotSlash` |
| A.2 | leaf is 9 words, `sigHash` last; `act` takes it | `test_the_anchored_leaf_is_the_leaf_the_verifier_recomputes` |
| A.3 | `bondOwner` recorded on first deposit; `withdrawBond` pays it | `test_bond_pays_owner_only` |
| A.4 | bond is ETH; `REQUIRED_BOND_WEI` is the constructor's argument | `test_bond_is_eth_denominated` |
| A.5 | `canFinalize(table)` couples release to the dispute window | `test_release_waits_for_dispute_window` |
| A.6 | whole-bond forfeit, `onFraud` low-level call, F2/F4 unchanged | `testF2_*`, `testF4_*`, `test_a_failing_on_fraud_does_not_block_the_slash` |
| B.7 | `REQUIRED_BOND_WEI` is a table constructor argument; `seal` reads it | `test_seal_requires_the_tables_own_bond` |
| B.8 | `act(kind, size, reqHash, respHash, sigHash)` | `test_the_anchored_leaf_is_the_leaf_the_verifier_recomputes` |
| B.9 | `bundleRef[hand]` + `anchorHand`; `settle` requires it | `test_settle_requires_bundle_ref` |
| B.10 | an escape during play no longer bricks `settle` | `test_escape_does_not_brick_settle` |
| B.11 | orphan pot layer is paid; chips conserve | `test_orphan_layer_is_paid` |
| B.12 | provider list — **deferred**, documented (a rotation ends the table) | — |
| C.13 | vault constructor takes the referee; `release` asks `canFinalize` | `test_release_waits_for_dispute_window` |
| C.14 | `state(address)` → `Open/Settled/Released/Confiscated/Escaped` | `test_escape_does_not_brick_settle` |
| F.23 | `actionState()`: street contributions, aggressor, raise count, `canRaise` | `test_action_state_carries_what_a_player_sees` |
| F.25 | `register` caps `fingerprint` at 280 bytes | `test_register_caps_fingerprint` |
| R-06 | `TURN_SECONDS` is capped at deploy (90 s since 2026-12-13; was 30 s), so no table can stall a player out of `escape` | `test_turn_clock_is_capped_at_deploy` |

### Measured, 45 hands (anvil fork of Base Sepolia, 0.009 gwei)

| | v1 (ADR-0011) | v2 (this batch) |
|---|---|---|
| gas, 45-hand table | 79.7M–82.3M | **84,962,667** on canon v2 |
| transactions | 661–686 | 725 |
| turns | 456 | 470 |
| pp-verify | 10 checks | **11 checks, 1 failed — only the planted F4** |
| headers / roots / signatures verified | — | 446 / 45 / 446 |

v2 is +7.6% against the brief's 79M (**inside the 10% ceiling, 86.9M**) and +3.2% against the top of
ADR-0011's measured band. The cost is honest and attributable: a ninth leaf word, 32 more bytes of
calldata per turn, and 14 more turns because the prompt can now see `raise_count`/`can_raise` and
plays differently. An earlier run of this same batch, before the canon bump, measured **81,173,352**
across 685 txs / 446 turns — that is where the cost of the extra information shows up.

A paid table's settlement named the operator `1e6` at `10000` bps, `release()` refused inside the
fraud window (`NotYet`), and the proven F4 confiscated the escrow (`state=3`, `settled[9]=true`).

### Phase 1 — parity (canon v2, runner, pp-verify)

| item | evidence |
|---|---|
| manifest `docs/canon-v2.txt`, id `mad-holdem/canon/v2` | `canon.canon_manifest_version()` = `0xcfd6897b…dcaa`; `tests/test_gp03_turn.py` 76 passed |
| new `public_state` fields read from chain | runner reads `actionState()`; 3-hand e2e verifies **20/20** headers and view roots |
| 9-word leaf in the verifier | `pp-verify` CHAIN reproduces **3/3** hand roots against the anchor |
| receipt verified against `sigHash` + TEE_SIGNER | SIGNER **20/20** turns recover `0x7099…79C8`, and each is the word the table anchored |
| no check passes on zero items (D.20) | SIGNER fails on `checked == 0`; proved by the earlier run that printed "0 turn(s)" and exited clean |

The 3-hand run's turn count fell from 26 to 20 because the policy bot now sees `raise_count` and
`can_raise` and folds earlier. That is the F.23 effect (more information, different behaviour), and
it is why the 45-hand gas figure below must be re-measured on canon v2 before it is quoted.

### Deferred, with the reason

- **B.12 (multi-provider signer list).** Moving `providerIdx` into the leaf changes every leaf
  again and buys failover we cannot use: `docs/TEEML-VERIFICATION.md` measured exactly one listing
  that reproduces both hashes, so a second provider index would be a slot nobody can fill. A
  rotation mid-table is abort-and-refund (`escape`), which is already implemented and tested. The
  spec allows the deferral on condition that it is documented, which it now is.

---

## Batch 2 — the STATE check, and the three things the report claimed but did not do — 2026-12-13

Found by reviewing Batch 1 against its own acceptance criteria rather than against its prose.

### R-07 was still open after Batch 1

The Phase-1 table claimed "no check passes on zero items" and `pp-verify` reported `10 checks`.
D.16 requires **all** `public_state` fields to be checked. None were: the header's `psr` was
compared to `keccak256(public_state_json)` of the body it had just hashed, which is a check on
none of them. Reproduced by planting `pot = 99_999` with every hash rebuilt to agree:

```
PASS  HEADER ... PASS  VIEW_ROOT ... pp-verify: 10 checks, 0 failed
VERDICT: VERIFIED
```

All 13 fields were planted one at a time and all 13 verified. R-10 (`handCount()`) and D.19 were
also absent from the file.

### What landed

| Item | Change | Proof |
|---|---|---|
| D.16 / R-07 | new `STATE` check (11th): a `_Replay` rebuilds the table from the chain's `Acted` moves and compares every published field | 12 state-lie planters in `tests/test_gp06_verify.py`, one per field; clean fixture still `VERIFIED` |
| D.19 / R-10 | live mode reads `handCount()`; `CHAIN` fails on a missing or extra hand | `hand_count` in the fixture; fake node `handCount()` view |
| D.20 | `STATE` reports SKIPPED when it examined nothing — never a silent PASS | `_check_state` tail |
| fixture honesty | `public_state` was synthetic (pot 180, `to_call` 40, nobody folded) and `chips` was `2500 - 10*s`, contradicting the recorded moves. Replaced with a replay and a legal five-turn script; stacks now carry between hands | the fixture could not pass `STATE` while it lied, which is why the field went unchecked |
| runner | `public_state.level` sent the **small blind** (10) where the schema defines the level **index** (0..2, BUILD-SPEC 4.1 shows `{"level":0,"bb":20}`). Every view told the model "level 10" | found by `STATE` on the first live run after the check landed |

Four defects in my own check surfaced the same way and were fixed by execution, not by reading:
a per-hand stack reset (stacks carry), `board` compared as ints against card strings, `deck[:N]`
slicing hole cards instead of the board (`deck[12:17]`), and `button+2` not wrapped mod 6.

### Measured after the batch

| | value |
|---|---|
| 3-hand e2e | `pp-verify: 11 checks, 1 failed`, `VERDICT: FRAUD (MOVE)` — only the planted F4 |
| 45-hand e2e | **84,681,244 gas**, 719 txs, 461 turns, **461 published views replayed and all agreeing**, `VERDICT: FRAUD (MOVE)` |
| `forge test` | **145 passed, 0 failed** |
| `pytest tests` | **144 passed, 51 subtests** |
| `ci/gate.py --report` | **GATE PASSED** |

Gas moved from 84,962,667 to 84,681,244 across runs at fixed 0.009 gwei — run-to-run variance in
turn count (470 vs 461), not a cost change: `act`'s calldata is unchanged.

### Still open, named

- **D.18** (`model`/`params` hashed back to `MODEL_ID`/`PARAMS_HASH`) is **not** implemented; the
  check only asserts `model` is a non-empty string.
- **R-08, R-09, R-13** unchanged.
- The `STATE` replay covers the fields a prompt reasons from but does not re-derive pot
  **resolution**: the next hand's starting stacks come from `HandEnded.chips`, which is on-chain
  truth, so a wrong winner payout would be caught by `DECK`/`CHAIN` totals rather than here.

## Batch 3 — HandEval becomes a deployed library — 2026-12-12

### Why

`PromptTable` was at 23,704 of 24,576 bytes (872 spare) and the accepted work ahead of it
(D3-01, D3-02, ADR-0015's measured 1,474) did not fit. The evaluator is called once per live
seat at showdown and never on the turn path, so it was the cheapest code to move
(`audit/panel/seat-1-decomposer.md`, ADR-0016).

### What landed

| Item | Change | Proof |
|---|---|---|
| `HandEval.score7` | `score7(uint8,uint8,uint40) external` — the board packed one card per byte, linked at deploy time | `forge build --sizes`: **PromptTable 23,704 -> 21,567**, margin 872 -> **3,009**; `HandEval` 2,662 of its own |
| retained inlined overload | `score7(uint8,uint8,uint8[5])` + `score(uint8[7])` stay `internal` for harnesses; the table calls only the packed entry, so they cost it no bytecode | `HandEval.t.sol::testPackedEntryMatchesArrayOverloadOnEveryVector` — all 500 fixture vectors through both paths, equal |
| two table-level harnesses | `PromptTableRules.t.sol` and `AuditRegressions.t.sol` now score through the **deployed** library with `t.boardPackedOf(1)`, not the inlined copy | both suites green; ADR-0008 (proofs run the real code) |
| deploy path | `e2e/run_e2e.py` deploys `HandEval` first, asserts its code exists, substitutes the 20-byte placeholder, and only then predicts the table/referee/vault CREATE addresses | 3-hand e2e deploys and links (below); an unlinked bytecode is refused, not sent |
| D3-01 | escrow decided before the game-over gate; a closed escrow names no payout (the reorder alone would double-refund on `confiscate`) | +31 bytes; the two free-table controls caught `if (escrowLive)` naming a payout for a free table, so the payout keeps `_paid()` |

### Measured after the batch

| | value |
|---|---|
| `PromptTable` runtime | **21,598** (margin 2,978) — 21,567 library saving + 31 D3-01 |
| `HandEval` runtime | 2,662 |
| table deploy | **−428,731 gas** (uniform across every test that deploys a table) |
| `showdown` median | 367,775 -> **371,369 (+3,594)**; min +3,640, max +5,202 (207 calls) |
| `act` | unchanged — the evaluator is not on the turn path |
| 3-hand e2e | library deployed and linked; `pp-verify: 12 checks, 1 failed`; `VERDICT: FRAUD (MOVE)` |
| `forge test` | **156 passed, 0 failed** |
| `ci/gate.py --report` | **GATE PASSED** (GP-05 `spec_version` 8, `PromptTable.sol` + `HandEval.sol` now guards) |

The panel's pre-build estimate was +2,406 per showdown; the measured figure is +3,594. A
delegatecall to a library untouched in that transaction also pays the cold-account charge, and each
showdown is its own transaction. 45 × 3,594 ≈ **+162k per 45-hand game** against 84.68M — 0.19% of
the game, ~7% of the 2.2M the fee gate leaves. The build is still 2.5× cheaper in gas than the
`Showdown` split (option b: +738k per game) for half the bytes.

### Blocked, with the evidence

**The on-chain F4 slash cannot prove a fraud against a hand whose response text repeats.** The
verifier matches the submitted body to a leaf by `sha256(body)` alone (`_soleMatch(w, 1, respHash)`).
A deterministic model emits a handful of distinct texts per hand — hand 7 of the 45-hand run has 17
turns and **4 distinct responses**, and the planted turn's response hash appears **4 times** — so
`slash(4, ...)` reverts `AmbiguousLeaf()` (0x357016c3). This is the denial-of-evidence shape the
audit note prescribes fixing by matching the `(reqHash, respHash)` pair; the evidence encoding
carries no request body or turn, so the fix is an evidence-format decision, not a one-line change.
It predates this batch and is independent of the library: the 3-hand run reaches pp-verify because a
short run now skips the on-chain slash (it stops before settlement, where `slash` reverts
`TableNotSettled` by design), and the 45-hand run settles and then dies at the slash, before
pp-verify. Until it is fixed the 45-hand e2e cannot print a verdict.

Also repaired here, both pre-existing at `331c141`: the e2e deployed a **1-hour** dispute window
that Phase 1 made illegal (`BadWindow`, so no deployment could succeed at all), and the debug run
asserted a successful on-chain slash that a pre-settlement table can never produce.

---

## C-01 — the court could not adjudicate a canon-v4 turn (both halves)

Landed as two commits, `b9f0225` (F4) and `5ffef79` (F2, canon-v5). Acceptance for the batch was
"a 45-hand mock e2e executes the slash and forfeits the bond", which was previously impossible
because every genuine v4 body reverted `BadBody` before any evidence was examined.

| gate | before | after |
|---|---|---|
| forge | 199 | **214** |
| pytest | 257 passed / 20 skipped | **265 passed / 20 skipped** |
| ci/gate.py | PASSED | **PASSED** (GP-06 spec_version 8 → 10, relocked twice) |
| 45-hand e2e (F4) | slash impossible | slash lands, **84,096,582 gas / 702 txs / 454 turns** |
| 45-hand e2e (F2) | not exercised at all | class 2 slash lands, `VERDICT: FRAUD (SILO)` |

**F4** needed no evidence-format change: the court scans the hashed document for the structural
needle `"content":"`, which model prose cannot forge because a quote inside a JSON string must be
escaped. **F2** needed canon-v5, because the cards reached the model only as English prose; the
cards line now rides the SYSTEM message, so the first content key in the request is dealer text.

Two designs were measured, then withdrawn, and the measurements are the reason: an evidence
offset (would have let a prover fail `BadBody` with the right answer) and a prompt filter banning
card tags (rejected "call 5c 7c in position"). Both are recorded in `docs/BUILD-DECISIONS.md`.

Two tests were passing for the wrong reason before this batch and are now real: `BadBody` fires at
the hash check before the parser runs, so an unanchored body passes whatever the parser does. Both
F2 cases re-anchor the leaf to the evidence body and assert `reqHash == leaves[0]` first.

The 45-hand F4 gas figure fell 1.4M from the previous 85,498,537 because the run played 454 turns
rather than 468 — the cards line changes what the model is told, hence the bot's decisions. The
delta is turn count, not a cheaper `act`.
