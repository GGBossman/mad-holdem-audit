# EVIDENCE PACK — Mad Holdem contract size / gas / open-findings panel (2026-12-13)

Every number below was measured in this repo today with `forge`. Do not estimate where a
measurement is given. Where a claim is unmeasured it is marked UNMEASURED.

## Repo

`/home/garvis108/projects/mad-holdem` — branch `main`. Solidity 0.8.34, Foundry, `foundry.toml`:
`optimizer = true`, `optimizer_runs = 200`, `via_ir = true`, `evm_version = "cancun"`.

Files: `contracts/PromptTable.sol` (1165 lines, 14 events, 32 custom errors),
`contracts/ReceiptVerifier.sol` (523), `contracts/PromptVault.sol` (354),
`contracts/lib/HandEval.sol` (192), `contracts/lib/Cards.sol` (42),
`contracts/interfaces/Types.sol`.

Tests: `forge test` = 156 passing. `pytest tests` = 174 passing + 51 subtests.
A golden-path gate (`ci/gate.py`) must print `GATE PASSED`; it locks 10 paths by file hash and
fails if a guard file changes without a `spec_version` bump.

## The hard constraint: EIP-170

Deployed runtime code limit is **24,576 bytes**. Measured today:

```
| PromptTable       | 23,704 runtime | 24,837 initcode | 872 spare | 24,315 margin |
| ReceiptVerifier   | (under limit, ~? ) |           |           |               |
| PromptVault       |  6,903 runtime |  7,427 initcode | 17,673 spare |             |
| lib/Cards         |     57 runtime (all-internal library, inlined into the table) |
| lib/HandEval      |     57 runtime (all-internal library, inlined into the table) |
```

**872 bytes of headroom.** The six fixes below are all competing for it.

Compiler-knob measurements (same source, only settings changed):

```
runs=200, metadata=ipfs      23,704 runtime   (baseline, 872 spare)
runs=1,   metadata=ipfs      23,634 runtime   (942 spare)  -> +70 bytes
runs=1,   metadata=none      23,593 runtime   (983 spare)  -> +111 bytes total
```

So **turning the optimizer down and stripping the metadata hash buys 111 bytes and costs runtime
gas.** Any answer that rests on compiler settings is refuted by measurement.

## The other hard constraint: gas

Measured on this build:

```
act()  (normal turn)      86,487 gas     (test budget: under 120,000)
actTimeout() (forced)    100,499 gas     (same budget)
45-hand e2e total     84,681,244 gas     ceiling 86,900,000 (brief 79.0M + 10%)
```

461 turns in a 45-hand e2e. **~2.2M gas of headroom** for the whole e2e, i.e. ~4,800 gas/turn.

Measured cost of the signature work ADR-0015 wants (scratch probe, exact same operations):

```
signature recovery + EIP-191 digest, byte-at-a-time hex (current ReceiptVerifier style): 42,088 gas/call
same, nibble-table hex:                                                                  30,181 gas/call
```
×461 turns = **13.9M (table hex) to 19.4M (if/else hex) gas** added to a run that already has
2.2M of headroom. **ADR-0015 as written cannot land on this deployment** without either moving the
check off the per-turn path or cutting gas elsewhere.

## What the protocol actually is (so the panel argues about the real thing)

Six seats, 45 hands, fixed-limit-style menu sizes, chips escrowed on-chain in a token.
The **operator** is a service (on this box) that asks a model for each decision and submits it.
The **TEE** (0G inference, ADR-0013) signs `"<sha256(request)>:<sha256(response)>"` as an
EIP-191 message (129-byte text). The TEE signer is independent of the operator — owner confirmed.
The **chain is the referee** (ADR-0004): it does not run the model; it holds escrow, enforces rules,
and pays out. Value at stake per table: a **$6 escrow** (6 seats × $1) and a **0.006 ETH bond**
posted by the operator, slashable on proven fraud.

Per turn, the operator calls
`act(kind, size, reqHash, respHash, sigHash)` — today `sigHash = keccak256(sig)` and **nothing
verifies it**. Each turn appends a 9-word leaf to a cumulative hash chain per hand:
`keccak(reqHash, respHash, modelId, paramsHash, turn, seat, kind, size, sigHash)`.
`chainOf[hand]` is the hand root; a hand's root must be non-zero before the table can settle.

