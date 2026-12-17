# DELTA-2 — bonds, escrow, payout and pot resolution

**Range under review:** `7eeaa0d..96984f6`, lens 2 of 3.
**Files reviewed:** `contracts/PromptVault.sol`, `contracts/ReceiptVerifier.sol`, `contracts/PromptTable.sol`
(changed lines only, plus the call paths that move value out of them).
**Documents read first:** `docs/CONTRACT-V2-SPEC.md` §B/§C/§G, `audit/PHASE1-SCOPE.md` §3,
`docs/adr/0004-chain-is-the-referee.md`.
**Worktree:** `/home/garvis108/.hermes/cache/scratch/mhdelta/d2` (detached at `96984f6`). Source untouched.

**How to run the artifact.** The project's `foundry.toml` sets `test = "tests/contracts"`, so the
literal `forge test --match-path 'tests/audit/delta2/*'` compiles nothing and reports *"No tests
found in project"*. The suite needs the test root pointed at this directory:

```
FOUNDRY_TEST=tests/audit/delta2 forge test --match-path 'tests/audit/delta2/*'
```

The repo's own suite (`forge test`) is unaffected and still 145 passed / 0 failed.

**Polarity.** Every blocked attack is a test that calls `vm.expectRevert(<named error>)` and
**passes**. Every finding is a `test_BUG_*` that **fails**, and the failing assertion states the
invariant. 25 pass, 4 fail, and the 4 failures are exactly the 4 findings. No other test fails.

---

## 1. Findings

| # | Sev | file:line | Mechanism | Value at risk | Test |
|---|-----|-----------|-----------|---------------|------|
| F-1 | **Medium** | `contracts/ReceiptVerifier.sol:241` + `contracts/PromptVault.sol:209` + `contracts/ReceiptVerifier.sol:266` | `withdrawBond` opens at `settledAt + DISPUTE_WINDOW`, but the escrow can be held for a longer `FRAUD_WINDOW`. Once the bond is gone, `slash` reverts `InsufficientBond` (`bond == 0`), and `confiscate` is only reachable from `_forfeit` → `onFraud`, so the still-held escrow can never be confiscated. | The whole escrow, 6,000,000 token units ($6.00); the bond (0.06 ETH) also goes home with the operator. | `test_BUG_bond_withdrawal_kills_slash_before_escrow_window_closes` |
| F-2 | **Medium** | `contracts/ReceiptVerifier.sol:222-232` (`AlreadyOwned`, line 228) + `contracts/PromptTable.sol:351` | `depositBond` gives custody to the **first** depositor and rejects every other address. A stranger's 1 wei makes the bond un-top-up-able by the operator, so `seal()` reverts `ErrUnderBonded` for ever and six paid registrations sit in the vault until `ESCAPE_DELAY`. | The table's escrow (6,000,000 token units) frozen for ≥ `ESCAPE_DELAY`; the table never opens; deployment and registrations wasted. | `test_BUG_first_depositor_wei_bricks_seal` |
| F-3 | **Low** | `contracts/PromptTable.sol:268` (and `contracts/ReceiptVerifier.sol:182`) + `contracts/PromptTable.sol:351` | The constructor rejects `requiredBondWei == 0` and nothing else. No relation between the wei amount and the token escrow is enforced, so a paid table with a $6 escrow seals on a **1 wei** bond — R-03 reproduced in the new API. | The whole escrow (6,000,000 token units) underwritten by 1 wei; a proven fault costs the operator 1 wei and the prover's 5% rounds to zero. | `test_BUG_one_wei_bond_underwrites_six_dollar_escrow` |
| F-4 | **Low** | `contracts/PromptVault.sol:24` + `contracts/ReceiptVerifier.sol:210` | `PromptVault.REFEREE` is one immutable and `ReceiptVerifier` referees one `TABLE`. A vault that serves a second table answers `canFinalize(otherTable) == false` for ever; `confiscate` needs that same referee's `onFraud`; `escape` is closed after settlement. The second table's escrow is permanently stuck. | The second table's whole escrow, 6,000,000 token units, permanently. | `test_BUG_shared_vault_second_table_never_releases` |

