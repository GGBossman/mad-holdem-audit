"""Candidate facilitator texts for the 1500-token truncation — SCRATCH, NOT SHIPPED.

Two candidates, both derived from envelope/3 by ADDING lines and changing nothing else:

  B — envelope/3 plus a stopping rule written for a reasoning model. It states the turn's
      output budget (the deploy parameter, formatted in) and gives a procedural stop signal
      ("you are reopening a settled question"). It never names a poker move, never ranks the
      player's options, and never mentions a clock.

  C — B plus one deterministic fact line: the seat's best made hand right now, as category and
      ranks, computed from the hole cards and the board. No draws, no equity, no advice. This
      is the fact a seat's own reasoning has to derive, and the one the measured loops failed
      to settle (docs/TOKEN-BUDGET-AB.md). The line is omitted before the flop, where no five
      cards exist yet, so C is byte-identical to B preflop.

Both keep the reply contract and every existing line byte-identical: the v3 SYSTEM text is
untouched, the additions are appended after its last line, and the CARDS line stays the LAST
line of the SYSTEM message (the court parser reads it there). The user message is not touched.

Protocol cost (why this is a canon change, not a deploy parameter): the messages are inside the
signed request, so any of these bytes is a new envelope version (envelope/4 in canon v7). pp-verify
must be able to re-render them WITHOUT importing runner/canon/prompt_template (ADR-0002), which
means it carries its own copy of `stopping_rule`, `made_hand_fact` and the 21-combination
evaluator below — this file is sized to be that copy (~110 lines of logic, no dependencies).
"""
from __future__ import annotations

from itertools import combinations

# --------------------------------------------------------------------------------------------
# B — the stopping rule
# --------------------------------------------------------------------------------------------

STOPPING_RULE = """STOPPING RULE
Your whole reply, including every token of private reasoning, must fit in this turn's output budget of {budget} tokens. If the budget runs out before your two lines, you answer nothing and lose the turn.
Look at the spot once, not repeatedly. If you notice you are reopening a question you have already settled, or thinking "wait" or "no" about a conclusion you just reached, that is the signal to stop: take the move your strategy already points to and write the two lines."""

# The budget is a deploy parameter (max_tokens, inside the signed body and PARAMS_HASH), so the
# text is rendered with the value the table actually sends. pp-verify re-renders it from the
# bundle's params; a cap change changes this line and therefore the envelope version.

# --------------------------------------------------------------------------------------------
# C — the made-hand fact line
# --------------------------------------------------------------------------------------------

MADE_HAND_PREFIX = "YOUR MADE HAND RIGHT NOW: "

_RANK_CHARS = "23456789TJQKA"
_SUIT_CHARS = "cdhs"
_RANK_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
               "jack", "queen", "king", "ace")


def _rank_value(card: str) -> int:
    return _RANK_CHARS.index(card[0]) + 2


def _rank_word(value: int) -> str:
    return _RANK_WORDS[value - 2]


def _plural(value: int) -> str:
    word = _rank_word(value)
    return word + "es" if word == "six" else word + "s"


def _straight_high(ranks) -> int:
    have = set(ranks)
    for high in range(14, 5, -1):
        if all((high - i) in have for i in range(5)):
            return high
    if {14, 2, 3, 4, 5} <= have:
        return 5
    return 0


def _encode5(cards) -> int:
    """BUILD-SPEC 3.3, the contract's score. Copied, not imported: pp-verify needs its own."""
    ranks = sorted((_rank_value(c) for c in cards), reverse=True)
    flush = len({c[1] for c in cards}) == 1
    sh = _straight_high(sorted(set(ranks), reverse=True))
    counts: dict[int, int] = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    if flush and sh:
        return (8 << 20) | (sh << 16)
    quads = [r for r, n in counts.items() if n == 4]
    if quads:
        q = quads[0]
        return (7 << 20) | (q << 16) | (max(r for r in ranks if r != q) << 12)
    trips = sorted((r for r, n in counts.items() if n == 3), reverse=True)
    pairs = sorted((r for r, n in counts.items() if n == 2), reverse=True)
    if trips and pairs:
        return (6 << 20) | (trips[0] << 16) | (pairs[0] << 12)
    if flush:
        return ((5 << 20) | (ranks[0] << 16) | (ranks[1] << 12) | (ranks[2] << 8)
                | (ranks[3] << 4) | ranks[4])
    if sh:
        return (4 << 20) | (sh << 16)
    if trips:
        kickers = [r for r in ranks if r != trips[0]][:2]
        return (3 << 20) | (trips[0] << 16) | (kickers[0] << 12) | (kickers[1] << 8)
    if len(pairs) >= 2:
        kicker = max(r for r in ranks if r not in (pairs[0], pairs[1]))
        return (2 << 20) | (pairs[0] << 16) | (pairs[1] << 12) | (kicker << 8)
    if pairs:
        kickers = [r for r in ranks if r != pairs[0]][:3]
        return ((1 << 20) | (pairs[0] << 16) | (kickers[0] << 12) | (kickers[1] << 8)
                | (kickers[2] << 4))
    return ((ranks[0] << 16) | (ranks[1] << 12) | (ranks[2] << 8) | (ranks[3] << 4) | ranks[4])


