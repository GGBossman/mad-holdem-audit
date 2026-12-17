# AUD-2 — rules, state machine and clock

**Tree** `/home/garvis108/projects/mad-holdem-audit/p2aud2`, branch `audit/p2b-aud2`, pinned at
`5ffef79`. Read-only: no contract, doc, ci or git state was touched. Write paths used:
`test/attack/aud2/` and this file.

**Command** `FOUNDRY_TEST=test/attack/aud2 forge test` (the project's `foundry.toml` sets
`test = "tests/contracts"`, so the env var selects this lens's suite).

**Result at this tree**

| Suite | Tests | Pass | Fail |
|---|---|---|---|
| `Aud2Clock.t.sol` (seeds a, b) | 9 | 9 | 0 |
| `Aud2Gates.t.sol` (seeds c, e) | 9 | 7 | **2** |
| `Aud2Chips.t.sol` (seeds d, f) | 8 | 8 | 0 |
| **Total** | **26** | **24** | **2** |

The two failures are the two genuine findings, named `test_BUG_*`, each with the violated
invariant in its message. The project's own suite is unchanged and green at this tree:
`FOUNDRY_TEST=tests/contracts forge test` → **214 passed, 0 failed**. So the only red in the
repository is the two findings below.

---

## 1. Findings

| ID | Sev | One line | Status |
|---|---|---|---|
| AUD2-01 | **Medium** | `cancel()` makes a table terminal without writing `settledAtTimestamp`, so `ReceiptVerifier.withdrawBond` reverts `TableNotSettled` for ever: a table that never fills permanently strands the operator's ETH bond, and `cancel()` is permissionless | **reproduced** (failing test) |
| AUD2-02 | Low | `settleAbandoned()` leaves `_h.inProgress == true` and a live actor, so a Finished, refunded table still accepts `act`/`actTimeout`/`showdown` and emits `HandEnded` | **reproduced** (failing test) |
| AUD2-03 | Low | `currentBet` after the blinds can never be "the largest blind actually posted": `posted > bb` is unreachable, so a short-stacked BB still prices the round at the nominal BB — contradicting the inline comment and BUILD-SPEC D-3 | **reproduced** (characterisation test; doc/code conflict) |
| AUD2-P1 | **High (process)** | The brief and `PHASE2-SCOPE §3` say `act()` takes a full TEE signature and verifies recovery before `_apply`. It does not, at this SHA or at the audited `b9f0225`. D1-1 / R-05 are still open, and a register built on the premise would record them closed | **reproduced** (grep, `git show`) |
| AUD2-M1 | n/a (method) | The B.10 regression test (`ContractV2.t.sol:319`) zeroes five stacks before calling `settle`, so `alive == 1` and it passes on the *old* branch order too; it cannot distinguish the fix it was written for | **reproduced** (new test reaches the branch with six live stacks) |

Ranking: AUD2-01 (permanent ETH loss) > AUD2-P1 (register integrity) > AUD2-02/AUD2-03 (bounded
rules defects) > AUD2-M1 (proof quality).

---

## 2. Detail

### AUD2-01 — a cancelled table strands the operator's bond for ever (Medium)

**Where.** `contracts/PromptTable.sol:409-416` (`cancel`), `:610` and `:651` (the only two writers
of `settledAtTimestamp`), `contracts/ReceiptVerifier.sol:240-243` (`withdrawBond`).

**Mechanism.** `settledAtTimestamp` has exactly two writers, `settle()` (`:610`) and
`settleAbandoned()` (`:651`). Both are gated on `state == Sealed || state == Playing`
(`:587`, `:647`). `cancel()` sets `state = Cancelled` (`:413`) and refunds the payers, and writes
no timestamp. `withdrawBond` reads `ITableVerdict(TABLE).settledAt()` and reverts
`TableNotSettled` while it is 0 (`ReceiptVerifier.sol:242-243`). Therefore **every table that never
reaches Sealed or Playing has no path that unlocks its bond** — and `cancel()` is permissionless
once the registration window closes with fewer than six seats (`:411-412`), so any stranger can
land the terminal state that strands the ETH.

This is a new instance of the class the brief asks me to enumerate — *a terminal-state gate
blocked by a path that ends the game without writing the field it reads*. It is not the
`chainOf[hand] == 0` shape the project was bitten by earlier: the `voidHand` door is gone from this
tree (`grep -rn "voidHand" contracts/` returns nothing), and so is the writer it shared.

**Artifact.** `test_attack/aud2/Aud2Gates.t.sol::test_BUG_cancel_strands_the_bond_for_ever`
(fails). It deploys the real `ReceiptVerifier` against the predicted table address, posts
0.006 ETH, registers five seats, warps past the window, calls `cancel()`, warps 30 days further and
calls `withdrawBond`: the call reverts with selector `0x4cc998ce` = `TableNotSettled()`, and the
referee still holds the 0.006 ETH. The paired positive
`test_abandon_writes_the_field_the_bond_gate_reads` shows the *other* terminal path does write the
field, which is what makes this a gap rather than a design choice.

**Value at risk.** `REQUIRED_BOND_WEI` per unfilled table (0.006 ETH in the reference deploy,
0.001 ETH floor). Permanent, not merely delayed. The payers are made whole by the same `cancel()`;
only the operator loses, and only ETH.

**Fix shape (report only, not made).** In `cancel()`, set
`settledAtTimestamp = uint64(block.timestamp)` next to `state = State.Cancelled`. One `sstore`
inside a function that already writes `state`; no new external function and no new error, so the
cost is a few tens of bytes against the 2,241-byte `PromptTable` margin. `canFinalize` then answers `false` for a cancelled
table until the window closes and `withdrawBond` pays the operator — which is exactly the semantics
`settleAbandoned` already has.

**Aggravating variant.** `test_escape_before_the_registration_window_closes_blocks_cancel`
(passes) shows AUD1-01's escape clock firing *inside* a long registration window: `escape()`
refunds, then `cancel()` reverts `EscrowClosed` from inside the vault, so the table never reaches
any terminal state at all. That is a consequence of AUD1-01 (already on the register), not a new
finding, but it removes even the Cancelled exit and strengthens the case for bounding
`REG_SECONDS` by `ESCAPE_DELAY`.

### AUD2-02 — `settleAbandoned` leaves the live hand open on a terminal table (Low)

**Where.** `contracts/PromptTable.sol:646-660`; the doors that only check `_h.inProgress`:
`act` `:490`, `actTimeout` `:500`, `showdown` `:568`.

**Mechanism.** `settleAbandoned` sets `state = Finished` and refunds, but never clears
`_h.inProgress`, `_h.actor` or `_h.deadline`. `act`, `actTimeout` and `showdown` read only the live
hand, never `state`, so after the table is closed and the escrow refunded the current hand can still
be played to a resolution, write `chainOf`/`winnerMaskOf`/`potOf`, emit `Acted`/`TimedOut`/
`HandEnded`, and move `_chips`. A client reading `inProgress()`/`liveActor()` sees a live game on a
table whose money left ten days earlier.

**Artifact.** `test_attack/aud2/Aud2Gates.t.sol::test_BUG_abandoned_table_keeps_a_live_hand`
(fails). Logs from the failing run: `timeout accepted on a Finished table: true`, `turn after the
abandon: 2`, `actor after the abandon: 2`. The assert is `assertFalse(t.inProgress())`.

**Value at risk.** No funds (the escrow is already refunded and `onFraud`/`confiscate` refuse a
closed escrow). The exposure is event-stream and state-machine integrity: an indexer that ranks
from `HandEnded` + `TableSettled` can record a hand for a refunded table, and a UI shows a live
game with no escrow.

**Fix shape.** In `settleAbandoned`, `_h.inProgress = false; _h.actor = NO_ACTOR; _h.deadline = 0;`
before the refund — three writes, no bytecode growth worth counting.

### AUD2-03 — `currentBet` can never be "the largest blind actually posted" (Low, doc/code conflict)

**Where.** `contracts/PromptTable.sol:458-465`; `docs/BUILD-SPEC.md:503` (D-3);
`tests/contracts/PromptTableRules.t.sol:560-585` (the project's own regression test).

**Mechanism.** Only two seats write into `_h.streetContrib` before `currentBet` is computed
(`:455-456`), and both amounts are `min(blind, stack)` with `sb < bb`. So `posted ≤ bb` always, the
ternary at `:465` always yields `bb`, and the six-seat loop above it is dead code. The behaviour is
therefore "nominal BB", which is TDA-correct — but the comment two lines above it
("The live bet is the largest blind actually posted, not the nominal BB") and BUILD-SPEC D-3
("**the largest blind actually posted**") both claim the opposite, and the brief's seed (f) asks for
the largest-posted rule.

**Consequence if D-3 is the rule of record.** With `sb = 10`, the BB all-in for 5, and a third seat,
the field is quoted 20 to call instead of 10, and the small blind — whose contribution already
exceeds the largest posted blind — is quoted 10 to call instead of 0. A model that folds the small
blind there hands the 15-chip pot to the short big blind; a small blind with 8 chips behind is put
all-in by a call it should not have to make. Chips still conserve (verified), so this is a pricing
defect, not a leak.

**Artifact.** `test_attack/aud2/Aud2Chips.t.sol::test_short_big_blind_prices_the_field_at_the_nominal_blind`
(passes, deliberately): it asserts `currentBet == 20`, `lastRaise == 20`, the small blind owes 10
and the field owes 20, with `Σ chips == 15,000`.

**Why this is not written as `test_BUG_`.** The project's own regression test defends the nominal
rule with an explicit comment ("it does not discount the bring-in for the whole field"). A red test
asserting the largest-posted rule would be asserting a rule that one of the two authorities
disagrees with. The honest output is the conflict plus the pinned numbers: **either** the comment
at `:458-459` and D-3 change (2 lines, no code), **or** the code changes to `_h.currentBet = posted`
(and `testShortBigBlind…` flips). I recommend correcting the documents: the implemented behaviour
is the standard one, and D-3's stated justification (a `toCall` underflow) cannot occur, because the
all-in big blind is never the actor.

### AUD2-P1 — the audited delta does not contain the signature binding it claims (High, process)

**Where.** `contracts/PromptTable.sol:488`; `audit/PHASE2-SCOPE.md:59`; `docs/adr/0015-…md`
(status: *proposed*, with an amendment that says the body "cannot be implemented as written").

**Fact.** `function act(uint8 kind, uint8 size, bytes32 reqHash, bytes32 respHash, bytes32 sigHash)`
— the hash of a signature, no `bytes sig`, no `ecrecover` (`grep -n "recover\|bytes sig" contracts/PromptTable.sol`
→ no hits). `git show b9f0225:contracts/PromptTable.sol | grep "function act"` is the identical
line, and `git diff b9f0225 5ffef79 -- contracts/` changes only `ReceiptVerifier.sol` (+76/−11).
`runner.py:882` calls `act(kind, size, hashes…)`.

**Why it matters here.** Seed (a) of my brief begins "now that `act()` takes a full signature and
verifies recovery before `_apply`". It does not, so (i) D1-1 and R-05 remain live at the audited
SHA and must not be marked closed on the strength of the scope document, and (ii) no lens may
reason about anchor-time authenticity from this tree. Everything in this report is derived from the
tree, not from the scope's delta table.

### AUD2-M1 — the B.10 regression test cannot distinguish the fix (method)

`tests/contracts/ContractV2.t.sol:319` does `for (uint8 i = 1; i < 6; i++) paid.setChips(i, 0);`
before `settle()`. With one live stack, `alive > 1` is false, so the game-over gate passes by the
*stack count*, not by the `escrowLive` branch: the test passes on the pre-reorder contract too. This
is the same shape as the two instances already in `OPEN-FINDINGS.md` §"methodological finding".

My replacement, `Aud2Gates.t.sol::test_settle_reaches_the_escaped_branch_with_six_live_stacks`,
reaches the branch with **six live stacks, one resolved hand and `handCount == 1 < 45`**, using the
real `PromptVault` and a real `escape()` — no stack is zeroed and no hand count is nudged. It
passes, so the reorder *is* correct; the existing test simply was not evidence for it.

---

## 3. Verified clean — with the count that makes each check non-zero

| Check | What was examined | Artifact |
|---|---|---|
| One leaf per turn, no skipped or repeated turn | **21 leaves replayed** byte-for-byte against `receiptChainOf(1)` (6 preflop incl. one timeout, 15 checks over three streets); 3 street flips add no leaf | `Aud2Clock.t.sol::test_one_leaf_per_turn_and_no_turn_is_skipped` |
| `act` and `actTimeout` are mutually exclusive | **4 attempts at the same timestamp**: at `deadline` the timeout reverts `ErrTurnExpired`, `act` succeeds; in the same block the timeout still reverts and `act` advances one turn | `…::test_act_and_timeout_cannot_both_land_in_one_block` |
| Late/early boundary in both directions | **2 boundaries**: `deadline+1` closes `act` and opens the timeout; `deadline` does the opposite | `…::test_after_the_deadline_only_the_timeout_can_move` |
| The clock is a deadline, not a wait, and re-arms per action | **2 actions** at +5s and +94s; next deadline = action + 90s both times | `…::test_the_deadline_moves_with_the_actor` |
| A hand can always be closed permissionlessly | **5 forced turns** by a stranger (`0xB0B`), hand root written | `…::test_a_stranger_can_close_a_hand_the_operator_abandoned` |
| No door acts after resolution | **2 doors** (`act`, `actTimeout`) revert `ErrNotPlaying` | `…::test_no_door_acts_when_the_round_is_over` |
| Turn counter resets across the hand flip | 1 hand with turns, then hand 2 at `turn=0`, `street=0`, fresh deadline | `…::test_a_new_hand_starts_with_a_clean_turn_counter` |
| Clock caps at deploy | 2 rejects (0 and 91) against `TURN_SECONDS_MAX = 90` | `…::test_the_turn_clock_is_capped_at_deploy` |
| Chip conservation, all branches | **27 checks** over **7 hands / 20 actions**, including 1 multi-way all-in hand; invariant `Σ stacks + Σ handContrib == 15,000` live, `Σ stacks == 15,000` at rest | `Aud2Chips.t.sol::test_chip_conservation_across_a_scripted_game` |
| Uncalled all-in is returned | exact: shover ends at 2,530, `handContrib` 20, `potOf(1)` 50 | `…::test_an_uncalled_all_in_is_returned_to_the_shover` |
| Short-stacked BB: no underflow, field priced at the nominal BB | 3 seats (sb/bb/field), 6 assertions | `…::test_short_big_blind_prices_the_field_at_the_nominal_blind` |
| No stale live field after the flip | 3 scalars + 6 seats × 2 arrays (shown, folded) + live chain vs hand-1 root | `…::test_hand_flip_resets_every_live_field` |
| `settle` still gates an unfinished live game | 1 table, 6 live stacks, `ErrNothingToSettle` | `Aud2Gates.t.sol::test_settle_still_refuses_an_unfinished_game_with_a_live_escrow` |
| `settle` requires every bundle (loop not vacuous) | 1 hand, blocked then released by `anchorHand` | `…::test_settle_requires_the_bundle_for_every_hand` |
| `cancel` preconditions | 2 tables (5 seats, 6 seats) | `…::test_cancel_needs_the_window_and_a_short_table` |
| `onFraud` is referee-only and confiscates once | 2 callers (operator, referee), 1 confiscate | `…::test_onFraud_is_referee_only_and_confiscates_once` |
| Blind levels and antes at their boundaries | 5 hand numbers (1, 15, 16, 30, 31, 45) | `Aud2Chips.t.sol::test_the_three_levels_and_their_boundaries` |
| G-5's clamp is up-only, never a downgrade to a call | 1 raise whose menu amount (36) is below the minimum (40) | `…::test_the_bet_menu_clamps_up_to_the_minimum` |
| An unknown menu size is refused | 1 illegal size (9) on an unbet flop | `…::test_an_unknown_bet_size_is_refused` |

### `settle()` branch order, read top-down (seed e)

At `:587` `state` must be Sealed/Playing; at `:588` `_h.inProgress` must be false; at `:594`
`escrowLive` is computed; at `:603` the game-over gate applies **only when `escrowLive`**. At the
branch's own trigger condition (a mid-game `escape`), `state` is `Playing` and every earlier revert
is satisfiable once the hand is resolved — which `showdown()` makes permissionless. The branch is
therefore reachable, and the test above proves it with the six live stacks the old gate would have
rejected. **The reorder is correct; the existing test is not evidence for it** (AUD2-M1).

---

## 4. Unproven / refuted

| Hypothesis | Verdict | Reason |
|---|---|---|
| A hand can resolve with zero turns, writing `chainOf[h] == 0` and blocking `settle` for ever | **refuted** | Zero turns requires every non-folded seat to be all-in from the blinds/antes. At level 3 the maximum table total that satisfies it is 4×ante + sb + bb = **115 chips**; at level 1 the four non-blind seats post nothing and cannot be all-in at all. Stacks sum to 15,000 (asserted 27× in the conservation test), so the state is unreachable. The `if (_h.actor == NO_ACTOR) _h.actor = sbSeat` fallback at `:469` and the identical one at `:545` are therefore dead, and so is the "timeout folds an all-in seat" path that hangs off them. |
| `actTimeout` can force a fold on a seat nobody is betting into | **refuted** | `_h.actor` is always a seat `_needsAction` returned (or the dead fallback above), so at every reachable turn the actor either faces a bet (folds) or does not (checks). |
| `settle` can name the operator's payout while a hand is still live | **refuted** | `:588` rejects `_h.inProgress` before any branch; 1 test. |
| `REG_SECONDS` has no upper bound | **confirmed, already on the register as AUD1-01** | `:289` rejects only 0; `Aud2Clock::test_registration_window_has_no_upper_bound` pins 30 days as accepted. New *consequence* only: it also bricks `cancel()` when escape fires first (AUD2-01 variant). |

---

## 5. Third-instance analysis (explicit, as the brief asks)

- **"A clock anchored earlier than the thing it protects" (AUD1-01's pattern).** Enumerated all six
  time fields in `PromptTable`: `OPENED_AT` (constructor, read by `register`/`cancel` — correct),
  `REG_SECONDS` (constructor, no upper bound — the enabler of AUD1-01), `sealedAt` (`:401`,
  **written and never read** — dead), `operatorSeenAt` (`:402`, `:524`, read by
  `settleAbandoned` — anchored at seal/anchor, correct for "the operator is gone" because settlement
  requires every bundle anyway), `_h.deadline` (`:470`, `:548`, `:764` — correct), and
  `settledAtTimestamp` (`:610`, `:651` — correct pair). **No third instance.**
- **"A refusal standing in for a punishment" (AUD3-F1's pattern).** The four refusal sites that
  gate money or a slash are `onFraud → confiscate` (reverts `EscrowClosed` after release; the
  referee catches it and the slash still lands), `settle`'s two anchor gates (a refusal that blocks
  a payout, not a punishment), and `cancel`'s vault refund (blocks a state, not a punishment).
  **No third instance** — but AUD2-01 *is* a third instance of the adjacent class the brief names
  in seed (c): a terminal gate that a normal path leaves permanently unsatisfiable.

---

## 6. Method notes for the orchestrator

1. **`block.timestamp` is cached across external calls under `via_ir`.** The standing rule about a
   second *relative* `vm.warp(block.timestamp + X)` is a special case of a general hazard: after any
   external call, a later read of `block.timestamp` in the same function can return the value from
   before the call (observed: `vm.warp(block.timestamp + 3601)` replaying the previous warp's
   target). Every warp in this suite is an absolute literal or a local captured before any call.
2. All fixtures are the project's standard shape: a `PromptTable` subclass that only exposes
   `internal` fields, production code for every external call, `MockERC20`/`PromptVault`/
   `ReceiptVerifier` real deployments where the finding is about their seam.
3. `git status --short` at the end of this lens: `?? audit/AUD-2.md` and `?? test/` are the only
   entries this lens created. `D lib/forge-std`, `?? lib`, `?? .venv` and `?? e2e/artifacts` were
   present before it ran (submodule and build artefacts of the worktree). No tracked file was
   modified, and no git state was changed.

## 7. Files

- `test/attack/aud2/Aud2Base.sol` — harness, mocks, fixtures (not a test contract).
- `test/attack/aud2/Aud2Clock.t.sol` — seeds (a), (b): 9 tests.
- `test/attack/aud2/Aud2Gates.t.sol` — seeds (c), (e): 9 tests, 2 failing by design.
- `test/attack/aud2/Aud2Chips.t.sol` — seeds (d), (f): 8 tests.
