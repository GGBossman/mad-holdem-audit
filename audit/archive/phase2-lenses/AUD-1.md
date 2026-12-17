# AUD-1 — money paths (audit lens 1)

**Tree:** `/home/garvis108/projects/mad-holdem-audit/p2aud1`, branch `audit/p2-aud1`, commit
`b9f0225` ("C-01 (F4 half): the court reads a canon-v4 response document").
**Surface:** `contracts/PromptVault.sol` (escrow), `contracts/ReceiptVerifier.sol` (bond/court), and
the `PromptTable.sol` calls that drive them (`settle`, `settleAbandoned`, `onFraud`, `escape` path).
**Tests:** `test/attack/aud1/`, six suites, 44 tests. **Run:**

```
export PATH="$HOME/.foundry/bin:$PATH"
FOUNDRY_TEST=test/attack/aud1 forge test
```

`FOUNDRY_TEST` overrides `foundry.toml`'s `test = "tests/contracts"` for one invocation; no file
outside this audit's two allowed paths was touched.

> **Read-first note.** The brief names `audit/PHASE2-SCOPE.md`; that file does not exist in this
> tree (`audit/` holds PHASE1-SCOPE, PHASE1-REGISTER, DELTA-1..3, OPEN-FINDINGS, GATE-FINDING-G-01,
> panel/). I worked from `audit/OPEN-FINDINGS.md`, `audit/DELTA-2.md`, the ADRs and
> `docs/BUILD-SPEC.md`. Nothing below depends on the missing file.

---

## 1. Surface — every terminal money verb, and the state it presupposes

| # | Verb | Caller | Presupposes | Money effect | Guard |
|---|---|---|---|---|---|
| 1 | `PromptVault.settle(winners,bps)` | the table | `!settled && !escaped`, `sum(bps)==10000`, non-zero payees | names a payout, moves nothing | `PromptVault.sol:178-186` |
| 2 | `PromptVault.release(table)` | anyone | `settled && !released && !confiscated`, `now >= settledAt+FRAUD_WINDOW`, `REFEREE.canFinalize` | credits fee+dust to treasury, net by bps | `:211-213` |
| 3 | `PromptVault.confiscate(table)` | the table only | `!released && !confiscated && !escaped` | settled: credits `entryFee` per payer, `total=0`; unsettled: `_refundEscrow` (credits, `escaped=true`) | `:251-255` |
| 4 | `PromptVault.refund(table)` | the table only | `!settled && !escaped` | `_refundEscrow` | `:279-280` |
| 5 | `PromptVault.escape(table)` | anyone | `!settled && !escaped`, `now >= _openedAt+ESCAPE_DELAY` | `_refundEscrow` | `:287-288` |
| 6 | `PromptVault._refundEscrow` | internal | none beyond its callers | sets `escaped`, credits `entryFee` per payer, `total=0` | `:293-308` |
| 7 | `PromptVault.withdraw()` | credit holder | `_balance > 0` | token transfer out, balance zeroed first | `:312-320` |
| 8 | `PromptVault.deposit(payer)` | the table | `!settled && !escaped`, seats left, consent ≥ fee | pulls `entryFee`, `total += fee` | `:149-168` |
| 9 | `ReceiptVerifier.depositBond()` | anyone | `msg.value > 0` | `bond += value` | `:231-235` |
| 10 | `ReceiptVerifier.withdrawBond(amount)` | anyone (pays OPERATOR) | `settledAt != 0`, `now > max(DISPUTE, vault FRAUD)`, `amount <= bond` | ETH to `OPERATOR()` | `:240-259` |
| 11 | `ReceiptVerifier.withdrawPenalties()` | TREASURY | `penalties[TREASURY] > 0` | ETH to treasury | `:291-298` |
| 12 | `ReceiptVerifier.slash → _forfeit` | anyone | `2..4`, `!slashed`, `bond > 0`, chain reproduces | 5% to caller, 95% claim to treasury, `bond=0`, `onFraud` low-level | `:305-331`, `:433-447` |
| 13 | `PromptTable.settle()` | anyone | `Sealed/Playing`, no hand live; **escrow-live: `handCount==HANDS || alive<=1`**; every hand chained + bundleRef | calls `VAULT.settle` only if the escrow is open, else `SettledWithoutPayout` | `:586-627` |
| 14 | `PromptTable.settleAbandoned()` | anyone | `Sealed/Playing`, 10 days silence | `VAULT.refund` if the escrow is open | `:646-660` |
| 15 | `PromptTable.onFraud()` | REFEREE | table paid | `VAULT.confiscate` | `:633-637` |

