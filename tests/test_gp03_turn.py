#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GP-03 — the canonicaliser is pinned to BUILD-SPEC 3.1 / 4.1 / 4.2 / 4.3 and canon-v6.txt.

Run: python3 tests/test_gp03_turn.py      (repo root; no pytest, no network, no third-party deps)

What this proves, independently of canon.py's own claims:

* the committed golden vectors in tests/fixtures/canon_vectors.json are exactly what canon.py
  produces today (one moved byte fails);
* the request bytes are identical in two other processes with different PYTHONHASHSEED values;
* deck derivation is a permutation with the spec's hole/board indices;
* the strict reader accepts what the writer emits and rejects unknown/missing keys, non-canonical
  bytes, floats where integers belong, and every game fact that v4 moved out of the request;
* the response envelope accepts exactly the legal (kind, size) pairs, in both the bare MOVE form
  and the provider's JSON document form;
* canonicalizer_version is keccak256 of docs/canon-v6.txt and matches the recorded pin.
"""

import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402

FIXTURE_PATH = os.path.join(ROOT, "tests", "fixtures", "canon_vectors.json")
MANIFEST_PATH = os.path.join(ROOT, "docs", "canon-v6.txt")
GENERATOR = os.path.join(ROOT, "tools", "gen_canon_vectors.py")

PARAMS_V1 = {"max_tokens": 96, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}

try:  # an independent keccak for the manifest/backend tests; canon falls back when absent
    from Crypto.Hash import keccak as _crypto_keccak

    def ref_keccak(data):
        h = _crypto_keccak.new(digest_bits=256)
        h.update(data)
        return h.digest()
except Exception:  # pragma: no cover - only when pycryptodome is not installed
    ref_keccak = canon.keccak256


def load_fixture():
    with open(FIXTURE_PATH, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def build_from_vector(vector, public_state=None, prompt=None):
    request, fields = canon.build_request(
        prompt=vector["prompt"] if prompt is None else prompt,
        public_state=vector["public_state"] if public_state is None else public_state,
        seat=vector["seat"],
        hole=tuple(vector["hole"]),
        model=vector["model"],
        params=vector["params"],
        seed=vector["seed"],
        hand=vector["hand"],
        turn=vector["turn"],
        table=vector["table"],
    )
    return request, fields


def vector_by_name(fixture, name):
    for vector in fixture["vectors"]:
        if vector["name"] == name:
            return vector
    raise AssertionError(f"no vector named {name!r}")


def body_of(request):
    """canon-v4: the request IS the wire body, so there is no offset and no header to skip."""
    return json.loads(request.decode("utf-8"))


def rewrite_body(request, mutate):
    """Mutate the body and re-serialise it canonically. In v4 this is the whole request."""
    body = body_of(request)
    mutate(body)
    return canon.canonical_json(body).encode("utf-8")


# --------------------------------------------------------------------------------------------------


class TestKeccakAndSha(unittest.TestCase):
    KNOWN = {
        b"": "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
        b"abc": "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45",
        b"testing": "5f16f4c7f149ac4f9510d9cf8cf384038ad348b3bcdc01915f95de12df9d1b02",
    }

    def test_keccak_known_answers(self):
        for data, expected in self.KNOWN.items():
            self.assertEqual(canon.keccak256(data).hex(), expected, data)

    def test_keccak_is_not_sha3_256(self):
        self.assertNotEqual(canon.keccak256(b"abc"), hashlib.sha3_256(b"abc").digest())

    def test_pure_python_backend_matches_pycryptodome(self):
        """The CI gate may run without pycryptodome, so the fallback must be bit-exact."""
        import random
        rng = random.Random(2026)
        lengths = [0, 1, 2, 31, 32, 55, 63, 64, 65, 135, 136, 137, 271, 272, 273, 1000]
        for length in lengths:
            data = bytes(rng.randrange(256) for _ in range(length))
            self.assertEqual(canon._keccak256_py(data), ref_keccak(data), f"length {length}")
        self.assertEqual(canon._keccak256_py(b"").hex(), self.KNOWN[b""])

    def test_sha256_helper(self):
        self.assertEqual(canon.sha256(b"abc"), hashlib.sha256(b"abc").digest())
        self.assertEqual(len(canon.sha256(b"")), 32)

    def test_rejects_non_bytes(self):
        self.assertRaises(TypeError, canon.keccak256, "abc")
        self.assertRaises(TypeError, canon.sha256, None)


class TestAbiAndCards(unittest.TestCase):
    def test_words_are_32_bytes_big_endian(self):
        self.assertEqual(canon.abi_encode(("uint8", 1)), b"\x00" * 31 + b"\x01")
        self.assertEqual(canon.abi_encode(("uint16", 0x1234)), b"\x00" * 30 + b"\x12\x34")
        self.assertEqual(canon.abi_encode(("uint256", 0xFF)), b"\x00" * 31 + b"\xff")
        self.assertEqual(canon.abi_encode(("uint256", 1 << 255))[:1], b"\x80")
        self.assertEqual(len(canon.abi_encode(("uint256", 1))), 32)

    def test_concatenates_in_order(self):
        encoded = canon.abi_encode(("uint16", 1), ("uint8", 2), ("bytes32", b"\x11" * 32))
        self.assertEqual(len(encoded), 96)
        self.assertEqual(encoded[30:32], b"\x00\x01")
        self.assertEqual(encoded[62:64], b"\x00\x02")
        self.assertEqual(encoded[64:], b"\x11" * 32)

    def test_rejections(self):
        self.assertRaises(TypeError, canon.abi_encode, ("uint256", True))
        self.assertRaises(ValueError, canon.abi_encode, ("uint8", 256))
        self.assertRaises(ValueError, canon.abi_encode, ("uint256", -1))
        self.assertRaises(ValueError, canon.abi_encode, ("bytes32", b"\x00" * 31))
        self.assertRaises(ValueError, canon.abi_encode, ("string", "x"))
        self.assertRaises(TypeError, canon.abi_encode, ("uint256", 1, 2))

    def test_card_strings(self):
        self.assertEqual(canon.card_to_str(0), "2c")
        self.assertEqual(canon.card_to_str(1), "2d")
        self.assertEqual(canon.card_to_str(51), "As")
        self.assertEqual(canon.card_to_str(50), "Ah")
        for card in range(52):
            self.assertEqual(canon.card_from_str(canon.card_to_str(card)), card)
        self.assertEqual(len({canon.card_to_str(c) for c in range(52)}), 52)

    def test_bad_cards_rejected(self):
        for bad in ("", "A", "Asx", "1c", "AS", "2C", "Ax", "2x"):
            with self.assertRaises(ValueError, msg=bad):
                canon.card_from_str(bad)
        self.assertRaises(TypeError, canon.card_from_str, 51)
        self.assertRaises(ValueError, canon.card_to_str, 52)
        self.assertRaises(ValueError, canon.card_to_str, -1)
        self.assertRaises(TypeError, canon.card_to_str, True)


class TestDeck(unittest.TestCase):
    # Regression pin for the exact shuffle (sha256 over the 52 bytes).
    DECK_1_1_SHA256 = "7387b5d966194622b9b97bba40eeafab66783802450c9176c35f41c1d5afcd51"

    def test_pinned_permutation(self):
        self.assertEqual(canon.deck(1, 1)[:8], [8, 49, 10, 9, 38, 51, 11, 35])
        self.assertEqual(hashlib.sha256(bytes(canon.deck(1, 1))).hexdigest(), self.DECK_1_1_SHA256)

    def test_is_a_permutation_for_100_seeds_and_hands(self):
        pairs = [((i + 1) * 7919 + 13, (i % 50) + 1) for i in range(100)]
        for seed, hand in pairs:
            cards = canon.deck(seed, hand)
            self.assertEqual(len(cards), 52)
            self.assertEqual(sorted(cards), list(range(52)), (seed, hand))

    def test_different_hands_and_seeds_differ(self):
        self.assertNotEqual(canon.deck(7, 1), canon.deck(7, 2))
        self.assertNotEqual(canon.deck(1, 7), canon.deck(2, 7))
        self.assertNotEqual(canon.deck(1, 1), canon.deck(1, 2))

    def test_hole_and_board_indices_match_the_spec(self):
        for seed, hand in ((1, 1), (7, 7), (45, 45), (2 ** 160 + 7, 3)):
            cards = canon.deck(seed, hand)
            for seat in range(6):
                self.assertEqual(canon.hole(seed, hand, seat),
                                 (cards[2 * seat], cards[2 * seat + 1]), (seed, hand, seat))
            self.assertEqual(canon.board(seed, hand), tuple(cards[12:17]))
            self.assertEqual(len(canon.board(seed, hand)), 5)

    def test_deck_returns_a_fresh_list(self):
        first = canon.deck(3, 4)
        first[0] = -1
        self.assertNotEqual(canon.deck(3, 4)[0], -1)

    def test_bad_arguments(self):
        self.assertRaises(ValueError, canon.deck, 1, 0)
        self.assertRaises(ValueError, canon.deck, -1, 1)
        self.assertRaises(TypeError, canon.deck, 1, True)
        self.assertRaises(ValueError, canon.hole, 1, 1, 6)
        self.assertRaises(TypeError, canon.hole, 1, 1, "2")


class TestRndAndRoots(unittest.TestCase):
    def test_rnd_is_the_documented_hash(self):
        seed, hand, turn = 0xC0FFEE, 7, 14
        expected = canon.keccak256(
            canon.abi_encode(("uint256", seed), ("uint16", hand), ("uint16", turn))
        )
        self.assertEqual(canon.rnd(seed, hand, turn), expected)
        self.assertNotEqual(canon.rnd(seed, hand, 14), canon.rnd(seed, hand, 15))

    def test_turn_nonce_is_abi_encode_rnd_uint8_seat(self):
        rnd_bytes = canon.rnd(1, 1, 1)
        self.assertEqual(
            canon.turn_nonce(rnd_bytes, 0),
            canon.keccak256(canon.abi_encode(("bytes32", rnd_bytes), ("uint8", 0))),
        )
        self.assertEqual(canon.turn_nonce(rnd_bytes, 0).hex(),
                         "3a2d6e7afde7f35ad80f853b994d4ddb617f4f9c36555be40615d216b14588ed")

    def test_view_root_is_abi_encode_seat_cards_psr(self):
        psr = bytes(range(32))
        expected = canon.keccak256(
            canon.abi_encode(("uint8", 3), ("uint8", 10), ("uint8", 11), ("bytes32", psr))
        )
        self.assertEqual(canon.view_root(3, 10, 11, psr), expected)

    def test_public_state_root_is_keccak_of_canonical_json(self):
        ps = {"bb": 20, "ante": 0, "board": [], "button": 0, "hand": 1, "level": 0, "pot": 0,
              "raise_count": 0,
              "seats": [{"can_raise": True, "chips": 1, "contrib": 0, "folded": False, "seat": i,
                         "state": "active", "street_contrib": 0}
                        for i in range(6)],
              "street": "preflop", "street_contrib": [0] * 6, "to_call": 0}
        expected = canon.keccak256(canon.canonical_json(ps).encode("utf-8"))
        self.assertEqual(canon.public_state_root(ps), expected)
        self.assertEqual(canon.public_state_root(ps), canon.public_state_root(dict(reversed(list(ps.items())))))


class TestCanonicalJson(unittest.TestCase):
    def test_keys_sorted_by_byte_value(self):
        self.assertEqual(canon.canonical_json({"b": 1, "a": 2}),
                         '{"a":2,"b":1}')
        self.assertEqual(canon.canonical_json({"z": 1, "a": 2, "A": 3}),
                         '{"A":3,"a":2,"z":1}')

    def test_no_whitespace_and_v1_params_bytes(self):
        self.assertEqual(canon.canonical_json(PARAMS_V1),
                         '{"max_tokens":96,"seed_policy":"fixed","temperature":0.7,"top_p":0.95}')
        self.assertEqual(canon.canonical_json_bytes(PARAMS_V1),
                         b'{"max_tokens":96,"seed_policy":"fixed","temperature":0.7,"top_p":0.95}')

    def test_float_policy(self):
        self.assertEqual(canon.canonical_json({"t": 1.0}), '{"t":1.0}')
        self.assertEqual(canon.canonical_json({"t": 0.7}), '{"t":0.7}')
        self.assertEqual(canon.canonical_json({"t": 0.95}), '{"t":0.95}')
        self.assertEqual(canon.canonical_json({"t": 1e-7}), '{"t":0.0000001}')
        self.assertEqual(canon.canonical_json({"t": 1e16}), '{"t":10000000000000000.0}')
        self.assertRaises(ValueError, canon.canonical_json, {"t": float("nan")})
        self.assertRaises(ValueError, canon.canonical_json, {"t": float("inf")})

    def test_minimal_escaping_matches_go_encoding_json(self):
        # Go's encoding/json (which the broker re-marshals with) writes newline, CR and tab as
        # their two-character escapes and every other control char as low-case \u00xx.
        text = '"\\\n\r\t\x01é'
        self.assertEqual(canon.canonical_json({"k": text}),
                         r'{"k":"\"\\\n\r\t\u0001é"}')
        # no escapes for plain ASCII, slashes or non-ASCII
        self.assertEqual(canon.canonical_json({"k": "é♠"}), '{"k":"é♠"}')
        self.assertEqual(canon.canonical_json({"k": "a/b"}), '{"k":"a/b"}')
        # and it agrees with Python's json, which uses the same escapes
        self.assertEqual(canon.canonical_json({"k": text}),
                         json.dumps({"k": text}, ensure_ascii=False, separators=(",", ":")))

    def test_json_types(self):
        self.assertEqual(canon.canonical_json({"a": True, "b": False}), '{"a":true,"b":false}')
        self.assertEqual(canon.canonical_json([1, [2, 3], "x"]), '[1,[2,3],"x"]')
        self.assertRaises(TypeError, canon.canonical_json, {"a": None})
        self.assertRaises(TypeError, canon.canonical_json, {1: "x"})
        self.assertRaises(TypeError, canon.canonical_json, {"a": object()})

    def test_bool_serialises_as_a_boolean_not_an_integer(self):
        # public_state.seats[].folded is a real boolean; integers stay integers.
        self.assertEqual(canon.canonical_json({"folded": True, "chips": 1}),
                         '{"chips":1,"folded":true}')

    def test_matches_json_round_trip_for_plain_documents(self):
        doc = {"b": [1, 2, {"d": "x", "c": 3}], "a": {"é": "ü"}}
        text = canon.canonical_json(doc)
        self.assertEqual(json.loads(text), doc)
        self.assertEqual(json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
                         text)


class TestHeaderWidths(unittest.TestCase):
    def test_legacy_header_width_is_still_the_construction(self):
        """v2's header is retired, but HEADER_LEN survives so a v2 request is detected."""
        self.assertEqual(canon.HEADER_LEN, 4 + 2 + 1 + 4 + 1 + 64 + 1 + 64 + 1)
        self.assertEqual(canon.HEADER_LEN, 142)
        self.assertEqual(len(b"MH1|00|0000|" + b"0" * 64 + b"|" + b"0" * 64 + b"\n"), 142)

    def test_response_prefix_is_the_construction(self):
        """MOVE|k|s plus newline; the prefix width the manifest states must match."""
        self.assertEqual(canon.RESPONSE_PREFIX_LEN, len(b"MOVE|0|F\n"))
        self.assertEqual(canon.RESPONSE_PREFIX_LEN, 9)

    def test_manifest_states_the_widths_the_code_uses(self):
        """Read the numbers out of the manifest, not out of a copy of them (like GP-10's table)."""
        with open(MANIFEST_PATH, encoding="utf-8") as handle:
            text = handle.read()
        response = re.search(r"begins with exactly (\d+) bytes", text)
        self.assertIsNotNone(response, "the manifest no longer states the response prefix width")
        assert response is not None  # narrows for type checkers
        self.assertEqual(int(response.group(1)), canon.RESPONSE_PREFIX_LEN)
        # v4 has no request header, so the manifest must not state a header width as current:
        # an old reader would otherwise believe a 142-byte prefix still exists.
        self.assertIsNone(re.search(r"header is exactly (\d+) bytes", text),
                          "canon-v6.txt still states a header width")

    def test_header_field_layout(self):
        hdr = canon.parse_header(b"MH1|02|0a0b|" + b"11" * 32 + b"|" + b"22" * 32 + b"\n")
        self.assertEqual(hdr["seat"], 2)
        self.assertEqual(hdr["cards"], (10, 11))
        self.assertEqual(hdr["psr"], b"\x11" * 32)
        self.assertEqual(hdr["rnd"], b"\x22" * 32)
        self.assertRaises(ValueError, canon.parse_header, b"MH1|02|0a0b|" + b"11" * 32 + b"|" + b"22" * 32 + b"\n" + b"x")
        self.assertRaises(ValueError, canon.parse_header, b"mh1|02|0a0b|" + b"11" * 32 + b"|" + b"22" * 32 + b"\n")
        self.assertRaises(ValueError, canon.parse_header, b"MH1|02|0A0B|" + b"11" * 32 + b"|" + b"22" * 32 + b"\n")


class TestVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load_fixture()

    def test_coverage_is_what_the_brief_asked_for(self):
        vectors = self.fixture["vectors"]
        self.assertGreaterEqual(len(vectors), 12)
        self.assertEqual({v["hand"] for v in vectors}, {1, 7, 45})
        self.assertEqual({v["seat"] for v in vectors}, set(range(6)))
        self.assertEqual({len(v["public_state"]["board"]) for v in vectors}, {0, 3, 4, 5})
        self.assertEqual({v["public_state"]["street"] for v in vectors},
                         {"preflop", "flop", "turn", "river"})
        prompts = [v["prompt"] for v in vectors]
        self.assertTrue(any('"' in p for p in prompts))
        self.assertTrue(any("\\" in p for p in prompts))
        self.assertTrue(any("\n" in p for p in prompts))
        self.assertTrue(any(any(ord(ch) > 127 for ch in p) for p in prompts))
        self.assertTrue(any("\x01" in p for p in prompts))

    def test_each_vector_reproduces_byte_for_byte(self):
        for vector in self.fixture["vectors"]:
            with self.subTest(vector=vector["name"]):
                request, fields = build_from_vector(vector)
                self.assertEqual(request.hex(), vector["request"])
                self.assertEqual(canon.request_hash(request), vector["request_sha256"])
                self.assertEqual(hashlib.sha256(request).hexdigest(), vector["request_sha256"][2:])
                self.assertEqual(len(request), vector["request_len"])
                self.assertEqual(fields["header"].decode("ascii"), vector["header"])
                self.assertEqual("0x" + fields["psr"].hex(), vector["psr"])
                self.assertEqual("0x" + fields["rnd_bytes"].hex(), vector["rnd"])
                self.assertEqual(fields["turn_nonce"], vector["turn_nonce"])
                self.assertEqual(fields["view_root"], vector["view_root"])
                self.assertEqual(fields["hole_cards"], vector["hole_cards"])

    def test_each_vector_parses_back_to_its_body(self):
        for vector in self.fixture["vectors"]:
            with self.subTest(vector=vector["name"]):
                request, fields = build_from_vector(vector)
                body = canon.parse_request(request)
                # v4: the body is exactly the six wire keys. Compare against the vector's own
                # declared inputs; the game facts must be in `fields`, never in `body`.
                self.assertEqual(set(body), set(canon.BODY_KEYS))
                self.assertEqual(body["model"], vector["model"])
                self.assertEqual(body["messages"], [{"role": "user", "content": vector["prompt"]}])
                self.assertEqual(body["max_tokens"], vector["params"]["max_tokens"])
                self.assertEqual(body["stream"], False)
                for key in ("temperature", "top_p"):
                    committed = vector["params"][key]
                    expected = int(committed) if float(committed).is_integer() else committed
                    self.assertEqual(body[key], expected, key)
                for key in ("canon", "hand", "hole_cards", "params", "prompt", "public_state",
                            "rnd", "seat", "table", "turn", "turn_nonce", "view_root"):
                    self.assertNotIn(key, body, f"vector {vector['name']} leaks {key} onto the wire")
                # And every fact is still published in fields for pp-verify.
                self.assertEqual(fields["canon"], canon.CANON_ID)
                self.assertEqual(fields["seat"], vector["seat"])
                self.assertEqual(fields["turn"], vector["turn"])
                self.assertEqual(fields["hole_cards"], vector["hole_cards"])
                self.assertEqual(fields["params"], vector["params"])
                self.assertEqual(canon.canonical_json(body).encode("utf-8"), request)

    def test_every_request_is_a_bare_json_document(self):
        """v4: no header. The vector field survives, empty, so a stale one is visible not silent."""
        for vector in self.fixture["vectors"]:
            request = bytes.fromhex(vector["request"])
            self.assertEqual(request[:1], b"{", vector["name"])
            self.assertFalse(request.startswith(b"MH1|"), vector["name"])
            self.assertEqual(vector["header"], "", vector["name"])
            self.assertEqual(len(request), vector["request_len"], vector["name"])
            # The request re-serialises to itself: it IS the canonical body, with nothing skipped.
            self.assertEqual(canon.canonical_json(json.loads(request)).encode("utf-8"), request)


