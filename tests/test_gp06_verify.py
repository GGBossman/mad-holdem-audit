#!/usr/bin/env python3
"""GP-06 — third-party verification: pp-verify proves a clean game and catches every fraud.

The product claim (ADR-0002) is that a spectator can check, from public data alone, that every
recorded move came from the committed prompt, on the committed model, seeing only its own cards.
That claim is only worth something if the verifier both *passes* a correct game and *fails* a
tampered one — so this test does both, four times over.

What it does:
  * builds a small synthetic game (3 hands, 6 seats, deterministic seed) whose request bytes,
    response bytes, receipt hashes, per-hand chains and signatures are computed by
    tools/gen_verify_fixture.py from docs/BUILD-SPEC.md — not by importing canon.py or runner.py;
  * runs the real `pp-verify` executable on it and requires VERDICT: VERIFIED, exit 0;
  * plants four independent frauds one at a time, each internally consistent (hashes, chain and
    signature all rebuilt around the lie), and requires exactly the matching check to fail:
        (a) a request header carrying another seat's card      -> SILO  (F2)
        (b) a response prefix disagreeing with the recorded move -> MOVE  (F4)
        (c) a recorded reqHash that is not sha256(body)          -> REQ_HASH
        (d) an anchored chain that is not the chain of receipts  -> CHAIN
    plus (e) a receipt signed by the wrong key                    -> SIGNER (F3);
  * asserts the verifier imports nothing from canon/runner, and runs from a directory that
    contains neither — with its built-in pure-Python Keccak, so the check does not depend on a
    package being installed either.

The fixture's twelve requests were cross-checked once against canon.build_request (the runner's
assembler): they are byte-identical, so the two implementations of docs/BUILD-SPEC.md agree
without sharing code.

Run: python3 tests/test_gp06_verify.py        (offline; no chain, no network)
"""
import atexit
import contextlib
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PP = os.path.join(ROOT, "pp-verify")
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "verify_fixture.json")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import gen_verify_fixture as G  # noqa: E402  (our own spec implementation, not the runner's)

# The twelve checks, spelled here rather than imported, so a renamed or dropped check is a
# failure.
CODES = ("SEED", "DECK", "HEADER", "VIEW_ROOT", "REQ_HASH", "RESP_HASH",
         "MOVE", "SILO", "CHAIN", "SIGNER", "MODEL", "STATE")

# Built once: the clean game every fraud starts from (the planters deep-copy it).
BASE_GAME = G.build_game()


def run(args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd or ROOT, capture_output=True, text=True, env=env)


def verify(path, *extra):
    return run([sys.executable, PP, "--fixture", path, *extra])


