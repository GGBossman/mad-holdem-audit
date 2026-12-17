"""The follower against a fake JSON-RPC node: checkpoint, replay, retries, finality.

No network and no database here: the node is an in-process HTTP server and the store is an
in-memory implementation of the same method surface. That makes every failure mode the follower
owns (a refused block range, a 500, a restart, a block inside the confirmations window)
deterministic and fast. The database itself is exercised by test_indexer_store.py and the real
anvil run in test_indexer_e2e_chain.py.
"""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from services.indexer import decode, follow  # noqa: E402

TABLE = "0x" + "11" * 20
OTHER = "0x" + "22" * 20
TOKEN = "0x" + "33" * 20
VERIFIER = "0x" + "44" * 20


# --------------------------------------------------------------------------- ABI words

def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def _topic_int(value: int) -> str:
    return "0x" + _word(value).hex()


def _topic_addr(address: str) -> str:
    return "0x" + "00" * 12 + address[2:]


def _log(event, topics, words, block, index, address=TABLE):
    return {
        "address": address,
        "topics": [follow.TOPIC0[event]] + topics,
        "data": "0x" + b"".join(_word(w) for w in words).hex(),
        "blockNumber": hex(block),
        "logIndex": hex(index),
        "transactionHash": "0x" + f"{block:02x}{index:02x}".ljust(64, "0"),
        "removed": False,
    }


def scripted_game(table=TABLE):
    """A tiny but complete game: seal, two seats, one hand with two turns, settle."""
    hand = 1
    return [
        _log("Sealed", [], [int("ab" * 32, 16), 0], 10, 0, table),
        _log("Registered", [_topic_int(0), _topic_addr("0x" + "aa" * 20)],
             [int("01" * 32, 16), 1200], 11, 0, table),
        _log("Registered", [_topic_int(1), _topic_addr("0x" + "bb" * 20)],
             [int("02" * 32, 16), 1300], 11, 1, table),
        _log("HandStarted", [_topic_int(hand)], [0, 10, 20, 0], 12, 0, table),
        _log("Acted", [_topic_int(hand)],
             [0, 0, 2, 15, 20, 2480, int("aa" * 32, 16), int("bb" * 32, 16), int("cc" * 32, 16)],
             13, 0, table),
        _log("TimedOut", [_topic_int(hand)], [1, 1, 5], 14, 0, table),
        _log("StreetAdvanced", [_topic_int(hand)], [1, 0, 1, 2, 3, 4, 90], 15, 0, table),
        _log("HandEnded", [_topic_int(hand)],
             [0, 1, 2, 3, 4, 1, 2500, 2500, 0, 0, 0, 0, int("dd" * 32, 16)], 16, 0, table),
        _log("TableSettled", [], [1, 2500, 2500, 0, 0, 0, 0], 17, 0, table),
    ]


# --------------------------------------------------------------------------- fake node

class FakeNode:
    """eth_blockNumber / eth_getLogs / eth_getBlockByNumber, with the knobs the tests need."""

    def __init__(self, logs, latest, cap=4):
        self.logs = logs
        self.latest = latest
        self.cap = cap              # a node that refuses a window larger than this
        self.fail_http = 0          # answer this many getLogs calls with HTTP 500
        self.requests = []
        self.refusals = 0
        self.server = None
        self.url = None

    def handle(self, method, params):
        if method == "eth_blockNumber":
            return hex(self.latest)
        if method == "eth_chainId":
            return hex(31337)
        if method == "eth_getBlockByNumber":
            return {"number": params[0], "timestamp": hex(1_700_000_000 + int(params[0], 16))}
        if method == "eth_getLogs":
            flt = params[0]
            start, end = int(flt["fromBlock"], 16), int(flt["toBlock"], 16)
            if end - start + 1 > self.cap:
                self.refusals += 1
                raise RuntimeError("block range too large")
            self.requests.append((flt["address"], start, end))
            if self.fail_http:
                self.fail_http -= 1
                raise _Http500()
            return [log for log in self.logs
                    if flt["address"].lower() == log["address"].lower()
                    and start <= int(log["blockNumber"], 16) <= end]
        raise RuntimeError(f"unexpected method {method}")

    def start(self):
        node = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                try:
                    result = node.handle(request["method"], request.get("params") or [])
                    payload = {"jsonrpc": "2.0", "id": request["id"], "result": result}
                    status = 200
                except _Http500:
                    payload = {"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32603,
                                                                             "message": "boom"}}
                    status = 500
                except Exception as exc:  # noqa: BLE001 - the fake reports its own refusals
                    payload = {"jsonrpc": "2.0", "id": request["id"],
                               "error": {"code": -32000, "message": str(exc)}}
                    status = 200
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        return self

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class _Http500(Exception):
    pass


