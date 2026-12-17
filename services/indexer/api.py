"""The spectator read API — GP-09, server-side only (no UI, per the brief).

The rule this file exists to enforce, and the reason it is a test rather than a comment:

    **No unrevealed card is ever served.**

`holeCards(hand, seat)` is a public view and the deck is derivable from the public `seed`, so on
this chain card secrecy has never been a cryptographic property — it is a *product* property the
reader must honour. An API that computed every hole card into a payload and let the client hide
it would leak every hand to anyone with a browser console. So the payload is built from what has
actually been revealed plus the board, and `hole_cards` is always `null` (show-a-card removed)
until the hand ends.

`docs/GOLDEN-PATHS.yaml` GP-09 owns this path; the changes line there names exactly this rule.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.indexer.decode as decode  # noqa: E402

# The events a spectator needs, in the order they happen. Anything not here is not served.
PUBLIC_EVENTS = ("Sealed", "Registered", "SecretRevealed", "DealCancelled", "HandStarted",
                 "StreetAdvanced", "Acted", "TimedOut", "HandEnded",
                 "BundleAnchored", "TableSettled", "SettledWithoutPayout", "TableAbandoned")


class Reader:
    """Builds spectator payloads from the indexed rows. Never from RPC, never from a hot cache.

    Reading from the database (not from the chain at request time) keeps the API honest about the
    same events a third party can rebuild: if it is not indexed, it is not served, rather than
    being served from a fresher source the verifier cannot check.
    """

    def __init__(self, conn):
        self.conn = conn

    # ------------------------------------------------------------------ /state/:table

    def state(self, address: str) -> dict | None:
        row = self.conn.execute(
            """SELECT address, chain_id, seats, hands, status, seed, sealed_at, settled_at,
                      escaped_at, hands_ended, unanchored_hands, model_id
               FROM tables WHERE address = %s""", (address,)).fetchone()
        if row is None:
            return None
        seats = self._seats(address)
        hands = self._hands(address)
        return {
            "table": row[0],
            "chain_id": row[1],
            "seats": seats,
            "hands": hands,
            "status": row[4],
            "seed": row[5],
            "sealed_at": _iso(row[6]),
            "settled_at": _iso(row[7]),
            "escaped_at": _iso(row[8]),
            "hands_ended": row[9],
            "unanchored_hands": row[10],
            "model_id": row[11],
        }

    def _seats(self, address: str) -> list:
        rows = self.conn.execute(
            """SELECT seat, wallet, prompt_hash, prompt_text, persona FROM seats
               WHERE table_id = %s ORDER BY seat""", (address,)).fetchall()
        return [{"seat": r[0], "wallet": r[1], "prompt_hash": r[2],
                 # NULL until settlement, by design: bodies publish at settlement.
                 "prompt": r[3], "persona": r[4]} for r in rows]

    def _hands(self, address: str) -> list:
        rows = self.conn.execute(
            """SELECT hand, button, board, winner_mask, root, bundle_ref, ended_at, anchored
               FROM hands WHERE table_id = %s ORDER BY hand""", (address,)).fetchall()
        out = []
        for r in rows:
            out.append({
                "hand": r[0], "button": r[1],
                "board": (r[2] or "").split() if r[2] else [],
                "winner_mask": r[3], "root": r[4], "bundle_ref": r[5],
                "ended_at": _iso(r[6]), "anchored": r[7],
                # Hole cards are never served from the indexer: with show-a-card removed
                # (ADR-0017) the chain records no reveal, and "revealed" is now a hand-end fact
                # the reader derives from the bundle, not a stored row.
                "hole_cards": None,
                "turns": self._turns(address, r[0]),
            })
        return out

    def _turns(self, address: str, hand: int) -> list:
        rows = self.conn.execute(
            """SELECT turn, seat, kind, size, sig_hash, block_number FROM turns
               WHERE table_id = %s AND hand = %s ORDER BY turn""", (address, hand)).fetchall()
        out = []
        for r in rows:
            out.append({
                "turn": r[0], "seat": r[1],
                "kind": decode.KIND_NAMES.get(r[2], r[2]),
                "size": r[3],
                # A timeout has no signature; NULL is the honest value.
                "signed": r[4] is not None,
                "block": r[5],
            })
        return out

    def _has_table(self, name: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = %s", (name,)).fetchone()
        return row is not None

    def table_exists(self, address: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM tables WHERE address = %s", (address,)).fetchone()
        return row is not None

    def tables(self, limit: int = 200) -> list:
        """The list endpoint. Newest first, and every row names its status so a dapp can filter."""
        rows = self.conn.execute(
            """SELECT address, chain_id, status, seats, hands, hands_ended, model_id, opened_at,
                      settled_at
               FROM tables ORDER BY opened_at DESC NULLS LAST, address LIMIT %s""",
            (limit,)).fetchall()
        return [{"table": r[0], "chain_id": r[1], "status": r[2], "seats": r[3],
                 "hands": r[4], "hands_ended": r[5], "model_id": r[6],
                 "opened_at": _iso(r[7]), "settled_at": _iso(r[8])} for r in rows]

    # ------------------------------------------------------------------ bundles

    def bundles(self, address: str) -> list:
        """Where each hand's bundle lives, and the ref it must hash to.

        This is the resolver. It returns a LOCATOR (0G Storage root), not bytes: the reader that
        fetches those bytes recomputes keccak256 over them and compares it to `ref` from the chain,
        so this endpoint is a convenience and never a trust point. A wrong answer here is caught by
        whoever asked, which is why it can be served by anyone.

        Retrieval is:
            0g-storage-client download --indexer <indexer> --root <root> --file out.json
            keccak256(out.json) == ref                     # the chain's own commitment
        """
        rows = self.conn.execute(
            """SELECT h.hand, h.bundle_ref, h.anchored, b.cid, b.published_at, b.canon_version
               FROM hands h LEFT JOIN bundles b
                 ON b.table_id = h.table_id AND b.hand = h.hand
               WHERE h.table_id = %s ORDER BY h.hand""", (address,)).fetchall()
        return [{"hand": r[0], "ref": r[1], "anchored": r[2],
                 "storage": "0g" if r[3] else None, "root": r[3],
                 "published_at": _iso(r[4]), "canon_version": r[5],
                 "retrieve": (f"0g-storage-client download --root {r[3]} --file "
                              f"hand-{r[0]:02d}.bundle.json") if r[3] else None}
                for r in rows]

    def bundle(self, address: str, hand: int) -> dict | None:
        for row in self.bundles(address):
            if row["hand"] == hand:
                return row
        return None

    # ------------------------------------------------------------------ standings

    def standings(self, limit: int = 100, min_tables: int = 1) -> list:
        """Ranked by the 95% lower bound, with `n` printed beside every name.

        Sorting on the point estimate would rank a player with two lucky tables above a player
        with forty good ones; the bound is the honest order and `tables_n` is what makes the
        number readable (decision 2026-12-11).
        """
        rows = self.conn.execute(
            """SELECT wallet, tables_played, hands, bb_per_100, bb_per_100_lb95, vpip, pfr,
                      showdown_win_pct
               FROM scores WHERE tables_played >= %s
               ORDER BY bb_per_100_lb95 DESC NULLS LAST LIMIT %s""",
            (min_tables, limit)).fetchall()
        out = []
        for r in rows:
            label = "provisional" if r[1] < 20 else ("ranked" if r[1] >= 50 else "developing")
            out.append({"wallet": r[0], "tables_n": r[1], "hands_n": r[2],
                        "bb_per_100": r[3], "bb_per_100_lb95": r[4],
                        "vpip": r[5], "pfr": r[6], "showdown_win_pct": r[7],
                        "sample": label})
        return out


def _iso(value):
    return None if value is None else value.isoformat()


def encode_sse(event: str, data: dict, event_id: int = None) -> bytes:
    """One SSE frame. `event:` and `id:` are what let a reconnect resume without a gap."""
    head = ""
    if event_id is not None:
        head += f"id: {event_id}\n"
    head += f"event: {event}\n"
    return (head + "data: " + json.dumps(data, separators=(",", ":")) + "\n\n").encode("utf-8")
