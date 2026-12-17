"""The Go/Python encoder divergence: CLOSED by canon-v6, recorded here as history.

`tools/probe_escapes.py` sent a strategy containing `&` to provider 0x2161…348c on 2026-12-14 and
compared both renderings of each hash against the signature the enclave returned:

    RESPONSE  signed e81785…  python e81785…  MATCH   go-escape 3501aa…  NO
    REQUEST   signed 94ffaf…  python 32ad00…  NO      go-escape 94ffaf…  MATCH

So the enclave HTML-escapes the REQUEST and not the RESPONSE. Under canon-v5 that asymmetry was a
bug: a request containing '&' produced a reqHash the TEE never signed, so an HONEST operator failed
SIGNER. The mitigation was to refuse the diverging characters at both layers.

canon-v6 removed the divergence by adopting the enclave's request escaping as canon's own rule
(docs/canon-v6.txt §2). The characters are now legal, the measurements stay in
tests/fixtures/encoder_probe.json and encoder1_angle_measurement.json as the record of why v6
exists, and these tests assert the post-v6 behaviour: render, escape, hash — no refusal.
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
import prompt_template  # noqa: E402

PUBLIC_STATE = {
    "ante": 0, "bb": 20, "board": ["Ah", "7d", "2c"], "button": 4, "hand": 3, "level": 0,
    "seats": [
        {"can_raise": True, "chips": 2380, "contrib": 20, "folded": True, "seat": i,
         "state": "folded", "street_contrib": 0} for i in (0, 1, 4, 5)
    ] + [
        {"can_raise": True, "chips": 2260, "contrib": 60, "folded": False, "seat": 2,
         "state": "active", "street_contrib": 20},
        {"can_raise": True, "chips": 2200, "contrib": 80, "folded": False, "seat": 3,
         "state": "active", "street_contrib": 40},
    ],
    "street": "flop", "to_call": 20, "pot": 240, "raise_count": 1,
    "street_contrib": [0, 0, 20, 40, 0, 0],
}  # fmt: skip


def _render(strategy: str) -> list:
    payload = prompt_template.build(
        prompt=strategy, public_state=PUBLIC_STATE, seat=3, hole=(48, 50), turn_seconds=90,
    )
    return prompt_template.check(payload)


def _request_json(strategy: str) -> str:
    payload = prompt_template.build(
        prompt=strategy, public_state=PUBLIC_STATE, seat=3, hole=(48, 50), turn_seconds=90,
    )
    request, _fields = canon.build_request(
        prompt=strategy, public_state=PUBLIC_STATE, seat=3, hole=(48, 50),
        model="glm-5.3-flash", params={"max_tokens": 1500, "seed_policy": "fixed",
                                      "temperature": 0.0, "top_p": 1.0},
        seed=1, hand=3, turn=0, table="t", messages=payload["messages"],
    )
    return request.decode("utf-8")


def test_an_ampersand_renders_and_the_request_escapes_it_like_go():
    """The measured divergence, now on the same side: canon writes \\u0026, as the enclave does."""
    strategy = "Bet the pot when the price is right & the board is dry."
    assert _render(strategy) == []
    text = _request_json(strategy)
    assert "&" not in text.replace("\\u0026", ""), "a raw '&' survived into the request"
    assert "\\u0026" in text


def test_an_angle_bracket_renders_and_is_escaped():
    assert _render("Raise < 40 chips when ahead and bail > 300 behind.") == []
    text = _request_json("Raise < 40 chips when ahead and bail > 300 behind.")
    assert "\\u003c" in text and "\\u003e" in text
    assert "<" not in text and ">" not in text


def test_a_backspace_renders_as_the_two_character_escape():
    """v5 wrote \u0008 and the enclave wrote \b; v6 writes \b, so the turn is sendable."""
    assert _render("Bet the pot\x08when ahead.") == []
    assert "\\bwhen" in _request_json("Bet the pot\x08when ahead.")


def test_nul_is_still_refused():
    """A content rule now, not an encoding one: a raw NUL in prose is never meaningful."""
    assert _render("Bet the pot\x00when ahead.")


def test_whitespace_control_characters_never_reach_the_wire():
    """\\f and \\v are collapsed by _clean before the encoder sees them.

    Pinned because the reasoning matters — a later change to _clean that stopped collapsing them
    would change the bytes sent, and this test would catch it.
    """
    for raw in ("\x0c", "\x0b"):
        payload = prompt_template.build(
            prompt="pot" + raw + "odds", public_state=PUBLIC_STATE, seat=3, hole=(48, 50),
            turn_seconds=90,
        )
        assert raw not in payload["user"], (
            f"{raw!r} survived into the rendered user message"
        )


def test_ordinary_punctuation_still_renders():
    problems = _render(
        "Raise when ahead; fold to pressure, call with pot odds of 2:1. "
        "If the price is right (say 25% equity) the math decides: it is rarely wrong."
    )
    assert problems == [], problems


def test_the_recorded_measurement_still_says_which_side_escaped():
    """The historical record must keep saying what it said: v6 did not rewrite the measurement.

    If the fixtures are ever regenerated and a signed hash no longer equals the Go escapehtml
    rendering, that is a provider change and the v6 decision needs re-measuring.
    """
    probe = json.load(open(os.path.join(ROOT, "tests", "fixtures", "encoder_probe.json"),
                           encoding="utf-8"))
    assert probe["request"]["go_escapehtml"] == probe["request"]["signed"]
    assert probe["response"]["python"] == probe["response"]["signed"]
    assert probe["request"]["python"] != probe["request"]["signed"]

    angle = json.load(open(os.path.join(ROOT, "tests", "fixtures",
                                        "encoder1_angle_measurement.json"), encoding="utf-8"))
    assert angle["hashes"]["go_escapehtml"] == angle["signed_req_hash"]
    assert angle["hashes"]["canon"] != angle["signed_req_hash"]
