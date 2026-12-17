# Mad Holdem — what a seat must pay

> **STALE INPUT, flagged 2026-12-14.** The inference line below assumes 600 in / 200 out tokens per
> turn. The shipped 0G lane sends `max_tokens` 1500 with no `reasoning_effort`, and live turns used
> 127–1,448 completion tokens (`docs/TEE-LANE-BLOCKER.md`). The gas figures predate the ADR-0017
> removals. Re-derive from `docs/LIVE-LANE-MEASUREMENT.md` before quoting a per-seat cost.
>
> What that measurement actually says, so nobody re-derives it from this file: **99 of 103 calls
> answered; 9 of the 99 answers (9.1%) were empty** (`docs/LIVE-LANE-MEASUREMENT.md:52–53`, `:74`),
> and **p90 latency was 46.7 s** against the 90 s clock, with 21.2% of answered calls over 30 s
> (`:60`). An empty answer is not a free turn: it burns the whole 1500-token budget and is recorded
> as a malformed move, which the seat auto-checks or folds (`:74–78`) — so the cost model must price
> paid-but-empty turns, and the time they consume. Nothing else in this file has been re-priced: the
> table below is still the 600/200 model.

Operator rule (2026-12-10): **the ticket must cover gas plus inference per seat, after the protocol
fee.** A table that charges less than it costs is a subsidy, and a subsidy hides a broken product
behind the house's balance sheet. Every number below is measured or taken from a stated assumption;
none is a target someone hoped for.

## The formula

```
cost_per_seat = gas_per_seat + inference_per_seat
gas_per_seat  = (gas_per_table × gas_price_gwei × 1e-9 × eth_usd) / seats
inference_per_seat = turns_per_seat × (in_tokens × usd_per_m_in + out_tokens × usd_per_m_out) / 1e6
# modelled on glm-5.3-flash, the pinned TeeML listing: $0.15/M in, $0.50/M out
gate:  cost_per_seat <= ticket × (1 - PROTOCOL_BPS / 10_000)      PROTOCOL_BPS = 500 (5%)
floor: ticket_min = cost_per_seat / (1 - PROTOCOL_BPS / 10_000)
```

The ticket is **$1.00 per seat**. No safety multiple is applied at this price: the gate is the line
the deploy refuses to cross, and the fee model still prints its 1.5× "min fee" as a quote for other
price points (D-17).

## Measured, this build (BATCH 2, one transaction per turn)

| Quantity | Value | Where it comes from |
|---|---|---|
| Gas for a full 45-hand table | **82,319,190** | `e2e/run_e2e.py --fraud-hand 7`, 686 txs incl. deploy (a second run measured 79,677,573 over 456 turns; the deck differs per seal, so the model uses the larger) |
| Gas for deploy + six seat registrations | 11,621,969 | same run |
| Gas for the game (476 turns + hand/street transitions) | 70,697,221 | same run, ≈ 149k per turn **including** `startHand` and the showdown |
| Gas for one `act` (median, 3,547 calls) | **79,217** | `forge test --gas-report` |
| Gas for one `showdown` (median) | 367,683 | same |
| Gas for one `startHand` (median) | 142,245 | same |
| Seats | 6 | `Constants.SEATS` |
| Turns per seat | 79 | 476 / 6 (76 in the smaller run) |

Before BATCH 2 the same table cost 241,837,539 gas over 2,003 transactions, because every turn was
four writes (`beginTurn`, `postReceipt`, `publishBody`, `act`) and `postReceipt` alone was 224k.
`act` is now the whole turn (ADR-0011).

## At 0.009 gwei and $3,000 ETH

```
gas total        82,319,190 × 0.009 gwei = 0.000741 ETH = $2.22   ($0.37 per seat)
inference        79 turns/seat × (600 in + 200 out) @ $0.15/M in, $0.50/M out
                                                                   ($0.015 per seat)
cost per seat    $0.39
ticket           $1.00 → $0.95 net per seat after the 5% fee
floor            $0.39 / 0.95 = $0.41 per seat
```

**$1.00 covers it with 2.0× headroom** — the cost is 49.7% of the ticket, leaving $0.50 of each
seat's fee for the house before the protocol fee. There is no pot and no rake: the whole escrow is
the operator's, held for the fraud window and then released minus the protocol fee.

## At what gas price does $1.00 stop covering the cost?

Holding ETH at $3,000 and inference at $0.13/seat, cost per seat reaches $1.00 at **0.0212 gwei**
(about 2.4× the 0.009 gwei the model assumes). At 0.02 gwei the cost is already $0.95 — exactly the
net ticket. Above 0.0212 the deploy gate refuses the table: the ticket is the price, so a busier
chain means no table rather than a subsidised one.

