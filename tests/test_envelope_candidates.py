"""Tests for the scratch envelope candidates (tools/envelope_candidates.py).

The candidates may only ADD text: every envelope/3 line stays byte-identical, the reply contract
is unchanged, the CARDS line is still last in SYSTEM (the court reads it there), and C's fact
line is a fact — category and ranks, no advice and no draws.
"""

from __future__ import annotations

import random
import re

import pytest

import cards
import prompt_template as pt

from tools import envelope_candidates as ec

STATE = {
    "ante": 0, "bb": 20, "board": ["Ah", "7d", "2c"], "button": 3, "hand": 7, "level": 0,
    "pot": 240, "raise_count": 2, "street": "flop", "to_call": 60,
    "street_contrib": [60, 60, 60, 60, 60, 60],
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
STRATEGY = "Play tight from early position. Value bet top pair. Fold to a big raise."
CHAIN = {"current_bet": 60, "last_raise": 20, "last_aggressor": 1}


# ---- B and C may only add lines -------------------------------------------------------------

@pytest.mark.parametrize("arm", ["B", "C"])
def test_every_envelope3_line_is_byte_identical_and_cards_stays_last(arm):
    base = pt.build(STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    out = ec.build(arm, STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    assert out["system"].startswith(pt.SYSTEM_V3 + "\n\n"), "v3 SYSTEM bytes must be untouched"
    assert out["user"] == base["user"], "the user message must not change"
    assert out["messages"][1] == base["messages"][1]
    last = out["system"].splitlines()[-1]
    assert cards.parse_cards_line(last) == (cards.from_text("As"), cards.from_text("Ks"))
    assert out["system"].splitlines()[:-1] != base["system"].splitlines()[:-1] or arm == "A"


def test_arm_A_is_envelope3_untouched():
    base = pt.build(STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    out = ec.build("A", STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    assert out["system"] == base["system"] and out["user"] == base["user"]


@pytest.mark.parametrize("arm", ["B", "C"])
def test_candidates_pass_the_renderer_filter(arm):
    out = ec.build(arm, STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    assert pt.check(out) == []


def test_budget_number_follows_the_deploy_parameter():
    for cap in (1500, 2500):
        out = ec.build("B", STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN, max_tokens=cap)
        assert f"budget of {cap:,} tokens" in out["system"]
    assert "2,500" in ec.build("B", STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN,
                               max_tokens=2500)["system"]


def test_stopping_rule_never_names_a_move():
    text = ec.STOPPING_RULE.lower()
    for word in ("fold", "check", "call", "raise", "bet ", "all in", "shove"):
        assert word not in text, f"the stopping rule must not mention {word!r}"


def test_b_and_c_are_deterministic():
    a = ec.build("C", STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    b = ec.build("C", STRATEGY, STATE, 3, ("As", "Ks"), chain=CHAIN)
    assert a["system"] == b["system"] and a["user"] == b["user"]


# ---- C's fact line ---------------------------------------------------------------------------

FACTS = [
    # the measured loop: Q-J on T-7-5-Q, where the reasoning went "two pair ... wait, no"
    (("Qc", "Js"), ["Ts", "7c", "5s", "Qh"],
     "one pair, queens; kickers jack, ten, seven."),
    (("8h", "8c"), ["8d", "Kc", "3h"],
     "three of a kind, eights; kickers king, three."),
    (("Qh", "Jd"), ["Qc", "7s", "7d"],
     "two pair, queens and sevens; kicker jack."),
    (("9h", "9c"), ["Td", "Ts", "8c", "8d", "2h"],
     "two pair, tens and nines; kicker eight."),
    (("9h", "9c"), ["Kd", "Ks", "Qc", "Qd", "2h"],
     "two pair, kings and queens; kicker nine."),
    (("2c", "2d"), ["Ah", "Ks", "Qd", "Jc", "Th"],
     "a straight, ace high."),
    (("Ad", "2c"), ["3h", "4s", "5d", "Kc"],
     "a straight, five high."),
    (("As", "Ks"), ["9s", "8s", "2s", "3d"],
     "a flush, ace high."),
    (("5s", "Kd"), ["9s", "8s", "7s", "6s", "2h"],
     "a straight flush, nine high."),
    (("Ah", "Ad"), ["Ac", "As", "Kh"],
     "four of a kind, aces; kicker king."),
    (("Qh", "Qd"), ["Qc", "7s", "7d"],
     "a full house, queens full of sevens."),
    (("3c", "4d"), ["Ah", "Ad", "Kc", "Qs", "Js"],
     "one pair, aces; kickers king, queen, jack."),
    (("Kc", "Qd"), ["Kh", "Qh", "Jh", "9h", "7h"],
     "a flush, king high."),
    (("6c", "7d"), ["8h", "9s", "Td", "Jc", "2h"],
     "a straight, jack high."),
]


@pytest.mark.parametrize("hole,board,expected", FACTS)
def test_fact_line_category_and_ranks(hole, board, expected):
    assert ec.made_hand_fact(hole, board) == ec.MADE_HAND_PREFIX + expected


def test_fact_line_is_omitted_before_the_flop_and_c_equals_b():
    preflop = dict(STATE, board=[], street="preflop")
    b = ec.build("B", STRATEGY, preflop, 3, ("As", "Ks"), chain=None)
    c = ec.build("C", STRATEGY, preflop, 3, ("As", "Ks"), chain=None)
    assert c["system"] == b["system"], "no five cards, no fact line"
    assert ec.made_hand_fact(("As", "Ks"), []) is None


ADVICE = re.compile(r"\b(should|must|raise|fold|call|bet|check|shove|draw|draws|equity|odds|"
                    r"strong|weak|good|bad|recommend|instead|better|worse|win|fold)\b",
                    re.IGNORECASE)


@pytest.mark.parametrize("hole,board,expected", FACTS)
def test_fact_line_is_a_fact_not_advice(hole, board, expected):
    line = ec.made_hand_fact(hole, board)
    assert not ADVICE.search(line), f"advice word in {line!r}"
    assert "draw" not in line.lower()


def test_fact_agrees_with_treys_on_random_seven_card_hands():
    """The category comes from this file's own 21-combination evaluator; treys is independent."""
    sys_path = __import__("pathlib").Path(__file__).resolve().parent.parent / "tools"
    import sys
    sys.path.insert(0, str(sys_path))
    from gen_eval_vectors import treys_category

    rng = random.Random(20261214)
    deck = [cards.text(i) for i in range(52)]
    for _ in range(40):
        seven = rng.sample(deck, 7)
        five, score = ec.best_five(seven)
        assert score >> 20 == treys_category(seven), seven
        assert len(five) == 5