class TestRequestBuildAndParse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load_fixture()
        cls.vector = vector_by_name(cls.fixture, "h45_s2_t6_flop")
        cls.request, cls.fields = build_from_vector(cls.vector)

    def test_round_trip(self):
        body = canon.parse_request(self.request)
        # v4: the body is the wire and nothing else; the facts ride in fields.
        self.assertEqual(set(body), set(canon.BODY_KEYS))
        self.assertNotIn("header", body)
        self.assertEqual(self.fields["seat"], self.vector["seat"])
        self.assertEqual(self.fields["hole_cards"], self.vector["hole_cards"])
        self.assertEqual(self.fields["params"], PARAMS_V1)
        self.assertIsInstance(self.fields["params"]["temperature"], float)
        self.assertEqual(body["messages"], [{"role": "user", "content": self.vector["prompt"]}])

    def test_dict_order_does_not_matter(self):
        ps = self.vector["public_state"]
        reversed_ps = {key: ps[key] for key in reversed(list(ps))}
        reversed_ps["seats"] = [dict(reversed(list(seat.items()))) for seat in ps["seats"]]
        request, _ = build_from_vector(self.vector, public_state=reversed_ps)
        self.assertEqual(request, self.request)

    def test_int_temperature_is_normalised_to_an_integer_on_the_wire(self):
        """Go prints an integral float as an integer; the commitment keeps its float form."""
        params = dict(PARAMS_V1, temperature=1, top_p=1)
        request, fields = canon.build_request(
            self.vector["prompt"], self.vector["public_state"], self.vector["seat"],
            tuple(self.vector["hole"]), self.vector["model"], params,
            self.vector["seed"], self.vector["hand"], self.vector["turn"], self.vector["table"])
        self.assertIn(b'"temperature":1,', request)
        self.assertIn(b'"top_p":1}', request)
        self.assertNotIn(b"1.0", request)
        body = canon.parse_request(request)
        self.assertEqual((body["temperature"], body["top_p"]), (1, 1))
        self.assertIsInstance(body["temperature"], int)
        self.assertEqual(fields["params"]["temperature"], 1.0)
        self.assertIsInstance(fields["params"]["temperature"], float)

    def test_same_inputs_same_bytes(self):
        first, _ = build_from_vector(self.vector)
        second, _ = build_from_vector(self.vector)
        self.assertEqual(first, second)

    def test_inputs_are_not_mutated(self):
        import copy
        public_state = copy.deepcopy(self.vector["public_state"])
        params = dict(PARAMS_V1)
        snapshot_state = copy.deepcopy(public_state)
        snapshot_params = dict(params)
        canon.build_request(self.vector["prompt"], public_state, self.vector["seat"],
                            tuple(self.vector["hole"]), self.vector["model"], params,
                            self.vector["seed"], self.vector["hand"], self.vector["turn"],
                            self.vector["table"])
        self.assertEqual(public_state, snapshot_state)
        self.assertEqual(params, snapshot_params)

    def test_fields_dict_matches_the_body(self):
        for key in canon.BODY_KEYS:
            self.assertEqual(self.fields[key], canon.parse_request(self.request)[key])
        self.assertEqual(self.fields["request"], self.request)
        # v4: no header. The empty value is retained only so callers reading it do not crash.
        self.assertEqual(self.fields["header"], b"")

    def test_request_is_the_json_body_with_no_header(self):
        """v4: the request is exactly the wire body, which is what the enclave hashes and signs."""
        self.assertEqual(self.request[:1], b"{")
        self.assertEqual(self.request, self.fields["json"].encode("utf-8"))
        self.assertEqual(canon.request_hash(self.request),
                         "0x" + hashlib.sha256(self.request).hexdigest())

    def test_parse_request_type_errors(self):
        self.assertRaises(TypeError, canon.parse_request, "not bytes")
        self.assertRaises(ValueError, canon.parse_request, b"")
        self.assertRaises(ValueError, canon.parse_request, self.request[:50])

    def test_writer_never_emits_what_the_reader_rejects(self):
        # bad inputs fail at build time, not at verification time
        self.assertRaises(ValueError, canon.build_request, "p", self.vector["public_state"], 6,
                          (0, 1), "m", PARAMS_V1, 1, 1, 1, "0x" + "ab" * 20)
        self.assertRaises(ValueError, canon.build_request, "p", self.vector["public_state"], 0,
                          (0, 0), "m", PARAMS_V1, 1, 1, 1, "0x" + "ab" * 20)
        # params is the published commitment: its key set is still exact and its knobs numeric.
        self.assertRaises(ValueError, canon.build_request, "p", self.vector["public_state"], 0,
                          (0, 1), "m", dict(PARAMS_V1, top_k=40), 1, 1, 1, "0x" + "ab" * 20)
        self.assertRaises(ValueError, canon.build_request, "p", self.vector["public_state"], 0,
                          (0, 1), "m", {k: v for k, v in PARAMS_V1.items() if k != "top_p"},
                          1, 1, 1, "0x" + "ab" * 20)
        self.assertRaises(ValueError, canon.build_request, "p", self.vector["public_state"], 0,
                          (0, 1), "m", dict(PARAMS_V1, temperature="0.7"), 1, 1, 1,
                          "0x" + "ab" * 20)
        self.assertRaises(ValueError, canon.build_request, "p", self.vector["public_state"], 0,
                          (0, 1), "", PARAMS_V1, 1, 1, 1, "0x" + "ab" * 20)


