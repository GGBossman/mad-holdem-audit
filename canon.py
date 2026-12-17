#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mad Holdem canonicaliser — the single owner of state -> request bytes (ADR-0001).

Normative inputs: ``docs/BUILD-SPEC.md`` sections 3.1, 4.1, 4.2, 4.3 and ``docs/canon-v6.txt``
(whose exact bytes are ``canonicalizer_version``).  This module never edits the manifest.

Public API (all deterministic, no clock, no locale, no dict-order dependence)::

    keccak256(b)                     -> bytes(32)
    sha256(b)                        -> bytes(32)
    abi_encode((type, value), ...)   -> bytes  (32-byte big-endian words)
    card_to_str(card) / card_from_str(text)
    deck(seed, hand)                 -> [52 ints]
    hole(seed, hand, seat)           -> (c0, c1)
    board(seed, hand)                -> (c0..c4)
    rnd(seed, hand, turn)            -> bytes(32)
    turn_nonce(rnd_bytes, seat)      -> bytes(32)
    public_state_root(ps)            -> bytes(32)
    view_root(seat, c0, c1, psr)     -> bytes(32)
    build_request(...)               -> (request bytes, fields dict)
    parse_request(request)           -> body dict            (strict)
    parse_response(response)         -> (kind, size)         (strict)
    request_hash(request) / response_hash(response)          -> "0x<64 hex>"
    canon_manifest_version(root=".") -> "0x<64 hex>"

Design decisions that the spec leaves to the implementation (kept stable; changing any of them
is a new manifest and a new ``canonicalizer_version``):

1. **Canonical JSON.**  Written here, not delegated to ``json.dumps``.  Object keys are sorted by
   their UTF-8 byte value; separators are ``,`` and ``:`` with nothing else between tokens; the
   document is UTF-8; arrays keep their given order.  v6: string escaping is exactly Go's
   ``encoding/json`` with ``SetEscapeHTML(true)`` — the rule the enclave hashes requests under
   (measured 2026-12-14, ``tools/goencoder``, ``tests/fixtures/encoder_probe.json`` and
   ``encoder1_angle_measurement.json``).  The quote is written as backslash-quote and the
   backslash as a double backslash; U+0008, U+000C, U+000A, U+000D and U+0009 are written as the
   two-character escapes b, f, n, r and t after a backslash; every other code point below U+0020
   as a backslash, "u00", then two LOWERCASE hex digits; the ampersand, less-than and greater-than
   signs as backslash-u0026, backslash-u003c and backslash-u003e; U+2028 and U+2029 as
   backslash-u2028 and backslash-u2029; everything else raw UTF-8 (U+007F included).  v5 wrote
   the three HTML characters raw and the backspace/form-feed as backslash-u00xx, which is why a
   request carrying them hashed differently from what the TEE signed (ENCODER-1).  The
   RESPONSE is not this encoder's business: runner.py hashes it with
   ``json.dumps(ensure_ascii=False)``, which matched the enclave 99/99 live, and v6 does not
   change that.  Lone surrogates are rejected (they are not encodable UTF-8).
2. **Numbers.**  Integers only, except the two probability knobs in ``params``.  ``bool`` is never
   accepted where an integer is required.  ``params.temperature`` and ``params.top_p`` are written
   as plain decimal literals without exponent (``0.7``, ``0.95``, never ``7e-1``), using the
   shortest round-tripping decimal for the IEEE-754 double; a float that is integral keeps its
   ``.0`` so the JSON type stays a number-with-fraction.  Readers accept only that exact spelling:
   the body is re-serialised and compared byte-for-byte, so ``0.70`` or ``1e0`` is rejected.
3. **Header width.**  The construction in BUILD-SPEC 4.1 and canon-v2.txt is ``"MH1|" + seat(2) +
   "|" + card0(2) + card1(2) + "|" + psr(64) + "|" + rnd(64) + "\\n"`` — 4+2+1+4+1+64+1+64+1 =
   **142** bytes.  (An earlier revision of both documents miscounted this as 143; the construction
   is authoritative and the documents have been corrected.  The same miscount said the response
   prefix was 11 bytes when ``"MOVE|" + k + "|" + s + "\\n"`` is **9**.)  ``HEADER_LEN`` and
   ``RESPONSE_PREFIX_LEN`` are derived from one format string each, so the code cannot drift from
   the construction, and ``tests/test_gp03_turn.py`` reads the widths back out of the manifest.
4. **``size`` for fold/check/call.**  The wire character is ``F`` (none); :func:`parse_response`
   returns it as the integer ``15`` (``SIZE_NONE``) because the contract stores ``uint8 size``.
5. **Strict reading.**  :func:`parse_request` rejects unknown *and* missing keys at every level it
   knows (top level, ``params``, ``public_state``, each seat object), rejects duplicate JSON keys,
   non-canonical bytes, and any header/body disagreement.  That strictness is what makes a new
   field (A2) a version bump instead of a silently ignored byte range.

