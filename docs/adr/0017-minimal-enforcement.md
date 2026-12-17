# ADR-0017 — Minimal enforcement: replay plus bond, nothing else on chain

**Status:** accepted · 2026-12-13 (owner: Stephen)
**Law:** the chain holds the money, anchors what happened, enforces the betting rules, and lets a
stranger turn a replayable proof into a forfeited bond. Every other check lives off chain, and
code that does not serve one of those four jobs is removed.

Read this before proposing any new check, contract branch, test family or audit lens. It exists
because the same questions were re-opened every session once context was lost.

## The game, as the code must model it

- **Seats are prompts, not players.** After registration and seal, nobody at the table makes a
  decision. The six strategies are locked, screened at registration (`restrict.py` plus an AI
  screen), and the operator runs every inference call and every transaction.
- **The operator therefore has full control once the game starts.** A game that is running
  honestly always finishes; it can stop only if the operator stops it.
- **The operator does not profit from who wins.** There is no pot: the whole escrow goes to the
  operator whatever the result (ADR-0009, ECONOMICS). Biasing a hand earns the operator nothing
  at the table.

## The incentive check (numbers from `docs/ECONOMICS.md` and `e2e/run_e2e.py`)

| Actor | Honest payoff | Best cheat and what it gains | Cost if caught |
|---|---|---|---|
| Operator | ticket $1.00 × 6, minus 5% fee, minus cost $0.39/seat ≈ **$3.36 per table** | serve a cheaper model: inference is **$0.015/seat**, so under $0.09 per table | bond 0.006 ETH (≈ $12–18) + the whole escrow refunded to payers + reputation |
| Player | the game they paid for | none after lock: their only input is the prompt | — |
| Stranger | 5% of the bond (≈ $0.60–0.90) per proven fault | — | Base gas for one `slash`, cents |

A cheat gains at most cents and risks the bond plus the table's revenue. So the honest operator
is the equilibrium. The protocol's job is only to keep that true: (1) never fine an honest
operator, and (2) keep "a stranger can prove and collect" real for the faults that matter.

## What stays on chain (the four jobs)

1. **Escrow.** Fees are held and released after the fraud window, and refunded on a proven fault.
   Exits exist only for a vanished operator: `cancel` (never filled), `escape`, `settleAbandoned`.
2. **Anchor.** One transaction per turn folds the hashes of what the model saw, what it answered
   and its signature into a per-hand root (ADR-0011). That root is what makes the game replayable.
3. **Rules.** `act` refuses an illegal bet, so the chip ledger is correct by construction.
4. **Court and bond.** `ReceiptVerifier.slash` checks one anchored turn against the published bytes
   and forfeits the bond. It runs only when someone files a proof, so it costs nothing per turn.

## What lives off chain

- **pp-verify** replays every hand from the bundle plus the anchored roots and reports any
  difference. It does the full check. The court collects only the provable subset.
- **Prompt screening** happens at registration. The contract does not police strategy content.
- **Standings, collusion statistics and reputation** come from an indexer (ADR-0009).

## The test for any new code

A change is accepted only if it does one of the following:

- (a) stops an honest operator being fined, locked out of its bond, or stripped of its fee;
- (b) lets a stranger prove AND collect a fault that changes the chip ledger, the cards a seat saw,
  or the model that answered. Detection alone belongs in pp-verify.

If it does neither, it does not go on chain, and existing code that does neither is deleted. A
guard against players acting mid-game is always rejected, because there are none. Never answer a
finding by adding a second check for something one check already proves.

## Decisions taken under this rule (2026-12-13)

- **AUD1-01, escape during a slow game: two constants, no new machinery.** The escape clock starts
  at deploy, so play must begin early enough that the longest legal game (554 turns × 90 s =
  13.85 h) ends before 24 h. Two lines do it: the constructor rejects `REG_SECONDS > 8 hours`
  (8 h + 13.85 h leaves ~2 h for hand anchors and `settle`; 10 h left 9 minutes), and `seal`
  refuses after `OPENED_AT + REG_SECONDS`, so a late seal cannot bypass the cap. Because a full
  table can then no longer seal once the window closes, `cancel` accepts a full table too (it
  refunds every seat). Rejected: re-arming the vault clock at `seal`, because that strands the
  payers of a full table that never seals.
- **D3-01/02, settling after an escape: no change.** With the rules above, `escape` is reachable
  only when the operator has stalled, so the operator is not honest on liveness, and
  `settleAbandoned` returns its bond after `ABANDON_WINDOW`. No new branch is needed.
- **D1-1, a withheld signature preimage: an accepted, documented limit.** pp-verify reports it;
  the bond cannot collect it. Act-time signature checks cost 30–42k gas per turn (14–19M per
  table, measured) against 84.4M used of an 86.9M ceiling, so they do not fit. What it could hide
  is a model swap worth under $0.09 per table. Revisit only if a check costing under ~2M per table
  appears.
- **KIND_RAISE double clamp: not a bug.** `PromptTable.sol:704` refuses the under-raise (Foundry
  probe, 2026-12-13).
- **AUD2-01, a stranger's `cancel()` strands the bond: fix.** It fails test (a), because an honest
  operator whose table did not fill loses its bond for ever.
- **AUD2-02, a finished table still accepts a turn: no fix.** No money moves, and only the
  operator's own record is affected.
- **AUD1-03 (bond size), AUD1-04 (fee-on-transfer token), AUD3-F4 (prover gas grief), DELTA-2 F-4
  (shared vault): deploy-time or accepted.** Guard them in the deploy script (no bytecode), or
  state them as limits. No contract code.

## Not removed by this rule (product decisions, not enforcement)

- **`showCard`: REMOVED by owner decision (2026-12-13).** This section first kept it; the owner
  reversed that. Letting the operator choose to reveal a player's card is a house power real poker
  forbids — the house may show its own cards at showdown or muck, never a player's. It is deleted
  with `shown[6]`, the `CardShown` event, `shownOf`, BUILD-SPEC G-8, the indexer's `shown_cards`
  table and its `hole_cards` endpoint. It may return later as an AI-chosen action inside MOVE, as a
  separate spec; that is the only form in which a player's card is theirs to show.
- **Commit-reveal of seat secrets: REMOVED by owner decision (2026-12-13).** This section first
  kept it pending a decision; the owner decided. The operator sees every revealed secret before it
  calls `seal`, so the ceremony never stopped operator grinding of the deck — the fixed `rnd` and
  the public seed are what make the deck replayable. The seed is now
  `keccak256(abi.encode(blockhash(block.number - 1), SEED_SALT))`, which moved pp-verify's SEED
  check, the fixture, the e2e and the seat record at once (commit `dad584b`).

## Consequences

- The cleanup that follows this ADR deletes code, tests and documents that serve none of the four
  jobs, and archives superseded documents under `docs/archive/` so they cannot be read as current.
- The audit register records findings closed by this rule as `closed by ADR-0017`, with the reason,
  rather than leaving them open.