Every one of the 15 was read top-down against its own trigger condition; the orders in §5 are the
ones where the presupposition has *not* happened.

`PromptTable` has no `escape()` of its own — the painted surface's "escape" is `PromptVault.escape`,
which anyone may call and which the table only observes through `VAULT.state()` (`:594`, `:657`).
The table-side verbs are `settle` (:586), `onFraud` (:633) and `settleAbandoned` (:646).

---

## 2. The invariant, as an equality first

Let `G` = gross taken into one escrow (`seatsPaid × entryFee`), `B` = `token.balanceOf(vault)`,
`P` = tokens paid out by `withdraw()`, `C` = Σ credits written for that table (cumulative; a
withdrawal does not reduce `creditOf`).

- **I1 (backing):** `C − P ≤ B` at every point — every credit not yet withdrawn is a token the
  vault actually holds.
- **I2 (conservation):** `B + P = G` at every point: what the vault holds plus what it has paid is
  exactly the gross that came in. Equivalently, with nothing yet withdrawn, `C + (B − C) = G`.
- **I3 (ETH):** `address(verifier).balance == bond + penalties[TREASURY]` at rest; after a slash
  `bond == 0` and `balance == penalties`, with the 5% already sent.

Reference numbers used throughout: 6 seats × `1e6` units = `G = 6_000_000` ($6 at $1/seat);
`FEE_BPS = 500` → fee `300_000`, net `5_700_000`; bond `0.006 ETH`; floor `0.001 ETH`.

These are asserted numerically in `Money1_VaultPaths.t.sol` (`test_conservation_on_escape`,
`…_on_release`, `…_on_confiscate_after_settle`, `…_three_way_split`) and
`Money2_Bond.t.sol` (`test_eth_conservation_after_a_slash`,
`test_partial_withdraw_then_slash_never_pays_twice`). The only place I1 fails is AUD1-04.

---

## 3. Findings, ranked

| ID | Sev | Finding | Status | Artifact |
|---|---|---|---|---|
| AUD1-01 | **Medium** | `escape()`'s clock starts at `open` (table deploy), not at `seal`; with a registration window > ~10.15h a live hand's escrow is refundable mid-game | reproduced | `Money1_VaultPaths.t.sol::test_BUG_escape_is_available_mid_hand_when_registration_runs_long` (fails) |
| AUD1-02 | **Low** (known F-4/D3-03, re-derived) | a second table in one vault can never `release`; after settlement its escrow has no exit | reproduced | `Money2_Bond.t.sol::test_BUG_shared_vault_strands_the_second_tables_escrow` (fails) |
| AUD1-03 | **Low** | `MIN_BOND_WEI` (0.001 ETH) is below one entry fee per seat at the repo's own stated ETH price; B.7's sizing rule is unenforced | reproduced | `Money2_Bond.t.sol::test_BUG_bond_floor_under_covers_the_escrow` (fails) |
| AUD1-04 | **Low** | a fee-on-transfer token breaks I1 at deposit time; the last payer's claim is unbacked | reproduced | `Money4_Tokens.t.sol::test_BUG_fee_on_transfer_breaks_the_conservation_equality` (fails) |
| AUD1-05 | **Info** | `release` closes the refund remedy in the same second the bond first becomes withdrawable; a fraud proven after it collects the bond and refunds nobody | reproduced (behaviour) | `Money5_RefereePulls.t.sol::test_slash_after_release_takes_only_the_bond` (passes) |
| AUD1-06 | **Info** | the `ReceiptVerifier` header (:104) still describes a `bondOwner` the code does not have; `OPEN-FINDINGS` F-2 is likewise stale | observed (grep) | no test; counts in §8 |