# --------------------------------------------------------------------------- fake store

class FakeStore:
    """The same surface as store.Store, idempotent by natural key, in memory."""

    def __init__(self):
        self.conn = self
        self.tables = {}
        self.seats = {}
        self.hands = {}
        self.turns = {}
        self.cursors = {}
        self.errors = {}

    def commit(self):
        pass

    def rollback(self):
        pass

    def upsert_table(self, address, chain_id, token, verifier, entry_fee, bond_wei, seats,
                     hands, turn_seconds, **kwargs):
        self.tables.setdefault(address, {"chain_id": chain_id, "status": "open", "seats": seats,
                                         "hands": hands, "hands_ended": 0, **kwargs})

    def add_seat(self, table, seat, wallet, prompt_hash, model_id, params_hash, canon_version):
        self.seats[(table, seat)] = {"wallet": wallet, "prompt_hash": prompt_hash}

    def seal(self, table, seed, button):
        self.tables[table]["seed"] = seed
        self.tables[table]["status"] = "sealed"

    def hand_started(self, table, hand, button, sb, bb, ante):
        self.hands.setdefault((table, hand), {"hand": hand, "button": button, "turns": {}})

    def acted(self, table, row, block, tx, at):
        self.hands.setdefault((table, row["hand"]), {"hand": row["hand"], "turns": {}})
        self.hands[(table, row["hand"])]["turns"][row["turn"]] = dict(row)

    def timed_out(self, table, row, block, tx, at):
        self.acted(table, row, block, tx, at)

    def street_advanced(self, table, hand, pot):
        self.hands.setdefault((table, hand), {"hand": hand, "turns": {}})["pot"] = pot

    def hand_ended(self, table, row, block, at):
        hand = self.hands.setdefault((table, row["hand"]),
                                     {"hand": row["hand"], "turns": {}, "pot": None})
        hand.update({"board": row["board"], "winner_mask": row["winner_mask"],
                     "root": row["receipt_chain"], "ended": True})
        self.tables[table]["hands_ended"] = sum(
            1 for (t, _), h in self.hands.items() if t == table and h.get("ended"))

    def bundle_anchored(self, table, row):
        self.hands[(table, row["hand"])]["bundle_ref"] = row["bundle_ref"]

    def deal_cancelled(self, table, reason):
        self.tables[table]["status"] = "cancelled"

    def table_settled(self, table, hands, chips):
        self.tables[table]["status"] = "settled"
        self.tables[table]["hands"] = hands

    def settled_without_payout(self, table, hands):
        self.tables[table]["status"] = "settled_without_payout"

    def table_abandoned(self, table, hands):
        self.tables[table]["status"] = "abandoned"

    def advance_cursor(self, chain_id, address, block, log_index):
        current = self.cursor(chain_id, address)
        if (block, log_index) <= current:
            return
        if block == current[0]:
            log_index = max(log_index, current[1])
        self.cursors[(chain_id, address)] = (block, log_index)

    def record_error(self, chain_id, address, message):
        self.cursors.setdefault((chain_id, address), (0, 0))
        self.errors[(chain_id, address)] = message

    def record_ok(self, chain_id, address):
        self.errors.pop((chain_id, address), None)

    def cursor(self, chain_id, address=None):
        return self.cursors.get((chain_id, address if address is not None else ""), (0, 0))


def table_config(address=TABLE, start=0):
    return follow.Table(address, start, {
        "token": TOKEN, "verifier": VERIFIER, "entry_fee": 1000, "bond_wei": 10**15,
        "seats": 6, "hands": 45, "turn_seconds": 90,
        "model_id": "0x" + "01" * 32, "params_hash": "0x" + "02" * 32,
        "canon_version": "0x" + "03" * 32,
    })


def turn_count(store):
    return sum(len(hand["turns"]) for hand in store.hands.values())


def follower_for(node, store, **kwargs):
    kwargs.setdefault("confirmations", 2)
    kwargs.setdefault("reorg_depth", 2)
    return follow.Follower(follow.Rpc(node.url, base_delay=0.001), store, 31337, **kwargs)


