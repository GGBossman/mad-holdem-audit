"""One-off: prove the planted F4 of live Galileo game 20261214T1721Z on-chain.

Mirrors e2e/run_e2e.py's slash block exactly (leaves, evidence encoding, preflight, asserts);
the run died before reaching it only because the prover burner was funded 0 0G.
model_id/params_hash are read from the table, not recomputed. Keys are never printed.
"""
import json
import sys
from pathlib import Path

ROOT = Path("/home/garvis108/projects/mad-holdem")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "e2e"))

from eth_abi import encode as abi_encode
from eth_account import Account
from eth_utils import keccak
from web3 import Web3

import canon
from runner import abi

RPC = "https://evmrpc-testnet.0g.ai"
TABLE = Web3.to_checksum_address("0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109")
VERIFIER = Web3.to_checksum_address("0x14a9999C9d10c861c48BD160d52cA175c1E007Fe")
RUN = ROOT / "e2e/runs/20261214T1721Z-abae4fd-0g-45h"
TIP = 100 * 10**9
FRAUD_HAND = 7

w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={"timeout": 60}))
table = w3.eth.contract(address=TABLE, abi=abi("PromptTable"))
ver = w3.eth.contract(address=VERIFIER, abi=abi("ReceiptVerifier"))
op_key = Path.home().joinpath(".secrets/mad-holdem-testnet.key").read_text().strip()
op = Account.from_key(op_key if op_key.startswith("0x") else "0x" + op_key)


def fees():
    base = w3.eth.get_block("latest").get("baseFeePerGas") or 0
    return {"maxPriorityFeePerGas": TIP, "maxFeePerGas": base * 2 + TIP}


def send(acct, tx):
    tx = {"from": acct.address, "nonce": w3.eth.get_transaction_count(acct.address, "pending"),
          "chainId": w3.eth.chain_id, **fees(), **tx}
    h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    r = w3.eth.wait_for_transaction_receipt(h, timeout=180)
    return h, r


model_id = table.functions.MODEL_ID().call()
params_hash = table.functions.PARAMS_HASH().call()
bond_before = ver.functions.bond().call()
print(f"state={table.functions.state().call()} hands={table.functions.handCount().call()} "
      f"settledAt={table.functions.settledAt().call()} bond={bond_before / 1e18} 0G "
      f"slashed={ver.functions.slashed().call()}")

bundle = json.loads((RUN / f"hand-{FRAUD_HAND:02d}.bundle.json").read_text())
entries = sorted(bundle["entries"], key=lambda e: e["turn"])
leaves = []
for e in entries:
    sig = bytes.fromhex(e["sig"][2:]) if e["sig"] not in ("", "0x") else b""
    leaves += [bytes.fromhex(e["req_hash"][2:]), bytes.fromhex(e["resp_hash"][2:]), model_id, params_hash,
               int(e["turn"]).to_bytes(32, "big"), int(e["seat"]).to_bytes(32, "big"),
               int(e["kind"]).to_bytes(32, "big"), int(e["size"]).to_bytes(32, "big"),
               keccak(sig) if sig else b"\x00" * 32]
planted_index = next(i for i, e in enumerate(entries) if e["turn"] == 1)
planted = entries[planted_index]
resp = bytes.fromhex(planted["response"][2:])
signed = canon.parse_response(resp)
recorded = (int(planted["kind"]), int(planted["size"]))
assert recorded != signed, "the planted move matches its response: nothing to prove"
print(f"hand {FRAUD_HAND} turn 1: response signs {signed}, table recorded {recorded}")

evidence = abi_encode(["bytes32[]", "uint256", "bytes", "bytes"],
                      [leaves, planted_index, resp, bytes.fromhex(planted["sig"][2:])])
data = ver.encode_abi("slash", args=[4, FRAUD_HAND, evidence])

prover = Account.create()  # a stranger: anyone may prove a fraud
est = w3.eth.estimate_gas({"from": op.address, "to": VERIFIER, "data": data})
need = int(est * 1.3) * fees()["maxFeePerGas"] * 2
h, r = send(op, {"to": prover.address, "value": need, "gas": 21_000})
assert r.status == 1
w3.eth.call({"from": prover.address, "to": VERIFIER, "data": data})  # preflight: names a revert
h, r = send(prover, {"to": VERIFIER, "data": data, "gas": int(est * 1.3)})
assert r.status == 1, f"slash reverted: {h.hex()}"
print(f"class 4 slash executed by a fresh stranger wallet: tx {h.hex()} (gas {r.gasUsed:,})")

assert ver.functions.bond().call() == 0, "the bond was not forfeited"
assert ver.functions.slashed().call(), "the slash did not land"
paid = w3.eth.get_balance(prover.address)
print(f"bond forfeited: {bond_before / 1e18} 0G; prover now holds {paid / 1e18:.4f} 0G")
print(f"state={table.functions.state().call()} vault escrow -> see PromptVault.escrowOf")
# Return the stranger's balance (reward + change) to the operator.
left = w3.eth.get_balance(prover.address) - 21_000 * fees()["maxFeePerGas"]
if left > 0:
    send(prover, {"to": op.address, "value": left, "gas": 21_000})
print("prover swept back to operator")
