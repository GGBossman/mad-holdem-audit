# ADR-0006 — The product is named Mad Holdem

Status: accepted, 2026-12-10

## Context

The working name was "Prompt Poker", and every guard file (the concept doc, the build prompt,
`docs/GOLDEN-PATHS.yaml`, the sim header) used it. ADR-0005 says a guard may not change without an ADR
in the same change, and renaming a guard is exactly such a change: the drift lock hashes the guard's
content, so a rename moves the hash without moving any rule.

Naming research (docs/NAMING.md) screened 76 candidates across six territories, checked domains by
registry NS lookup with known-taken controls, and screened web and ticker conflicts. Finalists were
Bluffwright, Tellsix, Promptholdem, AIFoldem and Mad Holdem.

## Decision

The product is **Mad Holdem**. The token leg is the existing MAD token on Base.

Why Mad Holdem over the alternatives:

- AIFoldem cannot use a $FOLD ticker (Interfold and Manifold Finance hold it); Mad Holdem reuses MAD.
- The verifier, escrow and receipt patterns already exist in MAD Bounty, so one brand covers both.
- "Fold" names the losing move; "Mad" fits a bluffing game.
- All eight checked domains were free, including .com.

Known costs, accepted: an Australian classification listing exists for "MAD Texas HoldEm Poker"
(trademark search required before launch); CMC/CG list unrelated MAD tokens, so "$MAD" search is shared;
the name does not say "AI" or "prompt", so the tagline carries it.

## Consequences

- Guard files renamed: `PROMPT-POKER-CONCEPT.md` → `MAD-HOLDEM-CONCEPT.md`,
  `BUILD-PROMPT-PROMPT-POKER.md` → `BUILD-PROMPT-MAD-HOLDEM.md`.
- Project home is `~/projects/mad-holdem`. Renaming the parent directory does not change any hashed
  guard content, but it does change every absolute path in the guards, so it is part of this ADR.
- No rule, number or format setting changed. `ci/gate.py --relock` after this commit records the new
  hashes; the FORMAT v1 table is byte-identical apart from the product name.
- The archived Mad Table is always written "Mad Table v1" to avoid confusion with Mad Holdem.
