"""Deployability, proven against the real things: Docker Postgres, anvil, and the unit files.

Four claims, each exercised rather than asserted:

1. `--init-schema` is idempotent. Applied twice to a database that does not exist yet, both runs
   succeed and the second changes nothing that matters. It is also how the CLI bootstraps a DB,
   so the operator never needs psql.
2. `--backfill` indexes a game that was already played. A real trio is deployed and a real game
   (mock model, MockTee) is run first; then the follower is pointed at it with the deployment
   registry for its start block. It stops at `latest - confirmations`, and a second pass with
   confirmations 0 reaches the tip. Every hand in the DB is checked against the chain's logs.
3. `indexer_status` exits 0 / 2 / 3 / 4 for ok / lag / unanchored / both, and prints the real
   cursor, head, lag, unanchored count and last error.
4. Each systemd unit's ExecStart names a file that exists in this repo, and every flag it passes
   is one the target module's argparse actually accepts. `systemd-analyze verify` must agree.

Requires: anvil on PATH, psycopg, web3, MADHOLDEM_TEST_DSN. Ports 8671 (node). The chain's block
interval is stopped after the game so head, lag and the confirmation window are deterministic.
"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DSN = os.environ.get("MADHOLDEM_TEST_DSN")
ANVIL = shutil.which("anvil")
PORT = int(os.environ.get("MADHOLDEM_OPS_PORT", "8671"))
RPC = f"http://127.0.0.1:{PORT}"

try:
    import psycopg  # noqa: F401
    from web3 import Web3
    from eth_account import Account

    HAS_DEPS = True
except ImportError:
    HAS_DEPS = False

HAS_OPS = bool(DSN and ANVIL and HAS_DEPS)

# Anvil's default accounts, same set the e2e test uses: 0 operator, 1 TEE signer, 2..7 seats.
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

HARDENING = ("NoNewPrivileges=yes", "ProtectSystem=strict", "PrivateTmp=yes", "User=madholdem")
UNITS = {
    "deploy/madholdem-indexer.service": "follow",
    "deploy/madholdem-indexer-api.service": "serve",
    "deploy/madholdem-indexer-status.service": "status",
    "deploy/madholdem-indexer-status.timer": None,
}


def cli(script, *args, timeout=300):
    return subprocess.run([sys.executable, os.path.join(ROOT, "services", "indexer", script), *args],
                          cwd=ROOT, capture_output=True, text=True, timeout=timeout)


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


@unittest.skipUnless(HAS_OPS, "needs anvil, psycopg, web3 and MADHOLDEM_TEST_DSN")
class TestIndexerOps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import deploy
        import runner as runner_module
        import services.indexer.store as store_module
        from eth_utils import keccak, to_checksum_address

        cls.tmp = tempfile.mkdtemp(prefix="indexer-ops-")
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
        registry_path = os.path.join(cls.tmp, "deployments-31337.json")
        deploy_proc = subprocess.run(
            [sys.executable, "deploy.py", "--rpc", RPC, "--key-file", key_file,
             "--entry-fee-usd", "1", "--bond-eth", "0.006", "--eth-price-usd", "2000",  # P-05 AUD1-03: 0.006 ETH x $2,000 = $12 >= 6 x $1
             "--tee-signer", Account.from_key(TEE).address,
             "--model", "mock/policy-v1", "--out", registry_path],
            cwd=ROOT, capture_output=True, text=True, timeout=300)
        if deploy_proc.returncode != 0:
            raise RuntimeError(f"deploy.py failed:\n{deploy_proc.stdout}\n{deploy_proc.stderr}")
        cls.registry_path = registry_path
        cls.registry = json.load(open(registry_path, encoding="utf-8"))
        contracts = cls.registry["contracts"]
        cls.table = contracts["PromptTable"]["address"]
        cls.verifier = contracts["ReceiptVerifier"]["address"]
        cls.token = contracts["PromptVault"]["args"]["token"]
        cls.deploy_block = int(cls.registry["block"])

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
        dep.send({"to": to_checksum_address(cls.verifier),
                  "value": int(contracts["PromptTable"]["args"]["required_bond_wei"]),
                  "data": dep.fn(cls.verifier, "ReceiptVerifier", "depositBond")
                  ._encode_transaction_data()})
        dep.tx(cls.table, "PromptTable", "seal")
        seed = dep.fn(cls.table, "PromptTable", "seed")().call()

        cfg = {"rpc": RPC, "table": cls.table, "verifier": cls.verifier,
               "prompts": {str(k): v for k, v in PROMPTS.items()}, "params": PARAMS,
               "seed": "0x" + seed.hex(), "model": "mock",
               "artifacts_dir": os.path.join(cls.tmp, "artifacts"),
               "plant_fraud_hand": None, "plant_fraud_class": "move", "max_hands": 3}
        cls.player = runner_module.Runner(cfg, runner_module.Chain(RPC, OPERATOR, verbose=False),
                                          runner_module.MockModel(), runner_module.MockTee(TEE))
        cls.player.run(until_settled=True)

        # Freeze the chain: with a 1s block time, "head - confirmations" moves under the test's
        # feet and the confirmation-window assertion becomes a coin flip.
        w3.provider.make_request("evm_setIntervalMining", [0])
        time.sleep(0.2)
        cls.head = w3.eth.block_number
        time.sleep(2.0)
        if w3.eth.block_number != cls.head:
            raise RuntimeError("anvil did not stop mining; the confirmation test needs a fixed head")

        cls.conn = psycopg.connect(DSN, autocommit=True)
        cls.addClassCleanup(cls.conn.close)
        cls.chain_id = w3.eth.chain_id
        cls.endings = cls._chain_events("HandEnded")

    @classmethod
    def _stop_anvil(cls):
        if getattr(cls, "proc", None):
            try:
                os.killpg(os.getpgid(cls.proc.pid), signal.SIGTERM)
                cls.proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ helpers

    def _truncate(self):
        # DELETE, not TRUNCATE. TRUNCATE needs ACCESS EXCLUSIVE; a reader with an open transaction
        # (the API, or another test class in the same process) holds it off indefinitely. DELETE
        # takes row locks and coexists with readers — which is also how you would reset a live DB.
        self.conn.execute("""DELETE FROM txs; DELETE FROM bundles; DELETE FROM turns;
                             DELETE FROM hands; DELETE FROM seats; DELETE FROM scores;
                             DELETE FROM indexer_cursor; DELETE FROM tables""")

    @classmethod
    def _chain_logs(cls):
        import services.indexer.follow as follow
        rpc = follow.Rpc(RPC)
        return follow, rpc.get_logs(cls.table, cls.deploy_block, cls.head, 100)

    @classmethod
    def _chain_events(cls, name):
        import services.indexer.decode as decode
        follow, logs = cls._chain_logs()
        out = []
        for log in logs:
            topics = [t.lower() for t in log["topics"]]
            if topics[0] != follow.TOPIC0[name]:
                continue
            row = decode.decode(name, topics, bytes.fromhex(log["data"][2:]))
            row["block"] = int(log["blockNumber"], 16)
            if name == "HandEnded":
                row["board_text"] = decode.board_text(row["board"])
            out.append(row)
        return out

    def _backfill(self, confirmations):
        result = cli("follow.py", "--dsn", DSN, "--init-schema", "--backfill",
                     "--rpc", RPC, "--table", self.table,
                     "--deployment", self.registry_path,
                     "--confirmations", str(confirmations), "--max-range", "50")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def _status(self, *extra):
        return cli("status.py", "--dsn", DSN, "--rpc", RPC, *extra, timeout=60)

    # ------------------------------------------------------------------ 1. schema

    def test_1_init_schema_is_idempotent_and_creates_the_schema(self):
        # The class plays a game into the test DSN's database, but its schema was only ever created
        # in the throwaway database below: on a fresh DSN every later test failed UndefinedTable.
        # Initialise the real one first (the same --init-schema an operator runs), then prove it is
        # idempotent on both that database and a fresh one.
        here = cli("follow.py", "--dsn", DSN, "--init-schema", "--rpc", RPC)
        self.assertEqual(here.returncode, 0, here.stdout + here.stderr)
        again = cli("follow.py", "--dsn", DSN, "--init-schema", "--rpc", RPC)
        self.assertEqual(again.returncode, 0, "second --init-schema on the test DB failed: "
                         + again.stdout + again.stderr)
        from psycopg import conninfo
        import psycopg

        admin = psycopg.connect(conninfo.make_conninfo(DSN, dbname="postgres"), autocommit=True)
        name = "madholdem_ops_schema_check"
        try:
            try:
                admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
                admin.execute(f'CREATE DATABASE "{name}"')
            except psycopg.errors.InsufficientPrivilege:
                self.skipTest("the test role cannot CREATE DATABASE")
        finally:
            admin.close()
        scratch = conninfo.make_conninfo(DSN, dbname=name)
        try:
            first = cli("follow.py", "--dsn", scratch, "--init-schema", "--rpc", RPC)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            self.assertIn("schema applied", first.stdout)
            second = cli("follow.py", "--dsn", scratch, "--init-schema", "--rpc", RPC)
            self.assertEqual(second.returncode, 0,
                             "second --init-schema failed (not idempotent): "
                             + second.stdout + second.stderr)

            conn = psycopg.connect(scratch)
            try:
                tables = {row[0] for row in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()}
                self.assertTrue({"tables", "seats", "hands", "turns", "scores",
                                 "indexer_cursor"} <= tables, tables)
                columns = {row[0] for row in conn.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'indexer_cursor'").fetchall()}
                self.assertTrue({"last_error", "last_error_at", "last_ok_at"} <= columns, columns)
            finally:
                conn.close()
        finally:
            admin = psycopg.connect(conninfo.make_conninfo(DSN, dbname="postgres"),
                                    autocommit=True)
            admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
            admin.close()

    # ------------------------------------------------------------------ 2. backfill

    def test_2_backfill_stops_at_the_confirmed_head(self):
        self._truncate()
        last_end = self.endings[-1]["block"]
        confirmations = self.head - last_end + 1      # head becomes last_end - 1: last hand excluded
        self.assertGreaterEqual(confirmations, 1)
        result = self._backfill(confirmations)

        block, _ = self.conn.execute(
            "SELECT last_block, last_log_index FROM indexer_cursor WHERE address = %s",
            (self.table.lower(),)).fetchone()
        self.assertEqual(block, last_end - 1,
                         "backfill must stop at latest - confirmations")
        self.assertLessEqual(block, self.head - confirmations)
        ended = self.conn.execute(
            "SELECT count(*) FROM hands WHERE board IS NOT NULL").fetchone()[0]
        self.assertEqual(ended, len(self.endings) - 1,
                         "a hand inside the confirmation window was indexed")
        # No row may come from a block the follower was told not to read.
        beyond = self.conn.execute(
            "SELECT count(*) FROM turns WHERE block_number > %s", (block,)).fetchone()[0]
        self.assertEqual(beyond, 0)
        self.assertIn("confirmed head", result.stdout)

    def test_3_backfill_with_zero_confirmations_reaches_the_chain(self):
        self._backfill(0)
        block, _ = self.conn.execute(
            "SELECT last_block, last_log_index FROM indexer_cursor WHERE address = %s",
            (self.table.lower(),)).fetchone()
        self.assertEqual(block, self.head)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM hands WHERE board IS NOT NULL").fetchone()[0],
                         len(self.endings))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM seats").fetchone()[0], 6)
        rows = self.conn.execute(
            "SELECT hand, board, winner_mask FROM hands ORDER BY hand").fetchall()
        for (hand, board, mask), event in zip(rows, self.endings):
            self.assertEqual(hand, event["hand"])
            self.assertEqual(board, event["board_text"])
            self.assertEqual(mask, event["winner_mask"])
        self.assertEqual(self.conn.execute(
            "SELECT status FROM tables").fetchone()[0], "sealed")

    # ------------------------------------------------------------------ 3. status

    def test_4_status_exit_codes(self):
        ok = self._status("--max-lag", "5")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn(self.table.lower(), ok.stdout)
        self.assertIn("CURSOR", ok.stdout)

        try:
            self.conn.execute("UPDATE indexer_cursor SET last_block = 0, last_log_index = 0")
            self.conn.commit()
            lag = self._status("--max-lag", "5")
            self.assertEqual(lag.returncode, 2, lag.stdout + lag.stderr)
            self.assertIn("ALERT: lag over 5 blocks", lag.stdout)

            self.conn.execute("UPDATE tables SET unanchored_hands = 1")
            self.conn.commit()
            both = self._status("--max-lag", "5", "--json")
            self.assertEqual(both.returncode, 4, both.stdout + both.stderr)
            payload = json.loads(both.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["tables"][0]["lag"], self.head)

            self.conn.execute(
                "UPDATE indexer_cursor SET last_block = %s", (self.head,))
            self.conn.commit()
            unanchored = self._status("--json")
            self.assertEqual(unanchored.returncode, 3, unanchored.stdout + unanchored.stderr)
            self.assertEqual(json.loads(unanchored.stdout)["tables"][0]["unanchored_hands"], 1)
            self.assertEqual(json.loads(unanchored.stdout)["tables"][0]["table"],
                             self.table.lower())

            self.conn.execute("UPDATE tables SET unanchored_hands = 0")

            self.conn.execute(
                "UPDATE indexer_cursor SET last_error = 'ConnectionResetError: node hung up'")
            self.conn.commit()
            error = self._status()
            self.assertEqual(error.returncode, 0, error.stdout + error.stderr)
            self.assertIn("ConnectionResetError: node hung up", error.stdout)
        finally:
            self.conn.execute("UPDATE tables SET unanchored_hands = 0")
            self.conn.execute("UPDATE indexer_cursor SET last_error = NULL")
            self.conn.execute("UPDATE indexer_cursor SET last_block = %s", (self.head,))
            self.conn.commit()

    # ------------------------------------------------------------------ 4. units

    def test_5_unit_files_name_real_paths_and_real_flags(self):
        import importlib

        modules = {
            "follow": importlib.import_module("services.indexer.follow"),
            "serve": importlib.import_module("services.indexer.serve"),
            "status": importlib.import_module("services.indexer.status"),
        }
        for relative, module_key in UNITS.items():
            if module_key is None:
                continue
            text = open(os.path.join(ROOT, relative), encoding="utf-8").read()
            self.assertIn("ExecStart=", text)
            for line in text.splitlines():
                if line.startswith("ExecStart="):
                    argv = shlex.split(line[len("ExecStart="):].replace("/opt/mad-holdem", ROOT))
                    self.assertTrue(os.path.isfile(argv[0]), f"{relative}: {argv[0]} does not exist")
                    self.assertTrue(os.access(argv[0], os.X_OK), f"{relative}: {argv[0]} not +x")
                    # argv[1] is the unit's contract: a flag the module does not know is a
                    # boot-time crash-loop that only shows up in production.
                    options = {o for action in modules[module_key].parser()._actions
                               for o in action.option_strings}
                    for token in argv[1:]:
                        if token.startswith("--"):
                            self.assertIn(token.split("=")[0], options,
                                          f"{relative} passes {token}, which {module_key} "
                                          f"does not accept")

        if shutil.which("systemd-analyze"):
            staging = tempfile.mkdtemp(prefix="unit-verify-")
            self.addCleanup(shutil.rmtree, staging, True)
            for relative in UNITS:
                name = os.path.basename(relative)
                with open(os.path.join(staging, name), "w", encoding="utf-8") as handle:
                    handle.write(open(os.path.join(ROOT, relative), encoding="utf-8")
                                 .read().replace("/opt/mad-holdem", ROOT))
            for relative in UNITS:
                result = subprocess.run(
                    ["systemd-analyze", "verify", os.path.join(staging,
                                                               os.path.basename(relative))],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0,
                                 f"systemd-analyze verify {relative}:\n{result.stdout}{result.stderr}")

        for relative, module_key in UNITS.items():
            if module_key is None:
                self.assertIn("OnUnitActiveSec=2min",
                              open(os.path.join(ROOT, relative), encoding="utf-8").read())
                continue
            text = open(os.path.join(ROOT, relative), encoding="utf-8").read()
            for required in HARDENING:
                self.assertIn(required, text, f"{relative} lacks {required}")
        api = open(os.path.join(ROOT, "deploy/madholdem-indexer-api.service"),
                   encoding="utf-8").read()
        self.assertIn("IPAddressAllow=localhost", api)
        self.assertIn("--bind 127.0.0.1", api)

    # ------------------------------------------------------------------ 5. CLI smoke

    def test_6_follow_cli_argparse_smoke(self):
        helped = cli("follow.py", "--help", timeout=30)
        self.assertEqual(helped.returncode, 0, helped.stderr)
        for flag in ("--init-schema", "--backfill", "--deployment", "--confirmations"):
            self.assertIn(flag, helped.stdout)

        missing_dsn = cli("follow.py", "--rpc", RPC, timeout=30)
        self.assertEqual(missing_dsn.returncode, 2)
        self.assertIn("--dsn", missing_dsn.stderr)

        missing_rpc = cli("follow.py", "--dsn", DSN, "--init-schema", "--table", self.table,
                          "--start-block", "1", timeout=30)
        self.assertEqual(missing_rpc.returncode, 2)
        self.assertIn("--rpc", missing_rpc.stderr)

        no_registry = cli("follow.py", "--dsn", DSN, "--rpc", RPC, "--table", self.table,
                          "--deployment", os.path.join(self.tmp, "nope.json"), timeout=60)
        self.assertEqual(no_registry.returncode, 2,
                         "a table with no start block must not default to genesis")
        self.assertIn("start block", no_registry.stderr)

        unknown = cli("follow.py", "--dsn", DSN, "--not-a-flag", timeout=30)
        self.assertEqual(unknown.returncode, 2)

        # The unit passes --table ${MADHOLDEM_TABLE}. If the EnvironmentFile forgot it, the
        # wrapper must fail as a configuration error (78) instead of an argparse restart loop.
        env = {k: v for k, v in os.environ.items() if k != "MADHOLDEM_TABLE"}
        wrapper = subprocess.run([os.path.join(ROOT, "deploy", "follow"), "--rpc", RPC],
                                 capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(wrapper.returncode, 78, wrapper.stdout + wrapper.stderr)
        self.assertIn("MADHOLDEM_TABLE", wrapper.stderr)


if __name__ == "__main__":
    unittest.main()
