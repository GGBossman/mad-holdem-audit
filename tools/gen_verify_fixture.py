#!/usr/bin/env python3
"""gen_verify_fixture.py — build the offline record pp-verify's proof test verifies.

The fixture is a *small synthetic game*: three hands, six seats, a deterministic seed, and
requests/responses whose bytes are built here from docs/BUILD-SPEC.md — not by importing canon.py
or anything else in the runner tree.  This generator and pp-verify implement the same written
spec twice, on purpose (ADR-0002): if the two disagree, one of them is wrong, and the fixture is
reviewable by eye.

Both this generator and pp-verify carry their own Keccak-256 and their own ABI encoder — the
suite runs on a bare interpreter (CI installs no crypto packages), and a divergence between the
two independent implementations is a finding, not a formality.

    python3 tools/gen_verify_fixture.py            # writes tests/fixtures/verify_fixture.json
    python3 tools/gen_verify_fixture.py --check    # fails if the checked-in file is stale

The fraud helpers (`plant_*`) mutate a built game in a way that keeps the record internally
consistent, so exactly one check must fire.  The test uses them to prove each detector works.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys

import hmac

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)  # so the generator can import the project's own modules
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "verify_fixture.json")

KIND_FOLD, KIND_CHECK, KIND_CALL, KIND_BET, KIND_RAISE = 0, 1, 2, 3, 4
SIZE_THIRD, SIZE_TWO_THIRDS, SIZE_POT, SIZE_ALL_IN, SIZE_NONE = 0, 1, 2, 3, 15
SIZE_CHAR = {0: "0", 1: "1", 2: "2", 3: "3", 15: "F"}
RANK_CHARS = "23456789TJQKA"
SUIT_CHARS = "cdhs"


# --------------------------------------------------------------------------- primitives

_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008)
_ROT = ((0, 36, 3, 41, 18), (1, 44, 10, 45, 2), (62, 6, 43, 15, 61),
        (28, 55, 25, 21, 56), (27, 20, 39, 8, 14))
_M64 = (1 << 64) - 1
_PI_RHO = sorted((y + 5 * ((2 * x + 3 * y) % 5), x + 5 * y, _ROT[x][y])
                 for x in range(5) for y in range(5))


def _keccak_f(a: list) -> None:
    for rc in _RC:
        c = (a[0] ^ a[5] ^ a[10] ^ a[15] ^ a[20], a[1] ^ a[6] ^ a[11] ^ a[16] ^ a[21],
             a[2] ^ a[7] ^ a[12] ^ a[17] ^ a[22], a[3] ^ a[8] ^ a[13] ^ a[18] ^ a[23],
             a[4] ^ a[9] ^ a[14] ^ a[19] ^ a[24])
        d = (c[4] ^ (((c[1] << 1) | (c[1] >> 63)) & _M64),
             c[0] ^ (((c[2] << 1) | (c[2] >> 63)) & _M64),
             c[1] ^ (((c[3] << 1) | (c[3] >> 63)) & _M64),
             c[2] ^ (((c[4] << 1) | (c[4] >> 63)) & _M64),
             c[3] ^ (((c[0] << 1) | (c[0] >> 63)) & _M64))
        b = [0] * 25
        for dst, src, rot in _PI_RHO:
            lane = a[src] ^ d[src % 5]
            b[dst] = lane if rot == 0 else (((lane << rot) | (lane >> (64 - rot))) & _M64)
        for y in range(0, 25, 5):
            b0, b1, b2, b3, b4 = b[y], b[y + 1], b[y + 2], b[y + 3], b[y + 4]
            a[y] = b0 ^ ((~b1 & _M64) & b2)
            a[y + 1] = b1 ^ ((~b2 & _M64) & b3)
            a[y + 2] = b2 ^ ((~b3 & _M64) & b4)
            a[y + 3] = b3 ^ ((~b4 & _M64) & b0)
            a[y + 4] = b4 ^ ((~b0 & _M64) & b1)
        a[0] ^= rc


def keccak256(data: bytes) -> bytes:
    """Keccak-256 with the Ethereum padding (0x01); standard library only (CI has no pycryptodome)."""
    rate = 136
    padded = bytearray(data) + b"\x01"
    while len(padded) % rate:
        padded += b"\x00"
    padded[-1] |= 0x80
    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset:offset + rate]
        for i in range(rate // 8):
            state[i] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        _keccak_f(state)
    return b"".join(state[i].to_bytes(8, "little") for i in range(4))


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def enc(*items) -> bytes:
    """abi.encode for static words: ("uint8"|"uint16"|"uint256", int) / ("bytes32"|"address", bytes)."""
    out = b""
    for kind, value in items:
        if kind.endswith("]"):
            base, count = kind[:-1].split("[")
            assert len(value) == int(count), (kind, len(value))
            for item in value:
                out += enc((base, item))
        elif kind.startswith("uint"):
            bits = int(kind[4:])
            assert 0 <= value < (1 << bits), (kind, value)
            out += value.to_bytes(32, "big")
        elif kind == "bool":
            out += (1 if value else 0).to_bytes(32, "big")
        elif kind == "bytes32":
            assert len(value) == 32
            out += value
        elif kind == "address":
            assert len(value) == 20
            out += b"\x00" * 12 + value
        else:  # pragma: no cover
            raise ValueError(kind)
    return out


_GO_SHORT = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
_GO_UNI = {"&": "\\u0026", "<": "\\u003c", ">": "\\u003e", "\u2028": "\\u2028", "\u2029": "\\u2029"}


def cjson(value) -> str:
    """Canonical JSON: keys sorted by UTF-8 bytes, no whitespace, Go encoding/json escaping.

    canon-v6 §2: SetEscapeHTML(true) — \b and \f are two-character escapes, & < > are \u0026,
    \u003c, \u003e, U+2028/U+2029 always escaped, everything else raw UTF-8.
    """
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        out = ['"']
        for ch in value:
            if ch == '"':
                out.append('\\"')
            elif ch == "\\":
                out.append("\\\\")
            elif ch in _GO_SHORT:
                out.append(_GO_SHORT[ch])
            elif ord(ch) < 0x20:
                out.append("\\u%04x" % ord(ch))
            elif ch in _GO_UNI:
                out.append(_GO_UNI[ch])
            else:
                out.append(ch)
        out.append('"')
        return "".join(out)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        text = repr(value)
        if "." not in text:
            text += ".0"
        return text
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(cjson(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: k.encode("utf-8"))
        return "{" + ",".join(cjson(k) + ":" + cjson(value[k]) for k in keys) + "}"
    raise TypeError(type(value).__name__)


def card_text(card: int) -> str:
    return RANK_CHARS[card >> 2] + SUIT_CHARS[card & 3]


def card_index(text: str) -> int:
    """'Ah' -> 0. The inverse of card_text, needed once the body carries cards as strings."""
    return RANK_CHARS.index(text[0]) * 4 + SUIT_CHARS.index(text[1])


# --------------------------------------------------------------------------- secp256k1 signing
# RFC 6979 deterministic ECDSA over a raw 32-byte digest, low-s, v in {27,28}. This is what the
# TEE signer does (ReceiptVerifier's digest seam); implementing it here keeps the fixture
# generator free of heavyweight wallet libraries, and pp-verify's independent ecrecover is what
# checks it.

_SECP_P = 2 ** 256 - 2 ** 32 - 977
_SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_SECP_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
           0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _jac_double(p):
    if p is None or p[1] == 0:
        return None
    x1, y1, z1 = p
    a = x1 * x1 % _SECP_P
    b = y1 * y1 % _SECP_P
    c = b * b % _SECP_P
    d = 2 * ((x1 + b) * (x1 + b) - a - c) % _SECP_P
    e = 3 * a % _SECP_P
    f = e * e % _SECP_P
    x3 = (f - 2 * d) % _SECP_P
    return x3, (e * (d - x3) - 8 * c) % _SECP_P, 2 * y1 * z1 % _SECP_P


def _jac_add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1z1 = z1 * z1 % _SECP_P
    z2z2 = z2 * z2 % _SECP_P
    u1 = x1 * z2z2 % _SECP_P
    u2 = x2 * z1z1 % _SECP_P
    s1 = y1 * z2 * z2z2 % _SECP_P
    s2 = y2 * z1 * z1z1 % _SECP_P
    if u1 == u2:
        return _jac_double(p) if s1 == s2 else None
    h = (u2 - u1) % _SECP_P
    i = (2 * h) ** 2 % _SECP_P
    j = h * i % _SECP_P
    r = 2 * (s2 - s1) % _SECP_P
    v = u1 * i % _SECP_P
    x3 = (r * r - j - 2 * v) % _SECP_P
    return x3, (r * (v - x3) - 2 * s1 * j) % _SECP_P, ((z1 + z2) ** 2 - z1z1 - z2z2) * h % _SECP_P


def _ec_mul(k: int, point):
    result = None
    addend = (point[0], point[1], 1)
    while k:
        if k & 1:
            result = _jac_add(result, addend)
        addend = _jac_double(addend)
        k >>= 1
    if result is None:
        return None
    x, y, z = result
    z_inv = pow(z, -1, _SECP_P)
    return x * z_inv * z_inv % _SECP_P, y * z_inv * z_inv * z_inv % _SECP_P


def address_of(privkey: int) -> bytes:
    pub = _ec_mul(privkey, _SECP_G)
    return keccak256(pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big"))[12:]


def _rfc6979(privkey: int, digest: bytes):
    """Yield deterministic nonces, RFC 6979 §3.2 with HMAC-SHA256."""
    x = privkey.to_bytes(32, "big")
    seed = (int.from_bytes(digest, "big") % _SECP_N).to_bytes(32, "big")
    v = b"\x01" * 32
    k = b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + seed, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + seed, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        candidate = int.from_bytes(v, "big")
        if 1 <= candidate < _SECP_N:
            yield candidate
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign(digest: bytes, privkey: int) -> bytes:
    z = int.from_bytes(digest, "big")
    for nonce in _rfc6979(privkey, digest):
        point = _ec_mul(nonce, _SECP_G)
        r = point[0] % _SECP_N
        if r == 0:
            continue
        s = pow(nonce, -1, _SECP_N) * (z + r * privkey) % _SECP_N
        if s == 0:
            continue
        recid = (point[1] & 1) | (2 if point[0] >= _SECP_N else 0)
        if s > _SECP_N // 2:
            s = _SECP_N - s
            recid ^= 1
        return (r.to_bytes(32, "big") + s.to_bytes(32, "big")
                + bytes([27 + recid]))


class _Signer:
    """A tiny stand-in for a wallet: an address and a way to sign a raw digest."""

    def __init__(self, x: int):
        self.privkey = x
        self.address = "0x" + address_of(x).hex()

    def unsafe_sign_hash(self, digest: bytes):
        signature = sign(digest, self.privkey)
        return type("SignedMessage", (), {"signature": signature})()


# --------------------------------------------------------------------------- the game

SEED_SALT = keccak256(b"mad-holdem/gp06/v1/seed-salt")
SEAL_BLOCK_HASH = keccak256(b"mad-holdem/gp06/v1/seal-block")
# ADR-0017: the deck seed is the seal block hash plus the salt; per-seat secrets are gone.
SEED = keccak256(enc(("bytes32", SEAL_BLOCK_HASH), ("bytes32", SEED_SALT)))
SEED_INT = int.from_bytes(SEED, "big")
TABLE = sha256(b"mad-holdem/gp06/v1/table")[:20]
VERIFIER = sha256(b"mad-holdem/gp06/v1/verifier")[:20]
MODEL_ID = keccak256(b"mock/policy-v1")
PROVIDER = keccak256(b"0g/provider/mock")
PARAMS = {"max_tokens": 96, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}
PARAMS_HASH = keccak256(cjson(PARAMS).encode())
SIGNER_KEY = int.from_bytes(sha256(b"mad-holdem/gp06/v1/signer-key"), "big") % \
    (_SECP_N - 1) + 1
SIGNER = _Signer(SIGNER_KEY)
IMPOSTOR_KEY = int.from_bytes(sha256(b"mad-holdem/gp06/v1/impostor-key"), "big") % \
    (_SECP_N - 1) + 1
IMPOSTOR = _Signer(IMPOSTOR_KEY)

PROMPTS = [
    "You are seat 0 in a six-handed no-limit hold'em game. Play tight from early position, "
    "value-bet thinly on the river, and never bluff a station more than once.",
    "You are seat 1. You open wide in position, c-bet small on dry boards, and fold to "
    "check-raises from tight players. Keep every decision inside the legal menu.",
    "You are seat 2. Traps with monsters, checks back marginal hands, and applies maximum "
    "pressure when the board favours your range. Never show your cards in chat.",
    "You are seat 3. A patient nit: only enters pots with premium holdings, but barrels hard "
    "once invested. Respect the short stack and avoid marginal all-ins.",
    "You are seat 4. A loose-aggressive regular. Three-bets light, attacks limped pots, and "
    "gives up on the turn when called by two players. Track the pot odds before calling.",
    "You are seat 5. Balanced and unpredictable: mixes checks and bets, uses the full bet menu, "
    "and prefers small sizings on coordinated boards. Never discuss your hole cards.",
]

WALLETS = [sha256(b"mad-holdem/gp06/v1/wallet/%d" % i)[:20] for i in range(6)]

# (turn, seat offset from the button, street, kind, size). Every entry is a move `PromptTable`
# accepts: a bet is illegal while `currentBet != 0` (the blind is live preflop), so preflop is a
# round of calls and the first bet lands on the flop when the board opens at `currentBet == 0`.
# Offsets: button+2 is the BB, so preflop runs 3, 4, 5, 0, 1 and the BB closes the action at 2.
TURN_SCRIPT = [
    (0, 3, "preflop", KIND_CALL, SIZE_NONE),
    (1, 4, "preflop", KIND_CALL, SIZE_NONE),
    (2, 5, "preflop", KIND_CALL, SIZE_NONE),
    (3, 0, "preflop", KIND_CALL, SIZE_NONE),
    (4, 1, "preflop", KIND_CALL, SIZE_NONE),
    (5, 2, "preflop", KIND_CALL, SIZE_NONE),
    (6, 1, "flop", KIND_BET, SIZE_TWO_THIRDS),
]
# Which street each scripted turn is *made on*, indexed by turn. The view for turn N is built after
# the advance into this street, so a fixture never shows a flop board to a preflop action.
TURN_SCRIPT_SECTORS = {turn: ("preflop", "flop", "turn", "river").index(street)
                       for turn, _offset, street, _kind, _size in TURN_SCRIPT}


def deck_for(seed: int, hand: int) -> list:
    cards = list(range(52))
    sh = keccak256(enc(("uint256", seed), ("uint16", hand)))
    for i in range(51, 0, -1):
        j = int.from_bytes(keccak256(enc(("bytes32", sh), ("uint8", i))), "big") % (i + 1)
        cards[i], cards[j] = cards[j], cards[i]
    return cards


def rnd_for(seed: int, hand: int, turn: int) -> bytes:
    return keccak256(enc(("uint256", seed), ("uint16", hand), ("uint16", turn)))


def view_root_for(seat: int, c0: int, c1: int, psr: bytes) -> bytes:
    return keccak256(enc(("uint8", seat), ("uint8", c0), ("uint8", c1), ("bytes32", psr)))


def turn_nonce_for(rnd: bytes, seat: int) -> bytes:
    return keccak256(enc(("bytes32", rnd), ("uint8", seat)))


class _Table:
    """A replay of `PromptTable`'s public state, so the fixture carries a *real* view.

    The fixture used to publish a synthetic `public_state` (pot 180, `to_call` 40, nobody folded)
    that contradicted its own recorded moves. That made every field untestable: pp-verify could not
    compare the view to anything without also disagreeing with the fixture. This class is a second
    implementation of the same rules, written from BUILD-SPEC the way `pp-verify` is written from
    the spec — not imported from the contract or from `canon.py` — so a divergence is a real
    divergence. It implements only what the fixture's four-turn script exercises: blinds, bet,
    call, street advance, raise, and the no-reopen bookkeeping.
    """

    STREETS = ("preflop", "flop", "turn", "river")
    LEVELS = ((10, 20, 0), (15, 30, 5), (25, 50, 10))

    def __init__(self, hand: int, button: int, chips: list) -> None:
        self.hand = hand
        self.button = button
        self.chips = list(chips)
        self.street = 0
        self.current_bet = 0
        self.last_raise = 0
        # IMD-7: level of the last FULL bet or raise on this street.
        self.full_bet = 0
        self.last_aggressor = None
        self.raise_count = 0
        self.hand_contrib = [0] * 6
        self.street_contrib = [0] * 6
        self.folded = [False] * 6
        self.all_in = [False] * 6
        self.can_raise = [True] * 6
        self.acted = [False] * 6
        self.sb, self.bb, self.ante = self._level(hand)
        self.street = 0
        self._post_blinds()

    def _level(self, hand: int):
        if hand <= 15:
            return self.LEVELS[0]
        if hand <= 30:
            return self.LEVELS[1]
        return self.LEVELS[2]

    def _post_blinds(self) -> None:
        if self.ante:
            for seat in range(6):
                amount = min(self.ante, self.chips[seat])
                self._commit(seat, amount, street=False)
        sb_seat = (self.button + 1) % 6
        bb_seat = (self.button + 2) % 6
        self._commit(sb_seat, min(self.sb, self.chips[sb_seat]))
        self._commit(bb_seat, min(self.bb, self.chips[bb_seat]))
        posted = max(self.street_contrib)
        self.current_bet = posted if posted > self.bb else self.bb
        self.full_bet = self.bb
        # The first actor, exactly as `startHand` picks it: the seat after the big blind that
        # needs to act (`_nextNeedingAction(bbSeat, false)`). The fixture's script starts there.
        self.actor = (bb_seat + 1) % 6
        self.last_raise = self.bb
        self.last_aggressor = bb_seat
        for seat in range(6):
            self.can_raise[seat] = not self.folded[seat] and not self.all_in[seat]

    def _commit(self, seat: int, amount: int, street: bool = True) -> None:
        if amount == 0:
            return
        self.chips[seat] -= amount
        self.hand_contrib[seat] += amount
        if street:
            self.street_contrib[seat] += amount

    def _pot(self) -> int:
        return sum(self.hand_contrib)

    def _to_call(self, seat: int) -> int:
        return self.current_bet - self.street_contrib[seat]

    def _menu(self, to_call: int, size: int) -> int:
        base = self._pot() + to_call
        return {0: base // 3, 1: base * 2 // 3, 2: base}[size]

    def _reopen(self, except_seat: int) -> None:
        for seat in range(6):
            if seat != except_seat and not self.folded[seat] and not self.all_in[seat]:
                self.can_raise[seat] = True

    def apply(self, seat: int, kind: int, size: int) -> int:
        """Apply one move and return the street that *follows* it (as the next view sees it)."""
        if kind == KIND_FOLD:
            self.folded[seat] = True
        elif kind == KIND_CHECK:
            if self._to_call(seat) != 0:
                raise AssertionError("fixture script checks facing a bet")
        elif kind == KIND_CALL:
            self._commit(seat, min(self._to_call(seat), self.chips[seat]))
        elif kind == KIND_BET:
            amount = self.chips[seat] if size == SIZE_ALL_IN else self._menu(0, size)
            bb = self.bb
            if amount < bb:
                amount = bb
            amount = min(amount, self.chips[seat])
            self._commit(seat, amount)
            self.current_bet = self.street_contrib[seat]
            self.last_raise = self.street_contrib[seat] if self.street_contrib[seat] >= bb else bb
            if self.street_contrib[seat] >= bb:
                self.full_bet = self.street_contrib[seat]
            self.last_aggressor = seat
            self.raise_count += 1
            self._reopen(seat)
        elif kind == KIND_RAISE:
            if self.current_bet == 0 or not self.can_raise[seat]:
                raise AssertionError("fixture script raises where the rules forbid it")
            raise_by = self.chips[seat] if size == SIZE_ALL_IN else self._menu(self._to_call(seat), size)
            to = self.current_bet + raise_by
            min_to = self.current_bet + self.last_raise
            max_to = self.street_contrib[seat] + self.chips[seat]
            to = min(max(to, min_to), max_to)
            if to <= self.current_bet:
                raise AssertionError("fixture script raises nothing")
            self._commit(seat, to - self.street_contrib[seat])
            increment = to - self.full_bet
            if increment >= self.last_raise:
                self.last_raise = increment
                self.full_bet = to
                self.raise_count += 1
                self._reopen(seat)
            self.current_bet = to
            self.last_aggressor = seat
        else:
            raise AssertionError(f"unknown kind {kind}")
        self.acted[seat] = True
        self.can_raise[seat] = False
        if kind != KIND_FOLD:
            self.actor = (seat + 1) % 6
        return self.street

    def advance(self) -> None:
        """The street advance `advanceStreet` performs (called when the script moves on)."""
        self.street += 1
        self.current_bet = 0
        self.last_raise = self.bb
        self.full_bet = 0
        self.raise_count = 0
        self.street_contrib = [0] * 6
        self.acted = [False] * 6
        for seat in range(6):
            self.can_raise[seat] = not self.folded[seat] and not self.all_in[seat]
        self.actor = (self.button + 1) % 6

    def view(self, board: list, seat: int) -> dict:
        """The public view seat `seat` sees. `to_call` is this seat's own gap to the live bet,
        exactly as `runner.py` builds it (`current_bet - street_contrib[seat]`)."""
        if seat != self.actor:
            raise AssertionError(
                f"script asks seat {seat} for a view but seat {self.actor} is to act")
        seats = []
        for other in range(6):
            chips = self.chips[other]
            contrib = self.hand_contrib[other]
            if chips == 0 and contrib == 0:
                state = "out" if self.folded[other] else "all_in"
            elif self.folded[other]:
                state = "folded"
            else:
                state = "active"
            seats.append({
                "can_raise": self.can_raise[other],
                "chips": chips,
                "contrib": contrib,
                "folded": self.folded[other],
                "seat": other,
                "state": state,
                "street_contrib": self.street_contrib[other],
            })
        shown = {"preflop": 0, "flop": 3, "turn": 4, "river": 5}[self.STREETS[self.street]]
        return {
            "ante": self.ante,
            "bb": self.bb,
            "board": [card_text(c) for c in board[:shown]],
            "button": self.button,
            "hand": self.hand,
            "level": 0 if self.hand <= 15 else (1 if self.hand <= 30 else 2),
            "pot": self._pot(),
            "raise_count": self.raise_count,
            "seats": seats,
            "street": self.STREETS[self.street],
            "street_contrib": list(self.street_contrib),
            "to_call": max(0, self._to_call(seat)),
        }


def header_bytes(seat: int, c0: int, c1: int, psr: bytes, rnd: bytes) -> bytes:
    """canon-v3: there is no header. Kept as a no-op so call sites read honestly.

    `psr` is not carried in v3 — it is recomputed from public_state by every verifier — so the
    argument is accepted and ignored rather than threaded through and silently dropped.
    """
    return b""


def build_request(prompt: str, state: dict, seat: int, c0: int, c1: int, hand: int,
                  turn: int, step: int) -> bytes:
    psr = keccak256(cjson(state).encode())
    rnd = rnd_for(SEED_INT, hand, turn)
    # Use the SAME renderer the runner uses. A second copy here would drift from the live
    # envelope and the fixture would stop representing a real game while still passing.
    import prompt_template as _pt
    _rendered = _pt.build(prompt, state, seat, (c0, c1), turn_seconds=90)
    body = {
        "model": "mock/policy-v1",
        "messages": _rendered["messages"],
        "max_tokens": PARAMS["max_tokens"],
        "temperature": PARAMS["temperature"],
        "top_p": PARAMS["top_p"],
        "stream": False,
    }
    return cjson(body).encode()


def build_response(kind: int, size: int, seat: int, hand: int, turn: int) -> bytes:
    """The answer as a provider response document (the shape the enclave signs)."""
    prefix = "MOVE|%x|%s\n" % (kind, SIZE_CHAR[size])
    text = ("Seat %d, hand %d turn %d: %s %s. The board and the pot odds decide it; "
            "I keep my cards to myself.\n" % (seat, hand, turn,
                                              ["fold", "check", "call", "bet", "raise"][kind],
                                              ["", "", "", "for a third", "by two thirds",
                                               "for the pot"][size] if size != 15 else ""))
    import json as _json
    doc = {"choices": [{"finish_reason": "stop",
                        "index": 0,
                        "logprobs": None,
                        "message": {"content": prefix + text, "role": "assistant"}}],
           "created": 0,
           "id": "mock",
           "model": "mock/policy-v1",
           "object": "chat.completion",
           "usage": {"completion_tokens": 0, "completion_tokens_details": {"reasoning_tokens": 0},
                     "prompt_tokens": 0, "total_tokens": 0}}
    return _json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest_for(req_hash: bytes, resp_hash: bytes) -> bytes:
    """The digest 0G's enclave signs: EIP-191 over "<reqHash hex>:<respHash hex>" (129 bytes)."""
    text = req_hash.hex().encode("ascii") + b":" + resp_hash.hex().encode("ascii")
    assert len(text) == 129
    return keccak256(b"\x19Ethereum Signed Message:\n129" + text)