Findings by severity: **2 Medium, 2 Low, 0 High, 0 Critical.**

### F-1 — the bond leaves six days before the escrow it underwrites

`PromptVault.release` (line 205) is gated on two clocks: this vault's `FRAUD_WINDOW` (line 209) and
the referee's `canFinalize` (line 210). `canFinalize` uses the referee's own `DISPUTE_WINDOW`
(`ReceiptVerifier.sol:214`). `withdrawBond` uses the **same** `DISPUTE_WINDOW` (line 241) and has no
knowledge of the vault's window. Nothing in either constructor constrains the two numbers, and
`e2e/run_e2e.py:262/311` happens to pass the same `fraud_window` to both, which is why this is not
visible in the shipped path.

Deploy the referee with `DISPUTE_WINDOW = 1 hours` and the vault with `FRAUD_WINDOW = 7 days` — a
configuration the vault's own comment invites ("its own, possibly longer, window"). Then:

1. `T+0` the table settles; `settledAt = T`; the bundle is published, so any F2–F4 is provable.
2. `T+1h+1` `withdrawBond(BOND)` succeeds (window closed) — while `release` still reverts `NotYet`
   for six more days. PoC asserts both.
3. From that moment `slash` reverts `InsufficientBond` at line 266 (`bond == 0`). The only caller of
   `PromptVault.confiscate` is `PromptTable.onFraud`, and the only caller of that is `_forfeit`
   (`ReceiptVerifier.sol:395-409`), which is unreachable once the bond is zero.
4. `T+7d+1` `release` credits the operator. The escrow pays out with no possible remedy.

The control test `test_f4_evidence_lands_while_the_dispute_window_is_open` runs the identical rig
and the identical evidence one second before the window closes: it slashes and forfeits the bond.
So the fault is real, the evidence is valid, and only the bonding clock decided the outcome.

Severity is Medium, not High: it needs `FRAUD_WINDOW > DISPUTE_WINDOW` **and** a prover slower than
the dispute window. With the e2e's equal windows neither condition arises.

### F-2 — one wei of first-come custody bricks `seal()`

`depositBond` (line 222) assigns `bondOwner` to `msg.sender` on the first deposit and reverts
`AlreadyOwned` for any other address (line 228). The new owner check is correct for custody — a
stranger can no longer take the bond — but it also means the bond can only ever be funded by the
first caller.

The verifier address exists before it is funded (`e2e/run_e2e.py` deploys then funds in separate
transactions), so a griefer can call `depositBond{value: 1}()` first. The operator's funding call
then reverts; the PoC captures the selector `0x569059c6` = `AlreadyOwned()`. `bond` can never reach
`REQUIRED_BOND_WEI`, so `PromptTable.seal` reverts `ErrUnderBonded` (line 351) permanently. Six
players who already registered have paid `6 × entryFee` into the vault; `PromptVault.escape` is
their only exit and needs `openedAt + ESCAPE_DELAY` (≥ 1 hour).

This is new in the delta: in `7eeaa0d` anyone could top the bond up, so a dust deposit was harmless.

### F-3 — "absurdly small" is not rejected

The change's claim is that the bond is sized against the escrow. The table's own constructor
enforces only `entryFee > 0 && requiredBondWei == 0` (line 268), and the verifier's the same rule
(`ReceiptVerifier.sol:182`). `seal` then compares the posted balance to that number (line 351).

The PoC deploys a paid table at `ENTRY_FEE = 1e6` (six seats = 6,000,000 units, $6.00) with
`REQUIRED_BOND_WEI = 1`, posts 1 wei, and `seal()` succeeds. A proven F2–F4 then forfeits one wei
and pays the prover `1 * 500 / 10000 = 0` — the exact economics of R-03.

