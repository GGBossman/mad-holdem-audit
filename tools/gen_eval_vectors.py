#!/usr/bin/env python3
"""Generate hand-evaluation vectors for the Solidity test.

The score encoding is docs/BUILD-SPEC.md 3.3, implemented here from the written spec and
cross-checked against `treys` (a third-party evaluator with no knowledge of this project). The
generated file is committed; tests/test_gp04_rules.py regenerates it and fails on drift.

    .venv/bin/python tools/gen_eval_vectors.py
"""
from __future__ import annotations

import random
from pathlib import Path

RANK_CHARS = "23456789TJQKA"
SUIT_CHARS = "cdhs"


def card_str(c: int) -> str:
    """Card 0..51 -> '2c'..'As' with rank = c >> 2 and suit = c & 3 (BUILD-SPEC 3.1)."""
    return RANK_CHARS[c >> 2] + SUIT_CHARS[c & 3]


def card_int(s: str) -> int:
    r = RANK_CHARS.index(s[0])
    q = SUIT_CHARS.index(s[1])
    return r * 4 + q


def rank_value(c: str) -> int:
    return RANK_CHARS.index(c[0]) + 2


def straight_high(ranks: list[int]) -> int:
    """Highest card of the best straight in a descending list of distinct rank values."""
    have = set(ranks)
    for high in range(14, 5, -1):
        if all((high - i) in have for i in range(5)):
            return high
    if {14, 2, 3, 4, 5} <= have:
        return 5
    return 0


def encode5(cards: list[str]) -> int:
    """Score exactly five cards per BUILD-SPEC 3.3."""
    ranks = sorted((rank_value(c) for c in cards), reverse=True)
    suits = [c[1] for c in cards]
    counts: dict[int, int] = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    flush = len(set(suits)) == 1
    sh = straight_high(sorted(set(ranks), reverse=True))

    if flush and sh:
        return (8 << 20) | (sh << 16)
    quads = [r for r, n in counts.items() if n == 4]
    if quads:
        q = quads[0]
        kicker = max(r for r in ranks if r != q)
        return (7 << 20) | (q << 16) | (kicker << 12)
    trips = sorted([r for r, n in counts.items() if n == 3], reverse=True)
    pairs = sorted([r for r, n in counts.items() if n == 2], reverse=True)
    if trips and pairs:
        return (6 << 20) | (trips[0] << 16) | (pairs[0] << 12)
    if flush:
        return (5 << 20) | (ranks[0] << 16) | (ranks[1] << 12) | (ranks[2] << 8) | (ranks[3] << 4) | ranks[4]
    if sh:
        return (4 << 20) | (sh << 16)
    if trips:
        kickers = [r for r in ranks if r != trips[0]][:2]
        return (3 << 20) | (trips[0] << 16) | (kickers[0] << 12) | (kickers[1] << 8)
    if len(pairs) >= 2:
        kicker = max(r for r in ranks if r not in (pairs[0], pairs[1]))
        return (2 << 20) | (pairs[0] << 16) | (pairs[1] << 12) | (kicker << 8)
    if pairs:
        kickers = [r for r in ranks if r != pairs[0]][:3]
        return (
            (1 << 20) | (pairs[0] << 16) | (kickers[0] << 12) | (kickers[1] << 8) | (kickers[2] << 4)
        )
    return (0 << 20) | (ranks[0] << 16) | (ranks[1] << 12) | (ranks[2] << 8) | (ranks[3] << 4) | ranks[4]


def best7(cards: list[str]) -> int:
    best = 0
    for i in range(7):
        for j in range(i + 1, 7):
            for k in range(j + 1, 7):
                for l in range(k + 1, 7):
                    for m in range(l + 1, 7):
                        s = encode5([cards[i], cards[j], cards[k], cards[l], cards[m]])
                        if s > best:
                            best = s
    return best


def treys_category(cards: list[str]) -> int:
    """Category from the independent `treys` evaluator (rank bands are its documented layout)."""
    from treys import Card, Evaluator

    ev = Evaluator()
    vals = [Card.new(c) for c in cards]
    rank = ev.evaluate(vals[2:], vals[:2])  # board, hole
    if rank <= 10:
        return 8
    if rank <= 166:
        return 7
    if rank <= 322:
        return 6
    if rank <= 1599:
        return 5
    if rank <= 1609:
        return 4
    if rank <= 2467:
        return 3
    if rank <= 3325:
        return 2
    if rank <= 6185:
        return 1
    return 0


def main() -> None:
    rng = random.Random(20261210)
    vectors: list[tuple[list[int], int]] = []

    deck = list(range(52))
    for _ in range(500):
        hand = rng.sample(deck, 7)
        cards = [card_str(c) for c in hand]
        score = best7(cards)
        cat = treys_category(cards)
        assert score >> 20 == cat, f"encoder disagrees with treys: {cards} mine={score >> 20} treys={cat}"
        vectors.append((hand, score))

    payload = bytearray()
    for hand, score in vectors:
        payload.extend(hand)
        payload.extend(score.to_bytes(4, "big"))

    # A few hand-written cases the fixture must contain by eye.
    named = {
        "royal": (["As", "Ks", "Qs", "Js", "Ts", "2c", "3d"], (8 << 20) | (14 << 16)),
        "wheel-sf": (["5s", "4s", "3s", "2s", "As", "Kh", "Qd"], (8 << 20) | (5 << 16)),
        "quads": (["Ah", "Ad", "Ac", "As", "Kh", "2d", "3c"], (7 << 20) | (14 << 16) | (13 << 12)),
        "boat": (["Ah", "Ad", "Ac", "Kh", "Kd", "2c", "3s"], (6 << 20) | (14 << 16) | (13 << 12)),
        "wheel": (["5h", "4d", "3c", "2s", "Ah", "Kd", "Qc"], (4 << 20) | (5 << 16)),
    }
    for name, (cards, want) in named.items():
        got = best7(cards)
        assert got == want, f"{name}: {got} != {want}"
        assert treys_category(cards) == want >> 20, name

    out = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "EvalVectors.sol"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "// SPDX-License-Identifier: MIT\n"
        "pragma solidity 0.8.34;\n\n"
        "/// @dev GENERATED by tools/gen_eval_vectors.py — do not edit by hand.\n"
        "///      500 vectors of 7 card bytes followed by a 4-byte big-endian score.\n"
        "library EvalVectors {\n"
        f'    bytes internal constant DATA = hex"{payload.hex()}";\n'
        f"    uint256 internal constant COUNT = {len(vectors)};\n"
        "}\n"
    )
    print(f"wrote {out} with {len(vectors)} vectors ({len(payload)} bytes)")


if __name__ == "__main__":
    main()