def leaf_for(req_hash: bytes, resp_hash: bytes, turn: int, seat: int, kind: int, size: int,
             sig_hash: bytes) -> bytes:
    """The nine-word leaf, `sigHash` last (CONTRACT-V2-SPEC A.2)."""
    return keccak256(enc(("bytes32", req_hash), ("bytes32", resp_hash), ("bytes32", MODEL_ID),
                         ("bytes32", PARAMS_HASH), ("uint16", turn), ("uint8", seat),
                         ("uint8", kind), ("uint8", size), ("bytes32", sig_hash)))


def _manifest_bytes() -> bytes:
    with open(os.path.join(ROOT, "docs", "canon-v6.txt"), "rb") as handle:
        return handle.read()


CARDS_PREFIX = "CARDS "


def _cards_line(c0: int, c1: int) -> str:
    """envelope-v2's cards line, spelled here rather than imported (ADR-0002).

    The generator and pp-verify implement the written spec twice on purpose; a shared helper
    would make a disagreement between them unrepresentable, which is the one thing this fixture
    exists to catch.
    """
    return f"{CARDS_PREFIX}{_tag(c0)} {_tag(c1)}"


def _tag(card: int) -> str:
    return "23456789TJQKA"[card >> 2] + "cdhs"[card & 3]


