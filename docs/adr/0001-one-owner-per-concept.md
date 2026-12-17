# ADR-0001 — One owner per concept, one canonical path

**Status:** accepted · 2026-12-10
**Law:** a concept has exactly one implementation. Callers use it. Duplicates are deleted, not deprecated.

## Context

Mad Holdem has three plausible places a game's rules can live: the contract, the runner, and the
sim. The archived Mad Table project demonstrated the cost of ambiguity — its UI re-derived state
from events and its prompt hash was computed by two call sites with different arguments, so a
table committed a hash nobody could match. Both were "working" code. Neither was canonical.

## Decision

| Concept | Owner | Everyone else |
|---|---|---|
| Poker rules (bet legality, pots, showdown) | `contracts/PromptTable.sol` | reads events, never re-derives |
| State → request bytes | `canon.py` | never assembles a request |
| Prompt_hash canonical form | `canon.py` (`prompt_hash`) | never hashes a prompt itself |
| Verification of a finished game | `pp-verify` | never trusted from the runner |
| Format constants | `sim/poker_sim.py` `FMT` | cited, never re-typed |

A second implementation is a bug even when it agrees, because agreement is not maintained.

## Consequences

- Adding a caller means importing the owner, not copying it. If the import is inconvenient, the
  owner is in the wrong place — move it, don't fork it.
- The UI may render a rule but may not compute one. If the UI needs a number the API doesn't
  carry, that is an API gap to fix, not arithmetic to add in the front end.
- `sim/` is a format study, not a rules reference. It stays canonical for *format constants* and
  is explicitly not canonical for rule legality; `tests/rules/` owns that.
