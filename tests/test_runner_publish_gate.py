#!/usr/bin/env python3
"""P-23 — prompts stay private while a table is live; bundles upload before `settle()`.

The record needs two separate acts, and the earlier P-23 conflated them:

  * **Binding.** `anchorHand` stores `keccak256(hand-NN.bundle.json)` — a hash of the file. It
    reveals nothing, so it belongs at HAND END: the bytes are committed while the hand is fresh
    and a crash cannot leave an unanchorable hand behind.
  * **Publishing.** The bundle carries every seat's prompt, and the owner's 2026-12-12 decision
    is "bodies publish at settlement; prompts are not public while a table is live"
    (docs/PRODUCTION-PLAN.md). The `PromptTable.anchorHand` design note says the same. So the
    upload belongs immediately BEFORE the one `settle()` call, never at hand end.

`b9b6ba9` uploaded each bundle at hand end when a publisher was configured, so the six strategies
were readable from hand 1's bundle — the leak docs/THREAT-MODEL.md row O-13 recorded. This file
pins the corrected design:

  (a) hand end with a publisher  -> `anchorHand` sent, uploader NOT called;
  (b) at the settle condition     -> every unpublished bundle uploaded, THEN `settle()` sent;
  (c) upload failure at settle    -> `PublicationFailed`, `settle()` NOT sent, error in the manifest;
  (d) 3 failed tries then success -> `settle()` sent (transient faults cost a retry, not a table);
  (e) resume                      -> a manifest entry with this file's ref+root is not re-uploaded;
      and an on-disk bundle the chain never anchored is anchored (hash only), not uploaded;
  (f) no publisher                -> unchanged, one local-only line, settle proceeds.

Everything here runs the real `Runner.step` against a fake chain and a fake uploader, so no
network, no wallet and no gas.

Run: .venv/bin/python -m pytest tests/test_runner_publish_gate.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from eth_utils import keccak

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import publish  # noqa: E402
import runner as r  # noqa: E402

TABLE = "0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109"
ROOT_A = "0x" + "ab" * 32


# ------------------------------------------------------------------------------- fakes


class _Call:
    """A web3 contract call stub: `.call()` returns the value it was built with."""

    def __init__(self, value):
        self.value = value

    def call(self):
        return self.value


class FakeTable:
    """Only what `__init__`, `_anchor`, `_publish_before_settle` and `step` touch."""

    def __init__(self, chain, state: int, hand_count: int, in_progress: bool):
        self._chain = chain
        self._state = state
        self._hand_count = hand_count
        self._in_progress = in_progress
        self.functions = self

    def MODEL_ID(self):
        return _Call(b"\x11" * 32)

    def PARAMS_HASH(self):
        return _Call(b"\x22" * 32)

    def state(self):
        return _Call(self._state)

    def handCount(self):
        return _Call(self._hand_count)

    def inProgress(self):
        return _Call(self._in_progress)

    def chips(self):
        return _Call([100] * 6)

    def bundleRef(self, hand):
        """What the chain already holds for this hand; zero means "never anchored"."""
        return _Call(self._chain.refs.get(int(hand), b"\x00" * 32))

    def anchorHand(self, hand, ref):
        return ("anchorHand", int(hand), bytes(ref))

    def startHand(self):
        return ("startHand",)

    def settle(self):
        return ("settle",)


class FakeChain:
    def __init__(self, state: int = 2, hand_count: int = 3, in_progress: bool = False):
        self.sent: list[tuple] = []
        self.events: list[tuple] = []       # ("send", fn) and ("upload", file) in call order
        self._state = state
        self._hand_count = hand_count
        self._in_progress = in_progress
        self.refs: dict[int, bytes] = {}    # hand -> bundleRef, as the chain holds it

    def send(self, tx):
        self.sent.append(tx)
        self.events.append(("send", tx[0]))
        return tx

    def contract(self, address, name):
        return FakeTable(self, self._state, self._hand_count, self._in_progress)


def make_runner(tmp_path: Path, *, publisher=None, meta=None, chain=None,
                state: int = 2, hand_count: int = 3, in_progress: bool = False) -> "r.Runner":
    """A real Runner (so `__init__` is what wires the publisher), minus RPC and model.

    `cfg` carries only the keys `__init__` reads; the chain is the fake above, so nothing leaves
    the process. The table starts mid-game (Playing, one hand done, not in progress) unless the
    test says otherwise. Pass `chain` when the test wants one event log for sends AND uploads.
    """
    cfg = {
        "table": TABLE,
        "prompts": {0: "be tight"},
        "params": {"max_tokens": 100, "seed_policy": "fixed", "temperature": 0.2, "top_p": 0.9},
        "seed": "0x" + "11" * 32,
        "artifacts_dir": str(tmp_path),
    }
    chain = chain or FakeChain(state=state, hand_count=hand_count, in_progress=in_progress)
    if publisher is None:
        # Constructed without the keyword, so a no-publisher test fails for its own reason if the
        # constructor ever stops defaulting to None.
        obj = r.Runner(cfg, chain, type("M", (), {"name": "mock/policy-v1"})(), object())
    else:
        obj = r.Runner(cfg, chain, type("M", (), {"name": "mock/policy-v1"})(), object(),
                       publisher=publisher, publish_meta=meta or {})
    obj.PUBLISH_BACKOFF_SECONDS = (0.0, 0.0)   # the real waits are 1 s and 3 s
    return obj


def recording_upload(events: list[tuple], root: str = ROOT_A):
    def upload(path: Path) -> str:
        events.append(("upload", Path(path).name))
        return root
    return upload


def turn(n: int, seat: int = 0) -> dict:
    return {"turn": n, "seat": seat, "kind": 1, "size": 2}


def manifest(tmp_path: Path) -> dict:
    path = tmp_path / "published.json"
    return json.loads(path.read_text()) if path.exists() else {}


# ------------------------------------------------------ (a) hand end: hash only, no upload


def test_hand_end_anchors_the_hash_and_never_uploads(tmp_path):
    """A live table (Playing, handCount < 45) must not put a prompt-bearing file on storage.

    The anchor is the file's keccak: a commitment that reveals nothing and binds the bytes early.
    """
    chain = FakeChain(state=2, hand_count=3, in_progress=False)
    obj = make_runner(tmp_path, publisher=recording_upload(chain.events), chain=chain)
    obj._record(1, turn(1))

    assert obj.step() == "started hand"

    assert [t[0] for t in obj.chain.sent] == ["anchorHand", "startHand"]
    assert chain.events == [("send", "anchorHand"), ("send", "startHand")], \
        f"a bundle was uploaded while the table was live: {chain.events}"
    (_, hand, ref), _ = obj.chain.sent
    assert hand == 1
    assert ref == keccak((tmp_path / "hand-01.bundle.json").read_bytes()), \
        "the anchored ref is not the file that was written"
    assert not (tmp_path / "published.json").exists(), "nothing was published, nothing to record"


def test_an_unanchored_bundle_on_disk_is_anchored_at_hand_end_not_uploaded(tmp_path):
    """A restart after a crash between flush and `anchorHand` finishes the hand — hash only.

    The chain is the authority: hand 1 already has a ref and is never sent twice; hand 2 is
    adopted and anchored, and the uploader still is not called before settlement.
    """
    (tmp_path / "hand-01.bundle.json").write_bytes(b'{"hand": 1, "entries": []}')
    (tmp_path / "hand-02.bundle.json").write_bytes(b'{"hand": 2, "entries": []}')
    chain = FakeChain(state=2, hand_count=3, in_progress=False)
    obj = make_runner(tmp_path, publisher=recording_upload(chain.events), chain=chain)
    obj.chain.refs = {1: b"\x11" * 32}          # what the chain already holds

    obj.step()

    assert [t[1] for t in obj.chain.sent if t[0] == "anchorHand"] == [2]
    assert chain.events == [("send", "anchorHand"), ("send", "startHand")]


# ------------------------------------------- (b) settlement: upload everything, then settle


def test_at_settlement_every_bundle_is_uploaded_before_settle(tmp_path):
    """The one ordering that matters: uploads ..., then `settle()`. Never the reverse."""
    chain = FakeChain(state=2, hand_count=45, in_progress=False)
    obj = make_runner(tmp_path, publisher=recording_upload(chain.events), chain=chain,
                      meta={"table": TABLE, "chain_id": 16602, "indexer": "https://idx"})
    obj._record(1, turn(1))
    obj._record(2, turn(1))

    assert obj.step() == "done"

    assert chain.events == [
        ("send", "anchorHand"), ("send", "anchorHand"),
        ("upload", "hand-01.bundle.json"), ("upload", "hand-02.bundle.json"),
        ("send", "settle"),
    ], f"uploads did not precede settle: {chain.events}"

    doc = manifest(tmp_path)
    assert sorted(doc["hands"]) == ["1", "2"]
    for hand in ("1", "2"):
        path = tmp_path / f"hand-{int(hand):02d}.bundle.json"
        entry = doc["hands"][hand]
        assert entry["ref"] == publish.bundle_ref(path).hex()
        assert entry["root"] == ROOT_A
        assert entry["size"] == path.stat().st_size
        assert entry["sha256"] == publish.sha256_ref(path)
    # the same shape publish.py writes, so follow.py --ingest-bundles reads either
    assert doc["table"] == TABLE and doc["chain_id"] == 16602
    assert doc["ref"] == "keccak256(hand-NN.bundle.json)"
    assert doc["published"] == [1, 2] and doc["failed"] == []


# ------------------------------------------------ (c) failure at settle: fail closed


def test_a_failed_upload_stops_settlement_and_records_the_error(tmp_path):
    """No settle() on a record nobody can fetch; the hash is already anchored, the run stops."""
    def upload(path: Path) -> str:
        raise publish.PublishError(f"{Path(path).name}: client exited 1: node down")

    obj = make_runner(tmp_path, publisher=upload, state=2, hand_count=45, in_progress=False)
    obj._record(1, turn(1))

    with pytest.raises(r.PublicationFailed) as exc:
        obj.step()

    assert "hand 1" in str(exc.value) and "3" in str(exc.value)
    assert [t[0] for t in obj.chain.sent] == ["anchorHand"], \
        "settle() must not follow a failed upload"
    doc = manifest(tmp_path)
    assert doc["hands"]["1"].get("root") is None
    assert "node down" in doc["hands"]["1"]["error"]
    assert doc["failed"] == [1] and doc["published"] == []


# ------------------------------------------------------ (d) retries: transient fault


def test_three_tries_then_success_still_settles(tmp_path):
    """A provider 5xx costs a retry, not a table; three failures are a stop."""
    attempts: list[int] = []

    def upload(path: Path) -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise publish.PublishError("upload timed out after 600s")
        return "0x" + "12" * 32

    obj = make_runner(tmp_path, publisher=upload, state=2, hand_count=45, in_progress=False)
    obj._record(1, turn(1))

    assert obj.step() == "done"

    assert len(attempts) == 3, f"expected 3 tries, saw {len(attempts)}"
    assert [t[0] for t in obj.chain.sent] == ["anchorHand", "settle"]
    assert manifest(tmp_path)["hands"]["1"]["root"] == "0x" + "12" * 32


# ------------------------------------------------------------ (e) resume: pay once


def test_a_hand_already_published_is_not_uploaded_again(tmp_path):
    """The manifest is the resume state: a matching ref and root suppress the upload."""
    for hand in (1, 2):
        (tmp_path / f"hand-{hand:02d}.bundle.json").write_bytes(
            json.dumps({"hand": hand, "entries": []}).encode())
    done = tmp_path / "hand-01.bundle.json"
    publish.record_published(tmp_path / "published.json", 1,
                             publish.published_entry(done, "0x" + "ee" * 32),
                             table=TABLE, chain_id=16602, indexer=None)
    events: list[tuple] = []
    obj = make_runner(tmp_path, publisher=recording_upload(events, "0x" + "ff" * 32),
                      state=2, hand_count=45, in_progress=False)

    assert obj.step() == "done"

    assert [e for e in events if e[0] == "upload"] == [("upload", "hand-02.bundle.json")], \
        f"the already-published hand was uploaded again: {events}"
    assert [t[1] for t in obj.chain.sent if t[0] == "anchorHand"] == [1, 2]
    assert obj.chain.sent[-1] == ("settle",)
    assert manifest(tmp_path)["hands"]["1"]["root"] == "0x" + "ee" * 32


# ------------------------------------------------------- (f) no publisher: unchanged


def test_without_a_publisher_the_anchor_is_unchanged_and_says_local_only(tmp_path, capsys):
    """Local/anvil runs keep today's behaviour — and say plainly that nobody can fetch the file."""
    obj = make_runner(tmp_path, state=2, hand_count=3, in_progress=False)
    obj._record(1, turn(1))
    obj._record(2, turn(1))
    obj._anchor(obj.flush_bundle())

    refs = [t[2] for t in obj.chain.sent]
    assert refs == [keccak((tmp_path / "hand-01.bundle.json").read_bytes()),
                    keccak((tmp_path / "hand-02.bundle.json").read_bytes())]
    out = capsys.readouterr().out
    assert out.count("local-only") == 1, f"expected one local-only line, got: {out!r}"
    assert not (tmp_path / "published.json").exists(), "no publisher must not write a manifest"


