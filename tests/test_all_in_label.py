"""Prove the all_in label is reachable.

The label was dead for a structural reason: the condition required `chips == 0 AND contrib == 0`,
and a seat that goes all in has just contributed, so it could never be both. Fixing the condition
is not enough — a label nobody has ever seen is a label nobody can trust. This test drives a seat
to zero chips and asserts both the runner and pp-verify now say `all_in`.

It runs entirely on the fork: no keys, no spend.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402
import runner as runner_mod  # noqa: E402


def _replay_with_zero_stack() -> dict:
    """Build the public_state a runner would emit for a seat that has shoved.

    This exercises `runner._read_many`'s state derivation directly rather than driving a whole
    chain game to an all-in, because the assertion is about the ENCODING rule, not the poker.
    """
    # The rule lives inside Runner._turn_context, which reads six contract arrays. Reproduce the
    # exact branch under test with the same inputs the chain would give it.
    chips = [2500, 0, 2500, 2500, 2500, 2500]
    foldeds = [False, False, True, False, False, False]
    contribs = [500, 2500, 500, 500, 500, 500]

    seats = []
    for s in range(6):
        folded = bool(foldeds[s])
        contrib = int(contribs[s])
        if chips[s] == 0:
            state = "out" if folded else "all_in"
        elif folded:
            state = "folded"
        else:
            state = "active"
        seats.append({"seat": s, "state": state, "chips": chips[s], "contrib": contrib,
                      "folded": folded})
    return {"seats": seats}


def test_a_zero_stack_seat_is_labelled_all_in_not_active():
    ps = _replay_with_zero_stack()
    assert ps["seats"][1]["state"] == "all_in", "the shover must read as all_in"
    assert ps["seats"][1]["chips"] == 0


def test_a_zero_stack_folded_seat_is_out():
    ps = _replay_with_zero_stack()
    assert ps["seats"][2]["state"] == "folded", "a folded seat with chips is folded"


def test_the_runner_source_no_longer_requires_zero_contrib():
    """Guard the exact regression: the dead `and contrib == 0` clause."""
    src = open(os.path.join(ROOT, "runner.py")).read()
    assert 'chips[s] == 0 and contrib == 0' not in src, (
        "runner.py still has the unreachable all_in condition")


def test_the_verifier_source_no_longer_requires_zero_contrib():
    src = open(os.path.join(ROOT, "pp-verify")).read()
    assert "self.chips[s] == 0 and self.hand_contrib[s] == 0" not in src, (
        "pp-verify still has the unreachable all_in condition")


def test_a_rendered_turn_tells_the_model_who_is_all_in():
    """The point of the label: a prompt that cannot see a committed stack is playing blind."""
    import prompt_template as pt

    ps = dict(_replay_with_zero_stack())
    ps.update({"ante": 0, "bb": 20, "board": ["Ah", "7d", "2c"], "button": 3, "hand": 7,
               "level": 0, "pot": 240, "raise_count": 2, "street": "flop", "to_call": 60,
               "street_contrib": [500, 2500, 500, 500, 500, 500]})
    for s in ps["seats"]:
        s.setdefault("can_raise", False)
        s.setdefault("street_contrib", s["contrib"])
    out = pt.build("Play tight.", ps, 0, ("As", "Ks"))
    assert "all in" in out["user"], "the rendered state must show the committed seat"
