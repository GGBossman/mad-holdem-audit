#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regenerate ``tests/fixtures/canon_vectors.json`` — the golden vectors for the canonicaliser.

    .venv/bin/python tools/gen_canon_vectors.py            # rewrite the committed fixture
    .venv/bin/python tools/gen_canon_vectors.py --check     # exit 1 if the fixture is stale
    .venv/bin/python tools/gen_canon_vectors.py --out FILE  # write elsewhere

Every vector records its *inputs* (prompt, public_state, seat, cards, seed, hand, turn, table,
model, params) and the *expected bytes* (header hex, request hex, sha256, psr, rnd, turn_nonce,
view_root) produced by ``canon.py``.  ``tests/test_gp03_turn.py`` rebuilds each request from the
inputs and fails if a single byte moved — that is how drift becomes visible.

Output is a pure function of this file plus ``canon.py``: no clock, no host, no randomness.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "canon_vectors.json")

PROMPT = (
    "You are seat {seat} in a 6-max no-limit hold'em hand. "
    "Reply with MOVE|k|s on the first line, then one short reason."
)
PROMPT_TRICKY = (
    'Quotes: "raise" and \'call\'; backslashes \\ and \\\\; newline\nsecond line; '
    "tab\t; control \x01; non-ASCII: 加注 — ♠ ñ."
)

# (hand, seat, turn, street, seed, prompt, params)
# One deal per hand, six seats: seats 0..5 share a (seed, hand) so the six vectors are the six
# views of one deck.  One vector carries a uint256-sized seed to exercise wide seeds.
SPECS = [
    (1, 0, 1, "preflop", 1, PROMPT, None),
    (1, 1, 3, "preflop", 1, PROMPT, None),
    (1, 2, 7, "flop", 1, PROMPT, None),
    (1, 3, 11, "turn", 1, PROMPT, None),
    (1, 4, 14, "river", 1, PROMPT, None),
    (1, 5, 2, "preflop", 1, PROMPT, None),
    (7, 0, 5, "flop", 7, PROMPT, None),
    (7, 1, 9, "turn", 7, PROMPT, None),
    (7, 2, 15, "river", 7, PROMPT, None),
    (7, 3, 4, "preflop", 2 ** 160 + 7, PROMPT, None),
    (7, 4, 8, "flop", 7, PROMPT, None),
    (7, 5, 12, "turn", 7, PROMPT, None),
    (45, 0, 21, "river", 45, PROMPT, None),
    (45, 1, 33, "preflop", 45, PROMPT, None),
    (45, 2, 6, "flop", 45, PROMPT_TRICKY, None),
    (45, 3, 44, "turn", 45, PROMPT_TRICKY, {"max_tokens": 96, "seed_policy": "fixed",
                                            "temperature": 1.0, "top_p": 1.0}),
    (45, 4, 50, "river", 45, PROMPT, None),
    (45, 5, 17, "preflop", 45, PROMPT, None),
]

BOARD_OF_LEN = {
    0: [],
    3: ["Ah", "7c", "2d"],
    4: ["Ah", "7c", "2d", "Ts"],
    5: ["Ah", "7c", "2d", "Ts", "9h"],
}
STREET_OF_LEN = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}
STREET_BOARD_LEN = {"preflop": 0, "flop": 3, "turn": 4, "river": 5}

DEFAULT_PARAMS = {"max_tokens": 96, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}