---

## 4. Finding detail

### AUD1-01 (Medium) — the escape clock is anchored at deploy, not at the game

`PromptVault.escape` requires `block.timestamp >= _openedAt[table] + ESCAPE_DELAY`
(`PromptVault.sol:288`). `_openedAt` is written by `open` (`:120`), which `PromptTable`'s
**constructor** calls (`PromptTable.sol:317`). `MIN_ESCAPE_DELAY` is 24h (`:27`) and the
constructor's comment at `:98-99` claims the delay exists so that "a game must not become escapable
while it is still being played", sizing it against "554 turns × 90s = 13.9h, plus up to 1h of
registration".

That sizing holds only if registration starts the clock at seal. It does not:

- worst game = 554 × 90s = **49,860 s = 13.85 h**;
- safe registration window = 24h − 13.85h = **10.15 h**;
- `registrationSeconds` has **no upper bound** — the constructor only rejects zero
  (`PromptTable.sol:289`).

So a table lawfully deployed with `registrationSeconds = 24h` (or a late seal) becomes escapable
one minute into a live hand. Any payer — in particular a player who is losing — calls the
permissionless `escape()`, every payer is credited their entry fee, and `PromptTable.settle` then
sees `ESCROW_ESCAPED`, skips the payout branch (`:594`, `:616`) and emits `SettledWithoutPayout`.
The winner's claim is extinguished and the operator's fee is never paid. Value at risk: the whole
escrow, `6_000_000` units ($6 per table), per occurrence.

Corollary (same root, no separate test): a table with a registration window > 24h is killable
*before it fills* — `escape()` sets `escaped`, `deposit` then reverts `EscrowClosed`, so
`register` reverts and the table can never reach six seats.

The fix is a decision, not a patch: either anchor the escape clock at `seal()` (a vault/table seam
change), or make `MIN_ESCAPE_DELAY` a function of the table's registration window, or bound
`REG_SECONDS` so that `REG_SECONDS + worst_game <= ESCAPE_DELAY`. **Not made here.**

*Reproducer:* `test_BUG_escape_is_available_mid_hand_when_registration_runs_long` — deploys with
`24 hours` registration, seals at `T0+24h−60`, starts hand 1, warps to `T0+24h`, and expects
`NotYet`. It fails with `AUD1-01: escape() must not be callable while a hand is live`, and before that
assertion records the consequence: the escrow is `ESCROW_ESCAPED` and all six payers hold a credit.

### AUD1-02 (Low, known) — a shared vault strands the second table

`PromptVault.REFEREE` is one immutable (`:24`) and `ReceiptVerifier.canFinalize` answers `false`
for any address that is not its one `TABLE` (`ReceiptVerifier.sol:219-225`). `open` has no
second-table guard (`:111-123`). Table B in A's vault therefore has:

- `release(B)` → `NotFinal` forever (`:213`);
- `escape(B)` / `refund(B)` → `EscrowClosed` once B has settled (`:287`, `:279`);
- `confiscate(B)` only if B's own referee proves a fraud — i.e. the payers' money comes back only
  if the table is caught cheating.

At b9f0225 this is unchanged; DELTA-2 F-4's PoC still describes it. Value: B's whole escrow
(`6_000_000`), permanently. Deployer-created (the e2e deploys one vault per table), which is why it
stays Low.

*Reproducer:* `test_BUG_shared_vault_strands_the_second_tables_escrow` — two tables, one vault, one
referee; A releases at `T+7d+1`, B's `release` still fails at `T+372d`.

