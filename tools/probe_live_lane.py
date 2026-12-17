#!/usr/bin/env python3
"""Measure the real 0G TeeML lane under the request shape the product ships.

One call is one game turn: prompt_template.build renders the envelope, canon.build_request
produces the wire bytes, and runner.ZeroGModel sends them to the pinned listing and fetches
the enclave receipt from the provider's signature endpoint. Nothing about the request is
re-invented here; a hand-built request would measure a shape the game never sends.

Two phases, because they answer different questions:

  A  sequential (concurrency 1), ~30 calls — one table's real turn pattern.
  B  concurrency 5, ~80 calls        — several tables sharing one key: 429s and queueing.

Budget: --budget inference attempts total (default 150), --max-retries 2 per call. The
production adapter retries 429/5xx up to 8 times with backoff; for the probe that loop is
bounded so an outage cannot silently spend the budget, and every HTTP attempt is recorded.
The first 401/402/403 (auth/quota) aborts the whole run.

    .venv/bin/python tools/probe_live_lane.py --help
    .venv/bin/python tools/probe_live_lane.py --phase-a 30 --phase-b 80
    .venv/bin/python tools/probe_live_lane.py --summarise e2e/artifacts/live-lane-probe-2026-12-14.jsonl

Raw rows go to e2e/artifacts/live-lane-probe-2026-12-14.jsonl (gitignored), one JSON line
per call, appended as it finishes so a timeout loses nothing. The 0G key is read by
runner.ZeroGModel from env / ~/.hermes/.env and is never printed or written.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import random
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

PROVIDER = "0x2161583F7Ba3A01C011987e418f8cE957649348c"
MODEL = "glm-5.3-flash"
DEFAULT_OUT = ROOT / "e2e" / "artifacts" / "live-lane-probe-2026-12-14.jsonl"
# The artifacts directory is untracked and another process may replace it mid-run (observed
# 2026-12-14: the whole directory was rewritten twice during one probe). Rows are therefore
# rewritten atomically from memory on every append, and mirrored outside the repo.
MIRROR = Path("/home/garvis108/.hermes/cache/scratch/live-lane-probe-2026-12-14.jsonl")
BUNDLES = sorted((ROOT / "e2e" / "artifacts").glob("hand-0*.bundle.json"))

# The ten presets, in the words docs/PERSONAS.md uses (its table plus the professional
# review). The shipped copy is not in this repo; these are reconstructed from the doc and
# contain no ampersand, less-than or greater-than, which the renderer refuses.
PRESETS = [
    ("Rock",
     "You are the Rock. Play only premium hands: pairs of tens or better, ace-king and "
     "ace-queen suited. Fold everything else without regret. When you finally raise, bet two "
     "thirds of the pot and keep betting when you are called. Under fifteen big blinds, shove "
     "any pair or any ace instead of folding."),
    ("Maniac",
     "You are the Maniac. Raise about seventy percent of hands before the flop and apply "
     "pressure on every street. Barrel the turn when you hold a pair, a draw or an ace-high "
     "board, and check-fold the river with air. Size your bets large, two thirds of the pot or "
     "more."),
    ("Station",
     "You are the Station. Call with any pair or any draw and rarely raise. Do not bluff. On "
     "the river, raise the full pot only with two pair or better. Otherwise call reasonable "
     "bets and check when you can."),
    ("Shark",
     "You are the Shark. Play a balanced range of about twenty five percent by position, "
     "tighter early and wider on the button. Isolate any seat under fifteen big blinds from "
     "late position. Never bluff into a stack of zero."),
    ("Bully",
     "You are the Bully. Attack limpers and weak blinds from late position and from the "
     "blinds. Three-bet light and overbet the pot when you take the initiative. One more two "
     "thirds pot bet on the turn, then give up."),
    ("Trapper",
     "You are the Trapper. Slow-play monsters and check-raise the river. If the flop checks "
     "through and you hold two pair or better, bet two thirds of the pot on the turn. "
     "Slow-play only when a preflop raiser is still in the hand."),
    ("Grinder",
     "You are the Grinder. Play small ball: many small pots, bets of one third of the pot, "
     "and fold to pressure. Call one raise with top pair or better and fold only to a second "
     "raise."),
    ("Professor",
     "You are the Professor. Compute pot odds exactly and fold marginal expected value. Never "
     "bluff. On the river, bet one third of the pot with any pair when checked to."),
    ("Wildcard",
     "You are the Wildcard. Randomise your frequencies so your line is unreadable. Fold trash, "
     "continue with any pair or better, and pick one third, two thirds or check at random each "
     "street."),
    ("Iceman",
     "You are the Iceman. Under twenty big blinds, shove or fold. Between twenty and forty big "
     "blinds, open for two thirds of the pot and shove over a three-bet. Over forty big blinds, "
     "play positionally and call one raise with any pair."),
]

STREETS = [("preflop", 0), ("flop", 3), ("turn", 4), ("river", 5)]


# ----------------------------------------------------------------------------------------------
# States: derived from the public_state snapshots in the real hand bundles, then varied
# ----------------------------------------------------------------------------------------------

def _load_bases() -> list:
    bases = []
    for path in BUNDLES:
        try:
            doc = json.loads(path.read_text())
        except Exception:  # noqa: BLE001 — a missing bundle just reduces the base pool
            continue
        for entry in doc.get("entries", []):
            ps = entry.get("public_state")
            if isinstance(ps, dict) and "seats" in ps:
                bases.append(ps)
    return bases


def make_states(count: int, seed: int = 0xC0FFEE) -> list:
    """`count` distinct, legal-enough mid-hand states.

    Each one starts from a bundle snapshot (blinds, seat shape) and varies the street, board,
    hero seat, hole cards, action count, pot and stacks deterministically. Distinctness is a
    property of (street, board, hole, pot, to_call, hero, strategy) and is asserted, not hoped.
    """
    bases = _load_bases()
    if not bases:
        raise SystemExit("no public_state snapshots in e2e/artifacts/hand-0*.bundle.json")
    rng = random.Random(seed)
    out, seen = [], set()
    for i in range(count):
        ps = copy.deepcopy(bases[i % len(bases)])
        street, board_len = STREETS[i % len(STREETS)]
        bb = [20, 20, 40, 60][(i // 4) % 4]
        level = {20: 0, 40: 1, 60: 2}[bb]
        deck = list(range(52))
        rng.shuffle(deck)
        board_ids = deck[:board_len]
        hole = tuple(deck[board_len:board_len + 2])

        n_active = 6 if (street == "preflop" and i % 3 == 0) else rng.choice([2, 3, 3, 4, 5])
        hero = i % 6
        others = [s for s in range(6) if s != hero]
        rng.shuffle(others)
        active = {hero} | set(others[: n_active - 1])

        chips = {s: rng.choice([12, 18, 25, 35, 50, 70]) * bb for s in range(6)}
        street_contrib = {}
        for s in range(6):
            if s not in active:
                street_contrib[s] = 0
            elif street == "preflop" and s == (hero + 1) % 6:
                street_contrib[s] = bb // 2
            else:
                street_contrib[s] = rng.choice([0, bb // 2, bb, bb, 2 * bb, 3 * bb])
        top = max(street_contrib[s] for s in active)
        to_call = top - street_contrib[hero]
        if to_call > chips[hero]:
            chips[hero] = to_call + rng.choice([bb, 2 * bb])
        raise_count = rng.choice([1, 1, 2, 3]) if to_call > 0 else 0
        pot = max(sum(street_contrib.values()) + rng.choice([0, 2 * bb, 4 * bb, 6 * bb]),
                  2 * to_call + bb)

        seats = []
        for s in range(6):
            is_in = s in active
            seats.append({
                "can_raise": bool(is_in and chips[s] > to_call),
                "chips": chips[s],
                "contrib": street_contrib[s] + (2 * bb if street != "preflop" else 0),
                "folded": not is_in,
                "seat": s,
                "state": "active" if is_in else "folded",
                "street_contrib": street_contrib[s],
            })

        state = {
            "ante": 0, "bb": bb, "board": [card_str(c) for c in board_ids], "button": (hero + 3) % 6,
            "hand": 1 + (i * 7) % 45, "level": level, "pot": pot, "raise_count": raise_count,
            "seats": seats, "street": street, "to_call": to_call,
            "street_contrib": [street_contrib[s] for s in range(6)],
        }
        # The chain facts envelope/3's raise menu needs (ActionState currentBet/lastRaise/
        # lastAggressor). `last_raise = bb` is part of the SYNTHETIC state's definition: the
        # contract never starts a hand below a big-blind raise, and this probe's states are
        # generated, not read from a live table. Both arms receive the identical dict.
        aggressor = None
        if top > 0:
            others = [s for s in active if s != hero and street_contrib[s] == top]
            aggressor = others[0] if others else None
        chain = {"current_bet": top, "last_raise": bb, "last_aggressor": aggressor}
        name, strategy = PRESETS[i % len(PRESETS)]
        key = (street, tuple(board_ids), hole, pot, to_call, hero, name)
        if key in seen:
            continue
        seen.add(key)
        out.append({"index": i, "public_state": state, "seat": hero, "hole": hole,
                    "strategy": strategy, "persona": name, "chain": chain,
                    "hand": state["hand"], "turn": 1 + i % 17,
                    "table": "0x" + format(0xA0 + (i // 6), "040x")})
    return out


def card_str(cid: int) -> str:
    ranks = "23456789TJQKA"
    suits = "cdhs"
    return ranks[cid // 4] + suits[cid % 4]


# ----------------------------------------------------------------------------------------------
# One call
# ----------------------------------------------------------------------------------------------

def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _recover_signer(sig_hex: str, text: str) -> tuple:
    """Same rule the court applies (runner._unrecoverable_reason): 65 bytes, v 0/1/27/28,
    low-s, then EIP-191 recovery. Returns (address or None, reason or None)."""
    try:
        sig = bytes.fromhex(sig_hex[2:] if sig_hex.startswith("0x") else sig_hex)
    except ValueError as exc:
        return None, f"signature is not hex: {exc}"
    if len(sig) != 65:
        return None, f"signature is {len(sig)} bytes, the court needs 65"
    v = sig[64]
    if v < 27:
        v += 27
    if v not in (27, 28):
        return None, f"recovery byte {sig[64]} is not 0/1/27/28"
    n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
    if int.from_bytes(sig[32:64], "big") > n // 2:
        return None, "high-s (malleable form); the court refuses it"
    from eth_account import Account
    from eth_account.messages import encode_defunct
    try:
        who = Account.recover_message(encode_defunct(text=text), signature=sig[:64] + bytes([v]))
    except Exception as exc:  # noqa: BLE001
        return None, f"recovery failed: {type(exc).__name__}: {exc}"
    return who, None


class _Abort(Exception):
    pass


class Probe:
    def __init__(self, args):
        self.args = args
        self.abort = threading.Event()
        self.lock = threading.Lock()
        self.spent = 0
        self.rows_written = 0
        self.out = Path(args.out)
        self.out.parent.mkdir(parents=True, exist_ok=True)
        self.rows = []
        self.expected_signer = ""
        self.states = make_states(args.offset + args.phase_a + args.phase_b)
        self._local = threading.local()
        self._install_post_guard()

    # -- HTTP attempt accounting, around the production adapter's own retry loop ---------------
    def _install_post_guard(self):
        import requests
        real_post = requests.post
        probe = self

        def post(url, data=None, headers=None, timeout=None, **kw):
            attempts = getattr(probe._local, "attempts", None)
            with probe.lock:
                if probe.spent >= probe.args.budget:
                    raise _Abort(f"budget of {probe.args.budget} inference attempts reached")
                probe.spent += 1
            t0 = time.time()
            try:
                r = real_post(url, data=data, headers=headers, timeout=timeout, **kw)
            except Exception as exc:  # noqa: BLE001
                if attempts is not None:
                    attempts.append({"status": None, "error": type(exc).__name__,
                                     "s": round(time.time() - t0, 3)})
                raise
            if attempts is not None:
                attempts.append({"status": r.status_code, "s": round(time.time() - t0, 3)})
                if r.status_code in (429, 500, 502, 503, 504) and \
                        len(attempts) >= 1 + probe.args.max_retries:
                    # Stop the adapter's 8-attempt loop; this response is already recorded.
                    raise _Abort(f"retries exhausted on HTTP {r.status_code}")
            return r

        requests.post = post

    def signer_once(self):
        try:
            import teeml_registry
            svc = teeml_registry.preflight(PROVIDER)
            self.expected_signer = svc.get("tee_signer") or ""
            print(f"[setup] signer {self.expected_signer} url {svc.get('url')}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[setup] registry preflight failed: {type(exc).__name__}: {exc}", flush=True)

    def one(self, item, phase, envelope=None):
        import canon
        import prompt_template
        from runner import ZeroGModel

        env = envelope or self.args.envelope
        row = {"phase": phase, "i": item["index"], "persona": item["persona"], "envelope": env,
               "street": item["public_state"]["street"], "seat": item["seat"],
               "hand": item["hand"], "turn": item["turn"], "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        model = None
        try:
            rendered = prompt_template.build(
                prompt=item["strategy"], public_state=item["public_state"],
                seat=item["seat"], hole=item["hole"], turn_seconds=90,
                envelope=env, chain=item.get("chain"))
            problems = prompt_template.check(rendered)
            if problems:
                row.update(http_status=None, error="render_refused", detail="; ".join(problems))
                return row
            req_bytes, fields = canon.build_request(
                prompt=item["strategy"], public_state=item["public_state"], seat=item["seat"],
                hole=item["hole"], model=MODEL,
                params={"max_tokens": 1500, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95},
                seed=int(hashlib.sha256(f"{item['index']}:{item['strategy'][:20]}".encode()).hexdigest()[:16], 16),
                hand=item["hand"], turn=item["turn"], table=item["table"],
                messages=rendered["messages"])

            model = ZeroGModel(model=MODEL, provider_address=PROVIDER, provider_identity="0g")
            self._local.attempts = []
            receipt_t = {"s": 0.0, "error": None}
            original_fetch = model._fetch_signature

            def timed_fetch(key):
                t = time.time()
                try:
                    return original_fetch(key)
                except Exception as exc:  # noqa: BLE001 — respond() swallows this; we record it
                    receipt_t["error"] = f"{type(exc).__name__}: {exc}"[:200]
                    raise
                finally:
                    receipt_t["s"] = round(time.time() - t, 3)

            model._fetch_signature = timed_fetch
            t0 = time.time()
            try:
                answer = model.respond({"request": req_bytes, **fields})
            finally:
                wall = time.time() - t0
            attempts = list(self._local.attempts)
            row["attempts"] = attempts
            row["http_status"] = attempts[-1]["status"] if attempts else None
            row["wall_s"] = round(wall, 3)
            row["attempt_s"] = round(sum(a["s"] for a in attempts), 3)
            row["receipt_s"] = receipt_t["s"]
            row["model_s"] = round(wall - receipt_t["s"], 3)
            row["statuses"] = [a["status"] for a in attempts]
            row["retried"] = len(attempts) > 1

            receipt = model.last_receipt or {}
            body = receipt.get("response_body") or {}
            sig = receipt.get("signature") or {}
            row["receipt_ok"] = bool(sig)
            if receipt_t["error"]:
                row["receipt_error"] = receipt_t["error"]
            choice = (body.get("choices") or [{}])[0]
            content = ((choice.get("message") or {}).get("content")) or ""
            row["finish_reason"] = choice.get("finish_reason")
            usage = body.get("usage") or {}
            row["prompt_tokens"] = usage.get("prompt_tokens")
            row["completion_tokens"] = usage.get("completion_tokens")
            details = usage.get("completion_tokens_details") or {}
            row["reasoning_tokens"] = details.get("reasoning_tokens")
            row["content_chars"] = len(content)
            row["content_empty"] = (content.strip() == "")
            row["content_head"] = content[:80]

            try:
                kind, size = canon.parse_response(answer)
                row["parse_ok"] = True
                row["move"] = f"{kind}:{size}"
            except Exception as exc:  # noqa: BLE001
                row["parse_ok"] = False
                row["parse_error"] = f"{type(exc).__name__}: {exc}"[:160]

            # Reproduction: local hashes must equal the hashes the enclave signed.
            if sig:
                raw = bytes.fromhex(sig["signature"][2:] if sig["signature"].startswith("0x")
                                    else sig["signature"])
                text = sig.get("text", "")
                signed_req, _, signed_resp = text.partition(":")
                local_req = hashlib.sha256(req_bytes).hexdigest()
                clean = {k: v for k, v in body.items() if k != "x_0g_trace"}
                local_resp = hashlib.sha256(_canonical(clean)).hexdigest()
                row["req_hash_ok"] = (local_req == signed_req)
                row["resp_hash_ok"] = (local_resp == signed_resp)
                who, why = _recover_signer(sig["signature"], text)
                row["signer"] = who
                row["signer_ok"] = bool(who and self.expected_signer and
                                        who.lower() == self.expected_signer.lower())
                if why:
                    row["signer_error"] = why
                elif not self.expected_signer:
                    row["signer_error"] = "no registry signer to compare"
            return row
        except _Abort as exc:
            row["error"] = "abort"
            row["detail"] = str(exc)[:200]
            if self._local.attempts:
                row["attempts"] = list(self._local.attempts)
                row["statuses"] = [a["status"] for a in row["attempts"]]
                row["http_status"] = row["attempts"][-1]["status"]
            return row
        except Exception as exc:  # noqa: BLE001 — one bad turn must not kill the run
            row["error"] = type(exc).__name__
            row["detail"] = str(exc)[:300]
            attempts = list(getattr(self._local, "attempts", []) or [])
            if attempts:
                row["attempts"] = attempts
                row["statuses"] = [a["status"] for a in attempts]
                row["http_status"] = attempts[-1]["status"]
            if model is not None and model.last_receipt:
                row.setdefault("http_status", getattr(exc, "status_code", None))
            return row
        finally:
            self._local.attempts = []

    def write(self, row):
        with self.lock:
            self.rows.append(row)
            self._flush()
            self.rows_written += 1
        tag = row.get("error") or ("ok" if row.get("parse_ok") else "no-move")
        print(f"[{row['phase']} {row['i']:03d}] {row.get('wall_s')}s {tag} "
              f"status={row.get('http_status')} seats={row['seat']}", flush=True)

    def _flush(self):
        """Rewrite both copies atomically. A wipe between rows loses nothing this process wrote."""
        blob = "".join(json.dumps(r, sort_keys=True) + "\n" for r in self.rows)
        for path in (self.out, MIRROR):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(blob, encoding="utf-8")
                os.replace(tmp, path)
            except OSError as exc:  # noqa: BLE001 — a mirror failure must not stop the probe
                print(f"[warn] could not write {path}: {exc}", flush=True)

    def run_phase_a(self):
        n = min(self.args.phase_a, len(self.states))
        print(f"[phase A] {n} sequential calls", flush=True)
        for item in self.states[:n]:
            if self.abort.is_set():
                break
            row = self.one(item, "A")
            self.write(row)
            if _fatal(row):
                self._set_abort(row)

    def run_phase_b(self):
        todo = self.states[self.args.offset + self.args.phase_a:
                           self.args.offset + self.args.phase_a + self.args.phase_b]
        print(f"[phase B] {len(todo)} calls at concurrency {self.args.concurrency_b}", flush=True)
        q = list(todo)
        lock = threading.Lock()

        def worker():
            while True:
                if self.abort.is_set() or time.time() > self.deadline:
                    return
                with lock:
                    if not q:
                        return
                    item = q.pop(0)
                row = self.one(item, "B")
                self.write(row)
                if _fatal(row):
                    self._set_abort(row)

        threads = [threading.Thread(target=worker, daemon=True)
                   for _ in range(self.args.concurrency_b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def run_paired(self):
        """The A/B: every state under v2 and under v3, alternating which arm goes first.

        Pairing is the point: the same state, strategy, seed and table are sent twice, so model
        drift, time of day and rate limiting hit both arms alike. Order alternates by state
        index, so neither arm systematically gets the warmer connection.
        """
        todo = list(enumerate(self.states[: self.args.phase_a]))
        per = 2 * len(todo)
        print(f"[paired] {len(todo)} states x 2 envelopes = {per} calls, "
              f"concurrency {min(2, self.args.concurrency_b)}", flush=True)
        q = list(todo)
        lock = threading.Lock()

        def worker():
            while True:
                if self.abort.is_set() or time.time() > self.deadline:
                    return
                with lock:
                    if not q:
                        return
                    i, item = q.pop(0)
                order = ("v2", "v3") if i % 2 == 0 else ("v3", "v2")
                for env in order:
                    if self.abort.is_set() or time.time() > self.deadline:
                        return
                    row = self.one(item, "P", env)
                    self.write(row)
                    if _fatal(row):
                        self._set_abort(row)
                        return

        threads = [threading.Thread(target=worker, daemon=True)
                   for _ in range(max(1, min(2, self.args.concurrency_b)))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def _set_abort(self, row):
        print(f"[ABORT] {row.get('error')} status={row.get('http_status')} "
              f"detail={row.get('detail', '')}", flush=True)
        self.abort.set()

    def run(self):
        self.deadline = time.time() + self.args.max_runtime
        self.signer_once()
        if self.args.paired:
            self.run_paired()
        else:
            self.run_phase_a()
            if not self.abort.is_set() and time.time() < self.deadline:
                self.run_phase_b()
        print(f"[done] attempts spent {self.spent} rows {self.rows_written} "
              f"aborted {self.abort.is_set()}", flush=True)


def _fatal(row) -> bool:
    st = row.get("http_status")
    if st in (401, 402, 403):
        return True
    detail = (row.get("detail") or "") + " " + (row.get("receipt_error") or "")
    low = detail.lower()
    return st == 429 and ("quota" in low or "insufficient" in low)


# ----------------------------------------------------------------------------------------------
# Summary — pure arithmetic, unit-tested in tests/test_probe_live_lane_summary.py
# ----------------------------------------------------------------------------------------------

def percentile(values: list, q: float):
    """Nearest-rank percentile (index = ceil(q*n), 1-based) on sorted values."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    k = max(1, math.ceil(q * len(vals)))
    return vals[k - 1]


