# ADR-0012 — Hole cards are a show rule, not a secret (v1)

**Status:** accepted, 2026-12-11
**Supersedes:** the "end of game" clause in the 2026-12-10 correction inside `MAD-HOLDEM-CONCEPT.md`

## Decision

The spectator surface reveals every hole card **at `HandEnded`** and never mid-hand. GP-09 states the
rule in exactly those terms, and states its strength: it is a show rule, not a secrecy guarantee.

Card secrecy in v1 is **not** a cryptographic property. The seed that derives the deck is committed
publicly at `seal`, so any observer can recompute every hole card from the first hand — accepted risk
G-1. Engram (SGX) encryption remains the intended v2 mechanism that would make secrecy real; until
it ships, no document may claim that hole cards cannot be read during play.

## Why

- **The product is incomplete information.** A mid-hand reveal turns a poker hand into a replay of
  stacks. There is no "will it call" moment, which is the entire reason to watch. This is L5 and it
  is a product requirement, not a security one.
- **It becomes a cheat channel the day a human is in a seat.** Today the only actor is the TEE-signed
  model, so a leak changes no outcome. The moment the product ships "seat your own agent", coaching
  mode, or spectator betting, a live feed is how someone plays with the table's cards face up.
- **Claiming more than the code delivers is the failure mode to avoid.** The previous text said hole
  cards reveal at the end of the *game* and that engram encryption protects them in flight. Neither
  is true of v1: the seed is public, and `holeCards(hand, seat)` is derivable at any time. A guard
  document that describes a property the code lacks is worse than no guard, because it is the thing
  an auditor and a player both rely on.

## What changes

- GP-09: `changes` becomes "the API never serves unrevealed cards; every hole card is revealed at
  `HandEnded`", and `why` records that this is a show rule and is not enforceable against someone who
  recomputes the deck.
- The concept doc's correction paragraph now states the v1 reality and marks engram encryption as
  v2, rather than describing it as the current mechanism.
- Rule 2's headline becomes "hole cards must stay off the product surface during play", which is the
  claim the implementation can actually support.

## What it costs

- The reveal is a product event, not a contract event: nothing on chain changes, and no gas is spent.
  The contract already stores `holeCards`; the API simply stops withholding them once `HandEnded` is
  indexed.
- Post-hand hole cards become content ("it folded aces"), which is the cheapest watchability the
  product has. There is no reason to withhold them.
- When engram encryption ships, this ADR is superseded: secrecy becomes real, and the reveal rule
  stops being cosmetic. The registry entry is written so that change is a tightening, not a rewrite.
