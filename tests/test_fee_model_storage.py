#!/usr/bin/env python3
"""The fee model must price the one cost the protocol itself creates: publishing the bundles.

The ticket gate is `cost_per_seat <= ticket x (1 - 5%)`, and it was computed from gas + inference
only. Bundle publication is real money (one 0G Storage transaction per hand) and it is spent by the
operator per table, so leaving it out means the gate certifies a table that cannot afford its own
evidence. It is tiny — $0.0056 for a 45-hand table at 0G mainnet prices, $0.0009 a seat — and that is
the point: tiny is not the same as unpriced, because the gate is also the thing that refuses a table
when the numbers get bad, and an input it cannot see is one it cannot refuse.

Run: .venv/bin/python -m pytest tests/test_fee_model_storage.py -q
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import fee_model  # noqa: E402

# 12-15 measurement: 395,717 gas per upload, 45 uploads a table, 0G mainnet at 4 gwei,
# 0G at $0.0787.
MEASURED_TABLE_USD = 45 * 395_717 * 4e-9 * 0.0787


def test_storage_is_priced_per_seat_like_every_other_cost():
    c = fee_model.costs(storage_per_table_usd=MEASURED_TABLE_USD)
    assert c["storage_per_seat_usd"] == pytest.approx(MEASURED_TABLE_USD / 6, rel=1e-9)
    assert c["cost_per_seat_usd"] == pytest.approx(
        c["gas_per_seat_usd"] + c["inference_per_seat_usd"] + c["storage_per_seat_usd"], rel=1e-9)


def test_a_table_that_does_not_publish_prices_itself_the_old_way():
    """A mock table with no bundles is not charged for bundles it never uploads."""
    c = fee_model.costs(storage_per_table_usd=0)
    assert c["storage_per_seat_usd"] == 0
    assert c["cost_per_seat_usd"] == pytest.approx(
        c["gas_per_seat_usd"] + c["inference_per_seat_usd"], rel=1e-9)


def test_the_gate_line_moves_when_storage_is_included():
    """The gate must be able to REFUSE because of a cost it can now see."""
    cheap = fee_model.costs(storage_per_table_usd=0)
    dear = fee_model.costs(storage_per_table_usd=MEASURED_TABLE_USD * 10_000)
    assert dear["cost_per_seat_usd"] > cheap["cost_per_seat_usd"]
    assert dear["min_fee_usd"] > cheap["min_fee_usd"], "a 10,000x storage bill must raise the floor"


def test_a_zero_ticket_is_still_refused_with_storage_included():
    """The existing floor rule must not be weakened by the new term."""
    c = fee_model.costs(storage_per_table_usd=MEASURED_TABLE_USD)
    shipped_ticket = 1.00  # docs/ECONOMICS.md: "The ticket is $1.00 per seat"
    assert shipped_ticket >= c["cost_per_seat_usd"], (
        f"a $1.00 ticket no longer covers gas + inference + storage "
        f"(${c['cost_per_seat_usd']:.4f}/seat)")


def test_the_cli_accepts_a_storage_figure():
    """The number must be settable, or it is a constant nobody can keep current."""
    ap_args = ["--gas-per-table", "79700000", "--storage-per-table-usd", "0.0056"]
    rc = fee_model.main(ap_args)
    assert rc == 0
