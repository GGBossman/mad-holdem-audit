"""The live proof of canon-v6, held as a test rather than a terminal transcript.

tests/fixtures/canon_v6_live_probe.json was produced by tools/probe_escapes.py: ONE request through
the production path (prompt_template -> canon.build_request -> runner.ZeroGModel) to provider
0x2161…348c, carrying an ampersand, a less-than sign, a greater-than sign and U+2028. The enclave
signed both hashes; this test recomputes both from the recorded bytes with canon's own functions
and requires equality.

If the fixture is absent (a checkout without a live measurement) the test skips. If it is present
and does not match, canon's encoder and the enclave have diverged again and ENCODER-1 is open.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import canon  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "canon_v6_live_probe.json")


def _probe() -> dict:
    if not os.path.exists(FIXTURE):
        pytest.skip("no live canon-v6 probe: run tools/probe_escapes.py --provider 0x2161…")
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


def test_the_probe_sent_the_v6_characters():
    probe = _probe()
    strategy = probe["strategy"]
    for char in ("&", "<", ">", "\u2028"):
        assert strategy.count(char) >= 1, f"the probe strategy lost {char!r}"
    assert probe["canon_id"] == canon.CANON_ID
    assert probe["calls"] == 1


def test_the_recorded_request_is_canonical_and_signed_exactly_as_canon_hashes_it():
    probe = _probe()
    raw = probe["request_json"].encode("utf-8")
    # Re-serialising the parsed body must reproduce the recorded bytes: the request is canonical.
    body = json.loads(probe["request_json"])
    assert canon.canonical_json(body).encode("utf-8") == raw
    # No raw HTML characters survived into the request; the escapes are the wire form.
    for raw_char in ("&", "<", ">"):
        assert raw_char not in probe["request_json"], f"raw {raw_char!r} in the request"
    for escape in ("\\u0026", "\\u003c", "\\u003e", "\\u2028"):
        assert escape in probe["request_json"], f"missing {escape} in the request"
    assert canon.request_hash(raw) == "0x" + probe["signed_req_hash"]


def test_the_recorded_response_hashes_under_the_unchanged_response_rule():
    probe = _probe()
    raw = probe["response_json"].encode("utf-8")
    assert canon.response_hash(raw) == "0x" + probe["signed_resp_hash"]
    assert probe["response_hash_match"] is True
    assert probe["request_hash_match"] is True
    assert probe["signer"], "the receipt must name the TEE signer"
