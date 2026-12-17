# STATE replay parity: pp-verify `_Replay` vs `PromptTable` (audit 2026-12-14)

Trigger: the first live 45-hand game on canon v6 (`758a754`) printed `VERDICT: FRAUD (MOVE, STATE)`.
MOVE was the planted F4, slashed on chain as designed. STATE (496 findings, hands 38-45) was the
verifier mis-replaying an honest table after seat 1 busted. Under ADR-0017 a verifier that accuses
an honest operator is a defect of the same weight as one that misses fraud: no bond moved (the
court has no STATE class), but any third party running pp-verify would have read fraud.

Method: every state transition in `contracts/PromptTable.sol` compared against pp-verify's
`_Replay` (written independently from BUILD-SPEC, ADR-0002). The contract is the authority; where
BUILD-SPEC disagrees with the contract, BUILD-SPEC is corrected.

## Divergences (contract line : replay behaviour : effect)

| ID | Rule | Contract | pp-verify replay | Seen live | Status |
|---|---|---|---|---|---|
| R1 | Busted seat at hand start | `_resetHand` :930: `folded = chips == 0`, `canRaise = !folded`, `allIn = false` | everyone `folded False`, `can_raise True`; a 0-chip seat renders `all_in` | **yes**, hands 38-45 | fixed `171fb37`; `test_r1_busted_seat_resets_folded_out_and_cannot_raise` (fails on `c6c19e5`) |
| R2 | Blind seats | `startHand` :398-406: SB = next seat **with chips** after the button, BB = next with chips after SB | SB = button+1, BB = button+2, dead seats included | **yes**, hands 41-42 | fixed `171fb37`; `test_r2_blinds_skip_busted_seats` (fails on `c6c19e5`) |
| R3 | Heads-up blinds | `startHand` :400: with 2 live seats the **button posts the SB** | always button+1 / button+2 | no (game ended 4-handed) | fixed `171fb37`; `test_r3_heads_up_button_posts_small_blind` (fails on `c6c19e5`) |
| R4 | Ante on a busted seat | `startHand` :408: ante only from seats with chips | ante loop subtracts `min(ante, chips)` from every seat (0 for a busted seat, so harmless) but adds `min(ante, chips)` to `hand_contrib` **after** subtracting, so a seat whose stack is at most the ante contributes 0 | latent | fixed `171fb37`; `test_r4_ante_from_a_short_stack_contributes_what_was_taken` (fails on `c6c19e5`) |
| R5 | Raise minimum over a sub-minimum bet | `_apply` :660: `minTo = bb` when `currentBet < bb`, else `currentBet + lastRaise` | always `currentBet + lastRaise` | latent (POKER-F6 path) | fixed `171fb37`; `test_r5_raise_over_a_sub_minimum_bet_completes_to_the_big_blind` (fails on `c6c19e5`) |
| R6 | Bet reopening | `_apply` :652: a bet reopens only when `streetContrib >= bb` (POKER-F5) | every bet reopens | latent (POKER-F5 path) | fixed `171fb37`; `test_r6_sub_minimum_bet_does_not_reopen_the_betting` (fails on `c6c19e5`) |
| R7 | `lastRaise` after a bet | `:646`: `streetContrib < bb ? bb : streetContrib` | same | agrees | agrees; covered by the differential |
| R8 | Uncalled bet return | `_resolveHand` :782 | not replayed; next hand seeds from the chain's `HandEnded` chips | agrees by design | agrees by design |

Two more contract rules the replay now enforces because the contract reverts without them, both
confirmed against the unit tests: a bet needs `currentBet == 0`, a raise needs `currentBet != 0`
and `canRaise[seat]`, and a check needs nothing owed. `canRaise` is **not** recomputed after the
blinds: `_resetHand` sets it to `!folded` and `startHand` never touches it, so a short blind that
empties a stack keeps `can_raise` true until it acts — the contract's behaviour, matched rather
than "corrected".

R4-R6 are not hypothetical: they are the exact rules POKER-F5/F6 (`1ecdbcd`) changed in the
contract. The verifier was never updated to match, which is the same drift class as the envelope
menu vs runner (`2421440`). R1 also needs the seat list: a busted seat is published as
`state 'out', folded True, can_raise False`, and the replay must produce the same.

## Fix shape (pp-verify only; no contract, canon or runner change)

- `_Replay.__init__`: `folded[s] = chips[s] == 0`; `can_raise[s] = not folded[s]`; `all_in` all False.
- `_post_blinds`: live = seats with chips > 0; SB/BB by next-live walk from the button; heads-up
  button posts SB; ante only from live seats, contribution = the amount actually taken.
