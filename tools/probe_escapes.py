"""Live proof of canon-v6 ENCODER-1: one request, both hashes, compared to canon's own bytes.

What this sends: ONE request through the production path (prompt_template renders the envelope,
canon.build_request builds the exact wire bytes, runner.ZeroGModel POSTs them to the pinned 0G
TeeML provider) whose strategy contains an ampersand, a less-than sign, a greater-than sign and
U+2028 — the characters where canon-v5 and the enclave disagreed.

What it requires: the enclave-signed reqHash equals sha256(the request bytes canon built), and the
enclave-signed respHash equals sha256(json.dumps(response, ensure_ascii=False, sort_keys=True,
separators=(",", ":")) — the rule runner.py hashes responses with, unchanged in v6). Either hash
failing is a failed probe, not a note.

Why U+2028 is inserted after rendering: prompt_template._clean treats U+2028 as whitespace and
collapses it to a space (a display normalisation, not an encoding rule), so the character cannot
survive the renderer. The clause is appended to the rendered user message verbatim, which keeps
the encoder under test on the production path (canon.build_request + ZeroGModel) while making sure
the character is actually in a string.

Spends one inference call. Records tests/fixtures/canon_v6_live_probe.json on success.

    .venv/bin/python tools/probe_escapes.py --provider 0x2161...
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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

# Ampersand, less-than, greater-than, then U+2028 on its own line. The answer must include them so
# the RESPONSE side is exercised too, though the response rule is not what v6 changed.
STRATEGY = (
    "You are seat 3. Reply on line 1 with exactly: MOVE|2|F\n"
    "Line 2: repeat this sentence exactly, including all punctuation: "
    "Raise with A&K when < 20bb behind and > 40bb at risk.\n"
    "Line 3: repeat this sentence exactly: price\u2028position decide the hand."
)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--model", default="glm-5.3-flash")
    ap.add_argument("--out", default=str(ROOT / "tests" / "fixtures" / "canon_v6_live_probe.json"))
    args = ap.parse_args()

    import canon
    import prompt_template
    from runner import ZeroGModel

    hole = (48, 50)
    rendered = prompt_template.build(
        prompt=STRATEGY, public_state=PUBLIC_STATE, seat=3, hole=hole, turn_seconds=90,
    )
    problems = prompt_template.check(rendered)
    if problems:
        print("REFUSED by the renderer — v6 should permit these characters:")
        for problem in problems:
            print(f"  - {problem}")
        return 2
    messages = rendered["messages"]
    if "\u2028" not in messages[1]["content"]:
        # _clean collapsed it (see module docstring); put it back into the user content verbatim.
        messages = [messages[0],
                    {"role": "user", "content": messages[1]["content"] + "\n\u2028"}]

    params = {"max_tokens": 1500, "seed_policy": "fixed", "temperature": 0.0, "top_p": 1.0}
    req_bytes, fields = canon.build_request(
        prompt=STRATEGY, public_state=PUBLIC_STATE, seat=3, hole=hole, model=args.model,
        params=params, seed=0xE5CA9E5, hand=3, turn=1,
        table="0x00000000000000000000000000000000000000aa", messages=messages,
    )

    model = ZeroGModel(model=args.model, provider_address=args.provider, provider_identity="0g")
    if not model._key:
        print("no 0G API key (ZERO_G_API_KEY/0G_API_KEY/~/.hermes/.env)")
        return 2

    t0 = time.time()
    try:
        resp_bytes = model.respond({"request": req_bytes, **fields})
    except SystemExit as exc:
        print(f"ABORT: {exc}")
        return 2
    except Exception as exc:  # noqa: BLE001 — a refused call is a failed probe, not a crash
        print(f"ABORT: {type(exc).__name__}: {exc}")
        return 2
    elapsed = time.time() - t0

    receipt = model.last_receipt or {}
    sig = receipt.get("signature") or {}
    if not sig or "text" not in sig:
        print("ABORT: no enclave signature receipt ")
        return 2

    signed_req_hex, signed_resp_hex = sig["text"].split(":")
    canon_req_hex = canon.request_hash(req_bytes)[2:]
    canon_resp_hex = canon.response_hash(resp_bytes)[2:]

    req_match = canon_req_hex == signed_req_hex
    resp_match = canon_resp_hex == signed_resp_hex

    body = {k: v for k, v in receipt["response_body"].items() if k != "x_0g_trace"}
    content = body["choices"][0]["message"]["content"]

    print(f"round trip {elapsed:.1f}s   signer {sig.get('signing_address', '')}")
    print(f"answer: {content[:200]!r}")
    print(f"REQUEST   signed {signed_req_hex}  canon {canon_req_hex}  "
          f"{'MATCH' if req_match else 'NO'}")
    print(f"RESPONSE  signed {signed_resp_hex}  canon {canon_resp_hex}  "
          f"{'MATCH' if resp_match else 'NO'}")

    if not (req_match and resp_match):
        print("VERDICT: FAIL — canon-v6 does not reproduce the enclave's hashes on this request.")
        return 1

    record = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "canon_id": canon.CANON_ID,
        "provider": args.provider,
        "model": args.model,
        "signer": sig.get("signing_address", ""),
        "strategy": STRATEGY,
        "characters_sent": {"&": STRATEGY.count("&"), "<": STRATEGY.count("<"),
                            ">": STRATEGY.count(">"), "U+2028": STRATEGY.count("\u2028")},
        "signed_req_hash": signed_req_hex,
        "canon_req_hash": canon_req_hex,
        "signed_resp_hash": signed_resp_hex,
        "canon_resp_hash": canon_resp_hex,
        "request_hash_match": req_match,
        "response_hash_match": resp_match,
        "request_json": req_bytes.decode("utf-8"),
        "response_json": resp_bytes.decode("utf-8"),
        "answer_excerpt": content[:400],
        "round_trip_seconds": round(elapsed, 2),
        "calls": 1,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"VERDICT: PASS — both hashes match canon's bytes. recorded {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
