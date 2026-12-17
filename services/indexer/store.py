"""Fold decoded events into the Postgres schema.

Two rules decide the shape of this module, both from ADR-0009 and the plan:

1. **Idempotent by key.** A crash mid-batch re-reads the batch from the last committed cursor, so
   every write is an upsert keyed on its natural key. Nothing is `INSERT`-only, and nothing is
   allowed to depend on having seen the event exactly once.

2. **The DB is derived, never authoritative.** Where an event does not carry a value the schema
   wants, the column stays NULL. A monitor that alerts on a missing value is useful; a value
   invented from a neighbouring event is a lie with a timestamp.

The cursor advances only after the batch commits, in the same transaction, so "which block am I
on" and "what do I know about it" cannot disagree.
"""

import psycopg

# Events that mean a table reached a terminal state, and the column each sets.
TERMINAL = {
    "TableSettled": "settled_at",
    "SettledWithoutPayout": "settled_at",
    "TableAbandoned": "settled_at",
    "DealCancelled": "escaped_at",
}


class Store:
    def __init__(self, conn):
        self.conn = conn

    # ------------------------------------------------------------------ tables / seats

    def upsert_table(self, address, chain_id, token, verifier, entry_fee, bond_wei, seats, hands,
                     turn_seconds, model_id=None, params_hash=None, canon_version=None):
        self.conn.execute(
            """INSERT INTO tables (address, chain_id, token, verifier, entry_fee, bond_wei,
                                   seats, hands, turn_seconds, opened_at,
                                   model_id, params_hash, canon_version)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s, now(),%s,%s,%s)
               ON CONFLICT (address) DO NOTHING""",
            (address, chain_id, token, verifier, entry_fee, bond_wei, seats, hands, turn_seconds,
             model_id, params_hash, canon_version))

    def add_seat(self, table, seat, wallet, prompt_hash, model_id, params_hash, canon_version):
        self.conn.execute(
            """INSERT INTO seats (table_id, seat, wallet, prompt_hash, joined_at)
               VALUES (%s,%s,%s,%s, now())
               ON CONFLICT (table_id, seat) DO UPDATE
                 SET wallet = EXCLUDED.wallet,
                     prompt_hash = EXCLUDED.prompt_hash""",
            (table, seat, wallet, prompt_hash))
        # seat 0's commit fixes the table's identity: every later seat must match it, which the
        # contract enforces, and the indexer records the first one it sees.
        self.conn.execute(
            """UPDATE tables SET model_id = %s, params_hash = %s, canon_version = %s,
                                 prompt_max = GREATEST(COALESCE(prompt_max, 0), %s)
             WHERE address = %s AND model_id IS NULL""",
            (model_id, params_hash, canon_version, 0, table))

    def seal(self, table, seed, button):
        self.conn.execute(
            "UPDATE tables SET seed = %s, sealed_at = now(), status = 'sealed' WHERE address = %s",
            (seed, table))

    # ------------------------------------------------------------------ hands / turns

    def hand_started(self, table, hand, button, sb, bb, ante):
        self.conn.execute(
            """INSERT INTO hands (table_id, hand, button) VALUES (%s,%s,%s)
               ON CONFLICT (table_id, hand) DO UPDATE SET button = EXCLUDED.button""",
            (table, hand, button))

    def acted(self, table, row, block_number, tx_hash, at):
        self.conn.execute(
            """INSERT INTO turns (table_id, hand, turn, seat, kind, size, req_hash, resp_hash,
                                  sig_hash, model_id, block_number, tx_hash, at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,
                       (SELECT model_id FROM tables WHERE address = %s), %s, %s, %s)
               ON CONFLICT (table_id, hand, turn) DO UPDATE
                 SET seat = EXCLUDED.seat, kind = EXCLUDED.kind, size = EXCLUDED.size,
                     req_hash = EXCLUDED.req_hash, resp_hash = EXCLUDED.resp_hash,
                     sig_hash = EXCLUDED.sig_hash, block_number = EXCLUDED.block_number,
                     tx_hash = EXCLUDED.tx_hash, at = EXCLUDED.at""",
            (table, row["hand"], row["turn"], row["seat"], row["kind"], row["size"],
             row["req_hash"], row["resp_hash"], row["sig_hash"], table, block_number, tx_hash, at))

    def timed_out(self, table, row, block_number, tx_hash, at):
        """A timeout is a turn too — with no evidence, which is the point (kind 5 in the leaf).

        `req_hash`/`resp_hash`/`sig_hash` stay NULL: a timeout turn has no receipt, and writing a
        zero here instead of NULL would make "no signature" indistinguishable from "zero hash" in
        every later query.
        """
        self.conn.execute(
            """INSERT INTO turns (table_id, hand, turn, seat, kind, size, block_number, tx_hash, at)
               VALUES (%s,%s,%s,%s,%s,15,%s,%s,%s)
               ON CONFLICT (table_id, hand, turn) DO NOTHING""",
            (table, row["hand"], row["turn"], row["seat"], row["kind"], block_number, tx_hash, at))

    def hand_ended(self, table, row, block_number, at):
        from services.indexer.decode import board_text
        self.conn.execute(
            """INSERT INTO hands (table_id, hand, board, pot, winner_mask, root, ended_at,
                                  anchored, block_number)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (table_id, hand) DO UPDATE
                 SET board = EXCLUDED.board, winner_mask = EXCLUDED.winner_mask,
                     root = EXCLUDED.root, ended_at = EXCLUDED.ended_at,
                     anchored = EXCLUDED.anchored, block_number = EXCLUDED.block_number""",
            (table, row["hand"], board_text(row["board"]), None, row["winner_mask"],
             _hash_or_none(row["receipt_chain"]), at,
             _hash_or_none(row["receipt_chain"]) is not None, block_number))
        # Recount rather than increment. The follower replays the last `--reorg-depth` blocks on
        # every restart by design, so an `+ 1` here turns a restart into a lie about how many
        # hands ended (and a settle monitor reads this column). COUNT(*) of the rows already
        # written is idempotent by construction.
        self.conn.execute(
            """UPDATE tables SET
                   hands_ended = (SELECT count(*) FROM hands
                                   WHERE table_id = %s AND board IS NOT NULL),
                   unanchored_hands = (SELECT count(*) FROM hands
                                        WHERE table_id = %s AND board IS NOT NULL
                                          AND anchored = FALSE)
             WHERE address = %s""", (table, table, table))

    def street_advanced(self, table, hand, pot):
        """A street's pot is public data the events do carry; the hand row keeps the last one.
        The board stays NULL until HandEnded — a street board is a prefix, not a result."""
        self.conn.execute(
            "UPDATE hands SET pot = %s WHERE table_id = %s AND hand = %s", (pot, table, hand))

    def deal_cancelled(self, table, reason):
        self.conn.execute(
            "UPDATE tables SET status = 'cancelled', escaped_at = now() WHERE address = %s",
            (table,))

    def settled_without_payout(self, table, hands):
        self.conn.execute(
            """UPDATE tables SET status = 'settled_without_payout', settled_at = now(), hands = %s
               WHERE address = %s""", (hands, table))

    def table_abandoned(self, table, hands):
        self.conn.execute(
            """UPDATE tables SET status = 'abandoned', settled_at = now(), hands = %s
               WHERE address = %s""", (hands, table))

    def bundle_anchored(self, table, row):
        self.conn.execute(
            """UPDATE hands SET bundle_ref = %s WHERE table_id = %s AND hand = %s""",
            (row["bundle_ref"], table, row["hand"]))

    def record_bundle(self, table, hand, cid, canon_version, published_at=None):
        """Record where a hand's bundle actually lives.

        `bundleRef` on chain is keccak256 of the hand bundle FILE; 0G Storage's id for the same
        bytes is its merkle root, and the two are not derivable from each other. This row is the
        mapping a resolver needs. It is safe to serve from an untrusted host because anyone can
        recompute the ref from the bytes and compare it to the chain.
        """
        self.conn.execute(
            """INSERT INTO bundles (table_id, hand, cid, canon_version, published_at)
               VALUES (%s, %s, %s, %s, COALESCE(%s, now()))
               ON CONFLICT (table_id, hand) DO UPDATE
                 SET cid = EXCLUDED.cid,
                     canon_version = EXCLUDED.canon_version,
                     published_at = EXCLUDED.published_at""",
            (table, int(hand), cid, canon_version, published_at))

    def table_settled(self, table, hands, chips):
        self.conn.execute(
            """UPDATE tables SET status = 'settled', settled_at = now(), hands = %s
               WHERE address = %s""", (hands, table))

    # ------------------------------------------------------------------ cursor

    def advance_cursor(self, chain_id, address, block, log_index):
        """The checkpoint, per (chain, table). Monotonic: a replayed older batch cannot rewind it,
        and two tables indexed from the same node keep independent positions."""
        current = self.cursor(chain_id, address)
        if (block, log_index) <= current:
            return
        if block == current[0]:
            log_index = max(log_index, current[1])
        self.conn.execute(
            """INSERT INTO indexer_cursor (chain_id, address, last_block, last_log_index, updated_at)
               VALUES (%s,%s,%s,%s, now())
               ON CONFLICT (chain_id, address) DO UPDATE
                 SET last_block = EXCLUDED.last_block,
                     last_log_index = EXCLUDED.last_log_index,
                     updated_at = now()""",
            (chain_id, address, block, log_index))

    def cursor(self, chain_id, address=None):
        row = self.conn.execute(
            "SELECT last_block, last_log_index FROM indexer_cursor "
            "WHERE chain_id = %s AND address = %s",
            (chain_id, address if address is not None else "")).fetchone()
        return (0, 0) if row is None else (row[0], row[1])

    # ------------------------------------------------------------------ health

    def record_error(self, chain_id, address, message):
        """Remember why the follower stopped, on the cursor row for that table.

        The follower is restarted by systemd, so a traceback in the journal scrolls away; this
        column is what `indexer_status` reads after the restart. It is cleared by `record_ok` on
        the next successful pass, so a stale error cannot become a permanent alarm.
        """
        updated = self.conn.execute(
            """UPDATE indexer_cursor SET last_error = %s, last_error_at = now()
                WHERE chain_id = %s AND address = %s""",
            (message[:2000], chain_id, address)).rowcount
        if not updated:
            self.conn.execute(
                """INSERT INTO indexer_cursor
                       (chain_id, address, last_block, last_log_index, last_error, last_error_at,
                        updated_at)
                   VALUES (%s,%s,0,0,%s, now(), now())""",
                (chain_id, address, message[:2000]))

    def record_ok(self, chain_id, address):
        """Clear the recorded error and stamp the last successful pass. No-op if the row is gone."""
        self.conn.execute(
            """UPDATE indexer_cursor SET last_error = NULL, last_ok_at = now()
                WHERE chain_id = %s AND address = %s""",
            (chain_id, address))


def _hash_or_none(value):
    """bytes32(0) is 'no anchor', not a hash: the column is NULL so `anchored` is readable."""
    if not value:
        return None
    if set(value.lower().replace("0x", "")) <= {"0"}:
        return None
    return value


def connect(dsn):
    return psycopg.connect(dsn, autocommit=False, row_factory=None)