- `apply` BET: reopen only when `street_contrib[seat] >= bb`.
- `apply` RAISE: `min_to = bb if current_bet < bb else current_bet + last_raise`; refuse
  (`to <= current_bet`) exactly where the contract reverts.
- The first actor and every next actor follow the contract's `_nextNeedingAction` order
  (pp-verify currently takes the actor from the recorded move; confirm it still does, so no
  actor-order rule is needed in the replay).

## Acceptance

- One planter-style unit test per row R1-R6, each built from a state the contract actually
  produces, and each failing on `758a754`'s pp-verify.
- A **differential test**: drive the real contract on anvil (or the forge harness) through
  scripted hands that bust a seat, reach heads-up, post antes from a short stack, and make a
  sub-minimum all-in bet followed by a raise; record the chain's view at every turn; assert
  pp-verify's replay reproduces every field. This is the permanent guard: a future contract rule
  change that pp-verify does not learn fails here, not in a live game.
- Live 45-hand rerun prints exactly one FAIL (the planted MOVE) and `VERDICT: FRAUD (MOVE)`.

## Coverage of the guard (2026-12-14)

`tests/test_state_replay_parity.py` is the permanent differential, in two layers:

- One test per row, each building the state from `contracts/PromptTable.sol`'s own rules (`Table`
  in the test file, line-referenced) and comparing every field the verifier checks, plus the live
  bet and the last raise the view does not carry. All six fail on `c6c19e5`'s pp-verify.
- `test_random_tables_agree_on_every_field_after_every_move`: 60 seeded tables across every level
  and with busted, short and deep stacks, random buttons and random legal moves, compared after
  every move including the ones the contract refuses.
- The mock 45-hand e2e (`--fraud-hand 7 --port 8581`) is the chain-driven guard as it stands: 454
  published views, `STATE` PASS, exactly one FAIL (the planted MOVE), `VERDICT: FRAUD (MOVE)`.

## Differential against the real contract (2026-12-15)

`tests/test_pp_verify_vs_chain.py` is the piece this section used to name as missing. It starts
anvil (port 8650), deploys the shipped stack the way `e2e/run_e2e.py` does — MockERC20, the
`HandEval` library, `PromptVault`, `PromptTable` (linked), `ReceiptVerifier` — registers six
seats, seals, and plays 45 hands by calling `act()` directly as the operator: no model, no
prompt rendering. At every turn, before and after each move, it reads the chain's own views
(`chips`, `contribOf`, `streetContribOf`, `foldedOf`, `actionState`, `liveActor`, `liveStreet`,
`boardOf`, `turnIndex`) and asserts `_Replay` reproduces every one of them; a disagreement names
the field, the hand, the turn, the seat and the contract's value. It also builds a bodies file
and runs the shipped `pp-verify --rpc` executable over the same table, requiring its STATE check
to pass — the class agreeing is not the same as the executable agreeing.

Measured on 2026-12-15: **163 before/after comparisons, 7,804 field checks over hands 1-45,
243.6 s wall** (the file's two tests: 246.9 s). No pp-verify divergence was found: `_Replay`
matched `actionState`, `contribOf`, `streetContribOf`, `foldedOf`, `chips`, `boardOf`,
`liveActor`, `liveStreet`, `turnIndex`, `currentBet`, `lastRaise`, `raiseCount`, `pot` and the
per-seat `state` label at every step of the game.

Covered on chain: (a) seats busted to zero and the next hands publish them folded/out with
`can_raise` false; (b) blinds posted by live seats, dead seats skipped; (c) heads-up, the button
posted the small blind; (f) a full re-raise bumped `raiseCount` and reopened the betting;
(g) a mined-out turn recorded as a fold by `actTimeout`, and the replay agreed; (h) showdown
resolved hands and `settle()` reached `Finished` after every hand was anchored.

**Not covered on chain:** (d) an ante taken from a seat holding fewer chips than the ante, and
(e) a sub-minimum all-in bet followed by a raise. Neither is reachable by scripted play on this
deployment: the level schedule is compiled into `_levelOf` (not a constructor argument), and a
stack cannot be walked below the big blind with `act()` because every bet or raise is either
pot-scaled or all-in — the smallest remainder a drain can produce at level 3 is about 1,100
chips. `tests/test_pp_verify_vs_chain.py::test_uncovered_scenarios_are_named` skips with exactly
that reason. Both rules stay covered by `tests/test_state_replay_parity.py::test_r4_*`,
`test_r5_*` and `test_r6_*` against the contract-rule table, which remains the only guard for
them.