def make_public_state(hand, street, index):
    """A plausible six-seat table; varies with ``index`` so the psr values differ."""
    board = BOARD_OF_LEN[STREET_BOARD_LEN[street]][:]
    chips = [2400, 2380, 2320, 2400 - 20 * (index % 4), 2260, 2340]
    contrib = [0, 0, 0, 0, 0, 0]
    folded = [False] * 6
    state = ["active"] * 6
    if street == "preflop":
        contrib = [20, 20, 0, 40, 0, 0]
        folded = [False, False, False, False, True, False]
        state[4] = "folded"
        to_call, pot, button = 20, 100, (2 + index) % 6
    else:
        contrib = [100, 100, 100, 100, 0, 100]
        folded = [False, False, False, False, True, False]
        state[4] = "folded"
        to_call = 80 if street == "flop" else 0
        pot = 560 + 160 * (len(board) - 3)
        button = (3 + index) % 6
    if street == "river":
        to_call = 0
    # v2: street-scoped contributions, the aggressor's raise count, and each seat's right to
    # raise (CONTRACT-V2-SPEC F.23). Values are plausible, not the claim; consistency is.
    street_contrib = [0, 0, 0, 0, 0, 0]
    if street == "preflop":
        street_contrib = [20, 20, 0, 40, 0, 0]
    else:
        street_contrib = [0, 0, 0, 0, 0, 0]
    raise_count = 1 if street == "preflop" else 0
    return {
        "ante": 0,
        "bb": 20,
        "board": board,
        "button": button,
        "hand": hand,
        "level": 0,
        "pot": pot,
        "raise_count": raise_count,
        "seats": [
            {"can_raise": bool(not folded[i] and state[i] == "active"), "chips": chips[i],
             "contrib": contrib[i], "folded": folded[i], "seat": i, "state": state[i],
             "street_contrib": street_contrib[i]}
            for i in range(6)
        ],
        "street": street,
        "street_contrib": street_contrib,
        "to_call": to_call,
    }


def table_address(index):
    return "0x" + hashlib.sha256(f"mad-holdem/table/{index}".encode()).hexdigest()[:40]


def build_vectors():
    vectors = []
    for index, (hand, seat, turn, street, seed, prompt_tpl, params) in enumerate(SPECS):
        ps = make_public_state(hand, street, index)
        assert ps["street"] == street and len(ps["board"]) == (
            {"preflop": 0, "flop": 3, "turn": 4, "river": 5}[street]
        )
        c0, c1 = canon.hole(seed, hand, seat)
        model = "mock/policy-v1" if index % 5 else "0g:qwen3-235b-a22b-instruct"
        vector = {
            "name": f"h{hand}_s{seat}_t{turn}_{street}",
            "seed": seed,
            "hand": hand,
            "turn": turn,
            "seat": seat,
            "table": table_address(index),
            "model": model,
            "params": dict(params or DEFAULT_PARAMS),
            "prompt": prompt_tpl.format(seat=seat),
            "public_state": ps,
            "hole": [c0, c1],
        }
        request, fields = canon.build_request(
            prompt=vector["prompt"],
            public_state=vector["public_state"],
            seat=seat,
            hole=(c0, c1),
            model=vector["model"],
            params=vector["params"],
            seed=seed,
            hand=hand,
            turn=turn,
            table=vector["table"],
        )
        # canon-v4: the reader validates the six wire keys only, and the witnesses live in `fields`.
        canon.parse_request(request)  # the strict reader must accept what the builder wrote
        vector.update({
            "hole_cards": [canon.card_to_str(c0), canon.card_to_str(c1)],
            "psr": "0x" + fields["psr"].hex(),
            "rnd": "0x" + fields["rnd_bytes"].hex(),
            "turn_nonce": fields["turn_nonce"],
            "view_root": fields["view_root"],
            "header": fields["header"].decode("ascii"),
            "request": request.hex(),
            "request_sha256": canon.request_hash(request),
            "request_len": len(request),
        })
        vectors.append(vector)
    return vectors


def build_document():
    return {
        "note": "generated by tools/gen_canon_vectors.py; do not edit by hand",
        "canon": canon.CANON_ID,
        "canon_version": canon.canon_manifest_version(ROOT),
        "header_len": canon.HEADER_LEN,
        "response_prefix_len": canon.RESPONSE_PREFIX_LEN,
        "vectors": build_vectors(),
    }


def render(document) -> bytes:
    text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", default=FIXTURE, help="output path (default: the committed fixture)")
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is not up to date")
    args = parser.parse_args(argv)

    data = render(build_document())
    if args.check:
        try:
            with open(args.out, "rb") as handle:
                current = handle.read()
        except FileNotFoundError:
            print(f"missing: {args.out}")
            return 1
        if current != data:
            print(f"stale: {args.out} ({len(current)} bytes on disk, {len(data)} generated)")
            return 1
        print(f"ok: {args.out} ({len(data)} bytes, {len(json.loads(data)['vectors'])} vectors)")
        return 0

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "wb") as handle:
        handle.write(data)
    print(f"wrote {args.out}: {len(data)} bytes, {len(json.loads(data)['vectors'])} vectors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