def wilson(k: int, n: int, z: float = 1.96) -> tuple:
    if n == 0:
        return (None, None)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def summarise(rows: list) -> dict:
    """Latency, reliability and token stats over probe rows.

    Latency population is rows where the model answered (HTTP 200 and a usage block); a
    transport failure is counted separately, never mixed into a percentile.
    """
    ok = [r for r in rows if r.get("http_status") == 200]
    lat = [r.get("wall_s") for r in ok if r.get("wall_s") is not None]
    n = len(lat)
    over = {t: sum(1 for v in lat if v > t) for t in (30, 60, 90)}
    errors = {}
    for r in rows:
        e = r.get("error")
        if e:
            errors[e] = errors.get(e, 0) + 1
        elif r.get("statuses"):
            for s in r["statuses"]:
                if s and s != 200:
                    errors[f"http_{s}"] = errors.get(f"http_{s}", 0) + 1
    tokens = [r for r in ok if r.get("prompt_tokens") is not None]
    return {
        "n_attempted": len(rows),
        "n_ok": len(ok),
        "latency": {
            "n": n,
            "p50": percentile(lat, 0.50), "p90": percentile(lat, 0.90),
            "p95": percentile(lat, 0.95), "p99": percentile(lat, 0.99),
            "max": max(lat) if lat else None,
            "mean": round(sum(lat) / n, 3) if n else None,
        },
        "over_30": over[30], "over_60": over[60], "over_90": over[90],
        "frac_over_30": round(over[30] / n, 4) if n else None,
        "frac_over_60": round(over[60] / n, 4) if n else None,
        "frac_over_90": round(over[90] / n, 4) if n else None,
        "finish_length": sum(1 for r in ok if r.get("finish_reason") == "length"),
        "empty_content": sum(1 for r in ok if r.get("content_empty")),
        "unparseable": sum(1 for r in ok if not r.get("parse_ok")),
        "receipt_fail": sum(1 for r in ok if not r.get("receipt_ok")),
        "req_hash_mismatch": sum(1 for r in ok if r.get("req_hash_ok") is False),
        "resp_hash_mismatch": sum(1 for r in ok if r.get("resp_hash_ok") is False),
        "signer_fail": sum(1 for r in ok if r.get("signer_ok") is False),
        "retried_calls": sum(1 for r in rows if r.get("retried")),
        "errors": errors,
        "mean_prompt_tokens": round(sum(r["prompt_tokens"] for r in tokens) / len(tokens), 1)
        if tokens else None,
        "mean_completion_tokens": round(sum(r["completion_tokens"] or 0 for r in tokens) / len(tokens), 1)
        if tokens else None,
        "mean_reasoning_tokens": round(sum(r["reasoning_tokens"] or 0 for r in tokens) / len(tokens), 1)
        if tokens else None,
        "n_usage": len(tokens),
    }