class TestRequestRejections(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load_fixture()
        cls.vector = vector_by_name(cls.fixture, "h7_s1_t9_turn")
        cls.request, _ = build_from_vector(cls.vector)

    def assert_rejects(self, request, pattern):
        with self.assertRaises(ValueError) as ctx:
            canon.parse_request(request)
        self.assertRegex(str(ctx.exception), pattern)

    def test_unknown_top_level_key(self):
        def mutate(body):
            body["extra"] = 1
        self.assert_rejects(rewrite_body(self.request, mutate), r"unknown key.*'extra'")

    def test_missing_top_level_key(self):
        def mutate(body):
            del body["messages"]
        self.assert_rejects(rewrite_body(self.request, mutate), r"missing key.*'messages'")

    def test_a_game_fact_in_the_request_is_refused(self):
        """v4: the broker drops these keys, so the body may not carry them at all."""
        for key, value in (("public_state", self.vector["public_state"]),
                           ("params", self.vector["params"]), ("seat", 1),
                           ("prompt", "x"), ("canon", canon.CANON_ID),
                           ("envelope_version", "envelope-v1"), ("reasoning_effort", "low")):
            with self.subTest(key=key):
                self.assert_rejects(rewrite_body(self.request, lambda b, k=key, v=value: b.__setitem__(k, v)),
                                    r"unknown key.*'%s'" % key)

    def test_a_v3_document_is_refused_not_partly_read(self):
        """The whole v3 shape (facts + wire) must fail; accepting it would anchor dropped keys."""
        def to_v3(body):
            body.update({"canon": "mad-holdem/canon/v3", "hand": 7, "hole_cards": ["2c", "3d"],
                         "params": self.vector["params"], "prompt": "x",
                         "public_state": self.vector["public_state"], "rnd": "0x" + "00" * 32,
                         "seat": 1, "table": self.vector["table"], "turn": 9,
                         "turn_nonce": "0x" + "00" * 32, "view_root": "0x" + "00" * 32,
                         "envelope_version": "envelope-v1", "reasoning_effort": "low"})
        self.assert_rejects(rewrite_body(self.request, to_v3), r"unknown key")

    def test_missing_provider_field(self):
        def mutate(body):
            del body["max_tokens"]
        self.assert_rejects(rewrite_body(self.request, mutate), r"missing key.*'max_tokens'")

    def test_an_empty_model_is_refused(self):
        def mutate(body):
            body["model"] = ""
        self.assert_rejects(rewrite_body(self.request, mutate), r"model: must not be empty")

    def test_a_message_needs_content_and_no_extra_field(self):
        def drop_content(body):
            del body["messages"][0]["content"]
        self.assert_rejects(rewrite_body(self.request, drop_content),
                            r"messages\[0\]: missing key.*'content'")

        def add_name(body):
            body["messages"][0]["name"] = "x"
        self.assert_rejects(rewrite_body(self.request, add_name),
                            r"messages\[0\]: unknown key.*'name'")

    def test_an_unknown_message_role_is_refused(self):
        def mutate(body):
            body["messages"][0]["role"] = "tool"
        self.assert_rejects(rewrite_body(self.request, mutate), r"role.*not one of")

    def test_messages_may_not_be_empty(self):
        def mutate(body):
            body["messages"] = []
        self.assert_rejects(rewrite_body(self.request, mutate), r"must not be empty")

    def test_a_v2_header_is_refused_not_misread(self):
        """The old form must fail loudly. Silently accepting it would anchor unverifiable bytes."""
        legacy = (b"MH1|03|0001|" + b"0" * 64 + b"|" + b"0" * 64 + b"\n") + self.request
        self.assert_rejects(legacy, r"v2 header")

    def test_duplicate_json_key(self):
        body = self.request.decode("utf-8")
        duplicated = '{"model":%s,' % json.dumps(body_of(self.request)["model"]) + body[1:]
        self.assert_rejects(duplicated.encode("utf-8"), r"duplicate JSON key 'model'")

    def test_non_canonical_whitespace(self):
        body = self.request.decode("utf-8")
        self.assertIn('"stream":false', body)
        mutated = body.replace('"stream":false', '"stream": false', 1)
        self.assert_rejects(mutated.encode("utf-8"), r"not canonical JSON")

    def test_non_canonical_float_spelling(self):
        body = self.request.decode("utf-8")
        mutated = body.replace('"temperature":0.7', '"temperature":0.70', 1)
        self.assertIn("0.70", mutated)
        self.assert_rejects(mutated.encode("utf-8"),
                            r"0.70.*not the canonical|not canonical JSON")

    def test_float_where_an_integer_belongs(self):
        def mutate(body):
            body["max_tokens"] = 96.0
        self.assert_rejects(rewrite_body(self.request, mutate), r"floats are not allowed")

    def test_max_tokens_must_be_positive(self):
        def mutate(body):
            body["max_tokens"] = 0
        self.assert_rejects(rewrite_body(self.request, mutate), r"max_tokens: 0 < 1")

    def test_an_integral_float_on_the_wire_is_refused(self):
        """Go would re-marshal 1.0 as 1, so the hash would not be the one the enclave signs."""
        def mutate(body):
            body["temperature"] = 1.0
        self.assert_rejects(rewrite_body(self.request, mutate), r"must be written as the integer 1")

    def test_bool_where_int_expected(self):
        def mutate(body):
            body["max_tokens"] = True
        self.assert_rejects(rewrite_body(self.request, mutate), r"expected an integer")


class TestResponse(unittest.TestCase):
    LEGAL = ([(kind, "F") for kind in (0, 1, 2)]
             + [(kind, size) for kind in (3, 4) for size in "0123"])

    def test_accepts_every_legal_pair(self):
        self.assertEqual(len(self.LEGAL), 11)
        for kind, size in self.LEGAL:
            response = f"MOVE|{kind}|{size}\n".encode() + b"free text, never parsed"
            parsed = canon.parse_response(response)
            expected_size = canon.SIZE_NONE if size == "F" else int(size)
            self.assertEqual(parsed, (kind, expected_size), response)

    def test_text_after_the_prefix_is_ignored(self):
        self.assertEqual(canon.parse_response(b"MOVE|3|2\nraise two thirds please"), (3, 2))
        self.assertEqual(canon.parse_response(b"MOVE|0|F\n"), (0, 15))
        self.assertEqual(canon.parse_response(b"MOVE|4|3\n\xff\xfe binary junk"), (4, 3))

    def test_rejections(self):
        cases = {
            b"": r"needs 9|prefix",
            b"MOVE": r"needs 9|prefix",
            b"MOVE|0|": r"needs 9|prefix",
            b"FOLD|0|F\n": r"does not start with",
            b"MOVE|5|F\n": r"kind 5",
            b"MOVE|3|F\n": r"bet must carry a size",
            b"MOVE|4|F\n": r"raise must carry a size",
            b"MOVE|2|2\n": r"call must carry size F",
            b"MOVE|1|1\n": r"check must carry size F",
            b"MOVE|0|0\n": r"fold must carry size F",
            b"MOVE|x|F\n": r"not a lowercase hex digit",
            b"MOVE|A|F\n": r"not a lowercase hex digit",
            b"MOVE|0|G\n": r"size .* not one of",
            b"MOVE|0| \n": r"size .* not one of",
            b"MOVE|0F\nX": r"byte 6 must be",
        }
        for response, pattern in cases.items():
            with self.subTest(response=response):
                with self.assertRaises(ValueError) as ctx:
                    canon.parse_response(response)
                self.assertRegex(str(ctx.exception), pattern)

    def test_the_provider_document_form_is_read_from_choices_content(self):
        """The enclave signs the provider's JSON document; the MOVE line is inside it."""
        document = {
            "id": "chatcmpl-1",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "MOVE|4|2\npot-sized raise"}}],
            "usage": {"prompt_tokens": 1},
        }
        raw = json.dumps(document, ensure_ascii=False).encode("utf-8")
        self.assertEqual(canon.parse_response(raw), (4, 2))
        document["choices"][0]["message"]["content"] = "MOVE|0|F\n"
        self.assertEqual(canon.parse_response(json.dumps(document).encode()), (0, 15))

    def test_a_document_without_a_move_is_refused(self):
        for document in ({"choices": []}, {"choices": [{"message": {}}]}, {"id": "x"}):
            with self.subTest(document=document):
                with self.assertRaises(ValueError):
                    canon.parse_response(json.dumps(document).encode("utf-8"))

    def test_hashes(self):
        response = b"MOVE|3|1\nshove"
        self.assertEqual(canon.response_hash(response), "0x" + hashlib.sha256(response).hexdigest())
        self.assertRaises(TypeError, canon.parse_response, "MOVE|0|F\n")


