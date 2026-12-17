#!/usr/bin/env python3
"""runner.py — the dealer: drives a Mad Holdem table, calls a model per turn, submits moves.

What it does (BUILD-SPEC 2.3, 4.1, 5, G-3, G-9):
  * starts hands, advances streets, calls showdown and settle — all permissionless calls, made by
    us only because somebody has to make them;
  * builds each seat's request through canon.py (the only request assembler, ADR-0001);
  * asks the model, parses the fixed `MOVE|k|s` envelope (never rewriting it), and submits ONE
    transaction per turn (`act`), which anchors the turn's hashes in the hand's rolling chain;
  * anchors each hand's bundle hash when the hand ends; with `--publish-to-0g` it uploads the
    bundles at settlement, immediately before `settle()` — prompts stay private while the
    table is live (decision 2026-12-12);
  * applies the deterministic timeout when a model answers garbage or the clock runs out.

It does NOT decide who wins: the chain validates every bet and settles the pots (ADR-0004).

    python runner.py --config e2e/config.json [--until-settled] [--plant-fraud 7]

Never prints a private key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import canon
import publish
import teeml_registry
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_abi import encode as abi_encode
from web3 import Web3
from web3.providers.rpc import HTTPProvider

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"

KIND_FOLD, KIND_CHECK, KIND_CALL, KIND_BET, KIND_RAISE = 0, 1, 2, 3, 4
SIZE_THIRD, SIZE_TWO_THIRDS, SIZE_POT, SIZE_ALL_IN, SIZE_NONE = 0, 1, 2, 3, 15
KIND_NAMES = {KIND_FOLD: "fold", KIND_CHECK: "check", KIND_CALL: "call", KIND_BET: "bet", KIND_RAISE: "raise"}
SIZE_NAMES = {SIZE_THIRD: "third", SIZE_TWO_THIRDS: "two_thirds", SIZE_POT: "pot", SIZE_ALL_IN: "all_in"}


# --------------------------------------------------------------------------- ABI loading


def abi(name: str) -> list:
    path = OUT / f"{name}.sol" / f"{name}.json"
    if not path.exists():
        raise SystemExit(f"missing artifact {path} — run `forge build` first")
    return json.loads(path.read_text())["abi"]


class FailoverProvider(HTTPProvider):
    """Try each endpoint in turn; keep per-endpoint headers.

    A public node refuses a bare client and resets sockets under load; Venice's JSON-RPC proxy
    wants a bearer token. Both speak plain JSON-RPC, so rotation is a matter of swapping the URL
    and headers between attempts, not of a second client."""

    def __init__(self, endpoints):
        self._eps = list(endpoints)          # [(url, headers)]
        self._idx = 0
        url, headers = self._eps[0]
        super().__init__(url, request_kwargs={"headers": headers})
        self._request_kwargs = {"headers": headers}

    def make_request(self, method, params):
        last = None
        for _ in range(len(self._eps)):
            try:
                return super().make_request(method, params)
            except Exception as exc:  # noqa: BLE001 - any transport failure earns the next endpoint
                last = exc
                self._idx = (self._idx + 1) % len(self._eps)
                url, headers = self._eps[self._idx]
                self.endpoint_uri = url
                self._request_kwargs = {"headers": headers}
        raise last


def _venice_key() -> str:
    import os
    path = os.path.expanduser("~/.hermes/.env")
    try:
        for line in open(path):
            if line.startswith("VENICE_FALLBACK_KEY="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def endpoints_for(rpc: str, chain_id: int, prefer: str = "public") -> list:
    """Primary first, Venice second. Venice covers base-sepolia and base-mainnet; it is a fallback
    for reads (and a last resort for writes), not a load-balancer."""
    ua = {"Content-Type": "application/json", "User-Agent": "mad-holdem/1.0"}
    key = _venice_key()
    net = {84532: "base-sepolia", 8453: "base-mainnet"}.get(chain_id)
    public = (rpc, dict(ua))
    venice = (f"https://api.venice.ai/api/v1/crypto/rpc/{net}",
              dict(ua, Authorization=f"Bearer {key}")) if (key and net) else None
    if prefer == "venice" and venice:
        return [venice, public]
    return [public] + ([venice] if venice else [])


class Chain:
    """Minimal transacting client. Every write goes through here so nonce/gas handling is one place."""

    # A public RPC resets connections under load; a 45-hand game cannot depend on one clean socket.
    RETRIES = 5

    def _retry(self, fn, what: str = "rpc"):
        import time as _t
        from web3.exceptions import Web3RPCError
        last = None
        for attempt in range(self.RETRIES):
            try:
                return fn()
            except (OSError, TimeoutError) as exc:  # connection resets surface as OSErrors
                last = exc
                _t.sleep(1.0 * (attempt + 1))
            except Web3RPCError as exc:  # a public node's 25 req/s cap is a "try again", not a bug
                if "request limit" not in str(exc) and "-32007" not in str(exc):
                    raise
                last = exc
                _t.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"{what} failed after {self.RETRIES} attempts: {last}")

    def __init__(self, rpc: str, key: str, verbose: bool = True, priority_fee_wei: int | None = None):
        self.priority_fee_wei = priority_fee_wei
        self.w3 = Web3(Web3.HTTPProvider(rpc))
        # Rotate to the Venice proxy when the public node drops a connection (see endpoints_for).
        try:
            self.w3.provider = FailoverProvider(
                endpoints_for(rpc, self.w3.eth.chain_id, os.environ.get("MADHOLDEM_RPC_ROLE", "public"))
            )
        except Exception:  # noqa: BLE001 - a provider swap must never stop the run
            pass
        if not self.w3.is_connected():
            raise SystemExit(f"cannot reach {rpc}")
        self.acct = Account.from_key(key)
        self.verbose = verbose
        self.gas: list[int] = []

    def contract(self, address: str, name: str):
        return self.w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi(name))

    def send(self, fn, gas_mult: float = 1.3):
        # Do not tip more than the base fee: a fork's node default (1 gwei) would make the deploy
        # gate's measured cost a fiction.
        gas_price = self.w3.eth.gas_price
        # A chain with an enforced tip floor (0G Galileo: 100 gwei, while it QUOTES 2000) needs a
        # fixed tip; elsewhere, never tip more than the base fee.
        tip = (self.priority_fee_wei if self.priority_fee_wei is not None
               else min(self.w3.eth.max_priority_fee, gas_price))
        tx = {
            "from": self.acct.address,
            "nonce": self.w3.eth.get_transaction_count(self.acct.address, "pending"),
            "chainId": self.w3.eth.chain_id,
            "maxFeePerGas": gas_price * 2 + tip,
            "maxPriorityFeePerGas": tip,
            "gas": 2_000_000,
        }
        tx = fn.build_transaction(tx)
        try:
            tx["gas"] = int(self.w3.eth.estimate_gas(tx) * gas_mult)
        except Exception as exc:  # noqa: BLE001 - keep the default gas and report the call site
            print(f"    !! estimate failed for {fn.fn_name}{tuple(fn.args)}: {exc}")
            tx.pop("gas", None)
            tx["gas"] = 2_000_000
        signed = self.acct.sign_transaction(tx)
        h = self._retry(lambda: self.w3.eth.send_raw_transaction(signed.raw_transaction), "send")
        r = self._retry(lambda: self.w3.eth.wait_for_transaction_receipt(h, timeout=180), "receipt")
        if r["status"] != 1:
            raise RuntimeError(f"tx reverted ({self._revert_name(fn)}): {fn.fn_name} {h.hex()}")
        self.gas.append(int(r["gasUsed"]))
        if self.verbose:
            print(f"    · {fn.fn_name} gas={r['gasUsed']}")
        return r

    def _revert_name(self, fn) -> str:
        """Name the custom error a reverted call hits, by replaying it as an eth_call.

        The replay runs at the current block, so it reports what the contract says NOW; for a
        clock expiry that is the same ErrTurnExpired the mined transaction hit. Returns
        'unknown' rather than guessing when the replay does not revert or the error is not in
        the ABI.
        """
        try:
            fn.call({"from": self.acct.address})
            return "replay did not revert"
        except Exception as exc:  # noqa: BLE001
            text = f"{exc} {getattr(exc, 'data', '')} {exc.args}"
            try:
                for item in fn.contract_abi:
                    if item.get("type") != "error":
                        continue
                    sig = f"{item['name']}({','.join(i['type'] for i in item.get('inputs', []))})"
                    if item["name"] in text or Web3.keccak(text=sig)[:4].hex() in text:
                        return item["name"]
            except Exception:  # noqa: BLE001
                pass
            return "unknown: " + text[:120]

    def call(self, fn, *args):
        return fn(*args).call() if args else fn().call()


# --------------------------------------------------------------------------- model adapters


@dataclass
class ModelParams:
    name: str
    temperature: float = 0.7
    top_p: float = 0.95
    # 2500, not 1500: docs/TOKEN-BUDGET-AB.md measured the 1500 cap truncating 3 of 20 hard
    # states (A1 16/20 answered) while 2500 answered 20/20 and rescued one 2,370-token answer.
    # The cap is part of the signed body and the table's PARAMS_HASH, so it is a deploy decision.
    max_tokens: int = 2500
    seed_policy: str = "fixed"

    def as_dict(self) -> dict:
        return {
            "max_tokens": self.max_tokens,
            "seed_policy": self.seed_policy,
            "temperature": self.temperature,
            "top_p": self.top_p,
        }


MOCK_MODEL_NAME = "mock/policy-v1"


class MockModel:
    """A deterministic policy bot. It is NOT an LLM and the report says so: the e2e proves the
    chain, the receipts and the verification, not the quality of any prompt."""

    name = MOCK_MODEL_NAME
    reasoning_effort = ""  # not sent; the mock does not reason

    def respond(self, request: dict) -> bytes:
        ps = request["public_state"]
        seat = request["seat"]
        to_call = ps["to_call"]
        pot = max(ps["pot"], 1)
        rnd = int(request["rnd"], 16)
        roll = rnd % 100

        if to_call == 0:
            # Preflop with nothing to call means we are the big blind with limpers in front: a bet
            # is illegal there (there is already a live bet), so check. Postflop a bet is open.
            if ps["street"] != "preflop" and roll < 25:
                return self._fmt(KIND_BET, SIZE_THIRD, "probe")
            return self._fmt(KIND_CHECK, SIZE_NONE, "check back")
        if to_call * 4 <= pot:
            if roll < 10 and ps["street"] in ("flop", "turn", "river"):
                return self._fmt(KIND_RAISE, SIZE_TWO_THIRDS, "raise for value")
            return self._fmt(KIND_CALL, SIZE_NONE, "call")
        return self._fmt(KIND_FOLD, SIZE_NONE, "fold to pressure")

    @staticmethod
    def _fmt(kind: int, size: int, note: str) -> bytes:
        """The answer as a provider response document, the shape the 0G lane signs.

        Both lanes must produce the same response shape, or respHash means different things
        on the two of them and every verifier check is lane-specific. The MOVE line lives in
        choices[0].message.content; the wrapper carries the keys the enclave actually signed.
        """
        s = "F" if size == SIZE_NONE else str(size)
        import json as _json
        content = f"MOVE|{kind}|{s}\n{note}"
        doc = {"choices": [{"finish_reason": "stop",
                            "index": 0,
                            "logprobs": None,
                            "message": {"content": content, "role": "assistant"}}],
               "created": 0,
               "id": "mock",
               "model": "mock/policy-v1",
               "object": "chat.completion",
               "usage": {"completion_tokens": 0, "completion_tokens_details": {"reasoning_tokens": 0},
                         "prompt_tokens": 0, "total_tokens": 0}}
        return _json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class ZeroGModel:
    """Adapter A: the real 0G router lane, with TeeML receipt capture.

    Calls POST https://router-api.0g.ai/v1/chat/completions with our 0G API key
    (env ZERO_G_API_KEY, else 0G_API_KEY, else ~/.hermes/.env), pinned to the TeeML
    listing chosen at deploy time. Emits both the response bytes AND, when the router
    returns a ZG-Res-Key, the enclave's signature receipt fetched from the provider's
    /v1/proxy/signature/<key> endpoint — the pair the verifier's F3 class checks.

    Canonical hashing rules (docs/TEEML-VERIFICATION.md, measured):
      reqHash  = sha256(json.dumps(body, sort_keys=True, separators=(",",":"),
                                   ensure_ascii=False).encode())
      respHash = sha256(canonical(body-with-x_0g_trace-dropped))
    """

    ROUTER = "https://router-api.0g.ai/v1/chat/completions"
    name = "0g"  # provider identity; the MODEL name is `self.model` (see Runner.model_params)
    reasoning_effort = ""  # not sent: the broker rewrites it, which breaks the enclave hash

    def __init__(self, model: str, provider_address: str | None = None,
                 provider_identity: str | None = None):
        self.model = model
        self.provider_address = provider_address
        self.provider_identity = provider_identity
        self._key: str = self._load_key()
        self.last_receipt: dict | None = None

    @staticmethod
    def _load_key() -> str:
        import os
        for var in ("ZERO_G_API_KEY", "0G_API_KEY"):
            k = os.environ.get(var, "")
            if k:
                return k
        path = os.path.expanduser("~/.hermes/.env")
        try:
            for line in open(path):
                if line.startswith(("ZERO_G_API_KEY=", "0G_API_KEY=")):
                    return line.split("=", 1)[1].strip()
        except OSError:
            pass
        return ""

    def _headers(self) -> dict:
        h = {
            "Content-Type": "application/json",
            "User-Agent": "mad-holdem/1.0 (0G router)",
            "Authorization": f"Bearer {self._key}",
        }
        # Pin one upstream listing: the TeeML signer is per-listing, so the receipt
        # must come from the exact provider the table pinned at seal time.
        if self.provider_address:
            h["X-0G-Provider-Address"] = self.provider_address
        if self.provider_identity:
            h["X-0G-Provider-Identity"] = self.provider_identity
        return h

    def respond(self, request: dict) -> bytes:
        """Return the model's answer as the canonical provider response (Go-JSON, x_0g_trace dropped).

        That document is what respHash covers, because it is what the enclave signs. The MOVE
        line lives in choices[0].message.content; canon.parse_response reads it out.
        """
        import json as _json
        import requests as _req
        if not self._key:
            raise SystemExit("ZeroGModel: no 0G API key (ZERO_G_API_KEY/0G_API_KEY/env file)")

        req_bytes = request.get("request")
        if not isinstance(req_bytes, (bytes, bytearray)):
            raise RuntimeError(
                "ZeroGModel.respond needs the canonical request bytes in request['request'] — "
                "the anchored body must be the sent body, so it cannot be rebuilt here")

        payload = None  # recorded for the receipt; the bytes actually sent are req_bytes
        # The router rate-limits per key and returns 429 with no Retry-After. A game turn that
        # dies on a transient 429 would be recorded as a timeout, so back off and retry: a
        # short turn clock must not turn router throttling into a lost hand.
        import time as _t
        last = None
        for attempt in range(8):
            try:
                r = _req.post(self.ROUTER, data=bytes(req_bytes), headers=self._headers(),
                              timeout=90)
            except (_req.exceptions.Timeout, _req.exceptions.ConnectionError) as exc:
                # A cold TeeML provider can hold the connection past 90s (measured: glm-5.3-flash
                # answered the same body in 24s and in >60s on consecutive calls). Transport
                # failures are retried exactly like a 5xx, never surfaced as a model error.
                last = exc
                _t.sleep(min(2 ** attempt * 3, 45))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = r
                _t.sleep(min(2 ** attempt * 3, 45))
                continue
            r.raise_for_status()
            break
        else:
            detail = (f"HTTP {last.status_code} {last.text[:200]}"
                      if hasattr(last, "status_code") else repr(last)[:200])
            raise ProviderUnavailable(f"0G router refused the call after 8 attempts: {detail}")
        zg_res_key = r.headers.get("ZG-Res-Key", "") or r.headers.get("zg-res-key", "")
        body = r.json()
        # The receipt the enclave signs covers the response WITHOUT the router's trace key.
        clean = {k: v for k, v in body.items() if k != "x_0g_trace"}
        self.last_receipt = {
            "zg_res_key": zg_res_key,
            "request_body": payload,
            "response_body": body,
        }
        if zg_res_key:
            try:
                self.last_receipt["signature"] = self._fetch_signature(zg_res_key)
            except Exception as exc:  # noqa: BLE001 - ReceiptTee refuses the turn; say why here
                print(f"    ! no TeeML receipt for this turn: {exc!r:.200}")
        else:
            print("    ! the router returned no ZG-Res-Key; this turn has no TeeML receipt")
        # respHash must cover exactly what the enclave hashed, so the returned bytes ARE the
        # canonical response document, not the move text inside it.
        return _json.dumps(clean, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False).encode("utf-8")

    def _fetch_signature(self, zg_res_key: str) -> dict:
        """Fetch the enclave receipt for one router call. Provider URL and signer are
        resolved from the 0G InferenceServing registry (see docs/TEEML-VERIFICATION.md);
        the listing MUST be pinned or the receipt belongs to a different provider."""
        import requests as _req
        if not self.provider_address:
            raise RuntimeError("signature fetch requires a pinned provider address")
        svc = teeml_registry.get_service(self.provider_address)
        url = svc["url"].rstrip("/")
        # Three attempts with a short backoff: the endpoint answers in ~0.5 s when healthy
        # (99/99 in the 12-14 probe), and one transient failure ended a live 45-hand table at
        # hand 1 turn 4. The budget stays well inside the 90 s turn clock.
        last = None
        for attempt in range(3):
            try:
                r = _req.get(
                    f"{url}/v1/proxy/signature/{zg_res_key}",
                    params={"model": self.model},
                    headers={"User-Agent": "mad-holdem/1.0"},
                    timeout=15,
                )
                r.raise_for_status()
                return r.json()
            except Exception as exc:  # noqa: BLE001 - transport or HTTP status, retried alike
                last = exc
                print(f"    ! signature fetch attempt {attempt + 1}/3 failed: {exc!r:.160}")
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"signature fetch failed after 3 attempts: {last!r:.200}")


_SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def _unrecoverable_reason(sig: bytes, text: str, tee_signer: str):
    """Why `ReceiptVerifier._tryRecover` would refuse this signature, or None if it would accept.

    Mirrors the court's rules: 65 bytes, v in {0,1,27,28}, low-`s`, and the recovered address is
    the TEE signer. Pinned against the contract by tests/test_receipt_tee_guard.py.
    """
    if len(sig) != 65:
        return f"signature is {len(sig)} bytes, the court needs 65"
    v = sig[64]
    if v < 27:
        v += 27
    if v not in (27, 28):
        return f"recovery byte {sig[64]} is not 0/1/27/28"
    if int.from_bytes(sig[32:64], "big") > _SECP256K1_N // 2:
        return "high-s (malleable form); the court's _tryRecover refuses it"
    from eth_account import Account
    try:
        who = Account.recover_message(encode_defunct(text=text), signature=sig[:64] + bytes([v]))
    except Exception as exc:  # noqa: BLE001
        return f"does not recover: {exc}"
    if who.lower() != str(tee_signer).lower():
        return f"recovers to {who}, not the TEE signer {tee_signer}"
    return None


class MockTee:
    """Adapter B: a local signer standing in for a TEE. Registered in the mock registry."""

    def __init__(self, key: str):
        self.acct = Account.from_key(key)

    @property
    def address(self) -> str:
        return self.acct.address

    def sign_receipt(self, req_hash: bytes, resp_hash: bytes) -> bytes:
        """The exact receipt 0G's enclave produces (docs/TEEML-VERIFICATION.md):

            EIP-191 personal_sign over "<sha256(req) hex>:<sha256(resp) hex>"

        Lowercase, no `0x`, colon-joined — 129 bytes. The contract verifies this text, not a
        digest of the leaf's other words, so a mock that signed anything else would be testing a
        format the real provider never emits.
        """
        text = f"{req_hash.hex()}:{resp_hash.hex()}".encode("ascii")
        digest = Web3.keccak(b"\x19Ethereum Signed Message:\n129" + text)
        signed = self.acct.unsafe_sign_hash(digest)
        return signed.signature


class ProviderUnavailable(RuntimeError):
    """The inference provider did not answer this turn (429 overloaded, 5xx, transport) after the
    adapter's own retries. Per-turn and transient, like NoReceipt: the runner loses the TURN to
    the permissionless actTimeout, never the game. A missing API key is NOT this class (it is a
    configuration fault and stops the run).
    """


class NoReceipt(RuntimeError):
    """This turn has no enclave signature to anchor (no ZG-Res-Key, or the fetch failed).

    Transient and per-turn: the runner loses the TURN (actTimeout decides), never the game. A
    signature over a DIFFERENT pair, or one the court cannot recover, is NOT this class: those are
    systematic faults (canonicalisation drift, wrong signer) and still stop the run loudly.
    """


class ReceiptTee:
    """Adapter B: 0G's OWN enclave receipt, not a local signer.

    We cannot sign as the provider's TEE — nobody but the enclave can. What we *can* do is
    carry the signature the enclave already produced for this turn, fetched from the
    provider's `/v1/proxy/signature/<ZG-Res-Key>` endpoint, and refuse to anchor anything
    else. That is what makes the testnet receipt genuine: the bytes come from 0G, and the
    contract can recover them to `TEE_SIGNER`.

    The guard matters more than the happy path. Per docs/TEEML-VERIFICATION.md the enclave
    signs `"<sha256(request)>:<sha256(response)>"` for the body IT received; if our
    canonicalisation drifted, the receipt would be about a different pair and anchoring it
    would poison the hand root. So a text mismatch is a hard failure, never a fallback.
    """

    def __init__(self, model: ZeroGModel, tee_signer: str):
        self.model = model
        self.tee_signer = tee_signer

    @property
    def address(self) -> str:
        return self.tee_signer

    def sign_receipt(self, req_hash: bytes, resp_hash: bytes) -> bytes:
        receipt = getattr(self.model, "last_receipt", None) or {}
        sig_obj = receipt.get("signature")
        if not sig_obj:
            raise NoReceipt(
                "ReceiptTee: this turn has no TeeML receipt (no ZG-Res-Key from the router, or "
                "the signature fetch failed). Refusing to anchor a turn we cannot prove."
            )
        expect = f"{req_hash.hex()}:{resp_hash.hex()}"
        got = sig_obj.get("text", "")
        if got != expect:
            raise RuntimeError(
                "ReceiptTee: the enclave signed a different pair than we are anchoring.\n"
                f"  signed : {got!r}\n  anchoring: {expect!r}\n"
                "That is a canonicalisation drift — the request body we hashed is not the body "
                "the router forwarded."
            )
        raw = sig_obj["signature"]
        sig = bytes.fromhex(raw[2:] if raw.startswith("0x") else raw)
        # The court treats an ANCHORED signature it cannot recover to TEE_SIGNER as the operator's
        # violation (AUD3-F1/F2: once the bytes are the operator's, no refusal may favour it). The
        # runner is therefore the only place that can keep an honest operator from anchoring one,
        # exactly as `canon.parse_response` does for the move. Refuse here — same stance as a
        # missing receipt — rather than put a bond behind a signature the court will not accept.
        problem = _unrecoverable_reason(sig, expect, self.tee_signer)
        if problem:
            raise RuntimeError(
                f"ReceiptTee: refusing to anchor a signature the court would not accept: {problem}"
            )
        return sig


# --------------------------------------------------------------------------- runner


class PublicationFailed(RuntimeError):
    """A hand's bundle could not be published before settlement, so `settle()` was not sent.

    Fail-closed on purpose. `anchorHand` already posted the bundle's hash at hand end — a
    commitment that reveals nothing — but an anchor whose file nobody can fetch is worse than a
    missing one: it looks like a record. The bytes are uploaded only immediately before
    `settle()`, because a bundle carries the seats' prompts and prompts stay private while a
    table is live (decision 2026-12-12). A table stopped here is still refundable through the
    vault (`escape`/`settleAbandoned`), so the cost of this failure is the operator's run, not
    the players' fees — which is the direction ADR-0017 says every failure should point.
    """


class Runner:
    # An `act` that reverts gets one re-read and retry: the transaction may have failed to
    # broadcast while the state the model answered is still current, and a revert costs nothing.
    # A second revert with the state unchanged is not transient — the same request would be paid
    # for on every loop pass — so the turn is then abandoned like any other lost turn.
    ACT_REVERT_LIMIT = 2

    # Seconds of turn clock a re-ask must have left before the runner will buy it.
    #
    # The contract gives a turn 90 s. A re-ask is a second FULL model call, so it only makes
    # sense if that call can finish and `act` can still land before `liveDeadline`:
    #   * median re-ask wall time = 17.2 s. The six re-asks visible in
    #     measurements/live45-attempt2-2026-12-14.log took 15.2, 17.1, 17.1, 17.2, 20.5, 23.0 s;
    #     independently, the answered calls in measurements/token-budget-ab-2026-12-14.jsonl
    #     have a 14.7 s median (n=89), so 17.2 s is an honest typical second call.
    #   * act() submission margin = 10 s: one transaction, estimate_gas + broadcast + receipt.
    #     The live lane is Base Sepolia (chain id 84532, 2 s blocks), so send-to-receipt is
    #     ~2-4 s; 10 s leaves room for a slow gas estimate and one retry.
    #   17.2 + 10 = 27.2 s -> 30 s, rounded up for ~3 s of slack over the median call.
    # A re-ask slower than 30 s can still miss the clock; the gate only refuses calls that
    # cannot fit at all, and it never rewrites or invents a move.
    REASK_MIN_SECONDS = 30

    # Upload attempts before a hand stops the table, and the wait between them. One 140 KB bundle
    # took 5.5 s and 0.79 0G on Galileo (measurements in the mad-holdem-build skill); a transient
    # provider fault is worth two more tries, and a third failure is systematic — an unfunded
    # storage wallet reverts EVERY upload with `execution reverted` (docs/0G-INFRA-ISSUES.md).
    PUBLISH_TRIES = 3
    PUBLISH_BACKOFF_SECONDS = (1.0, 3.0)

    def __init__(self, cfg: dict, chain: Chain, model, tee: MockTee, publisher=None,
                 publish_meta: dict | None = None):
        self.cfg = cfg
        self.chain = chain
        self.model = model
        self.tee = tee
        self.table = chain.contract(cfg["table"], "PromptTable")
        self.prompts: dict[int, str] = {int(k): v for k, v in cfg["prompts"].items()}
        # `name` must be the MODEL name the table committed, not the provider identity. ZeroGModel
        # carried `name = "0g"` (the provider identity), so every 0G-lane game failed MODEL: the
        # runner recorded a commit over "0g" while the table had committed the real model id.
        self.model_params = ModelParams(
            name=getattr(model, "model", None) or getattr(model, "name", cfg.get("model", "mock")),
            **cfg["params"])
        self.model_hash = Web3.keccak(text=self.model_params.name)
        self.model_id = self.table.functions.MODEL_ID().call()
        self.params_hash = self.table.functions.PARAMS_HASH().call()
        self.seed = int(cfg["seed"], 16)
        self.fraud_hand = int(cfg.get("plant_fraud_hand") or 0)
        # F2 (plant_fraud_class="view"): show the model ANOTHER seat's cards instead of recording
        # a different move. This is the crime F2 exists for, planted at the same point and in the
        # same way F4 is, so the real court sees a real lie in a real anchored body.
        self.fraud_class = str(cfg.get("plant_fraud_class") or "move")
        self.fraud_done = False
        self.turns = 0
        self.fraud_turn: tuple[int, int] | None = None
        self.max_hands = int(cfg.get("max_hands") or 45)
        self.artifacts = Path(cfg["artifacts_dir"]) if cfg.get("artifacts_dir") else None
        self.table_address = str(cfg.get("table") or "")
        self.bundles: dict[int, list] = {}
        self._anchored: set[int] = set()
        # P-23: with a publisher, every hand bundle is uploaded immediately before `settle()`,
        # never at hand end — a bundle carries the seats' prompts, which stay private while the
        # table is live (decision 2026-12-12). Without one (local/anvil runs) `_anchor` says the
        # bundle is local-only.
        self.publisher = publisher
        self.publish_meta = dict(publish_meta or {})
        self._said_local_only = False
        self._disk_scanned = False
        # The (hand, turn, seat) the runner has given up on, and the per-turn count of `act`
        # reverts. See `_abandon_turn`.
        self._abandoned_turn: tuple[int, int, int] | None = None
        self._act_reverts: dict[tuple, int] = {}
        if self.artifacts:
            self.artifacts.mkdir(parents=True, exist_ok=True)
            self._init_bundles()

    # ---- the bundle journal
    #
    # `flush_bundle` runs when a hand ENDS, so before this journal every turn of the hand in play
    # existed only in memory: a crash at turn 200 of hand 12 lost the first 199, and `anchorHand`
    # is once-per-hand, so the hole could never be closed and the hand could never be proven. Each
    # recorded turn is now appended here as it lands, one file per hand, one JSON object per line.
    # The directory names the table it belongs to, so two records can never merge.
    JOURNAL = ".journal"

    def _init_bundles(self) -> None:
        """Claim the journal directory for this table, then seed the bundles from it."""
        self.bundles = {}
        self._claim_journal()
        self._load_journals()

    def _journal_dir(self, create: bool = False) -> Path | None:
        if self.artifacts is None:
            return None
        path = self.artifacts / self.JOURNAL
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def _claim_journal(self) -> None:
        jd = self._journal_dir(create=True)
        if jd is None:
            return
        owner = jd / "table"
        want = self.table_address.lower()
        if owner.exists():
            have = owner.read_text().strip().lower()
            if want and have and have != want:
                raise RuntimeError(
                    f"{jd} holds hand journals for table {have}, this run is {want}: point "
                    f"artifacts_dir at a new directory rather than merging two records"
                )
        elif want:
            owner.write_text(want + "\n")

    def _load_journals(self) -> None:
        jd = self._journal_dir()
        if jd is None or not jd.is_dir():
            return
        for path in sorted(jd.glob("hand-*.jsonl")):
            m = re.fullmatch(r"hand-(\d+)\.jsonl", path.name)
            if not m:
                continue
            hand = int(m.group(1))
            for line in path.read_text().splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # a torn last line from a hard kill
                if isinstance(entry, dict) and "turn" in entry:
                    self.bundles.setdefault(hand, []).append(entry)


    # ---- views

    def _read_many(self, fns):
        """One HTTP round-trip for many reads.

        A public RPC costs ~0.5-1s per eth_call and a turn needs ~26 of them, which is where the
        wall time actually goes on a real chain (the transactions are one round-trip since the
        pipeline change). JSON-RPC batching collapses those into one request."""
        def run_batch():
            with self.chain.w3.batch_requests() as batch:
                for fn in fns:
                    batch.add(fn)
                return batch.execute()

        out = self.chain._retry(run_batch, "batched read")
        for r in out:
            if isinstance(r, Exception):
                raise RuntimeError(f"batched read failed: {r}")
        return out

    def _chips(self) -> list[int]:
        return list(self.table.functions.chips().call())

    def _alive(self) -> int:
        return sum(1 for c in self._chips() if c > 0)

    def _turn_context(self, hand: int, seat: int) -> tuple[int, tuple, dict, dict]:
        """turn index, hole cards, the public state and the chain facts the menu needs.

        One batched round-trip. `chain` carries `ActionState`'s currentBet / lastRaise /
        lastAggressor: `public_state` (BUILD-SPEC 4.1) does not, and the raise-menu minimum
        cannot be computed without `lastRaise` (envelope/3, D2).
        """
        calls = [
            self.table.functions.turnIndex(),
            self.table.functions.holeCards(hand, seat),
            self.table.functions.liveStreet(),
            self.table.functions.levelOf(hand),
            self.table.functions.boardOf(hand),
            self.table.functions.chips(),
            self.table.functions.currentBet(),
            self.table.functions.buttonNow(),
            self.table.functions.actionState(),
        ]
        calls += [self.table.functions.contribOf(s) for s in range(6)]
        calls += [self.table.functions.streetContribOf(s) for s in range(6)]
        calls += [self.table.functions.foldedOf(s) for s in range(6)]
        r = self._read_many(calls)
        turn_now, hole, street, level_t, board_all, chips, current_bet, button, action = r[0:9]
        # `levelOf` returns (sb, bb, ante). `public_state.level` is the LEVEL INDEX (0..2), not the
        # small blind: BUILD-SPEC 4.1's example shows {"level":0,"bb":20}. Sending the sb made the
        # view say "level 10" to the model and made every view fail STATE (found 2026-12-13).
        sb, bb, ante = level_t
        level = 0 if int(hand) <= 15 else (1 if int(hand) <= 30 else 2)
        contribs, street_contribs, foldeds = r[9:15], r[15:21], r[21:27]
        board_cards = board_all[: [0, 3, 4, 5][int(street)]]
        seats = []
        pot = 0
        for s in range(6):
            contrib = int(contribs[s])
            pot += contrib
            folded = bool(foldeds[s])
            # `all_in` must fire whenever the seat has no chips left and is still in the hand.
            # The old condition also required contrib == 0, which an all-in player can never
            # satisfy — they just put their whole stack in — so the label never appeared and a
            # prompt could not distinguish a live stack from a committed one. Measured on 25
            # hands: 1,218 seat rows, only 'active' and 'folded' ever occurred.
            if chips[s] == 0:
                state = "out" if folded else "all_in"
            elif folded:
                state = "folded"
            else:
                state = "active"
            # v2: what a real player sees, straight from the chain (CONTRACT-V2-SPEC F.23).
            seats.append({"can_raise": bool(action[11][s]), "chips": int(chips[s]),
                          "contrib": contrib, "folded": folded, "seat": s, "state": state,
                          "street_contrib": int(street_contribs[s])})
        ps = {
            "ante": int(ante),
            "bb": int(bb),
            "board": [canon.card_to_str(c) for c in board_cards],
            "button": int(button),
            "hand": int(hand),
            "level": int(level),
            "seats": seats,
            "street": ["preflop", "flop", "turn", "river"][int(street)],
            "to_call": int(current_bet) - int(street_contribs[seat]),
            "pot": int(pot),
            # `raiseCount` is field 4 of ActionState; `lastAggressor` (3) and the per-street
            # contributions are already in the seat objects.
            "raise_count": int(action[4]),
            "street_contrib": [int(x) for x in action[7]],
        }
        return int(turn_now), hole, ps, {
            # ActionState: 3 lastAggressor, 5 currentBet, 6 lastRaise. NO_ACTOR (255) means
            # nobody has bet this street; it is passed as None so the envelope says so.
            "last_aggressor": (None if int(action[3]) == 255 else int(action[3])),
            "current_bet": int(action[5]),
            "last_raise": int(action[6]),
        }

    # ---- one turn

    def _leaf(self, req_hash: bytes, resp_hash: bytes, turn: int, seat: int, kind: int, size: int,
              sig_hash: bytes) -> bytes:
        # Nine words, `sigHash` last — byte-identical to `PromptTable._apply` and
        # `ReceiptVerifier._leafHash` (CONTRACT-V2-SPEC A.2).
        return Web3.keccak(abi_encode(
            ["bytes32", "bytes32", "bytes32", "bytes32", "uint16", "uint8", "uint8", "uint8", "bytes32"],
            [req_hash, resp_hash, self.model_id, self.params_hash, turn, seat, kind, size, sig_hash]))

    def _record(self, hand: int, entry: dict) -> None:
        hand = int(hand)
        self.bundles.setdefault(hand, []).append(entry)
        self._journal_append(hand, entry)

    def _journal_append(self, hand: int, entry: dict) -> None:
        """Append one turn to the hand's journal, fsynced, before anything else can fail.

        A journal write that fails is logged and the turn still plays: a diagnostic must never end
        a paid table. What it must never do either is fail silently, because that is exactly the
        state the journal exists to make impossible.
        """
        jd = self._journal_dir(create=True)
        if jd is None:
            return
        try:
            with (jd / f"hand-{int(hand):02d}.jsonl").open("a") as fh:
                fh.write(json.dumps(entry) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:  # noqa: BLE001 - the turn is already anchored; say so loudly
            print(f"    ! could not journal hand {hand} turn {entry.get('turn')}: {exc}")

    def _merged_entries(self, hand: int) -> list[dict]:
        """Journal and memory merged by turn index, the later entry winning."""
        by_turn: dict[int, dict] = {}
        for entry in self.bundles.get(int(hand), []):
            by_turn[int(entry["turn"])] = entry
        return [by_turn[turn] for turn in sorted(by_turn)]

    def flush_bundle(self) -> None:
        """Write one file per hand: what a third party needs to rebuild its chain.

        Returns the set of hands whose bundle was written in this call, so the caller can anchor
        them on chain. A hand is only anchorable once its bundle exists (CONTRACT-V2-SPEC B.9).
        The file is replaced atomically and the hand's journal is removed only after it lands, so a
        crash during the write leaves the journal intact and the hand still resumable.
        """
        if self.artifacts is None:
            return set()
        written = set()
        jd = self._journal_dir()
        for hand in sorted(self.bundles):
            hand = int(hand)
            entries = self._merged_entries(hand)
            path = self.artifacts / f"hand-{hand:02d}.bundle.json"
            tmp = self.artifacts / f".hand-{hand:02d}.bundle.json.tmp"
            tmp.write_text(json.dumps({"hand": hand, "entries": entries}, indent=1))
            os.replace(tmp, path)
            written.add(hand)
            journal = (jd / f"hand-{hand:02d}.jsonl") if jd else None
            if journal is not None and journal.exists():
                journal.unlink()
        self.bundles.clear()
        return written

    def _manifest_path(self) -> Path:
        return self.artifacts / "published.json"

    def _note_local_only(self) -> None:
        """Say once, plainly, that the anchor names a file only this machine has."""
        if self._said_local_only:
            return
        self._said_local_only = True
        print("    ! no publisher configured: hand bundles stay local-only — the anchored refs name "
              "files nobody else can fetch (publish.py publish closes this after the table settles)")

    def _publish(self, hand: int, path: Path, ref: bytes) -> str:
        """Upload one hand bundle and record its root in `published.json`. Returns the root.

        Raises `PublicationFailed` after `PUBLISH_TRIES` failed uploads. The caller is the
        pre-settlement step, so a failure withholds `settle()` — that is the whole point of P-23.

        A hand already recorded with a matching ref and a root is not uploaded again: the manifest
        is the resume state, exactly as in `publish.py publish`, and a re-run must not pay twice.
        """
        prior = (publish.read_manifest(self._manifest_path()).get("hands") or {}).get(str(int(hand)))
        if prior and prior.get("root") and prior.get("ref") == ref.hex():
            print(f"    · hand {hand}: already published ({prior['root']}), not uploading again")
            return prior["root"]
        last: Exception | None = None
        for attempt in range(1, self.PUBLISH_TRIES + 1):
            try:
                root = self.publisher(path)
                break
            except Exception as exc:  # noqa: BLE001 - any upload failure withholds settle()
                last = exc
                print(f"    ! hand {hand}: bundle upload failed (try {attempt}/{self.PUBLISH_TRIES}): "
                      f"{exc}")
                if attempt < self.PUBLISH_TRIES:
                    time.sleep(self.PUBLISH_BACKOFF_SECONDS[attempt - 1])
        else:
            publish.record_published(
                self._manifest_path(), hand,
                {"ref": ref.hex(), "error": str(last), "file": path.name,
                 "size": path.stat().st_size},
                **self.publish_meta)
            raise PublicationFailed(
                f"hand {hand}: the bundle could not be published after {self.PUBLISH_TRIES} tries "
                f"({last}); refusing to send settle() on a record nobody can fetch — the table "
                f"stops here, and the vault's escape/settleAbandoned path still refunds the payers")
        publish.record_published(self._manifest_path(), hand,
                                 publish.published_entry(path, root), **self.publish_meta)
        print(f"    · hand {hand}: {path.stat().st_size} B -> {root}")
        return root

    def _adopt_unpublished(self, hands: set[int]) -> set[int]:
        """Add on-disk bundles the chain has no ref for — once per process.

        A crash between `flush_bundle` and `anchorHand` leaves `hand-NN.bundle.json` on disk with
        no anchor and no journal. Without this, a restarted runner would start the next hand, play
        on, and only find the gap when `settle()` reverts. The chain is the authority — a hand
        whose `bundleRef` is non-zero is already anchored, so it is never sent twice (a second
        `anchorHand` would revert with `ErrBadBundleRef`). Adoption posts the HASH only; the
        upload still happens in `_publish_before_settle`, so a restart cannot publish prompts.
        """
        if self.artifacts is None or self._disk_scanned:
            return hands
        self._disk_scanned = True
        for hand in sorted(publish.hand_bundles(self.artifacts)):
            if hand < 1 or hand in self._anchored or hand in hands:
                continue
            if self.table.functions.bundleRef(int(hand)).call() == b"\x00" * 32:
                hands.add(int(hand))
        return hands

    def _anchor(self, hands) -> None:
        """Name each finished hand's bundle on chain — the hash only, at hand end.

        `anchorHand` stores `keccak256(hand-NN.bundle.json)`. That is a commitment, not a
        disclosure: it binds the bytes early, so a crash cannot leave an unanchorable hand behind,
        while revealing nothing about the file. The bytes themselves are NOT uploaded here — a
        bundle contains every seat's prompt, and prompts stay private while a table is live
        (decision 2026-12-12, docs/PRODUCTION-PLAN.md). `_publish_before_settle` uploads them.
        """
        if self.artifacts is None:
            return
        hands = self._adopt_unpublished({int(h) for h in hands})
        for hand in sorted(hands):
            if hand in self._anchored:
                continue
            path = self.artifacts / f"hand-{hand:02d}.bundle.json"
            if not path.exists():
                continue
            ref = Web3.keccak(path.read_bytes())
            if self.publisher is None:
                self._note_local_only()
            self.chain.send(self.table.functions.anchorHand(int(hand), ref))
            self._anchored.add(hand)

    def _publish_before_settle(self) -> None:
        """Upload every bundle on disk that has no root yet, immediately before `settle()`.

        This is the runner's ONLY upload point, and it is called at the settlement condition, not
        at hand end: the bundle carries each seat's prompt, and "bodies publish at settlement;
        prompts are not public while a table is live" (decision 2026-12-12). `_anchor` has already
        posted each hand's hash, so this upload reveals nothing the chain did not bind — it only
        makes the bound bytes fetchable.

        `_publish` owns the resume state and the 3-try backoff: a hand whose manifest entry holds
        this file's ref and a root is skipped, so a restart after a failure pays for nothing
        twice. If any upload still fails, `PublicationFailed` propagates BEFORE `settle()` is
        sent — fail closed; the vault's `escape`/`settleAbandoned` path still refunds.
        """
        if self.publisher is None or self.artifacts is None:
            return
        bundles = publish.hand_bundles(self.artifacts)
        if bundles:
            print(f"    · settlement: publishing {len(bundles)} hand bundle(s) before settle()")
        for hand, path in sorted(bundles.items()):
            self._publish(int(hand), path, Web3.keccak(path.read_bytes()))

    def _log_latency(self, hand: int, turn: int, seat: int, secs: float, resp: bytes) -> None:
        """One line per model call: wall seconds, completion tokens, finish reason.

        The 90s clock and max_tokens are coupled through the model's token rate, so the run
        has to show how close each call came to the clock. Diagnostics never break a turn.
        """
        try:
            doc = json.loads(resp.decode("utf-8"))
            usage = doc.get("usage") or {}
            finish = doc["choices"][0].get("finish_reason")
            toks = usage.get("completion_tokens")
        except Exception:  # noqa: BLE001
            toks, finish = None, "n/a"
        rate = f"{toks / secs:.1f} tok/s" if toks and secs > 0 else "-"
        print(f"    · model h{hand} t{turn} seat{seat}: {secs:.1f}s, {toks} tokens ({rate}), "
              f"finish={finish}")

    def _dump_bad_response(self, hand: int, turn: int, resp: bytes) -> None:
        """Persist a response the parser rejected, so the failure can be diagnosed from bytes."""
        if self.artifacts is None:
            return
        try:
            path = self.artifacts / "bad-responses.jsonl"
            with path.open("a") as fh:
                fh.write(json.dumps({
                    "hand": hand, "turn": turn,
                    "bytes": len(resp),
                    "repr": repr(resp[:400]),
                }) + "\n")
        except Exception:  # noqa: BLE001 — diagnostics must never break a turn
            pass

    def _turn_seconds(self) -> int:
        """The contract's own turn clock, so the prompt quotes the real deadline."""
        try:
            return int(self.table.functions.TURN_SECONDS().call())
        except Exception:  # noqa: BLE001 — a mock table may not expose it
            return 90

    def _reask_has_time(self, hand, turn, seat) -> bool:
        """True if a re-ask may be sent; otherwise log why, abandon the turn and return False.

        Reads the clock exactly as `step` does — `liveDeadline()` and the latest block's
        timestamp, the same two reads, once per turn. A fake or mock table without the deadline
        (or a chain without a block time) cannot say the clock is short, so it keeps today's
        behaviour and re-asks.
        """
        try:
            deadline = int(self.table.functions.liveDeadline().call())
            now = int(self.chain.w3.eth.get_block("latest")["timestamp"])
        except Exception:  # noqa: BLE001 — a mock table may not expose the clock
            return True
        room = deadline - now
        if room >= self.REASK_MIN_SECONDS:
            return True
        print(f"    ! only {room}s left on the turn clock, below the {self.REASK_MIN_SECONDS}s "
              f"a re-ask needs; not re-asking")
        self._abandon_turn(hand, turn, seat,
                           f"{room}s left, re-ask needs {self.REASK_MIN_SECONDS}s")
        return False

    def _ask(self, fields: dict, hand, turn, seat):
        """One model call. A provider that stays unavailable through the adapter's retries costs
        this TURN, not the table: the 45-hand live run at 789bdd2 died at hand 38 on one 429
        `model_overloaded` after 8 attempts. Returns None in that case; the caller abandons the
        turn and actTimeout checks or folds. Never invents a move."""
        try:
            return self.model.respond({**fields, "turn_seconds": self._turn_seconds()})
        except ProviderUnavailable as exc:
            print(f"    ! PROVIDER UNAVAILABLE, turn left to the clock: {exc}")
            return None

    def _abandon_turn(self, hand, turn, seat, why: str) -> bool:
        """Remember a turn the runner has given up on, so `step` cannot re-ask the model for it.

        `run` calls `step` every 50 ms until the contract's clock expires. Without this memory,
        each pass re-entered `play_turn` for the SAME (hand, turn, seat) and bought a fresh
        completion: hand 1 turn 15 seat 0 of the 758a754 live game made four calls, all
        `finish=length`, for one answer the runner had already rejected twice.

        Nothing is sent or recorded here; the permissionless `actTimeout` check/fold settles the
        turn once the clock passes. The key cannot recur later in the same game — turnIndex is
        monotonic inside a hand and the hand number only grows — and it is released implicitly:
        when actTimeout (or any other writer) lands, turnIndex and the actor change, so the next
        `play_turn` no longer matches. Returns False, which is what `play_turn` must report.
        """
        self._abandoned_turn = (int(hand), int(turn), int(seat))
        print(f"    · turn h{hand} t{turn} seat{seat} abandoned ({why}); "
              f"no further model calls until the contract moves on")
        return False

    def play_turn(self) -> bool:
        hand, seat = self._read_many([
            self.table.functions.handNow(),
            self.table.functions.liveActor(),
        ])
        # `act` increments the contract's turn counter and records that value: the request's rnd
        # and the leaf use the turn this move will be. Nothing else moves the counter.
        turn_now, (c0, c1), ps, chain = self._turn_context(hand, seat)
        turn = int(turn_now) + 1

        # A turn already abandoned must not cost another model call per loop iteration. This is
        # the whole of the 758a754 budget fix: check the remembered key before doing any work
        # (the reads above are the same state `step` already needs, so no extra RPC pressure).
        key = (hand, int(turn), seat)
        if getattr(self, "_abandoned_turn", None) == key:
            return False

        # F2 planting: the model is shown the NEXT seat's hole cards instead of its own. The lie
        # is in the body the enclave hashes, which is the whole point — F2 is the class that
        # catches a view the chain did not deal. It must happen BEFORE the render, because the
        # renderer is what writes both the prose and the cards line.
        planted_view = (
            self.fraud_class == "view"
            and self.fraud_hand
            and int(hand) == self.fraud_hand
            and not self.fraud_done
        )
        shown = (c0, c1)
        if planted_view:
            other = (int(seat) + 1) % 6
            o0, o1 = self.table.functions.holeCards(int(hand), other).call()
            shown = (int(o0), int(o1))
            self.fraud_done = True
            self.fraud_turn = (int(hand), int(turn))
            print(f"    ! planting an F2 view fraud on hand {hand} turn {turn}: "
                  f"seat {seat} is shown seat {other}'s cards")

        # Render BEFORE building, not after. The rendered envelope goes INTO the anchored body,
        # so what reqHash covers is exactly what the provider receives. Rendering afterwards and
        # POSTing a separate envelope is the bug that let the committed strategy go unread while
        # every hash check passed.
        import prompt_template as _pt
        rendered = _pt.build(
            prompt=self.prompts[seat],
            public_state=ps,
            seat=seat,
            hole=shown,
            turn_seconds=self._turn_seconds(),
            chain=chain,
        )
        problems = _pt.check(rendered)
        if problems:
            # A committed strategy can pass registration and still be refused here (a duplicate
            # fence marker, or a byte a later renderer rule bans). This must NEVER end the run:
            # one bad seat would otherwise kill the operator's whole table mid-hand, with the
            # remaining seats' money locked. Treat it exactly like an unparseable reply — send
            # nothing, record nothing, invent nothing, and let the deterministic actTimeout
            # check/fold this turn. Loud, because an operator seeing this should fix the prompt
            # before the next table, not mid-hand.
            print("    ! PROMPT REFUSED by the renderer — no request sent, no move invented:")
            for problem in problems:
                print(f"    !   {problem}")
            print("    ! letting the turn clock expire so the contract's actTimeout decides")
            return self._abandon_turn(hand, turn, seat, "renderer refused the prompt")

        req_bytes, fields = canon.build_request(
            prompt=self.prompts[seat],
            public_state=ps,
            seat=seat,
            # The attested body carries what the MODEL was shown, which under an F2 plant is the
            # other seat's cards. The bundle records the honest cards, so the disagreement between
            # the two is precisely the fraud.
            hole=(int(shown[0]), int(shown[1])),
            model=self.model_params.name,
            params=self.model_params.as_dict(),
            seed=self.seed,
            hand=int(hand),
            turn=int(turn),
            table=self.cfg["table"].lower(),
            messages=rendered["messages"],
            reasoning_effort=self.model.reasoning_effort,
            envelope_version=_pt.ENVELOPE_VERSION,
        )
        # The bytes the provider is handed are `req_bytes` itself, verbatim — see ZeroGModel.
        _t0 = time.perf_counter()
        resp = self._ask(fields, hand, turn, seat)
        if resp is None:
            return self._abandon_turn(hand, turn, seat, "provider unavailable")
        self._log_latency(int(hand), int(turn), int(seat), time.perf_counter() - _t0, resp)

        # A response that does not start with a legal MOVE line is not an action. The documented
        # behaviour (BUILD-SPEC G-9) is one re-ask with the SAME request bytes — the request is what
        # the enclave hashed, so it must not change — and then the deterministic timeout. Never
        # invent a move, and never rewrite the response: respHash covers what the TEE signed.
        kind_size = None
        reasked = False
        for attempt in range(2):
            try:
                kind_size = canon.parse_response(resp)
                break
            except ValueError:
                # Capture the actual bytes. A parse failure that is only counted cannot be fixed:
                # the first live game lost 6 of 8 turns to this, and every probe outside the game
                # returned a clean MOVE, so the failure lives in the game's state or its prompt.
                self._dump_bad_response(int(hand), int(turn), resp)
                if attempt == 0:
                    if not self._reask_has_time(hand, turn, seat):
                        return False
                    print(f"    ! response did not start with a legal MOVE line; re-asking once "
                          f"({len(resp)} bytes, starts {resp[:24]!r})")
                    resp = self._ask(fields, hand, turn, seat)
                    if resp is None:
                        return self._abandon_turn(hand, turn, seat, "provider unavailable on re-ask")
                    reasked = True
        if kind_size is None:
            print("    ! response still unparseable after a re-ask; letting the turn time out")
            return self._abandon_turn(hand, turn, seat, "unparseable twice")
        kind, size = kind_size

        # A parseable response can still name an ILLEGAL move — a live model answered
        # `MOVE|3|2` (bet two thirds) while facing a bet, where only call or raise is legal. The
        # contract reverts ErrIllegalAction for it, so the move cannot be submitted.
        #
        # The runner must NOT repair it. A rewritten move is a fabrication: respHash covers the
        # model's own words, an F4 check compares the recorded kind against them, and the bond
        # would answer for a move no model ever chose. The spec's G-9 shape applies unchanged —
        # one re-ask with the SAME request bytes (the enclave hashed them, so they must not
        # change), then walk away and let the permissionless actTimeout check/fold.
        to_call = int(ps.get("to_call", 0))
        me = next((s for s in ps.get("seats", []) if int(s.get("seat", -1)) == int(seat)), None)
        # If the seat is missing we cannot know the no-reopen rule, so we assume raising is open
        # and let the contract be the judge. Guessing "closed" would turn a legal raise into a
        # needless timeout. The size is never examined: the contract clamps a menu size itself
        # (BUILD-SPEC G-5), so only the kind can be illegal for a well-formed move.
        can_raise = True if me is None else bool(me.get("can_raise", True))
        # The contract decides BET and RAISE on `currentBet`, not on `to_call` (PromptTable
        # `_apply`: BET reverts when currentBet != 0; RAISE reverts when currentBet == 0 or the
        # seat cannot raise). They differ on the big blind's option preflop: to_call is 0 but
        # currentBet is the blind itself, so a bet reverts and a raise is legal. Judging both on
        # to_call submitted bets the chain refused (6 of 61 live answers, envelope/2 A/B
        # 2026-12-14) and timed out legal option raises. currentBet = to_call + my street
        # contribution, both already in public_state.
        my_street = 0 if me is None else int(me.get("street_contrib", 0))
        current_bet = to_call + my_street

        def _illegal(kind_: int) -> bool:
            """The three reverts the contract can produce for a well-formed move."""
            return (
                (kind_ == KIND_CHECK and to_call != 0)                             # check facing a bet
                or (kind_ == KIND_BET and current_bet != 0)                        # a bet is live
                or (kind_ == KIND_RAISE and (not can_raise or current_bet == 0))   # nothing to raise
            )

        if _illegal(kind):
            if reasked:
                # One re-ask is the whole budget, shared with the unparseable case: the model has
                # already had its second chance and the clock is the only thing left to act.
                print("    ! move still illegal after a re-ask; letting the turn time out")
                return self._abandon_turn(hand, turn, seat, "illegal twice")
            if not self._reask_has_time(hand, turn, seat):
                return False
            print(f"    ! model chose kind={kind} size={size}, illegal here; re-asking once")
            _t1 = time.perf_counter()
            resp = self._ask(fields, hand, turn, seat)
            if resp is None:
                return self._abandon_turn(hand, turn, seat, "provider unavailable on re-ask")
            self._log_latency(int(hand), int(turn), int(seat), time.perf_counter() - _t1, resp)
            try:
                kind, size = canon.parse_response(resp)
            except ValueError:
                self._dump_bad_response(int(hand), int(turn), resp)
                print("    ! re-ask did not parse either; letting the turn time out")
                return self._abandon_turn(hand, turn, seat, "re-ask unparseable")
            if _illegal(kind):
                print("    ! move still illegal after a re-ask; letting the turn time out")
                return self._abandon_turn(hand, turn, seat, "re-ask still illegal")
            print("    · re-ask produced a legal move; submitting the model's own choice")

        req_hash = canon.sha256(req_bytes)
        resp_hash = canon.sha256(resp)

        # A planted fraud: the recorded move disagrees with the signed response (F4). The leaf
        # carries the recorded kind, so the bundle's body disagrees with the anchored root.
        recorded_kind, recorded_size = kind, size
        if self.fraud_hand and int(hand) == self.fraud_hand and not self.fraud_done:
            # The planted move must be legal (the chain validates it) and different from the
            # signed response: fold is always legal, call is always legal, so swap between them.
            recorded_kind = KIND_CALL if kind == KIND_FOLD else KIND_FOLD
            recorded_size = SIZE_NONE
            self.fraud_done = True
            print(f"    ! planting an F4 mismatch on hand {hand} turn {turn}")

        # The model call took seconds; if the clock expired or another writer acted, this move is
        # stale. Re-read the actor and defer rather than anchoring a move for the wrong seat.
        if int(self.table.functions.liveActor().call()) != int(seat):
            print("    ! actor advanced while the model was thinking; discarding this move")
            return False

        # A turn the operator cannot prove is a LOST TURN, never a lost game: anchoring it would
        # put the bond behind a receipt the court refuses (AUD3-F1), and raising here used to end
        # a live 45-hand table on one failed signature fetch (12-14). Nothing is sent or
        # recorded; the permissionless actTimeout checks or folds, exactly as for an
        # unparseable reply. The model's move is not rewritten and not submitted.
        try:
            sig = self.tee.sign_receipt(req_hash, resp_hash)
        except NoReceipt as exc:
            print(f"    ! NO PROVABLE RECEIPT, turn left to the clock: {exc}")
            return self._abandon_turn(hand, turn, seat, "no TeeML receipt")
        sig_hash = Web3.keccak(sig)

        # ONE transaction per turn: `act` anchors the pair and the signature hash, advances the
        # clock and appends the leaf.
        #
        # `act` can still revert for a reason the model cannot control and the runner cannot fully
        # predict: the turn clock expired while the provider was thinking (`ErrTurnExpired`), the
        # round ended (`ErrRoundOver`), or the contract's own legality differs from ours. Any of
        # those used to propagate and destroy the whole game mid-hand, leaving the operator with a
        # half-played hand and a bond at risk. A reverting transaction costs nothing, so the
        # correct behaviour is to report it and let the caller re-read the state and retry — the
        # next `play_turn` sees the real actor, the real clock and, if the clock has expired, the
        # permissionless `actTimeout` takes over.
        try:
            self.chain.send(self.table.functions.act(recorded_kind, recorded_size,
                                                     req_hash, resp_hash, sig_hash))
        except Exception as exc:  # noqa: BLE001
            reverts = getattr(self, "_act_reverts", None)
            if reverts is None:
                reverts = self._act_reverts = {}
            reverts[key] = reverts.get(key, 0) + 1
            print(f"    ! act({recorded_kind},{recorded_size}) rejected by the table: {exc}")
            if reverts[key] >= self.ACT_REVERT_LIMIT:
                print("    ! the state did not change between attempts; the turn is lost")
                return self._abandon_turn(hand, turn, seat,
                                          f"act reverted {reverts[key]} times: {exc}")
            print("    ! the turn is not lost: re-reading state and letting the clock decide")
            return False

        self._record(int(hand), {
            "turn": int(turn),
            "seat": int(seat),
            "kind": recorded_kind,
            "size": recorded_size,
            "req_hash": "0x" + req_hash.hex(),
            "resp_hash": "0x" + resp_hash.hex(),
            "leaf": "0x" + self._leaf(req_hash, resp_hash, int(turn), int(seat),
                                      recorded_kind, recorded_size, sig_hash).hex(),
            "body": "0x" + req_bytes.hex(),
            "response": "0x" + resp.hex(),
            "sig": "0x" + bytes(sig).hex(),
            # canon-v4: the game facts are no longer in the request body (the broker drops them),
            # so the bundle carries them and pp-verify re-renders the messages from these.
            "public_state": ps,
            "prompt": self.prompts[seat],
        })
        if self.fraud_hand and int(hand) == self.fraud_hand and self.fraud_turn is None:
            self.fraud_turn = (int(hand), int(turn))
        self.turns += 1
        return True

    def _turn_index(self, hand: int) -> int:
        return int(self.table.functions.turnIndex().call())

    # ---- the loop

    def step(self) -> str:
        st = self.table.functions.state().call()
        if st in (3, 4):  # Finished, Cancelled
            self._anchor(self.flush_bundle())
            return "done"
        if st == 0:  # Open
            return "waiting for registration"

        if not self.table.functions.inProgress().call():
            # The hand that just ended is complete: write its bundle and name it on chain before
            # the next one starts, so a crash never leaves an unanchorable hand behind.
            self._anchor(self.flush_bundle())
            if self.max_hands < 45 and self.table.functions.handCount().call() >= self.max_hands:
                return "done"  # debug short run: stop before settlement
            if self.table.functions.handCount().call() >= 45 or self._alive() <= 1:
                # Every bundle must be fetchable before the table settles: the upload happens
                # HERE, not at hand end, so the seats' prompts were never public while live.
                # A failure raises PublicationFailed and `settle()` is not sent (fail closed).
                self._publish_before_settle()
                self.chain.send(self.table.functions.settle())
                return "done"
            self.chain.send(self.table.functions.startHand())
            return "started hand"

        actor = self.table.functions.liveActor().call()
        if actor == 255:
            if self.table.functions.liveStreet().call() < 3:
                self.chain.send(self.table.functions.advanceStreet())
                return "advanced"
            self.chain.send(self.table.functions.showdown())
            return "showdown"

        deadline = self.table.functions.liveDeadline().call()
        if self.chain.w3.eth.get_block("latest")["timestamp"] > deadline:
            hand = self.table.functions.handNow().call()
            _now = self.chain.w3.eth.get_block("latest")["timestamp"]
            print(f"    ! turn clock expired on seat {int(actor)}: chain time {_now} is "
                  f"{_now - deadline}s past the deadline; calling actTimeout")
            self.chain.send(self.table.functions.actTimeout())
            turn = self.table.functions.turnIndex().call()
            self._record(hand, {
                "turn": int(turn),
                "seat": int(actor),
                "kind": 5,
                "size": SIZE_NONE,
                "req_hash": "0x" + "00" * 32,
                "resp_hash": "0x" + "00" * 32,
                "leaf": "0x" + self._leaf(b"\x00" * 32, b"\x00" * 32, int(turn), int(actor),
                                          5, SIZE_NONE, b"\x00" * 32).hex(),
                "body": "0x",
                "response": "0x",
                "sig": "0x",
            })
            return "timed out"

        if not self.play_turn():
            return "no move recorded; waiting for the timeout"
        return "acted"

    # Poll quickly while the table is moving, slowly while only a turn clock can move it: a 90 s
    # clock polled at 50 ms is ~1,800 steps of 5 RPC reads each for one abandoned turn.
    POLL_ACTIVE = 0.05
    POLL_WAITING = 1.0

    def run(self, until_settled: bool = True, max_steps: int | None = None) -> None:
        """Drive the table. With until_settled and no step budget, run until it is done.

        The old fixed 2,000-step loop returned mid-hand on a live 45-hand table (12-14, e9c5923)
        after one abandoned turn spent its 90 s clock polling, leaving the table in progress.
        """
        if max_steps is None and not until_settled:
            max_steps = 2000
        steps = 0
        while max_steps is None or steps < max_steps:
            what = self.step()
            steps += 1
            if what in ("done", "waiting for registration"):
                print(f"runner: {what}")
                return
            time.sleep(self.POLL_WAITING if what.startswith("no move recorded") else self.POLL_ACTIVE)
        print("runner: step limit reached")