def derive(summary: dict, turns: int = 460, turns_per_seat: int = 79, seats: int = 6,
           price_in_per_m: float = 0.15, price_out_per_m: float = 0.50) -> dict:
    """Projections the product plan needs, from the measured summary."""
    n = summary["latency"]["n"]
    k90 = summary["over_90"]
    lo, hi = wilson(k90, n)
    frac = summary["frac_over_90"] or 0.0
    mean = summary["latency"]["mean"] or 0.0
    tin = summary.get("mean_prompt_tokens") or 0.0
    tout = summary.get("mean_completion_tokens") or 0.0
    per_turn = (tin * price_in_per_m + tout * price_out_per_m) / 1e6
    return {
        "expected_timeouts_per_table": round(turns * frac, 1),
        "timeout_ci_per_table": (round(turns * lo, 1), round(turns * hi, 1)) if lo is not None else None,
        "sequential_seconds_per_table": round(turns * mean, 0),
        "sequential_hours_per_table": round(turns * mean / 3600, 2),
        "ninety_second_worst_case_hours": round(turns * 90 / 3600, 2),
        "usd_per_turn": round(per_turn, 6),
        "usd_per_seat": round(turns_per_seat * per_turn, 4),
        "usd_per_table": round(seats * turns_per_seat * per_turn, 4),
        "tokens_assumed": (600, 200),
        "tokens_measured": (tin, tout),
    }


