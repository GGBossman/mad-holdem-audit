#!/usr/bin/env python3
"""The bundle resolver serves a LOCATOR, never bytes — checked without a database.

ADR-0019: the chain's `bundleRef` is keccak256 of the hand bundle file, and 0G Storage's id for the
same bytes is a merkle root. Neither is derivable from the other, so a mapping has to be served
somewhere. Because whoever fetches the bytes recomputes `keccak256(bytes)` and compares it to the
chain, the mapping is a convenience and not a trust point — which is exactly why this endpoint must
never serve bytes or a claim that could be mistaken for one.

This file drives `Reader.bundles` through a fake connection so the shape is pinned on CI, where the
Postgres-backed indexer tests skip.

Run: .venv/bin/python -m pytest tests/test_indexer_bundles.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import services.indexer.api as api  # noqa: E402

TABLE = "0x" + "73" * 20
REF = "0x" + "ab" * 32
ROOT_0G = "0x" + "5c" * 32


class Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class Conn:
    """Just enough of a psycopg connection for a read: one canned result per query."""

    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=None):
        return Cursor(self.rows)


def reader(rows):
    return api.Reader(Conn(rows))


def test_a_published_hand_names_its_root_and_how_to_fetch_it():
    # (hand, bundle_ref, anchored, cid, published_at, canon_version)
    r = reader([(7, REF, True, ROOT_0G, None, None)])
    out = r.bundles(TABLE)
    assert len(out) == 1
    row = out[0]
    assert row["hand"] == 7
    assert row["ref"] == REF, "the chain's ref must travel with the locator, or the bytes are unverifiable"
    assert row["storage"] == "0g"
    assert row["root"] == ROOT_0G
    assert ROOT_0G in row["retrieve"]
    assert "download" in row["retrieve"]


def test_the_payload_never_carries_bytes():
    """A resolver that served bytes would invite trusting them instead of hashing them."""
    r = reader([(7, REF, True, ROOT_0G, None, None)])
    row = r.bundles(TABLE)[0]
    for forbidden in ("bytes", "body", "bundle", "content", "data"):
        assert forbidden not in row, f"the resolver must not carry {forbidden!r}"


def test_an_unpublished_hand_is_reported_as_unresolvable_not_as_an_empty_answer():
    """D-20: a check may not pass over zero items — say the hand has no locator."""
    r = reader([(8, REF, True, None, None, None)])
    row = r.bundles(TABLE)[0]
    assert row["storage"] is None
    assert row["root"] is None
    assert row["retrieve"] is None
    assert row["ref"] == REF, "the ref is still known even when the bytes are not locatable"


def test_an_unanchored_hand_is_visible_as_unanchored():
    r = reader([(9, "0x" + "00" * 32, False, None, None, None)])
    row = r.bundles(TABLE)[0]
    assert row["anchored"] is False


def test_one_hand_lookup_returns_that_hand_or_nothing():
    r = reader([(1, REF, True, ROOT_0G, None, None), (2, REF, True, ROOT_0G, None, None)])
    assert r.bundle(TABLE, 2)["hand"] == 2
    assert r.bundle(TABLE, 3) is None
