#!/usr/bin/env python3
"""Deploy Mad Holdem to any EVM chain and record an address registry.

    .venv/bin/python deploy.py --rpc https://sepolia.base.org --key-file ~/.secrets/deployer.json \\
        --token 0x036CbD53842c5426634e7929541eC2318f3dCF7e --entry-fee-usd 1.00 --bond-eth 0.006 \
        --eth-price-usd 2000

    .venv/bin/python deploy.py --rpc ... --registry deployments/84532.json --check

What it does that a bare `forge create` does not:

  * predicts the mutually referential addresses (table <-> referee <-> vault) from the nonce and
    refuses to continue if a prediction is wrong;
  * asserts the wiring in BOTH directions after deploy (ADR-0017's deploy-time class: a mis-wired
    trio strands escrow silently months later);
  * proves the payment token credits what it sends (AUD1-04: a fee-on-transfer token breaks the
    vault's conservation, so it is caught at deploy, not at settlement);
  * sizes the bond against the table's own escrow using the contract's floor, and refuses a bond
    that under-writes the escrow (AUD1-03 / DELTA-2 F-3);
  * deploys a FRESH vault per table (DELTA-2 F-4 / D3-03: one vault per table, because the
    referee's TABLE is a single immutable);
  * writes every constructor argument plus the block and deploy gas to deployments/<chain>.json,
    so the deployment is reproducible without this script.

No key is ever printed or written. `--key-file` expects the JSON shape the rest of the repo uses:
{"private_key": "0x..."}.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import canon  # noqa: E402
from eth_account import Account  # noqa: E402
from eth_utils import keccak, to_checksum_address  # noqa: E402
from web3 import Web3  # noqa: E402

OUT = ROOT / "out"
DEPLOYMENTS = ROOT / "deployments"

# Constructor constants that must match the contracts' own guards.
VAULT_FEE_BPS = 500                 # 5% protocol fee
VAULT_ESCAPE_DELAY = 24 * 3600      # PromptVault.MIN_ESCAPE_DELAY
DISPUTE_WINDOW = 7 * 24 * 3600      # ReceiptVerifier: BadWindow below 7 days
TURN_SECONDS = 90                   # PromptTable.TURN_SECONDS_MAX
REG_SECONDS = 3600                  # <= PromptTable.REG_SECONDS_MAX (8h)
MIN_BOND_WEI = 10**15               # PromptTable.MIN_BOND_WEI (0.001 ETH)
SEATS = 6

# The signed body's output budget, one row of the table's PARAMS_HASH. 2500, not 1500:
# docs/TOKEN-BUDGET-AB.md measured the 1500 cap truncating 3 of 20 hard states (A1 16/20
# answered, one 2,370-token rescue) while the 2500 arm answered 20/20. New tables only — an
# in-flight table's hash is fixed at deploy.
DEFAULT_PARAMS = {"max_tokens": 2500, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}


def params_hash_for(params: dict | None = None) -> bytes:
    """The table's PARAMS_HASH: keccak over the canonical params JSON (the live lane's if None)."""
    return keccak(canon.canonical_json_bytes(DEFAULT_PARAMS if params is None else params))


def artifact(name: str) -> dict:
    path = OUT / f"{name}.sol" / f"{name}.json"
    if not path.exists():
        raise SystemExit(f"missing {path}; run: forge build")
    return json.loads(path.read_text())


def link_bytecode(art: dict, libraries: dict[str, str]) -> str:
    """Fill the __$hash$__ placeholders the linker leaves for a deployed library."""
    bytecode = art["bytecode"]["object"]
    for name, address in libraries.items():
        for ref in art["bytecode"].get("linkReferences", {}).values():
            for _, refs in ref.items():
                for r in refs:
                    if r["length"] != 20:
                        raise SystemExit(f"unexpected link length {r['length']} for {name}")
                    start = 2 + r["start"] * 2
                    bytecode = bytecode[:start] + address.lower().removeprefix("0x") + bytecode[start + 40:]
    if "__$" in bytecode:
        raise SystemExit("bytecode still has an unresolved library reference")
    return bytecode


def rlp_encode_address_nonce(address: str, nonce: int) -> bytes:
    """CREATE address = keccak(rlp([sender, nonce]))[12:]. Needed to break the referral cycle."""
    def enc_int(n: int) -> bytes:
        if n == 0:
            return b"\x80"
        if n < 0x80:
            return bytes([n])
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return bytes([0x80 + len(raw)]) + raw

    body = b"\x94" + bytes.fromhex(address.lower().removeprefix("0x")) + enc_int(nonce)
    if len(body) < 56:
        payload = bytes([0xC0 + len(body)]) + body
    else:
        lb = len(body).to_bytes((len(body).bit_length() + 7) // 8, "big")
        payload = bytes([0xF7 + len(lb)]) + lb + body
    return keccak(payload)[12:]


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
            est = {k: tx[k] for k in ("from", "to", "data", "value") if k in tx}
            tx["gas"] = int(self.w3.eth.estimate_gas(est) * 1.3)
        tx.setdefault("maxFeePerGas", self.w3.eth.gas_price * 2)
        tx.setdefault("maxPriorityFeePerGas", min(self.w3.eth.max_priority_fee, self.w3.eth.gas_price))
        signed = self.acct.sign_transaction(tx)
        h = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        r = self.w3.eth.wait_for_transaction_receipt(h, timeout=300)
        if r.status != 1:
            raise SystemExit(f"tx reverted: {h.hex()}")
        self.gas.append(r.gasUsed)
        return r

    def deploy(self, name: str, *args, libraries: dict[str, str] | None = None) -> str:
        art = artifact(name)
        code = link_bytecode(art, libraries) if libraries else art["bytecode"]["object"]
        c = self.w3.eth.contract(abi=art["abi"], bytecode=code)
        tx = c.constructor(*args).build_transaction({
            "from": self.acct.address,
            "nonce": self.nonce(),
            "chainId": self.w3.eth.chain_id,
            "maxFeePerGas": self.w3.eth.gas_price * 2,
            "maxPriorityFeePerGas": min(self.w3.eth.max_priority_fee, self.w3.eth.gas_price),
        })
        r = self.send(tx)
        addr = r["contractAddress"]
        if len(self.w3.eth.get_code(addr)) == 0:
            raise SystemExit(f"{name} deploy produced no code at {addr}")
        return addr

    def fn(self, address: str, name: str, fn_name: str, *args):
        c = self.w3.eth.contract(address=to_checksum_address(address), abi=artifact(name)["abi"])
        return getattr(c.functions, fn_name)(*args)

    def tx(self, address: str, name: str, fn_name: str, *args) -> dict:
        c = self.w3.eth.contract(address=to_checksum_address(address), abi=artifact(name)["abi"])
        data = bytes.fromhex(c.encode_abi(fn_name, args=list(args))[2:])
        return self.send({"to": address, "data": data})


def erc20(w3: Web3, token: str) -> dict:
    return {
        "balanceOf": lambda who: w3.eth.call({
            "to": token,
            "data": bytes.fromhex("70a08231" + "00" * 12 + who.removeprefix("0x")),
        }),
        "transfer": lambda to, amount: {
            "to": token,
            "data": bytes.fromhex(
                "a9059cbb" + "00" * 12 + to.removeprefix("0x") + amount.to_bytes(32, "big").hex()
            ),
        },
        "decimals": lambda: w3.eth.call({"to": token, "data": bytes.fromhex("313ce567")}),
    }


def token_probe(dep: Deployer, token: str, vault: str, amount: int, mock: bool) -> int | None:
    """AUD1-04: prove the token credits what it sends, or refuse the deployment.

    A mock has open mint, so the probe funds itself. For a real token the deployer must already
    hold `amount`; if it holds nothing the probe is SKIPPED and said so, because a deployment that
    silently claims to have proven a token it never moved is worse than one that admits the gap.
    """
    t = erc20(dep.w3, token)
    held = int.from_bytes(t["balanceOf"](dep.acct.address), "big")
    if mock and held < amount:
        # mint(address,uint256) = 0x40c10f19
        dep.send({"to": token, "data": bytes.fromhex(
            "40c10f19" + "00" * 12 + dep.acct.address.removeprefix("0x") + amount.to_bytes(32, "big").hex())})
        held = int.from_bytes(t["balanceOf"](dep.acct.address), "big")
    if held < amount:
        print(f"     token probe SKIPPED: deployer holds {held}, needs {amount}")
        return None
    before = int.from_bytes(t["balanceOf"](vault), "big")
    dep.send(t["transfer"](vault, amount))
    after = int.from_bytes(t["balanceOf"](vault), "big")
    if after - before != amount:
        raise SystemExit(
            f"token probe failed: sent {amount}, vault balance moved {after - before}. "
            "A fee-on-transfer token breaks the vault's conservation (AUD1-04); "
            "deploy with a different token."
        )
    return after - before


def build_registry(args, w3, dep, token, hand_eval, vault, table, verifier, tee_signer,
                   entry_fee, bond_wei, model_id, params_hash, canon_version, seed_salt,
                   token_probe="moved") -> dict:
    return {
        "chain_id": w3.eth.chain_id,
        "deployed_at": int(time.time()),
        "deployer": dep.acct.address,
        "block": w3.eth.block_number,
        # AUD1-04: whether the token was actually moved. "skipped-by-flag" is the one value that
        # says the table's token is unproven; a reader must not have to infer it from absence.
        "token_probe": token_probe,
        "contracts": {
            "HandEval": {"address": hand_eval, "args": {}},
            "PromptVault": {"address": vault, "args": {
                "token": token, "treasury": dep.acct.address, "referee": verifier,
                "fee_bps": VAULT_FEE_BPS, "escape_delay": VAULT_ESCAPE_DELAY,
                "fraud_window": DISPUTE_WINDOW,
            }},
            "PromptTable": {"address": table, "args": {
                "token": token, "vault": vault, "operator": dep.acct.address,
                "referee": verifier, "tee_signer": tee_signer, "entry_fee": entry_fee,
                "required_bond_wei": bond_wei, "turn_seconds": TURN_SECONDS,
                "registration_seconds": REG_SECONDS, "model_id": model_id.hex(),
                "params_hash": params_hash.hex(), "canon_version": canon_version.hex(),
                "seed_salt": seed_salt.hex(), "library": {"HandEval": hand_eval},
            }},
            "ReceiptVerifier": {"address": verifier, "args": {
                "table": table, "treasury": dep.acct.address, "tee_signer": tee_signer,
                "required_bond_wei": bond_wei, "dispute_window": DISPUTE_WINDOW,
            }},
        },
        "deploy_gas": sum(dep.gas),
    }


def _arg_pairs(name: str) -> dict:
    """Which recorded constructor argument the contract can be asked about, and how.

    Every value here is a `public immutable`/`constant` getter, so the chain is the authority and the
    registry is only a claim about it. Keys are the names `build_registry` writes; values are
    (getter, transform) — the transform normalises types the JSON cannot carry (bytes32 -> hex,
    time -> int).
    """
    as_hex = lambda v: v.hex() if isinstance(v, (bytes, bytearray)) else str(v).lower()
    return {
        "PromptVault": {
            "token": ("TOKEN", as_hex), "treasury": ("TREASURY", as_hex),
            "referee": ("REFEREE", as_hex), "fee_bps": ("FEE_BPS", int),
            "escape_delay": ("ESCAPE_DELAY", int), "fraud_window": ("FRAUD_WINDOW", int),
        },
        "PromptTable": {
            "token": ("TOKEN", as_hex), "vault": ("VAULT", as_hex),
            "operator": ("OPERATOR", as_hex), "referee": ("REFEREE", as_hex),
            "tee_signer": ("TEE_SIGNER", as_hex), "entry_fee": ("ENTRY_FEE", int),
            "required_bond_wei": ("REQUIRED_BOND_WEI", int),
            "turn_seconds": ("TURN_SECONDS", int), "registration_seconds": ("REG_SECONDS", int),
            "model_id": ("MODEL_ID", as_hex), "params_hash": ("PARAMS_HASH", as_hex),
            "canon_version": ("CANON_VERSION", as_hex), "seed_salt": ("SEED_SALT", as_hex),
        },
        "ReceiptVerifier": {
            "table": ("TABLE", as_hex), "treasury": ("TREASURY", as_hex),
            "tee_signer": ("TEE_SIGNER", as_hex),
            "required_bond_wei": ("REQUIRED_BOND_WEI", int),
            "dispute_window": ("DISPUTE_WINDOW", int),
        },
    }


def _same(recorded, on_chain) -> bool:
    """Compare a recorded JSON scalar with a getter's return, without inventing equality.

    A bytes32 recorded as hex (`build_registry` writes `.hex()`) versus the getter's bytes needs
    normalising; a uint compared against a string needs int(); anything else must match as text.
    """
    if isinstance(on_chain, (bytes, bytearray)):
        want = on_chain.hex().lower()
        got = str(recorded).lower().removeprefix("0x")
        return got == want or f"0x{got}" == str(recorded).lower()
    if isinstance(on_chain, int) and not isinstance(on_chain, bool):
        try:
            return int(str(recorded), 0) == on_chain
        except (TypeError, ValueError):
            return False
    return str(recorded).lower() == str(on_chain).lower()


def vault_sharing_problems(family: list) -> list:
    """ADR-0017: one vault per table. `family` is [(label, registry)] including this one.

    A vault is the per-table escrow and refund ledger, and the referee that owns it has this
    table's address as an immutable, so two tables on one vault can never be separated by the
    court. The deploy path cannot create that state (it always deploys a fresh vault); a
    hand-edited registry, a copied file or a mis-typed --out can, and `--check` said
    "0 problem(s)" for both files because it only ever looked at one.
    """
    owner, problems = {}, []
    for label, registry in family:
        try:
            vault = registry["contracts"]["PromptVault"]["address"]
        except (KeyError, TypeError):
            continue
        if not vault:
            continue
        key = str(vault).lower()
        if key in owner:
            problems.append(
                f"vault {vault} is shared by {owner[key]} and {label}: ADR-0017 allows one vault "
                "per table (the referee's TABLE is an immutable), so the second table's escrow "
                "is not attributable by the court")
        else:
            owner[key] = label
    return problems


def check_registry(w3: Web3, registry: dict, quiet: bool = False, family: list | None = None) -> int:
    """Assert an existing registry still matches the chain. Returns a problem count.

    Two different claims are checked, because they fail differently:
      1. Each recorded address has code (the contract still exists).
      2. The four contracts reference each other as recorded (the wiring is intact).
      3. NEW: every constructor argument the registry records equals the contract's own getter.
    Claim 3 was missing, and its absence let `deployments/16602.json` record a `vault`, a `referee`
    and a `tee_signer` that the deployed contracts never had while `--check` reported "0 problems".
    A registry is what a player reads before paying; it is not allowed to disagree with the chain
    about who the operator is, what the fee is or which signer's receipts count.
    """
    problems = []
    # P-04: the family check first — it is about the files, not the chain, and a duplicate vault
    # means nothing else in either file can be read as "this table's own".
    problems.extend(vault_sharing_problems(family or []))
    for name, entry in registry["contracts"].items():
        code = w3.eth.get_code(to_checksum_address(entry["address"]))
        if len(code) == 0:
            problems.append(f"{name}: no code at {entry['address']}")
    c = registry["contracts"]
    table, vault, verifier = (c["PromptTable"]["address"], c["PromptVault"]["address"],
                             c["ReceiptVerifier"]["address"])
    abi_of = lambda n: artifact(n)["abi"]
    def read(addr, name, fn_name):
        contract = w3.eth.contract(address=to_checksum_address(addr), abi=abi_of(name))
        # web3's `getattr(functions, fn)` and the dict-style `functions[fn]` are the same call;
        # going through getattr only works when `functions` has no `__getattr__` of its own.
        return getattr(contract.functions, fn_name)().call()

    pairs = [
        ("Referee.TABLE", "ReceiptVerifier", verifier, "TABLE", table),
        ("Vault.REFEREE", "PromptVault", vault, "REFEREE", verifier),
        ("Table.VAULT", "PromptTable", table, "VAULT", vault),
        ("Table.REFEREE", "PromptTable", table, "REFEREE", verifier),
    ]
    for label, name, addr, fn_name, want in pairs:
        # A registry pointing at the wrong chain or a self-destructed contract must read as a
        # problem, not as a traceback: this check is run by whoever is about to trust it.
        try:
            got = read(addr, name, fn_name)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{label}: unreadable ({type(exc).__name__})")
            continue
        if str(got).lower() != str(want).lower():
            problems.append(f"{label}: {got} != {want}")

    # Claim 3: the recorded arguments, against the chain's own answers.
    claimable = _arg_pairs("")
    for name, spec in claimable.items():
        entry = c.get(name)
        if not entry:
            continue
        recorded = entry.get("args") or {}
        for key, (getter, _) in spec.items():
            if key not in recorded:
                # An omission is not acceptance. This is exactly how the 12-15 registry looked:
                # `build_registry` always writes all of them, so a missing one means the file was
                # hand-edited or assembled from somewhere else.
                problems.append(f"{name}.{key}: not recorded (the contract has getter {getter})")
                continue
            try:
                on_chain = read(entry["address"], name, getter)
            except Exception:  # noqa: BLE001 - an older deployment may predate a getter
                continue
            if not _same(recorded[key], on_chain):
                problems.append(f"{name}.{key}: registry {recorded[key]!r} != chain {on_chain!r}")

    if not quiet:
        for p in problems:
            print(f"FAIL  {p}")
        print(f"{len(problems)} problem(s)")
    return len(problems)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--key-file", help="JSON holding private_key (mode 600)")
    ap.add_argument("--token", help="existing ERC-20 to use as the entry fee; omit to deploy a mock")
    ap.add_argument("--entry-fee-usd", type=float, default=1.00)
    ap.add_argument("--entry-decimals", type=int, default=6)
    ap.add_argument("--bond-eth", type=float, default=0.006)
    ap.add_argument("--eth-price-usd", type=float, default=None,
                    help="USD price of the native coin the bond is paid in (ETH on Base, 0G on "
                         "Galileo). Required for a paid token table unless the bond already "
                         "equals 6 x entry fee in the token's own 18-decimal units (the 0G-money "
                         "table). AUD1-03 compares bond * price against 6 x --entry-fee-usd and "
                         "ASSUMES the entry token is worth $1 (a stablecoin); for any other token "
                         "price the escrow in --entry-fee-usd instead.")
    ap.add_argument("--tee-signer", help="the enclave signer address (default: a fresh burner)")
    ap.add_argument("--allow-unproven-token", action="store_true",
                    help="AUD1-04: deploy even though the token probe was SKIPPED (the deployer "
                         "holds none of the named token). The deploy prints a warning and the "
                         "registry records \"token_probe\": \"skipped-by-flag\" so the gap is "
                         "visible to every reader of the registry.")
    ap.add_argument("--model", default="glm-5.3-flash")
    ap.add_argument("--registry", help="with --check: verify this registry against the chain")
    ap.add_argument("--other-registry", action="append", default=[], metavar="PATH",
                    help="with --check: another registry to compare against. ADR-0017 allows one "
                         "vault per table, so two registries naming the same PromptVault exit "
                         "non-zero; repeatable. Default when omitted: every deployments/*.json")
    ap.add_argument("--out", help="registry path to write (default deployments/<chain_id>.json)")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    w3 = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 30}))
    if not w3.is_connected():
        raise SystemExit(f"cannot reach {args.rpc}")

    if args.check:
        if not args.registry:
            raise SystemExit("--check needs --registry")
        registry_path = Path(args.registry)

        def load(path: Path, label: str | None = None) -> tuple:
            try:
                return (label or str(path), json.loads(path.read_text()))
            except OSError as exc:
                raise SystemExit(f"{label or path}: cannot read: {exc}")
            except ValueError as exc:
                raise SystemExit(f"{label or path}: not valid JSON: {exc}")

        family = [load(registry_path)]
        others = [Path(p) for p in args.other_registry]
        if not others:
            # No family named: the deploy directory is the natural neighbourhood. It is where
            # every table this operator deployed is recorded, so it is where a copy-paste vault
            # would show up.
            others = [p for p in sorted(DEPLOYMENTS.glob("*.json"))
                      if p.resolve() != registry_path.resolve()]
        for path in others:
            label = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
            family.append(load(path, label))
        raise SystemExit(1 if check_registry(w3, family[0][1], family=family) else 0)

    if not args.key_file:
        raise SystemExit("--key-file is required for a deploy (never pass a key on the command line)")
    key = json.loads(Path(args.key_file).expanduser().read_text())["private_key"]
    dep = Deployer(w3, key if key.startswith("0x") else "0x" + key)
    print(f"chain {w3.eth.chain_id}, deployer {dep.acct.address}, nonce {dep.nonce()}")

    if args.token:
        token = to_checksum_address(args.token)
        print(f"token {token} (existing)")
    else:
        token = dep.deploy("MockERC20", "USD Coin (mock)", "USDC", args.entry_decimals)
        print(f"token {token} (MOCK — a testnet only choice)")

    hand_eval = dep.deploy("HandEval")
    print(f"HandEval {hand_eval} ({len(w3.eth.get_code(hand_eval))} bytes)")

    entry_fee = int(args.entry_fee_usd * 10**args.entry_decimals)
    bond_wei = int(args.bond_eth * 10**18)
    if bond_wei < MIN_BOND_WEI:
        raise SystemExit(f"bond {args.bond_eth} ETH is below the contract floor {MIN_BOND_WEI} wei")
    # AUD1-03: the bond must underwrite the escrow it protects. The bond is native coin; the entry
    # fee is token units. Two shapes are honest:
    #   * same asset — the 0G-money table (abae4fd) posts bond == 6 x ticket in the token's own
    #     18-decimal unit (W0G and native 0G are 1:1), so no price is needed: the numbers already
    #     are the same asset.
    #   * different assets — a USDC/ETH table. The only honest comparison is a price, so
    #     --eth-price-usd is required and the bond's USD value must cover seats x entry fee.
    # The token side of that price is ASSUMED $1 per token (a stablecoin); the help text says so.
    # Before this, the comment claimed this check existed and the code only refused bond == 0.
    escrow_units = entry_fee * SEATS
    if escrow_units:
        same_asset = args.entry_decimals == 18 and bond_wei >= escrow_units
        if same_asset:
            print(f"bond {bond_wei / 1e18} == escrow {escrow_units / 1e18} in the token's own "
                  f"18-decimal unit (native-money table): same unit, no price needed")
        elif args.eth_price_usd is None:
            raise SystemExit(
                "AUD1-03: a paid table's bond is native coin and its escrow is token units, so "
                f"the bond cannot be shown to cover {SEATS} seats x ${args.entry_fee_usd:.2f} "
                "without a price: pass --eth-price-usd <float> (the entry token is assumed "
                "1 token = $1, i.e. a stablecoin)")
        else:
            bond_usd = bond_wei * args.eth_price_usd / 1e18
            escrow_usd = args.entry_fee_usd * SEATS
            if bond_usd < escrow_usd:
                raise SystemExit(
                    f"AUD1-03: the bond {args.bond_eth} ETH is ${bond_usd:.2f} at "
                    f"--eth-price-usd {args.eth_price_usd}, under the ${escrow_usd:.2f} escrow "
                    f"({SEATS} seats x ${args.entry_fee_usd:.2f}); a bond below the escrow makes "
                    "a cheat profitable, so the table is not deployable at this size")
            print(f"bond ${bond_usd:.2f} >= escrow ${escrow_usd:.2f} "
                  f"({args.bond_eth} ETH at ${args.eth_price_usd})")
    print(f"bond {bond_wei / 1e18} ETH against an escrow of {escrow_units} token units")

    # Mutually referential: vault -> referee, table -> both. CREATE addresses are (sender, nonce).
    n = dep.nonce()
    # +0 HandEval already spent; next three are vault, table, verifier.
    referee = to_checksum_address(rlp_encode_address_nonce(dep.acct.address, n + 2))
    # P-04 / ADR-0017: there is intentionally NO flag to reuse or pass a vault address — the vault
    # is always CREATE'd fresh here, so a deploy cannot put two tables on one refund ledger. A
    # pre-existing vault would carry another table's escrow and its referee's immutable TABLE, and
    # nothing in this script could separate them afterwards; `--check --other-registry` catches a
    # registry that claims otherwise.
    vault = dep.deploy("PromptVault", token, dep.acct.address, referee, VAULT_FEE_BPS,
                       VAULT_ESCAPE_DELAY, DISPUTE_WINDOW)

    params = dict(DEFAULT_PARAMS)
    params_hash = params_hash_for(params)
    canon_version = bytes.fromhex(canon.canon_manifest_version(str(ROOT))[2:])
    seed_salt = keccak(text=f"mad-holdem/{w3.eth.chain_id}/{vault.lower()}")
    model_id = keccak(text=args.model)
    tee_signer = to_checksum_address(args.tee_signer) if args.tee_signer else Account.create().address

    table = dep.deploy(
        "PromptTable", token, vault, dep.acct.address, referee, tee_signer,
        entry_fee, bond_wei, TURN_SECONDS, REG_SECONDS, model_id, params_hash, canon_version,
        seed_salt, libraries={"HandEval": hand_eval},
    )
    verifier = dep.deploy("ReceiptVerifier", table, dep.acct.address, tee_signer, bond_wei,
                          DISPUTE_WINDOW)
    if verifier.lower() != referee.lower():
        raise SystemExit(f"referee prediction wrong: {verifier} != {referee}")

    # --- deploy guards. Each answers a finding that costs no bytecode to prevent. ---------------
    def read(addr, name, fn_name):
        return dep.fn(addr, name, fn_name)().call()

    checks = [
        ("F-4 referee names this table", read(verifier, "ReceiptVerifier", "TABLE"), table),
        ("F-4 vault names this referee", read(vault, "PromptVault", "REFEREE"), verifier),
        ("F-4 table names this vault", read(table, "PromptTable", "VAULT"), vault),
        ("F-4 table names this referee", read(table, "PromptTable", "REFEREE"), verifier),
        ("bond requirement matches", read(table, "PromptTable", "REQUIRED_BOND_WEI"), bond_wei),
        ("registration cap, AUD1-01", read(table, "PromptTable", "REG_SECONDS"), REG_SECONDS),
        ("turn clock cap, R-06", read(table, "PromptTable", "TURN_SECONDS"), TURN_SECONDS),
        ("model pinned", read(table, "PromptTable", "MODEL_ID"), "0x" + model_id.hex()),
        ("canon pinned", read(table, "PromptTable", "CANON_VERSION"), "0x" + canon_version.hex()),
    ]
    def norm(v):
        # bytes32 views come back as bytes; compare as lowercase hex or as text.
        return ("0x" + v.hex()) if isinstance(v, (bytes, bytearray)) else str(v).lower()

    bad = 0
    for label, got, want in checks:
        ok = norm(got) == norm(want)
        print(f"{'ok  ' if ok else 'FAIL'} {label}: {norm(got)}")
        bad += 0 if ok else 1
    if bad:
        raise SystemExit(f"{bad} deploy guard(s) failed; the trio is mis-wired, do not use it")

    # AUD1-04: prove the token credits what it sends before anyone escrows into it.
    probe = max(entry_fee, 1)
    creditable = token_probe(dep, token, vault, probe, mock=args.token is None)
    token_probe_status = "moved"
    if creditable is not None:
        print(f"ok   token probe: {probe} units moved, vault credited {creditable}")
    else:
        # A skip used to be printed and the deploy carried on, so the registry described a token
        # nobody had moved a unit of. For a named token that is now fatal; the flag is the only
        # way past it, it says so loudly, and it is written into the registry.
        if not args.token or not args.allow_unproven_token:
            raise SystemExit(
                f"AUD1-04: the token probe was SKIPPED (the deployer holds none of {token}), so "
                "this deployment cannot show the token credits what it sends; fund the deployer "
                "with the entry fee and retry, or pass --allow-unproven-token to deploy with the "
                "gap recorded in the registry")
        token_probe_status = "skipped-by-flag"
        print("WARNING: token probe SKIPPED by --allow-unproven-token: this table's token is "
              "UNPROVEN (a fee-on-transfer token would be found at the first settlement, not "
              "here) and the registry will say so")

    registry = build_registry(args, w3, dep, token, hand_eval, vault, table, verifier, tee_signer,
                              entry_fee, bond_wei, model_id, params_hash, canon_version, seed_salt,
                              token_probe=token_probe_status)
    path = Path(args.out) if args.out else DEPLOYMENTS / f"{w3.eth.chain_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(registry, indent=2) + "\n")
    shown = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    print(f"\nwrote {shown}")
    print(json.dumps({k: v["address"] for k, v in registry["contracts"].items()}, indent=2))
    print(f"deploy gas {registry['deploy_gas']:,}")


if __name__ == "__main__":
    main()