### AUD1-03 (Low) — the bond floor does not size the bond

`MIN_BOND_WEI = 0.001 ether` (`PromptTable.sol:122`), enforced at `:299` and checked at `seal`
`:382`. B.7's rule is one entry fee per seat at the deploy-time ETH price. At the price the repo
itself uses (`e2e/run_e2e.py:344`: "$6 escrow at ~$2,000/ETH is 0.003 ETH"):

| bond | at $2,000/ETH | at $3,000/ETH | covers $6 escrow above |
|---|---|---|---|
| floor 0.001 ETH | **$2** | $3 | $6,000/ETH |
| e2e 0.006 ETH | $12 | $18 | $1,000/ETH |

So the floor is a **third** of the escrow at the repo's own price. At the floor `E = $6`,
`B = $2`, and the break-even detection probability is `p* = E/(E+B) = 75%`: the table is profitable
to cheat unless it is caught more than three times in four. At the e2e's 0.006 ETH, `p* = 33%`. DELTA-2 F-3 closed "a floor exists"; this is the adequacy of that
floor, which is still a convention. Value at risk: the uncovered remainder ($4/table at $2,000,
$3 at $3,000).

*Reproducer:* `test_BUG_bond_floor_under_covers_the_escrow` — a real `PromptTable` at
`MIN_BOND_WEI` registers six seats and seals (`2 < 6`).

### AUD1-04 (Low) — a lossy token breaks I1 at deposit time

`deposit` credits `e.entryFee` and never measures the balance delta (`PromptVault.sol:165`).
With a 1%-burn token, six deposits record `total = 6_000_000` while the vault holds `5_940_000`;
`release`/`confiscate` credit the nominal figure, five withdrawals succeed and the sixth reverts
inside the token. Value at risk: the shortfall (60,000 units at 1%) and, structurally, the last
withdrawer's entire claim. This is a token-selection assumption the vault does not state; the
`TOKEN` is immutable, so it is deploy-time, not attacker-chosen. A rebasing or blacklisting token
has the same shape.

*Reproducer:* `test_BUG_fee_on_transfer_breaks_the_conservation_equality` — `6000000 > 5940000` at
the I1 assertion, then the sixth `withdraw()` reverts `InsufficientBalance`.

### AUD1-05 (Info) — the refund remedy and the bond close at the same instant

`release` opens at `settledAt + FRAUD_WINDOW` (and `canFinalize`'s strict `>` on
`DISPUTE_WINDOW`); `withdrawBond` needs `>` the later of the two (`ReceiptVerifier.sol:249-252`).
At the first legal second, `release` is callable by anyone and `confiscate` dies (`:211`
`released`). A fraud proven after that still forfeits the bond (`slash` has no deadline), but
`onFraud` reverts inside the low-level call and the payers get nothing
(`Money5::test_slash_after_release_takes_only_the_bond`). This is the intended window boundary, not
a defect — recorded because the two remedies are time-gated, not proof-gated, and the operator's
escrow is worth 1/3 of the bond, so the economics still favour the prover.

### AUD1-06 (Info) — documentation drift that will mislead the next reader

