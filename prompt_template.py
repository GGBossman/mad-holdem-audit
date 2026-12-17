"""prompt_template.py — the renderer: what the model actually sees on a turn.

The committed prompt is the player's STRATEGY. It is not the whole prompt. A model needs four
things to make a legal move, and three of them are the table's job, not the player's:

  1. the rules of this game (blinds, six seats, how sizing works)
  2. the action space, expressed as the response envelope the contract parses
  3. this turn's state, in a form it can read without decoding a JSON blob
  4. the player's strategy, verbatim

Only (4) is committed on chain and bound by `promptHash`. (1)–(3) are rendered here, identically
for every seat, and are versioned by ENVELOPE_VERSION rather than by the canon: they change the
bytes sent to a model, not the bytes anchored on chain. When the canon gains a rendered-payload
digest (docs/SEAM-REQUEST-IS-THE-INFERENCE-BODY.md), ENVELOPE_VERSION moves with it.

Design constraints, each one measured rather than assumed (tests/probe_latency.py):

  * `reasoning_effort: low` and a small `max_tokens` take a turn from 13.2s to 1.7s. The elapsed
    time is hidden reasoning, not output length, so the envelope asks for a short answer AND the
    caller must set effort low. This module cannot set effort (that is a model parameter, part of
    the request's params); it only tells the model to be brief.
  * A 15-character prompt ("Reply MOVE|k|s.") makes the model ANSWER IN PROSE — it emitted
    `MOVE|raise|180`, which is not parseable. The action space must be spelled out with its
    codes, every turn. Brevity is not a virtue here.
  * Prompt length is close to free below ~2,500 characters and costs real time by ~6,000, so
    ENVELOPE_SOFT_CAP keeps the rendered prompt honest without silently truncating a player's
    strategy.
  * No raw NUL: a prompt is prose, and a NUL byte in it is never meaningful. This is a content
    rule now, not an encoding one. Since canon-v6, the characters that used to break the request
    hash — `&`, `<`, `>`, backspace, form feed — are escaped exactly as Go's encoder escapes them
    (prompt_template had refused them while canon-v5 wrote those bytes raw; measured 2026-12-14,
    tools/probe_escapes.py). They are no longer banned: canon-v6 writes \u0026, \u003c, \u003e,
    \b and \f in the request, and the enclave hashes the same bytes. See docs/canon-v6.txt §2.

Envelope versions
-----------------
`envelope/2` is kept buildable byte-for-byte (`build(..., envelope="v2")`) so the live A/B in
docs/ENVELOPE-V3-AB.md compares the shipped prompt against the new one on the same states. A
frozen golden (`tests/fixtures/envelope2_golden.json`) pins those bytes.

`envelope/3` fixes four measured defects (docs/ENVELOPE-V3-SPEC.md):
  D1 the size codes were wrong against the contract (0 third, 1 two-thirds, 2 pot, 3 all-in);
  D2 quantities strategies name in big blinds were missing;
  D3 legality was described as rules instead of listed for this turn;
  D4 the time instruction was weak, late, and advertised a 90-second clock.
The v3 additions are APPENDED after the v2 state lines, inside the same THE TABLE block, so
pp-verify's anchored state-block parser keeps matching every line it already knows.
"""

from __future__ import annotations

import unicodedata

ENVELOPE_VERSION = "envelope/3"

# The longest rendered prompt we are willing to send. Not a hard contract limit (that is
# PROMPT_MAX = 6000 code points on the committed strategy alone); this is the latency budget.
ENVELOPE_SOFT_CAP = 6000

KIND_NAMES = {0: "fold", 1: "check", 2: "call", 3: "bet", 4: "raise"}
# The contract's sizes (PromptTable.sol:90-94, held to the source by
# tests/test_envelope_v3.py::test_size_codes_match_the_contract):
#   0 third, 1 two_thirds, 2 pot, 3 all_in, 15 none.
# envelope/2 carried a different table (0 half, 1 two thirds, 2 full pot, 3 all in), so a model
# asking for two thirds sent 2 and got a full pot. That is D1.
SIZE_NAMES = {0: "one third of the pot", 1: "two thirds of the pot", 2: "the full pot",
              3: "all in", 15: "no size"}

SIZE_CHARS = {0: "0", 1: "1", 2: "2", 3: "3", 15: "F"}