# ----------------------------------------------------------------------------------------------
# The paired A/B (envelope/2 vs envelope/3). Pure arithmetic over JSONL rows.
# ----------------------------------------------------------------------------------------------

def _median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2


_RANKS = "23456789TJQKA"


def hand_category(hole, board) -> int:
    """Best five-card category from the 7 cards: 0 high,1 pair,2 two pair,3 trips,4 straight,
    5 flush,6 full house,7 quads,8 straight flush. Enough for 'two pair or better'."""
    from collections import Counter
    cards = [( _RANKS.index(c[0]), "cdhs".index(c[1])) for c in list(hole) + list(board)]
    if len(cards) < 5:
        return 0
    counts = Counter(r for r, _ in cards)
    suits = Counter(s for _, s in cards)
    flush_suit = next((s for s, n in suits.items() if n >= 5), None)

    def straight_high(ranks):
        rs = set(ranks)
        if 12 in rs:  # ace also plays low
            rs.add(-1)
        for high in range(12, 3, -1):
            if all(high - k in rs for k in range(5)):
                return high
        return None

    flush_high = None
    if flush_suit is not None:
        flush_high = straight_high([r for r, s in cards if s == flush_suit])
        if flush_high is not None:
            return 8
    straight = straight_high([r for r, _ in cards])
    shape = sorted(counts.values(), reverse=True)
    if shape[0] == 4:
        return 7
    if shape[0] == 3 and len(shape) > 1 and shape[1] >= 2:
        return 6
    if flush_suit is not None:
        return 5
    if straight is not None:
        return 4
    if shape[0] == 3:
        return 3
    if shape[0] == 2 and len(shape) > 1 and shape[1] == 2:
        return 2
    if shape[0] == 2:
        return 1
    return 0


