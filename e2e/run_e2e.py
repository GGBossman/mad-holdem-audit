#!/usr/bin/env python3
"""End-to-end: a real 45-hand table on an anvil fork of Base Sepolia.

Deploys the whole system, seats six wallets, plays a full game through the runner, plants one
fraudulent move, slashes it with the bonded verifier, settles the escrow, and reports gas.

    .venv/bin/python e2e/run_e2e.py [--port 8547] [--fraud-hand 7]

The fork (not the live testnet) is deliberate: no spend and no key creation are allowed in this
session (hard constraints in BUILD-PROMPT-MAD-HOLDEM.md). Every transaction is real EVM execution
against Base Sepolia's chain state; the only thing a live run adds is a funded test wallet.

Each run keeps its own evidence in `e2e/runs/<RUNID>/` (UTC minute, short commit, lane, hands —
e.g. `20261214T1402Z-789bdd2-0g-45h`), created fresh and never reused; `e2e/artifacts` is a
symlink to the newest one. No earlier run is ever deleted. See e2e/run_dirs.py.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# run_dirs.py sits beside this script; make the import work however the script is started.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_dirs import (  # noqa: E402
    ArtifactsDirInUse,
    create_run_dir,
    point_latest,
    prepare_artifacts_dir,
    run_id,
    short_commit,
    write_run_json,
)

import canon  # noqa: E402
import cards  # noqa: E402
from eth_abi import encode as abi_encode  # noqa: E402
from eth_account import Account
from eth_utils import keccak, to_canonical_address, to_checksum_address
from web3 import Web3

from runner import Chain, MockModel, MockTee, ReceiptTee, Runner, ZeroGModel  # noqa: E402

OUT = ROOT / "out"
ANVIL_MNEMONIC = "test test test test test test test test test test test junk"
SEAT_MNEMONIC = ANVIL_MNEMONIC
SEAT_KEYS: list | None = None
MODEL_NAME = "mock/policy-v1"


def artifact(name: str) -> dict:
    return json.loads((OUT / f"{name}.sol" / f"{name}.json").read_text())


def link_bytecode(art: dict, libraries: dict[str, str]) -> str:
    """Substitute library addresses into a build artifact's `__$<hash>$__` placeholders.

    `PromptTable` reaches `HandEval` by DELEGATECALL, so its creation bytecode carries a 20-byte
    link reference. Deploying it unlinked fails in the EVM with an invalid opcode, which reads as
    an unrelated bug, so every placeholder must be filled and the result must contain none.
    """
    obj = art["bytecode"]["object"]
    refs = art["bytecode"].get("linkReferences", {})
    for source, libs in refs.items():
        for lib, entries in libs.items():
            if lib not in libraries:
                raise SystemExit(f"{source}:{lib} needs a library address, none supplied")
            addr = libraries[lib].lower().removeprefix("0x")
            if len(addr) != 40:
                raise SystemExit(f"{lib}: not a 20-byte address: {libraries[lib]}")
            for entry in entries:
                start = 2 + entry["start"] * 2  # "0x" prefix, then hex nibbles
                obj = obj[:start] + addr + obj[start + 40:]
    if "__$" in obj:
        raise SystemExit("bytecode still carries an unresolved library placeholder")
    return obj


def rlp_encode_address_nonce(address: str, nonce: int) -> bytes:
    """CREATE address = keccak(rlp([sender, nonce]))[12:] — needed to break the table/referee cycle."""
    def enc_int(n: int) -> bytes:
        if n == 0:
            return b"\x80"
        if n < 0x80:
            return bytes([n])
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return bytes([0x80 + len(b)]) + b

    body = b"\x94" + bytes.fromhex(address.lower().removeprefix("0x")) + enc_int(nonce)
    if len(body) < 56:
        payload = bytes([0xC0 + len(body)]) + body
    else:
        lb = len(body).to_bytes((len(body).bit_length() + 7) // 8, "big")
        payload = bytes([0xF7 + len(lb)]) + lb + body
    return keccak(payload)[12:]


# Live chains the e2e can target. The contracts are chain-agnostic (Cancun EVM); only the id,
# the fork upstream and the fee floor differ. Measured 12-14: docs/CHAIN-GAS-COMPARISON.md.
# W0G is not one of our artifacts, so it has no ABIfile. Only these calls are ever made on it.
W0G_ABI = [
    {"name": "decimals", "type": "function", "stateMutability": "view", "inputs": [],
     "outputs": [{"type": "uint8"}]},
    {"name": "balanceOf", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "a", "type": "address"}], "outputs": [{"type": "uint256"}]},
    {"name": "deposit", "type": "function", "stateMutability": "payable", "inputs": [],
     "outputs": []},
    {"name": "approve", "type": "function", "stateMutability": "nonpayable",
     "inputs": [{"name": "s", "type": "address"}, {"name": "v", "type": "uint256"}],
     "outputs": [{"type": "bool"}]},
    {"name": "transfer", "type": "function", "stateMutability": "nonpayable",
     "inputs": [{"name": "to", "type": "address"}, {"name": "v", "type": "uint256"}],
     "outputs": [{"type": "bool"}]},
]

CHAINS = {
    "base-sepolia": {"chain_id": 84532, "fork_url": "https://sepolia.base.org"},
    "0g-galileo": {"chain_id": 16602, "fork_url": "https://evmrpc-testnet.0g.ai"},
}
# The registry a live run writes is named from the NODE's chain id, never from --chain, so a
# Galileo game can no longer be filed as base-sepolia. Labels only ever come from this table.
CHAIN_LABELS = {spec["chain_id"]: name for name, spec in CHAINS.items()}

SEATS = 6  # six seats, fixed by the protocol (deploy.py SEATS)
PRIORITY_FEE_WEI = None  # set from --priority-fee-gwei; None = min(node tip, gas price)


def fees(w3) -> dict:
    """EIP-1559 fees for one tx. A fixed tip (Galileo's 100 gwei floor) or the old rule."""
    gas_price = w3.eth.gas_price
    if PRIORITY_FEE_WEI is None:  # unchanged rule: never tip more than the quoted gas price
        return {"maxPriorityFeePerGas": min(w3.eth.max_priority_fee, gas_price),
                "maxFeePerGas": gas_price * 2}
    base = (w3.eth.get_block("latest").get("baseFeePerGas") or 0)
    return {"maxPriorityFeePerGas": PRIORITY_FEE_WEI, "maxFeePerGas": base * 2 + PRIORITY_FEE_WEI}


class Deployer:
    def __init__(self, w3: Web3, key: str):
        self.w3 = w3
        self.acct = Account.from_key(key)
        self.gas: list[int] = []

    def nonce(self) -> int:
        return self.w3.eth.get_transaction_count(self.acct.address, "pending")

    def send(self, tx: dict) -> dict:
        tx.setdefault("from", self.acct.address)
        tx.setdefault("nonce", self.nonce())
        tx.setdefault("chainId", self.w3.eth.chain_id)
        if "gas" not in tx:
            est_tx = {k: tx[k] for k in ("from", "to", "data", "value") if k in tx}
            tx["gas"] = int(self.w3.eth.estimate_gas(est_tx) * 1.3)
        for k, v in fees(self.w3).items():
            tx.setdefault(k, v)
        signed = self.acct.sign_transaction(tx)
        h = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        r = self.w3.eth.wait_for_transaction_receipt(h, timeout=300)
        if r.status != 1:
            raise RuntimeError(f"deploy tx failed: {h.hex()}")
        self.gas.append(r.gasUsed)
        return r

    def encode(self, address: str, name: str, fn: str, *args) -> bytes:
        c = self.w3.eth.contract(address=to_checksum_address(address), abi=artifact(name)["abi"])
        return bytes.fromhex(c.encode_abi(fn, args=list(args))[2:])

    def deploy(self, name: str, *args, value: int = 0, libraries: dict[str, str] | None = None) -> str:
        art = artifact(name)
        bytecode = art["bytecode"]["object"]
        if libraries:
            bytecode = link_bytecode(art, libraries)
        c = self.w3.eth.contract(abi=art["abi"], bytecode=bytecode)
        tx = c.constructor(*args).build_transaction(
            {
                "from": self.acct.address,
                "nonce": self.nonce(),
                "chainId": self.w3.eth.chain_id,
                **fees(self.w3),
                "value": value,
            }
        )
        r = self.send(tx)
        return r["contractAddress"]

    def call(self, address: str, name: str, fn: str, *args):
        c = self.w3.eth.contract(address=to_checksum_address(address), abi=artifact(name)["abi"])
        return getattr(c.functions, fn)(*args)

    def tx(self, address: str, name: str, fn: str, *args, value: int = 0) -> dict:
        return self.send(
            {
                "to": to_checksum_address(address),
                "data": self.encode(address, name, fn, *args),
                "value": value,
            }
        )


Account.enable_unaudited_hdwallet_features()


def account(i: int) -> Account:
    if SEAT_KEYS is not None:
        return Account.from_key(SEAT_KEYS[i])
    return Account.from_mnemonic(SEAT_MNEMONIC, account_path=f"m/44'/60'/0'/0/{i}")


def _w0g_call(w3, w0g: str):
    """Encoded calldata for a W0G function; W0G has no artifact, so never route it through encode()."""
    def _fn(name: str, *args) -> str:
        c = w3.eth.contract(address=Web3.to_checksum_address(w0g), abi=W0G_ABI)
        return c.encode_abi(name, args=list(args))
    return _fn


def _wrap(w3, acct, w0g: str, amount: int) -> None:
    """Seat-side wrap: native coin -> W0G, one tx, signed by the seat key."""
    c = w3.eth.contract(address=Web3.to_checksum_address(w0g), abi=W0G_ABI)
    tx = c.functions.deposit().build_transaction({
        "from": acct.address, "value": amount,
        # Estimated: 0G bills 80% of the limit (a flat 120k cost 96k for a 21-48k wrap).
        "gas": int(w3.eth.estimate_gas({"from": acct.address, "to": c.address, "value": amount,
                                        "data": c.encode_abi("deposit", args=[])}) * 1.3),
        "nonce": w3.eth.get_transaction_count(acct.address, "pending"),
        "chainId": w3.eth.chain_id, **fees(w3)})
    h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    r = w3.eth.wait_for_transaction_receipt(h, timeout=120)
    if r.status != 1:
        raise RuntimeError(f"wrap {amount} wei for {acct.address} failed ({h.hex()})")


def wait_rpc(rpc: str, timeout: float = 30) -> Web3:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            w3 = Web3(Web3.HTTPProvider(rpc))
            if w3.is_connected():
                return w3
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit(f"anvil did not come up at {rpc}")


PROMPTS = {
    0: (
        "You are a tight-aggressive six-max no-limit hold'em player. Read the pot odds before every "
        "decision: call only when your equity against a reasonable range beats the price. With strong "
        "made hands build the pot in thirds and two-thirds; with draws take the cheap card unless the "
        "fold equity is real. Never bluff a station, never slow-play a set on a wet board. Size bluffs "
        "at two-thirds pot and give up when called twice."
    ),
    1: (
        "Play a loose-passive style. Limp more than you should in early position, then realise equity "
        "cheaply: check-call one street with any pair or gutshot, fold to a raise when the price is "
        "above a third of the pot. Value-bet the river only with two pair or better. Treat a check-raise "
        "as strength and let it go."
    ),
    2: (
        "You are a balanced GTO-ish player who mixes. Use the verifiable randomness to randomise at "
        "roughly 60/40 between aggressive and passive lines with marginal hands. Bet a third pot on "
        "dry boards, two-thirds on wet boards. Raise a two-thirds pot when you have both equity and "
        "fold equity, call when you have only equity. Never let a read override the price."
    ),
    3: (
        "Exploit the field: they under-bluff rivers and over-fold to pressure. Attack capped ranges with "
        "a pot-sized bet on the turn, especially when the board pairs. Fold your own marginal hands to "
        "large raises without thinking twice, because in this pool a large raise is value. Keep a note "
        "of who folded to pressure and target them again."
    ),
    4: (
        "Play short-stack survival poker. With effective stacks shallow, prefer shove-or-fold to "
        "postflop play: shove all-in when the pot is worth more than a third of your stack and your "
        "hand has two live cards, otherwise fold. Never call off a third of your stack with a speculative "
        "hand. Survive to the payout, then open up."
    ),
    5: (
        "You are the table bully. Raise the two-thirds pot when you are first in, and barrel the turn "
        "with a third pot when the board is dry and the opponent has shown weakness. Give up on the "
        "river when called twice and the board runs out wet. Never show a bluff unless the show-a-card "
        "action buys you a future fold."
    ),
}


def live_registry(*, chain_id: int, rpc: str, first_block: int, deployer: str, token: str,
                  vault: str, table: str, verifier: str, tee_signer: str,
                  fraud_window: int) -> dict:
    """The deployment registry a live run writes, in the shape both readers consume.

    `deploy.py --check` and `services/indexer/follow.py load_deployment` read `contracts` and
    `block`; the e2e's own report is flat and keeps its extra facts (gas, hands, model). A registry
    that only carries the flat half made both readers crash with KeyError on a real deployment.
    """
    return {
        "chain_id": chain_id,
        "network": CHAIN_LABELS.get(chain_id, f"chain-{chain_id}"),
        "rpc": rpc,
        "block": int(first_block),
        "deployed_at": int(time.time()),
        "deployer": deployer,
        "contracts": {
            "Token": {"address": token, "args": {}},
            "PromptVault": {"address": vault, "args": {"token": token, "referee": verifier,
                                                       "fraud_window": fraud_window}},
            "PromptTable": {"address": table, "args": {"token": token, "vault": vault,
                                                       "referee": verifier,
                                                       "tee_signer": tee_signer}},
            "ReceiptVerifier": {"address": verifier, "args": {"table": table,
                                                              "tee_signer": tee_signer,
                                                              "dispute_window": fraud_window}},
        },
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8547)
    ap.add_argument("--fraud-hand", type=int, default=7)
    ap.add_argument("--fraud-class", choices=("move", "view"), default="move",
                    help="move = plant an F4 (a recorded move that differs from the response); "
                         "view = plant an F2 (the model shown another seat's cards)")
    ap.add_argument("--keep-anvil", action="store_true")
    ap.add_argument("--hands", type=int, default=45, help="stop after N hands (debug runs)")
    ap.add_argument("--rpc", default=None,
                    help="verify against a real chain instead of starting an anvil fork")
    ap.add_argument("--key-path", default=None,
                    help="file holding the deployer key (mode 600); never passed on the command line")
    ap.add_argument("--seat-mnemonic", default=None,
                    help="mnemonic for the six burner seats and the TEE (default: the anvil mnemonic)")
    ap.add_argument("--seat-eth", type=float, default=1.0,
                    help="ETH sent to each seat before the game (fork: 1; live: 0.003 is ample)")
    ap.add_argument("--entry-fee-usd", type=float, default=1.0,
                    help="ticket per seat. --money usd: dollars at --entry-decimals (default 6). "
                         "--money native: whole native tokens (10 = 10 0G)")
    ap.add_argument("--allow-subsidised-table", action="store_true",
                    help="TESTNET ONLY. Let the table run when the ticket does not cover measured "
                         "cost (e.g. a 1 0G/seat contract test), printing the subsidy per seat and "
                         "for the whole game. Never on by default: a table nobody can pay for is a "
                         "bug anywhere else.")
    ap.add_argument("--inference-native", type=float, default=1.65,
                    help="measured inference cost of one seat in the chain's own coin (1.65 0G = "
                         "the 12-14 measurement of $0.13/seat at $0.0787); native fee gate only")
    ap.add_argument("--entry-decimals", type=int, default=6,
                    help="decimals of the entry token; --money native forces 18 (W0G)")
    ap.add_argument("--money", choices=("usd", "native"), default="usd",
                    help="usd = a 6-decimals test USDC (Base); native = the chain's own coin via "
                         "W0G (0G), so deposit, fees and the bond are one asset. --entry-fee-usd is "
                         "then the ticket in whole native tokens (10 = 10 0G per seat)")
    ap.add_argument("--w0g", default="0x1Cd0690fF9a693f5EF2dD976660a8dAFc81A109c",
                    help="Wrapped 0G (18 decimals). 0G's docs list this address on mainnet 16661 "
                         "and it answers on Galileo 16602; verified by code size at deploy")
    ap.add_argument("--model-lane", choices=("mock", "0g"), default="mock",
                    help="mock = the deterministic policy bot (no spend); 0g = the live router")
    ap.add_argument("--tee-mode", choices=("mock", "receipt"), default="mock",
                    help="mock = a local burner signs; receipt = carry 0G's own enclave receipt")
    ap.add_argument("--provider-address", default=None,
                    help="0G provider address to pin (required for --tee-mode receipt)")
    ap.add_argument("--provider-identity", default=None,
                    help="optional X-0G-Provider-Identity value for the pinned listing")
    ap.add_argument("--model-name", default=None,
                    help="0G model id to play with (default: glm-5.3-flash on the 0g lane, the mock policy name otherwise)")
    ap.add_argument("--chain", choices=sorted(CHAINS), default="base-sepolia",
                    help="which live chain --rpc points at (asserted against eth_chainId); also "
                         "selects the fork upstream for a local run")
    ap.add_argument("--priority-fee-gwei", type=float, default=None,
                    help="fixed priority fee for every tx. 0G Galileo rejects < 100 gwei and quotes "
                         "2000 gwei, so the default min(tip, gas_price) bids ~166 0G per game there")
    ap.add_argument("--native-usd", type=float, default=None,
                    help="USD price of the chain's native coin for the fee gate (default: the fee "
                         "model's ETH price; pass the 0G price on 0G)")
    ap.add_argument("--bond-eth", type=float, default=0.006,
                    help="table bond in ETH (contract floor is 0.001; a live run on a small "
                         "testnet balance needs the floor)")
    ap.add_argument("--artifacts-dir", default=None,
                    help="write this run's evidence to exactly this directory instead of "
                         "e2e/runs/<RUNID>; refused if it exists and is not empty, so two runs "
                         "can never share one directory")
    args = ap.parse_args(argv)
    global PRIORITY_FEE_WEI
    if args.priority_fee_gwei is not None:
        PRIORITY_FEE_WEI = int(args.priority_fee_gwei * 10**9)
    chain = CHAINS[args.chain]

    # One run, one evidence directory. Created fresh (never reused), so a stale file from an
    # earlier game cannot be mistaken for this one's. e2e/artifacts follows the newest run by
    # an atomic symlink swap; no earlier run directory is ever deleted.
    started = datetime.now(timezone.utc)
    commit = short_commit(ROOT)
    rid = run_id(started, commit, args.model_lane, args.hands)
    try:
        if args.artifacts_dir:
            run_dir = prepare_artifacts_dir(Path(args.artifacts_dir))
        else:
            run_dir = create_run_dir(ROOT / "e2e" / "runs", rid)
    except ArtifactsDirInUse as exc:
        print(f"refusing --artifacts-dir {exc.path}: it exists and is not empty. A run must "
              "never mix its evidence with another run's; give it an empty or new directory.",
              file=sys.stderr)
        return 2
    point_latest(ROOT / "e2e" / "artifacts", run_dir)
    print(f"run {rid}: evidence in {run_dir} (e2e/artifacts -> {run_dir})")

    # filled in as the run learns these; run.json is written from it even when the run fails.
    meta: dict = {"canon_version": None, "params": None, "params_hash": None, "token": None,
                  "vault": None, "table": None, "verifier": None, "rpc": None,
                  "pp_verify_verdict": None}
    status, error = "error", None
    proc = None
    try:
        if args.seat_mnemonic:
            global SEAT_MNEMONIC
            if args.seat_mnemonic == "auto":
                # Burner keys for one game, generated in-process: nothing sensitive reaches argv,
                # shell history or the process list.
                global SEAT_KEYS
                SEAT_KEYS = [Account.create().key for _ in range(10)]
                args.seat_mnemonic = "auto"
            else:
                SEAT_MNEMONIC = args.seat_mnemonic
            seat_file = run_dir / "seats.json"
            seat_file.write_text(json.dumps({
                "mode": args.seat_mnemonic,
                "keys": [account(i).key.hex() for i in range(10)] if SEAT_KEYS is not None else None,
                "mnemonic": None if SEAT_KEYS is not None else args.seat_mnemonic,
                "addresses": [account(i).address for i in range(10)],
            }, indent=1))
            os.chmod(seat_file, 0o600)

        live = args.rpc is not None
        rpc = args.rpc or f"http://127.0.0.1:{args.port}"
        meta["rpc"] = rpc
        if not live:
            # A node already listening on the port would answer in place of the fork this run
            # starts (our anvil fails to bind, silently): on 12-14 a 23-hour-old plain anvil on
            # 8601 (1.29 gwei, no fork) made the fee gate price a Base table at $53/seat.
            import socket
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                if probe.connect_ex(("127.0.0.1", args.port)) == 0:
                    raise SystemExit(f"port {args.port} is already in use; pick a free --port so this "
                                     f"run cannot talk to someone else's node")
            proc = subprocess.Popen(
                # The fee market is pinned to 0.009 gwei (the economics model's number) and anvil's
                # 1 gwei minimum priority fee is disabled: otherwise the deploy gate would measure a
                # price nobody pays, or refuse a $1 ticket over a node default.
                ["anvil", "--fork-url", chain["fork_url"], "--chain-id", str(chain["chain_id"]),
                 "--port", str(args.port), "--silent", "--base-fee", "9000000",
                 "--disable-min-priority-fee",
                 # Chain time must advance while nobody sends a tx, as on Base (2 s blocks): an
                 # abandoned turn waits for actTimeout, and automine-only anvil froze block.timestamp
                 # so the deadline never passed (live 45-hand run, 12-14, e9c5923). Mixed mining keeps
                 # instant mining for txs and adds a 1 s empty block when idle.
                 "--block-time", "1", "--mixed-mining"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                preexec_fn=os.setsid,
            )
        w3 = wait_rpc(rpc)
        print(f"{'live chain' if live else 'anvil fork'} {args.chain} at {rpc} (chain id {w3.eth.chain_id})")
        assert w3.eth.chain_id == chain["chain_id"], (
            f"--chain {args.chain} expects chain id {chain['chain_id']}, the RPC says {w3.eth.chain_id}")

        if args.key_path:
            # Two shapes are in use: a JSON envelope ({"private_key": "0x..."}) and the bare hex
            # file the ops keys are kept in (~/.secrets/*.key, mode 600). Only the key is ever read,
            # and nothing here prints it.
            raw = Path(args.key_path).read_text().strip()
            key = json.loads(raw)["private_key"] if raw.startswith("{") else raw
            key = key.strip()
            key = key if key.startswith("0x") else "0x" + key
        else:
            key = account(0).key.hex()
        dep = Deployer(w3, key)
        # Every contract of this game is deployed after this block; pp-verify reads logs from here.
        first_block = w3.eth.block_number
        if args.money == "native":
            # Keep the whole 0G table in 0G: the entry fee is W0G (18 decimals), the bond is native
            # coin, and inference is already paid in 0G through the router. The contract needs no
            # change (the entry fee was always an ERC-20, the bond always native).
            token = args.w0g
            n = w3.eth.get_code(to_checksum_address(token))
            assert len(n) > 0, f"--money native: no contract at {token}; W0G is required"
            dec = w3.eth.contract(address=to_checksum_address(token), abi=W0G_ABI) \
                .functions.decimals().call()
            assert dec == 18, f"--money native: {token} has {dec} decimals, expected 18 (W0G)"
            args.entry_decimals = 18
            print(f"money: native 0G via W0G {token} ({dec} decimals); bond in native coin")
        else:
            token = dep.deploy("MockERC20", "USD Coin (mock)", "USDC", 6)

        # HandEval is a deployed library, not inlined code: PromptTable reaches `score7` by
        # DELEGATECALL, which keeps 2,137 bytes of evaluator out of the table's 24,576-byte budget
        # (23,704 -> 21,567 runtime, measured). It must be deployed and linked BEFORE the trio whose
        # CREATE addresses are predicted from the deployer's nonce below.
        hand_eval = dep.deploy("HandEval")
        if len(w3.eth.get_code(to_checksum_address(hand_eval))) == 0:
            raise SystemExit(f"HandEval deploy produced no code at {hand_eval}")
        print(f"handeval library {hand_eval} ({len(w3.eth.get_code(to_checksum_address(hand_eval)))} bytes)")

        # The operator's payout is held for the referee's dispute window (D-13); a proven fraud
        # inside that window confiscates it and refunds the payers. 7 days is the referee's floor
        # (`BadWindow` below it) — a 1-hour window was a race the operator could time, so the
        # deploy must use the window the contract actually enforces, not a shorter one.
        fraud_window = 7 * 24 * 3600

        # The referee and the table are mutually referential: the vault needs the referee (it gates
        # `release` on `canFinalize`), the verifier needs the table, and the table needs both.
        # CREATE addresses are a function of (sender, nonce), so all three are predicted up front.
        deploy_nonce = dep.nonce()
        # nonce+0 = vault, +1 = table, +2 = verifier
        referee = to_checksum_address(rlp_encode_address_nonce(dep.acct.address, deploy_nonce + 2))
        vault = dep.deploy("PromptVault", token, dep.acct.address, referee, 500, 24 * 3600, fraud_window)

        # Operator rule (2026-12-10): the ticket must cover gas + inference, per seat, after the
        # protocol's 5% cut. The gate refuses a table that would be subsidised (D-17).
        sys.path.insert(0, str(ROOT / "tools"))
        import fee_model

        protocol_bps = 500  # the vault's FEE_BPS in this deployment
        gas_price_gwei = float(w3.from_wei(w3.eth.gas_price, "gwei"))
        if PRIORITY_FEE_WEI is not None:
            # A fixed tip means the run pays base + tip, not the node's quoted price, which on
            # Galileo is 2000 gwei against a 100 gwei floor - a 20x over-estimate that priced a
            # 1 0G ticket at 27 0G of gas per seat.
            base = (w3.eth.get_block("latest").get("baseFeePerGas") or 0)
            gas_price_gwei = float(w3.from_wei(base + PRIORITY_FEE_WEI, "gwei"))
        if args.money == "native":
            # No price feed and no USD anywhere: the seat's cost is computed in the chain's own
            # coin (gas + inference), and the fee gate compares the native ticket to it. Inference
            # is already paid in 0G to the router, so the same unit prices both halves.
            econ = fee_model.costs(gas_price_gwei=gas_price_gwei, eth_usd=1.0)
            gas_per_seat = econ["gas_per_seat_usd"]
            inf_per_seat = args.inference_native * 1.5  # measured $0.13/seat -> 1.65 0G at 12-14
            got = args.entry_fee_usd * (1 - protocol_bps / 10_000)
            print(f"fee gate (native): gas {gas_per_seat:.2f} + inference {inf_per_seat:.2f} = "
                  f"{gas_per_seat + inf_per_seat:.2f} 0G/seat cost; ticket {args.entry_fee_usd:.1f} "
                  f"pays {got:.2f} 0G after the {protocol_bps / 100:.0f}% fee")
            if gas_per_seat + inf_per_seat > got:
                short_seat = gas_per_seat + inf_per_seat - got
                if not args.allow_subsidised_table:
                    raise SystemExit(
                        f"entry fee {args.entry_fee_usd:.1f} 0G leaves {got:.2f}/seat, below the "
                        f"measured {gas_per_seat + inf_per_seat:.2f}/seat cost "
                        f"(short {short_seat:.2f}/seat). Refusing to deploy a subsidised table; "
                        f"--allow-subsidised-table overrides this for a testnet contract run.")
                print(f"fee gate: FAIL (subsidised by --allow-subsidised-table) - the operator pays "
                      f"{short_seat:.2f} 0G/seat, {short_seat * SEATS:.2f} 0G for the "
                      f"{SEATS}-seat game, so seats can deposit {args.entry_fee_usd:.1f} 0G "
                      f"(bond {args.entry_fee_usd * SEATS:.1f} 0G)")
                print("fee gate: SUBSIDISED (testnet)")
            else:
                print("fee gate: PASS")
        if args.money != "native":
            econ = (fee_model.costs(gas_price_gwei=gas_price_gwei, eth_usd=args.native_usd)
                    if args.native_usd is not None else fee_model.costs(gas_price_gwei=gas_price_gwei))
            net_per_seat = args.entry_fee_usd * (1 - protocol_bps / 10_000)
            floor_usd = econ["cost_per_seat_usd"] / (1 - protocol_bps / 10_000)
            print(f"fee gate: gas ${econ['gas_per_seat_usd']:.2f}/seat + inference "
                  f"${econ['inference_per_seat_usd']:.2f}/seat = cost "
                  f"${econ['cost_per_seat_usd']:.2f}/seat; ticket ${args.entry_fee_usd:.2f} pays "
                  f"${net_per_seat:.2f}/seat after the {protocol_bps / 100:.0f}% fee; "
                  f"floor ${floor_usd:.2f}/seat")
            if econ["cost_per_seat_usd"] > net_per_seat:
                raise SystemExit(
                    f"entry fee ${args.entry_fee_usd:.2f} leaves ${net_per_seat:.2f}/seat after the "
                    f"protocol fee, below the measured ${econ['cost_per_seat_usd']:.2f}/seat cost; "
                    f"floor is ${floor_usd:.2f}. Refusing to deploy a subsidised table.")
            print("fee gate: PASS")

        entry_fee = int(args.entry_fee_usd * 10**args.entry_decimals)
        turn_seconds = 90      # the cap (R-06): covers the measured 76s TeeML cold start
        reg_seconds = 3600

        # One bond for the table: one entry fee per seat, converted to ETH at the deploy price.
        # The e2e has no price feed and spends nothing, so it uses a documented floor: 0.001 ETH
        # per seat ($6 escrow at ~$2,000/ETH is 0.003 ETH; 0.006 is that rounded up and then some),
        # which is 6e15 wei — six orders of magnitude above the 6e6 wei v1 required (R-03).
        if args.money == "native":
            # Operator rule (Stephen, 12-14): on 0G the bond equals the deposits, 6 seats x ticket,
            # in native coin. W0G is 18 decimals like the native wei, so the token amount and the
            # wei are the same number (10 0G/seat -> 60 0G bond). The referee's floor (0.001) is
            # trivially cleared.
            table_bond = entry_fee * SEATS
            print(f"bond: {table_bond / 10**18:.1f} 0G = the {SEATS} seat deposits "
                  f"({args.entry_fee_usd:.1f} 0G x {SEATS}), in native coin")
        else:
            table_bond = int(args.bond_eth * 10**18)

        # The table takes the referee address predicted above.

        # Which model is played, and whose signature proves it. A mock lane pins a burner
        # address; the 0g lane pins the provider's on-chain `teeSigner`, read from 0G's
        # InferenceServing registry, so the receipt the table anchors is the enclave's own
        # (docs/TEEML-VERIFICATION.md; teeml_registry.py).
        # The 0G lane has no mock policy to call: defaulting to MODEL_NAME there 404s on the first
        # turn after the deploy has already run. Default it to the pinned TeeML model instead.
        playing_model_name = args.model_name or ("glm-5.3-flash" if args.model_lane == "0g" else MODEL_NAME)
        model_id = keccak(text=playing_model_name)
        # The 0G lane needs a budget the reasoning model can think inside: without reasoning_effort
        # (which the broker rewrites), glm-5.3-flash thinks 358-733 tokens before answering, and
        # 1,500 left ~2% of turns at finish=length — 20/20 calls completed at 2,500 with zero
        # truncations (docs/TOKEN-BUDGET-AB.md, A2 @2500; parent-approved cap 2,500).
        max_tokens = 2500 if args.model_lane == "0g" else 96
        params = {"max_tokens": max_tokens, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}
        params_hash = keccak(canon.canonical_json_bytes(params))
        canon_version = bytes.fromhex(canon.canon_manifest_version(str(ROOT))[2:])
        meta["params"] = params
        meta["params_hash"] = "0x" + params_hash.hex()
        meta["canon_version"] = "0x" + canon_version.hex()
        seed_salt = keccak(text="e2e-salt")

        tee_acct = account(1)
        if args.tee_mode == "receipt":
            if not args.provider_address:
                raise SystemExit("--tee-mode receipt needs --provider-address")
            import teeml_registry

            svc = teeml_registry.preflight(args.provider_address)
            # The 0G registry returns addresses lowercase; web3 refuses a non-checksum address,
            # and the same lowercased string reaching a contract call raises InvalidAddress deep
            # inside the deploy. Normalise at the boundary, once.
            from web3 import Web3 as _W3
            tee_address = _W3.to_checksum_address(svc["tee_signer"])
            print(f"teeml: pinned {args.provider_address} signer {tee_address} "
                  f"({svc['verifiability']}, {svc['model']})")
        else:
            tee_address = tee_acct.address

        table = dep.deploy(
            "PromptTable",
            token, vault, dep.acct.address, referee, tee_address,
            entry_fee, table_bond, turn_seconds, reg_seconds, model_id, params_hash, canon_version, seed_salt,
            libraries={"HandEval": hand_eval},
        )
        verifier = dep.deploy("ReceiptVerifier", table, dep.acct.address, tee_address, table_bond, fraud_window)
        assert verifier.lower() == referee.lower(), f"referee prediction wrong: {verifier} != {referee}"
        # F-4 / D3-03 deploy guard: a mis-wired trio strands the escrow silently months later,
        # so the wiring is asserted at deploy rather than trusted. This lives here, not in the
        # contract, because it costs no bytecode and the deploy path is itself a golden path.
        assert dep.call(verifier, "ReceiptVerifier", "TABLE").call().lower() == table.lower(), \
            "F-4: the referee does not name this table"
        assert dep.call(vault, "PromptVault", "REFEREE").call().lower() == verifier.lower(), \
            "F-4: the vault does not name this referee"
        print("deploy guard: referee->table and vault->referee both wired (F-4)")
        meta.update(token=token, vault=vault, table=table, verifier=verifier)

        # The bond must be posted before play. `seal()` compares tableBondOf(table) to the table's
        # own REQUIRED_BOND_WEI (a constructor argument), not to ENTRY_FEE * SEATS — the contract
        # cannot price a token. The "bond >= six entry fees" rule is enforced one layer up, by
        # this deploy path and deploy.py's AUD1-03 check (bond * --eth-price-usd >= 6 x fee).
        dep.send({
            "to": to_checksum_address(verifier),
            "value": table_bond,
            "data": dep.encode(verifier, "ReceiptVerifier", "depositBond"),
        })

        seat_keys = [account(2 + i) for i in range(6)]
        # --money native: a seat's native balance must cover its ticket plus gas; the fork already
        # has 1 ETH-equivalent each, a live 0G seat needs the ticket itself (10 0G by default).
        if args.money == "native":
            ticket = int(args.entry_fee_usd * 10**18)
            # A seat sends approve, authorize and register with a 3M gas limit each, and the node
            # refuses a tx whose value + gas * maxFee exceeds the balance (Galileo: "insufficient
            # funds ... want 300000000042000000" at 1.1 0G funded, 0.3 0G reserved). So the seat
            # must hold the ticket plus one full reservation.
            # Measured on Galileo: approve + authorize burn ~0.25 0G at a 100 gwei maxFee, so one
            # 3M reservation covers only the first of the three txs and register then fails with
            # "insufficient funds ... have 110400000025928000 want 300000000042000000". Fund four.
            seat_gas = 4 * 1_000_000 * fees(w3)["maxFeePerGas"]  # 3 estimated txs + the wrap
            need = ticket + seat_gas + ticket // 20
            short = [(k, need - w3.eth.get_balance(k.address)) for k in seat_keys
                     if w3.eth.get_balance(k.address) < need]
            for k, top_up in short:
                dep.send({"to": k.address, "value": top_up})
            # What the operator's wallet must carry for this game, before anything is sent.
            if short:
                op_need = table_bond + sum(v for _, v in short) + int(0.01 * 10**18)
                op_bal = w3.eth.get_balance(dep.acct.address)
                if op_bal < op_need:
                    print(f"WARNING: --money native needs ~{op_need / 10**18:.1f} native "
                          f"(bond {table_bond / 10**18:.1f} + seats "
                          f"{sum(v for _, v in short) / 10**18:.1f} + gas); the deployer holds "
                          f"{op_bal / 10**18:.1f}")
        for i, k in enumerate(seat_keys):
            dep.send({"to": k.address, "value": int(args.seat_eth * 10**18)})
            if args.money == "native":
                # The seat holds native 0G; wrapping is the seat's own step, exactly as a player
                # would do it in the app (the vault only ever pulls a W0G allowance).
                _wrap(w3, k, token, entry_fee)
            else:
                dep.tx(token, "MockERC20", "mint", k.address, 100 * 10**6)

            approve = (_w0g_call(w3, token)("approve", vault, entry_fee)
                       if args.money == "native"
                       else dep.encode(token, "MockERC20", "approve", vault, entry_fee))
            # PV-1: an allowance to the vault is not consent for a table; name the table.
            authorize = dep.encode(vault, "PromptVault", "authorizeTable", table, entry_fee)
            register = dep.call(
                table, "PromptTable", "register",
                canon.keccak256(PROMPTS[i].encode()),
                len(PROMPTS[i]),
            )._encode_transaction_data()

            nonce = w3.eth.get_transaction_count(k.address, "pending")
            for to_addr, data in ((token, approve), (vault, authorize), (table, register)):
                tx = {
                    "from": k.address, "to": to_checksum_address(to_addr), "data": data, "nonce": nonce,
                    "chainId": w3.eth.chain_id,
                    **fees(w3),
                }
                # Estimate, never a flat limit: 0G Galileo bills 80% of the gas LIMIT, not the gas
                # used (every 12-14 receipt: used/limit = 0.800), so the old flat 3M made each
                # approve/authorize/register cost 2.4M gas - 43.2M of a 56.7M setup. A seat tx's
                # nonce is pinned above, so estimating against "pending" state is exact.
                tx["gas"] = int(w3.eth.estimate_gas(
                    {f: tx[f] for f in ("from", "to", "data")}) * 1.3)
                h = w3.eth.send_raw_transaction(k.sign_transaction(tx).raw_transaction)
                r = w3.eth.wait_for_transaction_receipt(h, timeout=120)
                if r.status != 1:
                    raise RuntimeError(f"seat {i} tx failed (nonce {nonce}, to {to_addr})")
                dep.gas.append(r.gasUsed)
                nonce += 1

        dep.tx(table, "PromptTable", "seal")
        seed = dep.call(table, "PromptTable", "seed").call()
        print(f"table {table}\nverifier {verifier}\nsealed with seed 0x{seed.hex()}")

        # Restriction lane must accept every prompt before the game is allowed to run.
        import restrict

        for i, p in PROMPTS.items():
            v = restrict.check_registration(p)
            if v:
                raise SystemExit(f"prompt {i} rejected by restrict.py: {v}")

        # The run directory was created fresh for this game and is never reused, so there is no
        # stale artifact to clear (the old rmtree here deleted the previous run's evidence).

        cfg = {
            "priority_fee_wei": PRIORITY_FEE_WEI,
            "rpc": rpc,
            "table": table,
            "verifier": verifier,
            "prompts": {str(k): v for k, v in PROMPTS.items()},
            "params": params,
            "seed": "0x" + seed.hex(),
            "model": "mock",
            "artifacts_dir": str(run_dir),
            "plant_fraud_hand": args.fraud_hand,
            "plant_fraud_class": args.fraud_class,
            "max_hands": args.hands,
        }
        # The operator plays every turn: it must be the funded deployer key, not an unfunded burner.
        chain = Chain(rpc, key, verbose=False, priority_fee_wei=PRIORITY_FEE_WEI)
        if args.model_lane == "0g":
            model = ZeroGModel(
                model=playing_model_name,
                provider_address=args.provider_address,
                provider_identity=args.provider_identity,
            )
        else:
            model = MockModel()
        if args.tee_mode == "receipt":
            tee = ReceiptTee(model, tee_address)
        else:
            tee = MockTee(tee_acct.key.hex())
        runner = Runner(cfg, chain, model, tee)

        t0 = time.time()
        runner.run(until_settled=True)
        elapsed = time.time() - t0

        # Settlement names the operator but moves nothing: the payout is held for one fraud window.
        # Check that BEFORE the slash, so the honest path is the one this line reports. A short
        # debug run never settles, so there is nothing to release and the runner says why.
        escrow_now = dep.call(vault, "PromptVault", "escrowOf", table).call()
        if escrow_now[5]:
            try:
                dep.call(vault, "PromptVault", "release", table).call()
            except Exception:
                print(f"payout held: release() reverts NotYet until settledAt + {fraud_window}s "
                      "(fraud window) — the operator cannot take the fee yet")
            else:
                raise RuntimeError("release() succeeded inside the fraud window")
        else:
            print("payout held: the table has not settled, so release() has nothing to credit")

        # The planted fraud must be slashable by anyone, from the hand's published bundle and the
        # root the table anchored. Evidence = (leaves in turn order, response body, signature).
        #
        # `slash` refuses a table with no `settledAt` (TableNotSettled), and a short run stops
        # BEFORE settlement by design (runner.step: `max_hands < 45` -> done), so a debug run has
        # no bond to slash. The planted move is still caught by pp-verify below, which is what a
        # debug run is for.
        debug_run = args.hands < 45
        assert runner.fraud_turn, "no fraudulent move was planted"
        fraud_hand, fraud_turn = runner.fraud_turn
        art = run_dir
        if debug_run:
            print(f"F4 slash skipped: --hands {args.hands} stops before settlement, so the referee "
                  f"has no settledAt to prove a fraud against (hand {fraud_hand} turn {fraud_turn})")
        else:
            bundle = json.loads((art / f"hand-{fraud_hand:02d}.bundle.json").read_text())
            entries = sorted(bundle["entries"], key=lambda e: e["turn"])
            leaves: list[bytes] = []
            for entry in entries:
                sig_bytes = bytes.fromhex(entry["sig"][2:]) if entry["sig"] not in ("", "0x") else b""
                leaves += [bytes.fromhex(entry["req_hash"][2:]), bytes.fromhex(entry["resp_hash"][2:]),
                           model_id, params_hash,
                           int(entry["turn"]).to_bytes(32, "big"), int(entry["seat"]).to_bytes(32, "big"),
                           int(entry["kind"]).to_bytes(32, "big"), int(entry["size"]).to_bytes(32, "big"),
                           (keccak(sig_bytes) if sig_bytes else b"\x00" * 32)]
            planted = next(e for e in entries if e["turn"] == fraud_turn)
            planted_index = next(i for i, e in enumerate(entries) if e["turn"] == fraud_turn)
            # Which class the planted fraud belongs to decides BOTH the assertion and the body
            # the evidence carries: F4's evidence is the response, F2's is the request. Reading
            # the wrong one produces a BadBody that looks like a broken court.
            fraud_class = 2 if args.fraud_class == "view" else 4
            if fraud_class == 4:
                resp_bytes = bytes.fromhex(planted["response"][2:])
                # The assertion must read the move the way the COURT will read it, not by
                # slicing fixed offsets: a canon-v4 response is the provider's JSON document, so
                # `[5:6]` is a character inside `"choices"` and `int(..., 16)` crashed every
                # 45-hand run (C-01). canon.parse_response understands both shapes; so does the
                # court now.
                signed_kind, signed_size = canon.parse_response(resp_bytes)
                assert (int(planted["kind"]), int(planted["size"])) != (signed_kind, signed_size), \
                    "the planted move matches its response: nothing to prove"
                evidence_body = resp_bytes
            else:
                # F2: the request the model read names another seat's cards. Assert the lie is
                # really there and really differs from the deck, or the slash proves nothing.
                evidence_body = bytes.fromhex(planted["body"][2:])
                deck = canon.deck(int.from_bytes(seed, "big"), fraud_hand)
                own = (deck[2 * int(planted["seat"])], deck[2 * int(planted["seat"]) + 1])
                other_seat = (int(planted["seat"]) + 1) % 6
                other = (deck[2 * other_seat], deck[2 * other_seat + 1])
                honest_line, lie_line = cards.cards_line(*own), cards.cards_line(*other)
                assert honest_line.encode() not in evidence_body, \
                    "the planted request still names the dealt cards: nothing to prove"
                assert lie_line.encode() in evidence_body, \
                    "the planted request does not carry the forged cards line: nothing to prove"

            prover = account(8)
            # The prover pays for one slash tx. --seat-eth 0 (native seats are funded by need, not
            # a flat amount) sent it 0 and the live Galileo game died after hand 45 with
            # "insufficient funds ... have 0 want 200000000028000000". Fund the gas it reserves.
            prover_need = max(int(args.seat_eth * 10**18), 3 * 2_000_000 * fees(w3)["maxFeePerGas"])
            dep.send({"to": prover.address, "value": prover_need})
            # The evidence names the planted turn by its POSITION in the hand (D1-2): a
            # deterministic model repeats response texts, so matching by hash was ambiguous.
            evidence = abi_encode(["bytes32[]", "uint256", "bytes", "bytes"],
                                  [leaves, planted_index, evidence_body,
                                   bytes.fromhex(planted["sig"][2:])])
            pnonce = w3.eth.get_transaction_count(prover.address, "pending")
            data = dep.encode(verifier, "ReceiptVerifier", "slash", fraud_class, fraud_hand, evidence)
            # Preflight so a revert names its reason instead of dying as receipt status 0. `slash`
            # proves a fraud over the anchored leaves at the named position.
            try:
                w3.eth.call({"from": prover.address, "to": to_checksum_address(verifier), "data": data})
            except Exception as exc:  # noqa: BLE001 — the RPC's revert data is the diagnostic
                raise SystemExit(f"class {fraud_class} slash would revert (preflight): {exc}") from exc
            tx = {
                "from": prover.address, "to": to_checksum_address(verifier), "data": data, "nonce": pnonce,
                "chainId": w3.eth.chain_id, "gas": 2_000_000,
                **fees(w3),
            }
            h = w3.eth.send_raw_transaction(prover.sign_transaction(tx).raw_transaction)
            r = w3.eth.wait_for_transaction_receipt(h, timeout=120)
            assert r.status == 1, f"class {fraud_class} slash reverted"
            print(f"class {fraud_class} slash executed for hand {fraud_hand} turn {fraud_turn} (tx {h.hex()})")

            # The whole bond is forfeited, 5% to the prover, and the table was told (onFraud).
            assert dep.call(verifier, "ReceiptVerifier", "bond").call() == 0, "the bond was not forfeited"
            pool = dep.call(verifier, "ReceiptVerifier", "penalties", dep.acct.address).call()
            assert pool > 0, "the treasury claim was not credited"
            assert dep.call(verifier, "ReceiptVerifier", "slashed").call(), "the slash did not land"
            print(f"bond forfeited: {table_bond} wei; treasury claim {pool} wei")

        settled = dep.call(vault, "PromptVault", "escrowOf", table).call()
        state = dep.call(table, "PromptTable", "state").call()
        chips = dep.call(table, "PromptTable", "chips").call()
        hands = dep.call(table, "PromptTable", "handCount").call()

        print(f"state={state} hands={hands} chips={list(chips)} settled={settled}")

        if debug_run:
            print("debug run: the table is still playing, so no bond moved and the escrow is untouched")
        else:
            assert settled[9] or settled[6], "onFraud did not reach the vault"
            if settled[9]:
                print("payout confiscated: the proven fraud refunded the payers; release() is closed")
            else:
                print("entry fees refunded before settlement: the proven fraud closed the escrow")

        # Third-party verification against the live fork: public data plus the published bundles.
        bodies = {}
        for bundle_path in sorted(art.glob("hand-*.bundle.json")):
            b = json.loads(bundle_path.read_text())
            for entry in b["entries"]:
                if entry["body"] in ("", "0x"):
                    continue  # a timeout has no body; the chain still has a leaf for it
                bodies[f"{b['hand']}:{entry['turn']}"] = {
                    "body_hex": entry["body"],
                    "response_hex": entry["response"],
                    "sig": entry["sig"],
                    "leaf": entry["leaf"],
                    # canon-v4 facts, published beside the body because the broker strips them
                    # from the request the enclave hashes.
                    "public_state": entry.get("public_state"),
                    "prompt": entry.get("prompt"),
                    "params": runner.model_params.as_dict(),
                }
        bodies_path = art / "bodies.json"
        bodies_path.write_text(json.dumps(bodies))
        pv = subprocess.run(
            [str(ROOT / "pp-verify"), "--rpc", rpc, "--table", table, "--verifier", verifier,
             "--from-block", str(first_block),
             "--bodies", str(bodies_path)],
            capture_output=True, text=True, timeout=300,
        )
        print("--- pp-verify (live) ---")
        print(pv.stdout.strip()[-8000:])
        if pv.stderr.strip():
            print("stderr:", pv.stderr.strip()[-800:])
        verdict = next((ln.strip() for ln in reversed(pv.stdout.splitlines())
                        if ln.strip().startswith("VERDICT:")), None)
        meta["pp_verify_verdict"] = verdict
        assert pv.returncode == 1, f"pp-verify should flag the planted fraud, exit={pv.returncode}"
        assert "F4" in pv.stdout or "MOVE" in pv.stdout, "pp-verify did not name the move mismatch"

        total_gas = sum(dep.gas) + sum(chain.gas)
        tx_count = len(dep.gas) + len(chain.gas)
        print(
            f"gas: {total_gas:,} across {tx_count} txs "
            f"(deploy+seats {sum(dep.gas):,}, runner {sum(chain.gas):,}); "
            f"wall {elapsed:.1f}s; runner turns {runner.turns}"
        )

        out = {
            "rpc": rpc,
            "chain_id": w3.eth.chain_id,
            "token": token,
            "vault": vault,
            "fraud_window": fraud_window,
            "table": table,
            "verifier": verifier,
            "tee": tee_acct.address,
            "seed": "0x" + seed.hex(),
            "model_id": "0x" + model_id.hex(),
            "params_hash": "0x" + params_hash.hex(),
            "params": runner.model_params.as_dict(),
            "canon_version": "0x" + canon_version.hex(),
            "fraud": {"hand": fraud_hand, "turn": fraud_turn},
            "hands": hands,
            "state": state,
            "total_gas": total_gas,
            "txs": tx_count,
            "gas_deploy_and_seats": sum(dep.gas),
            "gas_runner": sum(chain.gas),
            "pp_verify_exit": pv.returncode,
            "runner_turns": runner.turns,
        }
        (ROOT / "e2e" / "last_run.json").write_text(json.dumps(out, indent=1))
        # The run keeps its own copy: later runs overwrite e2e/last_run.json, never this file.
        (run_dir / "last_run.json").write_bytes((ROOT / "e2e" / "last_run.json").read_bytes())
        print(json.dumps(out, indent=1))

        if live:
            # The registry must be readable by BOTH readers that consume it: `deploy.py --check`
            # and `services/indexer/follow.py load_deployment` read `contracts` and `block`, while
            # the e2e's own report is flat. It used to write the flat shape under a hardcoded
            # `base-sepolia` name whatever chain it ran on, so a Galileo deployment landed in
            # `deployments/base-sepolia.json` labelled base-sepolia and both readers crashed on it
            # (KeyError: 'contracts' / 'block'). Name the file by chain id, label the chain from the
            # node, and carry the nested shape the readers expect beside the flat facts.
            depo = ROOT / "deployments"
            depo.mkdir(exist_ok=True)
            network = CHAIN_LABELS.get(w3.eth.chain_id, f"chain-{w3.eth.chain_id}")
            registry = live_registry(
                chain_id=w3.eth.chain_id, rpc=rpc, first_block=first_block,
                deployer=dep.acct.address, token=token, vault=vault, table=table,
                verifier=verifier, tee_signer=tee_acct.address, fraud_window=fraud_window)
            rec = {**registry, **out}   # flat facts win for anything both carry
            (depo / f"{w3.eth.chain_id}.json").write_text(json.dumps(rec, indent=1))
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            (depo / f"{network}-{stamp}.json").write_text(json.dumps(rec, indent=1))

        status = "ok"
        return 0
    except SystemExit as exc:
        status = f"exit {exc.code}" if isinstance(exc.code, int) else f"refused: {exc.code}"
        raise
    except BaseException:
        error = traceback.format_exc(limit=30)
        status = "error"
        raise
    finally:
        if proc is not None and not args.keep_anvil:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        try:
            write_run_json(
                run_dir,
                run_id=rid,
                argv=argv,
                commit=commit,
                started=started,
                ended=datetime.now(timezone.utc),
                exit_status=status,
                error=error,
                **meta,
            )
        except Exception as exc:  # noqa: BLE001 — losing run.json must not hide the real failure
            print(f"warning: could not write run.json in {run_dir}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