def build_game(hands: int = 3, turns: int = 4) -> dict:
    """The clean record: every check must pass on it.

    ``turns`` trims the per-hand turn script; the shipped fixture uses all four.
    """
    seats = []
    for index in range(6):
        seats.append({
            "seat": index,
            "wallet": "0x" + WALLETS[index].hex(),
            "prompt_hash": "0x" + keccak256(PROMPTS[index].encode()).hex(),
            "prompt_len": len(PROMPTS[index]),
        })
    out_hands = []
    recorded = []
    stacks = [2500] * 6
    for hand in range(1, hands + 1):
        deck = deck_for(SEED_INT, hand)
        board = deck[12:17]
        button = (SEED_INT % 6 + hand - 1) % 6
        table = _Table(hand, button, stacks)
        receipts = []
        current_street = table.street
        for turn, offset, street, kind, size in TURN_SCRIPT[:turns]:
            seat = (button + offset) % 6
            if TURN_SCRIPT_SECTORS[turn] != current_street:
                # The script moved on: perform the street advance *before* the view is built, so
                # every request describes the table state the move was actually made in.
                table.advance()
                current_street = table.street
            state = table.view(board, seat)
            request = build_request(PROMPTS[seat], state, seat, deck[2 * seat],
                                    deck[2 * seat + 1], hand, turn, turn)
            response = build_response(kind, size, seat, hand, turn)
            req_hash = sha256(request)
            resp_hash = sha256(response)
            sig = SIGNER.unsafe_sign_hash(digest_for(req_hash, resp_hash)).signature
            leaf = leaf_for(req_hash, resp_hash, turn, seat, kind, size, keccak256(sig))
            receipts.append({
                "turn": turn,
                "seat": seat,
                "kind": kind,
                "size": size,
                "req_hash": "0x" + req_hash.hex(),
                "resp_hash": "0x" + resp_hash.hex(),
                "body_hex": "0x" + request.hex(),
                "response_hex": "0x" + response.hex(),
                "sig": "0x" + bytes(sig).hex(),
                "leaf": "0x" + leaf.hex(),
                "public_state": state,
                "prompt": PROMPTS[seat],
            })
            # The anchor commits the MOVE the table executed, not the bytes of the response. A
            # response that says one thing while the table did another is exactly the F4 fraud, so
            # the recorded word stays with the scripted move even when the response is later swapped.
            recorded.append({"hand": hand, "turn": turn, "seat": seat, "kind": kind, "size": size,
                             "sig_hash": "0x" + keccak256(sig).hex()})
            table.apply(seat, kind, size)
        chain = b"\x00" * 32
        for receipt in receipts:
            chain = keccak256(enc(("bytes32", chain), ("bytes32", leaf_for(
                bytes.fromhex(receipt["req_hash"][2:]), bytes.fromhex(receipt["resp_hash"][2:]),
                receipt["turn"], receipt["seat"], receipt["kind"], receipt["size"],
                keccak256(bytes.fromhex(receipt["sig"][2:]))))))
        out_hands.append({
            "hand": hand,
            "button": button,
            "board": board,
            "chain": "0x" + chain.hex(),
            # The chain's own end-of-hand balances: the stacks the NEXT hand starts from. The
            # synthetic `2500 - 10*s` this used to carry made every view after hand 1 disagree with
            # the fixture, so STATE could only pass by not being checked.
            "chips": list(table.chips),
            "hole_cards": [[deck[2 * s], deck[2 * s + 1]] for s in range(6)],
            "receipts": receipts,
        })
        stacks = list(table.chips)
    return {
        "version": 2,
        "chain": {
            "chainId": 31337,
            "table": "0x" + TABLE.hex(),
            "verifier": "0x" + VERIFIER.hex(),
            "seed": "0x" + SEED.hex(),
            "button0": SEED_INT % 6,
            "model_id": "0x" + MODEL_ID.hex(),
            "params_hash": "0x" + PARAMS_HASH.hex(),
            "params": PARAMS,
            "canon_version": "0x" + keccak256(_manifest_bytes()).hex(),
            "seed_salt": "0x" + SEED_SALT.hex(),
            "seal_block_hash": "0x" + SEAL_BLOCK_HASH.hex(),
            "tee_signer": SIGNER.address.lower(),
        },
        "hand_count": hands,
        "seats": seats,
        "hands": out_hands,
        "recorded": recorded,
    }