class TestManifest(unittest.TestCase):
    def test_version_is_keccak_of_the_manifest_bytes(self):
        with open(MANIFEST_PATH, "rb") as handle:
            raw = handle.read()
        # hashed exactly as stored: no newline translation, no re-encoding
        self.assertEqual(canon.canon_manifest_version(ROOT), "0x" + ref_keccak(raw).hex())
        self.assertEqual(canon.canon_manifest_version(ROOT), "0x" + canon.keccak256(raw).hex())

    def test_version_matches_the_committed_pin(self):
        fixture = load_fixture()
        self.assertEqual(canon.canon_manifest_version(ROOT), fixture["canon_version"])
        self.assertRegex(fixture["canon_version"], r"^0x[0-9a-f]{64}$")

    def test_version_is_stable_across_calls(self):
        self.assertEqual(canon.canon_manifest_version(ROOT), canon.canon_manifest_version(ROOT))

    def test_manifest_is_not_sha3(self):
        with open(MANIFEST_PATH, "rb") as handle:
            raw = handle.read()
        self.assertNotEqual(canon.keccak256(raw), hashlib.sha3_256(raw).digest())


CHILD_SCRIPT = r"""
import hashlib, json, sys
import canon
with open(sys.argv[1], encoding="utf-8") as handle:
    fixture = json.load(handle)
vector = [v for v in fixture["vectors"] if v["name"] == sys.argv[2]][0]
ps = vector["public_state"]
# insert keys in reverse order: the bytes must not depend on dict order
ps = {key: ps[key] for key in reversed(list(ps))}
request, _ = canon.build_request(
    vector["prompt"], ps, vector["seat"], tuple(vector["hole"]), vector["model"],
    vector["params"], vector["seed"], vector["hand"], vector["turn"], vector["table"])
print(hashlib.sha256(request).hexdigest())
print(canon.KECCAK_BACKEND)
"""