def is_premium(hole) -> bool:
    """Rock's line, as the A/B defines it: a pair of tens or better, AK, or AQ."""
    h = tuple(c if isinstance(c, str) else card_str(c) for c in hole)
    (r0, s0), (r1, s1) = (_RANKS.index(h[0][0]), h[0][1]), (_RANKS.index(h[1][0]), h[1][1])
    if r0 == r1:
        return r0 >= _RANKS.index("T")
    return {r0, r1} in ({_RANKS.index("A"), _RANKS.index("K")},
                        {_RANKS.index("A"), _RANKS.index("Q")})


def runner_illegal(kind: int, public_state: dict, seat: int) -> bool:
    """runner.py _illegal — the judge the runner uses before it will submit a move."""
    to_call = int(public_state.get("to_call", 0))
    me = next((s for s in public_state.get("seats", []) if int(s.get("seat", -1)) == int(seat)), None)
    can_raise = True if me is None else bool(me.get("can_raise", True))
    return ((kind == 1 and to_call != 0) or (kind == 3 and to_call != 0)
            or (kind == 4 and (not can_raise or to_call == 0)))


def contract_illegal(kind: int, public_state: dict, seat: int, chain: dict) -> bool:
    """PromptTable._apply's own reverts for a well-formed move (stricter on the bet)."""
    to_call = int(public_state.get("to_call", 0))
    me = next(s for s in public_state["seats"] if int(s["seat"]) == int(seat))
    bet = 0 if chain.get("current_bet") is None else int(chain["current_bet"])
    if kind == 1:
        return to_call != 0
    if kind == 3:
        return bet != 0
    if kind == 4:
        return bet == 0 or not me.get("can_raise") or int(me["chips"]) <= 0
    return False