Python 3.11+; keccak comes from pycryptodome when importable and otherwise from the pure-Python
fallback in this file (so the CI gate runs with no third-party packages installed).
"""

from __future__ import annotations

import hashlib as _hashlib
import json as _json
import os as _os
import re as _re
from decimal import Decimal as _Decimal
from functools import lru_cache as _lru_cache

__all__ = [
    "CANON_ID", "HEADER_LEN", "RESPONSE_PREFIX_LEN", "SIZE_NONE", "HEADER_PREFIX",
    "KIND_FOLD", "KIND_CHECK", "KIND_CALL", "KIND_BET", "KIND_RAISE",
    "keccak256", "sha256", "abi_encode",
    "card_to_str", "card_from_str",
    "deck", "hole", "board", "rnd", "turn_nonce",
    "canonical_json", "canonical_json_bytes",
    "public_state_root", "view_root",
    "build_request", "parse_request", "parse_header", "header_bytes",
    "parse_response", "request_hash", "response_hash",
    "canon_manifest_version",
    "KECCAK_BACKEND",
]

# --------------------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------------------

# v4: the request is exactly the wire body the enclave hashes.
#
# v3 put the game facts (seat, table, rnd, view_root, the committed prompt) in the same document
# as the provider fields, on the theory that the enclave signs the body we send. Measured against
# router-api.0g.ai (2026-12-13): the broker drops every non-OpenAI key before the enclave hashes,
# and it rewrites reasoning_effort opaquely, so no v3 body can match the enclave's signed reqHash.
# v4's request is the body the enclave actually sees: model, messages, max_tokens, temperature,
# top_p, stream. The game facts move to the bundle; the chain already anchors turn, seat, kind and
# size, and pp-verify re-renders the messages from public_state plus the committed prompt.
CANON_ID = "mad-holdem/canon/v6"
MANIFEST_RELPATH = ("docs", "canon-v6.txt")

HEADER_PREFIX = b"MH1|"  # legacy: retained so a v2 request is rejected rather than misread
_HEADER_FMT = b"MH1|%02x|%02x%02x|%s|%s\n"
HEADER_LEN = len(_HEADER_FMT % (0, 0, 0, b"0" * 64, b"0" * 64))  # == 142, v2 only

_RESPONSE_FMT = b"MOVE|%s|%s\n"
RESPONSE_PREFIX_LEN = len(_RESPONSE_FMT % (b"0", b"F"))  # == 9

KIND_FOLD, KIND_CHECK, KIND_CALL, KIND_BET, KIND_RAISE = 0, 1, 2, 3, 4
SIZE_THIRD, SIZE_TWO_THIRDS, SIZE_POT, SIZE_ALL_IN, SIZE_NONE = 0, 1, 2, 3, 15

SIZE_CHAR = {0: "0", 1: "1", 2: "2", 3: "3", 15: "F"}
CHAR_SIZE = {"0": 0, "1": 1, "2": 2, "3": 3, "F": 15}

BODY_KEYS = ("max_tokens", "messages", "model", "stream", "temperature", "top_p")
PARAM_KEYS = ("max_tokens", "seed_policy", "temperature", "top_p")
# The provider keys the body carries for itself. These exist because the router requires top-level
# `messages` (measured: a body without it is rejected 400 invalid_value), so the anchored document
# and the POSTed document must be the same object rather than two spellings of one intent.
WIRE_KEYS = ("max_tokens", "messages", "reasoning_effort", "stream", "temperature", "top_p",
             "envelope_version")
MESSAGE_ROLES = ("system", "user", "assistant")
# v2 (CONTRACT-V2-SPEC F.23): a prompt cannot reason about aggression without them. `raise_count`
# and `street_contrib` are street-scoped; `seats[].can_raise` carries the no-reopen rule.
PUBLIC_STATE_KEYS = ("ante", "bb", "board", "button", "hand", "level", "pot", "raise_count",
                     "seats", "street", "street_contrib", "to_call")
SEAT_KEYS = ("can_raise", "chips", "contrib", "folded", "seat", "state", "street_contrib")
SEAT_STATES = ("active", "folded", "all_in", "out")
STREETS = ("preflop", "flop", "turn", "river")
STREET_BOARD_LEN = {"preflop": 0, "flop": 3, "turn": 4, "river": 5}

RANK_CHARS = "23456789TJQKA"   # rank 0 = deuce ... 12 = ace
SUIT_CHARS = "cdhs"            # suit 0 = clubs, 1 = diamonds, 2 = hearts, 3 = spades

_WORD = 32
_UINT_BITS = {"uint8": 8, "uint16": 16, "uint32": 32, "uint64": 64, "uint128": 128, "uint256": 256}

_HEX64_RE = _re.compile(r"0x[0-9a-f]{64}\Z")
_ADDR_RE = _re.compile(r"0x[0-9a-f]{40}\Z")
_HEXPAIR_RE = _re.compile(r"[0-9a-f]{2}\Z")


# --------------------------------------------------------------------------------------------------
# keccak256 / sha256
# --------------------------------------------------------------------------------------------------

try:  # pycryptodome when present (the runner venv); pure fallback keeps the CI gate dependency-free
    from Crypto.Hash import keccak as _crypto_keccak  # type: ignore

    KECCAK_BACKEND = "pycryptodome"
except Exception:  # pragma: no cover - exercised when the package is absent
    _crypto_keccak = None
    KECCAK_BACKEND = "pure-python"

_M64 = (1 << 64) - 1
_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)
# Rotation offsets, rots[x][y] for lane (x, y) stored at index x + 5*y.
_ROTS = ((0, 36, 3, 41, 18), (1, 44, 10, 45, 2), (62, 6, 43, 15, 61),
         (28, 55, 25, 21, 56), (27, 20, 39, 8, 14))


def _keccak_f1600(a):  # a: list of 25 64-bit ints, mutated in place
    """Keccak-f[1600]. Unrolled: this is the only hot loop of the pure-Python backend."""
    for rc in _RC:
        c0 = a[0] ^ a[5] ^ a[10] ^ a[15] ^ a[20]
        c1 = a[1] ^ a[6] ^ a[11] ^ a[16] ^ a[21]
        c2 = a[2] ^ a[7] ^ a[12] ^ a[17] ^ a[22]
        c3 = a[3] ^ a[8] ^ a[13] ^ a[18] ^ a[23]
        c4 = a[4] ^ a[9] ^ a[14] ^ a[19] ^ a[24]
        d0 = c4 ^ (((c1 << 1) | (c1 >> 63)) & _M64)
        d1 = c0 ^ (((c2 << 1) | (c2 >> 63)) & _M64)
        d2 = c1 ^ (((c3 << 1) | (c3 >> 63)) & _M64)
        d3 = c2 ^ (((c4 << 1) | (c4 >> 63)) & _M64)
        d4 = c3 ^ (((c0 << 1) | (c0 >> 63)) & _M64)
        a[0] ^= d0; a[1] ^= d1; a[2] ^= d2; a[3] ^= d3; a[4] ^= d4
        a[5] ^= d0; a[6] ^= d1; a[7] ^= d2; a[8] ^= d3; a[9] ^= d4
        a[10] ^= d0; a[11] ^= d1; a[12] ^= d2; a[13] ^= d3; a[14] ^= d4
        a[15] ^= d0; a[16] ^= d1; a[17] ^= d2; a[18] ^= d3; a[19] ^= d4
        a[20] ^= d0; a[21] ^= d1; a[22] ^= d2; a[23] ^= d3; a[24] ^= d4
        b0 = a[0]
        b16 = (((a[5] << 36) | (a[5] >> 28)) & _M64)
        b7 = (((a[10] << 3) | (a[10] >> 61)) & _M64)
        b23 = (((a[15] << 41) | (a[15] >> 23)) & _M64)
        b14 = (((a[20] << 18) | (a[20] >> 46)) & _M64)
        b10 = (((a[1] << 1) | (a[1] >> 63)) & _M64)
        b1 = (((a[6] << 44) | (a[6] >> 20)) & _M64)
        b17 = (((a[11] << 10) | (a[11] >> 54)) & _M64)
        b8 = (((a[16] << 45) | (a[16] >> 19)) & _M64)
        b24 = (((a[21] << 2) | (a[21] >> 62)) & _M64)
        b20 = (((a[2] << 62) | (a[2] >> 2)) & _M64)
        b11 = (((a[7] << 6) | (a[7] >> 58)) & _M64)
        b2 = (((a[12] << 43) | (a[12] >> 21)) & _M64)
        b18 = (((a[17] << 15) | (a[17] >> 49)) & _M64)
        b9 = (((a[22] << 61) | (a[22] >> 3)) & _M64)
        b5 = (((a[3] << 28) | (a[3] >> 36)) & _M64)
        b21 = (((a[8] << 55) | (a[8] >> 9)) & _M64)
        b12 = (((a[13] << 25) | (a[13] >> 39)) & _M64)
        b3 = (((a[18] << 21) | (a[18] >> 43)) & _M64)
        b19 = (((a[23] << 56) | (a[23] >> 8)) & _M64)
        b15 = (((a[4] << 27) | (a[4] >> 37)) & _M64)
        b6 = (((a[9] << 20) | (a[9] >> 44)) & _M64)
        b22 = (((a[14] << 39) | (a[14] >> 25)) & _M64)
        b13 = (((a[19] << 8) | (a[19] >> 56)) & _M64)
        b4 = (((a[24] << 14) | (a[24] >> 50)) & _M64)
        a[0] = b0 ^ ((~b1) & b2) ^ rc
        a[1] = b1 ^ ((~b2) & b3)
        a[2] = b2 ^ ((~b3) & b4)
        a[3] = b3 ^ ((~b4) & b0)
        a[4] = b4 ^ ((~b0) & b1)
        a[5] = b5 ^ ((~b6) & b7)
        a[6] = b6 ^ ((~b7) & b8)
        a[7] = b7 ^ ((~b8) & b9)
        a[8] = b8 ^ ((~b9) & b5)
        a[9] = b9 ^ ((~b5) & b6)
        a[10] = b10 ^ ((~b11) & b12)
        a[11] = b11 ^ ((~b12) & b13)
        a[12] = b12 ^ ((~b13) & b14)
        a[13] = b13 ^ ((~b14) & b10)
        a[14] = b14 ^ ((~b10) & b11)
        a[15] = b15 ^ ((~b16) & b17)
        a[16] = b16 ^ ((~b17) & b18)
        a[17] = b17 ^ ((~b18) & b19)
        a[18] = b18 ^ ((~b19) & b15)
        a[19] = b19 ^ ((~b15) & b16)
        a[20] = b20 ^ ((~b21) & b22)
        a[21] = b21 ^ ((~b22) & b23)
        a[22] = b22 ^ ((~b23) & b24)
        a[23] = b23 ^ ((~b24) & b20)
        a[24] = b24 ^ ((~b20) & b21)


def _keccak256_py(data: bytes) -> bytes:
    """Keccak-256 (original Keccak padding 0x01, not SHA-3's 0x06), rate 136."""
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    padded.extend(b"\x00" * ((-len(padded)) % rate))
    padded[-1] ^= 0x80
    state = [0] * 25
    for off in range(0, len(padded), rate):
        block = padded[off:off + rate]
        for i in range(rate // 8):
            state[i] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        _keccak_f1600(state)
    return b"".join(state[i].to_bytes(8, "little") for i in range(4))


def _as_bytes(data, what="data") -> bytes:
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    raise TypeError(f"{what} must be bytes, got {type(data).__name__}")


def keccak256(data: bytes) -> bytes:
    """Keccak-256 of ``data``.  rome: 32 bytes."""
    raw = _as_bytes(data)
    if _crypto_keccak is not None:
        h = _crypto_keccak.new(digest_bits=256)
        h.update(raw)
        return h.digest()
    return _keccak256_py(raw)


def sha256(data: bytes) -> bytes:
    """SHA-256 of ``data`` (this is ``reqHash`` / ``respHash``)."""
    return _hashlib.sha256(_as_bytes(data)).digest()


def prompt_hash(text: str) -> bytes:
    """The committed prompt digest: ``keccak256(utf8(prompt))``, 32 bytes.

    This is the form ``PromptTable.register`` takes as ``Commit.promptHash`` and the form a
    verifier must recompute from the revealed prompt. It lives here because canon.py is the sole
    owner of the prompt-hash form (ADR-0001); tools must not hash prompts inline.
    """
    if not isinstance(text, str):
        raise TypeError(f"prompt must be str, got {type(text).__name__}")
    return keccak256(text.encode("utf-8"))


# --------------------------------------------------------------------------------------------------
# abi.encode — 32-byte big-endian words, written by hand (no eth_abi dependency)
# --------------------------------------------------------------------------------------------------

def _uint_word(value, bits: int, what: str) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int, got {type(value).__name__}")
    if value < 0 or value >= (1 << bits):
        raise ValueError(f"{what} = {value} does not fit uint{bits}")
    return value.to_bytes(_WORD, "big")


def _bytes32_word(value, what: str) -> bytes:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if len(raw) != _WORD:
            raise ValueError(f"{what} must be exactly 32 bytes, got {len(raw)}")
        return raw
    raise TypeError(f"{what} must be 32 bytes, got {type(value).__name__}")


def abi_encode(*items) -> bytes:
    """Solidity ``abi.encode`` for the static types this protocol uses.

    Each item is ``(type_name, value)``: ``uint8``/``uint16``/``uint32``/``uint64``/``uint128``/
    ``uint256`` (int value) or ``bytes32`` (32-byte value).  Each becomes one 32-byte word,
    big-endian, left-padded.  Example::

        abi_encode(("uint256", seed), ("uint16", hand))
    """
    out = bytearray()
    for item in items:
        if not (isinstance(item, (tuple, list)) and len(item) == 2):
            raise TypeError(f"abi_encode items must be (type, value) pairs, got {item!r}")
        type_name, value = item
        if not isinstance(type_name, str):
            raise TypeError("abi_encode type must be a string")
        if type_name in _UINT_BITS:
            out += _uint_word(value, _UINT_BITS[type_name], type_name)
        elif type_name == "bytes32":
            out += _bytes32_word(value, "bytes32")
        else:
            raise ValueError(f"abi_encode does not support type {type_name!r}")
    return bytes(out)


# --------------------------------------------------------------------------------------------------
# Cards
# --------------------------------------------------------------------------------------------------

def _check_card(card, what="card") -> int:
    if isinstance(card, bool) or not isinstance(card, int):
        raise TypeError(f"{what} must be an int, got {type(card).__name__}")
    if not 0 <= card <= 51:
        raise ValueError(f"{what} = {card} outside 0..51")
    return card


def card_to_str(card: int) -> str:
    """``0 -> '2c'`` ... ``51 -> 'As'``.  rank = c >> 2, suit = c & 3."""
    c = _check_card(card)
    return RANK_CHARS[c >> 2] + SUIT_CHARS[c & 3]


def card_from_str(text: str) -> int:
    """Inverse of :func:`card_to_str`; exact two characters, uppercase rank, lowercase suit."""
    if not isinstance(text, str):
        raise TypeError(f"card must be a str, got {type(text).__name__}")
    if len(text) != 2:
        raise ValueError(f"card {text!r} must be two characters")
    rank, suit = text[0], text[1]
    if rank not in RANK_CHARS:
        raise ValueError(f"card {text!r}: rank {rank!r} not one of {RANK_CHARS}")
    if suit not in SUIT_CHARS:
        raise ValueError(f"card {text!r}: suit {suit!r} not one of {SUIT_CHARS}")
    return RANK_CHARS.index(rank) * 4 + SUIT_CHARS.index(suit)


# --------------------------------------------------------------------------------------------------
# Deck, hole cards, board, rnd, nonce  (BUILD-SPEC 3.1)
# --------------------------------------------------------------------------------------------------

def _check_seed_hand(seed, hand) -> None:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise TypeError(f"seed must be an int, got {type(seed).__name__}")
    if not 0 <= seed < (1 << 256):
        raise ValueError("seed must fit uint256")
    if isinstance(hand, bool) or not isinstance(hand, int):
        raise TypeError(f"hand must be an int, got {type(hand).__name__}")
    if not 1 <= hand < (1 << 16):
        raise ValueError(f"hand = {hand} must be 1..65535 (1-based)")


def _seed_hand_bytes(seed: int, hand: int) -> bytes:
    return keccak256(abi_encode(("uint256", seed), ("uint16", hand)))


@_lru_cache(maxsize=8192)
def _deck_tuple(seed: int, hand: int) -> tuple:
    """Fisher-Yates exactly as spec 3.1.  Cached; callers always get a fresh list."""
    deck_ = list(range(52))
    seed_hand = _seed_hand_bytes(seed, hand)
    for i in range(51, 0, -1):
        j = int.from_bytes(
            keccak256(abi_encode(("bytes32", seed_hand), ("uint8", i))), "big"
        ) % (i + 1)
        deck_[i], deck_[j] = deck_[j], deck_[i]
    return tuple(deck_)


def deck(seed: int, hand: int) -> list:
    """The 52-card permutation for ``(seed, hand)``; a new list every call."""
    _check_seed_hand(seed, hand)
    return list(_deck_tuple(int(seed), int(hand)))


def hole(seed: int, hand: int, seat: int) -> tuple:
    """``(deck[2s], deck[2s+1])`` — the seat's two cards."""
    if isinstance(seat, bool) or not isinstance(seat, int):
        raise TypeError(f"seat must be an int, got {type(seat).__name__}")
    if not 0 <= seat <= 5:
        raise ValueError(f"seat = {seat} outside 0..5")
    d = deck(seed, hand)
    return (d[2 * seat], d[2 * seat + 1])


def board(seed: int, hand: int) -> tuple:
    """``(deck[12], deck[13], deck[14], deck[15], deck[16])`` — the full five-card board."""
    d = deck(seed, hand)
    return (d[12], d[13], d[14], d[15], d[16])


def rnd(seed: int, hand: int, turn: int) -> bytes:
    """``keccak256(abi.encode(uint256 seed, uint16 hand, uint16 turn))`` — public, pre-committed."""
    _check_seed_hand(seed, hand)
    if isinstance(turn, bool) or not isinstance(turn, int):
        raise TypeError(f"turn must be an int, got {type(turn).__name__}")
    if not 0 <= turn < (1 << 16):
        raise ValueError(f"turn = {turn} must be 0..65535")
    return keccak256(abi_encode(("uint256", seed), ("uint16", hand), ("uint16", turn)))


def turn_nonce(rnd_bytes: bytes, seat: int) -> bytes:
    """``keccak256(abi.encode(bytes32 rnd, uint8 seat))``."""
    rnd_word = _bytes32_word(rnd_bytes, "rnd")
    if isinstance(seat, bool) or not isinstance(seat, int):
        raise TypeError(f"seat must be an int, got {type(seat).__name__}")
    if not 0 <= seat <= 5:
        raise ValueError(f"seat = {seat} outside 0..5")
    return keccak256(b"".join((rnd_word, _uint_word(seat, 8, "seat"))))


# --------------------------------------------------------------------------------------------------
# Canonical JSON (Go encoding/json escaping — see docstring)
# --------------------------------------------------------------------------------------------------

# Go's encoding/json short escapes. v6: \b and \f are two-character escapes (Go 1.22 emits them);
# v5 wrote them as \u0008/\u000c and the enclave's request hash disagreed.
_GO_SHORT_ESCAPES = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
# Go's default SetEscapeHTML(true) escapes these five code points. U+2028/U+2029 are escaped even
# with SetEscapeHTML(false); v6 escapes them always, matching both directions of the reference.
_GO_UNICODE_ESCAPES = {"&": "\\u0026", "<": "\\u003c", ">": "\\u003e",
                       "\u2028": "\\u2028", "\u2029": "\\u2029"}


def _write_string(text: str, out: list) -> None:
    out.append('"')
    for ch in text:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch in _GO_SHORT_ESCAPES:
            out.append(_GO_SHORT_ESCAPES[ch])
        elif code < 0x20:
            out.append("\\u%04x" % code)  # lowercase hex, as Go writes it
        elif ch in _GO_UNICODE_ESCAPES:
            out.append(_GO_UNICODE_ESCAPES[ch])
        elif 0xD800 <= code <= 0xDFFF:
            raise ValueError("lone surrogate in string; not encodable as UTF-8")
        else:
            out.append(ch)
    out.append('"')


def _format_float(value: float) -> str:
    if isinstance(value, bool) or not isinstance(value, float):
        raise TypeError(f"float literal expected, got {type(value).__name__}")
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("NaN/Infinity is not canonical JSON")
    text = repr(value)  # shortest round-tripping decimal, locale-independent
    if "e" in text or "E" in text:
        text = format(_Decimal(text), "f")  # no exponents on the wire
    if "." not in text:  # a float must stay a number-with-fraction, never look like an integer
        text += ".0"
    return text


def _key_bytes(key: str) -> bytes:
    try:
        return key.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"object key {key!r} is not encodable as UTF-8")


def _write_value(value, out: list, where: str) -> None:
    if value is None:
        raise TypeError(f"{where}: null is not allowed in a canonical request")
    if value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        _write_string(value, out)
    elif isinstance(value, int):
        out.append(str(value))
    elif isinstance(value, float):
        out.append(_format_float(value))
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _write_value(item, out, f"{where}[{index}]")
        out.append("]")
    elif isinstance(value, dict):
        out.append("{")
        keys = list(value)
        for key in keys:
            if not isinstance(key, str):
                raise TypeError(f"{where}: object key {key!r} is not a string")
        for index, key in enumerate(sorted(keys, key=_key_bytes)):
            if index:
                out.append(",")
            _write_string(key, out)
            out.append(":")
            _write_value(value[key], out, f"{where}.{key}")
        out.append("}")
    elif isinstance(value, _Decimal):
        # Only the strict reader produces Decimals; they are converted before re-serialisation.
        raise TypeError(f"{where}: unexpected Decimal; convert to int/float first")
    else:
        raise TypeError(f"{where}: unsupported type {type(value).__name__}")


def canonical_json(obj) -> str:
    """Canonical JSON text for ``obj`` (keys sorted by UTF-8 bytes, no insignificant whitespace)."""
    out: list = []
    _write_value(obj, out, "$")
    return "".join(out)


def canonical_json_bytes(obj) -> bytes:
    return canonical_json(obj).encode("utf-8")


# --------------------------------------------------------------------------------------------------
# Roots
# --------------------------------------------------------------------------------------------------

def public_state_root(public_state: dict) -> bytes:
    """``keccak256(canonical_json(public_state))`` — 32 bytes (the header's PSR)."""
    if not isinstance(public_state, dict):
        raise TypeError(f"public_state must be a dict, got {type(public_state).__name__}")
    return keccak256(canonical_json_bytes(public_state))


def view_root(seat: int, c0: int, c1: int, psr: bytes) -> bytes:
    """``keccak256(abi.encode(uint8 seat, uint8 c0, uint8 c1, bytes32 psr))``."""
    if isinstance(seat, bool) or not isinstance(seat, int):
        raise TypeError(f"seat must be an int, got {type(seat).__name__}")
    if not 0 <= seat <= 5:
        raise ValueError(f"seat = {seat} outside 0..5")
    return keccak256(abi_encode(
        ("uint8", seat), ("uint8", _check_card(c0, "c0")), ("uint8", _check_card(c1, "c1")),
        ("bytes32", _bytes32_word(psr, "psr")),
    ))


# --------------------------------------------------------------------------------------------------
# Schema validation (shared by the writer and the strict reader)
# --------------------------------------------------------------------------------------------------

def _check_int(value, where: str, lo=None, hi=None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where}: expected an integer, got {type(value).__name__}")
    if lo is not None and value < lo:
        raise ValueError(f"{where}: {value} < {lo}")
    if hi is not None and value > hi:
        raise ValueError(f"{where}: {value} > {hi}")
    return value


def _check_str(value, where: str, allow_empty=True) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{where}: expected a string, got {type(value).__name__}")
    if not allow_empty and not value:
        raise ValueError(f"{where}: must not be empty")
    return value


def _exact_keys(obj, expected, where: str) -> None:
    if not isinstance(obj, dict):
        raise ValueError(f"{where}: expected an object, got {type(obj).__name__}")
    unknown = sorted(k for k in obj if k not in expected)
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {', '.join(repr(k) for k in unknown)}")
    missing = [k for k in expected if k not in obj]
    if missing:
        raise ValueError(f"{where}: missing key(s) {', '.join(repr(k) for k in missing)}")


def _hex32_field(value, where: str) -> str:
    _check_str(value, where)
    if not _HEX64_RE.match(value):
        raise ValueError(f"{where}: expected '0x' + 64 lowercase hex, got {value!r}")
    return value


def _check_card_text(value, where: str) -> str:
    _check_str(value, where)
    try:
        card_from_str(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}: {exc}")
    return value


def _validate_public_state(ps, hand: int) -> None:
    _exact_keys(ps, PUBLIC_STATE_KEYS, "public_state")
    _check_int(ps["ante"], "public_state.ante", 0)
    _check_int(ps["bb"], "public_state.bb", 1)
    _check_int(ps["button"], "public_state.button", 0, 5)
    _check_int(ps["level"], "public_state.level", 0)
    _check_int(ps["to_call"], "public_state.to_call", 0)
    _check_int(ps["pot"], "public_state.pot", 0)
    _check_int(ps["raise_count"], "public_state.raise_count", 0, 255)
    ps_hand = _check_int(ps["hand"], "public_state.hand", 1)
    if ps_hand != hand:
        raise ValueError(f"public_state.hand {ps_hand} disagrees with request hand {hand}")

    board_cards = ps["board"]
    if not isinstance(board_cards, list):
        raise ValueError(f"public_state.board: expected an array, got {type(board_cards).__name__}")
    if len(board_cards) not in (0, 3, 4, 5):
        raise ValueError(f"public_state.board: {len(board_cards)} cards; must be 0, 3, 4 or 5")
    seen = set()
    for index, text in enumerate(board_cards):
        _check_card_text(text, f"public_state.board[{index}]")
        card = card_from_str(text)
        if card in seen:
            raise ValueError(f"public_state.board[{index}]: duplicate card {text!r}")
        seen.add(card)

    street = _check_str(ps["street"], "public_state.street")
    if street not in STREETS:
        raise ValueError(f"public_state.street: {street!r} not one of {STREETS}")
    if STREET_BOARD_LEN[street] != len(board_cards):
        raise ValueError(
            f"public_state.street {street!r} requires {STREET_BOARD_LEN[street]} board cards, "
            f"got {len(board_cards)}"
        )

    street_contrib = ps["street_contrib"]
    if not isinstance(street_contrib, list):
        raise ValueError(f"public_state.street_contrib: expected an array, got "
                         f"{type(street_contrib).__name__}")
    if len(street_contrib) != 6:
        raise ValueError(f"public_state.street_contrib: {len(street_contrib)} entries; must be six")
    for index, amount in enumerate(street_contrib):
        _check_int(amount, f"public_state.street_contrib[{index}]", 0)

    seats = ps["seats"]
    if not isinstance(seats, list):
        raise ValueError(f"public_state.seats: expected an array, got {type(seats).__name__}")
    if len(seats) != 6:
        raise ValueError(f"public_state.seats: {len(seats)} entries; must be exactly 6")
    for index, seat_obj in enumerate(seats):
        where = f"public_state.seats[{index}]"
        _exact_keys(seat_obj, SEAT_KEYS, where)
        seat_no = _check_int(seat_obj["seat"], f"{where}.seat", 0, 5)
        if seat_no != index:
            raise ValueError(f"{where}.seat is {seat_no}; seats must be listed in seat order")
        _check_int(seat_obj["chips"], f"{where}.chips", 0)
        _check_int(seat_obj["contrib"], f"{where}.contrib", 0)
        _check_int(seat_obj["street_contrib"], f"{where}.street_contrib", 0)
        if not isinstance(seat_obj["can_raise"], bool):
            raise ValueError(f"{where}.can_raise: expected a boolean, got "
                             f"{type(seat_obj['can_raise']).__name__}")
        if not isinstance(seat_obj["folded"], bool):
            raise ValueError(f"{where}.folded: expected a boolean, got {type(seat_obj['folded']).__name__}")
        state = _check_str(seat_obj["state"], f"{where}.state")
        if state not in SEAT_STATES:
            raise ValueError(f"{where}.state: {state!r} not one of {SEAT_STATES}")


def _validate_params(params) -> None:
    _exact_keys(params, PARAM_KEYS, "params")
    _check_int(params["max_tokens"], "params.max_tokens", 1)
    policy = _check_str(params["seed_policy"], "params.seed_policy")
    if policy != "fixed":
        raise ValueError(f"params.seed_policy: {policy!r}; v1 requires 'fixed'")
    for key, hi in (("temperature", 2.0), ("top_p", 1.0)):
        value = params[key]
        # bool is an int; ints are not acceptable here because "1" would not round-trip to "1.0"
        if isinstance(value, bool) or not isinstance(value, float):
            raise ValueError(f"params.{key}: expected a float literal, got {type(value).__name__}")
        if not 0.0 <= value <= hi:
            raise ValueError(f"params.{key}: {value} outside 0..{hi}")
        text = _format_float(value)
        if float(text) != value:  # pragma: no cover - guards the formatter itself
            raise ValueError(f"params.{key}: {value!r} has no exact decimal rendering")


def _validate_wire(body: dict) -> None:
    """v4: the body is the wire, so there is nothing to agree with. It must only be sendable."""
    msgs = body["messages"]
    if not isinstance(msgs, list):
        raise ValueError(f"messages: expected an array, got {type(msgs).__name__}")
    if not msgs:
        raise ValueError("messages: must not be empty (the provider rejects an empty array)")
    for index, msg in enumerate(msgs):
        if not isinstance(msg, dict):
            raise ValueError(f"messages[{index}]: expected an object, got {type(msg).__name__}")
        _exact_keys(msg, ("content", "role"), f"messages[{index}]")
        if msg["role"] not in MESSAGE_ROLES:
            raise ValueError(f"messages[{index}].role: {msg['role']!r} is not one of "
                             f"{list(MESSAGE_ROLES)}")
        _check_str(msg["content"], f"messages[{index}].content")
    if body["stream"] is not False:
        raise ValueError("stream: must be false — a streamed answer is not one the enclave can "
                         "sign as a single response")
    _check_int(body["max_tokens"], "max_tokens", 1)
    for key, hi in (("temperature", 2.0), ("top_p", 1.0)):
        value = body[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key}: expected a number, got {type(value).__name__}")
        if not 0.0 <= float(value) <= hi:
            raise ValueError(f"{key}: {value} outside 0..{hi}")
        if isinstance(value, float) and value.is_integer():
            raise ValueError(f"{key}: {value} must be written as the integer {int(value)} — the "
                             "broker re-marshals in Go and an integral float changes the hash")


def _validate_body(body: dict, psr=None) -> bytes:
    """v4: validate the wire body. Returns the PSR of the public_state the caller passed, when
    one was supplied; the strict reader passes None and gets None back."""
    _exact_keys(body, BODY_KEYS, "request")
    _check_str(body["model"], "request.model", allow_empty=False)
    _validate_wire(body)
    return psr


# --------------------------------------------------------------------------------------------------
# Request: header + canonical JSON body
# --------------------------------------------------------------------------------------------------

def header_bytes(seat: int, c0: int, c1: int, psr: bytes, rnd_bytes: bytes) -> bytes:
    """The fixed-width ASCII header, exactly ``HEADER_LEN`` bytes including the newline."""
    if isinstance(seat, bool) or not isinstance(seat, int) or not 0 <= seat <= 5:
        raise ValueError(f"seat must be an int 0..5, got {seat!r}")
    psr_word = _bytes32_word(psr, "psr").hex().encode("ascii")
    rnd_word = _bytes32_word(rnd_bytes, "rnd").hex().encode("ascii")
    header = _HEADER_FMT % (seat, _check_card(c0, "c0"), _check_card(c1, "c1"), psr_word, rnd_word)
    if len(header) != HEADER_LEN:  # pragma: no cover - guards the format string itself
        raise AssertionError(f"header is {len(header)} bytes, expected {HEADER_LEN}")
    return header


def _normalise_params(params) -> dict:
    if not isinstance(params, dict):
        raise ValueError(f"params: expected an object, got {type(params).__name__}")
    _exact_keys(params, PARAM_KEYS, "params")
    out = dict(params)
    for key in ("temperature", "top_p"):
        value = out[key]
        if isinstance(value, bool):
            raise ValueError(f"params.{key}: expected a number, got bool")
        if isinstance(value, int):
            value = float(value)  # 1 -> 1.0 so the body round-trips as a float literal
        if not isinstance(value, float):
            raise ValueError(f"params.{key}: expected a number, got {type(value).__name__}")
        out[key] = value
    return out


def _go_number(value):
    """How the broker re-marshals a number: an integral float is written as an integer."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def build_request(prompt: str, public_state: dict, seat: int, hole: tuple, model: str,
                  params: dict, seed: int, hand: int, turn: int, table: str,
                  messages=None, reasoning_effort: str = "",
                  envelope_version: str = "envelope-v1"):
    """Build the canonical request for one decision.

    v4 returns ``(request_bytes, fields)`` where ``request_bytes`` is the bare wire body — the
    exact bytes the enclave hashes — and ``fields`` carries BOTH the wire body and the game facts
    (prompt, public_state, seat, cards, rnd, view_root, params). The facts are not in the request
    because the broker drops them; they are published in the bundle, and pp-verify re-renders
    ``messages`` from them.
    """
    if isinstance(seat, bool) or not isinstance(seat, int):
        raise TypeError(f"seat must be an int, got {type(seat).__name__}")
    if not 0 <= seat <= 5:
        raise ValueError(f"seat = {seat} outside 0..5")
    if not isinstance(hole, (tuple, list)) or len(hole) != 2:
        raise ValueError("hole must be a pair (c0, c1)")
    c0, c1 = _check_card(hole[0], "hole[0]"), _check_card(hole[1], "hole[1]")
    if c0 == c1:
        raise ValueError("hole cards must differ")
    if not isinstance(prompt, str):
        raise TypeError(f"prompt must be a str, got {type(prompt).__name__}")
    if not isinstance(model, str):
        raise TypeError(f"model must be a str, got {type(model).__name__}")
    if not isinstance(table, str):
        raise TypeError(f"table must be a str, got {type(table).__name__}")

    rnd_bytes = rnd(seed, hand, turn)
    psr = public_state_root(public_state)
    nonce = turn_nonce(rnd_bytes, seat)
    vroot = view_root(seat, c0, c1, psr)

    body_params = _normalise_params(params)
    if messages is None:
        messages = [{"role": "user", "content": prompt}]
    body = {
        "model": model,
        "messages": list(messages),
        "max_tokens": int(body_params["max_tokens"]),
        "temperature": _go_number(body_params["temperature"]),
        "top_p": _go_number(body_params["top_p"]),
        "stream": False,
    }
    _validate_body(body, psr=psr)
    body_text = canonical_json(body)
    request = body_text.encode("utf-8")

    fields = dict(body)
    fields.update({
        "header": b"",
        "json": body_text,
        "request": request,
        "req_hash": request_hash(request),
        "psr": psr,
        "rnd_bytes": rnd_bytes,
        "card_ids": (c0, c1),
        # Game facts: NOT in the request (the broker would drop them) but in the bundle, so a
        # verifier can re-render the messages and check the committed strategy reached the model.
        "canon": CANON_ID,
        "hand": hand,
        "hole_cards": [card_to_str(c0), card_to_str(c1)],
        "params": body_params,
        "prompt": prompt,
        "public_state": public_state,
        "rnd": "0x" + rnd_bytes.hex(),
        "seat": seat,
        "table": table,
        "turn": turn,
        "turn_nonce": "0x" + nonce.hex(),
        "view_root": "0x" + vroot.hex(),
        "envelope_version": envelope_version,
    })
    return request, fields


def parse_header(header: bytes) -> dict:
    """Parse and validate the fixed header alone (what a contract can see)."""
    raw = _as_bytes(header, "header")
    if len(raw) != HEADER_LEN:
        raise ValueError(f"header is {len(raw)} bytes, expected exactly {HEADER_LEN}")
    if not raw.endswith(b"\n"):
        raise ValueError("header does not end with a newline")
    parts = raw[:-1].split(b"|")
    if len(parts) != 5 or parts[0] != b"MH1":
        raise ValueError(f"header is not 'MH1|seat|cards|psr|rnd': {raw[:24]!r}...")
    seat_text, cards_text, psr_text, rnd_text = parts[1], parts[2], parts[3], parts[4]
    if not _HEXPAIR_RE.match(seat_text.decode("ascii", "replace")):
        raise ValueError(f"header seat {seat_text!r} is not 2 lowercase hex digits")
    if not _re.fullmatch(rb"[0-9a-f]{4}", cards_text):
        raise ValueError(f"header cards {cards_text!r} are not 4 lowercase hex digits")
    if not _re.fullmatch(rb"[0-9a-f]{64}", psr_text):
        raise ValueError("header psr is not 64 lowercase hex digits")
    if not _re.fullmatch(rb"[0-9a-f]{64}", rnd_text):
        raise ValueError("header rnd is not 64 lowercase hex digits")
    seat = int(seat_text, 16)
    c0 = int(cards_text[0:2], 16)
    c1 = int(cards_text[2:4], 16)
    if seat > 5:
        raise ValueError(f"header seat {seat} outside 0..5")
    for name, card in (("card0", c0), ("card1", c1)):
        if card > 51:
            raise ValueError(f"header {name} {card} outside 0..51")
    if c0 == c1:
        raise ValueError("header cards are identical")
    return {
        "seat": seat,
        "cards": (c0, c1),
        "psr": bytes.fromhex(psr_text.decode("ascii")),
        "rnd": bytes.fromhex(rnd_text.decode("ascii")),
    }


def _reject_constant(name: str):
    raise ValueError(f"JSON constant {name!r} is not allowed")


def _pairs_no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _read_body(body_bytes: bytes) -> tuple:
    """Decode, de-duplicate, canonical-check and number-check the body.  Returns (dict, text)."""
    try:
        text = body_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"request body is not valid UTF-8: {exc}")
    try:
        obj = _json.loads(
            text,
            object_pairs_hook=_pairs_no_duplicates,
            parse_float=_Decimal,
            parse_constant=_reject_constant,
        )
    except ValueError as exc:
        if isinstance(exc, _json.JSONDecodeError):
            raise ValueError(f"request body is not valid JSON: {exc}")
        raise ValueError(str(exc))
    if not isinstance(obj, dict):
        raise ValueError("request body must be a JSON object")

    # Floats are permitted in exactly four places, and only in canonical spelling: the two
    # committed params and their two wire copies. The wire copies are not a convenience — the
    # provider body carries temperature/top_p at top level, so the same value appears twice and
    # `_validate_wire` requires them to agree.
    allowed = {("params", "temperature"), ("params", "top_p"),
               ("temperature",), ("top_p",)}
    _convert_decimals(obj, (), allowed)

    if canonical_json(obj) != text:
        raise ValueError("request body is not canonical JSON (re-serialisation differs)")
    return obj, text


def _convert_decimals(value, path: tuple, allowed: set):
    """Replace the two permitted Decimal literals with floats; reject every other float."""
    if isinstance(value, dict):
        for key in list(value):
            if isinstance(value[key], _Decimal):
                if path + (key,) not in allowed:
                    raise ValueError(f"{'.'.join(map(str, path + (key,)))}: floats are not allowed here")
                literal = str(value[key])
                as_float = float(value[key])
                if _format_float(as_float) != literal:
                    raise ValueError(
                        f"{'.'.join(map(str, path + (key,)))}: {literal} is not the canonical "
                        f"decimal rendering {_format_float(as_float)}"
                    )
                value[key] = as_float
            else:
                _convert_decimals(value[key], path + (key,), allowed)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, _Decimal):
                raise ValueError(f"{'.'.join(map(str, path + (index,)))}: floats are not allowed here")
            _convert_decimals(item, path + (index,), allowed)


def parse_request(request: bytes) -> dict:
    """Strictly parse a canonical request; returns the body dict.

    v3: the request is a bare canonical JSON object — exactly the bytes the inference provider
    receives. There is no header to cross-check, because the header's facts are fields of the body
    (seat, hole_cards, rnd, turn_nonce) and psr is recomputed from `public_state` rather than
    carried. A v2 request (``MH1|…``) is rejected here rather than silently misread.

    Rejects: any leading prefix or whitespace, non-UTF-8 or non-JSON, duplicate keys,
    non-canonical bytes, unknown or missing keys at top level / ``params`` / ``public_state`` /
    each seat, floats where integers belong, invalid cards, street/board disagreement, and a wrong
    ``turn_nonce`` or ``view_root``.
    """
    raw = _as_bytes(request, "request")
    if raw[:4] == HEADER_PREFIX:
        raise ValueError(
            "request begins with the v2 header 'MH1|'; this canon is "
            f"{CANON_ID}, where the request is the bare JSON body the provider receives")
    if not raw.lstrip()[:1] == b"{":
        raise ValueError(f"request must be a JSON object, got {raw[:24]!r}")
    obj, _text = _read_body(raw)
    _validate_body(obj)
    return obj


# --------------------------------------------------------------------------------------------------
# Response envelope (BUILD-SPEC 4.3)
# --------------------------------------------------------------------------------------------------

def parse_response(resp: bytes) -> tuple:
    """Parse a provider response into ``(kind, size)``; text after the prefix is ignored.

    The response may be the bare ``MOVE|k|s\\n<freeform>`` text or the provider's response
    document (the shape the enclave signs, respHash over it whole); in the document form the
    MOVE line is read from ``choices[0].message.content``.

    ``kind`` 0 fold, 1 check, 2 call, 3 bet, 4 raise.  ``size`` 0 third, 1 two_thirds, 2 pot,
    3 all_in, ``F`` none (returned as 15).  Fold/check/call require ``F``; bet/raise require 0..3.
    """
    raw = _as_bytes(resp, "response")
    if raw[:1] == b"{":
        import json as _json
        try:
            doc = _json.loads(raw.decode("utf-8"))
            text = doc["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001 — a malformed document is a parse failure
            raise ValueError(f"response is a JSON document but carries no move: {exc}")
        if not isinstance(text, str):
            raise ValueError("response document's message content is not a string")
        raw = text.encode("utf-8")
    if len(raw) < RESPONSE_PREFIX_LEN:
        raise ValueError(
            f"response is {len(raw)} bytes; the prefix 'MOVE|k|s\\n' needs {RESPONSE_PREFIX_LEN}"
        )
    if raw[:5] != b"MOVE|":
        raise ValueError(f"response does not start with b'MOVE|': {raw[:5]!r}")
    if raw[6:7] != b"|":
        raise ValueError(f"response byte 6 must be '|', got {raw[6:7]!r}")
    if raw[8:9] != b"\n":
        raise ValueError(f"response byte 8 must be a newline, got {raw[8:9]!r}")
    kind_char = raw[5:6]
    size_char = raw[7:8]
    if not _re.fullmatch(rb"[0-9a-f]", kind_char):
        raise ValueError(f"response kind {kind_char!r} is not a lowercase hex digit")
    if size_char not in (b"0", b"1", b"2", b"3", b"F"):
        raise ValueError(f"response size {size_char!r} is not one of 0,1,2,3,F")
    kind = int(kind_char, 16)
    if kind > KIND_RAISE:
        raise ValueError(f"response kind {kind} is not 0..4 (5 is the timeout marker, never a move)")
    size = CHAR_SIZE[size_char.decode("ascii")]
    if kind in (KIND_FOLD, KIND_CHECK, KIND_CALL):
        if size != SIZE_NONE:
            names = {KIND_FOLD: "fold", KIND_CHECK: "check", KIND_CALL: "call"}
            raise ValueError(f"response {names[kind]} must carry size F, got {size_char.decode()}")
    else:
        if size == SIZE_NONE:
            name = "bet" if kind == KIND_BET else "raise"
            raise ValueError(f"response {name} must carry a size 0..3, got F")
    return kind, size


# --------------------------------------------------------------------------------------------------
# Hashes and the manifest
# --------------------------------------------------------------------------------------------------

def request_hash(request: bytes) -> str:
    """``reqHash = sha256(the whole request, header included)`` as ``0x`` + 64 lowercase hex."""
    return "0x" + sha256(request).hex()


def response_hash(response: bytes) -> str:
    """``respHash = sha256(the whole response, prefix included)``."""
    return "0x" + sha256(response).hex()


def canon_manifest_version(root: str = ".") -> str:
    """``keccak256(docs/canon-v6.txt)`` as ``0x`` + 64 lowercase hex — the canonicaliser's identity."""
    path = _os.path.join(root, *MANIFEST_RELPATH)
    with open(path, "rb") as handle:
        return "0x" + keccak256(handle.read()).hex()