This is a deploy-policy gap, not an outsider's exploit: the deployer picks both numbers and a player
can read `REQUIRED_BOND_WEI` before paying. `docs/BUILD-SPEC.md:541` and `e2e/run_e2e.py:291`
describe a *documented floor* of 0.001 ETH per seat, but neither contract enforces any floor, and
`docs/ECONOMICS.md:85` says plainly that the contract cannot. The honest statement of the delta is:
the units bug is fixed, the sizing invariant is still a convention. Rated Low for that reason.

### F-4 — a shared vault can never release a second table

`run_e2e.py` deploys one vault per table, and in that topology everything is correct. The contract
does not require it: `PromptVault.open` accepts any caller that is the table itself, the escrow
mapping is keyed by table, and the vault's own documentation describes "one escrow per table, keyed
by the table address". `REFEREE` is a single immutable (line 24) and `canFinalize` answers `false`
for any address that is not its one `TABLE` (`ReceiptVerifier.sol:210`).

The PoC opens two escrows in one vault, funds both with six fees, settles both, and releases table
A. Table B's `release` reverts `NotFinal` at `T+WINDOW+1` and still reverts a year later. Its
escrow cannot be released, cannot be confiscated (its `onFraud` is never called, because its table
is not the referee's subject), and cannot be escaped (settled). Rated Low because only a deployer
can create the state, but the loss is permanent and silent when they do.

---

## 2. Blocked attacks (passing tests)

| Area | Attack | Result |
|---|---|---|
| 2 | A non-owner calls `withdrawBond` after settlement | `NotOwner` — `test_bond_owner_only_withdraws` |
| 2 | The owner withdraws the whole bond twice | `InsufficientBond` on the second — `test_bond_owner_cannot_withdraw_twice` |
| 2 | Partial `withdrawBond` then `slash` (both pay) | total out == bond exactly, once — `test_bond_withdraw_and_slash_never_pay_twice` |
| 2 | Withdraw before `settledAt + DISPUTE_WINDOW` | `NotFinal` — `test_bond_withdraw_blocked_until_dispute_window` |
| 2 | A second depositor claims custody by topping up | `AlreadyOwned` — `test_bond_second_depositor_cannot_claim` |
| 3 | `release` before the vault's `FRAUD_WINDOW` | `NotYet` — `test_release_blocked_before_vault_window` |
| 3 | `release` while the referee says not final | `NotFinal` — `test_release_blocked_when_referee_objects` |
| 3 | `canFinalize` before settlement / at the boundary / after a slash | false, false, false; true only strictly after — `test_can_finalize_is_false_until_settled_unslashed_and_past_window` |
| 3 | `release` after the table confiscated | `EscrowClosed` — `test_release_after_confiscate_reverts` |
| 3 | `escape()` during play, then `release` | `EscrowClosed`; refund lands once — `test_escape_then_release_reverts` |
| 4 | Three-payee split of a gross that does not divide | credited + 2 + fee == gross; the two floor-division units reach the treasury once — `test_release_three_way_split_conserves_gross` |
| 4 | 0 bps payee takes the dust | credited nothing — `test_release_zero_bps_payee_gets_nothing` |
| 4 | Pot remainder paid twice / to two seats | one odd chip, to the first seat left of the button; moving the button moves the chip — `test_pot_three_way_split_remainder_paid_once` |
| 4 | A winner's `share` rounds to zero | unreachable: six winners of a six-chip layer get one each — `test_pot_share_is_never_zero` |
| 5 | Confiscate before settlement, then `escape` / `release` / second `withdraw` | all `EscrowClosed` / `NothingToWithdraw`; payer back to its pre-game balance — `test_confiscate_before_settle_then_escape_no_double_refund` |
| 5 | Confiscate after settlement refunds twice, or pays the operator | each payer credited exactly one fee and nothing else; vault emptied only by their withdrawals — `test_settled_confiscate_refunds_each_payer_once` |
| 6 | Hostile `REFEREE` reenters a value-moving vault call from `canFinalize` | refused by the STATICCALL; payout credited once — `test_reentrant_referee_cannot_double_credit` |
| 6 | Token hook reenters `withdraw` from inside `transfer` | `NothingToWithdraw`; paid once — `test_reentrant_withdraw_cannot_double_pay` |

---

## 3. Chip conservation (area 1) — the artifact

The invariant is `Σ chips + pot == 15,000` at every instant of a hand and `Σ chips == 15,000` once a
hand ends, read from chain state after every transaction.

* `test_real_hands_random_play_conserves` — three independent tables, deterministic pseudo-random
  legal betting through the production `act` / `advanceStreet` / `showdown`:
  **1,673 actions checked, up to 5 distinct contribution bands in a hand** (real multi-level side
  pots, asserted so the run cannot be vacuous), zero violations.
* `test_real_hand_short_blind_conserves_every_step` — every stack at 12 against a 20 BB: both blinds
  post short, the small blind calls all-in for 2 into a 20 bet, invariant checked after each action.
* `test_pot_orphan_layer_conserves_220` — the AUD-2 F1 shape: 40 + 5×36 = 220 in, 220 out, all to
  the short survivor.
* `test_pot_folded_top_contributor_refund_then_layer_conserves` — the uncalled 900 returns to the
  folded over-bettor, the contested 200 goes to the live hand, 1,100 conserved.
* `test_pot_two_folded_over_bettors_conserves` — two tied folded over-bettors, no single uncalled
  excess; the contested pot is swept to the only live hand and the sum conserves.

Why it holds, structurally: `Σ potPart` telescopes to `Σ handContrib` over the distinct bands, each
band is visited exactly once (`prev` strictly increases), `share * winners + rem == layerPot`, the
carry is zeroed when consumed, and the residual carry is paid to the best live seat. The only path
that destroys chips is `anyLive == false`, which needs all six seats folded — unreachable, because
`_afterAction` resolves at `activeCount <= 1` and a folded seat is never the actor.

---

## 4. Full test output

```
$ FOUNDRY_TEST=tests/audit/delta2 forge test --match-path 'tests/audit/delta2/*'
Compiling 31 files with Solc 0.8.34
Solc 0.8.34 finished in 40.64s
Compiler run successful with warnings:
Warning (2018): Function state mutability can be restricted to pure
   --> tests/audit/delta2/Delta2Value.t.sol:841:5:
    |
841 |     function _f4Evidence() internal view returns (bytes memory) {
    |     ^ (Relevant source part starts here and spans across multiple lines).


Ran 22 tests for tests/audit/delta2/Delta2Value.t.sol:Delta2ValueTest
[FAIL: INVARIANT: the bond must outlive the escrow's release window; it left six days early, so a real F4 became unpunishable and the escrow still paid out] test_BUG_bond_withdrawal_kills_slash_before_escrow_window_closes() (gas: 4346674)
[FAIL: INVARIANT: the operator must be able to fund its own table's bond after a stranger's dust deposit] test_BUG_first_depositor_wei_bricks_seal() (gas: 4043543)
[FAIL: next call did not revert as expected] test_BUG_one_wei_bond_underwrites_six_dollar_escrow() (gas: 9955997)
[FAIL: INVARIANT: every escrow must reach release or refund; table B's 6,000,000 units are stuck for ever because the vault has one immutable referee] test_BUG_shared_vault_second_table_never_releases() (gas: 5101506)
[PASS] test_bond_owner_cannot_withdraw_twice() (gas: 3438274)
[PASS] test_bond_owner_only_withdraws() (gas: 3439641)
[PASS] test_bond_second_depositor_cannot_claim() (gas: 3428061)
[PASS] test_bond_withdraw_and_slash_never_pay_twice() (gas: 3568785)
[PASS] test_bond_withdraw_blocked_until_dispute_window() (gas: 3438669)
[PASS] test_bundle_ref_gate_accepts_an_arbitrary_constant() (gas: 10453908)
[PASS] test_can_finalize_is_false_until_settled_unslashed_and_past_window() (gas: 3537376)
[PASS] test_confiscate_before_settle_then_escape_no_double_refund() (gas: 4085644)
[PASS] test_escape_then_release_reverts() (gas: 4081686)
[PASS] test_f4_evidence_lands_while_the_dispute_window_is_open() (gas: 3526357)
[PASS] test_reentrant_referee_cannot_double_credit() (gas: 2732088)
[PASS] test_reentrant_withdraw_cannot_double_pay() (gas: 2844730)
[PASS] test_release_after_confiscate_reverts() (gas: 4190045)
[PASS] test_release_blocked_before_vault_window() (gas: 4024335)
[PASS] test_release_blocked_when_referee_objects() (gas: 2569436)
[PASS] test_release_three_way_split_conserves_gross() (gas: 2851818)
[PASS] test_release_zero_bps_payee_gets_nothing() (gas: 4055520)
[PASS] test_settled_confiscate_refunds_each_payer_once() (gas: 4096231)
Suite result: FAILED. 18 passed; 4 failed; 0 skipped; finished in 23.68ms (105.62ms CPU time)

Ran 7 tests for tests/audit/delta2/Delta2Conservation.t.sol:Delta2ConservationTest
[PASS] test_pot_folded_top_contributor_refund_then_layer_conserves() (gas: 380616)
[PASS] test_pot_orphan_layer_conserves_220() (gas: 215219)
[PASS] test_pot_share_is_never_zero() (gas: 188542)
[PASS] test_pot_three_way_split_remainder_paid_once() (gas: 287355)
[PASS] test_pot_two_folded_over_bettors_conserves() (gas: 206245)
[PASS] test_real_hand_short_blind_conserves_every_step() (gas: 2618625)
[PASS] test_real_hands_random_play_conserves() (gas: 255744473)
Suite result: ok. 7 passed; 0 failed; 0 skipped; finished in 1.26s (1.28s CPU time)

Ran 2 test suites in 1.26s (1.29s CPU time): 25 tests passed, 4 failed, 0 skipped (29 total tests)

Failing tests:
Encountered 4 failing tests in tests/audit/delta2/Delta2Value.t.sol:Delta2ValueTest
[FAIL: INVARIANT: the bond must outlive the escrow's release window; it left six days early, so a real F4 became unpunishable and the escrow still paid out] test_BUG_bond_withdrawal_kills_slash_before_escrow_window_closes() (gas: 4346674)
[FAIL: INVARIANT: the operator must be able to fund its own table's bond after a stranger's dust deposit] test_BUG_first_depositor_wei_bricks_seal() (gas: 4043543)
[FAIL: next call did not revert as expected] test_BUG_one_wei_bond_underwrites_six_dollar_escrow() (gas: 9955997)
[FAIL: INVARIANT: every escrow must reach release or refund; table B's 6,000,000 units are stuck for ever because the vault has one immutable referee] test_BUG_shared_vault_second_table_never_releases() (gas: 5101506)

Encountered a total of 4 failing tests, 25 tests succeeded

Tip: Run `forge test --rerun` to retry only the 4 failed tests
```

The `test_BUG_one_wei_bond_underwrites_six_dollar_escrow` failure reads "next call did not revert
as expected" because the assertion is `vm.expectRevert(PromptTable.ErrUnderBonded.selector)` before
`t.seal()` — the finding is that `seal()` **succeeds**.

The warning is a mutability suggestion on a test helper, not a contract warning.

---

## 5. Unproven hypotheses and observations

These are **not** findings. Each is either not demonstrable as a violated invariant, or reachable
only by a party the design already trusts.

1. **`bundleRef` is a referent, not a commitment.** `settle()` requires `bundleRef[h] != 0`
   (`PromptTable.sol:561-564`); `anchorHand` (line 483) accepts any non-zero word. An operator can
   anchor `keccak256("x")` for all 45 hands and settle; the vault then pays. The demo
   `test_bundle_ref_gate_accepts_an_arbitrary_constant` passes, showing a table finishing and its
   escrow settling on a constant. This closes R-05's *syntactic* gap only: the contract cannot see
   off-chain content, so "the bundle exists" is not enforceable on chain and must remain an
   off-chain (pp-verify) gate. I did not raise it because no on-chain test can distinguish a real
   bundle from a constant, and the spec asks only for a referent.
2. **`PromptVault.release` allows `block.timestamp == settledAt + FRAUD_WINDOW`** (line 209 is `<`,
   not `<=`), while `withdrawBond` requires strictly more than its window (line 241) and
   `canFinalize` uses `>` (line 214). With the real referee the stricter clause governs, so there is
   no value impact; with a `MockFinalityJudge`-style referee the vault's own boundary is inclusive.
   Not a finding, worth a sentence in any future review of the two clocks.
3. **`PromptVault.TREASURY` receives dust through `_credit[table][TREASURY]` as well as the fee.**
   Verified additive and single-counted in `test_release_three_way_split_conserves_gross`; no
   separate invariant is at risk.
4. **`PromptTable.settle` with `handCount == 0`** is unreachable (`alive > 1` blocks it, line 560),
   so the `ErrNothingToSettle` gate cannot be bypassed by settling an untouched table. Checked by
   inspection; not separately tested.
5. **`_resolveHand`'s uncalled-bet refund does not consult `allIn` or `folded`.** It returns the
   unique top contribution down to the second-highest regardless of state, which is correct for a
   folded over-bettor and is exercised above. I could not construct a shape where this is wrong
   without also violating conservation.
6. **Method limits.** The pot and chip work runs the real `PromptTable` engine (a test subclass
   calls the production `_awardPots` and `showdown`). The bond, release, rounding, accounting and
   reentrancy work runs the real `PromptVault` and the real `ReceiptVerifier`; the third party is a
   `CourtTable` stub that occupies the same three address roles the real table does (court subject,
   escrow table, `onFraud` reporter), because the real table cannot be made to emit a *chosen*
   fraud deterministically through `act`. The vault↔table wiring, the escrow state machine and the
   referee arithmetic are therefore all production code; only the hand record behind the F4
   evidence is synthetic. I did not run a full six-seat game through the real verifier end to end.
7. **The referee's `REQUIRED_BOND_WEI` is never read.** Only `bond` (via `tableBondOf`) is compared,
   against the table's own immutable. The claim in `docs/BUILD-SPEC.md:541` that "both contracts
   carry the same number, so the table and the referee cannot disagree" is not enforced — they can
   disagree, and the table's number silently wins. No value impact by itself; it is the reason F-3
   is sized by the table's constructor and not the verifier's.

---

## 6. Verdicts for the six attack areas

| Area | Verdict | Basis |
|---|---|---|
| 1. Chip conservation (side pots, short all-ins, folded top contributor, all-in below a blind) | **BLOCKED** | 1,673 checked actions over 3 tables, up to 5 contribution bands; 5 targeted shapes; no branch loses or creates a chip. |
| 2. Bond custody (other withdrawer, double withdraw, withdraw/confiscate race, slash pending) | **FINDING** | Custody and the attack races are blocked; F-2 (1-wei first-depositor DoS) and F-3 (no bond floor) are real. |
| 3. Release before dispute (every terminal writer, including `escape()`) | **FINDING** | `release` is correctly gated by both clocks and `canFinalize` in every sequence tested; `escape` reverts once the escrow is settled, and a settlement after an escape pays nobody. But F-1 lets the bond leave before the escrow's window closes, which kills the only confiscation path. |
| 4. Rounding (odd remainders, three-way split, zero-share winner) | **BLOCKED** | Remainder paid once to the first seat left of the button and follows the button; vault dust to treasury once; `gross == credits + dust + fee`; zero-share is unreachable. |
| 5. Deposit-token accounting (credit without payment, double refund) | **BLOCKED** | `_payers` is append-only at deposit; every refund path iterates it once and every terminal flag closes the others. |
| 6. Reentrancy (vault→table, table→vault) | **BLOCKED** | Referee call is a STATICCALL; `slash`/`withdrawBond`/`withdrawPenalties` share `nonReentrant` and mutate before sending; the token hook cannot double-withdraw. |
