# ADR-0010 — A table's tier is a deploy parameter, not a governor's switch

**Status:** accepted · 2026-12-11

## Decision

Paid-ness is the deploy price. `PromptTable` takes `entryFee` in its constructor and stores it as
`ENTRY_FEE`; `_paid()` is `ENTRY_FEE > 0`. A table deployed with `0` escrows nothing and is a free
table for life; a table deployed with a fee is paid for life. There is no switch, no timelock, no
governor and no `setFreePlay`.

Deleted with the decision: `contracts/FreePlaySwitch.sol`, `contracts/Timelock.sol`,
`IFreePlaySwitch`, `setFreePlay`, `ErrNotGovernor`, the `GOVERNOR`/`SWITCH`/`TIER` immutables,
`TIER_FREE`/`TIER_PAID`, and golden path GP-11.

## Why

ADR-0007 chose a timelocked protocol switch so free play could be turned on and off without a
redeploy. That bought a two-way toggle at the price of the only admin surface in the system: a
governor, a timelock, a shared boolean every table reads, and a class of tests proving the governor
could do nothing else. The thing the switch controlled is a number the table already needs at
construction — the entry fee. Setting it to zero *is* free play, and the vault already handles a
zero-fee escrow without dividing by zero.

The verifiable-operator claim is stronger with the switch gone: there is no address that can move a
table's price, because the price is immutable and public. A free-play promotion becomes a deploy at
`entryFee = 0`, which is a visible event, not a flag flip inside one transaction.

## What it costs

- Turning free play on or off is a deploy, not a click. Accepted: a table is short-lived (45 hands)
  and the operator deploys one per game anyway, so the "switch" was only ever a convenience for the
  deploy script.
- Clients must read `ENTRY_FEE` (or `tier()`, which is derived from it) rather than a global flag.
  A client that hard-codes "the protocol is free this week" is wrong; there is no protocol-wide
  state to be wrong about.
- ADR-0007 is superseded. Its section in the concept doc is kept as the record of why the switch was
  tried; the mechanism it describes no longer exists.
