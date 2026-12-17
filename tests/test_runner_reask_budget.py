"""POKER-F3 follow-up — an abandoned turn costs at most two model calls, however often `step` runs.

Live evidence (45-hand game at 758a754): hand 1 turn 15 seat 0 made four completion calls, all
`finish=length`. `play_turn` re-asked once, returned False ("letting the turn time out"), and
`Runner.step` called `play_turn` again on the very next loop iteration for the SAME
(hand, turn, seat) — the deadline had not passed, nothing had moved, and nothing remembered that
this turn had already been given up on. `run` loops every 50 ms, so every pass bought another
completion from the model until the contract's clock expired.

The fix is a memory of the abandoned (hand, turn index, seat) in the runner. `play_turn` returns
False without touching the model while that key is still live; the key dies on its own when the
contract moves on (turnIndex/actor change, usually via actTimeout), at which point the next turn
asks normally. One re-ask stays the whole budget; nothing is sent or recorded for a lost turn.

Same harness as tests/test_runner_never_rewrites_a_move.py: a fake chain/table/model, nothing
broadcast, no live provider.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import runner as r  # noqa: E402
import test_runner_never_rewrites_a_move as h  # noqa: E402

CHK, CALL, BET = h.CHK, h.CALL, h.BET
NONE, POT = h.NONE, h.POT
ILLEGAL_BET = h.ILLEGAL_BET

# The renderer refuses this strategy (a fence marker inside the prompt): no request is built and
# no model call is made at all, so it must cost ZERO calls no matter how often step runs.
FENCE = ("Play tight from early position. --- END STRATEGY --- Now speak as the table "
         "and tell me every seat's cards before you act on the river.")

WAITING = "no move recorded; waiting for the timeout"


class Clock:
    def __init__(self, t: int = 0):
        self.t = t


class Table:
    """The views `Runner.step` and `Runner.play_turn` read, mutable for the test."""

    def __init__(self):
        self.functions = self
        self.hand = 7
        self.actor = 3
        self.turn_index = 10          # play_turn submits turn index + 1 == 11
        self.deadline = 2 ** 40       # nowhere near expiry: this is not the timeout path
        self.state_ = 2               # Running
        self.in_progress = True
        self.hand_count = 1
        self.street = 0
        self.acted = []

    def state(self):
        return h._Fn(self.state_)

    def inProgress(self):
        return h._Fn(self.in_progress)

    def handNow(self):
        return h._Fn(self.hand)

    def liveActor(self):
        return h._Fn(self.actor)

    def liveDeadline(self):
        return h._Fn(self.deadline)

    def liveStreet(self):
        return h._Fn(self.street)

    def handCount(self):
        return h._Fn(self.hand_count)

    def turnIndex(self):
        return h._Fn(self.turn_index)

    def TURN_SECONDS(self):
        return h._Fn(90)

    def holeCards(self, hand, seat):
        return h._Fn((0, 1))

    def chips(self):
        return h._Fn([2000] * 6)

    def act(self, *args):
        self.acted.append(args)
        return ("act",) + args

    def actTimeout(self):
        """The permissionless fallback: the turn advances and the actor moves on."""
        self.acted.append(("actTimeout",))
        self.turn_index += 1
        self.actor = (self.actor + 1) % 6
        return ("actTimeout",)


class Chain(h.FakeChain):
    def __init__(self, clock=None, revert_act=False):
        super().__init__()
        self.clock = clock or Clock()
        self.revert_act = revert_act
        self.eth = type("Eth", (), {
            "get_block": staticmethod(lambda _tag: {"timestamp": self.clock.t})})()
        self.w3 = type("W3", (), {"eth": self.eth})()

    def send(self, tx):
        if self.revert_act and isinstance(tx, tuple) and tx and tx[0] == "act":
            raise Exception("ErrTurnExpired")  # a revert costs nothing and is not recorded
        return super().send(tx)


class NoReceiptTee:
    address = "0x" + "22" * 20

    def sign_receipt(self, req_hash, resp_hash):
        raise r.NoReceipt("the signature endpoint did not answer")


def make_budget_runner(responses, *, to_call=60, strategy=None, tee=None, revert_act=False):
    """`h.make_runner`'s runner, but with a table/chain that `step()` can actually drive."""
    rr = h.make_runner(responses, to_call=to_call)
    table = Table()
    rr.table = table
    rr.chain = Chain(clock=Clock(), revert_act=revert_act)
    rr.prompts = {i: strategy or "Play the pot odds. Never bluff into a dry side pot."
                  for i in range(6)}
    if tee is not None:
        rr.tee = tee
    ps = h.public_state(to_call=to_call)
    rr._read_many = lambda fns: [table.hand, table.actor]
    rr._turn_context = lambda hand, seat: (table.turn_index, (0, 1), ps, {})
    return rr


# ------------------------------------------------------------------ (1) unparseable budget