def load_verifier():
    """Import pp-verify itself, for the pieces a subprocess cannot show you."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("pp_verify_module", PP)
    spec = importlib.util.spec_from_loader("pp_verify_module", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


# --------------------------------------------------------------------------------------------
# A loopback JSON-RPC node serving the fixture game, so live mode is exercised without a chain
# --------------------------------------------------------------------------------------------

def _sel(signature: str) -> str:
    return "0x" + G.keccak256(signature.encode())[:4].hex()


def _topic(signature: str) -> str:
    return "0x" + G.keccak256(signature.encode()).hex()


def start_fake_node(game: dict, hand_count_override: int | None = None,
                    verifier_table: str | None = None,
                    verifier_tee_signer: str | None = None,
                    verifier_broken: bool = False):
    """Serve the game's events and views over 127.0.0.1, the way PromptTable does.

    The court gets its own views too (`TABLE()`, `TEE_SIGNER()`), because R-09 made pp-verify read
    them: `verifier_table` / `verifier_tee_signer` answer as a court that does NOT govern this
    table, the defaults answer as the court this game was actually played under, and
    `verifier_broken` answers as an address that is no court at all.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    table = game["chain"]["table"]
    signer = game["chain"]["tee_signer"]
    verifier = game["chain"]["verifier"]
    chain = game["chain"]

    def hx(data: bytes) -> str:
        return "0x" + bytes(data).hex()

    def raw32(name):
        return bytes.fromhex(chain[name][2:])

    logs = [{
        "address": table, "topics": [_topic("Sealed(bytes32,uint8)")],
        "data": hx(G.enc(("bytes32", raw32("seed")), ("uint8", chain["button0"]))),
    }]
    for hand in game["hands"]:
        tagged = "0x" + hand["hand"].to_bytes(32, "big").hex()
        logs.append({"address": table,
                     "topics": [_topic("HandStarted(uint16,uint8,uint16,uint16,uint16)"), tagged],
                     "data": hx(G.enc(("uint8", hand["button"]), ("uint16", 10),
                                      ("uint16", 20), ("uint16", 0)))})
        for receipt in hand["receipts"]:
            logs.append({"address": table,
                         # v2 Acted carries the sigHash word the table anchored (A.2).
                         "topics": [_topic("Acted(uint16,uint16,uint8,uint8,uint8,uint32,uint32,"
                                           "bytes32,bytes32,bytes32)"), tagged],
                         "data": hx(G.enc(("uint16", receipt["turn"]), ("uint8", receipt["seat"]),
                                          ("uint8", receipt["kind"]), ("uint8", receipt["size"]),
                                          ("uint32", 0), ("uint32", 0),
                                          ("bytes32", bytes.fromhex(receipt["req_hash"][2:])),
                                          ("bytes32", bytes.fromhex(receipt["resp_hash"][2:])),
                                          ("bytes32", G.keccak256(bytes.fromhex(receipt["sig"][2:])))))})
        logs.append({"address": table,
                     "topics": [_topic("HandEnded(uint16,uint8[5],uint8,uint32[6],bytes32)"), tagged],
                     "data": hx(G.enc(("uint8[5]", hand["board"]), ("uint8", 1),
                                      ("uint32[6]", hand["chips"]),
                                      ("bytes32", bytes.fromhex(hand["chain"][2:]))))})
    for index, log in enumerate(logs):
        log.update({"blockNumber": "0x1", "blockHash": "0x" + "11" * 32,
                    "transactionHash": "0x" + "22" * 32, "transactionIndex": "0x0",
                    "logIndex": hex(index), "removed": False})

    def view_table(args: str):
        seat = int(args[0:64], 16) if args else 0
        hand_no = int(args[0:64], 16) if args else 0
        hand = next((h for h in game["hands"] if h["hand"] == hand_no), None)
        views = {
            "seats()": lambda: G.enc(("address[6]",
                                      [bytes.fromhex(s["wallet"][2:]) for s in game["seats"]])),
            # ADR-0017: the Commit struct is gone; the seat's digest and length have their own views.
            "promptHashOf(uint8)": lambda: G.enc(
                ("bytes32", bytes.fromhex(game["seats"][seat]["prompt_hash"][2:]))),
            "promptLenOf(uint8)": lambda: G.enc(
                ("uint16", game["seats"][seat]["prompt_len"])),
            "seed()": lambda: G.enc(("bytes32", raw32("seed"))),
            "button0()": lambda: G.enc(("uint8", chain["button0"])),
            "TEE_SIGNER()": lambda: G.enc(("address", bytes.fromhex(signer[2:]))),
            "MODEL_ID()": lambda: G.enc(("bytes32", raw32("model_id"))),
            "PARAMS_HASH()": lambda: G.enc(("bytes32", raw32("params_hash"))),
            "CANON_VERSION()": lambda: G.enc(("bytes32", raw32("canon_version"))),
            "boardOf(uint16)": lambda: G.enc(("uint8[5]", hand["board"])),
            "receiptChainOf(uint16)": lambda: G.enc(("bytes32", bytes.fromhex(hand["chain"][2:]))),
            "holeCards(uint16,uint8)": lambda: G.enc(
                ("uint8", hand["hole_cards"][int(args[64:128], 16)][0]),
                ("uint8", hand["hole_cards"][int(args[64:128], 16)][1])),
            "tier()": lambda: G.enc(("uint8", 0)),
            "settledAt()": lambda: G.enc(("uint64", 1)),
            "handCount()": lambda: G.enc(("uint16", hand_count_override
                                          if hand_count_override is not None
                                          else len(game["hands"]))),
        }
        return views

    def call(to: str, data: str) -> str:
        selector, args = data[:10], data[10:]
        if to.lower() == verifier.lower():
            if verifier_broken:
                raise ValueError(f"execution reverted: no function at {to}")
            # The court's own immutables. A DEFAULT here is the court that governs this table;
            # the overrides are the two R-09 mismatches.
            court = {
                "TABLE()": lambda: G.enc(("address", bytes.fromhex(
                    (verifier_table or table)[2:]))),
                "TEE_SIGNER()": lambda: G.enc(("address", bytes.fromhex(
                    (verifier_tee_signer or signer)[2:]))),
            }
            for signature, fn in court.items():
                if selector == _sel(signature):
                    return hx(fn())
            raise ValueError(f"unknown verifier call {to} {selector}")
        views = view_table(args)
        for signature, fn in views.items():
            if selector == _sel(signature):
                return hx(fn())
        raise ValueError(f"unknown call {to} {selector}")

    def handle(method, params):
        if method == "web3_clientVersion":
            return "mad-holdem/gp06-fake-node/1"
        if method == "eth_chainId":
            return hex(chain["chainId"])
        if method == "eth_blockNumber":
            return "0x10"
        if method == "eth_call":
            return call(params[0]["to"], params[0]["data"])
        if method == "eth_getLogs":
            flt = params[0]
            wanted = flt.get("address")
            wanted = {wanted.lower()} if isinstance(wanted, str) else {
                a.lower() for a in (wanted or [])}
            topics = flt.get("topics") or []
            out = []
            for log in logs:
                if wanted and log["address"].lower() not in wanted:
                    continue
                if any(want is not None and (want if isinstance(want, list) else [want]).count(
                        log["topics"][i] if i < len(log["topics"]) else None) == 0
                       for i, want in enumerate(topics)):
                    continue
                out.append(log)
            return out
        raise ValueError(f"unsupported method {method}")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                payload = {"jsonrpc": "2.0", "id": request["id"],
                           "result": handle(request["method"], request.get("params") or [])}
            except Exception as exc:  # noqa: BLE001 - a fake node reports its own confusion
                payload = {"jsonrpc": "2.0", "id": request["id"],
                           "error": {"code": -32000, "message": str(exc)}}
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"



_RESULTS = None