class TestFollower(unittest.TestCase):
    def setUp(self):
        self.node = FakeNode(scripted_game(), latest=30).start()
        self.addCleanup(self.node.stop)

    def test_a_scripted_game_is_ingested_and_the_checkpoint_advances(self):
        store = FakeStore()
        follower = follower_for(self.node, store)
        table = follower.add_table(table_config())
        follower.poll(table, head=30)
        self.assertEqual(store.tables[TABLE]["status"], "settled")
        self.assertEqual(store.tables[TABLE]["seed"], "0x" + "ab" * 32)
        self.assertEqual(len(store.seats), 2)
        self.assertEqual(store.tables[TABLE]["hands_ended"], 1)
        hand = store.hands[(TABLE, 1)]
        self.assertEqual(sorted(hand["turns"]), [0, 1])
        self.assertEqual(hand["board"], [0, 1, 2, 3, 4])
        self.assertEqual(store.cursor(31337, TABLE)[0], 30)   # scanned head
        # The range cap (4 blocks) forced paging rather than a silent partial read: the node
        # refused at least one window, and every window it accepted was inside its cap.
        self.assertGreaterEqual(self.node.refusals, 1)
        self.assertGreaterEqual(len(self.node.requests), 5)
        self.assertTrue(all(end - start + 1 <= 4 for _, start, end in self.node.requests))

    def test_a_restart_replays_the_window_and_writes_nothing_twice(self):
        store = FakeStore()
        first = follower_for(self.node, store)
        first.add_table(table_config())
        first.poll(first.tables[0], head=30)
        before = (turn_count(store), len(store.hands), len(store.seats),
                  store.tables[TABLE]["hands_ended"])

        second = follower_for(self.node, store)
        second.add_table(table_config())
        # The rewind is the reorg defence: it starts at cursor - reorg_depth, not at the cursor.
        self.assertEqual(second._next[TABLE], 28)
        second.poll(second.tables[0], head=30)
        after = (turn_count(store), len(store.hands), len(store.seats),
                 store.tables[TABLE]["hands_ended"])
        self.assertEqual(before, after)

    def test_a_500_then_success_is_retried_not_skipped(self):
        self.node.fail_http = 2
        store = FakeStore()
        follower = follower_for(self.node, store)
        follower.add_table(table_config())
        follower.poll(follower.tables[0], head=30)
        self.assertEqual(store.tables[TABLE]["status"], "settled")
        self.assertEqual(turn_count(store), 2)

    def test_blocks_inside_the_confirmations_window_are_not_ingested(self):
        # latest 30, confirmations 12 -> head 18; move latest so head is 15: HandEnded (16) and
        # the settle (17) are inside the window and must not be read at all.
        self.node.latest = 27
        store = FakeStore()
        follower = follower_for(self.node, store, confirmations=12, reorg_depth=12)
        follower.add_table(table_config())
        follower.poll(follower.tables[0])   # head computed from the node: 30 - 12 = 18
        self.assertEqual(store.tables[TABLE]["status"], "sealed")
        self.assertEqual(store.tables[TABLE]["hands_ended"], 0)
        self.assertLessEqual(store.cursor(31337, TABLE)[0], 15)
        # Blocks 12-15 were read (HandStarted, Acted, TimedOut, StreetAdvanced); the end at 16
        # and the settle at 17 were not, so the hand has no board and the table is still sealed.
        self.assertFalse(store.hands[(TABLE, 1)].get("ended", False))
        self.assertNotIn("board", store.hands[(TABLE, 1)])

    def test_two_tables_keep_independent_checkpoints(self):
        logs = scripted_game() + scripted_game(OTHER)
        self.node.logs = logs
        store = FakeStore()
        follower = follower_for(self.node, store)
        follower.add_table(table_config(TABLE, start=0))
        follower.add_table(table_config(OTHER, start=15))
        self.assertEqual(follower._next[OTHER], 15)
        for table in follower.tables:
            follower.poll(table, head=30)
        self.assertEqual(store.cursor(31337, OTHER)[0], 30)
        self.assertEqual(store.tables[OTHER]["hands_ended"], 1)
        self.assertEqual(store.tables[TABLE]["hands_ended"], 1)


class TestFollowerHealth(unittest.TestCase):
    def test_a_failed_pass_records_the_error_and_a_good_one_clears_it(self):
        # A node that refuses every window: the follower cannot advance, and the reason must be
        # readable after systemd restarts it — `indexer_status` reads exactly this.
        node = FakeNode(scripted_game(), latest=30, cap=0).start()
        self.addCleanup(node.stop)
        store = FakeStore()
        follower = follower_for(node, store)
        follower.add_table(table_config())
        with self.assertRaises(follow.RpcError):
            follower.poll(follower.tables[0], head=30)
        self.assertIn("block range too large", store.errors[(31337, TABLE)])
        self.assertEqual(store.cursor(31337, TABLE), (0, 0))

        node.cap = 4
        follower.poll(follower.tables[0], head=30)
        self.assertNotIn((31337, TABLE), store.errors)
        self.assertEqual(store.tables[TABLE]["status"], "settled")


if __name__ == "__main__":
    unittest.main()
