"""A re-ask must fit in the turn clock, or it is a paid call that cannot land.

The contract gives a turn 90 s (`TURN_SECONDS`). `play_turn` re-asks once on an unparseable
answer and once on an illegal one, each re-ask a full model call (median 17.2 s over the six
re-asks visible in `measurements/live45-attempt2-2026-12-14.log`). Starting a second call with
less than `Runner.REASK_MIN_SECONDS` left buys a completion that the clock expires before `act`
can submit: the turn is lost either way, and the second call is pure waste.

The rule under test:

  * remaining = liveDeadline - latest block timestamp, read the way `step` reads it;
  * remaining < REASK_MIN_SECONDS  -> skip the re-ask, log remaining vs the minimum, abandon
    the turn (actTimeout decides), send and record nothing;
  * remaining >= REASK_MIN_SECONDS -> re-ask as today;
  * deadline unreadable (a fake/mock table without one) -> re-ask as today: no evidence the
    clock is short is not evidence that it is.

Fake chain/table/model, same harness as test_runner_never_rewrites_a_move.py. Nothing is
broadcast and no live provider is called.
"""
from __future__ import annotations

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import runner as r  # noqa: E402
import test_runner_never_rewrites_a_move as h  # noqa: E402

CALL, CHK = h.CALL, h.CHK
NONE = h.NONE
ILLEGAL_BET = h.ILLEGAL_BET

# `make_runner` reports turn index 10, so the move being played is turn 11 for hand 7 seat 3.
TURN_KEY = (7, 11, 3)


class ClockTable(h.FakeTable):
    """The views `play_turn` touches plus the contract's live turn deadline."""

    def __init__(self, deadline: int):
        super().__init__()
        self.deadline = deadline

    def liveDeadline(self):
        return h._Fn(self.deadline)


class ClockChain(h.FakeChain):
    """`step` reads the clock as `get_block("latest")["timestamp"]`; so does the re-ask gate."""

    def __init__(self, now: int):
        super().__init__()
        self.now = now
        self.w3 = types.SimpleNamespace(
            eth=types.SimpleNamespace(get_block=lambda tag: {"timestamp": self.now}))


def clock_runner(responses, *, remaining: int, now: int = 1_000_000):
    """A runner whose contract clock has `remaining` seconds left on the live turn."""
    rr = h.make_runner(responses)
    rr.table = ClockTable(now + remaining)
    rr.chain = ClockChain(now)
    return rr


# ---------------------------------------------------------------- the minimum itself


def test_reask_minimum_is_a_named_constant_with_a_justified_value():
    """30 s = median re-ask 17.2 s + 10 s act() margin, rounded up (arith. in runner.py)."""
    assert hasattr(r.Runner, "REASK_MIN_SECONDS"), (
        "Runner has no REASK_MIN_SECONDS: the re-ask gate has nothing to compare against")
    assert r.Runner.REASK_MIN_SECONDS == 30


# ---------------------------------------------------------------- unparseable path


def test_unparseable_skips_the_reask_when_the_clock_is_short(capsys):
    """5 s left, minimum 30 s: one call, turn abandoned, nothing sent or recorded."""
    rr = clock_runner([b"thinking...", b"should never be asked"],
                      remaining=5)

    assert rr.play_turn() is False
    assert rr.model.calls == 1, (
        f"model called {rr.model.calls} time(s) with 5 s left: the re-ask cannot land before "
        "the clock and must be skipped")
    assert rr.chain.sent == [], "nothing may be submitted for a turn the runner gave up on"
    assert rr.bundles.get(7, []) == [], "no move may be recorded for an abandoned turn"
    assert rr._abandoned_turn == TURN_KEY, "the turn must be remembered as abandoned"
    out = capsys.readouterr().out
    assert "left on the turn clock" in out and str(r.Runner.REASK_MIN_SECONDS) in out, (
        f"the skip must log remaining vs the minimum in one line; stdout was:\n{out}")


def test_unparseable_below_the_boundary_skips():
    """One second under the minimum is still a lost call: the comparison is >=, not >."""
    rr = clock_runner([b"thinking...", b"unreachable"],
                      remaining=29)
    assert rr.play_turn() is False
    assert rr.model.calls == 1


def test_unparseable_reasks_when_the_clock_is_ample():
    rr = clock_runner([b"thinking...", b"still thinking..."],
                      remaining=300)

    assert rr.play_turn() is False
    assert rr.model.calls == 2, "with ample clock the unparseable path must still re-ask once"
    assert rr.chain.sent == []


def test_unparseable_reasks_at_exactly_the_minimum():
    rr = clock_runner([b"thinking...", b"still thinking..."],
                      remaining=30)

    assert rr.play_turn() is False
    assert rr.model.calls == 2, "remaining == minimum is enough: the gate is remaining >= min"


# ---------------------------------------------------------------- illegal-move path


def test_illegal_move_skips_the_reask_when_the_clock_is_short(capsys):
    rr = clock_runner([ILLEGAL_BET, h.r.MockModel._fmt(CALL, NONE, "call")],
                      remaining=5)

    assert rr.play_turn() is False
    assert rr.model.calls == 1, (
        f"model called {rr.model.calls} time(s) with 5 s left on an illegal move: the re-ask "
        "cannot land and must be skipped")
    assert rr.chain.sent == [], "an illegal move must never be submitted"
    assert rr.bundles.get(7, []) == []
    assert rr._abandoned_turn == TURN_KEY
    assert "left on the turn clock" in capsys.readouterr().out


def test_illegal_move_reasks_when_the_clock_is_ample():
    rr = clock_runner([ILLEGAL_BET, h.r.MockModel._fmt(CALL, NONE, "call")],
                      remaining=300)

    assert rr.play_turn() is True
    assert rr.model.calls == 2, "with ample clock the illegal path must still re-ask once"
    assert [e["kind"] for e in rr.bundles[7]] == [CALL]
    assert len(rr.chain.sent) == 1, "the model's own legal second answer must be submitted"


# ---------------------------------------------------------------- unreadable clock


def test_unreadable_deadline_keeps_todays_reasking():
    """A fake/mock table with no liveDeadline: no evidence the clock is short, so re-ask."""
    rr = h.make_runner([b"thinking...", b"still thinking..."])
    assert not hasattr(rr.table, "liveDeadline")

    assert rr.play_turn() is False
    assert rr.model.calls == 2, "an unreadable clock must not change today's behaviour"


def test_unreadable_block_timestamp_keeps_todays_reasking():
    """The table has a deadline but the chain cannot give a block time: still re-ask."""
    rr = h.make_runner([b"thinking...", b"still thinking..."])
    rr.table = ClockTable(2 ** 40)
    rr.chain = h.FakeChain()  # no .w3: the timestamp read raises

    assert rr.play_turn() is False
    assert rr.model.calls == 2