## Sensitivity (cost per seat, USD, at the measured gas)

- Gas price 0.009 gwei → $0.50 · 0.02 gwei → $0.95 · 0.0212 gwei → $1.00 · 0.05 gwei → $2.18
- ETH $3,000 → $0.50 · $10,000 → $1.36 (gas leg only, same gwei)
- Model $1/M tokens → $0.13 · $15/M tokens → $2.27

The gas leg still dominates at any realistic model price, which is why the one-transaction turn is
the change that mattered: it cut the table from 241.8M to ~80M gas.

## How it is enforced

1. **`tools/fee_model.py`** computes the cost and the floor from any inputs and exits non-zero when a
   proposed fee is under the floor. It is the single source of the arithmetic.
2. **`e2e/run_e2e.py`** reads the live gas price, prints the per-seat split and the derived floor,
   and **refuses to deploy** unless `cost_per_seat <= entry_fee × (1 - 5%)` (D-17). A deploy cannot
   quietly subsidise, and the check runs on every network, fork included. The fork runs with its fee
   market pinned to 0.009 gwei so the gate measures the number the model states.
3. The contract cannot enforce this: it has no USD oracle and no gas-price view. The check lives in
   the deploy path, where a human decision is made, and the decision is recorded in `deployments/`.

## Storage: publishing a table's evidence (added 2026-12-15)

Every hand's bundle is uploaded to 0G Storage at settlement (ADR-0019), so the operator pays for it
and the gate prices it. Measured, not assumed:

| Input | Value |
|---|---|
| Gas per hand-bundle upload | 395,717 |
| Hands a table | 45 |
| 0G mainnet gas price | 4 gwei |
| 0G price | $0.0787 |
| **Storage per table** | **$0.0056** |
| **Storage per seat** | **$0.00093** |

This is a deliberate 0.09% of the ticket — but it is in `tools/fee_model.py` as
`STORAGE_PER_TABLE_USD` and in the gate, because the gate is what refuses a table whose numbers
stopped working, and an input it cannot see is one it cannot refuse. `--storage-per-table-usd 0`
prices a table that publishes nothing (a mock).

**Do not price against Galileo.** The same 45 uploads cost ~35 0G on 0G's testnet, because Galileo
quotes 20× its enforced gas floor and bills 80% of the gas LIMIT (see `docs/0G-INFRA-ISSUES.md`).
Mainnet is the pricing input; the testnet bill is a testing cost, not a unit cost.

## What an audit needs before it starts

There is no audit scope document yet. An external auditor needs, at minimum: the target commit, the
contract list with sizes (`PromptTable` 20,864 B runtime, `PromptVault` 7,200 B, `ReceiptVerifier` and
the rest), the trust boundaries stated as invariants rather than prose, the accepted-findings list
with WHY each is accepted (`audit/OPEN-FINDINGS.md` "Closed by ADR-0017"), and a reproducible way to
run every proof (the gate + `forge test` + `pytest`). Two of those exist. The scope document does not,
and neither does a frozen commit — auditing `main` while it moves wastes the engagement.

A block to state plainly: **1 open finding (CANRAISE-1, Low, one-line fix, needs a redeploy)**. Landing
it before the audit batch means the auditor reviews code that will not change under them; landing it
after means paying them to review a line that changes.

## What the fee does not cover

- **The verifier's bond** (operator capital, returned whole unless a proven fraud forfeits it). One
  bond per table, `REQUIRED_BOND_WEI` ≈ $6.00 of ETH at the deploy-time price, not a slice per turn
  (ADR-0011). The constructor now enforces `MIN_BOND_WEI = 0.001 ETH` and a deploy-time ETH
  conversion, so R-03 is fixed in code; the live Galileo table carries `REQUIRED_BOND_WEI` = 6.0
  0G, verified against the contract's own getter on 12-15.
- **Slashing gas** — a slash is ~78k gas (median, 24 calls), paid by whoever proves the fraud; the
  prover keeps 5% of the bond.
- **Settlement and payout release** — included in the measured 79.7M above.

## The honest sentence for a player

> Your $1.00 entry covers the gas this table burns and the model tokens your seat consumes (about
> 50% of the ticket, plus the 5% protocol fee), and the rest stays with the house — there is no prize
> pool and no rake. If the chain is busy enough that $1 no longer covers the cost, the table does not
> run: the fee is checked against live gas before it opens.
