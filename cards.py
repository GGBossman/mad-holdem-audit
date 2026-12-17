"""cards.py — the one table every card spelling is derived from.

A card has a canonical id (0..51: rank = c >> 2 with 0 = deuce .. 12 = ace, suit = c & 3 with
0 = club, 1 = diamond, 2 = heart, 3 = spade) and two renderings:

  * `text(card)`   — "Ah", the two-character form the canon already carries in `hole_cards`.
  * `spoken(card)` — "Ace of hearts", what the model is shown in the envelope's prose.

The cards line (envelope-v2) uses `text`, deliberately: one spelling of a card means a reader
never has to decide which form it is looking at, and the contract compares the line's tags to
`holeCards`'s ids with the same arithmetic the deck already uses.

Why this module exists rather than a copy in each writer (ADR-0002). `pp-verify` must not import
the runner, and the contract cannot share Python at all, so the spelling table is duplicated no
matter what. The duplication is the risk: a renderer writing "Ace of hearts" while the verifier
expects "ace of hearts" makes every honest turn a finding. The resolution is that the RENDERER
and the FILTER share this one table — they run in the same process and both act on the bytes
being sent — while `pp-verify` and the contract each carry their own copy pinned by vectors in
`tests/test_cards_spelling.py`. The pin is the guarantee, not the shared import.
"""
from __future__ import annotations

# Rank characters in card-id order: id >> 2 indexes this string.
RANK_CHARS = "23456789TJQKA"
# Suit characters in card-id order: id & 3 indexes this string.
SUIT_CHARS = "cdhs"

RANK_NAMES = ("Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
              "Jack", "Queen", "King", "Ace")
SUIT_NAMES = ("clubs", "diamonds", "hearts", "spades")

DECK_SIZE = 52


def check(card) -> int:
    """Validate a card and return its id.

    Accepts an id (0..51) or the two-character canon form ('Ah'), because the renderer is fed
    both: the runner passes ids from `holeCards`, while callers holding a published view pass the
    `hole_cards` strings. Normalising here keeps every call site from deciding which it has.
    """
    if isinstance(card, str):
        return from_text(card)
    if isinstance(card, bool) or not isinstance(card, int):
        raise ValueError(f"card {card!r} is not an int or a two-character tag")
    if not 0 <= card < DECK_SIZE:
        raise ValueError(f"card {card} outside 0..51")
    return card


def text(card: int) -> str:
    """'Ah' — the two-character canon form, used in `hole_cards` and in the cards line."""
    card = check(card)
    return RANK_CHARS[card >> 2] + SUIT_CHARS[card & 3]


def spoken(card: int) -> str:
    """'Ace of hearts' — the prose form the model reads."""
    card = check(card)
    return f"{RANK_NAMES[card >> 2]} of {SUIT_NAMES[card & 3]}"


def from_text(value: str) -> int:
    """Parse 'Ah' into a card id. Raises ValueError on anything else."""
    if not isinstance(value, str) or len(value) != 2:
        raise ValueError(f"card {value!r} is not two characters")
    rank, suit = value[0], value[1]
    if rank not in RANK_CHARS:
        raise ValueError(f"card {value!r} has an unknown rank {rank!r}")
    if suit not in SUIT_CHARS:
        raise ValueError(f"card {value!r} has an unknown suit {suit!r}")
    return RANK_CHARS.index(rank) * 4 + SUIT_CHARS.index(suit)


# --------------------------------------------------------------------------------------------
# The cards line (envelope-v2)
# --------------------------------------------------------------------------------------------
#
# The model's view says which cards it holds in prose ("Ace of hearts"), which no contract can
# compare to anything. The cards line is the same fact spelled so a contract can:
#
#     CARDS Ah 5c
#
# — the marker, a space, then the seat's two hole cards in DEALT order, space-separated, each
# two characters. Dealt order, not sorted: the court compares the line to
# `holeCards(hand, seat)` positionally, so a swapped pair is a mismatch and does not need a
# rule to decide which order is canonical.
#
# Two properties carry the security of the F2 check, and both are enforced by construction:
#
#   1. The line is emitted by the RENDERER — the dealer's own code, never taken from the
#      player's text.
#   2. It lives in the SYSTEM message, which is dealer-composed from start to finish. Every byte
#      a player writes — the strategy — appears in the USER message, and in canonical JSON
#      `messages[0]` is the system entry, so the FIRST `"content":"` in the hashed request is
#      system content and the player's text can only ever appear after it.
#
# Property 2 is why this needs no new prompt filter. The obvious alternative, refusing a
# strategy that contains the marker, was tried and withdrawn: a rule that rejects "call 5c 7c in
# position" (two card tags in a row) fires on the commonest way a poker author writes a hand,
# and a filter that blocks honest players is worse than the hole it closes.
#
# The line costs 16 characters and is inside `messages`, so it is inside the enclave's reqHash
# and inside the request the provider receives — the fact the court compares is attested.

CARDS_MARKER = "CARDS"
CARDS_PREFIX = CARDS_MARKER + " "


def cards_line(c0: int, c1: int) -> str:
    """Render the cards line. Deterministic, ASCII, 16 characters."""
    c0, c1 = check(c0), check(c1)
    if c0 == c1:
        raise ValueError("hole cards must differ")
    return f"{CARDS_PREFIX}{text(c0)} {text(c1)}"


def parse_cards_line(line: str) -> tuple[int, int]:
    """Parse 'CARDS Ah 5c' into card ids, in the order written.

    Strict on purpose: the court and the verifier both call this, and a permissive parser turns
    a malformed line into a confident wrong answer instead of a refusal.
    """
    if not isinstance(line, str):
        raise ValueError("cards line must be a string")
    if not line.startswith(CARDS_PREFIX):
        raise ValueError(f"cards line does not start with {CARDS_PREFIX!r}")
    parts = line[len(CARDS_PREFIX):].split(" ")
    if len(parts) != 2:
        raise ValueError(f"cards line carries {len(parts)} cards, expected 2")
    c0, c1 = from_text(parts[0]), from_text(parts[1])
    if c0 == c1:
        raise ValueError("cards line repeats a card")
    return (c0, c1)
