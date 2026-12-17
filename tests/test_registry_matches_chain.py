#!/usr/bin/env python3
"""A registry must be checkable against the CHAIN, not only against itself.

Found 12-15: `deployments/16602.json` recorded six constructor arguments that the deployed contracts
do not have (a `vault` and a `referee` from an unrelated earlier run, and a `tee_signer` from a third).
`deploy.py --check` passed it with "0 problems" because it only proves that (a) each recorded address
has code and (b) the four addresses reference each other. So the registry -- the document a player is
told to read before paying -- could disagree with the chain about who the operator, the signer and the
vault are, and the check designed to catch that said nothing.

The rule: every constructor argument the registry records, for which the contract exposes a getter,
must equal the contract's answer. A value the registry records and the chain contradicts is a lie
regardless of who typed it, and the shape `check_registry` reads must be the shape a real deploy
writes (addresses nested under "contracts", args as a flat dict of scalars).

Run: .venv/bin/python -m pytest tests/test_registry_matches_chain.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import deploy  # noqa: E402

OP = "0x8E5F405297592Ed05F7240Ca9c91dF04F32647fe"
TEE = "0x878d588e92abedE728fE6E76dd46C4d7d1626c96"
TOKEN = "0x1Cd0690fF9a693f5EF2dD976660a8dAFc81A109c"
VAULT = "0xc12AF7818dA00379904615e6781685fcC89Baa21"
TABLE = "0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109"
VERIFIER = "0x14a9999C9d10c861c48BD160d52cA175c1E007Fe"


class Call:
    """Mimics web3's function call object: `.call()` returns the value."""
    def __init__(self, value): self._value = value
    def call(self): return self._value


class FakeFns:
    def __init__(self, values): self._values = values
    def _call_for(self, name):
        def invoke(*args, **kwargs):
            if name not in self._values:
                raise RuntimeError(f"no getter {name}")
            return Call(self._values[name])
        return invoke
    def __getitem__(self, name): return self._call_for(name)
    def __getattr__(self, name):
        if name.startswith("_"): raise AttributeError(name)
        return self._call_for(name)


class FakeContract:
    def __init__(self, values): self.functions = FakeFns(values)


class FakeCode:
    def __init__(self, n): self._n = n
    def __len__(self): return self._n


class FakeEth:
    """Answers get_code and contract().functions.X().call() from a per-address table."""
    def __init__(self, by_address): self._by = by_address
    def get_code(self, address, *a, **k):
        return FakeCode(len(self._by.get(address, {})) or 1)
    def contract(self, address=None, abi=None, **k):
        return FakeContract(self._by.get(address, {}))


class FakeW3:
    def __init__(self, by_address): self.eth = FakeEth(by_address)


CHAIN = {
    VAULT: {"TOKEN": TOKEN, "REFEREE": VERIFIER, "FEE_BPS": 500, "ESCAPE_DELAY": 86400,
            "FRAUD_WINDOW": 604800, "TREASURY": OP},
    TABLE: {"TOKEN": TOKEN, "VAULT": VAULT, "REFEREE": VERIFIER, "TEE_SIGNER": TEE,
            "OPERATOR": OP, "ENTRY_FEE": 10**18, "REQUIRED_BOND_WEI": 6 * 10**18,
            "TURN_SECONDS": 90, "REG_SECONDS": 3600, "SEATS": 6, "HANDS": 45,
            "MODEL_ID": bytes.fromhex("ab" * 32), "PARAMS_HASH": bytes.fromhex("cd" * 32),
            "CANON_VERSION": bytes.fromhex("ef" * 32), "SEED_SALT": bytes.fromhex("12" * 32)},
    VERIFIER: {"TABLE": TABLE, "TEE_SIGNER": TEE, "REQUIRED_BOND_WEI": 6 * 10**18,
               "DISPUTE_WINDOW": 604800, "TREASURY": OP},
}


def registry(table_args=None, vault_args=None, verifier_args=None):
    return {
        "chain_id": 16602, "block": 70919997, "deployer": OP,
        "contracts": {
            "Token": {"address": TOKEN, "args": {}},
            "PromptVault": {"address": VAULT, "args": vault_args if vault_args is not None else {
                "token": TOKEN, "treasury": OP, "referee": VERIFIER, "fee_bps": 500,
                "escape_delay": 86400, "fraud_window": 604800}},
            "PromptTable": {"address": TABLE, "args": table_args if table_args is not None else {
                "token": TOKEN, "vault": VAULT, "operator": OP, "referee": VERIFIER,
                "tee_signer": TEE, "entry_fee": 10**18, "required_bond_wei": 6 * 10**18,
                "turn_seconds": 90, "registration_seconds": 3600,
                # `build_registry` writes these too; a registry missing them is the 12-15 shape.
                "model_id": "ab" * 32, "params_hash": "cd" * 32,
                "canon_version": "ef" * 32, "seed_salt": "12" * 32}},
            "ReceiptVerifier": {"address": VERIFIER, "args": verifier_args if verifier_args is not None else {
                "table": TABLE, "treasury": OP, "tee_signer": TEE,
                "required_bond_wei": 6 * 10**18, "dispute_window": 604800}},
        },
    }


def check(reg):
    return deploy.check_registry(FakeW3(CHAIN), reg, quiet=True)


def test_an_accurate_registry_has_no_problems():
    assert check(registry()) == 0


def test_a_registry_that_names_the_wrong_vault_is_a_problem():
    """The 12-15 defect: the recorded vault was an address from another run entirely."""
    n = check(registry(table_args={"vault": "0x8d974D3FD008D6D67995fB9deBc2Da505d6ADd35",
                                   "referee": VERIFIER, "tee_signer": TEE}))
    assert n >= 1, "a registry naming a vault the contract does not point at must fail the check"


def test_a_registry_that_names_the_wrong_operator_is_a_problem():
    assert check(registry(table_args={"operator": "0x0000000000000000000000000000000000000001",
                                      "vault": VAULT, "referee": VERIFIER,
                                      "tee_signer": TEE})) >= 1


def test_a_registry_that_names_the_wrong_tee_signer_is_a_problem():
    """The signer decides which receipts count; a wrong one invalidates every proof."""
    assert check(registry(verifier_args={"table": TABLE, "tee_signer": OP,
                                        "required_bond_wei": 6 * 10**18,
                                        "dispute_window": 604800})) >= 1


def test_a_registry_that_names_the_wrong_fee_is_a_problem():
    """The fee is what a player pays. A registry that misreports it is a pricing lie."""
    assert check(registry(table_args={"entry_fee": 1, "vault": VAULT, "referee": VERIFIER,
                                      "tee_signer": TEE})) >= 1


def test_a_registry_that_omits_an_argument_is_not_silently_accepted():
    """Omission is how the defect looked on arrival: four args present, five missing."""
    assert check(registry(table_args={"vault": VAULT})) >= 1


def test_checking_a_registry_does_not_need_the_network_to_agree_with_itself():
    """A chain that answers with a value the registry does not record is a problem, not a crash."""
    w3 = FakeW3({TABLE: {"VAULT": VAULT}, VAULT: {}, VERIFIER: {}, TOKEN: {}})
    assert deploy.check_registry(w3, registry(), quiet=True) >= 1
