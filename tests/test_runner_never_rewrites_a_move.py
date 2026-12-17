"""POKER-F3 — a parseable but illegal move gets ONE re-ask, never a rewrite.

The audit finding: `Runner._legalise` mapped the model's move onto a "nearest legal" one and the
runner submitted that instead. For an honest operator that is a fabrication — the bundle records a
kind the model never chose, and the model's signed `MOVE` line says otherwise. The contract already
has a permissionless check/fold for a model that will not act (`actTimeout`), so the runner's only
correct moves are: re-ask once with the SAME request bytes (BUILD-SPEC G-9, identical to the
unparseable case), then walk away and return False.

These tests drive `Runner.play_turn` against a fake chain/table/model. Nothing is broadcast, no
contract is touched, and the request bytes are the real ones `canon.build_request` produces.
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402
import runner as r  # noqa: E402

# Named aliases: KIND_FOLD is 0, and a test that folds while claiming to check would pass for the
# wrong reason.
FOLD, CHK, CALL, BET, RAISE = (canon.KIND_FOLD, canon.KIND_CHECK, canon.KIND_CALL,
                               canon.KIND_BET, canon.KIND_RAISE)
NONE, POT = canon.SIZE_NONE, canon.SIZE_POT

# The exact live failure: bet (3) at pot size (2) while facing a bet.
ILLEGAL_BET = r.MockModel._fmt(BET, POT, "bet two thirds")


def public_state(to_call=60, can_raise=True, seat=3):
    seats = [{"can_raise": can_raise if i == seat else False, "chips": 2000,
              "contrib": 60, "folded": False, "seat": i, "state": "active",
              "street_contrib": 60} for i in range(6)]
    return {"to_call": to_call, "seats": seats, "pot": 240, "bb": 20, "ante": 0,
            "board": [], "button": 1, "hand": 7, "level": 0, "raise_count": 1,
            "street": "flop", "street_contrib": [60] * 6}


class _Fn:
    def __init__(self, value):
        self._value = value

    def call(self):
        return self._value


class FakeTable:
    """Every view `play_turn` touches, and nothing else."""

    def __init__(self):
        self.functions = self

    def handNow(self):
        return _Fn(7)

    def liveActor(self):
        return _Fn(3)

    def TURN_SECONDS(self):
        return _Fn(90)

    def holeCards(self, hand, seat):
        return _Fn((0, 1))

    def act(self, *args):
        return ("act",) + args


class FakeChain:
    def __init__(self):
        self.sent = []

    def send(self, tx):
        self.sent.append(tx)
        return tx


class FakeModel:
    name = "mock/illegal"
    reasoning_effort = ""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.seen = []

    def respond(self, request: dict) -> bytes:
        self.calls += 1
        self.seen.append(dict(request))  # shallow copy: request bytes are immutable
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


class FakeTee:
    address = "0x" + "11" * 20

    def sign_receipt(self, req_hash: bytes, resp_hash: bytes) -> bytes:
        return b"\x01" * 65


def make_runner(responses, *, to_call=60, can_raise=True):
    rr = object.__new__(r.Runner)  # no constructor: no web3, no contract, no RPC
    rr.cfg = {"table": "prompttable"}
    rr.chain = FakeChain()
    rr.model = FakeModel(responses)
    rr.tee = FakeTee()
    rr.table = FakeTable()
    rr.prompts = {3: "Play the pot odds. Never bluff into a dry side pot."}
    rr.model_params = r.ModelParams(name="mock/illegal")
    rr.model_id = b"\x00" * 32
    rr.params_hash = b"\x00" * 32
    rr.seed = 1
    rr.fraud_hand = 0
    rr.fraud_class = "move"
    rr.fraud_done = False
    rr.fraud_turn = None
    rr.turns = 0
    rr.max_hands = 45
    rr.artifacts = None
    rr.bundles = {}
    rr._anchored = set()
    ps = public_state(to_call=to_call, can_raise=can_raise)
    rr._read_many = lambda fns: [7, 3]
    rr._turn_context = lambda hand, seat: (10, (0, 1), ps, {})
    return rr


def recorded(rr):
    return rr.bundles.get(7, [])


# ---------------------------------------------------------------- the bug itself


def test_runner_has_no_legalise_helper():
    """The fix is deletion, not a quieter rewrite path elsewhere."""
    assert not hasattr(r.Runner, "_legalise"), (
        "Runner._legalise still exists: an illegal move could still be rewritten into the "
        "recorded kind, which is the POKER-F3 fabrication")


def test_illegal_bet_facing_a_bet_is_reasked_then_times_out():
    """`MOVE|3|2` facing a bet: one re-ask with the same bytes, then False. No rewrite."""
    rr = make_runner([ILLEGAL_BET])

    assert rr.play_turn() is False, "the runner must walk away, not fabricate a legal move"
    assert rr.model.calls == 2, f"expected one re-ask, saw {rr.model.calls} model call(s)"
    assert rr.chain.sent == [], "nothing may be submitted for an illegal move"
    assert recorded(rr) == [], "no move may be recorded, so the bundle cannot disagree with the model"
    # Same request bytes on the re-ask: the enclave hashed them, they must not change.
    assert rr.model.seen[0]["request"] == rr.model.seen[1]["request"]
    assert rr.model.seen[0]["json"] == rr.model.seen[1]["json"]


def test_illegal_check_facing_a_bet_is_reasked_then_times_out():
    rr = make_runner([r.MockModel._fmt(CHK, NONE, "check")])

    assert rr.play_turn() is False
    assert rr.model.calls == 2
    assert rr.chain.sent == []
    assert recorded(rr) == []


def test_illegal_raise_when_raising_is_closed_is_reasked_then_times_out():
    rr = make_runner([r.MockModel._fmt(RAISE, POT, "raise")], can_raise=False)

    assert rr.play_turn() is False
    assert rr.model.calls == 2
    assert rr.chain.sent == []
    assert recorded(rr) == []


def test_bare_move_line_is_also_treated_as_illegal():
    """The provider may hand back the bare line; the rule is the same: re-ask, then timeout."""
    rr = make_runner([b"MOVE|3|2\nbet"])

    assert rr.play_turn() is False
    assert rr.model.calls == 2
    assert rr.chain.sent == []
    assert recorded(rr) == []


# ---------------------------------------------------------------- the re-ask that works


def test_a_legal_second_answer_is_accepted_and_is_the_model_s_own_move():
    """The re-ask is the only way out: if the model fixes itself, its move stands unchanged."""
    rr = make_runner([ILLEGAL_BET, r.MockModel._fmt(CALL, NONE, "call")])

    assert rr.play_turn() is True
    assert rr.model.calls == 2
    assert [e["kind"] for e in recorded(rr)] == [CALL], (
        f"recorded {[e['kind'] for e in recorded(rr)]}: the runner must record the model's own "
        "move (call), never the bet it originally asked for")
    assert recorded(rr)[0]["size"] == NONE
    assert len(rr.chain.sent) == 1
    assert rr.model.seen[0]["request"] == rr.model.seen[1]["request"]


# ---------------------------------------------------------------- one re-ask, total


def test_unparseable_then_illegal_gets_no_third_call():
    """The re-ask budget is shared: garbage first, illegal second is still just two calls."""
    rr = make_runner([b"thinking...", ILLEGAL_BET])

    assert rr.play_turn() is False
    assert rr.model.calls == 2
    assert rr.chain.sent == []
    assert recorded(rr) == []


def test_illegal_then_unparseable_is_a_timeout_not_a_crash():
    rr = make_runner([ILLEGAL_BET, b"still thinking..."])

    assert rr.play_turn() is False
    assert rr.model.calls == 2
    assert rr.chain.sent == []


# ---------------------------------------------------------------- no false positives


def test_a_legal_first_answer_is_submitted_without_a_reask():
    rr = make_runner([r.MockModel._fmt(CHK, NONE, "check")], to_call=0)

    assert rr.play_turn() is True
    assert rr.model.calls == 1
    assert [e["kind"] for e in recorded(rr)] == [CHK]
    assert len(rr.chain.sent) == 1


# ---------------------------------------------------------------- the BB-option seam (12-14)
#
# Preflop, the big blind with nothing to call faces `to_call == 0` while the contract's
# `currentBet` is the big blind itself. `_apply` decides legality on `currentBet`, not `to_call`:
# BET reverts when `currentBet != 0`, RAISE reverts only when `currentBet == 0` or `!canRaise`.
# The runner judged both on `to_call`, so it submitted a BET the chain refused (envelope/2 live
# A/B: 6 of 61 answers) and re-asked, then timed out, a RAISE the chain would have accepted.


def bb_option_state(seat=3):
    """Seat 3 is the big blind with the option: everyone limped, to_call 0, currentBet 20."""
    seats = [{"can_raise": True, "chips": 2480, "contrib": 20, "folded": False, "seat": i,
              "state": "active", "street_contrib": 20} for i in range(6)]
    return {"to_call": 0, "seats": seats, "pot": 120, "bb": 20, "ante": 0, "board": [],
            "button": 0, "hand": 7, "level": 0, "raise_count": 0, "street": "preflop",
            "street_contrib": [20] * 6}


def bb_option_runner(responses):
    rr = make_runner(responses)
    ps = bb_option_state()
    rr._turn_context = lambda hand, seat: (10, (0, 1), ps, {})
    return rr


def test_bet_on_the_bb_option_is_illegal_because_a_bet_is_live():
    """`MOVE|3|0` with to_call 0 but currentBet 20: the contract reverts, so re-ask then time out."""
    rr = bb_option_runner([r.MockModel._fmt(BET, canon.SIZE_THIRD, "bet")])

    assert rr.play_turn() is False, "a bet over the live big blind reverts ErrIllegalAction"
    assert rr.model.calls == 2
    assert rr.chain.sent == [], "the runner must not submit a move the contract will refuse"


def test_raise_on_the_bb_option_is_legal_and_submitted():
    """`MOVE|4|0` with to_call 0 and currentBet 20 is a legal raise: submit it on the first ask."""
    rr = bb_option_runner([r.MockModel._fmt(RAISE, canon.SIZE_THIRD, "raise my option")])

    assert rr.play_turn() is True, "the big blind's raise option is legal on chain"
    assert rr.model.calls == 1, "a legal move must not be re-asked"
    assert [e["kind"] for e in recorded(rr)] == [RAISE]


def test_check_on_the_bb_option_is_legal():
    rr = bb_option_runner([r.MockModel._fmt(CHK, NONE, "check my option")])

    assert rr.play_turn() is True
    assert rr.model.calls == 1
    assert [e["kind"] for e in recorded(rr)] == [CHK]
