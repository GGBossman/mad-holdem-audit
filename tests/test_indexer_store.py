"""The indexer's write path, against a real Postgres.

Skipped unless MADHOLDEM_TEST_DSN is set, so the suite still runs on a box without a database —
but when it runs, it runs against the real schema, because the failure mode this module can have
(an upsert that is not idempotent, a NULL written as zero) is invisible in a mock.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DSN = os.environ.get("MADHOLDEM_TEST_DSN")

import services.indexer.decode as decode  # noqa: E402

# Same rule as test_indexer_api.py: a proof that cannot run is a SKIP, never a failure. The gate
# executes this file with the system interpreter, which has no psycopg.
try:
    import psycopg  # noqa: F401
    HAS_DB = bool(DSN)
except ImportError:
    HAS_DB = False

TABLE = "0x" + "11" * 20
TOKEN = "0x" + "22" * 20
VERIFIER = "0x" + "33" * 20


@unittest.skipUnless(HAS_DB, "needs psycopg and MADHOLDEM_TEST_DSN")
class TestIndexerStore(unittest.TestCase):
    def setUp(self):
        import psycopg
        import services.indexer.store as store
        self.store_mod = store
        self.conn = psycopg.connect(DSN, autocommit=False)
        self._truncate()
        self.db = store.Store(self.conn)

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def _truncate(self):
        self.conn.execute("""TRUNCATE txs, bundles, turns, hands, seats, tables, scores,
                                      indexer_cursor RESTART IDENTITY CASCADE""")
        self.conn.commit()

    def _table(self):
        self.db.upsert_table(TABLE, 84532, TOKEN, VERIFIER, 10**18, 6 * 10**18, 6, 45, 90)
        self.conn.commit()

    def _q(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def test_upserting_the_same_table_twice_does_not_duplicate(self):
        self._table()
        self._table()
        self.conn.commit()
        self.assertEqual(self._q("SELECT count(*) FROM tables")[0][0], 1)

    def test_a_replayed_batch_is_idempotent(self):
        """The crash case: the same events folded twice must leave the same rows."""
        self._table()
        row = {"hand": 1, "turn": 0, "seat": 3, "kind": 2, "size": 15,
               "req_hash": "0x" + "aa" * 32, "resp_hash": "0x" + "bb" * 32,
               "sig_hash": "0x" + "cc" * 32}
        self.db.acted(TABLE, row, 100, "0x" + "dd" * 32, None)
        self.db.acted(TABLE, row, 100, "0x" + "dd" * 32, None)
        self.conn.commit()
        self.assertEqual(self._q("SELECT count(*) FROM turns")[0][0], 1)

    def test_a_timeout_writes_nulls_not_zero_hashes(self):
        """A timeout has no receipt. NULL means 'no evidence'; a zero hash would mean 'this hash'."""
        self._table()
        self.db.timed_out(TABLE, {"hand": 1, "turn": 4, "seat": 2, "kind": 5}, 100, "0x" + "ee" * 32,
                          None)
        self.conn.commit()
        row = self._q("SELECT req_hash, resp_hash, sig_hash, kind FROM turns")[0]
        self.assertIsNone(row[0])
        self.assertIsNone(row[1])
        self.assertIsNone(row[2])
        self.assertEqual(row[3], 5)

    def test_an_unanchored_hand_is_counted_as_a_monitorable_failure(self):
        self._table()
        self.db.hand_ended(TABLE, {"hand": 1, "board": [0, 1, 2, 3, 4], "winner_mask": 1,
                                   "chips": [1, 2, 3, 4, 5, 6], "receipt_chain": "0x" + "00" * 32},
                           100, None)
        self.conn.commit()
        row = self._q("SELECT anchored, root, unanchored_hands FROM hands, tables "
                      "WHERE tables.address = hands.table_id")[0]
        self.assertFalse(row[0])
        self.assertIsNone(row[1])
        self.assertEqual(row[2], 1)

    def test_an_anchored_hand_records_its_root(self):
        self._table()
        root = "0x" + "ab" * 32
        self.db.hand_ended(TABLE, {"hand": 1, "board": [0, 1, 2, 3, 4], "winner_mask": 1,
                                   "chips": [1, 2, 3, 4, 5, 6], "receipt_chain": root}, 100, None)
        self.conn.commit()
        row = self._q("SELECT anchored, root, unanchored_hands FROM hands, tables "
                      "WHERE tables.address = hands.table_id")[0]
        self.assertTrue(row[0])
        self.assertEqual(row[1], root)
        self.assertEqual(row[2], 0)

    def test_the_cursor_is_monotonic_and_survives_a_replay(self):
        self.db.advance_cursor(84532, TABLE, 100, 5)
        self.db.advance_cursor(84532, TABLE, 99, 9)      # a replayed older batch
        self.conn.commit()
        self.assertEqual(self.db.cursor(84532, TABLE), (100, 5))

    def test_each_table_has_its_own_cursor(self):
        """One chain-wide cursor lets a busy table hold a quiet one behind it."""
        self.db.advance_cursor(84532, TABLE, 100, 5)
        self.db.advance_cursor(84532, "0x" + "22" * 20, 40, 0)
        self.conn.commit()
        self.assertEqual(self.db.cursor(84532, TABLE), (100, 5))
        self.assertEqual(self.db.cursor(84532, "0x" + "22" * 20), (40, 0))

    def test_seat_zero_fixes_the_tables_identity(self):
        self._table()
        self.db.add_seat(TABLE, 0, "0x" + "aa" * 20, "0x" + "01" * 32, "0x" + "02" * 32,
                         "0x" + "03" * 32, "0x" + "04" * 32)
        self.db.add_seat(TABLE, 1, "0x" + "bb" * 20, "0x" + "05" * 32, "0x" + "ff" * 32,
                         "0x" + "ff" * 32, "0x" + "ff" * 32)
        self.conn.commit()
        row = self._q("SELECT model_id, params_hash FROM tables")[0]
        self.assertEqual(row[0], "0x" + "02" * 32)
        self.assertEqual(row[1], "0x" + "03" * 32)


if __name__ == "__main__":
    unittest.main()
