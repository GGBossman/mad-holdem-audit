#!/usr/bin/env python3
"""probe_latency.py — what actually costs time in a poker turn?

The contract caps TURN_SECONDS at 90 and floors it at 30 (`TURN_SECONDS_MAX`/`TURN_SECONDS_MIN`,
`contracts/PromptTable.sol:102`, `:108`): the cap covers a 41-76s cold start, and it is a ceiling, not
a wait. This measures which lever moves latency: output budget, reasoning effort, or prompt length.

Every call is a real router call on a pinned TeeML listing. Spaced >=3.5s per the 0G skill.

    .venv/bin/python tests/probe_latency.py
"""

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PROV = "0x2161583F7Ba3A01C011987e418f8cE957649348c"
MODEL = "glm-5.3-flash"

# A real turn's state, trimmed to what the contract gives us today.
STATE = {
    "ante": 0, "bb": 20, "board": ["Ah", "7d", "2c"], "button": 3, "hand": 7, "level": 0,
    "pot": 240, "raise_count": 2, "street": "flop", "to_call": 60, "street_contrib": [60, 60, 60],
    "seats": [
        {"chips": 2400, "contrib": 60, "folded": False, "seat": 0, "state": "active"},
        {"chips": 2400, "contrib": 60, "folded": False, "seat": 1, "state": "active"},
        {"chips": 2400, "contrib": 60, "folded": True, "seat": 2, "state": "folded"},
        {"chips": 2340, "contrib": 60, "folded": False, "seat": 3, "state": "active"},
        {"chips": 2400, "contrib": 60, "folded": False, "seat": 4, "state": "active"},
        {"chips": 2400, "contrib": 60, "folded": False, "seat": 5, "state": "active"},
    ],
}

# The envelope the renderer will own: rules + action space + output contract.
SYSTEM_FULL = """You are playing no-limit Texas Hold'em, 6 seats, No-Limit, blinds 10/20.

YOUR ACTION SPACE
Reply with exactly two lines. Line 1 is your move and nothing else.
Line 1 format: MOVE|k|s
  k is the action: 0 fold, 1 check, 2 call, 3 bet, 4 raise
  s is the size, and only bet or raise use it:
    F = none (required for fold, check and call)
    0 = one third of the pot
    1 = one half of the pot
    2 = two thirds of the pot
    3 = the full pot
    15 = all in
Examples: MOVE|0|F  MOVE|1|F  MOVE|2|F  MOVE|3|2  MOVE|4|15
Line 2: one short sentence explaining the choice.

LEGALITY
You may check only when to_call is 0. You may bet only when nobody has bet this street.
You may raise only when someone has bet and you have chips behind. A bet or raise smaller
than the minimum is rounded up for you; one larger than your stack becomes all in.
An illegal or malformed line forfeits your turn: you will be checked or folded automatically.

TIME
You have under 30 seconds. Answer immediately from the state. Do not deliberate at length,
do not restate the hand, do not produce more than two lines.
"""

STATE_LINE = (
    "Hand {hand}, {street}, level {level} (blinds {bb}). Your seat: 3.\n"
    "Your cards: As Ks\n"
    "Board: Ah 7d 2c\n"
    "Pot {pot}. To call: {to_call}.\n"
    "Seats (chips / this street / folded):\n"
)


def render(state):
    rows = "\n".join(
        f"  seat {s['seat']}: {s['chips']} / {s['contrib']} / {'folded' if s['folded'] else 'in'}"
        for s in state["seats"])
    return (STATE_LINE.format(hand=state["hand"], street=state["street"], level=state["level"],
                              bb=state["bb"], pot=state["pot"], to_call=state["to_call"])
            + rows + "\nYour move:")


def call(max_tokens, effort=None, system=SYSTEM_FULL, note=""):
    import requests

    key = ""
    for line in open(os.path.expanduser("~/.hermes/.env")):
        if line.startswith(("ZERO_G_API_KEY=", "0G_API_KEY=")):
            key = line.split("=", 1)[1].strip()
            break

    payload = {
        "model": MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": render(STATE)}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "top_p": 1,
        "stream": False,
    }
    if effort:
        payload["reasoning_effort"] = effort

    h = {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
         "User-Agent": "mad-holdem/1.0", "X-0G-Provider-Address": PROV,
         "X-0G-Provider-Identity": "0g"}

    t0 = time.time()
    r = requests.post("https://router-api.0g.ai/v1/chat/completions",
                      json=payload, headers=h, timeout=180)
    dt = time.time() - t0
    body = r.json()
    text = (body.get("choices", [{}])[0].get("message", {}).get("content") or "")
    usage = body.get("usage", {})
    valid = text.startswith("MOVE|")
    print(f"  {note:26s} {dt:6.1f}s  out={usage.get('completion_tokens', '?'):>5}  "
          f"reason={usage.get('completion_tokens_details', {}).get('reasoning_tokens', 0):>5}  "
          f"{'OK ' if valid else 'EMPTY/BAD'}  {text[:26]!r}")
    return dt, valid, text


def main():
    print("=" * 92)
    print("A. Does the output budget drive latency?  (same prompt, same state)")
    print("=" * 92)
    for mt, note in ((1500, "max_tokens 1500 (today)"), (120, "max_tokens 120"),
                     (48, "max_tokens 48"), (24, "max_tokens 24")):
        call(mt, note=note)
        time.sleep(3.5)

    print()
    print("=" * 92)
    print("B. Reasoning effort — the hidden token cost")
    print("=" * 92)
    for effort, note in ((None, "no effort field"), ("low", "reasoning_effort low"),
                         ("high", "reasoning_effort high")):
        call(1500, effort=effort, note=note)
        time.sleep(3.5)

    print()
    print("=" * 92)
    print("C. Prompt length — does a rich envelope cost time?")
    print("=" * 92)
    call(120, system="You are playing poker. Reply MOVE|k|s.", note="tiny system (30 chars)")
    time.sleep(3.5)
    call(120, system=SYSTEM_FULL, note=f"full envelope ({len(SYSTEM_FULL)} chars)")
    time.sleep(3.5)
    long_sys = SYSTEM_FULL + ("\n\nSTRATEGY\n" + "Play tight from early position. " * 120)
    call(120, system=long_sys, note=f"long envelope ({len(long_sys)} chars)")


if __name__ == "__main__":
    main()
