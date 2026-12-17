"""Live prompt evaluation: does the rendered envelope produce a legal MOVE, every time?

This is the test that decides whether the product works. A prompt that reads well but yields
prose is worthless, because `canon.parse_response` requires exactly `MOVE|k|s\\n`.

It spends real router credits (one call per case, spaced). Skipped unless MADHOLDEM_LIVE=1.

    MADHOLDEM_LIVE=1 .venv/bin/python -m pytest tests/test_prompt_live.py -q -s
"""

from __future__ import annotations

import os
import time

import pytest

import canon
import prompt_template as pt

LIVE = os.environ.get("MADHOLDEM_LIVE") == "1"
PROV = "0x2161583F7Ba3A01C011987e418f8cE957649348c"

pytestmark = pytest.mark.skipif(not LIVE, reason="needs MADHOLDEM_LIVE=1 (spends credits)")

BASE = {
    "ante": 0, "bb": 20, "board": ["Ah", "7d", "2c"], "button": 3, "hand": 7, "level": 0,
    "pot": 240, "raise_count": 2, "street": "flop", "to_call": 60,
    "street_contrib": [60] * 6,
    "seats": [
        {"can_raise": False, "chips": 2400, "contrib": 60, "folded": False, "seat": 0,
         "state": "active", "street_contrib": 60},
        {"can_raise": False, "chips": 2400, "contrib": 60, "folded": False, "seat": 1,
         "state": "active", "street_contrib": 60},
        {"can_raise": False, "chips": 2400, "contrib": 60, "folded": True, "seat": 2,
         "state": "folded", "street_contrib": 60},
        {"can_raise": True, "chips": 2340, "contrib": 60, "folded": False, "seat": 3,
         "state": "active", "street_contrib": 60},
        {"can_raise": False, "chips": 2400, "contrib": 60, "folded": False, "seat": 4,
         "state": "active", "street_contrib": 60},
        {"can_raise": False, "chips": 2400, "contrib": 60, "folded": False, "seat": 5,
         "state": "active", "street_contrib": 60},
    ],
}

STRATEGIES = {
    "rock": "Play only premium hands. Fold almost everything. When you do play, bet big.",
    "station": "Call with any pair or draw. Rarely raise. You like to see showdowns.",
    "maniac": "Apply relentless pressure. Bet and raise often, especially as a bluff.",
}


def _call(payload, max_tokens=200, effort="low"):
    import requests

    key = ""
    for line in open(os.path.expanduser("~/.hermes/.env")):
        if line.startswith(("ZERO_G_API_KEY=", "0G_API_KEY=")):
            key = line.split("=", 1)[1].strip()
            break

    body = {
        "model": "glm-5.3-flash",
        "messages": [{"role": "system", "content": payload["system"]},
                     {"role": "user", "content": payload["user"]}],
        "max_tokens": max_tokens, "temperature": 0, "top_p": 1, "stream": False,
    }
    if effort:
        body["reasoning_effort"] = effort
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
               "User-Agent": "mad-holdem/1.0", "X-0G-Provider-Address": PROV,
               "X-0G-Provider-Identity": "0g"}
    t0 = time.time()
    r = requests.post("https://router-api.0g.ai/v1/chat/completions",
                      json=body, headers=headers, timeout=180)
    dt = time.time() - t0
    text = (r.json().get("choices", [{}])[0].get("message", {}).get("content") or "")
    return text.encode(), dt


def test_a_rendered_turn_yields_a_parseable_move():
    """The one property that matters: the model answers in the envelope we can act on."""
    failures = []
    for name, strategy in STRATEGIES.items():
        payload = pt.build(strategy, BASE, 3, ("As", "Ks"))
        assert pt.check(payload) == []
        resp, dt = _call(payload)
        try:
            kind, size = canon.parse_response(resp)
        except ValueError as exc:
            failures.append(f"{name}: {exc}; raw={resp[:60]!r}")
            print(f"  {name:10s} {dt:5.1f}s  UNPARSEABLE  {resp[:50]!r}")
            continue
        print(f"  {name:10s} {dt:5.1f}s  kind={kind} size={size}  {resp[:40]!r}")
        assert dt < 30, f"{name} took {dt:.1f}s, over the 30s turn clock"
        time.sleep(3.5)
    assert not failures, "unparseable responses:\n" + "\n".join(failures)


def test_strategy_actually_changes_the_move():
    """If all three personas play identically, the prompt is decorative."""
    moves = {}
    # A spot where a rock and a maniac should disagree: facing a big bet with second pair.
    spot = dict(BASE, pot=600, to_call=400)
    spot["seats"] = [dict(s) for s in BASE["seats"]]
    for name, strategy in STRATEGIES.items():
        payload = pt.build(strategy, spot, 3, ("Qd", "Qc"))
        resp, dt = _call(payload)
        try:
            moves[name] = canon.parse_response(resp)
        except ValueError:
            moves[name] = ("unparseable", resp[:40])
        print(f"  {name:10s} {dt:5.1f}s  {moves[name]}")
        time.sleep(3.5)
    assert len({m[0] for m in moves.values() if isinstance(m[0], int)}) > 1, (
        f"all personas chose the same action kind: {moves}")


def test_no_legal_move_contradiction():
    """Facing a bet, the model must not check; with nothing to call, it must not fold for free."""
    facing = pt.build(STRATEGIES["rock"], BASE, 3, ("7s", "2d"))
    resp, _ = _call(facing)
    kind, size = canon.parse_response(resp)
    assert not (kind == canon.KIND_CHECK), "checked while facing a bet"
    time.sleep(3.5)

    free = dict(BASE, to_call=0)
    payload = pt.build(STRATEGIES["station"], free, 3, ("As", "Ad"))
    resp, _ = _call(payload)
    kind, _size = canon.parse_response(resp)
    assert kind != canon.KIND_FOLD, "folded when checking was free"