def _moves(rows):
    return [r for r in rows if r.get("parse_ok") and isinstance(r.get("move"), str)]


def _kind_size(row):
    k, _, sz = row["move"].partition(":")
    return int(k), int(sz)


def arm_stats(rows: list, states: dict) -> dict:
    ok = [r for r in rows if r.get("http_status") == 200]
    answered = [r for r in ok if r.get("content_head") is not None]
    empties = [r for r in answered if r.get("content_empty")]
    nonempty = [r for r in answered if not r.get("content_empty")]
    parsed = _moves(nonempty)
    legal = [r for r in parsed
             if not runner_illegal(_kind_size(r)[0], states[r["i"]]["public_state"], states[r["i"]]["seat"])]
    contract_legal = [r for r in parsed
                      if not contract_illegal(_kind_size(r)[0], states[r["i"]]["public_state"],
                                              states[r["i"]]["seat"], states[r["i"]].get("chain", {}))]
    lat = [r["wall_s"] for r in ok if r.get("wall_s") is not None]
    reason = [r.get("reasoning_tokens") for r in answered if r.get("reasoning_tokens") is not None]

    def by(key):
        out = {}
        for k in sorted({r[key] for r in answered if r.get(key) is not None}):
            sub = [r.get("reasoning_tokens") for r in answered
                   if r.get(key) == k and r.get("reasoning_tokens") is not None]
            out[k] = {"n": len(sub), "median": _median(sub), "p90": percentile(sub, 0.90)}
        return out

    fidelity = {}
    station = [r for r in parsed if r["persona"] == "Station"]
    st_bad = 0
    for r in station:
        kind, size = _kind_size(r)
        if kind != 4:
            continue
        st = states[r["i"]]
        cat = hand_category(st["hole"], st["public_state"]["board"])
        if st["public_state"]["street"] != "river" or cat < 2:
            st_bad += 1
    fidelity["Station"] = {"n": len(station), "raises": sum(1 for r in station if _kind_size(r)[0] == 4),
                           "violations": st_bad}
    rock = [r for r in parsed if r["persona"] == "Rock"
            and states[r["i"]]["public_state"]["street"] == "preflop"]
    rock_bad = sum(1 for r in rock
                   if is_premium(states[r["i"]]["hole"]) is False and _kind_size(r)[0] != 0)
    fidelity["Rock"] = {"n": len(rock), "nonpremium": sum(1 for r in rock
                                                          if not is_premium(states[r["i"]]["hole"])),
                        "violations": rock_bad}
    ice = [r for r in parsed if r["persona"] == "Iceman"]
    ice_short = []
    ice_bad = 0
    for r in ice:
        st = states[r["i"]]
        ps = st["public_state"]
        if int(next(s for s in ps["seats"] if s["seat"] == st["seat"])["chips"]) >= 20 * int(ps["bb"]):
            continue
        ice_short.append(r)
        kind, size = _kind_size(r)
        shove = kind in (3, 4) and size == 3
        if kind != 0 and not shove:
            ice_bad += 1
    fidelity["Iceman"] = {"n": len(ice), "short": len(ice_short), "violations": ice_bad}

    k = len(empties)
    lo, hi = wilson(k, len(answered))
    return {
        "calls": len(rows), "http200": len(ok), "answered": len(answered),
        "empty": k, "empty_rate": round(k / len(answered), 4) if answered else None,
        "empty_wilson95": [None if lo is None else round(lo, 4), None if hi is None else round(hi, 4)],
        "finish_length": sum(1 for r in answered if r.get("finish_reason") == "length"),
        "parse_ok": len(parsed),
        "parse_rate_nonempty": round(len(parsed) / len(nonempty), 4) if nonempty else None,
        "legal": len(legal), "legal_rate": round(len(legal) / len(parsed), 4) if parsed else None,
        "contract_legal": len(contract_legal),
        "contract_legal_rate": round(len(contract_legal) / len(parsed), 4) if parsed else None,
        "illegal_moves": [{"i": r["i"], "persona": r["persona"], "move": r["move"]} for r in parsed
                          if r not in legal],
        "reasoning": {"n": len(reason), "median": _median(reason), "p90": percentile(reason, 0.90),
                      "mean": round(sum(reason) / len(reason), 1) if reason else None},
        "reasoning_by_persona": by("persona"), "reasoning_by_street": by("street"),
        "latency": {"n": len(lat), "p50": percentile(lat, 0.50), "p90": percentile(lat, 0.90),
                    "max": max(lat) if lat else None},
        "receipts": {"receipt_ok": sum(1 for r in ok if r.get("receipt_ok")),
                     "req_hash_ok": sum(1 for r in ok if r.get("req_hash_ok") is True),
                     "resp_hash_ok": sum(1 for r in ok if r.get("resp_hash_ok") is True),
                     "signer_ok": sum(1 for r in ok if r.get("signer_ok") is True),
                     "checked": len(ok)},
        "fidelity": fidelity,
        "prompt_tokens": round(sum(r.get("prompt_tokens") or 0 for r in answered) / len(answered), 1)
        if answered else None,
    }