def prepared():
    """Build every fixture and run every verification once, concurrently.

    Eight independent verification processes are the same proof whether they run in sequence or
    side by side; side by side keeps the proof inside the suite's seconds budget.
    """
    global _RESULTS
    if _RESULTS is not None:
        return _RESULTS
    from concurrent.futures import ThreadPoolExecutor

    workdir = tempfile.mkdtemp(prefix="gp06-verify-")
    atexit.register(shutil.rmtree, workdir, ignore_errors=True)
    jobs = {"clean": [PP, "--fixture", FIXTURE],
            "clean_json": [sys.executable, PP, "--fixture", FIXTURE, "--json"]}
    unsigned = copy.deepcopy(BASE_GAME)
    del unsigned["chain"]["tee_signer"]
    jobs["no_signer"] = _write_job(workdir, "no-signer.json", unsigned)
    for name, plant in (("SILO", G.plant_silo_fraud), ("PROMPT", G.plant_prompt_fraud),
                        ("STRATEGY", G.plant_strategy_fraud),
                        ("MOVE", G.plant_move_fraud), ("REQ_HASH", G.plant_reqhash_fraud),
                        ("CHAIN", G.plant_chain_fraud), ("SIGNER", G.plant_signer_fraud)):
        jobs[name] = _write_job(workdir, f"{name}.json", plant(BASE_GAME), "--json")
    for name, mutate in G.MODEL_LIES.items():
        jobs[f"MODEL_{name}"] = _write_job(workdir, f"model-{name}.json",
                                           G.plant_model_fraud(BASE_GAME, mutate), "--json")
    for name, mutate in G.STATE_LIES.items():
        jobs[f"STATE_{name}"] = _write_job(workdir, f"state-{name}.json",
                                           G.plant_state_fraud(BASE_GAME, mutate), "--json")
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        _RESULTS = {name: result for name, result in
                    zip(jobs, pool.map(lambda argv: run(argv), jobs.values()))}
    _RESULTS["_paths"] = {name: argv[-2] if argv[-1] == "--json" else argv[-1]
                          for name, argv in jobs.items()}
    return _RESULTS


