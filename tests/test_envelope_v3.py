"""envelope/3 — the facilitator prompt: size codes, derived numbers, legal-move menu.

Three things are pinned here and nothing else is:
  1. envelope/2 still renders the bytes it shipped (frozen golden, created before the change).
  2. the size codes equal the CONTRACT's constants, read out of PromptTable.sol by parsing the
     source — never a re-typed copy (A1).
  3. the legal-move menu's chip amounts equal PromptTable._apply's arithmetic, on hand-computed
     states covering the clamps: bb floor, stack ceiling, minimum-raise floor, all-in, and the
     two spots where the runner and the contract disagree about legality.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import sys

import pytest

import prompt_template as pt

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contracts" / "PromptTable.sol"
GOLDEN = ROOT / "tests" / "fixtures" / "envelope2_golden.json"


# --------------------------------------------------------------------------------------------
# 1. envelope/2 is still byte-identical
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", sorted(json.loads(GOLDEN.read_text())))
def test_v2_reproduces_the_frozen_golden(case):
    """build(..., envelope='v2') is the baseline arm of the A/B; it may not drift."""
    gold = json.loads(GOLDEN.read_text())[case]
    out = pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]),
                   envelope="v2")
    assert out["system"] == gold["system"]
    assert out["user"] == gold["user"]
    assert out["messages"] == gold["messages"]
    assert out["stats"]["envelope_version"] == "envelope/2"


def test_default_envelope_is_v3_and_says_so():
    gold = json.loads(GOLDEN.read_text())["flop_facing_bet"]
    out = pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]))
    assert out["stats"]["envelope_version"] == "envelope/3"
    assert pt.ENVELOPE_VERSION == "envelope/3"
    assert out["system"] != gold["system"]


def test_unknown_envelope_is_refused():
    gold = json.loads(GOLDEN.read_text())["flop_facing_bet"]
    with pytest.raises(ValueError):
        pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]),
                 envelope="v4")


# --------------------------------------------------------------------------------------------
# 2. A1 — size codes equal the contract, parsed from the source
# --------------------------------------------------------------------------------------------

def _contract_uint(name: str) -> int:
    text = CONTRACT.read_text()
    found = re.findall(rf"uint8 public constant {name} = (\d+);", text)
    assert len(found) == 1, f"{name} appears {len(found)} times in PromptTable.sol"
    return int(found[0])


def test_size_codes_match_the_contract():
    """The contract is the authority: SIZE_THIRD..SIZE_ALL_IN, read out of the .sol source."""
    codes = {
        "third": _contract_uint("SIZE_THIRD"),
        "two_thirds": _contract_uint("SIZE_TWO_THIRDS"),
        "pot": _contract_uint("SIZE_POT"),
        "all_in": _contract_uint("SIZE_ALL_IN"),
    }
    assert codes == {"third": 0, "two_thirds": 1, "pot": 2, "all_in": 3}
    assert "none" not in codes
    assert pt.SIZE_CHARS[codes["third"]] == "0"
    assert pt.SIZE_CHARS[codes["two_thirds"]] == "1"
    assert pt.SIZE_CHARS[codes["pot"]] == "2"
    assert pt.SIZE_CHARS[codes["all_in"]] == "3"
    assert pt.SIZE_NAMES[codes["third"]] == "one third of the pot"
    assert pt.SIZE_NAMES[codes["two_thirds"]] == "two thirds of the pot"
    assert pt.SIZE_NAMES[codes["pot"]] == "the full pot"
    assert pt.SIZE_NAMES[codes["all_in"]] == "all in"


def test_the_system_text_states_the_contract_mapping():
    """The text the model reads carries the same mapping as the parsed constants."""
    line = ("0 = one third of the pot, 1 = two thirds of the pot, 2 = the full pot, 3 = all in")
    assert line in pt.SYSTEM
    # D1's exact defect: envelope/2 called 1 "half" and 2 "two thirds".
    assert "one half of the pot" not in pt.SYSTEM
    assert "one half of the pot" in pt.SYSTEM_V2


# --------------------------------------------------------------------------------------------
# 3. The menu's amounts, against hand-computed _apply results
# --------------------------------------------------------------------------------------------

def _seat(seat, chips, street_contrib, folded=False, can_raise=True, state="active"):
    return {"can_raise": can_raise, "chips": chips, "contrib": street_contrib, "folded": folded,
            "seat": seat, "state": state, "street_contrib": street_contrib}


def _state(*, bb=20, pot=100, to_call=0, current_bet=0, last_raise=20, street_contrib=(0, 0, 0, 0, 0, 0),
           chips=(1000, 1000, 1000, 1000, 1000, 1000), can_raise=(True, True, True, True, True, True),
           street="flop", board=("Ah", "7d", "2c"), hand=7):
    seats = [_seat(s, chips[s], street_contrib[s], can_raise=can_raise[s]) for s in range(6)]
    ps = {"ante": 0, "bb": bb, "board": list(board), "button": 0, "hand": hand, "level": 0,
          "pot": pot, "raise_count": 1 if current_bet else 0, "seats": seats, "street": street,
          "to_call": to_call, "street_contrib": list(street_contrib)}
    chain = {"current_bet": current_bet, "last_raise": last_raise, "last_aggressor": 1}
    return ps, chain


def _menu(ps, chain, seat=0):
    return {(m["kind"], m["size"]): m["text"] for m in pt.legal_moves(ps, seat, chain)}


def test_flop_open_one_third_clamps_up_to_the_big_blind():
    """pot 30, bb 20: third = 10, two thirds = 20, pot = 30 (PromptTable._apply bet branch)."""
    ps, ch = _state(pot=30, to_call=0, current_bet=0, last_raise=20,
                    chips=(2500,) * 6, street_contrib=(0, 0, 0, 0, 0, 0))
    m = _menu(ps, ch)
    assert m[(3, 0)] == "bet 20"          # 30//3 = 10, clamped UP to bb
    assert m[(3, 1)] == "bet 20"          # (30*2)//3 = 20
    assert m[(3, 2)] == "bet 30"          # full pot
    assert m[(3, 3)] == "bet all in for 2,500"


def test_facing_a_raise_menu_is_pot_plus_to_call():
    """pot 300, to_call 80, currentBet 80: base 380 -> 126 / 253 / 380, added to currentBet."""
    ps, ch = _state(pot=300, to_call=80, current_bet=80, last_raise=60, chips=(2000,) * 6)
    m = _menu(ps, ch)
    assert m[(2, 15)] == "call 80"
    assert m[(4, 0)] == "raise to 206"    # 80 + 380//3
    assert m[(4, 1)] == "raise to 333"    # 80 + 380*2//3
    assert m[(4, 2)] == "raise to 460"    # 80 + 380
    assert m[(4, 3)] == "raise all in for 2,000"   # to clamped DOWN to streetContrib + chips


def test_short_stack_bet_clamps_down_to_the_stack():
    """A 15-chip stack with a 20 bb blind: every bet size is all in for 15."""
    ps, ch = _state(pot=200, to_call=0, current_bet=0, chips=(15, 1000, 1000, 1000, 1000, 1000),
                    street_contrib=(0,) * 6)
    m = _menu(ps, ch)
    for size in (0, 1, 2, 3):
        assert m[(3, size)] == "bet all in for 15"


def test_raise_clamps_up_to_the_minimum_raise():
    """currentBet 200, lastRaise 200: minTo 400; the third (340) is raised to 400."""
    ps, ch = _state(bb=20, pot=400, to_call=20, current_bet=200, last_raise=200,
                    street_contrib=(180,) * 6, chips=(1000,) * 6)
    m = _menu(ps, ch)
    assert m[(4, 0)] == "raise to 400"    # 200 + 420//3 = 340, clamped UP to 400
    assert m[(4, 1)] == "raise to 480"    # 200 + 280
    assert m[(4, 2)] == "raise to 620"    # 200 + 420
    assert m[(4, 3)] == "raise all in for 1,180"   # streetContrib 180 + chips 1000


def test_no_raise_when_can_raise_is_false():
    """runner._illegal refuses a raise when the last raise closed the action."""
    ps, ch = _state(pot=300, to_call=80, current_bet=80, can_raise=(False,) * 6)
    m = _menu(ps, ch)
    assert not [k for k in m if k[0] == 4]
    assert m[(2, 15)] == "call 80"
    assert m[(0, 15)] == "fold"


def test_check_listed_only_when_nothing_to_call():
    ps, ch = _state(pot=60, to_call=0, current_bet=0, chips=(500,) * 6, street_contrib=(0,) * 6)
    m = _menu(ps, ch)
    assert m[(1, 15)] == "check"
    assert (2, 15) not in m, "a call with nothing to call is a no-op, not a menu item"
    ps2, ch2 = _state(pot=300, to_call=80, current_bet=80)
    assert (1, 15) not in _menu(ps2, ch2)


def test_river_sizes_use_the_same_rule():
    """No street-specific pricing: pot 1000 at bb 50 -> 333 / 666 / 1000."""
    ps, ch = _state(bb=50, pot=1000, to_call=0, current_bet=0, chips=(3000,) * 6,
                    street="river", board=("Ah", "7d", "2c", "9s", "3h"), street_contrib=(0,) * 6)
    m = _menu(ps, ch)
    assert m[(3, 0)] == "bet 333"
    assert m[(3, 1)] == "bet 666"
    assert m[(3, 2)] == "bet 1,000"
    assert m[(3, 3)] == "bet all in for 3,000"


def test_bb_option_offers_check_and_raise_but_no_bet():
    """The big blind's option: to_call 0 but currentBet 50 (PromptTable._apply).

    BET reverts because `currentBet != 0`; RAISE is legal because a bet is live and the seat can
    raise. The runner judges both on currentBet too (64486ec), so the menu lists check and the
    four raises and never a bet. Raise amounts: base = pot 300 + to_call 0; to = 50 + base/3 = 150,
    50 + 200 = 250, 50 + 300 = 350, then minTo = currentBet + lastRaise = 100 does not bind.
    """
    ps, ch = _state(bb=50, pot=300, to_call=0, current_bet=50, last_raise=50,
                    street_contrib=(50,) * 6, street="preflop", board=())
    m = _menu(ps, ch)
    assert not [k for k in m if k[0] == 3], "a bet over the live big blind reverts"
    assert m[(1, 15)] == "check"
    assert m[(4, 0)] == "raise to 150"
    assert m[(4, 1)] == "raise to 250"
    assert m[(4, 2)] == "raise to 350"
    assert m[(4, 3)] == "raise all in for 1,050"


_LOCKSTEP_CASES = [
    # (label, state kwargs). Every street-contribution/currentBet pair is consistent:
    # currentBet = to_call + the acting seat's street contribution, as on chain.
    ("open flop", dict(pot=30, current_bet=0, to_call=0, chips=(2500,) * 6)),
    ("facing a bet", dict(pot=300, to_call=80, current_bet=80, last_raise=60)),
    ("raise closed", dict(pot=300, to_call=80, current_bet=80, can_raise=(False,) * 6)),
    ("short open", dict(pot=200, to_call=0, current_bet=0, chips=(15,) * 6)),
    ("bb option", dict(bb=50, pot=300, to_call=0, current_bet=50, last_raise=50,
                       street_contrib=(50,) * 6, street="preflop", board=())),
]


def _runner_accepts(ps, chain, kind, size):
    """Drive the REAL Runner.play_turn with one model answer; True if it submits that move.

    The menu and the runner must agree move by move. A copy of the runner's rule in this file is
    how they drifted once (the copy judged on to_call while the contract judges on currentBet), so
    the runner itself is the oracle here: fake chain, fake model, no RPC.
    """
    # The fake table in that harness reports seat 3 as the live actor (liveActor), so the
    # lockstep runs as seat 3 on both sides: the menu is built for seat 3 below as well.
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import test_runner_never_rewrites_a_move as trt
    import runner as r
    rr = trt.make_runner([r.MockModel._fmt(kind, size, "menu lockstep")])
    rr._turn_context = lambda hand, seat: (10, (0, 1), ps, chain)
    return rr.play_turn() is True and rr.model.calls == 1


@pytest.mark.parametrize("label,kw", _LOCKSTEP_CASES, ids=[c[0] for c in _LOCKSTEP_CASES])
def test_the_menu_and_the_runner_agree_move_by_move(label, kw):
    """Every listed move is submitted on the first ask, and every unlisted kind is refused."""
    ps, ch = _state(**kw)
    listed = {(m["kind"], m["size"]) for m in pt.legal_moves(ps, 3, ch)}
    assert listed, "a menu with no moves examined nothing"
    for kind, size in sorted(listed):
        assert _runner_accepts(ps, ch, kind, size), (label, kind, size, "listed but refused")
    # The reverse direction matters for BET and RAISE: an omitted kind there hides a real option
    # (the BB-option raise was hidden exactly this way). CALL with nothing to call is legal on
    # chain and identical to a check, so the menu shows "check" for it; that omission is by design.
    listed_kinds = {k for k, _ in listed}
    for kind, size in ((3, 0), (4, 0)):
        if kind not in listed_kinds:
            assert not _runner_accepts(ps, ch, kind, size), (label, kind, "omitted by menu, accepted by runner")


def test_amount_is_omitted_rather_than_guessed_without_last_raise():
    """If lastRaise is unknown and a clamp could bind, the number is not invented."""
    ps, ch = _state(pot=400, to_call=20, current_bet=200, last_raise=None,
                    street_contrib=(180,) * 6, chips=(1000,) * 6)
    m = {(x["kind"], x["size"]): x["text"] for x in pt.legal_moves(ps, 0, ch)}
    # lastRaise can be as large as currentBet, so every menu size may be clamped up to the
    # minimum: the amount is omitted rather than guessed. All-in needs no minimum.
    assert m[(4, 0)] == "raise, amount not shown"
    assert m[(4, 1)] == "raise, amount not shown"
    assert m[(4, 2)] == "raise, amount not shown"
    assert m[(4, 3)] == "raise all in for 1,180"


# --------------------------------------------------------------------------------------------
# 4. The rendered v3 turn: pp-verify still parses it; the cards line stays last
# --------------------------------------------------------------------------------------------

def _load_pp_verify():
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("pp_verify_mod", str(ROOT / "pp-verify"))
    spec = importlib.util.spec_from_loader("pp_verify_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pp_verify_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_pp_verify_state_parser_still_reads_the_v3_block():
    """The additions are ignored by its anchored regexes; every v2 line still matches."""
    gold = json.loads(GOLDEN.read_text())["flop_facing_bet"]
    out = pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]),
                   envelope="v3", chain={"current_bet": 60, "last_raise": 40, "last_aggressor": 1})
    mod = _load_pp_verify()
    parsed = mod.parse_state_block(out["user"], "test")
    assert parsed["seat"] == 3
    assert parsed["pot"] == 240
    assert parsed["to_call"] == 60
    assert parsed["street"] == "flop"
    assert parsed["seats"][3]["can_raise"] is True
    # The legal menu is in the block but must not be mistaken for a seat row or a state line.
    assert "YOUR LEGAL MOVES (copy one exactly):" in out["user"]


def test_cards_line_is_still_the_last_line_of_the_system_message():
    gold = json.loads(GOLDEN.read_text())["flop_facing_bet"]
    out = pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]))
    last = out["system"].split("\n")[-1]
    assert last.startswith("CARDS ")
    assert out["system"].count("CARDS ") == 1
    assert out["user"].count("CARDS ") == 0


def test_no_wire_unsafe_characters_in_the_v3_render():
    gold = json.loads(GOLDEN.read_text())["flop_facing_bet"]
    out = pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]))
    for ch in "&<>":
        assert ch not in out["system"] and ch not in out["user"]
    assert pt.check(out) == []


def test_the_move_section_no_longer_advertises_a_clock():
    gold = json.loads(GOLDEN.read_text())["flop_facing_bet"]
    out = pt.build(gold["strategy"], gold["public_state"], gold["seat"], tuple(gold["hole"]))
    assert out["user"].endswith("YOUR MOVE\nReply now with the two lines.")
    assert "seconds" not in out["user"].lower()