class TestCrossProcessDeterminism(unittest.TestCase):
    def test_same_bytes_under_two_hash_seeds_and_locales(self):
        fixture = load_fixture()
        name = "h45_s3_t44_turn"  # the tricky prompt, temperature 1.0
        vector = vector_by_name(fixture, name)
        in_process, _ = build_from_vector(vector)
        expected = hashlib.sha256(in_process).hexdigest()

        results = []
        for hash_seed, locale in (("0", "C"), ("1", "C.UTF-8")):
            env = dict(os.environ)
            env["PYTHONHASHSEED"] = hash_seed
            env["LC_ALL"] = locale
            env["LANG"] = locale
            proc = subprocess.run(
                [sys.executable, "-c", CHILD_SCRIPT, FIXTURE_PATH, name],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            digest, _backend = proc.stdout.split()
            results.append(digest)

        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], expected)


class TestFixtureIntegrity(unittest.TestCase):
    """The committed fixture is data, not a claim: check it describes the current canon.

    The generator (tools/gen_canon_vectors.py) still asserts a v3 fact at its own line ~166
    (`parse_request(request)["view_root"]`), so it cannot be invoked here until the tooling lane
    updates it. The byte-for-byte proof lives in TestVectors, which rebuilds every request from
    the vector's inputs; this class checks the fixture's own metadata and self-consistency.
    """

    def test_fixture_is_for_the_current_canon(self):
        fixture = load_fixture()
        self.assertEqual(fixture["canon"], canon.CANON_ID)
        self.assertRegex(fixture["canon_version"], r"^0x[0-9a-f]{64}$")

    def test_fixture_vectors_are_wire_bodies_only(self):
        for vector in load_fixture()["vectors"]:
            request = bytes.fromhex(vector["request"])
            body = json.loads(request)
            self.assertEqual(set(body), set(canon.BODY_KEYS), vector["name"])
            self.assertEqual(vector["header"], "", vector["name"])

    def test_fixture_hashes_describe_their_own_bytes(self):
        for vector in load_fixture()["vectors"]:
            request = bytes.fromhex(vector["request"])
            self.assertEqual(len(request), vector["request_len"], vector["name"])
            self.assertEqual("0x" + hashlib.sha256(request).hexdigest(),
                             vector["request_sha256"], vector["name"])

    def test_fixture_records_the_current_widths(self):
        fixture = load_fixture()
        self.assertEqual(fixture["header_len"], canon.HEADER_LEN)
        self.assertEqual(fixture["response_prefix_len"], canon.RESPONSE_PREFIX_LEN)
        self.assertEqual(os.path.abspath(FIXTURE_PATH),
                         os.path.abspath(runpy.run_path(GENERATOR)["FIXTURE"]))


def main():
    started = time.time()
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    elapsed = time.time() - started
    count = result.testsRun
    print(
        f"\nGP-03 canon: {count} tests, {len(result.failures)} failures, "
        f"{len(result.errors)} errors, {len(result.skipped)} skipped in {elapsed:.2f}s "
        f"(keccak backend: {canon.KECCAK_BACKEND}, header {canon.HEADER_LEN}B, "
        f"response prefix {canon.RESPONSE_PREFIX_LEN}B, python {sys.version.split()[0]})"
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
