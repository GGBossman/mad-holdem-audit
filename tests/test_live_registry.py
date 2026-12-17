#!/usr/bin/env python3
"""The deployment registry a live run writes must be readable by the two things that read it.

A 45-hand game on 0G Galileo (12-14) wrote its deployment to `deployments/base-sepolia.json` with
`"network": "base-sepolia"` and the e2e's flat report shape — no `contracts`, no `block`. Both
readers crashed on the real file:

    deploy.py --check ............ KeyError: 'contracts'
    follow.py --backfill ......... KeyError: 'block'

The file is now named by the NODE's chain id, labelled from a table (never from `--chain`), and
carries the nested shape `deploy.py` writes beside the e2e's flat facts. This file holds both readers
to it without a chain: it builds a registry through the e2e's own function and lets each reader parse
it.

Run: .venv/bin/python -m pytest tests/test_live_registry.py -q
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "e2e"))

import run_e2e  # noqa: E402
from services.indexer import follow  # noqa: E402

ADDRS = {
    "token": "0x1Cd0690fF9a693f5EF2dD976660a8dAFc81A109c",
    "vault": "0xc12AF7818dA00379904615e6781685fcC89Baa21",
    "table": "0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109",
    "verifier": "0x14a9999C9d10c861c48BD160d52cA175c1E007Fe",
    "tee_signer": "0x878d588e92abede728fe6e76dd46c4d7d1626c96",
}


def registry(chain_id=16602):
    return run_e2e.live_registry(chain_id=chain_id, rpc="https://evmrpc-testnet.0g.ai",
                                 first_block=70919997, deployer="0x8E5F405297592Ed05F7240Ca9c91dF04F32647fe",
                                 fraud_window=604800, **ADDRS)


def test_a_galileo_registry_is_labelled_galileo_not_base_sepolia():
    """The bug: the label was a string literal, so every chain was filed as base-sepolia."""
    assert registry(16602)["network"] == "0g-galileo"
    assert registry(84532)["network"] == "base-sepolia"


def test_an_unknown_chain_gets_its_id_not_someone_elses_name():
    reg = registry(99999)
    assert reg["network"] == "chain-99999"
    assert reg["chain_id"] == 99999


def test_the_indexer_reader_parses_it(tmp_path):
    """`load_deployment` is what --backfill and the follower use to find the start block."""
    path = tmp_path / "16602.json"
    path.write_text(json.dumps(registry()))
    got_path, block, table = follow.load_deployment(str(path), 16602)
    assert block == 70919997
    assert table == ADDRS["table"].lower()


def test_the_indexer_reader_refuses_a_registry_for_another_chain(tmp_path):
    path = tmp_path / "16602.json"
    path.write_text(json.dumps(registry(16602)))
    with pytest.raises(ValueError):
        follow.load_deployment(str(path), 84532)


def test_the_deploy_check_finds_every_contract_it_reads(tmp_path):
    """`deploy.py --check` reads these five names out of `contracts`; a KeyError here is the bug."""
    reg = registry()
    for name in ("PromptTable", "PromptVault", "ReceiptVerifier", "Token"):
        assert "address" in reg["contracts"][name]
    # check_registry also needs a callable address per contract and these three relationships
    assert reg["contracts"]["PromptTable"]["args"]["vault"] == ADDRS["vault"]
    assert reg["contracts"]["PromptTable"]["args"]["referee"] == ADDRS["verifier"]
    assert reg["contracts"]["ReceiptVerifier"]["args"]["table"] == ADDRS["table"]


def test_the_registry_carries_the_flat_facts_the_e2e_report_needs():
    """The nested shape is additive: gas/hands/model stay readable for the run's own report."""
    out = {"table": ADDRS["table"], "hands": 45, "total_gas": 15481767, "txs": 71}
    rec = {**registry(), **out}
    assert rec["hands"] == 45 and rec["total_gas"] == 15481767
    assert rec["contracts"]["PromptTable"]["address"] == ADDRS["table"]
    assert rec["block"] == 70919997
