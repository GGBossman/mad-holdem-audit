"""Runner.run(until_settled=True) must run until the table is done, not stop at a step count.

Live 45-hand run at e9c5923: the runner abandoned hand 3 turn 13 (two unparseable answers),
correctly stopped calling the model, and waited for actTimeout. run() had a hard max_steps=2000
loop at 50 ms per step and ignored until_settled, so it printed 'step limit reached' and returned
mid-hand with the table still in progress. A real 90 s turn clock is ~600 polling steps; three
timeouts in one game exhaust the cap. The operator would walk away from a live table.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import runner as r  # noqa: E402


class _Scripted:
    """A runner whose step() reports waiting N times, then done."""

    POLL_ACTIVE = getattr(r.Runner, "POLL_ACTIVE", 0.05)
    POLL_WAITING = getattr(r.Runner, "POLL_WAITING", 0.05)

    def __init__(self, waits: int):
        self.waits, self.steps, self.slept = waits, 0, []

    def step(self):
        self.steps += 1
        if self.steps <= self.waits:
            return "no move recorded; waiting for the timeout"
        return "done"


def _run(rr, **kw):
    real = r.time.sleep
    r.time.sleep = lambda s: rr.slept.append(s)
    try:
        r.Runner.run(rr, **kw)
    finally:
        r.time.sleep = real


def test_until_settled_is_not_capped_at_2000_steps():
    rr = _Scripted(waits=5000)
    _run(rr)
    assert rr.steps == 5001, f"run() stopped after {rr.steps} steps with the table unfinished"


def test_an_explicit_step_budget_is_still_honoured():
    rr = _Scripted(waits=5000)
    _run(rr, max_steps=3)
    assert rr.steps == 3


def test_waiting_for_a_clock_does_not_poll_every_50_ms():
    """A 90 s clock polled every 50 ms is ~1,800 x 5 RPC reads per abandoned turn."""
    rr = _Scripted(waits=3)
    _run(rr)
    assert rr.slept[:3] and min(rr.slept[:3]) >= 0.5, rr.slept