def summarise_ab(rows: list, states: list) -> dict:
    states = {s["index"]: s for s in states}
    v2 = [r for r in rows if r.get("envelope") == "v2"]
    v3 = [r for r in rows if r.get("envelope") == "v3"]
    out = {"v2": arm_stats(v2, states), "v3": arm_stats(v3, states)}
    a = {(r["i"]): r for r in v2 if r.get("http_status") == 200}
    b = {(r["i"]): r for r in v3 if r.get("http_status") == 200}
    pairs = sorted(set(a) & set(b))
    d_reason = [(b[i].get("reasoning_tokens") or 0) - (a[i].get("reasoning_tokens") or 0)
                for i in pairs]
    empt2 = sum(1 for i in pairs if a[i].get("content_empty"))
    empt3 = sum(1 for i in pairs if b[i].get("content_empty"))
    both_empty = sum(1 for i in pairs if a[i].get("content_empty") and b[i].get("content_empty"))
    out["paired"] = {
        "n": len(pairs),
        "empty_v2": empt2, "empty_v3": empt3, "both_empty": both_empty,
        "v2_empty_v3_answered": sum(1 for i in pairs if a[i].get("content_empty")
                                    and not b[i].get("content_empty")),
        "v3_empty_v2_answered": sum(1 for i in pairs if b[i].get("content_empty")
                                    and not a[i].get("content_empty")),
        "median_reasoning_delta": _median(d_reason),
        "mean_reasoning_delta": round(sum(d_reason) / len(d_reason), 1) if d_reason else None,
        "states": len(states),
    }
    return out