Fraud classes the referee can hear (each requires the table already settled):
- **F2** the request body shown to the model held another seat's cards.
- **F3** the response was not signed by the TEE (`keccak256(sig) == leaf.sigHash` then recover).
- **F4** the recorded kind/size disagrees with the signed response body.

## The six open items the panel must resolve

1. **D1-1 (High) + R-05 (High)** — `act()` accepts an unvalidated `sigHash`, so an operator can
   anchor `keccak256("x")` and make F3 permanently unprovable; and a whole chain of invented hashes
   can be anchored and settled on. Fix agreed in principle (bind the signature), but the
   per-turn cost measured above breaks the gas budget.
2. **D1-2 (Medium)** — the leaf a body is matched to is chosen by `respHash` alone. Two leaves may
   share one. Current stopgap reverts `AmbiguousLeaf`, which is worse in one way: an operator can
   *make* a slash impossible by making evidence ambiguous.
3. **D3-01 (Medium)** — `settle()` checks `handCount < HANDS && alive > 1` **before** the
   `escrowLive` branch, so a mid-game escape leaves the table unsettleable and the bond locked.
   Proposed: reorder. Measured wrinkle: `PromptVault.confiscate` **refunds all payers** when
   `!e.settled`, so reordering alone lets `settle()` name a payout for an escrow that was already
   refunded, and a later confiscation refunds a second time. So the reorder must be paired with
   "do not name a payout once the escrow is gone".
4. **D3-02 (Medium)** — only the operator can `anchorHand`, so a departed operator locks the bond
   forever. Owner decision taken: an abandoned table becomes settleable by anyone after **10 days**
   of operator inactivity.
5. **F-2 (Medium)** — `depositBond` records the first depositor as `bondOwner`; a stranger's 1 wei
   makes the bond un-top-up-able, so `seal()` reverts forever and six paid registrations wait out
   `ESCAPE_DELAY`.
6. **F-4 / D3-03 (Low)** — `PromptVault.REFEREE` is single and `canFinalize` answers only for the
   one table the referee names, so a vault shared by two tables (or a wrong referee at deploy)
   strands the second table's escrow silently.

## Approaches already refuted (do not re-propose without new evidence)

- **Compiler settings** — 111 bytes, measured above.
- **"Just accept the gas"** for per-turn `ecrecover` — 13.9–19.4M over a 2.2M headroom.
- **Anchor-time signature recovery with no signature at all** — the contract never sees the
  signature, only its hash, so it cannot recover a signer at anchor time.
- **A shape check on `sigHash`** — keccak is not invertible; a hash cannot be told from a random one.
- **Skip the fix because the escrow is only $6** — the bond and the "chain is the referee" claim are
  the product, not the $6.

## Known constraints and rules the panel must respect

- Hard scope: **no frontend**, **no mainnet**, **no legal/regulatory work**. A **testnet (Base
  Sepolia)** deployment is in scope.
- `ci/gate.py` must keep printing `GATE PASSED`; a guard file that changes needs its `spec_version`
  bumped and the registry relocked in the same commit.
- ADR-0001 one owner per concept; ADR-0002 verifier independence; ADR-0003 golden paths change only
  with proof; ADR-0008 contract proofs run their suite; ADR-0011 per-hand anchor;
  ADR-0013 TeeML receipt is the trust root. ADR numbers 0004 and 0015 both exist for different
  decisions (a collision I am fixing — treat "the chain is the referee" as ADR-0004).
- Tests are the contract: 156 forge + 174 python, and a fix without a test that fails before it
  lands is not a fix.

## What the panel is being asked for

A concrete, buildable answer to: **how does this deployment carry all six fixes under 24,576 bytes
and inside 86.9M e2e gas — and which of the contract's 60 functions (26 external/public, 14 auto
getters, 14 events, 32 errors) should simply be deleted because the signature or the vault already
proves the thing they exist to prove?**

Each answer must state: the mechanism, the byte and gas arithmetic where measurable, what breaks,
and a one-line verdict (ADOPT / ADOPT-WITH-CHANGE / REJECT).