def test_without_a_publisher_settlement_is_unchanged(tmp_path, capsys):
    """No uploader to fail: the hash is anchored, settle() goes out, one local-only line."""
    obj = make_runner(tmp_path, state=2, hand_count=45, in_progress=False)
    obj._record(1, turn(1))

    assert obj.step() == "done"

    assert [t[0] for t in obj.chain.sent] == ["anchorHand", "settle"]
    out = capsys.readouterr().out
    assert out.count("local-only") == 1, f"expected one local-only line, got: {out!r}"
    assert not (tmp_path / "published.json").exists()


# ------------------------------------------------------------- the CLI flag's wiring


def test_publish_to_0g_requires_its_upload_targets():
    """A flag that cannot build an uploader must refuse before the table is played, naming the flag."""
    args = r.publisher_args(["--config", "x", "--publish-to-0g"])
    with pytest.raises(r.OperatorRefusal) as exc:
        r.build_publisher(args)
    assert "--zg-indexer" in str(exc.value) and "--zg-key-file" in str(exc.value)


def test_publish_to_0g_builds_an_uploader_through_publish_py(tmp_path, monkeypatch):
    key = tmp_path / "k.key"
    key.write_text("0x" + "9f" * 32 + "\n")
    monkeypatch.setattr(publish, "_client_binary", lambda: "/usr/local/bin/0g-storage-client")
    seen = {}
    monkeypatch.setattr(publish, "zerog_upload",
                        lambda client, path, **kw: seen.update(client=client, path=path, **kw)
                        or "0x" + "34" * 32)

    args = r.publisher_args(["--config", "x", "--publish-to-0g", "--zg-indexer", "https://idx",
                             "--zg-key-file", str(key), "--zg-rpc", "https://rpc",
                             "--max-gas-price-gwei", "100"])
    upload = r.build_publisher(args)
    assert upload is not None
    assert upload(tmp_path / "hand-01.bundle.json") == "0x" + "34" * 32
    assert seen["client"] == "/usr/local/bin/0g-storage-client"
    assert seen["indexer"] == "https://idx" and seen["rpc"] == "https://rpc"
    assert seen["key"] == "0x" + "9f" * 32, "the key was not read from the file"
    assert seen["gas_price_gwei"] == 100


def test_no_flag_means_no_publisher():
    assert r.build_publisher(r.publisher_args(["--config", "x"])) is None
