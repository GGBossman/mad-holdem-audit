#!/usr/bin/env python3
"""aud5 — probes 8..12: body-vs-view binding, prompt false positives, completeness, field coverage."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import fixture_from_real as F  # noqa: E402
import canon as S  # noqa: E402
import gen_verify_fixture as G  # noqa: E402
from probes import edit_body, rebuild, run, codes  # noqa: E402

PP = os.path.join(ROOT, "pp-verify")


def show(name, record):
    rc, _payload, (failing, counts, skipped) = codes(record)
    print(f"{name:<58} exit={rc} FAIL={failing} SKIP={skipped}")
    print(f"{'':<58} counts " + " ".join(f"{c}:{counts[c]}" for c in F.PP.CODES))
    return rc, failing


def main() -> int:
    base = F.build(1)

    # P8: the attested prose lies about the price, the published view stays honest.
    def lie_to_call(msgs):
        user = msgs[1]["content"]
        assert "It costs 20 to call." in user
        msgs[1]["content"] = user.replace("It costs 20 to call.", "It costs 900 to call.")

    show("P8 body says 'costs 900 to call', published view honest",
         edit_body(base, 2, lie_to_call))

    # P9: an honest render of a committed prompt that contains a double space.
    variant = copy.deepcopy(base)
    prompt = variant["seats"][2]["prompt_hash"]  # noqa: F841 - presence check only
    raw = next(r["prompt"] for r in variant["hands"][0]["receipts"] if r["seat"] == 2)
    spaced = raw.replace(" ", "  ", 1)
    assert spaced != raw and spaced.replace("  ", " ") == raw
    variant["seats"][2]["prompt_hash"] = "0x" + F.PP.keccak256(spaced.encode()).hex()
    variant["seats"][2]["prompt_len"] = len(spaced)
    for receipt in variant["hands"][0]["receipts"]:
        if receipt["seat"] == 2:
            receipt["prompt"] = spaced
    show("P9 honest render of a prompt with one double space", variant)

    # P10: every signature replaced by another key's, and the record omits tee_signer.
    forged = copy.deepcopy(base)
    for receipt in forged["hands"][0]["receipts"]:
        digest = F.PP.signer_digest(bytes.fromhex(receipt["req_hash"][2:]),
                                    bytes.fromhex(receipt["resp_hash"][2:]))
        receipt["sig"] = "0x" + bytes(G.IMPOSTOR.unsafe_sign_hash(digest).signature).hex()
    forged = rebuild(forged)
    for rec in forged["recorded"]:
        for receipt in forged["hands"][0]["receipts"]:
            if receipt["turn"] == rec["turn"]:
                rec["sig_hash"] = "0x" + F.PP.keccak256(bytes.fromhex(receipt["sig"][2:])).hex()
    forged["chain"].pop("tee_signer", None)
    with_signer = copy.deepcopy(forged)
    with_signer["chain"]["tee_signer"] = base["chain"]["tee_signer"]
    show("P10 all sigs by a non-TEE key, tee_signer present", with_signer)
    show("P10 same, tee_signer omitted", forged)

    # P11: a two-hand game, then hand 2 deleted and hand_count edited to agree.
    two = G.build_game(hands=2, turns=4)
    kept = copy.deepcopy(two)
    kept["hands"] = [h for h in kept["hands"] if h["hand"] == 1]
    kept["recorded"] = [r for r in kept["recorded"] if r["hand"] == 1]
    kept["hand_count"] = 1
    show("P11 two-hand fixture with hand 2 deleted, hand_count=1", kept)
    dropped_key = copy.deepcopy(kept)
    dropped_key.pop("hand_count", None)
    show("P11 same, hand_count key dropped", dropped_key)

    # P12: published fields not yet probed.
    for field, mutate in (
        ("street", lambda ps: ps.update(street="river")),
        ("board", lambda ps: ps.update(board=list(reversed(ps["board"])))),
        ("hand", lambda ps: ps.update(hand=2)),
        ("seats[0].seat", lambda ps: ps["seats"][0].update(seat=5)),
        ("seats length", lambda ps: ps["seats"].pop()),
        ("missing to_call", lambda ps: ps.pop("to_call")),
    ):
        probe = copy.deepcopy(base)
        mutate(probe["hands"][0]["receipts"][1]["public_state"])
        show(f"P12 corrupt public_state.{field}", probe)

    return 0


if __name__ == "__main__":
    sys.exit(main())
