"""The indexer's decoder must not drift from the compiled contract.

A hand-rolled ABI decoder fails silently when the contract's events change: the signature string
stops matching, the indexer writes nothing for that event, and the API serves a table that is
missing turns. These tests read the real ABI and fail on any disagreement, so the drift is a red
test rather than a quiet gap in a leaderboard.

The decoding tests build their log data with `eth_abi` from the ABI's own argument types, never by
hand. A hand-built blob lets a wrong decoder pass, because the test and the decoder share the same
wrong idea of the layout — which is exactly how a packed `uint8[5]` survived here once.
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEXER = os.path.join(ROOT, "services", "indexer")
sys.path.insert(0, ROOT)

import services.indexer.decode as decode  # noqa: E402

ABI = os.path.join(ROOT, "out", "PromptTable.sol", "PromptTable.json")

try:
    from eth_abi.abi import encode as abi_encode

    HAS_ETH_ABI = True
except ImportError:
    abi_encode = None
    HAS_ETH_ABI = False


def abi_type(item):
    """The canonical type string for an ABI input: tuples expand to '(t1,t2,...)'."""
    if item["type"].startswith("tuple"):
        return "(" + ",".join(c["type"] for c in item["components"]) + ")"
    return item["type"]


def abi_events():
    with open(ABI, encoding="utf-8") as handle:
        return {e["name"]: e for e in json.load(handle)["abi"] if e.get("type") == "event"}


class TestSignaturesMatchTheContract(unittest.TestCase):
    def setUp(self):
        self.abi = decode.abi_event_signatures(ABI)

    def test_every_consumed_event_exists_in_the_abi(self):
        for name in decode.EVENT_SIGNATURES:
            self.assertIn(name, self.abi, f"{name} is decoded but the contract does not emit it")

    def test_every_consumed_signature_is_byte_identical_to_the_abi(self):
        for name, mine in decode.EVENT_SIGNATURES.items():
            self.assertEqual(mine, self.abi[name],
                             f"{name}: decoder says {mine!r}, contract says {self.abi[name]!r}")

    def test_no_event_is_left_undecoded(self):
        """A new event the indexer does not know is a silent hole in the read API."""
        undecoded = sorted(set(self.abi) - set(decode.EVENT_SIGNATURES))
        self.assertEqual(undecoded, [], f"contract emits events the indexer ignores: {undecoded}")

    def test_indexed_counts_match_the_abi(self):
        with open(ABI, encoding="utf-8") as handle:
            abi = json.load(handle)["abi"]
        for entry in abi:
            if entry.get("type") != "event":
                continue
            indexed = sum(1 for item in entry["inputs"] if item.get("indexed"))
            self.assertEqual(decode.EVENT_INDEXED.get(entry["name"], 0), indexed,
                             f"{entry['name']}: decoder assumes "
                             f"{decode.EVENT_INDEXED.get(entry['name'], 0)} indexed args, "
                             f"contract has {indexed}")


@unittest.skipUnless(HAS_ETH_ABI, "needs eth_abi: run with .venv/bin/python -m pytest")
class TestDecoding(unittest.TestCase):
    def setUp(self):
        self.events = abi_events()

    def topics(self, name, **indexed):
        """The log topics for `name`: signature placeholder, then each indexed arg ABI-encoded."""
        assert abi_encode is not None
        out = ["0x" + "00" * 32]
        for item in self.events[name]["inputs"]:
            if not item["indexed"]:
                continue
            value = indexed[item["name"]]
            if item["type"] == "address":
                value = bytes.fromhex(value[2:])
            out.append("0x" + abi_encode([abi_type(item)], [value]).hex())
        return out

    def data(self, name, **values):
        """The log data for `name`, encoded from the ABI's own non-indexed argument types."""
        assert abi_encode is not None
        inputs = [i for i in self.events[name]["inputs"] if not i["indexed"]]
        return abi_encode([abi_type(i) for i in inputs], [values[i["name"]] for i in inputs])

    def test_hand_ended_decodes_board_winner_chips_and_receipt(self):
        """HandEnded data is 13 words: board[5], winnerMask, chips[6], receiptChain. Nothing packed."""
        data = self.data("HandEnded", board=[36, 7, 25, 15, 6], winnerMask=63,
                         chips=[2410, 2500, 2480, 2500, 2520, 2590], receiptChain=b"\xdd" * 32)
        self.assertEqual(len(data), 416, "the ABI says 13 words; a different length is a layout bug")

        row = decode.decode("HandEnded", self.topics("HandEnded", hand=9), data)
        self.assertEqual(row["hand"], 9)
        self.assertEqual(row["board"], [36, 7, 25, 15, 6])
        self.assertEqual(row["winner_mask"], 63)
        self.assertEqual(row["chips"], [2410, 2500, 2480, 2500, 2520, 2590])
        self.assertEqual(row["receipt_chain"], "0x" + "dd" * 32)

    def test_street_advanced_decodes_board_then_pot(self):
        data = self.data("StreetAdvanced", street=2, board=[36, 7, 25, 15, 6], pot=1234)
        self.assertEqual(len(data), 224, "the ABI says 7 words")

        row = decode.decode("StreetAdvanced", self.topics("StreetAdvanced", hand=9), data)
        self.assertEqual(row["hand"], 9)
        self.assertEqual(row["street"], 2)
        self.assertEqual(row["board"], [36, 7, 25, 15, 6])
        self.assertEqual(row["pot"], 1234)

    def test_the_packed_uint8_layout_the_decoder_once_assumed_is_rejected(self):
        """A 288-byte HandEnded blob was the old decoder's idea of the layout; it must not parse."""
        packed = b"".join([
            b"\x00" * 27 + bytes([36, 7, 25, 15, 6]),
            int(63).to_bytes(32, "big"),
            int(2410).to_bytes(32, "big"), int(2500).to_bytes(32, "big"),
            int(2480).to_bytes(32, "big"), int(2500).to_bytes(32, "big"),
            int(2520).to_bytes(32, "big"), int(2590).to_bytes(32, "big"),
            b"\xdd" * 32,
        ])
        with self.assertRaises(ValueError):
            decode.decode("HandEnded", self.topics("HandEnded", hand=9), packed)

    def test_acted_decodes_every_field(self):
        data = self.data("Acted", turn=17, seat=4, kind=2, size=1, to=240, stackAfter=2260,
                         reqHash=b"\xaa" * 32, respHash=b"\xbb" * 32, sigHash=b"\xcc" * 32)
        row = decode.decode("Acted", self.topics("Acted", hand=3), data)
        self.assertEqual(row["hand"], 3)
        self.assertEqual(row["turn"], 17)
        self.assertEqual(row["seat"], 4)
        self.assertEqual(row["kind"], 2)
        self.assertEqual(row["size"], 1)
        self.assertEqual(row["to"], 240)
        self.assertEqual(row["stack_after"], 2260)
        self.assertEqual(row["req_hash"], "0x" + "aa" * 32)
        self.assertEqual(row["resp_hash"], "0x" + "bb" * 32)
        self.assertEqual(row["sig_hash"], "0x" + "cc" * 32)

    def test_registered_reads_the_indexed_topics_and_the_digest(self):
        # ADR-0017: Registered(uint8 indexed seat, address indexed wallet, bytes32 promptHash,
        # uint16 promptLen). The ceremony fields and the fingerprint are gone.
        wallet = "0x" + "ab" * 20
        data = self.data("Registered", promptHash=b"\x11" * 32, promptLen=6000)
        row = decode.decode("Registered", self.topics("Registered", seat=4, wallet=wallet), data)
        self.assertEqual(row["seat"], 4)
        self.assertEqual(row["wallet"], wallet)
        self.assertEqual(row["prompt_hash"], "0x" + "11" * 32)
        self.assertEqual(row["prompt_len"], 6000)
        self.assertNotIn("secret_commit", row)

    def test_card_text_matches_the_contracts_packing(self):
        # rank*4 + suit, with suits in cdhs order (pp-verify's "23456789TJQKA"[c>>2] + "cdhs"[c&3]).
        # The values are read off a 52-card sweep, not guessed: 0=2c, 45=Kd, 51=As.
        self.assertEqual(decode.card_text(0), "2c")
        self.assertEqual(decode.card_text(3), "2s")
        self.assertEqual(decode.card_text(45), "Kd")
        self.assertEqual(decode.card_text(51), "As")
        self.assertEqual(sorted({decode.card_text(c) for c in range(52)}).__len__(), 52)
        with self.assertRaises(ValueError):
            decode.card_text(52)

    def test_a_short_data_blob_is_an_error_not_a_zero(self):
        """Right-valued-by-accident is the danger: a missing word must raise, never read as 0."""
        with self.assertRaises(ValueError):
            decode.decode("Acted", ["0x" + "00" * 32, "0x" + "00" * 31 + "01"], b"\x00" * 32)

    def test_wrong_topic_count_is_an_error(self):
        with self.assertRaises(ValueError):
            decode.decode("Sealed", [], b"\x00" * 64)


if __name__ == "__main__":
    unittest.main()
