#!/usr/bin/env python3
"""live_tee_proof.py — prove 0G's own enclave signature on chain, then verify it.

This is the honest end-to-end test of the trust root (ADR-0013): the receipt is produced by
the provider's enclave, the chain holds it, and the *contract* proves the signer.

What it does:
  1. One live 0G router call, a real poker-decision prompt, pinned to a TeeML listing
     (glm-5.3-flash @ 0x2161583F…348c). Captures the response, the canonical request body,
     and the enclave receipt from /v1/proxy/signature/<ZG-Res-Key>.
  2. Checks locally that the receipt's text is sha256(req):sha256(resp), and that it recovers
     to the on-chain teeSigner from 0G's InferenceServing registry.
  3. Deploys a real ReceiptVerifier on a Base Sepolia fork, with TEE_SIGNER set to the
     provider's enclave key — not a burner, not a mock.
  4. Anchors the enclave's own reqHash/respHash in a fake table's receiptChainOf.
  5. Has the CONTRACT prove it, twice:
       negative — slash(3) with the enclave's signature must revert NoViolation (the bond
                  survives; the enclave signed it, so there is no F3 violation)
       positive — slash(3) with a stranger's signature over the same text must forfeit the bond
     The first call is the proof the contract recovers 0G's key: if our receipt were forged or
     the digest were wrong, it would slash the bond instead of refusing.
  6. Prints the on-chain recovery as an address so it can be compared with 0G's registry.

Spend: one router call (fractions of a cent). No testnet ETH: everything on the fork.

    .venv/bin/python live_tee_proof.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

PROVIDER = "0x2161583F7Ba3A01C011987e418f8cE957649348c"
MODEL = "glm-5.3-flash"
FORK_PORT = 8551



def go_canonical(obj):
    """The bytes the broker actually hashes.

    Measured 2026-12-13, and this is the whole rule: the router re-marshals our body in Go
    before hashing it, and Go writes a float with no fractional part as an integer. So
    `temperature: 0.0` becomes `0` and `top_p: 1.0` becomes `1` — one character shorter each,
    which changes the sha256 and makes a correct receipt look drifted.

    Everything else is preserved: sorted keys, compact separators, UTF-8. No other
    transformation was needed to make a live receipt's hash match (64 key subsets and every
    format variant were tried first, and none of them matched until the float rule was
    applied).
    """
    def norm(v):
        if isinstance(v, float) and v.is_integer():
            return int(v)
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items()}
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v

    return json.dumps(norm(obj), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


# --------------------------------------------------------------------- 1. the enclave call
def call_enclave() -> dict:
    import hashlib

    import teeml_registry
    from runner import ZeroGModel

    model = ZeroGModel(model=MODEL, provider_address=PROVIDER, provider_identity="0g")
    if not model._key:
        raise SystemExit("no 0G key (ZERO_G_API_KEY / 0G_API_KEY)")

    request = {
        "public_state": {
            "street": "flop", "pot": 240, "to_call": 60, "board": ["Ah", "7d", "2c"],
            "positions": {"hero": "button", "villain": "big blind"},
        },
        "seat": 3,
        "hole": ["As", "Ks"],
        "params": {"max_tokens": 1500, "temperature": 0.0, "top_p": 1.0},
        "rnd": "0x5eed",
    }
    t0 = time.time()
    resp = model.respond(request)
    dt = time.time() - t0
    receipt = model.last_receipt or {}
    sig = receipt.get("signature") or {}
    if not sig:
        raise SystemExit("the router returned no ZG-Res-Key / no receipt — wrong listing?")

    sent = receipt["request_body"]
    canon_req = go_canonical(sent)
    resp_body = {k: v for k, v in receipt["response_body"].items() if k != "x_0g_trace"}
    canon_resp = json.dumps(resp_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

    req_hash = hashlib.sha256(canon_req).hexdigest()
    resp_hash = hashlib.sha256(canon_resp).hexdigest()
    signed_req, signed_resp = sig["text"].split(":")

    svc = teeml_registry.preflight(PROVIDER)

    print("=" * 78)
    print("1. THE ENCLAVE CALL  (this spend is the real one)")
    print("=" * 78)
    print(f"  provider        {PROVIDER}")
    print(f"  listing         {svc['model']}  verifiability={svc['verifiability']}  ack={svc['ack']}")
    print(f"  round trip      {dt:.2f}s")
    print(f"  model said      {resp.decode(errors='replace')[:70]!r}")
    print(f"  reqHash         {req_hash}")
    print(f"  respHash        {resp_hash}")
    print(f"  receipt text    {sig['text'][:40]}…{sig['text'][-20:]}")
    print(f"  local req  == signed req   {req_hash == signed_req}")
    print(f"  local resp == signed resp  {resp_hash == signed_resp}")
    print(f"  receipt signer  {sig.get('signing_address')}")
    print(f"  on-chain signer {svc['tee_signer']}")
    assert req_hash == signed_req and resp_hash == signed_resp, "canonicalisation drift"
    assert sig.get("signing_address", "").lower() == svc["tee_signer"].lower(), "signer mismatch"
    print("  → the enclave's receipt covers the exact bytes we hold")

    return {
        "req_hash": req_hash, "resp_hash": resp_hash,
        "response_body": canon_resp,  # the exact bytes the enclave signed
        "sig": sig["signature"], "text": sig["text"],
        "signer": sig["signing_address"], "response": resp.decode(errors="replace"),
        "model": svc["model"],
    }


# --------------------------------------------------------------------- 2. recovery, locally
def recover(text: str, sig_hex: str) -> str:
    from eth_account import Account
    from eth_account.messages import encode_defunct
    raw = bytes.fromhex(sig_hex[2:] if sig_hex.startswith("0x") else sig_hex)
    return Account.recover_message(encode_defunct(text=text), signature=raw)


# --------------------------------------------------------------------- 3. the chain
def anvil(rpc: str, port: int) -> subprocess.Popen:
    p = subprocess.Popen(
        ["anvil", "--fork-url", rpc, "--chain-id", "84532", "--port", str(port), "--silent",
         "--base-fee", "9000000", "--disable-min-priority-fee"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=os.setsid,
    )
    return p


def main() -> int:
    proof = call_enclave()

    local_signer = recover(proof["text"], proof["sig"])
    print(f"  local ecrecover  {local_signer}")
    assert local_signer.lower() == proof["signer"].lower(), "local recovery disagrees"
    print("  → 0G's signature recovers to 0G's registered enclave key")

    # ---------------------------------------------------------------- on chain
    from eth_utils import keccak, to_checksum_address
    from eth_abi import encode as abi_encode
    from web3 import Web3

    import e2e.run_e2e as e  # reuse the deployer and artifact plumbing

    print()
    print("=" * 78)
    print("2. THE CHAIN PROVES IT  (Base Sepolia fork)")
    print("=" * 78)
    proc = anvil("https://sepolia.base.org", FORK_PORT)
    try:
        w3 = e.wait_rpc(f"http://127.0.0.1:{FORK_PORT}")
        dep = e.Deployer(w3, "0x" + "11" * 32)
        # fund the deployer on the fork by impersonation-free transfer from an anvil account
        rich = w3.eth.accounts[0]
        w3.provider.make_request("anvil_setBalance", [dep.acct.address, hex(10 ** 19)])
        w3.provider.make_request("anvil_setBalance", [rich, hex(10 ** 19)])

        BOND = 10 ** 16  # 0.01 ETH

        def leaf_chain(leaf_words: list[bytes]) -> bytes:
            """chain = keccak(abi.encode(bytes32(0), keccak(concat of the nine words)))."""
            from eth_utils import keccak as k
            leaf_hash = k(b"".join(leaf_words))
            return k(abi_encode(["bytes32", "bytes32"], [bytes(32), leaf_hash]))

        # The response says MOVE|k|s; F4 parses that, so the leaf must record the same k/s or
        # _checkMove would find a mismatch before F3 is reached. Parsing the real response is
        # also what proves nothing was staged: these numbers come from 0G's bytes.
        resp_bytes = proof["response_body"]
        move = proof["response"].encode()
        rec_kind = int(chr(move[5]), 16)
        rec_size = 15 if move[7:8] == b"F" else int(chr(move[7]), 16)
        print(f"  response says    MOVE|{rec_kind}|{'F' if rec_size == 15 else rec_size}"
              f"  -> leaf records {rec_kind}/{rec_size}")

        def make_leaf(sig_hash: bytes) -> list[bytes]:
            from eth_utils import keccak as k
            return [
                bytes.fromhex(proof["req_hash"]),
                bytes.fromhex(proof["resp_hash"]),
                k(text=proof["model"]),          # model id
                k(text="{}"),                     # params hash
                (12).to_bytes(32, "big"),         # turn
                (3).to_bytes(32, "big"),          # seat
                rec_kind.to_bytes(32, "big"),
                rec_size.to_bytes(32, "big"),
                sig_hash,
            ]

        # The registry returns lowercase; web3 only accepts checksummed addresses.
        signer_cs = Web3.to_checksum_address(proof["signer"])

        def deploy_referee(leaf_words: list[bytes]) -> str:
            root = leaf_chain(leaf_words)
            stub = dep.deploy("ProofTableStub", root, dep.acct.address)
            v = dep.deploy("ReceiptVerifier", stub, w3.eth.accounts[1],
                           signer_cs, BOND, 7 * 24 * 3600)
            dep.tx(v, "ReceiptVerifier", "depositBond", value=BOND)
            return v

        sig_hash = keccak(bytes.fromhex(proof["sig"][2:]))
        leaf = make_leaf(sig_hash)
        verifier = deploy_referee(leaf)
        stub_addr = dep.call(verifier, "ReceiptVerifier", "TABLE").call()
        print(f"  ReceiptVerifier  {verifier}")
        print(f"  TEE_SIGNER       {proof['signer']}   (0G's enclave, from the registry)")
        print(f"  table stub       {stub_addr}  (chain root anchored over the real receipt)")
        print(f"  bond posted      {BOND / 1e18} ETH")

        root_expected = leaf_chain(leaf)
        root_onchain = dep.call(verifier, "ReceiptVerifier", "TABLE").call()
        stub_root = dep.call(root_onchain, "ProofTableStub", "receiptChainOf", 12).call()
        print(f"  root computed    {root_expected.hex() if isinstance(root_expected, bytes) else root_expected}")
        print(f"  root on chain    {stub_root.hex() if isinstance(stub_root, bytes) else stub_root}")
        print(f"  roots agree      {root_expected.hex() == stub_root.hex() if isinstance(root_expected, bytes) else root_expected == stub_root}")

        evidence = abi_encode(["bytes32[]", "uint256", "bytes", "bytes"],
                              [leaf, 0, proof["response_body"],
                               bytes.fromhex(proof["sig"][2:])])

        print()
        print("  negative: slash(3) with 0G's OWN signature — must NOT punish the table")
        try:
            dep.call(verifier, "ReceiptVerifier", "slash", 3, 12, evidence).call(
                {"from": w3.eth.accounts[2]})
            print("    x slash returned without reverting — the check proved nothing")
            return 1
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "NoViolation" in msg or "162e2108" in msg:
                print("    ok contract recovered 0G's key and refused (NoViolation)")
            else:
                print(f"    x reverted for the wrong reason: {msg.splitlines()[0][:160]}")
                return 1
        print(f"    bond intact: {dep.call(verifier, 'ReceiptVerifier', 'bond').call() / 1e18} ETH")

        print()
        print("  positive: slash(3) with a STRANGER's signature over the same text")
        from eth_account import Account as _Acct
        from eth_account.messages import encode_defunct as _defunct
        stranger = _Acct.create()
        forged = stranger.sign_message(_defunct(text=proof["text"])).signature
        forged_leaf = make_leaf(keccak(forged))
        verifier2 = deploy_referee(forged_leaf)
        forged_evidence = abi_encode(["bytes32[]", "uint256", "bytes", "bytes"],
                                     [forged_leaf, 0, proof["response_body"], forged])
        dep.call(verifier2, "ReceiptVerifier", "slash", 3, 12, forged_evidence).call(
            {"from": w3.eth.accounts[2]})
        dep.tx(verifier2, "ReceiptVerifier", "slash", 3, 12, forged_evidence)
        bond_after = dep.call(verifier2, "ReceiptVerifier", "bond").call()
        print(f"    ok bond forfeited: {bond_after / 1e18} ETH (was {BOND / 1e18})")
        assert bond_after == 0, "the forged signature did not slash"

        print()
        print("  control: the SAME honest receipt, against a verifier pinned to a different key")
        # If the negative case were vacuous (e.g. the check never ran), this would also refuse.
        # It must NOT: with the wrong TEE_SIGNER the honest receipt is a forgery to that verifier.
        other = dep.deploy("ReceiptVerifier",
                           dep.call(verifier, "ReceiptVerifier", "TABLE").call(),
                           w3.eth.accounts[1], _Acct.create().address, BOND, 7 * 24 * 3600)
        dep.tx(other, "ReceiptVerifier", "depositBond", value=BOND)
        dep.call(other, "ReceiptVerifier", "slash", 3, 12, evidence).call({"from": w3.eth.accounts[2]})
        dep.tx(other, "ReceiptVerifier", "slash", 3, 12, evidence)
        other_bond = dep.call(other, "ReceiptVerifier", "bond").call()
        print(f"    ok bond forfeited under a wrong key: {other_bond / 1e18} ETH -> the check is real")
        assert other_bond == 0, "the negative case proves nothing: a wrong key also refused"

        print()
        print("=" * 78)
        print("RESULT: a live 0G receipt was proven by the contract, not by a mock.")
        print(f"  enclave signer   {proof['signer']}")
        print("  honest receipt   refused as NoViolation (recovery == TEE_SIGNER)")
        print("  forged receipt   forfeited the bond (recovery != TEE_SIGNER)")
        print("=" * 78)
        out = ROOT / "e2e" / "artifacts" / "live-tee-proof.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "provider": PROVIDER, "model": proof["model"], "signer": proof["signer"],
            "req_hash": proof["req_hash"], "resp_hash": proof["resp_hash"],
            "response": proof["response"][:500], "verifier": verifier,
            "ate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }, indent=1))
        print(f"  receipt written  {out}")
        return 0
    finally:
        try:
            os.killpg(os.getpgid(proc.pid), 15)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main())
