# DELTA-3 — escape, settle, the turn clock, the dispute/release windows

**Delta under audit:** `7eeaa0d..96984f6` — `contracts/PromptTable.sol`, `contracts/PromptVault.sol`,
`contracts/ReceiptVerifier.sol`, `contracts/mocks/MockFinalityJudge.sol`.
**Lens:** escape → settle → release sequences, the terminal states, the turn clock, the two windows,
the anchor gate.
**Read first:** `docs/CONTRACT-V2-SPEC.md` §A/§B/§C/§F, `audit/PHASE1-SCOPE.md` §3,
`docs/adr/0004-chain-is-the-referee.md`, `docs/adr/0011-per-hand-anchor.md`.
**Method:** production `PromptTable` + production `PromptVault` + production `ReceiptVerifier` +
`MockERC20`, six funded 6-decimal payers, addresses predicted the way `e2e/run_e2e.py` predicts them.
Nothing under `contracts/` was edited. Two arrangement setters on a `PromptTable` subclass write
`_chips` and `settledAtTimestamp` only; every path under test is the deployed one.

## Findings

| ID | Sev | file:line | Mechanism | Value at risk | Test |
|---|---|---|---|---|---|
| D3-01 | Medium | `contracts/PromptTable.sol:560` (with `:569-578`) | A mid-game `escape` refunds the payers but the table is still `handCount < 45` with `alive > 1`, so `settle()` reverts `ErrNothingToSettle` for ever. The new `escrowLive` branch is downstream of that gate and never runs. `settledAt` stays 0, so `ReceiptVerifier.withdrawBond` (`:240`) reverts `TableNotSettled` for ever. The exact defect B.10 claims to fix ("escape … locks the bond") survives for the case escape exists for. | the table bond, `REQUIRED_BOND_WEI` (0.006 ETH in the fixture; one entry fee per seat at the deploy price) | `test_BUG_escapeMidGameLeavesTheBondLocked` |
| D3-02 | Medium | `contracts/PromptTable.sol:563` + `:483-491` | Even when the hand-count gate passes, `settle()` requires `bundleRef[h] != 0` for every hand, and `anchorHand` is `ErrNotOperator` for everyone but the operator. A departed operator can never be replaced, so `settle` reverts `ErrBundleNotAnchored(1)` for ever and the bond is locked. B.10 and B.9 contradict each other in the dead-operator case. | the table bond, `REQUIRED_BOND_WEI` | `test_BUG_departedOperatorBundleRefLocksTheBond` |
| D3-03 | Low | `contracts/PromptVault.sol:24,101,210` + `contracts/ReceiptVerifier.sol:209-215` | The vault has one immutable `REFEREE`, but `open` accepts an escrow from any table and every escrow is keyed by table. `ReceiptVerifier.canFinalize` answers `false` for any `table != TABLE`. A second table that settles on the same vault can never `release`: `settle` closes `escape`, `confiscate` is only a refund path behind a proven-fraud slash on that table, and `release` reverts `NotFinal` for ever. The same lock appears with one table if the deployer passes the wrong referee address (nothing binds the two). | the second table's entire escrow, `6 × ENTRY` (6.00 tokens in the fixture) | `test_BUG_second_table_on_a_shared_vault_locks_its_escrow` |