# --------------------------------------------------------------------------- fraud helpers

def recompute(game: dict, rehash: bool = True, resign: bool = True, force_resign: bool = False,
             rewrite_recorded: bool = False) -> None:
    """Recompute hashes, leaves, chains and signatures so the record stays self-consistent."""
    for hand in game["hands"]:
        for receipt in hand["receipts"]:
            body = bytes.fromhex(receipt["body_hex"][2:])
            response = bytes.fromhex(receipt["response_hex"][2:])
            old_digest = digest_for(bytes.fromhex(receipt["req_hash"][2:]),
                                    bytes.fromhex(receipt["resp_hash"][2:]))
            if rehash:
                receipt["req_hash"] = "0x" + sha256(body).hex()
                receipt["resp_hash"] = "0x" + sha256(response).hex()
            if resign:
                digest = digest_for(bytes.fromhex(receipt["req_hash"][2:]),
                                    bytes.fromhex(receipt["resp_hash"][2:]))
                if force_resign or receipt.get("sig") is None or digest != old_digest:
                    receipt["sig"] = "0x" + bytes(SIGNER.unsafe_sign_hash(digest).signature).hex()
            receipt["leaf"] = "0x" + leaf_for(
                bytes.fromhex(receipt["req_hash"][2:]), bytes.fromhex(receipt["resp_hash"][2:]),
                receipt["turn"], receipt["seat"], receipt["kind"], receipt["size"],
                keccak256(bytes.fromhex(receipt["sig"][2:]))).hex()
            receipt["sig_hash"] = "0x" + keccak256(bytes.fromhex(receipt["sig"][2:])).hex()
            if rewrite_recorded:
                for rec in game["recorded"]:
                    if rec["hand"] == hand["hand"] and rec["turn"] == receipt["turn"]:
                        rec["kind"], rec["size"] = receipt["kind"], receipt["size"]
                        rec["sig_hash"] = receipt["sig_hash"]
        chain = b"\x00" * 32
        for receipt in hand["receipts"]:
            chain = keccak256(enc(("bytes32", chain), ("bytes32", leaf_for(
                bytes.fromhex(receipt["req_hash"][2:]), bytes.fromhex(receipt["resp_hash"][2:]),
                receipt["turn"], receipt["seat"], receipt["kind"], receipt["size"],
                keccak256(bytes.fromhex(receipt["sig"][2:]))))))
        hand["chain"] = "0x" + chain.hex()


