"""The card spelling pin (canon-v6, envelope/2).

Four writers spell a card, and they cannot share code: `cards.py` (the renderer), `restrict.py`
(no longer involved — see cards.py for why the filter was withdrawn), `pp-verify` (ADR-0002
forbids importing the runner) and the Solidity court (cannot share Python at all). A renderer
writing "Ace of hearts" while the verifier expects "ace of hearts" makes every honest turn a
finding, and a tag written "AH" while the court expects "Ah" makes every F2 check refuse.

This file is the pin. It asserts every implementation against ONE table, so a drift in any of
them fails a test rather than producing a false fraud at runtime.

It is also the reason the courts and the verifier are allowed to carry copies at all: a copy
under a pin is a reviewed duplicate, not an unknown.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import cards  # noqa: E402

# ---------------------------------------------------------------------------------------------
# The table. One row per card would be 52 lines of noise; the three boundaries that can drift are
# the ends of the rank run and the ends of the suit run, plus one mid-rank and one mid-suit.
# ---------------------------------------------------------------------------------------------

SPELLED = {
    0: ("2c", "Two of clubs"),
    8: ("4c", "Four of clubs"),         # last suit of the first rank
    9: ("4d", "Four of diamonds"),      # first card of the second rank
    25: ("8d", "Eight of diamonds"),    # mid rank, mid suit
    44: ("Kc", "King of clubs"),
    48: ("Ac", "Ace of clubs"),
    51: ("As", "Ace of spades"),        # the last card
}


def test_cards_module_matches_the_table():
    for card, (tag, spoken) in SPELLED.items():
        assert cards.text(card) == tag
        assert cards.spoken(card) == spoken
        assert cards.from_text(tag) == card


def test_the_renderer_spells_cards_the_same_way():
    """AUD-5 F10: `prompt_template._card` is the fifth spelling and was pinned by nothing.

    The verifier compares the attested prose to `cards.spoken(card)`. A drift here makes every
    honest turn a finding against the operator, which is the failure mode this file exists to
    prevent — so the renderer is held to the same table.
    """
    import prompt_template

    for card, (tag, spoken) in SPELLED.items():
        assert prompt_template._card(tag) == spoken, f"renderer prose for {card} ({tag})"
        assert prompt_template._card(card) == spoken, f"renderer prose for card id {card}"


def test_every_card_round_trips():
    """All 52, both ways. The boundary cases above show the spelling; this shows the arithmetic."""
    for card in range(52):
        assert cards.from_text(cards.text(card)) == card
        assert isinstance(cards.spoken(card), str)


def test_the_deck_arithmetic_is_the_contract_arithmetic():
    """rank = id >> 2, suit = id & 3 with suit order c,d,h,s — BUILD-SPEC 3.1 and `Cards.sol`."""
    for card in range(52):
        assert cards.text(card)[0] == "23456789TJQKA"[card >> 2]
        assert cards.text(card)[1] == "cdhs"[card & 3]


# ---------------------------------------------------------------------------------------------
# pp-verify's own copy
# ---------------------------------------------------------------------------------------------
#
# pp-verify is a script, not a module, so it is loaded by path. That is deliberate: the point is
# to exercise the FILE that ships, not an importable subset of it.

def _load_pp_verify():
    import importlib.machinery
    import importlib.util

    path = os.path.join(ROOT, "pp-verify")
    loader = importlib.machinery.SourceFileLoader("ppverify_under_test", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_pp_verify_spells_cards_the_same_way():
    pp = _load_pp_verify()
    for card, (tag, spoken) in SPELLED.items():
        assert pp.card_tag(card) == tag, f"pp-verify tag for {card}"
        assert pp.spoken_card(card) == spoken, f"pp-verify prose for {card}"


def test_pp_verify_parses_the_line_the_renderer_writes():
    pp = _load_pp_verify()
    for c0, c1 in ((0, 51), (8, 9), (25, 44)):
        line = cards.cards_line(c0, c1)
        assert pp.parse_cards_line(line, "test") == (c0, c1)


def test_pp_verify_refuses_a_line_it_cannot_read():
    """A permissive parser turns a malformed line into a confident wrong answer."""
    pp = _load_pp_verify()
    for bad in ("CARDS Ah", "CARDS Ah 5c 7d", "CARDS Ah 5x", "CARDS Ah ah", "no line here"):
        with pytest.raises(ValueError):
            pp.parse_cards_line(bad, "test")


def test_pp_verify_refuses_a_second_contradicting_line():
    """AUD-5 F10: the court accepts exactly one marker; the verifier used to take the LAST one.

    `rfind` made "CARDS 2c 3d\nCARDS Ah 5c" parse as (50, 12) — the honest line silently
    replaced by a later one. A body the court calls unadjudicable must not be reported readable.
    """
    pp = _load_pp_verify()
    with pytest.raises(ValueError):
        pp.parse_cards_line("CARDS 2c 3d\nCARDS Ah 5c", "test")
    with pytest.raises(ValueError):
        pp.parse_cards_line("CARDS Ah 5c\nCARDS Ah 5c", "test")


# ---------------------------------------------------------------------------------------------
# The fixture generator's own copy
# ---------------------------------------------------------------------------------------------

def test_fixture_generator_spells_cards_the_same_way():
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import gen_verify_fixture as gen

    for card, (tag, _spoken) in SPELLED.items():
        assert gen._tag(card) == tag
    assert gen._cards_line(0, 51) == "CARDS 2c As"


# ---------------------------------------------------------------------------------------------
# The Solidity court, read from source
# ---------------------------------------------------------------------------------------------
#
# The contract cannot be imported, so its table is read out of the source and asserted against
# the same rows. A refactor that reorders RANK order or drops a suit fails here rather than
# making every F2 check refuse on chain.

def test_the_court_reads_the_same_ranks_and_suits():
    with open(os.path.join(ROOT, "contracts", "ReceiptVerifier.sol"), encoding="utf-8") as handle:
        source = handle.read()
    # _rankIndex maps '2'..'9' to 0..7 by subtraction, then T,J,Q,K,A to 8..12.
    # The parser now returns a success flag instead of reverting (AUD3-F1: the CALLER decides
    # whether an unreadable body is a refusal or a violation), so the subtraction is wrapped
    # in a tuple. The arithmetic is unchanged, which is what this pin is about.
    assert "if (c >= 0x32 && c <= 0x39) return (true, c - 0x32);" in source
    for char, index in (("T", 8), ("J", 9), ("Q", 10), ("K", 11), ("A", 12)):
        assert f'if (ch == "{char}") return (true, {index});' in source
    # _suitIndex maps c,d,h,s to 0..3 — the deck's order, not alphabetical.
    for char, index in (("c", 0), ("d", 1), ("h", 2), ("s", 3)):
        assert f'if (ch == "{char}") return (true, {index});' in source
    # The deck arithmetic the tag is composed with.
    assert "return (true, rank * 4 + suit);" in source


def test_the_court_and_the_verifier_agree_on_a_worked_example():
    """'As' is card 51: rank 12 * 4 + suit 3. Both implementations must land there."""
    assert cards.from_text("As") == 12 * 4 + 3 == 51
    pp = _load_pp_verify()
    assert pp.parse_cards_line(cards.cards_line(51, 0), "test") == (51, 0)


# ---------------------------------------------------------------------------------------------
# The manifest pin
# ---------------------------------------------------------------------------------------------

def test_the_manifest_exists_and_is_named_v6():
    import canon

    assert canon.CANON_ID == "mad-holdem/canon/v6"
    assert canon.MANIFEST_RELPATH == ("docs", "canon-v6.txt")
    path = os.path.join(ROOT, *canon.MANIFEST_RELPATH)
    assert os.path.exists(path)
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    assert "CARDS Ah 5c" in text, "the manifest must state the line's form"
    assert "ELEVEN characters" in text, "AUD-5 F9: v6 must state the line's real width"
    assert "canonicalizer_version = keccak256" in text
    # A v5 manifest is not the identity any more; the file is the identity, not a number.
    assert canon.canon_manifest_version(ROOT) == "0x" + canon.keccak256(
        open(path, "rb").read()
    ).hex()
