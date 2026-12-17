# ADR-0004 — The chain is the referee; every irreversible act has a permissionless escape

**Status:** accepted · 2026-12-10
**Law:** money moves only under a rule the contract can evaluate, and something anyone can call can
always reach a terminal, funds-releasing state.

## Context

Two failure modes are established from the archived Mad Table build:

1. **A server-only door past the point of no return.** If only the operator's key can advance the
   game past a commitment, a vanished operator leaves escrow stuck. Mad Table solved this with a
   permissionless `deal()` and permissionless `nextRound`/`finalize`, proven by a dead-server test
   that kills the server and still reaches `Finalized` from an arbitrary observer.
2. **Paying the operator for a game that never happened.** A rule that forfeits every seat's fee
   when fewer than two players reveal is a rule that pays the house for failure. The refund rule has
   to distinguish "no game was possible" from "you sat out a game that could have dealt".

For Mad Holdem the same discipline applies with a stronger reason: the operator also runs the
inference, so the operator is both referee's assistant and player-facing service.

## Decision

1. **Exactly one server-gated door is permitted:** starting the turn clock. Everything else —
   dealing, round advance, finalise, release, refund, cancel — is callable by anyone once its
   precondition holds. `tests/DeadServerEscape.t.sol` proves it and must keep passing.
2. **Pull payments only.** The vault credits; recipients withdraw. A reverting recipient cannot
   block settlement or finalisation.
3. **Refunds beat forfeits.** No game possible (fewer than two seats able to reveal, or a table that
   never filled) means every seat is refunded in full. Only a seat silent in a game that could have
   dealt forfeits, and the forfeit goes to the operator.
4. **Constructor guards reject illegal configs at deploy time,** not at play time: a payout table
   that ranks a worse hand above a better one, or a fee that overflows on the sixth payment, fails
   the deploy rather than the game.
5. **No owner, no setter, no pause** on game logic. Changing a price means deploying a new vault and
   pointing the next table at it.

## Consequences

- Any new state transition must answer: *can a stranger reach a funds-releasing terminal state
  without us?* If no, the design is rejected regardless of how convenient the shortcut is.
- The turn clock being server-gated is a real dependency on liveness. It is named in the product
  label — "verifiable operator: trustless about outcomes, centralised about liveness" — rather than
  hidden.
