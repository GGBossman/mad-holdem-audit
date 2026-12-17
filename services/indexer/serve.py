#!/usr/bin/env python3
"""The spectator HTTP server: api.py's Reader over stdlib http.server, nothing else.

    .venv/bin/python services/indexer/serve.py --dsn "$DSN" [--bind 127.0.0.1] [--port 8640]

Routes (all GET, all read-only, no auth):

    /healthz                     liveness + whether the DB answers
    /tables                      every indexed table, newest first
    /tables/{addr}               the table payload: seats, hands, turns, status
    /tables/{addr}/hands         just the hands array
    /tables/{addr}/hands/{n}     one hand; non-numeric {n} is 400, unknown hand is 404
    /tables/{addr}/events        SSE; resume with the Last-Event-ID header

The SSE stream is built from the same Reader payload the JSON routes serve — there is no second
source of truth. Event ids are positions in the table's deterministic event order, so a reconnect
with `Last-Event-ID: k` delivers everything after k rather than a gap. New events append to that
order (a hand is never renumbered), and a replay that rewrites an early row can shift a position
only by moving it forward, which the client sees as a duplicate, never as a hole.

Binds 127.0.0.1 by default: this process has no auth, so it must be put behind a proxy to be
public. That is a deployment decision, not something this file quietly makes.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import services.indexer.api as api  # noqa: E402
import services.indexer.store as store_module  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    server_version = "madholdem-indexer/1"
    protocol_version = "HTTP/1.1"
    dsn = None
    interval = 1.0
    reader_factory = None

    # ------------------------------------------------------------------ plumbing

    def log_message(self, fmt, *args):  # keep stdout for the operator's own prints
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")

    def _reader(self):
        conn = (self.reader_factory or store_module.connect)(self.dsn)
        return api.Reader(conn), conn

    def _send(self, status, payload, extra=None):
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _not_found(self, what):
        self._send(404, {"error": "not found", "detail": what})

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Last-Event-ID")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------------ routing

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]
        if len(parts) == 3 and parts[0] == "tables" and parts[2] == "events":
            return self._events(parts[1].lower())
        try:
            if parts == ["healthz"]:
                return self._healthz()
            if parts and parts[0] == "tables":
                return self._tables(parts[1:], parsed.query)
        except Exception as exc:  # noqa: BLE001 - a server that returns 200 on failure is worse
            return self._send(503, {"error": "indexer unavailable", "detail": str(exc)})
        self._not_found(self.path)

    def _healthz(self):
        reader, conn = self._reader()
        try:
            conn.execute("SELECT 1").fetchone()
            n = conn.execute("SELECT count(*) FROM tables").fetchone()[0]
        finally:
            conn.close()
        self._send(200, {"ok": True, "tables": n, "time": datetime.datetime.now(
            datetime.timezone.utc).isoformat()})

    def _tables(self, rest, query):
        reader, conn = self._reader()
        try:
            if not rest:
                return self._send(200, {"tables": reader.tables()})
            address = rest[0].lower()
            if not reader.table_exists(address):
                return self._not_found(f"table {rest[0]}")
            state = reader.state(address)
            if len(rest) == 1:
                return self._send(200, state)
            if rest[1] == "bundles":
                # The locator for each hand's bundle. Never the bytes: the client verifies
                # keccak256(bytes) against `ref`, so this answer is not trusted.
                if len(rest) == 2:
                    return self._send(200, {"table": address,
                                            "bundles": reader.bundles(address)})
                if len(rest) > 3:
                    return self._not_found(self.path)
                try:
                    wanted = int(rest[2])
                except ValueError:
                    return self._send(400, {"error": "bad hand number", "detail": rest[2]})
                row = reader.bundle(address, wanted)
                if row is None:
                    return self._not_found(f"hand {wanted}")
                return self._send(200, row)
            if rest[1] != "hands":
                return self._not_found(self.path)
            if len(rest) == 2:
                return self._send(200, {"table": address, "hands": state["hands"]})
            if len(rest) > 3:
                return self._not_found(self.path)
            try:
                wanted = int(rest[2])
            except ValueError:
                return self._send(400, {"error": "bad hand number", "detail": rest[2]})
            for hand in state["hands"]:
                if hand["hand"] == wanted:
                    return self._send(200, hand)
            self._not_found(f"hand {wanted}")
        finally:
            conn.close()
        return None

    def _snapshot(self, reader, address):
        state = reader.state(address)
        if state is None:
            return None
        frames = []
        for hand in state["hands"]:
            frames.append(("hand_started", {"hand": hand["hand"], "button": hand["button"]}))
            for turn in hand["turns"]:
                frames.append(("turn", {"hand": hand["hand"], **turn}))
            if hand["ended_at"]:
                frames.append(("hand_ended", {
                    "hand": hand["hand"], "board": hand["board"],
                    "winner_mask": hand["winner_mask"], "root": hand["root"],
                    "anchored": hand["anchored"]}))
        frames.append(("table", {"status": state["status"],
                                 "hands_ended": state["hands_ended"],
                                 "settled_at": state["settled_at"]}))
        return frames

    def _events(self, address):
        try:
            last = int(self.headers.get("Last-Event-ID") or 0)
        except ValueError:
            last = 0
        conn = (self.reader_factory or store_module.connect)(self.dsn)
        reader = api.Reader(conn)
        try:
            if not reader.table_exists(address):
                self._not_found(f"table {address}")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            sent = last
            while True:
                frames = self._snapshot(reader, address) or []
                for position, (event, payload) in enumerate(frames, 1):
                    if position <= sent:
                        continue
                    self._chunk(api.encode_sse(event, payload, event_id=position))
                    sent = position
                self._chunk(b": keep-alive\n\n")
                time.sleep(self.interval)
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            conn.close()

    def _chunk(self, data: bytes):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


def serve(dsn, bind="127.0.0.1", port=8640, interval=1.0):
    handler = type("BoundHandler", (Handler,), {"dsn": dsn, "interval": interval})
    httpd = ThreadingHTTPServer((bind, port), handler)
    httpd.daemon_threads = True
    print(f"indexer API on http://{bind}:{port} (read-only, no auth)", flush=True)
    return httpd


def parser():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=os.environ.get("MADHOLDEM_DSN"))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8640)
    ap.add_argument("--interval", type=float, default=1.0, help="SSE poll seconds")
    ap.add_argument("--init-schema", action="store_true",
                    help="apply services/indexer/schema.sql (idempotent) before serving")
    return ap


def main(argv=None):
    ap = parser()
    args = ap.parse_args(argv)
    if not args.dsn:
        ap.error("--dsn or $MADHOLDEM_DSN is required")
    if args.init_schema:
        import services.indexer.schema as schema_module
        schema_module.apply_dsn(args.dsn)
        print("schema applied", flush=True)
    httpd = serve(args.dsn, args.bind, args.port, args.interval)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