Severity count: **0 Critical, 0 High, 2 Medium, 1 Low.** All three are locks, not thefts. No player's
entry fee is lost by D3-01/02 (the payers are refunded before the operator's bond is locked);
D3-03 strands the second table's entire escrow, which neither the payee nor the payers can move.

### D3-01 — a mid-game escape still bricks `settle`, and the bond with it

Replay (`tests/audit/delta3/D3EscapeSettle.t.sol`):

1. Deploy vault → table → verifier (predicted addresses), deposit the bond, six players register
   (each deposits `ENTRY`), reveal, `seal()`, `startHand()`.
2. Fold hand 1 out (production `act`), `anchorHand(1, …)`, `startHand()`, fold hand 2 out,
   `anchorHand(2, …)`. Chips are spread over six seats: `alive = 6`.
3. `vm.warp(now + ESCAPE_DELAY)`; anyone calls `VAULT.escape(table)` → every payer is credited
   `ENTRY`; `VAULT.state(table) == ESCROW_ESCAPED`.
4. `table.settle()` reverts `0x9b8d8b04` = `ErrNothingToSettle()`. `table.settledAt() == 0`.
5. `vm.warp(now + 365 days)`; `verifier.withdrawBond(BOND)` as the bond owner reverts
   `TableNotSettled()`.

`settle()` order: state check (`:552`) → `ErrHandInPlay` (`:553`) → `ErrNothingToSettle` (`:560`)
→ anchor loop (`:561-564`) → `state = Finished` / `settledAtTimestamp` (`:566-567`) →
`escrowLive` (`:569`). For a mid-game table the gate at `:560` is a hard revert before `:569` is
ever reached, so the B.10 branch is dead code for exactly the table it was written for. The same
lock occurs without an escape if the operator simply abandons: the gate is not escape-specific,
which is why the fix does not reach it.

Honest bound: a *present* operator can play the remaining 43 hands and settle; the lock is permanent
only when the operator is gone, which is the only reason `escape` is called. `escape` itself needs
`now >= openedAt + ESCAPE_DELAY` and `!settled` only — it is permissionless by design.

Delta attribution: `:560` itself is unchanged in this delta. The finding is that the delta's own
claim — "escape must not brick settle" (spec B.10, `settle`'s new comment at `:547-550`) — is not
delivered: the new branch at `:569-578` is placed after a gate that a mid-game table cannot pass, and
the delta's regression test only reaches the branch by zeroing five stacks. A reviewer who rejects
findings on unchanged lines should read this one as "the fix is incomplete", not "a new gate".

### D3-02 — the departed operator's bundle reference is the last lock

Replay (`D3EscapeSettle.t.sol::test_BUG_departedOperatorBundleRefLocksTheBond`):

1. Six players all-in preflop (one `RAISE/SIZE_ALL_IN`, five `CALL`s — the rules cap the later
   raises to calls), `showdown()`; the contract anchors hand 1 itself (`chainOf[1] != 0`).
2. Five stacks are zeroed so the hand-count gate (`:560`) passes — the same arrangement
   `tests/contracts/ContractV2.t.sol::test_escape_does_not_brick_settle` uses, which is itself
   evidence that the project's own regression test has to arrange around `:560`.
3. `vm.warp(+ESCAPE_DELAY)`, `VAULT.escape(table)` (operator gone).
4. `table.settle()` reverts `0xc8256285…0001` = `ErrBundleNotAnchored(uint16(1))`.
5. `anchorHand` is the only writer of `bundleRef` and starts with `if (msg.sender != OPERATOR)
   revert ErrNotOperator()` (`:484`). No second key, no timelock, no fallback.

Control (`test_escape_then_settle_then_bond_withdraw_when_settleable`): with the operator present,
one `anchorHand` is enough — `settle` emits `SettledWithoutPayout(1)`, sets `settledAt`, and after
`DISPUTE_WINDOW + 1` the bond owner withdraws `BOND` in full. So the `escrowLive` fix is real; it is
narrow.

### D3-03 — one referee, many escrows

Replay (`D3ClockWindows.t.sol::test_BUG_second_table_on_a_shared_vault_locks_its_escrow`):
deploy vault V (referee = verifier for table A), table A (opens on V), verifier A (`TABLE = A`),
table B (opens on V — `PromptVault.open` accepts it: `msg.sender == table`, no existing escrow).
Six payers authorize B and deposit; `B.settleEscrow()`; warp ten years; `V.release(B)` still reverts
`NotFinal` because `canFinalize(B)` is `false` at `ReceiptVerifier:210` (`B != TABLE`). B's
`escape` is closed (`settled`), and `confiscate` is not a payout path: it is reachable only through a
proven-fraud slash on B and refunds the payers instead. The 6.00 tokens have no way to reach the
named payee, for ever.

Deploy reality: `e2e/run_e2e.py:262` deploys one vault per table, so the production path does not
hit this. The contract cannot refuse it, and `PromptVault`'s own header says "One escrow per table,
keyed by the table address", which reads as reuse. Severity Low for that reason.

## Blocked attacks (each written with its named error; all PASS)

| Area | Test | What it proves |
|---|---|---|
| 1 | `test_escapeMidGame_playersWhole_bondUnrecoverable` | every payer is credited exactly `ENTRY` and can withdraw it in full after an escape; the loss is confined to the bond |
| 1 | `test_escape_and_refund_are_one_shot` | second `escape`, `refund`, `release` and `confiscate` each revert `EscrowClosed`; one credit per payer |
| 1 | `test_after_settle_escape_is_closed_and_confiscate_refunds_once` | post-settle: `escape` reverts, `confiscate` refunds once, `release` then reverts, second `withdraw` reverts `NothingToWithdraw` |
| 1 | `test_escape_then_settle_then_bond_withdraw_when_settleable` | the B.10 branch works when reachable: `SettledWithoutPayout`, timestamp, bond returned to its owner after the window |
| 2 | `test_release_waits_for_the_longer_window_at_exact_equality` | `release` at `settled+FRAUD_WINDOW` → `NotFinal`; at `settled+DISPUTE_WINDOW` → `NotFinal`; at `+1 s` → released once, then `EscrowClosed`; a backwards warp → `NotYet` |
| 2 | `test_withdrawBond_boundary_is_strict` | bond at exactly `settled+DISPUTE_WINDOW` → `NotFinal`; `+1 s` → paid to the recorded owner; a stranger → `NotOwner` |
| 3 | `test_settle_without_bundle_ref_reverts_named` | `ErrBundleNotAnchored(1)`, then `Finished` once anchored |
| 3 | `test_hand_endings_always_anchor_a_nonzero_chain` | fold-around preflop and a timeout-only hand both leave `chainOf != 0` and both settle |
| 3 | `test_no_hands_played_cannot_settle` | `ErrHandInPlay` while a hand runs, `ErrNothingToSettle` after one hand with chips spread |
| 3 | `test_anchorHand_guards` | in-play, hand 0, future hand, zero ref, twice, stranger → the five named reverts |
| 4 | `test_abandoned_before_fill_refunds_via_cancel` | a table that never fills: `cancel` refunds every payer in full, no delay |
| 4 | `test_abandoned_before_reveal_refunds_via_escape` | a full table with one silent reveal: `cancel` refuses (`ErrFull`), the vault escape refunds every payer |
| 4 | `test_escape_window_boundary_is_inclusive` | `openedAt + ESCAPE_DELAY - 1` → `NotYet`; exactly at the boundary the refund opens |
| 5 | `test_turn_seconds_cap_is_enforced_at_deploy` | 1, 29, 30 deploy; 0, 31, 86400, `type(uint32).max` revert `ErrTurnClock` |
| 5 | `test_deadline_boundary_act_inclusive_timeout_exclusive` | at exactly the deadline `act` succeeds and `actTimeout` reverts `ErrTurnExpired`; one second later the reverse; the clock re-arms to `now + TURN` |
| 6 | `test_fingerprint_cap_counts_bytes_not_characters` | 280 ASCII accepted, 281 rejected; 140 two-byte UTF-8 (280 bytes) accepted, 141 (282 bytes) rejected |
| 7 | `test_an_always_true_judge_is_a_visible_deploy_choice` | an always-true judge removes the referee window — recorded as a deploy-trust fact, not a finding: `REFEREE` is public and immutable before any deposit |

## The seven areas, one line each

1. **Escape/settle/release enumeration** — FINDING (D3-01, D3-02): a mid-game or dead-operator escape still leaves the bond permanently locked; every duplicate credit/payout path is blocked.
2. **Release before the window by clock manipulation** — BLOCKED: the vault compares `>=` and the referee `>`; at equal windows the strict referee comparison adds one second, the conservative direction the spec asks for (`A.5: now > settled + DISPUTE_WINDOW`); a backwards clock only delays.
3. **Settle without an anchor / a zero `chainOf` by another door** — BLOCKED: both gates are named errors; every reachable hand ending writes a non-zero root (a zero-turn hand needs every live stack all-in from the forced bets, i.e. ≤ 135 chips against a conserved 15,000).
4. **Abandoned table, whole timeline** — BLOCKED for player money: `cancel` before the fill, `escape` after the fill/at any point before `settle`, all refunded in full; FINDING for the bond (D3-01/02).
5. **`TURN_SECONDS` cap** — BLOCKED: enforced in the constructor, not just documented.
6. **280-byte fingerprint** — BLOCKED: measured in bytes of the UTF-8 string, no normalisation; multi-byte input cannot slip past.
7. **Referee gating** — BLOCKED with the real verifier wired (release cannot precede either window; `slashed` fails closed); an always-true judge is a visible deploy choice, not an accident; FINDING (D3-03) when a vault is shared or the referee address is wrong.

## Unproven hypotheses (not findings)

- **Last-second permissionless `escape` destroys the operator's payout.** `escape` needs only
  `!settled` and `openedAt + ESCAPE_DELAY`; a bystander can call it after hand 1 and before the
  operator's `settle`, refunding all six fees at gas cost. Whether this is reachable depends on
  `ESCAPE_DELAY` versus the worst-case game length (45 hands × turns × 30 s can exceed one hour),
  and it is not a delta regression: v1 lost the payout the same way and stranded it. No PoC beyond
  D3-01's escape; not counted.
- **`settledAt == 0` doubles as "unsettled".** A table settled at `block.timestamp == 0` would be
  permanently unreleasable (`canFinalize` false, `withdrawBond` `TableNotSettled`). Unreachable on a
  live chain; not tested.
- **The vault trusts the table's `settledAt()`.** A table that reports an early timestamp shortens
  the referee's window to the vault's independent `FRAUD_WINDOW` (≥ 1 h). The reference
  `PromptTable` sets it at `settle`, and the vault window is not table-controlled.
- **A table that never reaches a settleable hand count locks the bond with or without an escape.**
  Same root cause as D3-01; not counted twice.
- **`PromptVault.state()` reverts `UnknownTable`.** A paid table always opens its escrow in its
  constructor, so `settle`'s `VAULT.state` read cannot hit it in a real deployment.

## What I could not test, and why

- The full 45-hand timeline end to end (gas/time). I drove the shortest production path to each
  gate (two folded hands for D3-01, one all-in hand for D3-02) and used the project's own chip
  arrangement only where `ContractV2.t.sol` already does, to isolate the gate under test.
- A live chain or fork: no RPC/keys by scope. Timestamps are `vm.warp` only, including a backwards
  warp that a real chain cannot produce.
- 0G signatures and the slash path (not this lens; AUD-1 owns them).
- Foundry pins `test = "tests/contracts"` in the tracked `foundry.toml`, which this lens may not
  edit, so the suite at `tests/audit/delta3/` is compiled with `FOUNDRY_TEST=tests/audit/delta3`.
  The literal command without the env var reports `No tests found in project!` (verified).
- Note for future lenses: under this project's `via_ir = true`, `vm.warp(block.timestamp + …)` inside
  a loop reads a stale `block.timestamp` and re-warps to the same instant. The timeout loop carries
  the clock in a local instead. Harness artefact, not contract behaviour.

## Full test output

Command (see the note above on `FOUNDRY_TEST`):

```
FOUNDRY_TEST=tests/audit/delta3 forge test --match-path 'tests/audit/delta3/*'
```

```
No files changed, compilation skipped

Ran 7 tests for tests/audit/delta3/D3ClockWindows.t.sol:D3ClockWindowsTest
[FAIL: INVARIANT: a vault that accepted the escrow must be able to release it; canFinalize(b) is false because b != TABLE, so 6.00 tokens are stranded for ever] test_BUG_second_table_on_a_shared_vault_locks_its_escrow() (gas: 4686731)
[PASS] test_an_always_true_judge_is_a_visible_deploy_choice() (gas: 3090323)
[PASS] test_deadline_boundary_act_inclusive_timeout_exclusive() (gas: 10860664)
[PASS] test_fingerprint_cap_counts_bytes_not_characters() (gas: 9562543)
[PASS] test_release_waits_for_the_longer_window_at_exact_equality() (gas: 4389983)
[PASS] test_turn_seconds_cap_is_enforced_at_deploy() (gas: 16643600)
[PASS] test_withdrawBond_boundary_is_strict() (gas: 4314654)
Suite result: FAILED. 6 passed; 1 failed; 0 skipped; finished in 28.07ms (42.58ms CPU time)

Ran 13 tests for tests/audit/delta3/D3EscapeSettle.t.sol:D3EscapeSettleTest
[FAIL: INVARIANT: the departed operator's bundleRef must not be the last lock on the bond; settle() reverts ErrBundleNotAnchored(1) and no other address may call anchorHand: 0 <= 0] test_BUG_departedOperatorBundleRefLocksTheBond() (gas: 12002953)
[FAIL: INVARIANT: after an escape the bond must still be recoverable; settle() is bricked by ErrNothingToSettle so settledAt is 0 and withdrawBond reverts TableNotSettled for ever: 0 <= 0] test_BUG_escapeMidGameLeavesTheBondLocked() (gas: 12093196)
[PASS] test_abandoned_before_fill_refunds_via_cancel() (gas: 9706167)
[PASS] test_abandoned_before_reveal_refunds_via_escape() (gas: 10481929)
[PASS] test_after_settle_escape_is_closed_and_confiscate_refunds_once() (gas: 11837490)
[PASS] test_anchorHand_guards() (gas: 11159426)
[PASS] test_escapeMidGame_playersWhole_bondUnrecoverable() (gas: 11753334)
[PASS] test_escape_and_refund_are_one_shot() (gas: 11442262)
[PASS] test_escape_then_settle_then_bond_withdraw_when_settleable() (gas: 11838642)
[PASS] test_escape_window_boundary_is_inclusive() (gas: 11049588)
[PASS] test_hand_endings_always_anchor_a_nonzero_chain() (gas: 11641584)
[PASS] test_no_hands_played_cannot_settle() (gas: 11122978)
[PASS] test_settle_without_bundle_ref_reverts_named() (gas: 11631050)
Suite result: FAILED. 11 passed; 2 failed; 0 skipped; finished in 30.31ms (139.26ms CPU time)

Ran 2 test suites in 31.60ms (58.38ms CPU time): 17 tests passed, 3 failed, 0 skipped (20 total tests)

Failing tests:
Encountered 1 failing test in tests/audit/delta3/D3ClockWindows.t.sol:D3ClockWindowsTest
[FAIL: INVARIANT: a vault that accepted the escrow must be able to release it; canFinalize(b) is false because b != TABLE, so 6.00 tokens are stranded for ever] test_BUG_second_table_on_a_shared_vault_locks_its_escrow() (gas: 4686731)

Encountered 2 failing tests in tests/audit/delta3/D3EscapeSettle.t.sol:D3EscapeSettleTest
[FAIL: INVARIANT: the departed operator's bundleRef must not be the last lock on the bond; settle() reverts ErrBundleNotAnchored(1) and no other address may call anchorHand: 0 <= 0] test_BUG_departedOperatorBundleRefLocksTheBond() (gas: 12002953)
[FAIL: INVARIANT: after an escape the bond must still be recoverable; settle() is bricked by ErrNothingToSettle so settledAt is 0 and withdrawBond reverts TableNotSettled for ever: 0 <= 0] test_BUG_escapeMidGameLeavesTheBondLocked() (gas: 12093196)

Encountered a total of 3 failing tests, 17 tests succeeded

Tip: Run `forge test --rerun` to retry only the 3 failed tests
```

The three failures are exactly the three `test_BUG_` tests; every blocked attack PASSES. The revert
data logged by the two settle tests:

```
FOUNDRY_TEST=tests/audit/delta3 forge test --match-test "test_BUG_" -vv
```

```
[FAIL: INVARIANT: the departed operator's bundleRef must not be the last lock on the bond; ...] test_BUG_departedOperatorBundleRefLocksTheBond() (gas: 12002953)
  settle() reverted with: 0xc82562850000000000000000000000000000000000000000000000000000000000000001
[FAIL: INVARIANT: after an escape the bond must still be recoverable; ...] test_BUG_escapeMidGameLeavesTheBondLocked() (gas: 12093196)
  settle() reverted with: 0x9b8d8b04
```

`cast sig "ErrNothingToSettle()"` = `0x9b8d8b04`; `cast sig "ErrBundleNotAnchored(uint16)"` =
`0xc8256285`, argument `1`.

`git status --short` in the worktree shows only `tests/audit/` and `audit/DELTA-3.md`. No contract,
runner, doc or tracked file was touched.
