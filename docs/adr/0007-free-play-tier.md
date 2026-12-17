# ADR-0007 — Free-play tier is a timelocked protocol switch

Status: superseded by ADR-0010 (the switch, its timelock and the governor are deleted; a table's
tier is its deploy price). Kept as the record of the decision and its reasoning.

## Context

A free-play tier was deferred item A4 in the concept doc. Stephen's requirement is explicit: a free tier he
can **activate or deactivate**. That makes it a governance surface, and governance surfaces need an ADR
because they are where a "verifiable operator" quietly stops being verifiable.

Three options were available:

1. Deploy a second vault with `fee = 0`. Legal today with no code change.
2. Leave it off and redeploy to enable it.
3. A switch on the table contract, read at registration.

## Decision

**Option 3: `PromptTable.setFreePlay(bool)`, governor-only, timelocked, logged**, and GP-11 is added to the
golden-path registry.

- Effective only after `FREE_PLAY_DELAY` (recommend 24h), emitting `FreePlayChanged(enabled, effectiveAt)`.
- `register()` reads the flag; a free table escrows nothing and its tier is fixed for the life of the table.
- **Unranked is enforced on-chain:** the ladder writes only from `settle()` on a paid table.
- Identical format, commitments, receipts and spectator surface. Only money is absent.
- The governor's entire surface is that one boolean: no settle, no slash, no pause, no escrow movement, no
  prompt access. Tests assert the **absence** of those entry points.
- Governor sits behind the existing timelock, not a bare EOA.

Ruled out: option 1 because the switch would live in frontend config rather than on-chain, so every client
would have to agree to honour it and none could prove it; option 2 because an immutable vault turns a
marketing toggle into a redeploy plus a new table contract.

## Consequences

- One boolean of centralisation is accepted and documented in the manual hash; the honest UI label says so.
- `PromptVault` must accept `fee = 0` escrow-free tables without dividing by zero in the fee path.
- Ladder queries must read the tier from chain, never from a frontend flag.
- Toggling free play does not touch a table already in play, in either direction.
