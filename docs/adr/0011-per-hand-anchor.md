# ADR-0011 — One anchor per hand: a turn is one transaction, and the bond is the table's

**Status:** accepted · 2026-12-11
**Law:** every turn's hashes are anchored in its hand's root, a third party reproduces that root
from the published bundle, and a proven fault forfeits one bond — the table's.

## Context

The first paid build gave every turn its own on-chain receipt: `beginTurn`, `postReceipt`,
`publishBody`, `act`. It was 241.8M gas for a 45-hand table and 2,003 transactions, of which
`postReceipt` alone was 224k. The receipt registry also needed a bond slice per live turn, a
body-publish window, a release grace period, and F5 — "no body inside the window" — as the only
reason the window existed.

None of that bought new provability. `PromptTable._apply` was already folding each turn's
`(reqHash, respHash, modelId, paramsHash, turn, seat, kind, size)` into one rolling hash per hand,
and that hash was already written to `chainOf[hand]` at hand end. The registry was a second copy
of hashes the hand root already committed to, priced at three transactions per turn.

## Decision

1. **A turn is one transaction.** `beginTurn` is deleted; `act` advances the turn counter, owns the
   deadline (set by `startHand`, `advanceStreet` and each `act`), appends the leaf, and anchors the
   hash pair as given. `actTimeout` is the only other way a turn can happen.
2. **The anchor is per hand.** `receiptChainOf(hand)` is the root of the hand's turns in order.
   The runner publishes `hand-NN.bundle.json` at hand end: one entry per turn with the leaf
   preimage, the request body, the response body and the signature. pp-verify rebuilds the chain
   from the bundle and compares it to the root.
3. **`ReceiptVerifier` is a per-table bond and a dispute court.** `depositBond()` payable, one
   `bond` balance, `withdrawBond` open only after `settledAt + DISPUTE_WINDOW`. `slash(class, hand,
   evidence)` takes the hand's leaf list, recomputes the chain, requires it to equal
   `receiptChainOf(hand)`, then applies F1–F4 to the leaf the body identifies. Any proven fault
   forfeits the whole bond: 5% to the prover, 95% to `penalties[TREASURY]`
   (a pull-payment claim; see "The bond remainder goes to the treasury" below). Players are
   refunded from the vault escrow, not from the bond.
4. **`seal` requires the bond.** A paid table may not open play until `tableBondOf(this) >=
   ENTRY_FEE * SEATS`. `TEE_SIGNER` becomes a `PromptTable` immutable and the verifier's only F3
   source; the registry lookup is gone from the verifier (the interface stays in `Types.sol`).
5. **F5 is deleted.** A body nobody published is no longer a slash. `settle()` requires every hand
   to be anchored (`ErrHandNotAnchored`), so an unanchored hand blocks the operator's payout while
   `PromptVault.escape` keeps the players' refund path open.
6. **`confiscate` works before settlement.** A fraud proven mid-game refunds the payers and marks
   the escrow escaped; the settled path is unchanged.

## Why

- **The price.** 241.8M → 79.7M–82.3M gas for a 45-hand table (measured, 661–686 transactions). A
  turn is ~79k instead of ~390k. At 0.009 gwei and $3,000 ETH that is ~$0.49 per seat, which is what
  makes a $1.00 ticket cover its costs with room to spare (D-17).
- **The proof was already there.** The hand root commits to every leaf; the registry's per-turn
  rows added no hash that the root did not already contain. What a dispute needs is the root, the
  bundle, and one signature check — all of which the verifier still does.
- **One bond is simpler to reason about.** A per-turn slice made the operator float
  `turns × SLICE` and made release windows part of the game's liveness. One table bond is posted
  once, checked once at `seal`, and forfeited at most once.
- **F5 had become the tail wagging the dog.** Its window forced a release grace, a lock, and a
  `releaseMany` batch. The settlement gate gives a stronger guarantee (no payout without every hand
  anchored) with one require.

## What it costs

- **No per-turn on-chain row.** A third party cannot enumerate a table's turns from the chain; it
  needs the bundle. That is the same trust boundary as before (bodies were never on chain), but the
  registry at least named every turn. pp-verify now fails a hand whose bundle is incomplete rather
  than skipping it, so the loss is visible, not silent.
- **F5 is not an on-chain slash class.** A missing body cannot be slashed; it makes the hand
  unprovable and, through `settle`, unpaid. A cheat that only withholds bodies after settlement is a
  reputation finding, not a bond forfeit.
- **The bond is all-or-nothing.** A tiny fault forfeits the whole table bond. That is deliberate —
  the bond, not the escrow, is what a cheat loses — but it means the bond must be sized as
  insurance (one entry fee per seat), not as a per-turn deposit.
- **`voidHand` is deleted, not kept.** It had no caller after F5's removal, and because a voided
  hand leaves `chainOf[hand] == 0` it would have tripped the new `settle` gate permanently. Dead
  code that bricks settlement is worse than a missing escape hatch; a future dispute class adds its
  own path.
- **F1 (equivocation) is retired.** Its evidence was a signature over a response that is *not*
  anchored, which an honest retry can produce — the class punished disclosure, not equivocation.
  The anchor commits to exactly one response per turn, so a second answer cannot be played.
- **The bond remainder goes to the treasury, not a players' pool.** `penalties[table]` had no
  caller, so 95% of every forfeit would have stranded. It is now `penalties[TREASURY]`, a
  pull-payment claim, which is also the owner's stated rule: forfeits go to the treasury for later
  redistribution. Players are made whole by the vault refund, not by the bond.

## What still holds

- Every turn's hashes are anchored: the hand root is a hash chain over every leaf, and `settle`
  refuses a table with an unanchored hand.
- A third party recomputes the record from the bundle: request hash, response hash, the `MOVE|k|s`
  prefix, the leaf, the chain, and the TEE signature over `(reqHash, respHash, modelId, hand, turn,
  seat)`.
- The one server-gated door is still `act` (ADR-0004); every other transition is permissionless
  once its precondition holds.
