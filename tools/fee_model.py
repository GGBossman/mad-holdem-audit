#!/usr/bin/env python3
"""What a seat must pay to cover its share of gas plus inference.

The rule (operator, 2026-12-10): the registration fee must cover the gas an operator spends on the
table *and* the model inference for that seat, with a safety multiple. A table that charges less is
subsidised by the house every time it runs, which is not a business.

Measured input, this build: 232,837,539 gas for a full 45-hand table over 2,003 transactions
(`e2e/run_e2e.py --fraud-hand 7` on an anvil fork). Per seat that is gas_per_table / seats.

Everything is a knob because these are the numbers most likely to move: Base's gas price, the price
of ETH, the model's per-token price, and how many tokens a turn costs.

    python tools/fee_model.py --entry-fee 10 --gas-price-gwei 0.009 --eth-usd 3000

exit 0 when the fee covers the floor, 1 when it does not (so a deploy script can gate on it).
"""
from __future__ import annotations

import argparse
import json
import sys

# Measured on e2e/run_e2e.py after BATCH 2 (one transaction per turn, per-hand anchor). Two full
# 45-hand runs measured 79,677,573 and 82,319,190 gas (456 and 476 turns — the deck, and so the
# turn count, differs per seal). The model uses the larger: a fee floor must not flatter the cost.
GAS_PER_TABLE = 82_319_190
SEATS = 6
TURNS_PER_SEAT = 79          # 476 model turns / 6 seats (measured; the smaller run had 76)
TOKENS_PER_TURN = 1_600      # a ~6,000-char prompt plus a short move, tokenised
USD_PER_MTOK = 1.00          # a mid-tier hosted model; a frontier model is 5-30x

# Publishing a table's evidence is a cost the protocol creates, so the gate prices it. Measured
# 2026-12-15: 395,717 gas per hand-bundle upload on 0G Storage, 45 hands, 4 gwei, 0G at $0.0787.
# = 0.0056 USD a table. Nothing, and deliberately present anyway: the gate is what refuses a table
# whose numbers stopped working, and an input it cannot see is one it cannot refuse. Pass 0 for a
# table that publishes nothing (a mock).
STORAGE_GAS_PER_HAND = 395_717
STORAGE_HANDS = 45
STORAGE_GAS_PRICE_GWEI = 4.0
STORAGE_NATIVE_USD = 0.0787     # 0G, mainnet — Galileo is ~500x this and is not a pricing input
STORAGE_PER_TABLE_USD = (STORAGE_GAS_PER_HAND * STORAGE_HANDS
                         * STORAGE_GAS_PRICE_GWEI * 1e-9 * STORAGE_NATIVE_USD)


def costs(gas_per_table: int = GAS_PER_TABLE, seats: int = SEATS, gas_price_gwei: float = 0.009,
          eth_usd: float = 3000.0, turns_per_seat: int = TURNS_PER_SEAT,
          tokens_per_turn: int = TOKENS_PER_TURN, usd_per_mtok: float = USD_PER_MTOK,
          safety: float = 1.5, storage_per_table_usd: float = STORAGE_PER_TABLE_USD) -> dict:
    gas_total_eth = gas_per_table * gas_price_gwei * 1e-9
    gas_total_usd = gas_total_eth * eth_usd
    gas_per_seat = gas_total_usd / seats
    tokens_per_seat = turns_per_seat * tokens_per_turn
    inference_per_seat = tokens_per_seat / 1_000_000 * usd_per_mtok
    storage_per_seat = storage_per_table_usd / seats
    per_seat = gas_per_seat + inference_per_seat + storage_per_seat
    return {
        "gas_total_eth": gas_total_eth,
        "gas_total_usd": gas_total_usd,
        "gas_per_seat_usd": gas_per_seat,
        "inference_per_seat_usd": inference_per_seat,
        "storage_per_table_usd": storage_per_table_usd,
        "storage_per_seat_usd": storage_per_seat,
        "cost_per_seat_usd": per_seat,
        "min_fee_usd": per_seat * safety,
        "safety": safety,
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gas-per-table", type=int, default=GAS_PER_TABLE)
    ap.add_argument("--seats", type=int, default=SEATS)
    ap.add_argument("--gas-price-gwei", type=float, default=0.009)
    ap.add_argument("--eth-usd", type=float, default=3000.0)
    ap.add_argument("--turns-per-seat", type=int, default=TURNS_PER_SEAT)
    ap.add_argument("--tokens-per-turn", type=int, default=TOKENS_PER_TURN)
    ap.add_argument("--usd-per-mtok", type=float, default=USD_PER_MTOK)
    ap.add_argument("--safety", type=float, default=1.5)
    ap.add_argument("--storage-per-table-usd", type=float, default=STORAGE_PER_TABLE_USD,
                    help="bundle publication for one table; 0 for a table that publishes nothing")
    ap.add_argument("--entry-fee", type=float, default=None, help="the fee you intend to charge, USD")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    c = costs(args.gas_per_table, args.seats, args.gas_price_gwei, args.eth_usd,
              args.turns_per_seat, args.tokens_per_turn, args.usd_per_mtok, args.safety,
              args.storage_per_table_usd)
    if args.entry_fee is not None:
        c["entry_fee_usd"] = args.entry_fee
        c["pool_usd"] = args.entry_fee * args.seats
        c["cost_share_of_fee"] = (c["cost_per_seat_usd"] / args.entry_fee) if args.entry_fee else None
        c["covered"] = args.entry_fee >= c["min_fee_usd"]

    if args.json:
        print(json.dumps(c, indent=1))
    else:
        print(f"gas per table   {args.gas_per_table:,} @ {args.gas_price_gwei} gwei, ETH ${args.eth_usd:,.0f}")
        print(f"  gas total     {c['gas_total_eth']:.6f} ETH = ${c['gas_total_usd']:.2f}  "
              f"(${c['gas_per_seat_usd']:.2f} per seat)")
        print(f"  inference     {args.turns_per_seat * args.tokens_per_turn:,} tokens/seat @ "
              f"${args.usd_per_mtok:.2f}/M = ${c['inference_per_seat_usd']:.2f} per seat")
        print(f"  cost / seat   ${c['cost_per_seat_usd']:.2f}   × {args.safety} safety = "
              f"MIN FEE ${c['min_fee_usd']:.2f}")
        if args.entry_fee is not None:
            verdict = "COVERED" if c["covered"] else "UNDERWATER"
            share = c["cost_share_of_fee"]
            share_txt = f"{share * 100:.1f}% of the fee" if share is not None else "n/a"
            print(f"  fee ${args.entry_fee:.2f}  pool ${c['pool_usd']:.2f}  "
                  f"cost {share_txt}  -> {verdict}")
        if args.entry_fee is not None and not c["covered"]:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