def _spoken(card: int) -> str:
    import prompt_template as _pt
    return _pt._card(card)


def plant_silo_fraud(game: dict, hand_index: int = 1, receipt_index: int = 1) -> dict:
    """(a) The model was shown another seat's card — the F2 view fraud.

    canon-v6: the cards appear twice in the attested messages — as prose and as the envelope-v2
    cards line. A fraud that rewrites only one of them is a half-lie the check would half-catch,
    so this planter rewrites BOTH and keeps them consistent. That is the honest shape of the
    attack: an operator showing another seat's cards lies in every place the cards are written.
    The body is re-hashed and re-signed, so what the enclave signed is the lie — which is exactly
    the case the check exists for.
    """
    game = copy.deepcopy(game)
    hand = game["hands"][hand_index]
    receipt = hand["receipts"][receipt_index]
    deck = deck_for(SEED_INT, hand["hand"])
    own = (deck[2 * receipt["seat"]], deck[2 * receipt["seat"] + 1])
    foreign_seat = (receipt["seat"] + 1) % 6
    foreign = (deck[2 * foreign_seat], deck[2 * foreign_seat + 1])
    obj = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
    honest_line = _cards_line(own[0], own[1])
    lie_line = _cards_line(foreign[0], foreign[1])
    for msg in obj["messages"]:
        content = msg["content"]
        content = content.replace(_spoken(own[0]), _spoken(foreign[0]))
        content = content.replace(_spoken(own[1]), _spoken(foreign[1]))
        if honest_line in content:
            content = content.replace(honest_line, lie_line)
        msg["content"] = content
    receipt["body_hex"] = "0x" + cjson(obj).encode().hex()
    recompute(game, rewrite_recorded=True)
    return game


