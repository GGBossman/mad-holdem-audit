"""The real chain, indexed: anvil + deploy.py + runner + follow.py + serve.py, and the DB must
agree with the chain event-for-event.

This is deliberately NOT the full e2e game: it deploys the real trio (PromptTable, ReceiptVerifier,
HandEval), registers six seats, plays three hands with the mock model and a local MockTee, then
points the indexer at the table. The claims checked are the ones an indexer can actually get
wrong: hand count, boards, seats, entry fee, move count and each hand's settlement row, plus the
API serving exactly those rows.

Requires: anvil on PATH, psycopg, MADHOLDEM_TEST_DSN. Ports 8630 (node) and 8640 (API).
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DSN = os.environ.get("MADHOLDEM_TEST_DSN")
ANVIL = shutil.which("anvil")
PORT = int(os.environ.get("MADHOLDEM_E2E_PORT", "8630"))
API_PORT = int(os.environ.get("MADHOLDEM_E2E_API_PORT", "8640"))
RPC = f"http://127.0.0.1:{PORT}"

try:
    import psycopg  # noqa: F401
    from web3 import Web3
    from eth_account import Account

    HAS_DEPS = True
except ImportError:
    HAS_DEPS = False

HAS_E2E = bool(DSN and ANVIL and HAS_DEPS)

# Anvil's default mnemonic accounts: 0 operator, 1 TEE signer, 2..7 seats.
OPERATOR = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEE = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"
SEATS = [
    "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a",
    "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6",
    "0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a",
    "0x8b3a350cf5c34c9194ca85829a2df0ec3153be0318b5e2d3348e872092edffba",
    "0x92db14e403b83dfe3df233f83dfa3a0d7096f21ca9b0d6d6b8d88b2b4ec1564e",
    "0x4bbbf85ce3377467afe5d46f804f221813b2bb87f24d81f60f1fcdbf7cbf4356",
]
PROMPTS = {
    0: "You are a tight six-max no-limit hold'em player. Fold marginal hands out of position; "
       "build the pot in thirds with strong made hands.",
    1: "You are a loose six-max no-limit hold'em player who attacks limped pots, but never calls "
       "a raise with a dominated hand.",
    2: "You are a patient six-max no-limit hold'em player. Read the price before every call.",
    3: "You are an aggressive six-max no-limit hold'em player. Three-bet premiums, c-bet dry flops.",
    4: "You are a balanced six-max no-limit hold'em player. Mix checks and bets; size by the pot.",
    5: "You are a disciplined six-max no-limit hold'em player. Never pay off a river raise.",
}
PARAMS = {"max_tokens": 1500, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}


def config_checksum(address):
    from eth_utils import to_checksum_address
    return to_checksum_address(address)


def wait_rpc(timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={"timeout": 2}))
            if w3.is_connected():
                return w3
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.2)
    raise RuntimeError(f"anvil did not come up on {RPC}")


@unittest.skipUnless(HAS_E2E, "needs anvil, psycopg and MADHOLDEM_TEST_DSN")
class TestRealChain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import deploy
        import runner as runner_module
        import services.indexer.store as store_module
        from eth_utils import keccak, to_checksum_address

        cls.tmp = tempfile.mkdtemp(prefix="indexer-e2e-")
        cls.proc = subprocess.Popen(
            ["anvil", "--port", str(PORT), "--chain-id", "31337", "--silent",
             "--block-time", "1", "--mixed-mining"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=os.setsid)
        cls.addClassCleanup(cls._stop_anvil)
        w3 = wait_rpc()
        cls.w3 = w3

        key_file = os.path.join(cls.tmp, "key.json")
        with open(key_file, "w", encoding="utf-8") as handle:
            json.dump({"private_key": OPERATOR}, handle)
        os.chmod(key_file, 0o600)
        registry_path = os.path.join(cls.tmp, "deployments.json")
        deploy_proc = subprocess.run(
            [sys.executable, "deploy.py", "--rpc", RPC, "--key-file", key_file,
             "--entry-fee-usd", "1", "--bond-eth", "0.006", "--eth-price-usd", "2000",  # P-05 AUD1-03: 0.006 ETH x $2,000 = $12 >= 6 x $1
             "--tee-signer", Account.from_key(TEE).address,
             "--model", "mock/policy-v1", "--out", registry_path],
            cwd=ROOT, capture_output=True, text=True, timeout=300)
        if deploy_proc.returncode != 0:
            raise RuntimeError(f"deploy.py failed:\n{deploy_proc.stdout}\n{deploy_proc.stderr}")
        cls.registry = json.load(open(registry_path, encoding="utf-8"))
        contracts = cls.registry["contracts"]
        cls.table = contracts["PromptTable"]["address"]
        cls.verifier = contracts["ReceiptVerifier"]["address"]
        cls.token = contracts["PromptVault"]["args"]["token"]
        cls.start_block = int(cls.registry["block"])

        dep = deploy.Deployer(w3, OPERATOR)
        for index, seat_key in enumerate(SEATS):
            acct = Account.from_key(seat_key)
            dep.send({"to": acct.address, "value": int(1.5 * 10**18)})
            dep.tx(cls.token, "MockERC20", "mint", acct.address, 100 * 10**6)
            nonce = w3.eth.get_transaction_count(acct.address, "pending")
            calls = (
                (cls.token, "MockERC20", "approve", (contracts["PromptVault"]["address"], 10**6)),
                (contracts["PromptVault"]["address"], "PromptVault", "authorizeTable",
                 (cls.table, 10**6)),
                (cls.table, "PromptTable", "register",
                 (keccak(PROMPTS[index].encode()), len(PROMPTS[index]))),
            )
            for to, contract_name, fn_name, args in calls:
                data = dep.fn(to, contract_name, fn_name, *args)._encode_transaction_data()
                tx = {"from": acct.address, "to": to_checksum_address(to), "data": data,
                      "nonce": nonce, "chainId": w3.eth.chain_id, "gas": 3_000_000,
                      "maxFeePerGas": w3.eth.gas_price * 2,
                      "maxPriorityFeePerGas": min(w3.eth.max_priority_fee, w3.eth.gas_price)}
                receipt = w3.eth.wait_for_transaction_receipt(
                    w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction),
                    timeout=120)
                if receipt.status != 1:
                    raise RuntimeError(f"seat {index} registration tx failed")
                nonce += 1
        # seal() on a paid table requires the bond posted against the referee first (e2e does
        # the same); without it the contract reverts ErrUnderBonded.
        dep.send({"to": config_checksum(contracts["ReceiptVerifier"]["address"]),
                  "value": int(contracts["PromptTable"]["args"]["required_bond_wei"]),
                  "data": dep.fn(contracts["ReceiptVerifier"]["address"], "ReceiptVerifier",
                                 "depositBond")._encode_transaction_data()})
        dep.tx(cls.table, "PromptTable", "seal")
        seed = dep.fn(cls.table, "PromptTable", "seed")().call()

        cfg = {"rpc": RPC, "table": cls.table, "verifier": cls.verifier,
               "prompts": {str(k): v for k, v in PROMPTS.items()}, "params": PARAMS,
               "seed": "0x" + seed.hex(), "model": "mock",
               "artifacts_dir": os.path.join(cls.tmp, "artifacts"),
               "plant_fraud_hand": None, "plant_fraud_class": "move", "max_hands": 3}
        cls.player = runner_module.Runner(cfg, runner_module.Chain(RPC, OPERATOR, verbose=False),
                                          runner_module.MockModel(),
                                          runner_module.MockTee(TEE))

        # Index BEFORE the API is asked anything: the reader may only serve what was indexed.
        conn = store_module.connect(DSN)
        conn.execute("""TRUNCATE txs, bundles, turns, hands, seats, tables, scores,
                                 indexer_cursor RESTART IDENTITY CASCADE""")
        conn.commit()
        cls.conn = conn
        # Close it when the class ends: the reads below leave it idle in a transaction holding
        # ACCESS SHARE locks, and the next test file's TRUNCATE then waited on it forever (the full
        # suite hung at 67% once the schema existed and this class stopped erroring out early).
        cls.addClassCleanup(conn.close)
        cls.follower_mod = __import__("services.indexer.follow", fromlist=["follow"])

    @classmethod
    def _stop_anvil(cls):
        if getattr(cls, "proc", None):
            try:
                os.killpg(os.getpgid(cls.proc.pid), signal.SIGTERM)
                cls.proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_1_play_and_index(self):
        self.player.run(until_settled=True)
        self.assertGreaterEqual(self._chain_count("HandStarted"), 3,
                                "runner did not play three hands")

        import services.indexer.follow as follow
        import services.indexer.store as store_module

        follower = follow.Follower(follow.Rpc(RPC), store_module.Store(self.conn), 31337,
                                   confirmations=0, max_range=40)
        table = follow.Table(self.table, self.start_block)   # metadata read from the chain
        follower.add_table(table)
        follower.poll(table)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM hands").fetchone()[0],
                         self._chain_count("HandStarted"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM seats").fetchone()[0], 6)
        # Entry fee in the row is the contract's own immutable, not a config guess.
        fee = self.conn.execute("SELECT entry_fee FROM tables").fetchone()[0]
        self.assertEqual(int(fee), 10**6)

        rows = self.conn.execute(
            "SELECT hand, board, winner_mask, root, anchored FROM hands ORDER BY hand").fetchall()
        endings = self._chain_events("HandEnded")
        self.assertEqual(len(rows), len(endings))
        for (hand, board, mask, root, anchored), event in zip(rows, endings):
            self.assertEqual(hand, event["hand"])
            self.assertEqual(board, event["board_text"])
            self.assertEqual(mask, event["winner_mask"])
            self.assertEqual(root, event["root"])
            self.assertTrue(anchored)
        moves = self.conn.execute("SELECT count(*) FROM turns").fetchone()[0]
        self.assertEqual(moves, self._chain_count("Acted") + self._chain_count("TimedOut"))
        self.assertEqual(
            self.conn.execute("SELECT hands_ended FROM tables").fetchone()[0], len(endings))
        self.assertEqual(self.conn.execute("SELECT status FROM tables").fetchone()[0], "sealed")

    def test_2_api_serves_what_the_chain_says(self):
        import services.indexer.serve as serve

        httpd = serve.serve(DSN, "127.0.0.1", API_PORT, interval=0.2)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{API_PORT}"

        tables = self._get(base + "/tables")["tables"]
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0]["table"], self.table.lower())

        state = self._get(f"{base}/tables/{self.table}")
        endings = self._chain_events("HandEnded")
        self.assertEqual(len(state["hands"]), len(endings))
        self.assertEqual(state["seats"][0]["wallet"].lower(), Account.from_key(SEATS[0]).address.lower())
        for hand, event in zip(state["hands"], endings):
            self.assertEqual(" ".join(hand["board"]), event["board_text"])
            self.assertEqual(hand["winner_mask"], event["winner_mask"])

        hands = self._get(f"{base}/tables/{self.table}/hands")["hands"]
        self.assertEqual(len(hands), len(endings))
        one = self._get(f"{base}/tables/{self.table}/hands/1")
        self.assertEqual(one["hand"], 1)

        with self.assertRaises(urllib.error.HTTPError) as missing:
            self._get(f"{base}/tables/0x{'99' * 20}")
        self.assertEqual(missing.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as bad:
            self._get(f"{base}/tables/{self.table}/hands/not-a-number")
        self.assertEqual(bad.exception.code, 400)

        stream = self._sse(f"{base}/tables/{self.table}/events", last_event_id=3)
        self.assertIn("id: ", stream)
        self.assertIn("event: hand_ended", stream)
        self.assertIn("event: table", stream)

    # ------------------------------------------------------------------ helpers

    def _get(self, url):
        with urllib.request.urlopen(url, timeout=10) as response:
            return json.loads(response.read())

    def _sse(self, url, last_event_id=0, want=12000):
        request = urllib.request.Request(url, headers={"Last-Event-ID": str(last_event_id)})
        chunks = b""
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.headers["Content-Type"], "text/event-stream")
            while len(chunks) < want:
                chunk = response.read1(4096)
                if not chunk:
                    break
                chunks += chunk
                if b"event: table" in chunks:
                    break
        return chunks.decode("utf-8", "replace")

    def _chain_raw(self):
        import services.indexer.follow as follow
        import services.indexer.decode as decode
        rpc = follow.Rpc(RPC)
        head = rpc.block_number()
        logs = rpc.get_logs(self.table, self.start_block, head, 100)
        return rpc, follow, decode, logs

    def _chain_events(self, name):
        rpc, follow, decode, logs = self._chain_raw()
        out = []
        for log in logs:
            topics = [t.lower() for t in log["topics"]]
            if topics[0] != follow.TOPIC0[name]:
                continue
            row = decode.decode(name, topics, bytes.fromhex(log["data"][2:]))
            row["block"] = int(log["blockNumber"], 16)
            if name == "HandEnded":
                row["board_text"] = decode.board_text(row["board"])
                row["root"] = "0x" + "00" * 32 if set(row["receipt_chain"][2:]) <= {"0"} \
                    else row["receipt_chain"]
            out.append(row)
        return out

    def _chain_count(self, name):
        return len(self._chain_events(name))


if __name__ == "__main__":
    unittest.main()