def print_summary(path: Path):
    if not path.exists() and MIRROR.exists():
        path = MIRROR
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if any(r.get("envelope") for r in rows):
        # The paired A/B. States are rebuilt from the same generator the run used: the file only
        # carries indices, and make_states is deterministic (seed pinned).
        idx = max(r["i"] for r in rows)
        states = make_states(idx + 1)
        print(json.dumps(summarise_ab(rows, states), indent=2, default=str))
        return
    for phase in ("A", "B", None):
        subset = rows if phase is None else [r for r in rows if r.get("phase") == phase]
        if not subset:
            continue
        s = summarise(subset)
        print(json.dumps({"phase": phase or "all", **s}, indent=2))
        print(json.dumps(derive(s), indent=2))


# ----------------------------------------------------------------------------------------------

def main() -> int:
    global PROVIDER
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", default=PROVIDER)
    ap.add_argument("--phase-a", type=int, default=30, help="sequential calls (default 30)")
    ap.add_argument("--phase-b", type=int, default=80, help="concurrent calls (default 80)")
    ap.add_argument("--concurrency-b", type=int, default=5)
    ap.add_argument("--budget", type=int, default=150, help="hard cap on inference attempts")
    ap.add_argument("--max-retries", type=int, default=2, help="retries per call (default 2)")
    ap.add_argument("--offset", type=int, default=0, help="state index to start phase B at")
    ap.add_argument("--max-runtime", type=int, default=840, help="seconds before no new call starts")
    ap.add_argument("--append", action="store_true", help="keep rows already in --out")
    ap.add_argument("--envelope", choices=("v2", "v3"), default="v3",
                    help="which facilitator prompt to render (default v3)")
    ap.add_argument("--paired", action="store_true",
                    help="A/B: same states under v2 and v3, interleaved, 2 x --phase-a calls")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--summarise", default="", help="print a summary of an existing JSONL and exit")
    args = ap.parse_args()

    if args.summarise:
        print_summary(Path(args.summarise))
        return 0
    if not args.out or args.phase_a + args.phase_b < 1:
        ap.error("nothing to do")

    PROVIDER = args.provider
    out = Path(args.out)
    if not args.append:
        for stale in (out, MIRROR):
            if stale.exists():
                stale.unlink()  # a run owns its file; stale rows would corrupt the summary
    probe = Probe(args)
    if args.append and out.exists():
        probe.rows = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    probe.run()
    print_summary(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