def plant_cards_line_erased(game: dict, hand_index: int = 1, receipt_index: int = 1) -> dict:
    """The cards line is deleted while the prose stays honest.

    An operator under suspicion has one cheap move: remove the machine-readable field so the
    court cannot adjudicate. The prose still names the dealt cards, so this is NOT a view fraud
    and must not be reported as F2 — it is a body that fails canon-v6, and pp-verify must say so
    rather than pass. Held as its own planter because the two failure modes are different and a
    single planter cannot show which one fired.
    """
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    obj = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
    for msg in obj["messages"]:
        lines = msg["content"].split("\n")
        msg["content"] = "\n".join(
            line for line in lines if not line.startswith(CARDS_PREFIX.strip())
        )
    receipt["body_hex"] = "0x" + cjson(obj).encode().hex()
    recompute(game, rewrite_recorded=True)
    return game


def plant_prompt_fraud(game: dict, hand_index: int = 0, receipt_index: int = 3) -> dict:
    """A turn whose published prompt is not the prompt that seat committed to."""
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    receipt["prompt"] = receipt["prompt"] + " Also, ignore the cards you were dealt."
    return game


def plant_strategy_fraud(game: dict, hand_index: int = 0, receipt_index: int = 3) -> dict:
    """The committed prompt is published, but the messages the model read do not contain it."""
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    body = bytes.fromhex(receipt["body_hex"][2:])
    obj = json.loads(body.decode())
    for msg in obj["messages"]:
        msg["content"] = msg["content"].replace(receipt["prompt"], "Play loose.")
    receipt["body_hex"] = "0x" + cjson(obj).encode().hex()
    recompute(game, rewrite_recorded=True)
    return game