def _write_job(workdir, name, game, *extra):
    path = os.path.join(workdir, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(G.dumps(game))
    return [sys.executable, PP, "--fixture", path, *extra]


class TestCleanGame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = prepared()
        cls.payload = json.loads(cls.results["clean_json"].stdout)

    def test_checked_in_fixture_matches_the_generator(self):
        """The shipped fixture is the one the generator produces: no hand-edited bytes."""
        with open(FIXTURE, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), G.dumps(BASE_GAME))

    def test_clean_game_verifies(self):
        """The real executable, through its shebang, on the shipped fixture."""
        result = self.results["clean"]
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: VERIFIED", result.stdout)
        self.assertIn("pp-verify: 12 checks, 0 failed", result.stdout)
        for code in CODES:
            self.assertRegex(result.stdout, rf"(?m)^PASS\s+{code}\b")
        self.assertNotIn("FAIL", result.stdout)
        self.assertNotIn("SKIPPED", result.stdout)

    def test_json_report_is_machine_readable(self):
        result, payload = self.results["clean_json"], self.payload
        self.assertEqual(result.returncode, 0)
        self.assertEqual(payload["verdict"], "VERIFIED")
        self.assertEqual([c["code"] for c in payload["checks"]], list(CODES))
        self.assertTrue(all(c["status"] == "PASS" for c in payload["checks"]))
        self.assertEqual(payload["summary"], {"checks": 12, "failed": 0, "skipped": 0})
        self.assertEqual(payload["failed_codes"], [])
        self.assertEqual(payload["receipts"], 12)
        self.assertEqual(payload["hands"], 3)

    def test_no_signer_with_signatures_fails_the_signer_check(self):
        """AUD-5 F4: the publisher of a fixture cannot switch the signer check off.

        Every receipt here carries a signature. With no `tee_signer` the old verifier printed
        SKIPPED and VERIFIED, so a record could erase the only check that ties a response to the
        enclave by deleting one field. The check must fail closed instead.
        """
        result = self.results["no_signer"]
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("VERDICT: FRAUD (SIGNER)", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAIL\s+SIGNER\b")
        self.assertIn("but no TEE signer", result.stdout)

    def test_quiet_prints_the_summary_and_the_verdict_only(self):
        """--quiet is for a reader who wants the answer, not the workings."""
        verifier = load_verifier()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = verifier.main(["--fixture", FIXTURE, "--quiet"])
        text = buffer.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("VERDICT: VERIFIED", text)
        self.assertIn("pp-verify: 12 checks, 0 failed", text)
        self.assertNotRegex(text, r"(?m)^PASS\s")

    def test_verifier_runs_without_the_repository_or_pycryptodome(self):
        """Independence in the strong sense: no repo import, no C keccak, no cwd assumption."""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(PP, os.path.join(tmp, "pp-verify"))
            with open(os.path.join(tmp, "fixture.json"), "w", encoding="utf-8") as handle:
                handle.write(G.dumps(G.build_game(hands=1, turns=2)))
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            env["PP_VERIFY_PURE_KECCAK"] = "1"
            result = run([sys.executable, os.path.join(tmp, "pp-verify"),
                          "--fixture", os.path.join(tmp, "fixture.json")], cwd=tmp, env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("VERDICT: VERIFIED", result.stdout)


class TestFraudDetection(unittest.TestCase):
    """Each fraud is planted in its own copy of the clean game and verified by a real process."""

    @classmethod
    def setUpClass(cls):
        cls.results = prepared()

    def assert_fraud(self, name, code):
        result = self.results[name]
        payload = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(payload["verdict"], "FRAUD")
        self.assertEqual(payload["failed_codes"], [code],
                         f"expected only {code} to fail, got {payload['failed_codes']}")
        self.assertEqual(payload["summary"]["failed"], 1)
        failed = [c for c in payload["checks"] if c["status"] == "FAIL"]
        self.assertEqual([c["code"] for c in failed], [code])
        self.assertTrue(failed[0]["failures"], "a failing check must say why")
        return failed[0]

    def test_silo_fraud_is_caught(self):
        """(a) The model was shown a card the seat was never dealt — F2."""
        entry = self.assert_fraud("SILO", "SILO")
        self.assertIn("dealt card", entry["failures"][0])

    def test_prompt_fraud_is_caught(self):
        """A turn published with a prompt other than the seat's commitment — the ADR-0002 claim."""
        entry = self.assert_fraud("PROMPT", "SILO")
        self.assertIn("not the prompt", entry["failures"][0])

    def test_strategy_not_shown_to_the_model_is_caught(self):
        """The committed prompt is published, but the attested messages never contained it."""
        entry = self.assert_fraud("STRATEGY", "SILO")
        self.assertIn("never played", entry["failures"][0])

    def test_model_substitution_is_caught(self):
        """(g) A body claiming a model the table never committed to — CONTRACT-V2-SPEC D.18."""
        entry = self.assert_fraud("MODEL_model", "MODEL")
        self.assertIn("model", entry["failures"][0])

    def test_param_swap_is_caught(self):
        """(h) A body claiming inference params the table never committed to — D.18."""
        entry = self.assert_fraud("MODEL_params", "MODEL")
        self.assertIn("params", entry["failures"][0])

    def test_move_fraud_is_caught(self):
        """(b) A response whose MOVE prefix disagrees with the recorded move — F4."""
        entry = self.assert_fraud("MOVE", "MOVE")
        self.assertIn("but the table recorded", entry["failures"][0])

    def test_req_hash_fraud_is_caught(self):
        """(c) A recorded reqHash that is not sha256 of the published request.

        Under the bundle model this lie cannot be isolated: the anchored hash is what the leaf
        and the chain are built from, so a tampered reqHash also breaks the leaf it claims and
        the root it feeds. All three codes are honest findings; REQ_HASH must be one of them.
        """
        payload = json.loads(self.results["REQ_HASH"].stdout)
        self.assertEqual(self.results["REQ_HASH"].returncode, 1)
        self.assertIn("REQ_HASH", payload["failed_codes"])
        entry = next(c for c in payload["checks"] if c["code"] == "REQ_HASH")
        self.assertIn("sha256(request)", entry["failures"][0])
        self.assertIn("CHAIN", payload["failed_codes"], "the leaf and the root disagree too")

    def test_chain_fraud_is_caught(self):
        """(d) An anchored chain that is not the chain of the receipts."""
        entry = self.assert_fraud("CHAIN", "CHAIN")
        self.assertIn("not the anchored root", entry["failures"][0])

    def test_wrong_signer_is_caught(self):
        """(e) A receipt signed by a key that is not the table's TEE signer — F3."""
        entry = self.assert_fraud("SIGNER", "SIGNER")
        self.assertIn("not the table's TEE_SIGNER", entry["failures"][0])

    def test_public_state_lie_is_caught(self):
        """(f) A view that shows the model a pot it never had — R-07 / CONTRACT-V2-SPEC D.16.

        This is the check that was missing: every ``public_state`` field used to be copied into
        the request with the header's psr merely agreeing with itself, so an operator could tell
        the model anything about the table and pp-verify still printed VERIFIED. Each field is
        planted separately because a single planter cannot show which field is unguarded.
        """
        for name in G.STATE_LIES:
            label = f"STATE_{name}"
            payload = json.loads(self.results[label].stdout)
            self.assertEqual(self.results[label].returncode, 1,
                             f"{name}: a corrupted public_state still verified\n"
                             f"{self.results['_paths'][label]}")
            self.assertEqual(payload["verdict"], "FRAUD", name)
            self.assertIn("STATE", payload["failed_codes"],
                          f"{name}: expected a STATE finding, got {payload['failed_codes']}")
            entry = next(c for c in payload["checks"] if c["code"] == "STATE")
            self.assertIn(name, entry["failures"][0],
                          f"{name}: the finding must name the field: {entry['failures'][0]}")

    def test_fraud_verdict_names_the_code(self):
        """The one-line verdict a reader acts on names the failed check."""
        result = verify(prepared()["_paths"]["MOVE"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("VERDICT: FRAUD (MOVE)", result.stdout)
        self.assertIn("pp-verify: 12 checks, 1 failed", result.stdout)
        self.assertEqual(re.findall(r"(?m)^FAIL\s+(\w+)", result.stdout), ["MOVE"])


class TestAud5Detection(unittest.TestCase):
    """AUD-5 F1/F3/F5/F7 — checks that used to pass on a lie, or on nothing at all.

    Each test builds a record that is self-consistent (every hash, leaf, root and signature is
    rebuilt around the lie) and asserts the named check fails. Run against the pre-fix verifier
    they fail because the check passed; that is the reproduction.
    """

    @classmethod
    def setUpClass(cls):
        cls.m = load_verifier()

    def verify(self, game):
        return self.m.verify(game, {"mode": "fixture", "source": "test"})

    @staticmethod
    def rewrite(game, hand_index, receipt_index, mutate):
        """Rewrite a request body and rebuild every hash, leaf, root and signature around it."""
        receipt = game["hands"][hand_index]["receipts"][receipt_index]
        obj = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
        mutate(obj, receipt)
        receipt["body_hex"] = "0x" + G.cjson(obj).encode().hex()
        G.recompute(game, rewrite_recorded=True)
        return receipt

    def assert_fails(self, report, code, needle=None):
        failures = report.state[code]["failures"]
        self.assertEqual(report.status(code), "FAIL",
                         f"{code} did not fail; failures: {failures}")
        if needle is not None:
            self.assertIn(needle, " ".join(failures), failures)

    # ---- F1: SILO is structural, not a search over the joined text -------------------------

    def test_f1_messages_must_be_exactly_system_then_user(self):
        """A player message first, the system message second: not the canon-v6 envelope."""
        game = copy.deepcopy(BASE_GAME)

        def swap(obj, _receipt):
            obj["messages"] = [obj["messages"][1], obj["messages"][0]]

        self.rewrite(game, 0, 3, swap)
        report, _meta = self.verify(game)
        self.assert_fails(report, "SILO", "roles system then user")

    def test_f1_a_strategy_in_the_system_message_does_not_count(self):
        """The true strategy in the dealer's message, a different one where the model reads it."""
        game = copy.deepcopy(BASE_GAME)

        def move(obj, receipt):
            strategy = self.m.clean_prompt(receipt["prompt"])
            system, user = obj["messages"][0], obj["messages"][1]
            self.assertIn(strategy, user["content"])
            user["content"] = user["content"].replace(strategy, "Play loose.")
            system["content"] = system["content"].replace(
                "\n\nCARDS ", f"\n\n{strategy}\n\nCARDS ", 1)
            self.assertIn(strategy, system["content"])

        self.rewrite(game, 0, 3, move)
        report, _meta = self.verify(game)
        self.assert_fails(report, "SILO", "never played")

    def test_f1_a_second_cards_marker_in_the_system_message_fails(self):
        """The true line still ends the system message; a forged line sits before it.

        A reader that scans for the last marker sees only the true line; a model reading the
        system message sees both. canon-v6 requires exactly one, ending the message.
        """
        game = copy.deepcopy(BASE_GAME)

        def forge(obj, _receipt):
            system = obj["messages"][0]
            system["content"] = system["content"].replace(
                "HOW TO REPLY", "CARDS 9c 9d\n\nHOW TO REPLY", 1)
            self.assertTrue(system["content"][-11:].startswith("CARDS "))

        self.rewrite(game, 0, 3, forge)
        report, _meta = self.verify(game)
        self.assert_fails(report, "SILO", "exactly one")

    # ---- F3: the attested state prose must equal public_state ------------------------------

    def test_f3_a_wrong_price_in_the_attested_text_fails_view_root(self):
        game = copy.deepcopy(BASE_GAME)

        def lie(obj, _receipt):
            user = obj["messages"][1]
            self.assertIn("It costs 20 to call.", user["content"])
            user["content"] = user["content"].replace(
                "It costs 20 to call.", "It costs 900 to call.")

        self.rewrite(game, 0, 3, lie)
        report, _meta = self.verify(game)
        # public_state is honest, so the replay-based STATE check still passes: the only place
        # the lie lives is the hashed text the model actually read.
        self.assertEqual(report.status("STATE"), "PASS", report.state["STATE"]["failures"])
        self.assert_fails(report, "VIEW_ROOT", "to_call")
        self.assertIn("to_call", report.detail["VIEW_ROOT"])

    def test_f3_a_wrong_stack_in_the_attested_text_fails_view_root(self):
        game = copy.deepcopy(BASE_GAME)

        def lie(obj, _receipt):
            user = obj["messages"][1]
            self.assertIn("seat 1: 2,490 behind", user["content"])
            user["content"] = user["content"].replace(
                "seat 1: 2,490 behind", "seat 1: 3,490 behind")

        self.rewrite(game, 0, 3, lie)
        report, _meta = self.verify(game)
        self.assertEqual(report.status("STATE"), "PASS", report.state["STATE"]["failures"])
        self.assert_fails(report, "VIEW_ROOT", "seats[1].chips")

    def test_f3_an_invented_raise_count_fails_view_root(self):
        game = copy.deepcopy(BASE_GAME)

        def lie(obj, _receipt):
            user = obj["messages"][1]
            anchor = "You have 2,500 chips behind. The pot is 90."
            self.assertIn(anchor, user["content"])
            user["content"] = user["content"].replace(
                anchor, anchor + "\nThere have been 3 bet or raises on this street.")

        self.rewrite(game, 0, 3, lie)
        report, _meta = self.verify(game)
        self.assertEqual(report.status("STATE"), "PASS", report.state["STATE"]["failures"])
        self.assert_fails(report, "VIEW_ROOT", "raise_count")

    # ---- F5: the record's hand set is bound -----------------------------------------------

    def test_f5_a_deleted_hand_with_an_edited_count_fails(self):
        """Drop hand 2 of a two-hand record, set hand_count to 1, keep its recorded moves."""
        game = G.build_game(hands=2)
        game["hands"].pop(1)
        game["hand_count"] = 1
        report, _meta = self.verify(game)
        self.assert_fails(report, "CHAIN", "no hand entry")

    def test_f5_an_absent_hand_count_fails_in_fixture_mode(self):
        game = copy.deepcopy(BASE_GAME)
        del game["hand_count"]
        report, _meta = self.verify(game)
        self.assert_fails(report, "CHAIN", "hand_count")

    # ---- F7: VIEW_ROOT compares a root, or fails; never passes on zero comparisons --------

    def test_f7_a_non_integer_pot_fails_view_root(self):
        game = copy.deepcopy(BASE_GAME)
        receipt = game["hands"][0]["receipts"][3]
        receipt["public_state"]["pot"] = str(receipt["public_state"]["pot"])
        report, _meta = self.verify(game)
        self.assert_fails(report, "VIEW_ROOT", "pot")

    def test_f7_an_anchored_view_root_that_disagrees_fails(self):
        game = copy.deepcopy(BASE_GAME)
        receipt = game["hands"][0]["receipts"][3]
        receipt["view_root"] = "0x" + "00" * 32
        report, _meta = self.verify(game)
        self.assert_fails(report, "VIEW_ROOT", "view_root")

    def test_f7_a_matching_anchored_view_root_is_compared_and_passes(self):
        """Polarity control: the comparison is reached, and an honest root satisfies it."""
        game = copy.deepcopy(BASE_GAME)
        receipt = game["hands"][0]["receipts"][3]
        psr = self.m.keccak256(self.m.canonical_json_bytes(receipt["public_state"]))
        deck = G.deck_for(int(game["chain"]["seed"], 16), 1)
        own = (deck[2 * receipt["seat"]], deck[2 * receipt["seat"] + 1])
        receipt["view_root"] = "0x" + self.m.view_root_for(
            receipt["seat"], own[0], own[1], psr).hex()
        report, _meta = self.verify(game)
        self.assertEqual(report.status("VIEW_ROOT"), "PASS", report.state["VIEW_ROOT"]["failures"])


class TestLiveChain(unittest.TestCase):
    """Live mode: the same checks, driven by eth_getLogs and the table's views over JSON-RPC."""

    @classmethod
    def setUpClass(cls):
        cls.game = G.build_game(hands=1, turns=2)
        cls.server, cls.url = start_fake_node(cls.game)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_live_mode_verifies_from_chain_and_published_bodies(self):
        with tempfile.TemporaryDirectory() as tmp:
            bodies = {}
            for hand in self.game["hands"]:
                for receipt in hand["receipts"]:
                    bodies[f"{hand['hand']}:{receipt['turn']}"] = {
                        "body_hex": receipt["body_hex"],
                        "response_hex": receipt["response_hex"],
                        "sig": receipt["sig"],
                        "leaf": receipt["leaf"],
                        # canon-v4: the facts travel beside the wire body
                        "public_state": receipt["public_state"],
                        "prompt": receipt["prompt"],
                        "params": self.game["chain"]["params"],
                    }
            path = os.path.join(tmp, "bodies.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(bodies, handle)
            result = run([sys.executable, PP, "--rpc", self.url,
                          "--table", self.game["chain"]["table"],
                          "--verifier", self.game["chain"]["verifier"],
                          "--bodies", path])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: VERIFIED", result.stdout)
        self.assertIn("pp-verify: 12 checks, 0 failed", result.stdout)
        for code in CODES:
            self.assertRegex(result.stdout, rf"(?m)^PASS\s+{code}\b")

    def test_live_mode_binds_the_anchored_hand_count(self):
        """AUD-5 F5: handCount() from the chain must reach the guard, not an ignored key.

        One hand ended and its bundle is complete; the table says two hands were played. The old
        live reader published the count as `_hand_count`, which `normalise` never read, so the
        D.19 guard was dead on this path and the record verified.
        """
        game = G.build_game(hands=2)
        del game["hands"][1]
        server, url = start_fake_node(game, hand_count_override=2)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                bodies = {}
                for hand in game["hands"]:
                    for receipt in hand["receipts"]:
                        bodies[f"{hand['hand']}:{receipt['turn']}"] = {
                            "body_hex": receipt["body_hex"],
                            "response_hex": receipt["response_hex"],
                            "sig": receipt["sig"],
                            "leaf": receipt["leaf"],
                            "public_state": receipt["public_state"],
                            "prompt": receipt["prompt"],
                            "params": game["chain"]["params"],
                        }
                path = os.path.join(tmp, "bodies.json")
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(bodies, handle)
                result = run([sys.executable, PP, "--rpc", url,
                              "--table", game["chain"]["table"],
                              "--verifier", game["chain"]["verifier"],
                              "--bodies", path])
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("VERDICT: FRAUD (CHAIN)", result.stdout)
        self.assertIn("no entry for [2]", result.stdout)

    def test_a_verifier_that_does_not_govern_the_table_is_refused(self):
        """R-09: `--verifier` was parsed, written into the record, and never called.

        Two courts that are not this game's: one anchored to another table, and one whose
        immutable TEE_SIGNER differs from the table's. `read_chain` read the enclave signer from
        the TABLE, so both records verified — a spectator was told a game was clean by a court
        whose slash could never touch it. Each mismatch must now be one named finding (CHAIN for
        the table, SIGNER for the signer) and nothing else, exit 1.
        """
        cases = (
            ("TABLE", lambda: start_fake_node(self.game, verifier_table="0x" + "ab" * 20),
             "CHAIN", "not this table"),
            ("TEE_SIGNER",
             lambda: start_fake_node(self.game, verifier_tee_signer="0x" + "cd" * 20),
             "SIGNER", "TEE_SIGNER"),
        )
        for label, start, code, needle in cases:
            with self.subTest(label):
                server, url = start()
                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        bodies = {}
                        for hand in self.game["hands"]:
                            for receipt in hand["receipts"]:
                                bodies[f"{hand['hand']}:{receipt['turn']}"] = {
                                    "body_hex": receipt["body_hex"],
                                    "response_hex": receipt["response_hex"],
                                    "sig": receipt["sig"],
                                    "leaf": receipt["leaf"],
                                    "public_state": receipt["public_state"],
                                    "prompt": receipt["prompt"],
                                    "params": self.game["chain"]["params"],
                                }
                        path = os.path.join(tmp, "bodies.json")
                        with open(path, "w", encoding="utf-8") as handle:
                            json.dump(bodies, handle)
                        result = run([sys.executable, PP, "--rpc", url,
                                      "--table", self.game["chain"]["table"],
                                      "--verifier", self.game["chain"]["verifier"],
                                      "--bodies", path])
                finally:
                    server.shutdown()
                    server.server_close()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                # Exactly the one check: a second failure would mean the mismatch collided with
                # the replay instead of being named by the governance check alone.
                self.assertIn(f"VERDICT: FRAUD ({code})", result.stdout)
                self.assertIn(needle, result.stdout)
                self.assertIn(self.game["chain"]["verifier"].lower(),
                              result.stdout.lower())

    def test_a_verifier_address_that_is_no_court_is_bad_input(self):
        """A typo'd --verifier answers nothing; that is exit 2 naming the flag, not a verdict.

        R-09 gave pp-verify its first reason to call the address at all, so the failure has to be
        legible: "eth_call returned fewer words than the ABI says" does not say which flag.
        """
        server, url = start_fake_node(self.game, verifier_broken=True)
        try:
            result = run([sys.executable, PP, "--rpc", url,
                          "--table", self.game["chain"]["table"],
                          "--verifier", self.game["chain"]["verifier"]])
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--verifier", result.stderr)
        self.assertIn("bad input", result.stderr)
        self.assertNotIn("VERDICT", result.stdout)


class TestUnpublishedBodies(unittest.TestCase):
    """A bundle nobody published cannot reproduce the hand root: CHAIN names it, never a skip."""

    def test_missing_bodies_fail_the_chain(self):
        verifier = load_verifier()
        game = copy.deepcopy(BASE_GAME)
        for hand in game["hands"]:
            for receipt in hand["receipts"]:
                receipt["body_hex"] = "0x"
                receipt["response_hex"] = "0x"
        report_, meta = verifier.verify(game, {"mode": "chain", "source": "test"})
        self.assertEqual(meta["unpublished"], 12)
        for code in ("HEADER", "VIEW_ROOT", "REQ_HASH", "RESP_HASH", "MOVE", "SILO"):
            self.assertEqual(report_.status(code), "SKIPPED", code)
            self.assertIn("no published body", report_.state[code]["skip"])
        self.assertEqual(report_.status("CHAIN"), "FAIL")
        self.assertIn("no published bundle entry", str(report_.state["CHAIN"]["failures"]))
        for code in ("SEED", "DECK"):
            self.assertEqual(report_.status(code), "PASS", code)

    def test_recorded_turn_without_a_bundle_entry_fails_the_chain(self):
        """Silently skipping a hand is how a deleted bundle reads as clean."""
        verifier = load_verifier()
        game = copy.deepcopy(BASE_GAME)
        hand = next(h for h in game["hands"] if h["receipts"])
        hand["receipts"].pop()
        report_, meta = verifier.verify(game, {"mode": "chain", "source": "test"})
        self.assertEqual(report_.status("CHAIN"), "FAIL")
        self.assertIn(f"hand {hand['hand']}", str(report_.state["CHAIN"]["failures"]))


class TestBadInput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from concurrent.futures import ThreadPoolExecutor
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        malformed = os.path.join(cls._tmp.name, "malformed.json")
        with open(malformed, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        no_recorded = os.path.join(cls._tmp.name, "no-recorded.json")
        game = copy.deepcopy(BASE_GAME)
        del game["recorded"]
        with open(no_recorded, "w", encoding="utf-8") as handle:
            json.dump(game, handle)
        cases = {
            "missing": [sys.executable, PP, "--fixture", os.path.join(cls._tmp.name, "nope.json")],
            "malformed": [sys.executable, PP, "--fixture", malformed],
            "no_recorded": [sys.executable, PP, "--fixture", no_recorded],
            "both_modes": [sys.executable, PP, "--fixture", FIXTURE, "--rpc", "http://127.0.0.1:1"],
        }
        with ThreadPoolExecutor(len(cases)) as pool:
            cls.results = dict(zip(cases, pool.map(lambda argv: run(argv), cases.values())))

    def assert_bad_input(self, name):
        result = self.results[name]
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("bad input", result.stderr)

    def test_missing_fixture_is_bad_input(self):
        self.assert_bad_input("missing")

    def test_malformed_json_is_bad_input(self):
        self.assert_bad_input("malformed")

    def test_record_without_recorded_moves_is_bad_input(self):
        self.assert_bad_input("no_recorded")

    def test_both_modes_at_once_is_bad_input(self):
        self.assert_bad_input("both_modes")


class TestIndependence(unittest.TestCase):
    BANNED = ("canon", "runner")

    def test_pp_verify_imports_nothing_from_the_runner_tree(self):
        with open(PP, encoding="utf-8") as handle:
            source = handle.read()
        offenders = []
        for number, line in enumerate(source.splitlines(), 1):
            stripped = line.strip()
            if not stripped.startswith(("import ", "from ")):
                continue
            for banned in self.BANNED:
                if re.search(rf"(^|[\s.]){banned}([\s.]|$)", line):
                    offenders.append(f"pp-verify:{number}: {stripped}")
        self.assertEqual(offenders, [],
                         "pp-verify must re-implement the spec, not import what it verifies (ADR-0002)")

    def test_it_is_one_standalone_executable(self):
        with open(PP, encoding="utf-8") as handle:
            first = handle.readline()
        self.assertEqual(first, "#!/usr/bin/env python3\n")
        self.assertTrue(os.access(PP, os.X_OK), "pp-verify must be executable: the entry is ./pp-verify")


class TestPrimitives(unittest.TestCase):
    """The pieces a verifier is only as good as."""

    @classmethod
    def setUpClass(cls):
        cls.m = load_verifier()

    def test_keccak_against_the_published_vectors(self):
        self.assertEqual(self.m._keccak256_pure(b"").hex(),
                         "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(self.m._keccak256_pure(b"abc").hex(),
                         "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45")
        self.assertEqual(self.m.keccak256(b"abc"), self.m._keccak256_pure(b"abc"))

    def test_deck_is_the_spec_permutation(self):
        seed = int.from_bytes(G.SEED, "big")
        ours = self.m.deck_for(seed, 2)
        theirs = G.deck_for(seed, 2)
        self.assertEqual(ours, theirs, "two independent implementations of BUILD-SPEC 3.1 disagree")
        self.assertEqual(sorted(ours), list(range(52)), "the deck is a permutation of 0..51")
        self.assertEqual(self.m.hole_for(ours, 4), (ours[8], ours[9]))
        self.assertEqual(self.m.board_for(ours), ours[12:17])

    def test_move_envelope_rules(self):
        parse = self.m.parse_move_prefix
        self.assertEqual(parse(b"MOVE|1|F\nanything at all", "r"), (1, 15))
        self.assertEqual(parse(b"MOVE|3|2\ntext", "r"), (3, 2))
        for bad in (b"MOVE|1|0\n", b"MOVE|3|F\n", b"MOVE|5|F\n", b"MOVE|1|F", b"move|1|F\n"):
            with self.assertRaises(ValueError, msg=bad):
                parse(bad, "r")

    def test_the_pinned_canon_version_is_the_manifest_hash(self):
        """AUD-5 F8: the verifier must name the ruleset it implements, and the name must be true.

        pp-verify cannot read ../docs (it runs as a standalone file), so the constant is pinned.
        This is the pin: change docs/canon-v6.txt and this fails rather than the verifier quietly
        applying the old rules to a new manifest.
        """
        import hashlib
        manifest = os.path.join(ROOT, "docs", "canon-v6.txt")
        with open(manifest, "rb") as handle:
            data = handle.read()
        self.assertEqual("0x" + self.m.CANON_VERSION.hex(),
                         "0x" + self.m.keccak256(data).hex(),
                         "pp-verify's pinned canon version is not the manifest's hash")

    def test_canonical_json_sorts_and_never_emits_significant_whitespace(self):
        text = self.m.canonical_json({"b": 1, "a": [1, True, "x\"y"]})
        self.assertEqual(text, '{"a":[1,true,"x\\"y"],"b":1}')

    # A signature produced by an independent, well-known wallet (eth_account, key 0x0102..20) over
    # a raw digest — no EIP-191 prefix. The verifier must recover exactly this address.
    VECTOR_DIGEST = bytes.fromhex("39ab635a7d1c7c7749a2e4132f6d4b9b2d9412494f39e44f81640a73af84972b")
    VECTOR_SIGNATURE = bytes.fromhex(
        "588c85bd91eb1ef64cd78456b16c752dce37cd29fba5baffc2b7862115a30007"
        "54a288332d68c0d022a732be7072dbc3ffc0714c9c4e6e307d3b0b2feb2134521c")
    VECTOR_ADDRESS = "0x6370ef2f4db3611d657b90667de398a2cc2a370c"

    def test_ecrecover_accepts_a_real_signature_and_rejects_the_malleable_twin(self):
        digest, signature = self.VECTOR_DIGEST, self.VECTOR_SIGNATURE
        self.assertEqual("0x" + self.m.ecrecover(digest, signature).hex(), self.VECTOR_ADDRESS)
        twin = bytearray(signature)
        s = int.from_bytes(twin[32:64], "big")
        twin[32:64] = (self.m._SECP_N - s).to_bytes(32, "big")
        twin[64] = 27 if signature[64] == 28 else 28
        with self.assertRaises(ValueError):
            self.m.ecrecover(digest, bytes(twin))

    def test_signer_digest_is_the_0g_personal_sign(self):
        """v2: the enclave signs EIP-191 over '<reqHash>:<respHash>' (docs/TEEML-VERIFICATION.md).

        The v1 digest (abi.encode of six fields) was never what 0G signed, which is why a stranger's
        signature used to slash an honest table (R-01).
        """
        rh, ph = bytes(range(32)), bytes(range(32, 64))
        text = rh.hex().encode("ascii") + b":" + ph.hex().encode("ascii")
        expected = self.m.keccak256(b"\x19Ethereum Signed Message:\n129" + text)
        self.assertEqual(self.m.signer_digest(rh, ph), expected)
        self.assertNotEqual(self.m.signer_digest(rh, ph), self.m.signer_digest(ph, rh))


if __name__ == "__main__":
    program = unittest.main(exit=False, verbosity=2)
    ok = program.result.wasSuccessful()
    if ok and _RESULTS and "clean" in _RESULTS:
        print("\n— pp-verify on tests/fixtures/verify_fixture.json —")
        print(_RESULTS["clean"].stdout, end="")
    sys.exit(0 if ok else 1)
