#!/usr/bin/env python3
"""Follow a PromptTable's logs from a start block into the indexer's database.

    .venv/bin/python services/indexer/follow.py --dsn "$DSN" --config tables.json
    .venv/bin/python services/indexer/follow.py --dsn "$DSN" --rpc http://127.0.0.1:8630 \\
        --table 0xTABLE:12 [--table 0xOTHER:900] --confirmations 12 --once
    .venv/bin/python services/indexer/follow.py --dsn "$DSN" --init-schema --backfill \\
        --table 0xTABLE --deployment deployments/8453.json

`--init-schema` applies `schema.sql` (idempotent, advisory-locked) before following, so the
operator never has to remember a psql step and two units starting at boot cannot race each other.
`--backfill` indexes a table that played before the indexer existed: the start block comes from
the deploy registry (`deployments/<chain_id>.json`, the `block` written by deploy.py), it runs one
pass to the confirmed head and exits. It still refuses to read inside `--confirmations` of the
chain tip — backfill is a catch-up, not a way to index unfinalised blocks.

What it guarantees, and what it does not:

* **Exactly once per (table, block, log index).** The checkpoint is a row per (chain_id, address)
  and advances only after the batch that wrote the events commits, in the same transaction. A
  crash re-reads the batch; every store write is an upsert keyed on its natural key, so a replay
  is a no-op rather than a second row.
* **No block is skipped on a transient failure.** JSON-RPC transport errors, HTTP 5xx/429 and the
  rate-limit style RPC errors are retried with exponential backoff inside `Rpc`; `eth_getLogs` is
  additionally paged, and a range the node refuses is halved and retried (down to one block), the
  same strategy pp-verify's `_all_logs` uses. The loop never advances past a chunk it did not
  read.
* **Finality is a lag, not a promise.** Only blocks with `block <= latest - confirmations` are
  ingested. On restart the follower *deliberately* re-reads the last `--reorg-depth` blocks (by
  default equal to `--confirmations`) so a log that was replaced by a reorg is re-applied at its
  new identity. Idempotent keys make the overlap harmless.

REORG ASSUMPTION (the one this module does not solve): a log that a reorg *removes entirely* is
not unwound. Rows written for it stay, because deleting them would require knowing which rows came
from which log, and the schema does not carry that provenance beyond block_number. The consequence
is bounded and explicit: below `confirmations`, a hand or turn may briefly reference a block that
is no longer canonical; at or after the window the data is treated as final. A production
deployment on Base should run with `--confirmations` at or above the L2's safe-head lag (Base
publishes one; the operator sets it), and a settlement query that must be exact should read the
chain, not this database. Unwinding is a later feature, not a hidden one.

Table metadata (token, verifier, entry fee, seats, ...) is not in any event. It is read from the
contract's public immutables/constants with `eth_call`; a config entry may override any field.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import canon  # noqa: E402
from services.indexer import decode  # noqa: E402

TOPIC0 = {name: "0x" + canon.keccak256(sig.encode()).hex()
          for name, sig in decode.EVENT_SIGNATURES.items()}
NAME_BY_TOPIC0 = {topic: name for name, topic in TOPIC0.items()}

# Public getters used to fill a table row when the config does not carry it. Selectors are derived,
# never typed: a hard-coded 4-byte string is the kind of thing that silently reads the wrong
# function after a rename.
METADATA = {
    "token": ("TOKEN()", "address"),
    "verifier": ("REFEREE()", "address"),
    "entry_fee": ("ENTRY_FEE()", "uint"),
    "bond_wei": ("REQUIRED_BOND_WEI()", "uint"),
    "seats": ("SEATS()", "uint"),
    "hands": ("HANDS()", "uint"),
    "turn_seconds": ("TURN_SECONDS()", "uint"),
    "model_id": ("MODEL_ID()", "bytes32"),
    "params_hash": ("PARAMS_HASH()", "bytes32"),
    "canon_version": ("CANON_VERSION()", "bytes32"),
}


class RpcError(RuntimeError):
    """A node said no. `transient` means retrying the same request is the right response."""

    def __init__(self, message, transient=False, data=None):
        super().__init__(message)
        self.transient = transient
        self.data = data


class Rpc:
    """Minimal JSON-RPC over urllib. Retries what is worth retrying, never hides what is not."""

    # -32005: limit exceeded; -32603: internal; -32000 is overloaded (reverts use it too), so it is
    # not retried here — a caller that knows better can catch and retry.
    TRANSIENT_CODES = {-32005, -32603}

    def __init__(self, url, timeout=20.0, attempts=10, base_delay=0.25, sleep=time.sleep):
        self.url = url
        self.timeout = timeout
        self.attempts = attempts
        self.base_delay = base_delay
        self._sleep = sleep
        self._id = 0

    def call(self, method, params=None):
        last = None
        for attempt in range(self.attempts):
            try:
                return self._once(method, params or [])
            except RpcError as exc:
                if not exc.transient:
                    raise
                last = exc
            self._sleep(min(5.0, self.base_delay * (2 ** attempt)))
        raise RpcError(f"{method}: gave up after {self.attempts} attempts: {last}", transient=False)

    def _once(self, method, params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method,
                           "params": params}).encode()
        request = urllib.request.Request(self.url, data=body,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            # A 500 from a proxy in front of a node is the classic flaky case; 429 is a throttle.
            if exc.code >= 500 or exc.code == 429:
                raise RpcError(f"{method}: HTTP {exc.code}", transient=True) from exc
            raise RpcError(f"{method}: HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise RpcError(f"{method}: {exc}", transient=True) from exc
        except ValueError as exc:  # not JSON: a captive portal, a truncated body
            raise RpcError(f"{method}: bad JSON: {exc}", transient=True) from exc
        if "error" in payload:
            error = payload["error"] or {}
            raise RpcError(f"{method}: {error.get('message')} ({error.get('code')})",
                           transient=error.get("code") in self.TRANSIENT_CODES,
                           data=error.get("data"))
        return payload.get("result")

    # ------------------------------------------------------------------ chain reads

    def block_number(self) -> int:
        return int(self.call("eth_blockNumber"), 16)

    def chain_id(self) -> int:
        return int(self.call("eth_chainId"), 16)

    def block_timestamp(self, block: int):
        header = self.call("eth_getBlockByNumber", [hex(block), False])
        return None if not header else int(header["timestamp"], 16)

    def get_logs(self, address, start, end, max_range):
        """Every log for `address` in [start, end], in chunks the node accepts.

        A node that caps the range answers with an error rather than a partial list, so halving
        and retrying is safe: nothing was applied from the refused chunk. The step grows back
        after a success, so a 200-block cap costs one failed probe, not a request per block.
        """
        step = max(1, int(max_range))
        out = []
        cursor = start
        while cursor <= end:
            chunk_end = min(cursor + step - 1, end)
            try:
                chunk = self.call("eth_getLogs", [{"address": address,
                                                   "fromBlock": hex(cursor),
                                                   "toBlock": hex(chunk_end)}])
            except RpcError:
                if step <= 1:
                    raise
                step = max(1, step // 2)
                continue
            if not isinstance(chunk, list):
                raise RpcError(f"eth_getLogs: expected a list, got {type(chunk).__name__}")
            out.extend(chunk)
            cursor = chunk_end + 1
            step = min(max_range, step * 2)
        return out

    def call_view(self, address, signature, kind):
        selector = "0x" + canon.keccak256(signature.encode())[:4].hex()
        raw = self.call("eth_call", [{"to": address, "data": selector}, "latest"])
        word = bytes.fromhex(raw[2:] if raw.startswith("0x") else raw)
        if kind == "address":
            return "0x" + word[12:32].hex()
        if kind == "bytes32":
            return "0x" + word[:32].hex()
        return int.from_bytes(word[:32], "big")


class Table:
    """One table to follow, with the metadata a `tables` row needs."""

    FIELDS = ("token", "verifier", "entry_fee", "bond_wei", "seats", "hands", "turn_seconds",
              "model_id", "params_hash", "canon_version")

    def __init__(self, address, start_block, values=None):
        self.address = address.lower()
        self.start_block = int(start_block)
        self.values = dict(values or {})

    def resolve(self, rpc):
        for field, (signature, kind) in METADATA.items():
            if self.values.get(field) is None:
                self.values[field] = rpc.call_view(self.address, signature, kind)
        self.values["address"] = self.address
        return self

    @classmethod
    def from_config(cls, entry):
        entry = dict(entry)
        address = entry.pop("address")
        start = entry.pop("start_block", 0)
        return cls(address, start, entry)

    def upsert(self, store, chain_id):
        v = self.values
        store.upsert_table(self.address, chain_id, v["token"], v["verifier"],
                           int(v["entry_fee"]), int(v["bond_wei"]), int(v["seats"]),
                           int(v["hands"]), int(v["turn_seconds"]),
                           model_id=v.get("model_id"), params_hash=v.get("params_hash"),
                           canon_version=v.get("canon_version"))


class Follower:
    def __init__(self, rpc, store, chain_id, confirmations=12, reorg_depth=None,
                 max_range=2000, log=print):
        self.rpc = rpc
        self.store = store
        self.chain_id = chain_id
        self.confirmations = max(0, int(confirmations))
        self.reorg_depth = self.confirmations if reorg_depth is None else max(0, int(reorg_depth))
        self.max_range = int(max_range)
        self.log = log
        self.tables = []
        self._next = {}       # address -> next block to fetch in THIS process
        self._timestamps = {}

    def add_table(self, table):
        table.resolve(self.rpc)
        table.upsert(self.store, self.chain_id)
        self.store.conn.commit()
        self.tables.append(table)
        cursor = self.store.cursor(self.chain_id, table.address)
        # The rewind is the reorg defence: re-read the blocks a reorg could still change, and let
        # the unique keys absorb the replay.
        start = table.start_block if cursor == (0, 0) else max(table.start_block, cursor[0] - self.reorg_depth)
        self._next[table.address] = start
        return table

    def head(self):
        return max(0, self.rpc.block_number() - self.confirmations)

    def poll(self, table, head=None):
        """One pass for one table. Returns the number of logs applied."""
        head = self.head() if head is None else head
        start = self._next[table.address]
        if start > head:
            return 0
        applied = 0
        try:
            logs = self.rpc.get_logs(table.address, start, head, self.max_range)
            for log in sorted(logs, key=lambda item: (int(item["blockNumber"], 16),
                                                      int(item.get("logIndex", "0x0"), 16))):
                applied += self._apply(table, log)
            # The checkpoint names the last block scanned, even with no logs, so a quiet table
            # does not rescan history on the next pass. It is the position, not a log's position.
            self.store.advance_cursor(self.chain_id, table.address, head, 0)
            self.store.record_ok(self.chain_id, table.address)
            self.store.conn.commit()
        except Exception as exc:
            self.store.conn.rollback()
            self._record_error(table, exc)
            raise
        self._next[table.address] = head + 1
        return applied

    def _record_error(self, table, exc):
        """Persist what went wrong before the process dies, so `indexer_status` can say why.

        This is best-effort by design: if the database itself is the failure, there is nowhere to
        write and the original exception must still be the one the operator sees.
        """
        try:
            self.store.record_error(self.chain_id, table.address,
                                    f"{type(exc).__name__}: {exc}")
            self.store.conn.commit()
        except Exception:  # noqa: BLE001 - never mask the error being recorded
            self.store.conn.rollback()

    def run(self, once=False, poll_seconds=2.0):
        while True:
            head = self.head()
            moved = 0
            for table in self.tables:
                moved += self.poll(table, head)
            if once:
                return moved
            if moved == 0:
                time.sleep(poll_seconds)

    # ------------------------------------------------------------------ one log

    def _apply(self, table, log):
        if log.get("removed"):
            return 0
        if log.get("address", "").lower() != table.address:
            return 0
        topics = [t.lower() for t in log.get("topics") or []]
        if not topics:
            return 0
        event = NAME_BY_TOPIC0.get(topics[0])
        if event is None:
            return 0
        block = int(log["blockNumber"], 16)
        index = int(log.get("logIndex", "0x0"), 16)
        tx = log.get("transactionHash")
        data = bytes.fromhex(log.get("data", "0x")[2:])
        row = decode.decode(event, topics, data)
        at = self._at(block)
        store = self.store
        t = table.address

        if event == "Sealed":
            store.seal(t, row["seed"], row["button"])
        elif event == "Registered":
            v = table.values
            store.add_seat(t, row["seat"], row["wallet"], row["prompt_hash"],
                           v.get("model_id"), v.get("params_hash"), v.get("canon_version"))
        elif event == "HandStarted":
            store.hand_started(t, row["hand"], row["button"], row["sb"], row["bb"], row["ante"])
        elif event == "Acted":
            store.acted(t, row, block, tx, at)
        elif event == "TimedOut":
            store.timed_out(t, row, block, tx, at)
        elif event == "StreetAdvanced":
            store.street_advanced(t, row["hand"], row["pot"])
        elif event == "HandEnded":
            store.hand_ended(t, row, block, at)
        elif event == "BundleAnchored":
            store.bundle_anchored(t, row)
        elif event == "DealCancelled":
            store.deal_cancelled(t, row["reason"])
        elif event == "TableSettled":
            store.table_settled(t, row["hands"], row["chips"])
        elif event == "SettledWithoutPayout":
            store.settled_without_payout(t, row["hands"])
        elif event == "TableAbandoned":
            store.table_abandoned(t, row["hands"])
        else:  # FraudConfirmed carries no indexed state this schema holds
            return 0
        store.advance_cursor(self.chain_id, t, block, index)
        return 1

    def _at(self, block):
        if block not in self._timestamps:
            ts = self.rpc.block_timestamp(block)
            self._timestamps[block] = ts
        ts = self._timestamps[block]
        return None if ts is None else datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)


def load_config(path):
    with open(path, encoding="utf-8") as handle:
        cfg = json.load(handle)
    tables = [Table.from_config(entry) for entry in cfg["tables"]]
    return cfg, tables


def load_deployment(path=None, chain_id=None):
    """Read deploy.py's registry: the table address and the block the trio was deployed in.

    Returns (path, block, table_address). A registry that names a different chain is refused —
    pointing the follower at Base's deployment file while connected to a testnet would silently
    index nothing (or, worse, start at a block that does not exist there).
    """
    if path is None:
        if chain_id is None:
            raise ValueError("no --deployment and no chain id to derive deployments/<chain_id>.json")
        path = os.path.join(ROOT, "deployments", f"{chain_id}.json")
    with open(path, encoding="utf-8") as handle:
        registry = json.load(handle)
    if chain_id is not None and int(registry.get("chain_id", chain_id)) != int(chain_id):
        raise ValueError(f"{path} is chain {registry.get('chain_id')}, the node is {chain_id}")
    return path, int(registry["block"]), registry["contracts"]["PromptTable"]["address"].lower()


def ingest_bundles(store, manifest_path, table=None) -> int:
    """Record the 0G roots `publish.py` wrote, so the read API can resolve a hand's bundle.

    The manifest is the only place the mapping exists: `bundleRef` on chain is keccak256 of the
    file, and 0G Storage's id for the same bytes is a merkle root — neither is derivable from the
    other. A hand whose upload failed is reported and skipped; it stays unresolvable rather than
    pointing at nothing.
    """
    import json

    with open(manifest_path, encoding="utf-8") as handle:
        doc = json.load(handle)
    table = (table or doc.get("table") or "").lower()
    if len(table) != 42 or not table.startswith("0x"):
        raise SystemExit(f"{manifest_path}: no table address in the manifest and none given")
    recorded = 0
    missing = []
    rows = doc.get("hands") or {}
    # `bundles.canon_version` is NOT NULL: it is what makes the bodies reconstructible years later.
    # The table row is the source, because the manifest describes storage, not the rules a hand was
    # played under. A table the follower has not seen yet cannot record a bundle.
    row = store.conn.execute("SELECT canon_version FROM tables WHERE address = %s",
                             (table,)).fetchone()
    canon = row[0] if row else None
    if not canon:
        raise SystemExit(
            f"{table}: no canon_version in the indexer's tables row — run the follower (or "
            f"--backfill) over this table first, so bundles record WHICH rules the hand was "
            f"played under"
        )
    for hand_s, entry in sorted(rows.items(), key=lambda kv: int(kv[0])):
        if entry.get("error") or not entry.get("root"):
            missing.append(int(hand_s))
            continue
        store.record_bundle(table, int(hand_s), entry["root"], canon)
        recorded += 1
    print(f"ingest {manifest_path}: {recorded} bundle locator(s) for {table}")
    if missing:
        print(f"  NOT resolvable (upload failed): {missing}")
    return 0 if not missing else 1


def parser():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rpc", default=os.environ.get("MADHOLDEM_RPC"),
                    help="JSON-RPC endpoint (default: $MADHOLDEM_RPC)")
    ap.add_argument("--config", help="JSON: {rpc, chain_id, confirmations, tables:[{address,...}]}")
    ap.add_argument("--table", action="append", default=[],
                    help="0xADDR or 0xADDR:START_BLOCK; repeatable")
    ap.add_argument("--start-block", type=int, default=0,
                    help="default start for --table (0: use the deployment registry's block)")
    ap.add_argument("--deployment", help="deploy.py registry (default: deployments/<chain_id>.json)")
    ap.add_argument("--dsn", default=os.environ.get("MADHOLDEM_DSN"),
                    help="Postgres DSN (default: $MADHOLDEM_DSN)")
    ap.add_argument("--confirmations", type=int,
                    default=int(os.environ.get("MADHOLDEM_CONFIRMATIONS", "12")))
    ap.add_argument("--reorg-depth", type=int, default=None,
                    help="blocks re-read on restart (default: --confirmations)")
    ap.add_argument("--max-range", type=int, default=2000, help="logs window before halving")
    ap.add_argument("--poll", type=float, default=2.0, help="seconds between passes")
    ap.add_argument("--once", action="store_true", help="one pass, then exit")
    ap.add_argument("--init-schema", action="store_true",
                    help="apply services/indexer/schema.sql (idempotent) before following")
    ap.add_argument("--backfill", action="store_true",
                    help="index every confirmed block from the deployment block, then exit")
    ap.add_argument("--ingest-bundles",
                    help="record where a table's hand bundles live from publish.py's "
                         "published.json, then exit (needs --table or the manifest's table)")
    return ap


def main(argv=None):
    ap = parser()
    args = ap.parse_args(argv)

    cfg = {}
    tables = []
    if args.config:
        cfg, tables = load_config(args.config)
    rpc_url = args.rpc or cfg.get("rpc")
    if not rpc_url:
        ap.error("--rpc (or rpc in --config) is required")
    if not args.dsn:
        ap.error("--dsn or $MADHOLDEM_DSN is required")
    for spec in args.table:
        address, _, start = spec.partition(":")
        if len(address) != 42 or not address.startswith("0x"):
            ap.error(f"--table {spec!r} does not name a 0x-prefixed 20-byte address")
        tables.append(Table(address, int(start) if start else args.start_block))

    import services.indexer.schema as schema_module
    import services.indexer.store as store_module

    conn = store_module.connect(args.dsn)
    try:
        if args.init_schema:
            schema_module.apply(conn)
            print(f"schema applied from {schema_module.SCHEMA_PATH}")
        if args.init_schema and not tables and not args.backfill:
            # Init-only invocation: bootstrap the database, do not start a follower that has
            # nothing to follow (that would be a silent `sleep` loop in a deploy script).
            print("no tables configured; schema is up to date")
            return 0

        rpc = Rpc(rpc_url)
        chain_id = int(cfg.get("chain_id") or rpc.chain_id())

        if args.backfill and not tables:
            path, block, address = load_deployment(args.deployment, chain_id)
            tables.append(Table(address, block))
            print(f"backfill target from {path}: {address} at block {block}")

        # A table with no explicit start is not allowed to scan from genesis: on Base that is
        # tens of millions of empty blocks and a rate-limit ban. The registry is the source.
        if any(table.start_block == 0 for table in tables):
            try:
                path, block, _ = load_deployment(args.deployment, chain_id)
            except (OSError, KeyError, ValueError) as exc:
                ap.error(f"a table has no start block and the deployment registry is unusable: "
                         f"{exc}; pass --start-block, --table 0xADDR:N or --deployment PATH")
            for table in tables:
                if table.start_block == 0:
                    table.start_block = block
                    print(f"{table.address}: start block {block} from {path}")

        follower = Follower(rpc, store_module.Store(conn), chain_id,
                            confirmations=int(cfg.get("confirmations", args.confirmations)),
                            reorg_depth=args.reorg_depth, max_range=args.max_range)
        for table in tables:
            follower.add_table(table)
            print(f"following {table.address} from block {follower._next[table.address]}")

        if args.backfill:
            head = follower.head()
            for table in follower.tables:
                applied = follower.poll(table, head)
                block, index = follower.store.cursor(chain_id, table.address)
                print(f"backfill {table.address}: {applied} logs applied, "
                      f"cursor {block}:{index}, confirmed head {head}")
            return 0
        if args.ingest_bundles:
            return ingest_bundles(follower.store, args.ingest_bundles,
                                  args.table[0].split(":")[0] if args.table else None)
        follower.run(once=args.once, poll_seconds=args.poll)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
