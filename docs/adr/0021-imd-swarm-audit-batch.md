# ADR-0021 — The IMD swarm audit batch: seven fixes, and where AUD3-F4 now ends

**Status:** accepted · 2026-12-17 (owner: Stephen approved the fix batch)
**Law:** a finding the external swarm proved against the tagged code is reproduced first and
either fixed with a test or refused in writing; nothing here is a new enforcement layer.

## Context

`imd.fun` job `88614145` (four specialist agents, then a judge) audited the public mirror of tag
`v0.9.0-audit` (`5b9c12c`). Seven findings, all new against `audit/FINDINGS.tsv`: two high, two
medium, three low. Each is reproduced in `tests/contracts/ImdAudit.t.sol`, which fails at
`5b9c12c` and passes after this batch.

## Decisions

1. **IMD-1 (high) — a slash that lands while `onFraud()` runs out of gas locks the escrow. Fix.**
   `_forfeit` reports with an unchecked `TABLE.call(onFraud())`. A gas limit existed where the
   slash landed (bond gone, `slashed = true`) and the confiscation inside the same call failed;
   `release` then reverts `NotFinal`, `escape` reverts `EscrowClosed`, and nothing can retry.
   `_forfeit` now reverts `InsufficientGas` when `gasleft() < ON_FRAUD_GAS_FLOOR` (750k; measured
   need ~600k at that point, 728k of transaction gas) so the whole slash rolls back and can be
   sent again.
   **This is where the accepted AUD3-F4 ends.** AUD3-F4 accepted an uncapped `onFraud` grief on
   the premise "the slash still lands inside EIP-150's 1/64". That premise covers a table that
   burns gas; it does not cover the slash *landing* while the confiscation fails. A gas-starved
   slash is now refused instead of half-applied.
   Rejected: a permissionless retry of confiscation (new external function, storage and state
   reads against the `PromptTable` bytecode budget, for the same guarantee); a post-call 1/63
   check alone (the table frame returns its own 1/64, so it cannot see the shortfall).
2. **IMD-2 (high) — the F2 cards read trusted the first `"content":"` in the body. Fix.** The
   read assumed `messages[0]` is the system entry "by construction", but the accused operator
   authors the body: a decoy user message first, or a second system message, hid foreign cards
   from the court (`NoViolation`). The content string must now close into `,"role":"system"}`
   and the needle `"role":"system"` must occur exactly once. Quotes inside a JSON string are
   escaped, so a player's strategy cannot manufacture either.
3. **IMD-3 (medium) — `cancel()` reverted forever after a permissionless `escape`. Fix.** One
   guard, `VAULT.state == ESCROW_OPEN`, the same one `settle()` and `settleAbandoned()` carry.
4. **IMD-4 (medium) — the court's move grammar was wider than canon's. Fix.** The size character
   accepts only `0..3`/`F` (a lower-case `f` read as 15), and the two-byte `\n` terminator is
   accepted only in the JSON document form; the bare form takes a literal newline. Same shape as
   AUD3-F1: an anchored illegible reply is the operator's violation, not `NoViolation`.
5. **IMD-5 (low) — the orphan pot carry went to the best live hand overall. Fix.** The carry now
   goes to the winner set of the highest layer that actually paid, split, the odd chip in button
   order — the rule every other layer already uses. `Σ chips` is conserved either way; the
   allocation was wrong for a short all-in against a deeper live seat, and on a tie.
6. **IMD-6 (low) — one unmatched seat was handed a turn on which it could fold a called pot.
   Fix.** When at most one non-folded seat is not all-in and it has matched the live bet, the
   board runs out (`street = 3`, no actor) — after any action and at the deal.
7. **IMD-7 (low) — a raise to a full bet over a short shove did not reopen. Fix.** The street
   tracks `fullBet` (the level of the last full bet or raise; `bb` preflop, 0 on a later street);
   a raise is full when `to - fullBet >= lastRaise`. This changes the pinned R5 expectation: a
   raise to 25 over a 7-chip shove with bb 20 is now a full raise (`lastRaise` 25,
   `raiseCount` 2). The test asserts the corrected value.

## What was refused

Nothing. All seven are reproduced and fixed; none touches a product decision (the seats are
prompts, the house does not profit from a pot, and no new on-chain check was added beyond the
gas floor in `_forfeit`).

## Consequences

- `tests/contracts/ImdAudit.t.sol` is the proof for the batch; `pp-verify`'s replay and the
  state-parity oracle carry the same full-bet and run-out rules, and the fixture is regenerated.
- GP-04, GP-05 and GP-06 bump their `spec_version` (PromptTable and ReceiptVerifier are guards).
- The gameplay effect is: no value lands in a pot by a fold; a short all-in cannot win chips it
  did not stake; a checker facing a full bet may raise again; a fraud proven with the right gas
  always refunds the payers.