# --------------------------------------------------------------------------- config

SEATS = 6           # PromptTable seats, fixed at deploy
MAX_HANDS = 45      # a season table is 45 hands; a longer cap would never be reached

_REQUIRED_PARAMS = {"max_tokens", "seed_policy", "temperature", "top_p"}

_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")


class OperatorRefusal(SystemExit):
    """A config or table fault that stops the run before it can anchor anything.

    Raised as SystemExit with the message as `code`: the CLI prints it and exits 1. Every
    message names the file and key (or the table address), so an operator can fix it without
    reading this source.
    """

    def __init__(self, message: str):
        super().__init__(message)


def _zero_g_key_present() -> bool:
    """The key ZeroGModel will send. Checked here, before the run, so a missing key is a refusal
    at start rather than a lost first turn (the adapter would otherwise call with `Bearer `)."""
    import os
    return bool(os.environ.get("ZERO_G_API_KEY", "") or os.environ.get("0G_API_KEY", ""))


def load_config(path: str) -> dict:
    """Read and validate the operator config. Every error names the file and the key.

    Private keys are read from the environment variables the config NAMES; their values are
    validated and stored under `_operator_key`/`_tee_key` but never printed or echoed in an
    error (a bad key is reported by its env var name only).
    """
    p = Path(path)
    where = str(p)
    try:
        raw = p.read_text()
    except OSError as exc:
        raise OperatorRefusal(f"{where}: cannot read config: {exc.strerror or exc}")

    def bad(key, why):
        raise OperatorRefusal(f"{where}: {key}: {why}")

    try:
        cfg = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OperatorRefusal(f"{where}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}")
    if not isinstance(cfg, dict):
        raise OperatorRefusal(f"{where}: top level must be a JSON object, not {type(cfg).__name__}")

    def string(key, *, required=True, choices=None):
        v = cfg.get(key)
        if v is None:
            if required:
                bad(key, "required")
            return None
        if not isinstance(v, str):
            bad(key, f"must be a string, got {type(v).__name__}")
        if not v.strip():
            bad(key, "must not be empty")
        if choices is not None and v not in choices:
            bad(key, f"must be one of {', '.join(sorted(choices))}; got {v!r}")
        return v

    def integer(key, low, high=None, *, required=True):
        v = cfg.get(key)
        if v is None:
            if required:
                bad(key, "required")
            return None
        if isinstance(v, bool) or not isinstance(v, int):
            bad(key, f"must be an integer, got {type(v).__name__}")
        if v < low or (high is not None and v > high):
            bad(key, f"must be between {low} and {high}; got {v}" if high is not None
                else f"must be >= {low}; got {v}")
        return v

    def address(key, *, required=True):
        v = string(key, required=required)
        if v is None:
            return None
        if not _ADDR.match(v):
            bad(key, "must be a 0x-prefixed 20-byte hex address")
        if not Web3.is_address(v):
            bad(key, "has an invalid EIP-55 checksum")
        return v

    string("rpc")
    if not cfg["rpc"].startswith(("http://", "https://")):
        bad("rpc", f"must be an http(s) URL Chain can reach; got {cfg['rpc']!r}")
    string("chain")
    integer("chain_id", 1)
    address("table")
    address("verifier")
    string("model")
    tee_mode = string("tee_mode", choices=("mock", "receipt"))
    address("provider_address", required=(tee_mode == "receipt"))
    integer("priority_fee_wei", 0, required=False)
    string("artifacts_dir")
    integer("max_hands", 1, MAX_HANDS)
    string("seed")
    if not re.fullmatch(r"0x[0-9a-fA-F]{64}", cfg["seed"]):
        bad("seed", "must be 0x followed by 64 hex characters (a bytes32 table seed)")

    prompts = cfg.get("prompts")
    if not isinstance(prompts, dict):
        bad("prompts", "required, and must be an object mapping seat number to prompt text")
    for seat in range(SEATS):
        text = prompts.get(str(seat))
        if not isinstance(text, str) or not text.strip():
            bad("prompts", f"seat {seat}: a non-empty prompt string is required")
    for key in prompts:
        if key not in {str(i) for i in range(SEATS)}:
            bad("prompts", f"unknown seat {key!r} (seats are 0-{SEATS - 1})")

    params = cfg.get("params")
    if not isinstance(params, dict):
        bad("params", "required, and must be the object the table hashed into PARAMS_HASH")
    for key in sorted(_REQUIRED_PARAMS - set(params)):
        bad("params", f"{key}: required")
    for key in sorted(set(params) - _REQUIRED_PARAMS):
        bad("params", f"{key}: unknown key (ModelParams accepts {', '.join(sorted(_REQUIRED_PARAMS))})")
    if isinstance(params["max_tokens"], bool) or not isinstance(params["max_tokens"], int) \
            or params["max_tokens"] <= 0:
        bad("params", "max_tokens: must be a positive integer")
    for key, lo, hi in (("temperature", 0.0, 2.0), ("top_p", 0.0, 1.0)):
        v = params[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            bad("params", f"{key}: must be a number between {lo} and {hi}")
    if not isinstance(params["seed_policy"], str) or not params["seed_policy"].strip():
        bad("params", "seed_policy: must be a non-empty string")

    def secret(env_key, required):
        name = string(env_key, required=required)
        if name is None:
            return ""
        value = os.environ.get(name, "")
        if not value:
            raise OperatorRefusal(f"{where}: {env_key}: ${name} is not set in the environment")
        try:
            Account.from_key(value)
        except Exception:  # noqa: BLE001 - any parse failure is the same operator error
            raise OperatorRefusal(
                f"{where}: {env_key}: ${name} is not a valid secp256k1 private key"
            ) from None
        return value

    cfg["_operator_key"] = secret("operator_key_env", required=True)
    cfg["_tee_key"] = secret("tee_key_env", required=(tee_mode == "mock"))
    return cfg


def committed_model_name(cfg: dict) -> str:
    """The model NAME the table committed and the runner will sign. `model: "mock"` is the
    short lane selector; the committed id is the mock policy's name (e2e deploys keccak of it)."""
    return cfg["model"] if cfg["model"] != "mock" else MOCK_MODEL_NAME


def choose_lane(cfg: dict) -> str:
    """Decide mock vs receipt from the config, refusing any pair that cannot be genuine.

    A real model id must ride the receipt lane: MockTee would anchor local signatures the
    verifier's SIGNER check rejects, which is the accident this whole entry point exists to
    prevent. Runs before any RPC so a missing key costs nothing.
    """
    real = cfg["model"] != "mock"
    mode = cfg["tee_mode"]
    if real and mode != "receipt":
        raise OperatorRefusal(
            f"model {cfg['model']!r} is a real model id but tee_mode is {mode!r}: a real table "
            "must be played on the receipt lane (tee_mode 'receipt'); refusing to anchor local "
            "mock receipts over a real model"
        )
    if not real and mode == "receipt":
        raise OperatorRefusal(
            "model is 'mock' but tee_mode is 'receipt': a mock model has no enclave receipt to "
            "anchor; set model to the real model id, or tee_mode to 'mock'"
        )
    if mode == "receipt" and not cfg.get("provider_address"):
        raise OperatorRefusal(
            "tee_mode is 'receipt' but provider_address is not set: the 0G call must be pinned "
            "to the provider whose TEE signer the table sealed"
        )
    if real and not _zero_g_key_present():
        raise OperatorRefusal(
            f"model {cfg['model']!r} is a real model but no 0G API key is in the environment "
            "(set ZERO_G_API_KEY or 0G_API_KEY; see docs/OPERATOR.md)"
        )
    return mode


def preflight_table(chain, cfg: dict) -> dict:
    """Prove the config points at a sealed table that committed this exact run.

    Everything the runner is about to sign is already on-chain (model, params, seed, prompts,
    TEE signer). Comparing them here turns "the verifier rejects the first turn" into a refusal
    at start with the field that disagrees.
    """
    addr = Web3.to_checksum_address(cfg["table"])
    if not chain.w3.eth.get_code(addr):
        raise OperatorRefusal(
            f"{cfg['table']}: no contract at the table address on {cfg['chain']} "
            f"(chain id {cfg['chain_id']}); nothing to play"
        )
    table = chain.contract(addr, "PromptTable")
    if int(table.functions.sealedAt().call()) == 0:
        raise OperatorRefusal(
            f"table {cfg['table']} is not sealed (sealedAt=0): seats are unfilled or this is "
            "the wrong table; the play path only runs against an existing sealed table"
        )

    want = committed_model_name(cfg)
    model_id = bytes(table.functions.MODEL_ID().call())
    if model_id != Web3.keccak(text=want):
        raise OperatorRefusal(
            f"table {cfg['table']} committed MODEL_ID 0x{model_id.hex()}, not keccak({want!r}): "
            f"the config names model {cfg['model']!r} but the table sealed a different one"
        )
    params_hash = bytes(table.functions.PARAMS_HASH().call())
    if params_hash != canon.keccak256(canon.canonical_json_bytes(cfg["params"])):
        raise OperatorRefusal(
            f"table {cfg['table']} committed a different PARAMS_HASH than this config's params "
            f"({json.dumps(cfg['params'], sort_keys=True)}): the runner cannot sign those params"
        )
    seed = bytes(table.functions.seed().call())
    if int(cfg["seed"], 16) != int.from_bytes(seed, "big"):
        raise OperatorRefusal(
            f"table {cfg['table']} seed is 0x{seed.hex()}, not the config's {cfg['seed']}: "
            "the deck this run would play is not the sealed deck"
        )
    for seat in range(SEATS):
        got = bytes(table.functions.promptHashOf(seat).call())
        if got != canon.keccak256(cfg["prompts"][str(seat)].encode()):
            raise OperatorRefusal(
                f"table {cfg['table']} promptHashOf({seat}) does not match the config's prompt "
                f"for seat {seat}: the seat plays a strategy it did not register"
            )

    verifier_addr = Web3.to_checksum_address(cfg["verifier"])
    verifier = chain.contract(verifier_addr, "ReceiptVerifier")

    def addr_int(value) -> int:
        # An ABI address decodes to a checksummed string; a raw bytes20 is accepted too.
        return int.from_bytes(value, "big") if isinstance(value, (bytes, bytearray)) \
            else int(str(value), 16)

    governs = verifier.functions.TABLE().call()
    if addr_int(governs) != addr_int(addr):
        raise OperatorRefusal(
            f"verifier {cfg['verifier']} governs table {governs}, not {cfg['table']}: "
            "the receipts this run anchors would be judged by another table's court"
        )
    tee_signer = verifier.functions.TEE_SIGNER().call()
    return {"tee_signer": Web3.to_checksum_address(tee_signer), "model_id": model_id}


def build_lane(cfg: dict, tee_signer: str | None = None):
    """Construct the tee/model pair the config asked for. Refuses an impossible pair."""
    mode = choose_lane(cfg)
    if mode == "mock":
        return MockTee(cfg["_tee_key"]), MockModel()
    if not tee_signer:
        raise OperatorRefusal("tee_mode is 'receipt' but the verifier did not yield a TEE signer")
    model = ZeroGModel(model=cfg["model"], provider_address=cfg["provider_address"])
    return ReceiptTee(model, tee_signer), model


def publisher_args(argv: list[str]) -> argparse.Namespace:
    """The runner's CLI. Split from `main` so the publish wiring is testable without an RPC.

    `--publish-to-0g` makes the runner upload the table's hand bundles immediately before
    `settle()` — never at hand end, because a bundle carries the seats' prompts, which stay
    private while the table is live. The three `--zg-*` flags say where the storage chain and the
    funded wallet are. Uploads are one chain transaction per file on the STORAGE chain
    (Galileo 16602), not the game chain.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--until-settled", action="store_true")
    ap.add_argument("--plant-fraud", type=int, default=0)
    ap.add_argument("--publish-to-0g", action="store_true",
                    help="upload every hand bundle to 0G Storage at settlement, before settle() "
                         "(prompts publish at settlement, never mid-game; a failed upload stops "
                         "the table fail-closed rather than settling on a record nobody can fetch)")
    ap.add_argument("--zg-rpc", default="https://evmrpc-testnet.0g.ai",
                    help="0G STORAGE chain RPC, not the game chain")
    ap.add_argument("--zg-indexer", help="0G storage indexer URL (required with --publish-to-0g)")
    ap.add_argument("--zg-key-file",
                    help="mode-600 key file of the funded storage wallet (required with "
                         "--publish-to-0g); an inference key cannot sign an upload")
    ap.add_argument("--max-gas-price-gwei", type=float,
                    help="cap the upload gas price (Galileo quotes 20x its floor)")
    return ap.parse_args(argv)


def build_publisher(args: argparse.Namespace):
    """The uploader `--publish-to-0g` implies, or None.

    Refuses before the first RPC when the flag is given without the two things an upload cannot
    work without, so a misconfigured flag costs a message, not a table.
    """
    if not getattr(args, "publish_to_0g", False):
        return None
    missing = [flag for flag, value in (("--zg-indexer", args.zg_indexer),
                                        ("--zg-key-file", args.zg_key_file)) if not value]
    if missing:
        raise OperatorRefusal(
            f"--publish-to-0g needs {' and '.join(missing)}: a 0G Storage upload is one chain "
            f"transaction per file signed by a funded wallet, and an inference key cannot sign")
    client = publish._client_binary()
    key = publish._read_key(args.zg_key_file)
    rpc, indexer, gwei = args.zg_rpc, args.zg_indexer, args.max_gas_price_gwei
    return lambda path: publish.zerog_upload(client, path, rpc=rpc, key=key, indexer=indexer,
                                             gas_price_gwei=gwei)


def main(argv: list[str]) -> int:
    args = publisher_args(argv)
    publisher = build_publisher(args)

    cfg = load_config(args.config)
    cfg["plant_fraud_hand"] = args.plant_fraud
    mode = choose_lane(cfg)  # refusals that need no RPC: key, provider, mode agreement
    tee_name, model_name = (("MockTee", "MockModel") if mode == "mock"
                            else ("ReceiptTee", "ZeroGModel"))
    # One line, before the first RPC: the pair and the model id are what the receipts will prove,
    # so an operator cannot anchor mock receipts on a real table without seeing it first.
    print(f"runner: tee={tee_name} model={model_name} "
          f"model_id={committed_model_name(cfg)!r} table={cfg['table']} "
          f"chain={cfg['chain']} ({cfg['chain_id']})")
    if publisher is not None:
        print(f"runner: bundles -> 0G Storage at settlement, before settle() (indexer={args.zg_indexer})")
    else:
        print("runner: no publisher: hand bundles stay local-only (local/anvil runs only)")

    chain = Chain(cfg["rpc"], cfg["_operator_key"], priority_fee_wei=cfg.get("priority_fee_wei"))
    facts = preflight_table(chain, cfg)
    tee, model = build_lane(cfg, facts["tee_signer"])
    if (type(tee).__name__, type(model).__name__) != (tee_name, model_name):
        raise OperatorRefusal(
            f"lane mismatch: printed {tee_name}+{model_name}, built "
            f"{type(tee).__name__}+{type(model).__name__}"
        )

    r = Runner(cfg, chain, model, tee, publisher=publisher,
               publish_meta={"table": cfg["table"], "chain_id": cfg["chain_id"],
                             "indexer": args.zg_indexer})
    try:
        r.run(until_settled=True)
    except PublicationFailed as exc:
        # Fail closed, loudly, with the hand named. Every hand is anchored, but this one's bytes
        # are not fetchable, so `settle()` was not sent — the vault's escape/settleAbandoned path
        # still refunds the payers.
        print(f"runner: STOPPED — {exc}")
        return 2
    print(f"runner: {r.turns} model turns submitted")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
