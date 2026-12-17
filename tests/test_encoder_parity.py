"""Go/Python encoder parity, pinned against a Go reference instead of a claim.

`tools/probe_escapes.py` measured, against a live enclave, that the REQUEST hashes with Go's HTML
escaping and the RESPONSE with raw UTF-8 (fixture: tests/fixtures/encoder_probe.json). canon-v5
implemented the raw rule for requests and diverged; canon-v6 implements the request rule the
enclave actually uses, so canon.canonical_json now matches Go's SetEscapeHTML(true) output.

What this file holds:
  * canon's request encoder equals Go's default encoder on a document with & < > and controls;
  * it no longer equals Go's raw encoder on those characters (the v5 behaviour is gone);
  * the recorded live measurement still says the provider escaped the request and not the
    response — history, not an open divergence;
  * a request built through the production path (prompt_template + canon.build_request) renders
    '&' as \\u0026 on the wire.

`tools/goencoder` renders a document both ways. If Go is not installed these tests skip; the
recorded corpus in tests/fixtures/canon_v6_escape_corpus.json then holds the encoder.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import canon  # noqa: E402

GOENCODER = os.path.join(ROOT, "tools", "goencoder")
PROBE = os.path.join(ROOT, "tests", "fixtures", "encoder_probe.json")


def go_encode(doc: dict) -> dict:
    """Run the Go reference and return {'escapehtml': str, 'raw': str}."""
    out = subprocess.run(
        ["go", "run", "main.go"], cwd=GOENCODER, input=json.dumps(doc),
        capture_output=True, text=True, timeout=180,
    )
    assert out.returncode == 0, out.stderr
    lines = dict(line.split(" ", 1) for line in out.stdout.strip().splitlines())
    return {"escapehtml": lines["escapehtml"], "raw": lines["raw"]}


needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="go not installed")


@needs_go
def test_canon_matches_go_default_escaping_for_a_request():
    """canon-v6 §2: the request encoder IS Go's SetEscapeHTML(true) encoder."""
    doc = {
        "model": "glm-5.3-flash",
        "messages": [{"role": "user", "content": "a&b<c>d tab\there nl\nhere bs\b ff\f"}],
        "max_tokens": 24, "temperature": 0.0, "top_p": 1.0, "stream": False,
    }
    go = go_encode(doc)
    assert canon.canonical_json(doc) == go["escapehtml"], (
        "canon.canonical_json no longer matches Go's default (escapehtml) encoding"
    )


@needs_go
def test_canon_no_longer_matches_go_raw_escaping_for_those_characters():
    """The v5 behaviour is gone: on the diverging characters canon now differs from raw Go."""
    doc = {"content": "a&b<c>\b\f"}
    go = go_encode(doc)
    assert canon.canonical_json(doc) == go["escapehtml"]
    assert canon.canonical_json(doc) != go["raw"], (
        "canon still writes the HTML characters raw, so ENCODER-1 has regressed"
    )


@needs_go
def test_the_recorded_measurement_still_names_the_two_rules():
    """Reads the recorded live measurement and asserts it says what the register says.

    This is history: the provider escapes the request and leaves the response raw. canon-v6 chose
    the request rule for requests and left the response rule alone.
    """
    if not os.path.exists(PROBE):
        pytest.skip("no live encoder measurement: run tools/probe_escapes.py")
    probe = json.load(open(PROBE, encoding="utf-8"))
    req, resp = probe["request"], probe["response"]

    def rule(side: dict) -> str:
        if side["python"] == side["signed"]:
            return "raw"
        if side["go_escapehtml"] == side["signed"]:
            return "escapehtml"
        return "unknown"

    assert rule(resp) == "raw", "the response no longer hashes raw UTF-8 — re-measure"
    assert rule(req) == "escapehtml", "the request no longer hashes HTML-escaped — re-measure"


def test_a_request_with_an_ampersand_renders_and_escapes():
    """Post-v6: the bad turn is built, and it carries the bytes the enclave will hash."""
    import prompt_template

    state = {
        "ante": 0, "bb": 20, "board": [], "button": 4, "hand": 1, "level": 0, "street": "preflop",
        "to_call": 20, "pot": 30, "raise_count": 0, "street_contrib": [0, 0, 0, 20, 0, 0],
        "seats": [{"can_raise": True, "chips": 2500, "contrib": 0, "folded": False, "seat": i,
                   "state": "active", "street_contrib": 0} for i in range(6)],
    }
    payload = prompt_template.build(
        prompt="Bet when price & position agree.", public_state=state, seat=3, hole=(48, 50),
        turn_seconds=90,
    )
    assert prompt_template.check(payload) == []
    request, _fields = canon.build_request(
        prompt="Bet when price & position agree.", public_state=state, seat=3, hole=(48, 50),
        model="glm-5.3-flash", params={"max_tokens": 1500, "seed_policy": "fixed",
                                      "temperature": 0.0, "top_p": 1.0},
        seed=1, hand=1, turn=0, table="t", messages=payload["messages"],
    )
    text = request.decode("utf-8")
    assert "price \\u0026 position" in text
    assert "price & position" not in text
