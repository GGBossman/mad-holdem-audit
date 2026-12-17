#!/usr/bin/env python3
"""publish.py — the record publisher's guarantees, with no network and no wallet.

The property under test is the one that was missing: `bundleRef[hand]` is
keccak256(h Hand-NN.bundle.json), a stranger must be able to obtain those bytes, and the bytes
obtained must be the ones the chain committed to. Everything here runs the real code paths against
a fake uploader/downloader, so the tests do not depend on 0G Storage being up.

Run: .venv/bin/python -m pytest tests/test_publish.py -q
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import publish  # noqa: E402


def write_run(tmp: Path, hands=(1, 2, 3), payload=b'{"entries": []}') -> Path:
    art = tmp / "run"
    art.mkdir(parents=True, exist_ok=True)
    for h in hands:
        (art / f"hand-{h:02d}.bundle.json").write_bytes(payload + f" {h}".encode())
    return art


# ------------------------------------------------------------------ the ref convention


def test_the_ref_is_keccak_of_the_file_bytes(tmp_path):
    """`anchorHand` stores keccak256 of the file; nothing else may be called a ref."""
    from eth_utils import keccak

    path = tmp_path / "hand-01.bundle.json"
    path.write_bytes(b"a real bundle")
    assert publish.bundle_ref(path) == keccak(b"a real bundle")
    assert len(publish.bundle_ref(path)) == 32


def test_hand_bundles_ignores_everything_that_is_not_a_hand_bundle(tmp_path):
    art = write_run(tmp_path)
    (art / "bodies.json").write_text("{}")
    (art / "published.json").write_text("{}")
    (art / "hand-04.bundle.json.tmp").write_text("{}")
    (art / "bad-responses.jsonl").write_text("")
    assert sorted(publish.hand_bundles(art)) == [1, 2, 3]


# ------------------------------------------------------- comparing files to the chain


def test_compare_refs_passes_when_every_file_matches_the_anchor(tmp_path):
    art = write_run(tmp_path)
    refs = {h: "0x" + publish.bundle_ref(p).hex() for h, p in publish.hand_bundles(art).items()}
    problems, notes = publish.compare_refs(refs, art)
    assert problems == []


def test_compare_refs_names_a_tampered_bundle(tmp_path):
    """The failure the anchor exists to catch: a file that is not the anchored one."""
    art = write_run(tmp_path)
    refs = {1: "0x" + publish.bundle_ref(art / "hand-01.bundle.json").hex()}
    (art / "hand-01.bundle.json").write_bytes(b'{"entries": [{"turn": 9}]}')  # rewritten
    problems, _ = publish.compare_refs(refs, art)
    assert len(problems) == 1
    assert "hand 1" in problems[0] and "hashes to" in problems[0]


def test_compare_refs_names_a_missing_bundle(tmp_path):
    art = write_run(tmp_path)
    refs = {7: "0x" + "11" * 32}
    problems, _ = publish.compare_refs(refs, art)
    assert len(problems) == 1
    assert "no hand-07.bundle.json" in problems[0]


def test_compare_refs_treats_an_unanchored_hand_as_a_note_not_a_failure(tmp_path):
    """A zero ref means the operator has not anchored that hand yet; it is not a lie."""
    art = write_run(tmp_path)
    problems, notes = publish.compare_refs({1: "0x" + "00" * 32}, art)
    assert problems == []
    assert any("not anchored" in n for n in notes)


def test_compare_refs_reports_a_file_the_chain_does_not_know(tmp_path):
    art = write_run(tmp_path)
    problems, notes = publish.compare_refs({}, art)
    assert problems == []
    assert len([n for n in notes if "no ref" in n]) == 3


# ------------------------------------------------------------------------- publishing


def test_publish_writes_one_entry_per_hand_with_ref_root_and_size(tmp_path):
    art = write_run(tmp_path, hands=(1, 2))
    seen = []

    def upload(path):
        seen.append(path.name)
        return "0x" + "ab" * 32

    out = tmp_path / "published.json"
    result = publish.publish_table(art, upload=upload, out=out, table="0xT", chain_id=16602,
                                   indexer="https://idx", log=lambda *_: None)
    assert seen == ["hand-01.bundle.json", "hand-02.bundle.json"]
    doc = json.loads(out.read_text())
    assert sorted(doc["hands"]) == ["1", "2"]
    for hand, entry in doc["hands"].items():
        path = art / f"hand-{int(hand):02d}.bundle.json"
        assert entry["ref"] == publish.bundle_ref(path).hex()
        assert entry["root"] == "0x" + "ab" * 32
        assert entry["size"] == path.stat().st_size
        assert entry["sha256"] == publish.sha256_ref(path)
    assert result["failed"] == []


def test_publish_is_resumable_and_does_not_re_upload_a_matching_hand(tmp_path):
    """A batch that died at hand 31 must not repeat 30 uploads to finish."""
    art = write_run(tmp_path, hands=(1, 2))
    out = tmp_path / "published.json"
    first = []
    publish.publish_table(art, upload=lambda p: (first.append(p.name), "0x" + "cd" * 32)[1],
                          out=out, log=lambda *_: None)
    assert len(first) == 2

    second = []
    publish.publish_table(art, upload=lambda p: (second.append(p.name), "0x" + "ef" * 32)[1],
                          out=out, log=lambda *_: None)
    assert second == [], "an already-published, unchanged hand was uploaded again"


def test_publish_re_uploads_a_hand_whose_file_changed(tmp_path):
    art = write_run(tmp_path, hands=(1,))
    out = tmp_path / "published.json"
    publish.publish_table(art, upload=lambda p: "0x" + "cd" * 32, out=out, log=lambda *_: None)
    (art / "hand-01.bundle.json").write_bytes(b"regenerated bundle")
    seen = []
    publish.publish_table(art, upload=lambda p: (seen.append(p.name), "0x" + "12" * 32)[1],
                          out=out, log=lambda *_: None)
    assert seen == ["hand-01.bundle.json"]


def test_publish_records_one_failure_and_keeps_the_rest(tmp_path):
    """One unreadable file must not lose the other hands of a paid table."""
    art = write_run(tmp_path, hands=(1, 2, 3))

    def upload(path):
        if path.name == "hand-02.bundle.json":
            raise publish.PublishError("hand-02.bundle.json: client exited 1: nope")
        return "0x" + "33" * 32

    out = tmp_path / "published.json"
    result = publish.publish_table(art, upload=upload, out=out, log=lambda *_: None)
    assert result["failed"] == [2]
    assert result["published"] == [1, 3]
    doc = json.loads(out.read_text())
    assert "nope" in doc["hands"]["2"]["error"]
    assert doc["hands"]["1"]["root"] == "0x" + "33" * 32


def test_publish_refuses_an_artifacts_dir_with_no_bundles(tmp_path):
    empty = tmp_path / "none"
    empty.mkdir()
    with pytest.raises(SystemExit):
        publish.publish_table(empty, upload=lambda p: "0x" + "00" * 32, log=lambda *_: None)


def test_publish_refuses_a_hand_that_has_no_bundle(tmp_path):
    art = write_run(tmp_path, hands=(1,))
    with pytest.raises(SystemExit):
        publish.publish_table(art, upload=lambda p: "0x" + "00" * 32, hands=[2],
                              log=lambda *_: None)


# -------------------------------------------------------------------------- verifying


def test_verify_passes_when_the_stored_bytes_reproduce_the_anchor(tmp_path):
    art = write_run(tmp_path, hands=(1,))
    out = tmp_path / "published.json"
    store = {}
    publish.publish_table(art, upload=lambda p: (store.setdefault("root", p.read_bytes()),
                                                 "0x" + "44" * 32)[1],
                          out=out, log=lambda *_: None)
    problems, notes = publish.verify_published(
        out, download=lambda root, dest: dest.write_bytes(store["root"]), log=lambda *_: None)
    assert problems == []
    assert any("reproduces the anchor" in n for n in notes)


def test_verify_names_bytes_that_do_not_match_the_anchor(tmp_path):
    """A resolver that serves other bytes is caught; the resolver is not trusted."""
    art = write_run(tmp_path, hands=(1,))
    out = tmp_path / "published.json"
    publish.publish_table(art, upload=lambda p: "0x" + "44" * 32, out=out, log=lambda *_: None)
    problems, _ = publish.verify_published(
        out, download=lambda root, dest: dest.write_bytes(b"someone edited this"),
        log=lambda *_: None)
    assert len(problems) == 1
    assert "stored bytes hash to" in problems[0]


def test_verify_names_a_hand_whose_upload_failed(tmp_path):
    art = write_run(tmp_path, hands=(1,))

    def upload(path):
        raise publish.PublishError("client exited 1: node down")

    out = tmp_path / "published.json"
    publish.publish_table(art, upload=upload, out=out, log=lambda *_: None)
    problems, _ = publish.verify_published(out, download=lambda r, d: None, log=lambda *_: None)
    assert len(problems) == 1 and "publication failed earlier" in problems[0]


# ------------------------------------------------------------------------ the client


def test_zerog_upload_parses_the_root_line(monkeypatch, tmp_path):
    class R:
        returncode = 0
        stdout = ("INFO[..] Data merkle root calculated root=0x" + "00" * 32 + "\n"
                  "INFO[..] file uploaded, root = 0x" + "5a" * 32 + "\n")
        stderr = ""

    monkeypatch.setattr(publish.subprocess, "run", lambda *a, **k: R())
    root = publish.zerog_upload("client", tmp_path / "f.json", rpc="r", key="0x" + "11" * 32,
                                indexer="i")
    assert root == "0x" + "5a" * 32


def test_zerog_upload_never_returns_a_root_on_a_failed_exit(monkeypatch, tmp_path):
    class R:
        returncode = 1
        stdout = "INFO[..] file uploaded, root = 0x" + "5a" * 32 + "\n"   # a lie after a failure
        stderr = "Error: insufficient funds"

    monkeypatch.setattr(publish.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(publish.PublishError):
        publish.zerog_upload("client", tmp_path / "f.json", rpc="r", key="k", indexer="i")


def test_zerog_upload_refuses_a_zero_exit_with_no_root(monkeypatch, tmp_path):
    class R:
        returncode = 0
        stdout = "INFO[..] upload took duration=5s\n"
        stderr = ""

    monkeypatch.setattr(publish.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(publish.PublishError):
        publish.zerog_upload("client", tmp_path / "f.json", rpc="r", key="k", indexer="i")


def test_a_missing_client_is_a_refusal_not_a_traceback(monkeypatch):
    monkeypatch.delenv("ZG_STORAGE_CLIENT", raising=False)
    monkeypatch.setattr(publish.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit):
        publish._client_binary()


# ------------------------------------------------------------------------- the key


def test_read_key_accepts_bare_hex_and_the_json_envelope(tmp_path):
    key = "0x" + "9f" * 32
    bare = tmp_path / "bare.key"
    bare.write_text(key + "\n")
    assert publish._read_key(str(bare)) == key
    js = tmp_path / "env.json"
    js.write_text(json.dumps({"private_key": key}))
    assert publish._read_key(str(js)) == key


def test_read_key_refuses_something_that_is_not_a_key(tmp_path):
    bad = tmp_path / "bad.key"
    bad.write_text("not-a-key")
    with pytest.raises(SystemExit):
        publish._read_key(str(bad))
