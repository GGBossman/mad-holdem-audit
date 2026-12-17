# ADR-0009 — No on-chain ladder; standings are an indexer's job

**Status:** accepted · 2026-12-11

## Decision

The chain settles a table and stops there. `PromptTable.settle()` emits
`TableSettled(uint16 hands, uint32[6] chips)` and names the operator as the sole payee; it writes no
rank, no points and no score. Standings across tables are computed off-chain from `TableSettled`.

Deleted with the decision: `contracts/Ladder.sol`, `ILadder`, `ISettlementSource.creditOf`,
`PromptTable._ranking()`, `_groupEnd()`, `_payouts()`, `BPS_1/2/3`, `eliminatedAt`,
`eliminatedCount`, and the `rank`/`tier` fields of `TableSettled`.

## Why

The product is four things: escrow, deck/commitment anchoring, chips computed from validated
actions, and the move↔receipt binding. Everything else is a function of public chain data, and a
function of public data does not need its own contract. A ladder is exactly that function: given
`(table, settled, chips)` any indexer can rank seasons, apply WTA and duplicate-dealing rules, and
publish the result. Doing it on chain bought no verifiability — the points were a second copy of
numbers already in the settlement event — and cost an extra contract, an extra seam
(`ISettlementSource`) and an extra attack surface.

That surface had already produced a High finding (LD-1): the old `Ladder.record` trusted the
caller's own `settledAt()`/`tier()`, so a contract returning `(1, 1)` minted points. The fix made
the ladder read the vault, which worked — but the cheapest correct fix is to not have the ladder.

The tie-split rule (60/30/10 shared across ties) also disappears: with the whole escrow going to
the operator there is no player payout to split, so the property is vacuous rather than untested.

## What it costs

- There is no on-chain score to read. A standings page must trust an indexer's arithmetic, or
  recompute it from events. That is acceptable: the same page already trusts an indexer to list
  tables, and the inputs (`TableSettled`) are immutable and public.
- Rank is no longer in the settlement event. If a future product pays players again, the rank must
  come back — as a computed view off `chips`, or as a new event field with a spec bump.
- The golden-path registry loses GP-11, so the gate's registry-set check requires this ADR
  (ADR-0003 rule 4).
