"""The deploy path is a golden path (GP-04's guard list calls it one), so it gets a test.

`deploy.py` is what puts a table on a chain: it predicts the mutually referential addresses,
asserts the wiring in both directions, probes the token and sizes the bond. A silent regression
there mis-wires a live trio, which is the class of failure ADR-0017 keeps on the deploy side
rather than in bytecode. This test runs the real script against a real anvil chain.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy.py"
# Anvil's first well-known account. It is public by construction and funded by the dev chain only.
ANVIL_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def chain():
    if shutil.which("anvil") is None:
        pytest.skip("anvil not installed: the deploy path cannot be exercised")
    port = _free_port()
    proc = subprocess.Popen(
        ["anvil", "--port", str(port), "--chain-id", "84532", "--silent"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        from web3 import Web3
        deadline = time.time() + 30
        while time.time() < deadline:
            if Web3(Web3.HTTPProvider(url)).is_connected():
                break
            time.sleep(0.2)
        else:
            pytest.skip("anvil did not come up")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def workspace():
    """Everything this test writes lives in a temp dir: the tracked registry is never touched."""
    with tempfile.TemporaryDirectory() as tmp:
        key_file = Path(tmp) / "k.json"
        key_file.write_text(json.dumps({"private_key": ANVIL_KEY}))
        key_file.chmod(0o600)
        yield Path(tmp), key_file


def _run(url: str, key_file: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DEPLOY), "--rpc", url, "--key-file", str(key_file), *extra],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )


# AUD1-03: a paid token table now needs the bond's USD price, because the bond is native coin and
# the escrow is token units. 2000 puts the default 0.006 ETH bond at $12 against a $6 escrow.
ETH_USD = "2000"


def test_deploy_writes_a_registry_that_checks_out(chain, workspace):
    tmp, key_file = workspace
    registry = tmp / "registry.json"

    out = _run(chain, key_file, "--out", str(registry), "--eth-price-usd", ETH_USD)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "deploy guard(s) failed" not in out.stdout + out.stderr
    for marker in ("F-4 referee names this table", "F-4 vault names this referee",
                   "token probe", "wrote"):
        assert marker in out.stdout, f"missing {marker!r} in:\n{out.stdout}"

    written = json.loads(registry.read_text())
    assert set(written["contracts"]) == {"HandEval", "PromptVault", "PromptTable", "ReceiptVerifier"}
    assert written["chain_id"] == 84532
    # Reproducibility: the registry must carry every constructor argument.
    table_args = written["contracts"]["PromptTable"]["args"]
    for field in ("token", "vault", "operator", "referee", "tee_signer", "entry_fee",
                  "required_bond_wei", "turn_seconds", "registration_seconds", "model_id",
                  "params_hash", "canon_version", "seed_salt"):
        assert field in table_args, f"registry omits PromptTable.{field}"

    check = _run(chain, key_file, "--check", "--registry", str(registry))
    assert check.returncode == 0, check.stdout + check.stderr
    assert "0 problem(s)" in check.stdout + check.stderr


def test_check_refuses_a_registry_pointing_at_nothing(chain, workspace):
    tmp, key_file = workspace
    registry = tmp / "registry-bad.json"
    assert _run(chain, key_file, "--out", str(registry), "--eth-price-usd", ETH_USD).returncode == 0

    tampered = json.loads(registry.read_text())
    tampered["contracts"]["PromptTable"]["address"] = "0x" + "00" * 19 + "01"
    bad = tmp / "tampered.json"
    bad.write_text(json.dumps(tampered))

    check = _run(chain, key_file, "--check", "--registry", str(bad))
    assert check.returncode == 1, "a registry with no code at the table must fail the check"
    assert "no code at" in check.stdout + check.stderr


def test_deploy_refuses_a_bond_below_the_contract_floor(chain, workspace):
    _tmp, key_file = workspace
    out = _run(chain, key_file, "--bond-eth", "0.0001", "--out", str(_tmp / "never.json"))
    assert out.returncode != 0
    assert "below the contract floor" in out.stdout + out.stderr


# --------------------------------------------------------------------------------------------
# P-05 / AUD1-03: the bond must underwrite the escrow, and the script must be able to say so
# --------------------------------------------------------------------------------------------

def test_deploy_refuses_a_paid_table_without_an_eth_price(chain, workspace):
    """AUD1-03: a paid token table's bond is native coin; without a price there is no comparison.

    The old comment claimed the script refused a bond below one entry fee per seat, but the code
    only refused a zero bond. The cheap half of the fix is to stop pretending: if the bond and
    the escrow are in different assets, the deploy must be told the price or it cannot run.
    """
    tmp, key_file = workspace
    out = _run(chain, key_file, "--out", str(tmp / "priced.json"))
    assert out.returncode != 0
    assert "AUD1-03" in out.stdout + out.stderr
    assert "--eth-price-usd" in out.stdout + out.stderr


def test_deploy_refuses_a_bond_below_the_escrow(chain, workspace):
    """0.001 ETH = $2 at $2000, under the $6 escrow (6 seats x $1). The old code deployed this."""
    tmp, key_file = workspace
    out = _run(chain, key_file, "--bond-eth", "0.001", "--eth-price-usd", ETH_USD,
               "--out", str(tmp / "under.json"))
    assert out.returncode != 0
    assert "AUD1-03" in out.stdout + out.stderr
    assert not (tmp / "under.json").exists(), "a refused deploy must not write a registry"


def test_deploy_accepts_a_bond_exactly_at_the_escrow(chain, workspace):
    """0.003 ETH = $6 at $2000: equal, not above. The floor is '>=', and the boundary deploys."""
    tmp, key_file = workspace
    registry = tmp / "at.json"
    out = _run(chain, key_file, "--bond-eth", "0.003", "--eth-price-usd", ETH_USD,
               "--out", str(registry))
    assert out.returncode == 0, out.stdout + out.stderr
    assert json.loads(registry.read_text())["contracts"]["PromptTable"]["args"][
        "required_bond_wei"] == 3_000_000_000_000_000


def test_native_money_table_needs_no_eth_price(chain, workspace):
    """The 0G-money table (abae4fd) posts bond == 6 x ticket in the token's own 18-dec unit.

    There is nothing to convert: the bond and the escrow are the same number in the same asset,
    so demanding a price would block the one table shape that is already exact.
    """
    tmp, key_file = workspace
    registry = tmp / "native.json"
    out = _run(chain, key_file, "--entry-fee-usd", "10", "--entry-decimals", "18",
               "--bond-eth", "60", "--out", str(registry))
    assert out.returncode == 0, out.stdout + out.stderr
    assert "AUD1-03" not in out.stdout + out.stderr
    assert "same unit" in out.stdout


# --------------------------------------------------------------------------------------------
# P-06 / AUD1-04: a skipped token probe is a gap, not a footnote
# --------------------------------------------------------------------------------------------

def _a_real_token(chain, key_file: Path, tmp: Path) -> str:
    """A token that already exists on chain, as `--token` would name one.

    The first deploy's mock is perfect: MockERC20's mint is open, but `token_probe` only calls it
    when the script deployed the token itself (`mock=`), so the deployer holds none of this one.
    """
    first = tmp / "first.json"
    out = _run(chain, key_file, "--out", str(first), "--eth-price-usd", ETH_USD)
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(first.read_text())["contracts"]["PromptTable"]["args"]["token"]


def test_token_probe_skip_is_fatal_for_a_real_token(chain, workspace):
    """AUD1-04: 'token probe SKIPPED' used to be printed and the deploy carried on.

    A deployment then claimed a token it never moved a unit of; a fee-on-transfer token would be
    discovered at the first settlement instead. For a named token the skip is now fatal.
    """
    tmp, key_file = workspace
    token = _a_real_token(chain, key_file, tmp)
    registry = tmp / "unproven.json"
    out = _run(chain, key_file, "--token", token, "--eth-price-usd", ETH_USD,
               "--out", str(registry))
    assert out.returncode != 0, out.stdout + out.stderr
    assert "AUD1-04" in out.stdout + out.stderr
    assert "SKIPPED" in out.stdout + out.stderr
    assert not registry.exists(), "a refused deploy must not write a registry"


def test_allow_unproven_token_records_the_skip(chain, workspace):
    """The flag is the only way past it, it is loud, and the registry records the gap."""
    tmp, key_file = workspace
    token = _a_real_token(chain, key_file, tmp)
    registry = tmp / "by-flag.json"
    out = _run(chain, key_file, "--token", token, "--eth-price-usd", ETH_USD,
               "--allow-unproven-token", "--out", str(registry))
    assert out.returncode == 0, out.stdout + out.stderr
    assert "WARNING" in out.stdout
    assert "unproven" in out.stdout.lower()
    assert json.loads(registry.read_text())["token_probe"] == "skipped-by-flag"


# --------------------------------------------------------------------------------------------
# P-04: ADR-0017 says one vault per table; two registries that share one must be refused
# --------------------------------------------------------------------------------------------

def test_two_registries_may_not_share_a_vault(chain, workspace):
    """A vault is a per-table refund ledger (ADR-0017: the referee's TABLE is an immutable).

    Two registries naming the same PromptVault is either a copy-paste deploy or a hand-edited
    file; either way the second table's escrow is unattributable and `--check` used to report
    "0 problem(s)" for both. `--check` now reads a family of registries and names the duplicate.
    """
    tmp, key_file = workspace
    registry = tmp / "registry.json"
    assert _run(chain, key_file, "--out", str(registry),
                "--eth-price-usd", ETH_USD).returncode == 0
    vault = json.loads(registry.read_text())["contracts"]["PromptVault"]["address"]

    shared = tmp / "shared.json"
    shared.write_text(registry.read_text())

    check = _run(chain, key_file, "--check", "--registry", str(registry),
                 "--other-registry", str(shared))
    assert check.returncode == 1, check.stdout + check.stderr
    assert vault in check.stdout
    assert "ADR-0017" in check.stdout
    assert "shared" in check.stdout.lower()

    # Polarity: the same file with a different vault is not a duplicate, and the registry itself
    # still checks out against the chain.
    distinct = json.loads(shared.read_text())
    distinct["contracts"]["PromptVault"]["address"] = "0x" + "cd" * 20
    (tmp / "distinct.json").write_text(json.dumps(distinct))
    ok = _run(chain, key_file, "--check", "--registry", str(registry),
              "--other-registry", str(tmp / "distinct.json"))
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "0 problem(s)" in ok.stdout + ok.stderr

    # And the directory scan: with no --other-registry, deployments/ is the family. The tracked
    # deployment has its own vault, so the single-registry check stays clean.
    alone = _run(chain, key_file, "--check", "--registry", str(registry))
    assert alone.returncode == 0, alone.stdout + alone.stderr