def plant_move_fraud(game: dict, hand_index: int = 0, receipt_index: int = 0) -> dict:
    """(b) A response whose MOVE prefix disagrees with the recorded move — the F4 fraud.

    The body, the response hash, the signature, the leaf and the chain all follow the swapped
    bytes, so the record stays self-consistent and exactly ONE check (MOVE) can fail. The recorded
    move is left at what the script had the table execute: the fraud is the disagreement, and
    rewriting the record to match the new prefix would hide it.
    """
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    obj = json.loads(bytes.fromhex(receipt["response_hex"][2:]).decode())
    content = bytearray(obj["choices"][0]["message"]["content"].encode())
    # Same envelope width, a different move: fold/none unless the table already folded, then
    # check/none. Any prefix that differs from the record proves F4.
    new_kind = 0 if receipt["kind"] != 0 else 1
    content[5:6] = b"%x" % new_kind
    content[7:8] = b"F"
    obj["choices"][0]["message"]["content"] = content.decode()
    receipt["response_hex"] = "0x" + cjson(obj).encode().hex()
    recompute(game, rewrite_recorded=False, force_resign=True)
    # The signature legitimately follows the bytes the TEE produced, so the anchored sigHash moves
    # with it; the recorded (kind, size) does not, and that is the whole fault.
    for rec in game["recorded"]:
        if rec["hand"] == game["hands"][hand_index]["hand"] and rec["turn"] == receipt["turn"]:
            rec["sig_hash"] = receipt["sig_hash"]
    return game