def best_five(cards):
    """The highest-scoring five of `cards` (>=5), and its score. Deterministic order, no ties."""
    best_cards, best_score = None, -1
    for combo in combinations(range(len(cards)), 5):
        five = [cards[i] for i in combo]
        score = _encode5(five)
        if score > best_score:
            best_cards, best_score = five, score
    return best_cards, best_score


def describe(five) -> str:
    """'two pair, queens and sevens; kicker jack' — category and ranks, nothing else."""
    ranks = sorted((_rank_value(c) for c in five), reverse=True)
    counts: dict[int, int] = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    flush = len({c[1] for c in five}) == 1
    sh = _straight_high(sorted(set(ranks), reverse=True))
    trips = sorted((r for r, n in counts.items() if n == 3), reverse=True)
    pairs = sorted((r for r, n in counts.items() if n == 2), reverse=True)
    quads = [r for r, n in counts.items() if n == 4]
    if flush and sh:
        return f"a straight flush, {_rank_word(sh)} high"
    if quads:
        kicker = max(r for r in ranks if r != quads[0])
        return f"four of a kind, {_plural(quads[0])}; kicker {_rank_word(kicker)}"
    if trips and pairs:
        return f"a full house, {_plural(trips[0])} full of {_plural(pairs[0])}"
    if flush:
        return f"a flush, {_rank_word(ranks[0])} high"
    if sh:
        return f"a straight, {_rank_word(sh)} high"
    if trips:
        kickers = [r for r in ranks if r != trips[0]][:2]
        return (f"three of a kind, {_plural(trips[0])}; "
                f"kickers {_rank_word(kickers[0])}, {_rank_word(kickers[1])}")
    if len(pairs) >= 2:
        kicker = max(r for r in ranks if r not in (pairs[0], pairs[1]))
        return (f"two pair, {_plural(pairs[0])} and {_plural(pairs[1])}; "
                f"kicker {_rank_word(kicker)}")
    if pairs:
        kickers = [r for r in ranks if r != pairs[0]][:3]
        return (f"one pair, {_plural(pairs[0])}; kickers "
                + ", ".join(_rank_word(k) for k in kickers))
    return ("high card, " + _rank_word(ranks[0]) + "; then "
            + ", ".join(_rank_word(r) for r in ranks[1:]))


def made_hand_fact(hole, board):
    """The fact line for this turn, or None before the flop (fewer than five cards to rank)."""
    cards = list(hole) + list(board)
    if len(cards) < 5:
        return None
    five, _ = best_five(cards)
    return MADE_HAND_PREFIX + describe(five) + "."


# --------------------------------------------------------------------------------------------
# Assembly: envelope/3's bytes, plus the additions, CARDS still last
# --------------------------------------------------------------------------------------------

ARMS = ("A", "B", "C")


def augment_system(system, arm, hole, board, max_tokens=1500):
    """Apply an arm to an envelope/3 SYSTEM message; returns (system, added lines)."""
    head, sep, cards = system.rpartition("\n\n")
    if sep != "\n\n" or not cards.startswith("CARDS "):
        raise AssertionError("envelope/3 does not end with a blank line and the CARDS line")
    additions = [STOPPING_RULE.format(budget=f"{max_tokens:,}")]
    if arm == "C":
        fact = made_hand_fact(tuple(hole), tuple(board))
        if fact:
            additions.append(fact)
    return head + "\n\n" + "\n\n".join(additions) + "\n\n" + cards, additions


def augment_messages(messages, arm, hole, board, max_tokens=1500):
    """Apply an arm to already-rendered envelope/3 messages. A returns them untouched.

    The live harness uses this so the bytes it sends are transformed by exactly the code the
    tests pin, and every envelope/3 line — including the user message — stays byte-identical.
    """
    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}; expected one of {ARMS}")
    if arm == "A":
        return [dict(m) for m in messages]
    system, _ = augment_system(messages[0]["content"], arm, hole, board, max_tokens)
    return [{"role": messages[0]["role"], "content": system}] + [dict(m) for m in messages[1:]]


def build(arm, prompt, public_state, seat, hole, turn_seconds=90, chain=None,
          max_tokens=1500):
    """Render the messages for one arm from state, the production path."""
    import prompt_template

    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}; expected one of {ARMS}")
    base = prompt_template.build(prompt, public_state, seat, hole,
                                 turn_seconds=turn_seconds, envelope="v3", chain=chain)
    messages = augment_messages(base["messages"], arm, hole, public_state["board"], max_tokens)
    return {
        "system": messages[0]["content"],
        "user": messages[1]["content"],
        "messages": messages,
        "stats": dict(base["stats"], arm=arm, system_chars=len(messages[0]["content"])),
    }