`ReceiptVerifier.sol:104` says `withdrawBond` "pays the recorded `bondOwner`"; the code records no
owner and pays `_callAddress(TABLE, "OPERATOR()")` (`:255`). `grep -rn bondOwner contracts/` = **1**
hit, that comment; `AlreadyOwned` = **0**. `OPEN-FINDINGS.md:146` still lists DELTA-2 F-2 (a
stranger's 1 wei locks the bond) as open; at b9f0225 `depositBond` accepts anyone and adds to one
balance (`:231-235`), so F-2 is gone. `OPEN-FINDINGS.md` also lists D3-02 as a permanent lock; the
permissionless `settleAbandoned` covers the escrow after 10 days
(`test_departed_operator_escrow_is_recoverable_after_the_abandon_window`).

---

## 5. The seeded hypotheses, walked

### (a) Can any path pay twice? — **No.** The contradiction is exact.

Order: `escape()` → `settle()` → `confiscate()`.

1. 6 payers deposit: `total = 6_000_000`, `seatsPaid = 6`.
2. `escape(table)` at `t ≥ openedAt+24h`: passes `!settled && !escaped` and the clock; inside
   `_refundEscrow` it sets **`e.escaped = true`** and `e.total = 0`, credits `1e6` to each payer
   (`:293-305`).
3. `settle(w,b)` from the table: the first guard is `if (e.settled || e.escaped) revert
   EscrowClosed` (`:178`). **Reverts — no payee is ever recorded.** At the table level
   `PromptTable.settle` sees `state == ESCROW_ESCAPED`, so `escrowLive == false` and it never calls
   `VAULT.settle` at all (`PromptTable.sol:594, 616-624`).
4. `confiscate()`: the closed test is `released || confiscated || escaped` (`:251`). **Reverts**,
   so the settled branch at `:252` — the one that would credit every payer a second time — is
   unreachable. The branch requires `escaped == false`; step 2 requires `escaped == true`.

The same contradiction closes the other order: `settle` → `escape` (reverts `:288`), `settle` →
`confiscate` → `release` (reverts `:211`), `confiscate` → `settle` (reverts `:178`), `refund` →
`settle`/`escape` (reverts). `refund` does not name `confiscated`/`released` in its guard (`:279`),
but both states imply `settled || escaped` (`confiscate` past `:252` keeps `settled`; the
pre-settlement branch sets `escaped`; `release` requires `settled`), so the omission is
unreachable — checked as 4 implications, no path.

*Held by:* `test_escape_then_settle_then_confiscate_pays_each_payer_once`,
`test_confiscate_before_settle_then_settle_escape_refund_revert`,
`test_confiscate_after_settle_then_release_reverts`,
`test_referee_onfraud_after_escape_cannot_refund_again`.

### (b) Is the "escrow is already gone" branch behind the hands-still-stand gate? — **No, it is above it.**

At b9f0225 `escrowLive` is computed at `PromptTable.sol:594`, and the gate
`if (escrowLive && handCount < HANDS && alive > 1) revert ErrNothingToSettle` is at `:603`. The
ordering OPEN-FINDINGS reported for D3-01 (gate before branch) is gone. Reached with **zero state
surgery**: six live stacks, `handCount == 0`, sealed, then a permissionless `escape` — `settle()`
succeeds and emits `SettledWithoutPayout(0)`.

*Held by:* `test_escaped_escrow_lets_settle_finish_without_a_payout` and the control
`test_live_escrow_still_gates_settle_on_the_hands` (same state, escrow live → `ErrNothingToSettle`).

### (c) Can the escrow outlive the bond? — **Not on this tree; the two-hop resolves.**

- Hop 1: `_callAddress(TABLE, "VAULT()")` — `PromptTable` declares `IPromptVault public immutable
  VAULT` (`PromptTable.sol:134`), so the getter exists and returns 32 bytes.
- Hop 2: `FRAUD_WINDOW()` on that vault — a `public immutable uint64` (`PromptVault.sol:28`).
- `withdrawBond` then requires `now > max(settled+DISPUTE, settled+FRAUD)` (`:249-252`), and
  `release` requires both its own `FRAUD_WINDOW` and `canFinalize`'s strict `> DISPUTE_WINDOW`
  (`:212-213`, `:224`). Release opens at exactly `settled+FRAUD`; the bond opens one second later,
  so the asymmetry is one block and it favours the bond (AUD1-05).

Boundary, equal windows (7d/7d): at exactly `T+7d`, `release` → `NotFinal` and `withdrawBond` →
`NotFinal`; at `T+7d+1`, both succeed. Vault longer (14d/7d): at `T+7d+1` the referee says final but
the bond still refuses, and both open at `T+14d+1`.

*Held by:* `test_bond_waits_for_the_longer_of_the_two_windows`,
`test_at_the_exact_boundary_both_doors_stay_shut`,
`test_one_second_past_the_boundary_both_doors_open`,
`test_real_prompt_table_answers_both_hops` (both hops non-empty),
`test_withdrawBond_pays_the_operator_not_the_caller`.

### (d) Consent — **one seat, one table, non-replayable, inert after a close.**

A grant is keyed `_authorized[payer][table]` (`:55`) and consumed by the deposit that spends it
(`:159`), so replay needs a second grant. It survives `refund()` (which never touches `_authorized`)
but the closed escrow refuses the deposit, and it is not cross-spendable because the key includes
the table.

*Held by (8 tests):* `test_one_grant_pays_exactly_one_seat`,
`test_a_consumed_grant_cannot_be_replayed`, `test_grant_survives_cancel_but_cannot_be_spent`,
`test_grant_is_not_cross_spendable_between_tables`, `test_authorize_requires_the_tables_own_fee`,
`test_revoke_blocks_the_deposit`, `test_authorize_after_settle_is_inert`,
`test_allowance_alone_is_not_consent`.

### (e) Hostile tokens and unbounded loops — **reentrancy blocked; loops bounded; lossy tokens are not.**

- `withdraw` zeroes the balance before the transfer (`:315`), so a token reentering `withdraw`
  from its own `transfer` gets `NothingToWithdraw` (`test_reentrant_token_cannot_withdraw_twice`,
  1 reentry, 1 refusal).
- The verifier's `_send` to the prover (`:443`) is the only ETH callback; a contract prover that
  reenters `slash` and `withdrawBond` is refused by `nonReentrant` and the bond still forfeits once
  (`test_prover_receive_cannot_reenter_the_verifier`).
- `_payers[table]` cannot exceed 6: `deposit` checks `seatsPaid >= seatsExpected` and `open` caps
  seats at 6 (`:114`, `:154`). A seventh consent is granted but the deposit reverts `BadSeats`
  (`test_payer_list_is_bounded_by_the_six_seats`).
- `payoutTo` on a real path has length 1 (`PromptTable.sol:617-621`); the vault would accept a
  longer array only from the table itself (`test_release_loop_sees_the_single_payee_the_table_names`).
- The caller-supplied loops are `slash`'s `leaves` walk (`ReceiptVerifier.sol:342`) and
  `_findContentValue`'s scan of the body (`:514`); both are paid for by the prover and cannot block
  anyone else.
- A lossy token is the gap: AUD1-04.

### Verb × verb, twice each

`release` twice → `EscrowClosed`; `settle` twice → `EscrowClosed`; `escape` after `settle` →
`EscrowClosed`; `withdraw` with no credit → `NothingToWithdraw`; `slash` with no bond →
`InsufficientBond`; `slash` on a tampered chain → `BadRecord` with the bond intact;
`withdrawPenalties` from a non-treasury → `ZeroAddress` (a misnamed error, cosmetic). Seven checks,
one test each, all passing.

---

## 6. Unproven (with the reason)

1. **The two-hop fallback would let the escrow outlive the bond, but no collaborator on this tree
   triggers it.** `_escrowWindowEnds` returns 0 if the table answers neither `VAULT()` nor
   `vault()`, or if the vault's `FRAUD_WINDOW()` is empty (`ReceiptVerifier.sol:275-281`), leaving
   `DISPUTE_WINDOW` as the floor. With a 14-day vault and a 7-day dispute window the bond would
   leave seven days early and `release` would be blocked in that gap. Unreachable here: `PromptTable`
   exposes `VAULT()` and the only vault type exposes `FRAUD_WINDOW()` (asserted in
   `test_real_prompt_table_answers_both_hops`), and the verifier is deployed per table by the same
   deployer. It becomes real the moment a second table implementation is pointed at a verifier, and
   the fallback is *silent* by design. Reason it is not a finding against b9f0225: no reachable
   state.
2. **The economic weight of F2 is assumed away.** With F2 unpunishable at b9f0225 (C-01's open
   half), the bond does not underwrite a view fraud at all, so the extractable value for that class
   is the full escrow with zero forfeit. That is the known C-01 gap and is out of scope per the
   brief; it is stated here because §7's break-even numbers assume the court can decide every
   class.
3. **The release/confiscate race is ordering-dependent.** The boundary is deterministic (AUD1-05),
   but which transaction lands first in the boundary block is not something a Foundry test can
   settle. The consequence is tested; the race is not.

---

## 7. (f) Maximum extractable value vs the forfeit

One table, reference deploy: escrow `E = 6 × $1 = $6`; bond `B = 0.006 ETH`.

| ETH/USD | B in USD | E/B | break-even detection `p* = E/(E+B)` |
|---|---|---|---|
| $1,000 | $6 | 1.0 | 50% |
| $2,000 (e2e's own figure) | $12 | 0.50 | 33% |
| $3,000 | $18 | 0.33 | 25% |
| $6,000 | $36 | 0.17 | 14% |

- **At the e2e's 0.006 ETH the forfeit is 2–3× the escrow**, so a caught fraud is a net loss and
  the bond does its job for F3/F4. It stops doing so below **$1,000/ETH**.
- **At the floor (0.001 ETH) the bond is $2 at the repo's own price** and break-even is 75%: a
  floor-bonded table is profitable unless it is caught more than three times in four. This is
  AUD1-03.
- The maximum extractable from one rigged table is `E` — six entry fees, once; there is no re-entry
  (one registration per wallet, six seats). The bond is a *per-table capital cost*, not a per-fraud
  cost, so N tables mean N×$6 of exposure against N×$18 of refundable capital.
- A player's incentive to prove a fraud is 5% of `B` = `0.0003 ETH` ($0.60–$0.90). On Base the gas
  for a slash is cents, so the bounty is positive but small; it is not the deterrent — the bond is.

---

## 8. Notes, counts, and what was not touched

- `grep -rn bondOwner contracts/` → 1 (a comment). `AlreadyOwned` → 0. The F-2 attack recorded in
  DELTA-2 cannot exist at b9f0225.
- `PromptTable.settleAbandoned` exists and is permissionless; the D3-02 "permanent lock" is not
  reachable for the escrow at this commit (test in §4/AUD1-06).
- `creditOf` is cumulative and is never decremented by `withdraw()` (`:322-324`); a client must read
  it as "credited", not "withdrawable". Interface note only; no money at risk.
- No file outside `test/attack/aud1/` and `audit/AUD-1.md` was created or modified. No git state
  was changed; `git status` shows only untracked `.venv`, `lib/lib`, `audit/AUD-1.md` and `test/`.
- `via_ir` is on; every `vm.warp` in these tests uses an absolute `T0 + …` computed first.

---

## 9. Test inventory

| File | Tests | Result |
|---|---|---|
| `Money1_VaultPaths.t.sol` (`Money1VaultPaths`) | 12 | 12 pass |
| `Money1_VaultPaths.t.sol` (`Money1bTableSettle`) | 5 | 4 pass, 1 **fails** (AUD1-01) |
| `Money2_Bond.t.sol` | 10 | 8 pass, 2 **fail** (AUD1-02, AUD1-03) |
| `Money3_Consent.t.sol` | 8 | 8 pass |
| `Money4_Tokens.t.sol` | 4 | 3 pass, 1 **fails** (AUD1-04) |
| `Money5_RefereePulls.t.sol` | 5 | 5 pass |
| **Total** | **44** | **40 pass / 4 fail** |

The four failures are the four findings, each named `test_BUG_`, each asserting the property that
is violated — none asserts that the bug exists. Everything else is green on `b9f0225`, and the
project's own suite is unchanged: `forge test` with the default `FOUNDRY_TEST` → **204 tests, 0
failed**.