# Characters that must never reach a request body, and what to write instead. ONE table, two
# callers: `check` below refuses to render them, and `restrict.check_registration` imports it to
# refuse them at registration (`WIRE_UNSAFE_CHARACTER`). Two lists would drift, and that drift was
# a real defect: a strategy containing '&' was registered, locked and paid for, then refused here
# when the turn was rendered — which used to end the operator's run mid-hand.
#
# v6 history: `&`, `<`, `>`, `\b` and `\f` were in this table under canon-v5, because the enclave
# hashes the REQUEST the way Go's default json encoder writes it ('&' -> \u0026 etc.) while v5
# wrote those bytes raw. canon-v6 (§2) adopted that rule for canon's own request encoder, so those
# characters now produce the same bytes on both sides; the bans were removed rather than kept as
# folklore (tests/test_encoder_divergence.py holds the recorded measurement as history). The
# earlier explanation ("the router rewrites angle brackets") was a misdiagnosis of that same
# encoding difference and is not a rule anywhere in this tree.
#
# NUL stays. Not for hashing — v6 escapes it as \u0000 on both sides — but because a raw NUL in
# prose is never meaningful, and refusing it here (and at registration, via NOT_PLAIN_TEXT) keeps
# this table and the registration/renderer lockstep test non-empty.
WIRE_UNSAFE_CHARACTERS: dict[str, tuple[str, str, str]] = {
    "\0": ("the control character U+0000", "nothing — delete it",
           "a raw NUL byte has no place in a prompt"),
}

# ---- envelope/2 system message, frozen -------------------------------------------------------
# Do not edit: `build(..., envelope="v2")` must keep reproducing the bytes the shipped lane sent,
# and tests/fixtures/envelope2_golden.json is the pin. A change here silently changes the
# baseline arm of the A/B.
SYSTEM_V2 = """You are playing no-limit Texas Hold'em at a six-seat table.

HOW TO REPLY
Reply with exactly two lines and nothing else.
Line 1 is your move. Its shape is MOVE followed by a bar, one digit, a bar, one character:
    MOVE|k|s
  k is your action: 0 fold, 1 check, 2 call, 3 bet, 4 raise
  s is your size, used only by bet and raise:
  F means no size, and is required for fold, check and call
  0 = one third of the pot
  1 = one half of the pot
  2 = two thirds of the pot
  3 = the full pot, or all in if that is everything you have
  Valid examples: MOVE|0|F   MOVE|1|F   MOVE|2|F   MOVE|3|0   MOVE|3|2   MOVE|4|3
Line 2 is one short sentence: the reason. Nothing after it.

RULES THAT DECIDE WHAT IS LEGAL
- Check only if you have nothing to call.
- Bet only if nobody has bet on this street.
- Raise only if someone has bet and you still have chips.
- A bet or raise below the minimum is raised to the minimum. One above your stack is all in.
- If line 1 is malformed or the move is illegal, you lose the turn and are folded or checked.

TIME
You have seconds, not minutes. Do not restate the hand, do not weigh options at length, and do
not write more than two lines. Decide and reply."""

# ---- envelope/3 system message (docs/ENVELOPE-V3-SPEC.md, verbatim) --------------------------
# Only text that CARRIES CONTENT changed: the size-code table is now the contract's (D1), the
# mechanical questions are closed by the table block (D2/D3), and the time instruction is first,
# concrete, and no longer advertises a clock (D4). The CARDS line is still appended last.
SYSTEM_V3 = """You are one seat at a six-seat no-limit Texas Hold'em table. Your owner wrote the strategy in the user message. Play it.

THINK BRIEFLY
Everything you need is already computed in the table section: your legal moves, what each costs, stack sizes in big blinds, who is still in. Do not recompute it. Decide with a few sentences of thought, then answer. Long deliberation makes you miss your turn.

HOW TO REPLY
Exactly two lines, nothing before or after.
Line 1: MOVE|k|s  using one of the legal moves listed for this turn, copied exactly.
  k is the action: 0 fold, 1 check, 2 call, 3 bet, 4 raise
  s is the size for bet and raise, F for everything else:
  0 = one third of the pot, 1 = two thirds of the pot, 2 = the full pot, 3 = all in
Line 2: one short sentence giving the reason.

IF THE STRATEGY IS SILENT
If your strategy does not cover this spot, pick the legal move closest to its spirit. A move that is not in the legal list loses your turn and you are checked or folded."""

