#!/usr/bin/env python3
"""Capture ONE real 0G provider response document into tests/fixtures/.

Why this exists (AUD3-F1 residual): the court's grammar is pinned against the mock lane's
rendering of the provider shape. Nothing in the repo is a capture of real bytes, so a key-order,
escaping or wrapper difference in what 0G actually returns is invisible to the pin. One real
document closes that: the conformance test then holds both parsers to a document neither of them
wrote.

    .venv/bin/python tools/capture_0g_document.py --provider 0x2161...348c [--model glm-5.3-flash]

COST: exactly one inference call. It is the only step in this repo that spends money, which is why
it is a separate command and not part of any test.

The request is built the way a real turn builds it: prompt_template renders the envelope and
canon.build_request produces the exact wire bytes. A hand-written request would capture a document
answering a shape the game never sends, which is the gap this is meant to close.

The fixture records the signed facts, not a transcript: the canonical request body, the canonical
response body (the bytes the enclave signed), the signature and its 129-byte text, the signer, and
the raw response bytes as they arrived.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

FIXTURE = ROOT / "tests" / "fixtures" / "0g_document.json"

# A plausible mid-hand state, in the exact shape runner.py reads off the chain.
PUBLIC_STATE = {
    "ante": 0, "bb": 20, "board": ["Ah", "7d", "2c"], "button": 4, "hand": 3, "level": 0,
    "seats": [
        {"can_raise": True, "chips": 2380, "contrib": 20, "folded": True, "seat": 0,
         "state": "folded", "street_contrib": 0},
        {"can_raise": True, "chips": 2440, "contrib": 40, "folded": True, "seat": 1,
         "state": "folded", "street_contrib": 0},
        {"can_raise": True, "chips": 2260, "contrib": 60, "folded": False, "seat": 2,
         "state": "active", "street_contrib": 20},
        {"can_raise": True, "chips": 2200, "contrib": 80, "folded": False, "seat": 3,
         "state": "active", "street_contrib": 40},
        {"can_raise": True, "chips": 2480, "contrib": 20, "folded": True, "seat": 4,
         "state": "folded", "street_contrib": 0},
        {"can_raise": True, "chips": 2360, "contrib": 20, "folded": True, "seat": 5,
         "state": "folded", "street_contrib": 0},
    ],
    "street": "flop", "to_call": 20, "pot": 240, "raise_count": 1,
    "street_contrib": [0, 0, 20, 40, 0, 0],
}  # fmt: skip

STRATEGY = (
    "You are seat 3 in a six-seat no-limit hold'em freezeout. Read the pot odds before every "
    "decision: call only when your equity against a reasonable range beats the price. Build the "
    "pot in thirds with strong made hands and give up when called twice."
)

SEAT = 3
# Card ids are rank*4 + suit (2c=0 .. As=51): 48 and 50 are the aces of two different suits.
HOLE = (48, 50)


def canonical(obj) -> bytes:
    """0G canonical JSON: sorted keys, compact separators, no ASCII escaping."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", required=True, help="0G provider address (the TeeML listing)")
    ap.add_argument("--model", default="glm-5.3-flash")
    ap.add_argument("--out", default=str(FIXTURE))
    args = ap.parse_args()

    import canon
    import prompt_template
    import teeml_registry
    from runner import ZeroGModel

    rendered = prompt_template.build(
        prompt=STRATEGY, public_state=PUBLIC_STATE, seat=SEAT, hole=HOLE, turn_seconds=90,
    )
    problems = prompt_template.check(rendered)
    if problems:
        raise SystemExit("the renderer refused this turn: " + "; ".join(problems))

    params = {"max_tokens": 1500, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}
    req_bytes, fields = canon.build_request(
        prompt=STRATEGY,
        public_state=PUBLIC_STATE,
        seat=SEAT,
        hole=HOLE,
        model=args.model,
        params=params,
        seed=0x5EED5EED5EED5EED,
        hand=3,
        turn=1,
        table="0x00000000000000000000000000000000000000aa",
        messages=rendered["messages"],
    )

    model = ZeroGModel(model=args.model, provider_address=args.provider, provider_identity="0g")
    if not model._key:
        raise SystemExit("no 0G key (ZERO_G_API_KEY / 0G_API_KEY / ~/.hermes/.env)")

    t0 = time.time()
    # `request` is the exact wire body: the anchored body must be the sent body, so the model
    # adapter refuses to rebuild it (runner.py:ZeroGModel.respond).
    answer = model.respond({"request": req_bytes, **fields})
    elapsed = time.time() - t0
    receipt = model.last_receipt or {}
    sig = receipt.get("signature") or {}
    if not sig:
        raise SystemExit("the router returned no receipt: wrong provider or model?")

    resp_body = {k: v for k, v in receipt["response_body"].items() if k != "x_0g_trace"}
    canon_req = bytes(req_bytes)
    canon_resp = canonical(resp_body)
    req_hash = hashlib.sha256(canon_req).hexdigest()
    resp_hash = hashlib.sha256(canon_resp).hexdigest()

    signed_req, signed_resp = sig["text"].split(":")
    if (req_hash, resp_hash) != (signed_req, signed_resp):
        raise SystemExit(
            f"canonicalisation drift: local {req_hash[:12]}/{resp_hash[:12]} "
            f"vs signed {signed_req[:12]}/{signed_resp[:12]}")

    svc = teeml_registry.preflight(args.provider)
    signer = sig.get("signing_address", "")
    if signer and svc.get("tee_signer") and signer.lower() != svc["tee_signer"].lower():
        raise SystemExit(f"signer mismatch: receipt {signer} vs registry {svc['tee_signer']}")

    payload = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider": args.provider,
        "model": svc.get("model", args.model),
        "verifiability": svc.get("verifiability"),
        "tee_signer": svc.get("tee_signer"),
        "round_trip_seconds": round(elapsed, 2),
        "request_canonical": canon_req.decode(),
        "response_canonical": canon_resp.decode(),
        "req_hash": req_hash,
        "resp_hash": resp_hash,
        "signature": sig["signature"],
        "signed_text": sig["text"],
        "signer": signer,
        "envelope_version": fields.get("envelope_version"),
        "canon": fields.get("canon"),
        "public_state": PUBLIC_STATE,
        "strategy": STRATEGY,
        "seat": SEAT,
        "hole_cards": fields.get("hole_cards"),
        # What arrived, before any canonicalisation: the only evidence of the wire shape.
        "response_raw": answer.decode(errors="replace"),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"wrote {out}")
    print(f"  provider {args.provider}  model {payload['model']}  signer {signer}")
    print(f"  reqHash {req_hash[:16]}…  respHash {resp_hash[:16]}…  {elapsed:.1f}s")
    print(f"  response {answer[:100]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
