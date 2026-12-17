#!/usr/bin/env python3
"""indexer_status — the one question a monitoring timer asks: is the indexer behind, and is the
data it produced safe to settle on?

    .venv/bin/python services/indexer/status.py --dsn "$DSN" --rpc "$RPC"
    .venv/bin/python services/indexer/status.py --json --max-lag 120   # for a machine

Per table it prints the cursor block, the chain head, the lag in blocks, `unanchored_hands` and the
last error the follower recorded. Exit status is the alert contract:

    0  every table is inside --max-lag and has no unanchored hand
    1  the status could not be read (DB unreachable, RPC unreachable, schema missing)
    2  at least one table is more than --max-lag blocks behind the head
    3  at least one table has unanchored_hands > 0 (settlement is blocked by a missing anchor)
    4  both 2 and 3

Lag is measured against the node's latest block, not the follower's confirmed head, so a follower
running with `--confirmations 12` always shows at least 12. Set `--max-lag` above that floor.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_LAG = 2
EXIT_UNANCHORED = 3
EXIT_BOTH = 4

QUERY = """
SELECT btrim(t.address) AS address, t.chain_id, t.status, t.hands_ended, t.unanchored_hands,
       COALESCE(c.last_block, 0) AS cursor_block,
       COALESCE(c.last_log_index, 0) AS cursor_index,
       c.updated_at, c.last_ok_at, c.last_error
  FROM tables t
  LEFT JOIN indexer_cursor c
         ON c.chain_id = t.chain_id AND c.address = t.address
 ORDER BY t.chain_id, t.address
"""


def collect(conn, rpc, max_lag):
    """Read the tables, ask the node for each chain's head, and return one dict per table."""
    rows = conn.execute(QUERY).fetchall()
    heads = {}
    errors = []
    for row in rows:
        chain_id = row[1]
        if chain_id not in heads:
            try:
                heads[chain_id] = rpc.block_number()
            except Exception as exc:  # noqa: BLE001 - a status that crashes is not a status
                errors.append(f"chain {chain_id}: {type(exc).__name__}: {exc}")
                heads[chain_id] = None
    out = []
    for row in rows:
        (address, chain_id, status, hands_ended, unanchored, cursor, index,
         updated_at, last_ok_at, last_error) = row
        head = heads.get(chain_id)
        lag = None if head is None else head - int(cursor)
        out.append({
            "table": address,
            "chain_id": chain_id,
            "status": status,
            "hands_ended": int(hands_ended),
            "unanchored_hands": int(unanchored),
            "cursor_block": int(cursor),
            "cursor_index": int(index),
            "chain_head": head,
            "lag": lag,
            "max_lag": max_lag,
            "lag_exceeded": lag is not None and lag > max_lag,
            "last_ok_at": last_ok_at.isoformat() if last_ok_at else None,
            "cursor_updated_at": updated_at.isoformat() if updated_at else None,
            "last_error": last_error,
        })
    return out, errors


def verdict(tables, errors):
    if errors:
        return EXIT_ERROR
    lag = any(t["lag_exceeded"] for t in tables)
    unanchored = any(t["unanchored_hands"] > 0 for t in tables)
    if lag and unanchored:
        return EXIT_BOTH
    if lag:
        return EXIT_LAG
    if unanchored:
        return EXIT_UNANCHORED
    return EXIT_OK


def render(tables, errors):
    header = ("TABLE", "STATUS", "CURSOR", "HEAD", "LAG", "UNANCHORED", "LAST ERROR")
    body: list[tuple[str, ...]] = [header]
    for t in tables:
        body.append((
            t["table"],
            t["status"],
            str(t["cursor_block"]),
            "-" if t["chain_head"] is None else str(t["chain_head"]),
            "-" if t["lag"] is None else str(t["lag"]),
            str(t["unanchored_hands"]),
            (t["last_error"] or "").replace("\n", " ")[:80],
        ))
    widths = [max(len(row[i]) for row in body) for i in range(len(header))]
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip()
             for row in body]
    if not tables:
        lines.append("no tables indexed yet")
    for error in errors:
        lines.append(f"ERROR: {error}")
    over = [t["table"] for t in tables if t["lag_exceeded"]]
    if over:
        lines.append(f"ALERT: lag over {tables[0]['max_lag']} blocks: {', '.join(over)}")
    dirty = [t["table"] for t in tables if t["unanchored_hands"] > 0]
    if dirty:
        lines.append(f"ALERT: unanchored hands > 0 (settlement blocked): {', '.join(dirty)}")
    return "\n".join(lines)


def parser():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=os.environ.get("MADHOLDEM_DSN"),
                    help="Postgres DSN (default: $MADHOLDEM_DSN)")
    ap.add_argument("--rpc", default=os.environ.get("MADHOLDEM_RPC"),
                    help="JSON-RPC endpoint used to read the chain head (default: $MADHOLDEM_RPC)")
    ap.add_argument("--max-lag", type=int,
                    default=int(os.environ.get("MADHOLDEM_MAX_LAG", "60")),
                    help="blocks behind the head that count as unhealthy (default: 60)")
    ap.add_argument("--json", action="store_true", help="one JSON object instead of a table")
    return ap


def main(argv=None):
    ap = parser()
    args = ap.parse_args(argv)
    if not args.dsn:
        ap.error("--dsn or $MADHOLDEM_DSN is required")
    if not args.rpc:
        ap.error("--rpc or $MADHOLDEM_RPC is required (the head comes from the chain)")

    import services.indexer.follow as follow
    import services.indexer.store as store_module

    try:
        conn = store_module.connect(args.dsn)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: cannot connect to Postgres: {exc}", file=sys.stderr)
        return EXIT_ERROR
    try:
        try:
            tables, errors = collect(conn, follow.Rpc(args.rpc), args.max_lag)
        except Exception as exc:  # noqa: BLE001 - e.g. the schema was never applied
            print(f"ERROR: cannot read indexer state: {type(exc).__name__}: {exc}", file=sys.stderr)
            print("       (if a relation is missing, run follow.py --init-schema)", file=sys.stderr)
            return EXIT_ERROR
    finally:
        conn.close()

    code = verdict(tables, errors)
    if args.json:
        print(json.dumps({"ok": code == EXIT_OK, "exit": code, "tables": tables,
                          "errors": errors}, indent=2))
    else:
        print(render(tables, errors))
    return code


if __name__ == "__main__":
    sys.exit(main())