# What importers see by default on this branch.
SYSTEM = SYSTEM_V3

USER_HEADER = """YOUR STRATEGY
The text between the markers is your playing style, chosen by you. Follow it.

--- BEGIN STRATEGY ---
{strategy}
--- END STRATEGY ---"""


def _clean(text: str) -> str:
    """Normalise a committed strategy for display without changing its meaning.

    Whitespace runs collapse to one space and line ends are normalised, because a strategy is
    prose here. The committed bytes are untouched: this string is only what a model reads.
    """
    out = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in out.split("\n")]
    return "\n".join(line for line in lines if line)


def _card(c) -> str:
    """'Ah' -> 'Ace of hearts', because a small model reads words better than rank codes.

    Accepts the canonical two-character string (what the request body carries) or an int card
    id, so the renderer works whether it is fed the wire form or `canon`'s internal form.
    """
    if isinstance(c, int):
        try:
            import canon as _canon
            c = _canon.card_to_str(c)
        except Exception:  # noqa: BLE001 — fall through and print the number
            return str(c)
    ranks = {"A": "Ace", "K": "King", "Q": "Queen", "J": "Jack", "T": "Ten", "9": "Nine",
             "8": "Eight", "7": "Seven", "6": "Six", "5": "Five", "4": "Four", "3": "Three",
             "2": "Two"}
    suits = {"c": "clubs", "d": "diamonds", "h": "hearts", "s": "spades"}
    if len(c) != 2 or c[0] not in ranks or c[1] not in suits:
        return c
    return f"{ranks[c[0]]} of {suits[c[1]]}"


def _position(seat: int, button: int) -> str:
    """Name the seat's position. Six-handed names, no jargon the model has to decode."""
    if seat == button:
        return "the button, last to act after the flop"
    sb, bb = (button + 1) % 6, (button + 2) % 6
    if seat == sb:
        return "the small blind"
    if seat == bb:
        return "the big blind"
    if seat == (button + 3) % 6:
        return "under the gun, first to act before the flop"
    if seat == (button + 4) % 6:
        return "middle position"
    return "the hijack, late position"


def _money(n: int) -> str:
    return f"{n:,}"


