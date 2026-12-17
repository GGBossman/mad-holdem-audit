#!/usr/bin/env python3
"""A restart mid-hand must not destroy that hand's bundle.

Proved failure (12-15): `_record` only appends to an in-memory dict and `flush_bundle` runs when the
hand ends, so a crash at turn 200 of hand 12 left the first 199 turns nowhere. Reproduced by
recording two turns, dropping the object, and recording a third: the anchored bundle held `[3]`
only, and `anchorHand` is once-per-hand, so it could not be re-anchored — a permanent, unprovable
hole in an honest operator's record.

The fix is a per-turn journal beside the bundles: each recorded entry is appended to
`<artifacts>/.journal/hand-NN.jsonl` as it happens, `flush_bundle` merges journal + memory by turn
and deletes the journal, and a new Runner seeds its in-memory bundles from whatever journals are on
disk so the hand completes normally. The journal is bound to one table: resuming into a different
table's artifacts is refused rather than silently mixing two records.

Run: .venv/bin/python -m pytest tests/test_bundle_journal.py -q
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import runner as r  # noqa: E402

TABLE = "0x73aAfAD03Ddc22eb904b9f472F75c2Fe1941e109"


def light(artifacts: Path, table: str = TABLE) -> "r.Runner":
    """A Runner with only the state bundling needs — no chain, no model, nothing broadcast.

    It runs the same `_init_bundles` that `__init__` runs, so a resumed object is built exactly the
    way a restarted process builds one.
    """
    obj = object.__new__(r.Runner)
    obj.artifacts = Path(artifacts)
    obj.bundles = {}
    obj.table_address = table
    obj._init_bundles()
    return obj


def turn(n: int, seat: int = 0) -> dict:
    return {"turn": n, "seat": seat, "kind": 1, "size": 2}


# ------------------------------------------------------------------ the failure itself


def test_a_turn_recorded_before_a_crash_survives_into_the_bundle(tmp_path):
    first = light(tmp_path)
    first._record(1, turn(1))
    first._record(1, turn(2))
    # crash: the object is dropped before the hand ends, so flush_bundle never ran
    del first

    restarted = light(tmp_path)
    assert sorted(e["turn"] for e in restarted.bundles.get(1, [])) == [1, 2], \
        "a restarted runner did not recover the turns already played"
    restarted._record(1, turn(3))
    restarted.flush_bundle()

    doc = json.loads((tmp_path / "hand-01.bundle.json").read_text())
    assert [e["turn"] for e in doc["entries"]] == [1, 2, 3], \
        "the anchored bundle dropped turns that were played before the restart"


def test_the_journal_is_removed_once_the_bundle_exists(tmp_path):
    obj = light(tmp_path)
    obj._record(1, turn(1))
    assert (tmp_path / ".journal" / "hand-01.jsonl").exists()
    obj.flush_bundle()
    assert not (tmp_path / ".journal" / "hand-01.jsonl").exists()
    assert (tmp_path / "hand-01.bundle.json").exists()


def test_a_turn_recorded_twice_appears_once(tmp_path):
    """A retried turn must not duplicate a leaf: the chain has one for that index."""
    obj = light(tmp_path)
    obj._record(1, turn(1))
    obj._record(1, turn(1))
    obj._record(1, {"turn": 1, "seat": 0, "kind": 2, "size": 3})   # the later, real move wins
    obj.flush_bundle()
    doc = json.loads((tmp_path / "hand-01.bundle.json").read_text())
    assert len(doc["entries"]) == 1
    assert doc["entries"][0]["kind"] == 2


def test_the_bundle_is_written_atomically(tmp_path):
    """A crash during the write must not leave a half-written bundle where a full one should be."""
    obj = light(tmp_path)
    obj._record(1, turn(1))
    obj.flush_bundle()
    assert (tmp_path / "hand-01.bundle.json").exists()
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".hand-01")]
    assert leftovers == [], f"temporary file left behind: {leftovers}"


def test_no_artifacts_dir_still_means_no_files(tmp_path):
    obj = object.__new__(r.Runner)
    obj.artifacts = None
    obj.bundles = {}
    obj.table_address = TABLE
    obj._init_bundles()
    obj._record(1, turn(1))
    assert obj.flush_bundle() == set()
    assert list(tmp_path.iterdir()) == []


# ----------------------------------------------------------------- journal ownership


def test_resuming_into_another_tables_artifacts_is_refused(tmp_path):
    """Two tables sharing a directory must not merge two records into one bundle."""
    a = light(tmp_path)
    a._record(1, turn(1))
    with pytest.raises(RuntimeError):
        light(tmp_path, table="0xE4A9Ace81BCaa9067cc84d95FF694055fF8503d5")


def test_a_fresh_directory_has_no_owner_and_accepts_any_table(tmp_path):
    obj = light(tmp_path, table="0xdeadBEEF00000000000000000000000000000001")
    assert obj.bundles == {}


def test_a_corrupt_journal_line_is_skipped_not_fatal(tmp_path):
    """A torn last line from a hard kill must not make the table unresumable."""
    j = tmp_path / ".journal"
    j.mkdir()
    (j / "table").write_text(TABLE + "\n")
    (j / "hand-01.jsonl").write_text(
        json.dumps(turn(1)) + "\n" + json.dumps(turn(2)) + "\n" + '{"turn": 3, "se')
    obj = light(tmp_path)
    assert sorted(e["turn"] for e in obj.bundles[1]) == [1, 2]


def test_the_constructor_is_what_resumes_a_run(tmp_path):
    """The recovery must be wired into `Runner.__init__`, or a real restart still loses the hand."""
    import inspect

    src = inspect.getsource(r.Runner.__init__)
    assert "_init_bundles()" in src, "Runner.__init__ no longer seeds bundles from the journal"
    assert 'cfg.get("table")' in src, "Runner.__init__ no longer records which table it plays"