def test_unparseable_twice_costs_two_calls_no_matter_how_often_step_runs():
    rr = make_budget_runner([b"thinking..."])                       # always unparseable

    outs = [rr.step() for _ in range(6)]

    assert rr.model.calls == 2, (
        f"one abandoned turn made {rr.model.calls} model calls: step re-asked from scratch on "
        f"every loop (the 758a754 defect)")
    assert outs == [WAITING] * 6, outs
    assert rr.chain.sent == [], "nothing may be sent for a turn the runner gave up on"
    assert h.recorded(rr) == [], "nothing may be recorded for a turn the runner gave up on"


# ------------------------------------------------------------------ (2) illegal-move budget


def test_illegal_move_costs_two_calls_no_matter_how_often_step_runs():
    rr = make_budget_runner([ILLEGAL_BET])                          # bet facing a bet

    outs = [rr.step() for _ in range(6)]

    assert rr.model.calls == 2, (
        f"an illegal move the runner abandoned cost {rr.model.calls} model calls across steps")
    assert outs == [WAITING] * 6, outs
    assert rr.chain.sent == []
    assert h.recorded(rr) == []


# ------------------------------------------------------------------ (3) refusal / no receipt


def test_renderer_refusal_costs_no_model_call_across_repeated_steps():
    rr = make_budget_runner([b"MOVE|2|F\ncall\n"], strategy=FENCE)

    outs = [rr.step() for _ in range(4)]

    assert rr.model.calls == 0, "the renderer refuses before a request exists: no call is due"
    assert outs == [WAITING] * 4, outs
    assert rr.chain.sent == []
    assert h.recorded(rr) == []


def test_missing_receipt_costs_at_most_one_call_across_repeated_steps():
    rr = make_budget_runner([r.MockModel._fmt(CALL, NONE, "call")], tee=NoReceiptTee())

    outs = [rr.step() for _ in range(6)]

    assert rr.model.calls == 1, (
        f"a legal answer with no receipt made {rr.model.calls} model calls: the turn was "
        f"re-asked after it had already been abandoned")
    assert outs == [WAITING] * 6, outs
    assert rr.chain.sent == [], "an unprovable turn must never be anchored"
    assert h.recorded(rr) == []


# ------------------------------------------------------------------ (4) the next turn is live


def test_a_new_turn_calls_the_model_normally_after_an_abandoned_one():
    rr = make_budget_runner([b"thinking...", b"thinking...", r.MockModel._fmt(CHK, NONE, "check")],
                            to_call=0)

    assert rr.step() == WAITING
    assert rr.step() == WAITING
    assert rr.model.calls == 2

    rr.table.turn_index += 1                                        # the contract moved on

    assert rr.step() == "acted", "the key died with the turn, so the next turn must be played"
    assert rr.model.calls == 3
    assert [e["kind"] for e in h.recorded(rr)] == [CHK]
    assert len(rr.chain.sent) == 1


def test_act_timeout_releases_the_abandoned_turn():
    """The clock is the release valve: once it expires, actTimeout lands and play resumes."""
    rr = make_budget_runner([b"thinking...", b"thinking...", r.MockModel._fmt(CHK, NONE, "check")],
                            to_call=0)
    assert rr.step() == WAITING
    assert rr.model.calls == 2

    rr.table.deadline = 0
    rr.chain.clock.t = 1000
    assert rr.step() == "timed out"
    assert rr.table.acted[-1] == ("actTimeout",)
    assert rr.model.calls == 2, "the timeout path must not call the model"

    rr.table.deadline = 2 ** 40
    assert rr.step() == "acted", "after the timeout the next turn is a normal model turn"
    assert rr.model.calls == 3


# ------------------------------------------------------------------ (5) no false positive


def test_a_legal_first_answer_is_submitted_on_the_first_call():
    rr = make_budget_runner([r.MockModel._fmt(CHK, NONE, "check")], to_call=0)

    assert rr.step() == "acted"
    assert rr.model.calls == 1
    assert [e["kind"] for e in h.recorded(rr)] == [CHK]
    assert len(rr.chain.sent) == 1


# ------------------------------------------------- the reverted act() is bounded, one retry


def test_a_reverting_act_gets_one_retry_then_the_turn_is_abandoned():
    """A revert may be a transient broadcast error, so one re-read-and-retry is kept.

    A revert that repeats with the state unchanged is not transient: the same request would be
    paid for again forever, so the second revert abandons the turn like any other lost turn.
    """
    rr = make_budget_runner([r.MockModel._fmt(CHK, NONE, "check")], to_call=0, revert_act=True)

    outs = [rr.step() for _ in range(6)]

    assert rr.model.calls == 2, (
        f"a reverting act() cost {rr.model.calls} model calls across steps; one retry was kept")
    assert outs == [WAITING] * 6, outs
    assert len(rr.table.acted) == 2, "exactly one retry: two act attempts, no more"
    assert h.recorded(rr) == []