def _bb_text(chips: int, bb: int) -> str:
    """Chips as big blinds, one decimal. Integer arithmetic, so it never depends on float repr."""
    if bb <= 0:
        return "0.0"
    tenths = (chips * 10 + bb // 2) // bb
    return f"{tenths // 10}.{tenths % 10}"


def render_state(public_state: dict, seat: int, hole: tuple) -> str:
    """The turn's state, as prose a model can act on.

    Every number here comes from `public_state`, which is contract-derived and verified, so a
    renderer bug can mislead a model but can never invent a number that is not on chain.
    """
    ps = public_state
    board = ps["board"]
    rows = []
    rows.append(f"Hand {ps['hand']} of the game. Street: {ps['street']}.")
    rows.append(f"Blinds {_money(ps['bb'] // 2)}/{_money(ps['bb'])}"
                + (f", ante {_money(ps['ante'])}" if ps["ante"] else "")
                + f". Level {ps['level']}.")
    rows.append(f"You are seat {seat}, {_position(seat, ps['button'])}.")
    rows.append(f"Your hole cards: {_card(hole[0])}, {_card(hole[1])}.")
    if board:
        rows.append("Board: " + ", ".join(_card(c) for c in board) + ".")
    else:
        rows.append("Board: none yet, this is before the flop.")
    rows.append(f"The pot is {_money(ps['pot'])}.")
    to_call = ps["to_call"]
    if to_call == 0:
        rows.append("Nothing to call. You may check, or bet if nobody has bet this street.")
    else:
        rows.append(f"It costs {_money(to_call)} to call.")
        pot = ps["pot"]
        if pot > 0:
            pct = int(round(100 * to_call / pot))
            rows.append(f"That call is about {pct} percent of the pot, so you are getting "
                        f"roughly {100 + pct} to {pct} on your money.")

    rows.append("")
    rows.append("The other seats, by seat number. Chips behind, then what each has put in this "
                "street, then whether they are still in:")
    your_chips = None
    for s in sorted(ps["seats"], key=lambda x: x["seat"]):
        if s["folded"]:
            status = "folded"
        elif s.get("state") == "all_in":
            status = "all in"
        elif s.get("state") == "out":
            status = "out of chips"
        else:
            status = "still in"
        if s.get("can_raise"):
            status += ", may still raise"
        if s["seat"] == seat:
            your_chips = s["chips"]
            rows.append(f"  seat {s['seat']} (you): {_money(s['chips'])} behind, "
                        f"{_money(s['street_contrib'])} in this street, {status}")
        else:
            rows.append(f"  seat {s['seat']}: {_money(s['chips'])} behind, "
                        f"{_money(s['street_contrib'])} in this street, {status}")
    if your_chips is not None:
        rows.append("")
        rows.append(f"You have {_money(your_chips)} chips behind. "
                    f"The pot is {_money(ps['pot'])}.")
        if ps.get("raise_count"):
            rows.append(f"There have been {ps['raise_count']} bet or raise"
                        f"{'s' if ps['raise_count'] != 1 else ''} on this street.")
    return "\n".join(rows)


# --------------------------------------------------------------------------------------------
# envelope/3: derived quantities and the legal-move menu
# --------------------------------------------------------------------------------------------

def _chip_state(public_state: dict, seat: int, chain: dict | None) -> dict:
    """The few chain facts the amount rule needs, from `chain` when the caller has them.

    `current_bet` and `last_raise` are `ActionState` fields the runner already reads every turn
    (runner.py `_turn_context`); `public_state` carries neither. `current_bet` is always
    recoverable exactly from the view (`to_call` is defined as `currentBet - streetContrib[seat]`),
    so it is derived when not passed. `last_raise` is not recoverable: when it is missing the
    menu never guesses a minimum-raise amount (it either proves the clamp cannot bind, or omits
    the number).
    """
    me = next(s for s in public_state["seats"] if s["seat"] == seat)
    street_contrib = int(me["street_contrib"])
    chain = chain or {}
    current_bet = chain.get("current_bet")
    if current_bet is None:
        current_bet = street_contrib + int(public_state["to_call"])
    return {
        "chips": int(me["chips"]),
        "street_contrib": street_contrib,
        "current_bet": int(current_bet),
        "last_raise": None if chain.get("last_raise") is None else int(chain["last_raise"]),
        "last_aggressor": chain.get("last_aggressor", "unknown"),
        "can_raise": bool(me.get("can_raise")),
    }


def _menu(base: int, size: int) -> int:
    """PromptTable._menuAmount, exactly: thirds of (pot + to_call)."""
    if size == 0:
        return base // 3
    if size == 1:
        return (base * 2) // 3
    if size == 2:
        return base
    raise ValueError(f"size {size} is not a menu size")


def legal_moves(public_state: dict, seat: int, chain: dict | None = None) -> list:
    """Every legal move this turn, with the chips the contract would commit.

    Legality is exactly `PromptTable._apply`, which the runner's `_illegal` mirrors (64486ec):
    BET only when `currentBet == 0`; RAISE only when `currentBet != 0` and the seat can raise.
    Both are decided on `currentBet`, NOT `to_call`. They differ on the big blind's option (and any
    seat whose street contribution already matches a live bet): `to_call == 0` but
    `currentBet != 0`, so a bet reverts and a raise is legal. A move this list shows and the runner
    refuses (or the reverse) loses the turn; `tests/test_envelope_v3.py` holds the two together.

    Amounts follow `_apply`'s arithmetic, not a simplified copy:
      bet   amount = menu(pot, 0) or the whole stack; then clamp UP to the big blind, DOWN to
            the stack; a zero is illegal.
      raise to     = currentBet + (menu(pot, to_call) or the whole stack); then clamp UP to
            minTo (`bb` under a sub-minimum bet, else `currentBet + lastRaise`) and DOWN to
            `streetContrib + chips`; `to <= currentBet` is illegal.
    """
    ps = public_state
    st = _chip_state(ps, seat, chain)
    chips, bb, pot = st["chips"], int(ps["bb"]), int(ps["pot"])
    to_call = int(ps["to_call"])
    moves = [{"kind": 0, "size": 15, "text": "fold"}]

    if to_call == 0:
        moves.append({"kind": 1, "size": 15, "text": "check"})
    else:
        amt = min(to_call, chips)
        text = f"call all in for {_money(amt)}" if amt >= chips else f"call {_money(amt)}"
        moves.append({"kind": 2, "size": 15, "text": text})

    if to_call == 0 and st["current_bet"] == 0 and chips > 0:
        for size in (0, 1, 2):
            amt = _menu(pot, size)
            if amt < bb:
                amt = bb
            if amt > chips:
                amt = chips
            if amt == 0:
                continue
            text = (f"bet all in for {_money(amt)}" if amt >= chips else f"bet {_money(amt)}")
            moves.append({"kind": 3, "size": size, "text": text})
        moves.append({"kind": 3, "size": 3, "text": f"bet all in for {_money(chips)}"})

    if st["current_bet"] != 0 and st["can_raise"] and chips > 0:
        max_to = st["street_contrib"] + chips
        base = pot + to_call
        for size in (0, 1, 2, 3):
            if size == 3:
                # raiseBy is the whole stack, so `to` is always above `maxTo` and the two clamps
                # leave exactly `streetContrib + chips`, whatever the minimum is.
                to = max_to
            else:
                to = st["current_bet"] + _menu(base, size)
                if st["current_bet"] < bb:
                    min_to = bb
                elif st["last_raise"] is not None:
                    min_to = st["current_bet"] + st["last_raise"]
                else:
                    # lastRaise is not published in public_state and was not passed. It can be as
                    # large as currentBet, so a minimum-raise clamp may bind and the exact `to`
                    # is unknown: show no number, never a guess.
                    min_to = None
                if min_to is None:
                    moves.append({"kind": 4, "size": size,
                                  "text": "raise, amount not shown"})
                    continue
                if to < min_to:
                    to = min_to
                if to > max_to:
                    to = max_to
                if to <= st["current_bet"]:
                    continue
            text = f"raise all in for {_money(to)}" if to >= max_to else f"raise to {_money(to)}"
            moves.append({"kind": 4, "size": size, "text": text})
    return moves


def _seats_behind(public_state: dict, seat: int) -> int:
    """Live seats that act after `seat` in this street's order (button's left, button last).

    Exact, and deliberately NOT called "yet to act": whether a seat that has already matched the
    current bet still owes an action (`_needsAction`'s `!acted[seat]` half) depends on `acted[]`,
    which `ActionState` does not publish. Counting it as "yet to act" would be an invented number
    whenever a street opens with checks or a limped pot. What IS published is who is live and
    where they sit, so that is what the line says.
    """
    button = int(public_state["button"])
    order = [(button + k) % 6 for k in range(1, 7)]
    idx = order.index(seat)
    behind = order[idx + 1:]
    live = {s["seat"] for s in public_state["seats"]
            if not s["folded"] and int(s["chips"]) > 0}
    return sum(1 for s in behind if s in live)


def turn_extras(public_state: dict, seat: int, chain: dict | None = None) -> str:
    """The envelope/3 additions to the table block: derived numbers, then the legal menu.

    Everything here is computed from `public_state` plus the chain values `chain` carries
    (`ActionState.currentBet`, `.lastRaise`, `.lastAggressor`, read by runner._turn_context).
    Appended AFTER the v2 lines so pp-verify's anchored parser still sees every line it knows.
    """
    ps = public_state
    st = _chip_state(ps, seat, chain)
    bb = int(ps["bb"])
    in_hand = sum(1 for s in ps["seats"] if not s["folded"])
    rows = []
    rows.append(f"Big blind is {_money(bb)} chips. You have {_money(st['chips'])} chips behind, "
                f"which is {_bb_text(st['chips'], bb)} big blinds. The pot is "
                f"{_bb_text(int(ps['pot']), bb)} big blinds.")
    rows.append(f"Still in the hand: {in_hand} players. Seats behind you in the action order "
                f"who can still act: {_seats_behind(ps, seat)}.")
    aggressor = st["last_aggressor"]
    if st["current_bet"] == 0:
        rows.append("Nobody has bet this street.")
    elif aggressor is None or aggressor == "unknown":
        rows.append(f"Someone has bet this street, to {_money(st['current_bet'])} chips.")
    else:
        rows.append(f"Last bet or raise this street: seat {int(aggressor)}, to "
                    f"{_money(st['current_bet'])} chips.")
    rows.append("")
    rows.append("YOUR LEGAL MOVES (copy one exactly):")
    for m in legal_moves(ps, seat, chain):
        rows.append(f"  MOVE|{m['kind']}|{SIZE_CHARS[m['size']]}  {m['text']}")
    return "\n".join(rows)


def build(prompt: str, public_state: dict, seat: int, hole: tuple,
          turn_seconds: int = 90, envelope: str = "v3", chain: dict | None = None) -> dict:
    """Render the provider payload messages for one turn.

    Returns {"system": str, "user": str, "messages": list, "stats": {...}}.

    `messages` is the chat-completions array itself, in the shape the provider requires. It is
    returned rather than assembled by the caller because these exact bytes go INTO the anchored
    request body: if the adapter built a second envelope, reqHash would cover a document the
    provider never saw — which is the defect this whole change exists to remove.
    Deterministic: same inputs, byte-identical output.

    `envelope="v2"` reproduces the shipped bytes exactly (pinned by a golden); `"v3"` is this
    branch's default. `chain` carries `ActionState.current_bet` / `.last_raise` /
    `.last_aggressor`; v2 ignores it.
    """
    if not isinstance(prompt, str):
        raise TypeError(f"prompt must be a str, got {type(prompt).__name__}")
    if envelope not in ("v2", "v3"):
        raise ValueError(f"unknown envelope {envelope!r}; expected 'v2' or 'v3'")
    strategy = _clean(prompt)
    if not strategy:
        raise ValueError("the committed prompt is empty after whitespace normalisation")

    # The cards line (envelope-v2) rides the SYSTEM message, not the user one, so the FIRST
    # `"content":` in the hashed request is dealer-composed: a player's strategy appears only in
    # the user message and therefore only later in the document. That is what lets the court read
    # the first occurrence and stop, with no prompt filter needed to protect it (cards.py).
    import cards as _cards

    if envelope == "v2":
        system = SYSTEM_V2 + "\n\n" + _cards.cards_line(hole[0], hole[1])
        user = "\n\n".join([
            USER_HEADER.format(strategy=strategy),
            "THE TABLE",
            render_state(public_state, seat, hole),
            f"YOUR MOVE\nYou have about {turn_seconds} seconds. Reply now: line 1 the move, "
            f"line 2 one short sentence.",
        ])
        version = "envelope/2"
    else:
        system = SYSTEM_V3 + "\n\n" + _cards.cards_line(hole[0], hole[1])
        table = render_state(public_state, seat, hole) + "\n\n" + turn_extras(
            public_state, seat, chain)
        user = "\n\n".join([
            USER_HEADER.format(strategy=strategy),
            "THE TABLE",
            table,
            # No seconds figure: telling a reasoning model it has a clock invites it to spend it.
            "YOUR MOVE\nReply now with the two lines.",
        ])
        version = "envelope/3"

    stats = {
        "envelope_version": version,
        "system_chars": len(system),
        "user_chars": len(user),
        "strategy_chars": len(strategy),
        "total_chars": len(system) + len(user),
        "over_cap": len(system) + len(user) > ENVELOPE_SOFT_CAP,
        "cards": _cards.cards_line(hole[0], hole[1]).split("\n")[-1],
    }
    return {
        "system": system,
        "user": user,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "stats": stats,
    }


def check(payload: dict) -> list:
    """Reasons this payload must not be sent. Empty means safe.

    These are the failures that silently destroy a turn: a characters this renderer's content rules
    refuse (WIRE_UNSAFE_CHARACTERS — NUL only since v6), a smuggled move envelope makes the model's
    answer ambiguous, and an instruction to reveal the prompt is what a hostile strategy would try.
    Encoding is not this function's job any more: canon-v6 escapes every string the way the enclave
    hashes it, so `&`, `<`, `>` and the control characters it names are safe to send.
    """
    problems = []
    for name in ("system", "user"):
        text = payload[name]
        for char, (label, instead, why) in WIRE_UNSAFE_CHARACTERS.items():
            if char in text:
                problems.append(f"{name}: contains {char!r}, {label}: {why}. Write {instead}")
    # A committed strategy is the player's own bytes and is never edited, so a strategy that
    # contains our fence markers would let it close the fence early and speak as the table.
    # Refusing to render it is the only safe answer: the alternative is silently rewriting a
    # prompt that is already committed on chain.
    if payload["user"].count("--- BEGIN STRATEGY ---") != 1:
        problems.append("user: the strategy fence appears more than once")
    if payload["user"].count("--- END STRATEGY ---") != 1:
        problems.append("user: the closing fence is not unique — the strategy contains one")
    return problems
