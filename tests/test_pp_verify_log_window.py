"""pp-verify must find a game's logs however many blocks the game spans.

Live 45-hand run at f71aca1: the slash executed on chain, then pp-verify exited 2 with
'no Sealed event: the game never started'. The e2e anvil now mines an idle block every second
(so turn clocks expire), so a 58-minute game spans ~3,500 blocks. `_all_logs` finds the deploy
block by bisecting eth_getCode from block 0; on a fork, blocks below the fork point are proxied to
the upstream RPC, and when that read fails `_first_block_with_code` returns None and the scan
silently falls back to the last 2,000 blocks, which misses Sealed. On Base a 45-hand game is
~1,800 blocks (2 s), close to the same edge.

Fix: the caller may pass the first block (`--from-block`, and e2e passes the deploy block), and
a failed bisection is no longer silent.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PP = os.environ.get("PP_VERIFY_PATH") or os.path.join(ROOT, "pp-verify")


def _load():
    loader = importlib.machinery.SourceFileLoader("ppv_logwin", PP)
    spec = importlib.util.spec_from_loader("ppv_logwin", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


FORK, DEPLOY, LATEST = 1_000_000, 1_000_005, 1_003_600  # a game ~3,600 blocks long
SEALED_AT = DEPLOY + 40
TABLE = "0x" + "ab" * 20


def _fake_rpc(pp):
    def rpc(url, method, params):
        if method == "eth_blockNumber":
            return hex(LATEST)
        if method == "eth_getCode":
            block = int(params[1], 16)
            if block < FORK:  # the upstream read a fork proxies: failed (403 / rate limit)
                raise pp.InputError("cannot reach upstream: HTTP Error 403: Forbidden")
            return "0x6000" if block >= DEPLOY else "0x"
        if method == "eth_getLogs":
            lo, hi = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
            return [{"blockNumber": hex(SEALED_AT), "address": TABLE}] if lo <= SEALED_AT <= hi else []
        raise AssertionError(method)
    return rpc


def _fresh(pp, monkeypatch):
    pp._LOG_CACHE.clear()
    pp._CODE_START.clear()
    monkeypatch.setattr(pp, "_rpc", _fake_rpc(pp))


def test_reproduces_the_live_miss_without_a_start_block(monkeypatch):
    """Without a start block and with upstream reads failing, the old scan missed the game."""
    pp = _load()
    _fresh(pp, monkeypatch)
    kw = {"from_block": None} if "from_block" in pp._all_logs.__code__.co_varnames else {}
    try:
        logs = pp._all_logs("http://127.0.0.1:1", TABLE, **kw)
    except pp.InputError as exc:  # the fixed tree refuses loudly instead of scanning blind
        assert "deploy block" in str(exc), exc
        return
    assert logs, "pp-verify silently scanned the last 2,000 blocks and found nothing"


def test_an_explicit_start_block_finds_the_game(monkeypatch):
    pp = _load()
    _fresh(pp, monkeypatch)
    logs = pp._all_logs("http://127.0.0.1:1", TABLE, from_block=DEPLOY)
    assert [int(x["blockNumber"], 16) for x in logs] == [SEALED_AT]


def test_cli_exposes_from_block():
    out = subprocess.run([PP, "--help"], capture_output=True, text=True, timeout=30).stdout
    assert "--from-block" in out