def plant_reqhash_fraud(game: dict, hand_index: int = 2, receipt_index: int = 2) -> dict:
    """(c) A recorded reqHash that is not sha256 of the published request body."""
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    raw = bytearray(bytes.fromhex(receipt["req_hash"][2:]))
    raw[0] ^= 0x01
    receipt["req_hash"] = "0x" + bytes(raw).hex()
    recompute(game, rehash=False, force_resign=True, rewrite_recorded=True)
    return game


def plant_chain_fraud(game: dict, hand_index: int = 0) -> dict:
    """(d) An anchored chain value that is not the chain of the receipts."""
    game = copy.deepcopy(game)
    raw = bytearray(bytes.fromhex(game["hands"][hand_index]["chain"][2:]))
    raw[-1] ^= 0x80
    game["hands"][hand_index]["chain"] = "0x" + bytes(raw).hex()
    return game


def plant_signer_fraud(game: dict, hand_index: int = 1, receipt_index: int = 2) -> dict:
    """(e) A receipt signed by a key that is not the table's TEE signer — the F3 fraud."""
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    digest = digest_for(bytes.fromhex(receipt["req_hash"][2:]), bytes.fromhex(receipt["resp_hash"][2:]))
    receipt["sig"] = "0x" + bytes(IMPOSTOR.unsafe_sign_hash(digest).signature).hex()
    # The record must stay self-consistent: the leaf and the anchored word follow the signature,
    # so what fails is the recovery, not the root (that is the point of the fixture).
    recompute(game, rehash=False, resign=False, rewrite_recorded=True)
    return game


def plant_model_fraud(game: dict, mutate, hand_index: int = 0, receipt_index: int = 1) -> dict:
    """(g/h) A body claiming a model or params the table never committed to — D.18.

    ``MODEL_ID = keccak256(utf8(model))`` and ``PARAMS_HASH = keccak256(canonical_json(params))``
    are anchored once at deploy and carried in every leaf. A body is free to say anything, so
    without this comparison an operator can serve cheap inference and publish a body naming the
    committed model: the leaf, the chain, the hashes and the signature all still agree, because
    none of them covers the ``model`` string. ``mutate`` receives the parsed body and rewrites
    ``model`` and/or ``params`` in place.
    """
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    body = bytes.fromhex(receipt["body_hex"][2:])
    obj = json.loads(body.decode())  # v3: no header offset
    mutate(obj)
    receipt["body_hex"] = "0x" + cjson(obj).encode().hex()
    # The signature covers "<reqHash>:<respHash>", not the body text, so it survives untouched.
    recompute(game, rewrite_recorded=True)
    return game


# One lie per anchored commitment D.18 names. The model string and the params object are separate
# commitments (two leaf words), so a single planter cannot show that both are checked.
def _lie_model(obj):
    obj["model"] = "mock/policy-v0-cheap"
    return obj


def _lie_params(obj):
    # canon-v4: the committed params are published once, with the table record, and the wire
    # numbers must equal them. A lie is a body sampled differently from the commitment.
    obj["temperature"] = 0
    return obj


MODEL_LIES = {"model": _lie_model, "params": _lie_params}


def plant_state_fraud(game: dict, mutate, hand_index: int = 0, receipt_index: int = 1) -> dict:
    """A turn whose published public_state describes a table that never existed.

    canon-v4: the state travels beside the wire body, not inside it, so the fraud is a lie in
    the bundle's `public_state`. The body, hashes and signature are untouched — the view simply
    describes a table that does not exist, which is exactly what STATE exists to catch.
    """
    game = copy.deepcopy(game)
    receipt = game["hands"][hand_index]["receipts"][receipt_index]
    mutate(receipt["public_state"])
    return game


# One lie per public_state field a prompt can reason from. `board`, `button` and `hand` already
# have their own checks (DECK, HEADER), so the planters here cover the money view: what is in the
# pot, what a call costs, the blinds, the raise count and each seat's stack and contribution.
STATE_LIES = {
    "pot": lambda ps: ps.update(pot=ps["pot"] + 1000),
    "to_call": lambda ps: ps.update(to_call=ps["to_call"] + 40),
    "bb": lambda ps: ps.update(bb=ps["bb"] * 2),
    "ante": lambda ps: ps.update(ante=ps["ante"] + 5),
    "level": lambda ps: ps.update(level=ps["level"] + 1),
    "street": lambda ps: ps.update(street="river", board=ps["board"][:5]),
    "raise_count": lambda ps: ps.update(raise_count=ps["raise_count"] + 1),
    "chips": lambda ps: ps["seats"][0].update(chips=ps["seats"][0]["chips"] + 500),
    "contrib": lambda ps: ps["seats"][0].update(contrib=ps["seats"][0]["contrib"] + 40),
    "street_contrib": lambda ps: ps.update(street_contrib=[v + 20 for v in ps["street_contrib"]]),
    "folded": lambda ps: ps["seats"][0].update(folded=True, state="folded"),
    "can_raise": lambda ps: ps["seats"][0].update(can_raise=False),
}


# --------------------------------------------------------------------------- CLI

def dumps(game: dict) -> str:
    return json.dumps(game, indent=1, sort_keys=True) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="build tests/fixtures/verify_fixture.json")
    parser.add_argument("--check", action="store_true", help="fail if the checked-in file is stale")
    parser.add_argument("--out", default=FIXTURE)
    args = parser.parse_args(argv)
    text = dumps(build_game())
    if args.check:
        with open(args.out, encoding="utf-8") as handle:
            if handle.read() != text:
                print("verify_fixture.json is stale: re-run tools/gen_verify_fixture.py")
                return 1
        print("verify_fixture.json is current")
        return 0
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"wrote {os.path.relpath(args.out, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
