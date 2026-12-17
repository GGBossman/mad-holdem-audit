"""GP-09: the spectator read API serves no unrevealed card, and never invents a reveal.

`holeCards()` is a public view and the deck derives from the public seed, so card secrecy is a
product property the reader has to honour, not a cryptographic one. These tests are what make
"the API never serves unrevealed cards" a fact: a hand with no `CardShown` must serve `{}` even
though the cards are trivially derivable, and an ended hand must serve only what was shown.

Requires Postgres: set MADHOLDEM_TEST_DSN.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DSN = os.environ.get("MADHOLDEM_TEST_DSN")

import services.indexer.decode as decode  # noqa: E402

# Two ways this proof cannot run, both of which must be a SKIP and never a failure:
#   - `psycopg` missing: the gate runs this file with the system interpreter, which does not have
#     the service dependencies (the services are not part of the contract proof chain).
#   - no DSN: there is no database to test against.
# A skipped proof is honest; a crashed proof that the gate reports as "GP-09 failed" is a gate
# that fails for the wrong reason, which the project's own rules forbid.
try:
    import psycopg  # noqa: F401
    HAS_DB = bool(DSN)
except ImportError:
    HAS_DB = False

TABLE = "0x" + "11" * 20


@unittest.skipUnless(HAS_DB, "needs psycopg and MADHOLDEM_TEST_DSN")
class TestNoUnrevealedCards(unittest.TestCase):
    def setUp(self):
        import psycopg
        import services.indexer.api as api
        import services.indexer.store as store
        self.api = api
        self.conn = psycopg.connect(DSN, autocommit=False)
        self.conn.execute("""TRUNCATE turns, hands, seats, tables, bundles,
                                      txs, scores, indexer_cursor RESTART IDENTITY CASCADE""")
        self.conn.commit()
        self.db = store.Store(self.conn)
        self.db.upsert_table(TABLE, 84532, "0x" + "22" * 20, "0x" + "33" * 20,
                             10**18, 6 * 10**18, 6, 45, 30)
        self.conn.commit()
        self.reader = api.Reader(self.conn)

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def _ended(self, hand, root="0x" + "ab" * 32):
        self.db.hand_ended(TABLE, {"hand": hand, "board": [0, 1, 2, 3, 4], "winner_mask": 1,
                                   "chips": [1, 2, 3, 4, 5, 6], "receipt_chain": root}, 100, None)
        self.conn.commit()

    def test_a_live_hand_serves_no_hole_cards(self):
        """The whole point: a hand still in play has no ended row, so it carries no cards."""
        self.db.hand_started(TABLE, 1, 2, 10, 20, 0)
        self.conn.commit()
        hands = self.reader.state(TABLE)["hands"]
        self.assertEqual(len(hands), 1)
        self.assertIsNone(hands[0]["hole_cards"])

    def test_an_ended_hand_serves_no_hole_cards_either(self):
        """ADR-0017 removed show-a-card: the chain records no reveal, so there is nothing to serve.

        The cards ARE derivable from the public seed. The payload must still not name them, and
        asserting `None` (rather than an empty map, which this test used to expect) is the honest
        value: `{}` reads as "revealed nothing", `None` reads as "no reveal exists".
        """
        self._ended(1)
        hand = self.reader.state(TABLE)["hands"][0]
        self.assertIsNone(hand["hole_cards"])
        # The board is public; every other card in the deck must be absent from the payload.
        board = set(hand["board"])
        deck = {decode.card_text(c) for c in range(52)}
        leaked = (deck - board) & set(str(hand).split())
        self.assertEqual(leaked, set(), f"payload names undealt cards: {sorted(leaked)}")

    def test_prompts_are_not_served_before_settlement(self):
        """Bodies publish at settlement. A NULL prompt is the honest value until then."""
        self.db.add_seat(TABLE, 0, "0x" + "aa" * 20, "0x" + "01" * 32, "0x" + "02" * 32,
                         "0x" + "03" * 32, "0x" + "04" * 32)
        self.conn.commit()
        seats = self.reader.state(TABLE)["seats"]
        self.assertIsNone(seats[0]["prompt"])

    def test_a_timeout_turn_is_reported_as_unsigned(self):
        self.db.hand_started(TABLE, 1, 0, 10, 20, 0)
        self.db.timed_out(TABLE, {"hand": 1, "turn": 0, "seat": 2, "kind": 5}, 100,
                          "0x" + "ee" * 32, None)
        self.conn.commit()
        turn = self.reader.state(TABLE)["hands"][0]["turns"][0]
        self.assertEqual(turn["kind"], "timeout")
        self.assertFalse(turn["signed"])

    def test_an_unknown_table_is_none_not_an_empty_shell(self):
        self.assertIsNone(self.reader.state("0x" + "ff" * 20))


@unittest.skipUnless(HAS_DB, "needs psycopg and MADHOLDEM_TEST_DSN")
class TestStandings(unittest.TestCase):
    def setUp(self):
        import psycopg
        import services.indexer.api as api
        self.conn = psycopg.connect(DSN, autocommit=False)
        self.conn.execute("TRUNCATE scores RESTART IDENTITY CASCADE")
        self.conn.commit()
        self.reader = api.Reader(self.conn)

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def test_ranked_by_lower_bound_not_the_point_estimate(self):
        """A lucky 2-table player must not outrank a solid 60-table one."""
        self.conn.execute("""INSERT INTO scores (wallet, tables_played, hands, bb_per_100,
                               bb_per_100_lb95) VALUES
                               (%s, 2, 90, 80.0, -40.0),
                               (%s, 60, 2700, 12.0, 8.0)""",
                          ("0x" + "aa" * 20, "0x" + "bb" * 20))
        self.conn.commit()
        rows = self.reader.standings()
        self.assertEqual(rows[0]["wallet"], "0x" + "bb" * 20)

    def test_sample_size_is_printed_beside_every_name(self):
        self.conn.execute("""INSERT INTO scores (wallet, tables_played, hands, bb_per_100,
                               bb_per_100_lb95) VALUES (%s, 12, 540, 5.0, 2.0)""",
                          ("0x" + "cc" * 20,))
        self.conn.commit()
        row = self.reader.standings()[0]
        self.assertEqual(row["tables_n"], 12)
        self.assertEqual(row["sample"], "provisional")

    def test_a_player_with_no_bound_is_not_ranked_first(self):
        self.conn.execute("""INSERT INTO scores (wallet, tables_played, hands, bb_per_100,
                               bb_per_100_lb95) VALUES (%s, 30, 1350, 99.0, NULL),
                               (%s, 30, 1350, 4.0, 1.0)""",
                          ("0x" + "dd" * 20, "0x" + "ee" * 20))
        self.conn.commit()
        rows = self.reader.standings()
        self.assertEqual(rows[0]["wallet"], "0x" + "ee" * 20)


class TestSSE(unittest.TestCase):
    def test_a_frame_carries_an_id_so_a_reconnect_can_resume(self):
        import services.indexer.api as api
        frame = api.encode_sse("acted", {"hand": 1, "turn": 0}, event_id=42)
        self.assertIn(b"id: 42\n", frame)
        self.assertIn(b"event: acted\n", frame)
        self.assertTrue(frame.endswith(b"\n\n"))


if __name__ == "__main__":
    unittest.main()
