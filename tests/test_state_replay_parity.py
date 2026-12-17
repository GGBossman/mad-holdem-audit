#!/usr/bin/env python3
"""STATE replay parity — pp-verify's `_Replay` against `PromptTable`, row by row (R1-R6).

docs/STATE-REPLAY-PARITY.md records six places where the replay diverged from the contract; the
first two made the verifier accuse an honest table 496 times, the last four were confirmed by
execution. Each test here builds the state from the contract's own rules (`Table` below, written
line-for-line from contracts/PromptTable.sol) and asserts the replay produces the same table.

`Table` is a second implementation, not an import: pp-verify may not import the runner, canon or
the prompt template (ADR-0002), and a test that shared code with the thing under test could not
catch a divergence. Every rule carries the contract line it comes from.

Run: python3 tests/test_state_replay_parity.py
     PP_VERIFY_PATH=<a pp-verify> python3 tests/test_state_replay_parity.py   # e.g. the pre-fix one
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import random
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name: str, path: str):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


PP = os.environ.get("PP_VERIFY_PATH") or os.path.join(ROOT, "pp-verify")
pp = _load("pp_verify_state_parity", PP)
_Replay = pp._Replay

SEATS = 6
LEVELS = ((10, 20, 0), (15, 30, 5), (25, 50, 10))
STREETS = ("preflop", "flop", "turn", "river")
NO_ACTOR = 255


class Table:
    """`PromptTable`'s public state, re-derived from contracts/PromptTable.sol.

    Only what a view can see: chips, contributions, folded/all-in/canRaise, the live bet, the
    raise bookkeeping and the street. Pot resolution is not modelled — the verifier takes the
    next hand's stacks from the chain's `HandEnded`.
    """

    def __init__(self, hand: int, button: int, chips: list[int]) -> None:
        self.hand = hand
        self.button = button
        self.chips = list(chips)
        self.sb, self.bb, self.ante = LEVELS[0] if hand <= 15 else (
            LEVELS[1] if hand <= 30 else LEVELS[2])
        self.street = 0
        self.current_bet = 0
        self.last_raise = 0
        # IMD-7: the level of the last FULL bet or raise on this street.
        self.full_bet = 0
        self.last_aggressor = NO_ACTOR
        self.raise_count = 0
        self.hand_contrib = [0] * SEATS
        self.street_contrib = [0] * SEATS
        # _resetHand :930 — a seat with no chips is folded before the deal; canRaise follows it.
        self.folded = [c == 0 for c in self.chips]
        self.all_in = [False] * SEATS
        self.can_raise = [not f for f in self.folded]
        self.acted = [False] * SEATS
        self._start_hand()

    # -- helpers ---------------------------------------------------------
    def _next_active(self, seat: int) -> int:
        """`_nextActive` :1013: forward, excluding `seat`, wraparound."""
        for k in range(1, SEATS + 1):
            s = (seat + k) % SEATS
            if self.chips[s] > 0:
                return s
        raise ValueError("no live seat")

    def _commit(self, seat: int, amount: int) -> None:
        """`_commit` :946: street and hand, and allIn when the stack empties."""
        if amount == 0:
            return
        self.chips[seat] -= amount
        self.hand_contrib[seat] += amount
        self.street_contrib[seat] += amount
        if self.chips[seat] == 0:
            self.all_in[seat] = True

    def _commit_ante(self, seat: int, amount: int) -> None:
        """`_commitAnte` :950: hand only — an ante is not part of the live bet."""
        if amount == 0:
            return
        self.chips[seat] -= amount
        self.hand_contrib[seat] += amount
        if self.chips[seat] == 0:
            self.all_in[seat] = True

    def _needs_action(self, seat: int) -> bool:
        """`_needsAction` :964."""
        if self.folded[seat] or self.all_in[seat]:
            return False
        return not self.acted[seat] or self.street_contrib[seat] < self.current_bet

    def _betting_complete(self) -> bool:
        return not any(self._needs_action(s) for s in range(SEATS))

    def _run_out_due(self) -> bool:
        """`_runOutDue` (IMD-6): at most one seat can still bet, and it has matched."""
        live = 0
        for s in range(SEATS):
            if self.folded[s] or self.all_in[s]:
                continue
            live += 1
            if self.street_contrib[s] < self.current_bet:
                return False
        return live <= 1

    def _reopen(self, except_seat: int) -> None:
        """`_reopen` :748."""
        for s in range(SEATS):
            if s != except_seat and not self.folded[s] and not self.all_in[s]:
                self.can_raise[s] = True

    def _level(self, size: int, to_call: int) -> int:
        """`_menuAmount` :1035."""
        base = self.pot + to_call
        return {0: base // 3, 1: (base * 2) // 3, 2: base}[size]

    @property
    def pot(self) -> int:
        return sum(self.hand_contrib)

    def _to_call(self, seat: int) -> int:
        return max(0, self.current_bet - self.street_contrib[seat])

    # -- startHand :376 ------------------------------------------------
    def _start_hand(self) -> None:
        live = sum(1 for c in self.chips if c > 0)
        assert live >= 2
        if live == 2:  # :400 — heads-up: the button posts the small blind
            sb_seat, bb_seat = self.button, self._next_active(self.button)
        else:          # :404 — otherwise the next two seats with chips
            sb_seat = self._next_active(self.button)
            bb_seat = self._next_active(sb_seat)
        if self.ante:  # :408 — only seats with chips, and the amount actually taken
            for s in range(SEATS):
                if self.chips[s] > 0:
                    self._commit_ante(s, min(self.ante, self.chips[s]))
        self._commit(sb_seat, min(self.sb, self.chips[sb_seat]))
        self._commit(bb_seat, min(self.bb, self.chips[bb_seat]))
        posted = max(self.street_contrib)
        self.current_bet = posted if posted > self.bb else self.bb  # :423
        self.last_raise = self.bb                                  # :424
        self.full_bet = self.bb                                    # IMD-7
        self.last_aggressor = bb_seat                              # :425
        # P-01 (CANRAISE-1) :429: startHand recomputes canRaise after the blinds post.
        for seat in range(SEATS):
            self.can_raise[seat] = not self.folded[seat] and not self.all_in[seat]
        if not any(self._needs_action(s) for s in range(SEATS)):
            self.street = 3  # POKER-F2 :430
        elif self._run_out_due():
            self.street = 3  # IMD-6 :452

    # -- _apply :618 ----------------------------------------------------
    def apply(self, seat: int, kind: int, size: int) -> None:
        to_call = self._to_call(seat)
        before = self.chips[seat]
        if kind == 0:
            self.folded[seat] = True
        elif kind == 1:
            if to_call != 0:
                raise ValueError("check facing a bet")
        elif kind == 2:
            self._commit(seat, min(to_call, self.chips[seat]))
        elif kind == 3:
            if self.current_bet != 0:
                raise ValueError("bet into a live bet")
            amt = self.chips[seat] if size == 3 else self._level(size, 0)
            if amt < self.bb:
                amt = self.bb
            if amt > self.chips[seat]:
                amt = self.chips[seat]
            if amt == 0:
                raise ValueError("bet of nothing")
            self._commit(seat, amt)
            self.current_bet = self.street_contrib[seat]
            self.last_raise = (self.street_contrib[seat] if self.street_contrib[seat] >= self.bb
                               else self.bb)
            self.last_aggressor = seat
            self.raise_count += 1
            if self.street_contrib[seat] >= self.bb:  # POKER-F5 :652
                self.full_bet = self.street_contrib[seat]  # IMD-7
                self._reopen(seat)
        elif kind == 4:
            if self.current_bet == 0 or not self.can_raise[seat]:
                raise ValueError("raise not allowed")
            raise_by = self.chips[seat] if size == 3 else self._level(size, to_call)
            to = self.current_bet + raise_by
            min_to = self.bb if self.current_bet < self.bb else self.current_bet + self.last_raise
            max_to = self.street_contrib[seat] + self.chips[seat]
            to = min(max(to, min_to), max_to)
            if to <= self.current_bet:
                raise ValueError("raise does not exceed the live bet")
            self._commit(seat, to - self.street_contrib[seat])
            # IMD-7: a full raise is measured from the street's last full bet level.
            increment = to - self.full_bet
            if increment >= self.last_raise:
                self.last_raise = increment
                self.full_bet = to
                self.raise_count += 1
                self._reopen(seat)
            self.current_bet = to
            self.last_aggressor = seat
        elif kind == 5:  # timeout: `_apply(seat, kind, ..., true)` at :467
            if to_call != 0:
                self.folded[seat] = True
        else:
            raise ValueError(f"bad kind {kind}")
        self.acted[seat] = True
        self.can_raise[seat] = False
        if before > 0 and self.chips[seat] == 0:
            self.all_in[seat] = True

    def advance(self) -> None:
        """`advanceStreet` :493."""
        assert self._betting_complete()
        assert self.street < 3
        self.street += 1
        self.current_bet = 0
        self.last_raise = self.bb
        self.full_bet = 0
        self.raise_count = 0
        for s in range(SEATS):
            self.street_contrib[s] = 0
            self.acted[s] = False
            self.can_raise[s] = not self.folded[s] and not self.all_in[s]

    def view(self, seat: int, board=()) -> dict:
        """The `public_state` runner.py publishes (`_turn_context`), field for field."""
        shown = {"preflop": 0, "flop": 3, "turn": 4, "river": 5}[STREETS[self.street]]
        seats = []
        for s in range(SEATS):
            seats.append({
                "can_raise": self.can_raise[s],
                "chips": self.chips[s],
                "contrib": self.hand_contrib[s],
                "folded": self.folded[s],
                "seat": s,
                "state": ("out" if self.folded[s] else "all_in") if self.chips[s] == 0
                         else ("folded" if self.folded[s] else "active"),
                "street_contrib": self.street_contrib[s],
            })
        return {
            "ante": self.ante,
            "bb": self.bb,
            "board": list(board[:shown]),
            "button": self.button,
            "hand": self.hand,
            "level": 0 if self.hand <= 15 else (1 if self.hand <= 30 else 2),
            "pot": self.pot,
            "raise_count": self.raise_count,
            "seats": seats,
            "street": STREETS[self.street],
            "street_contrib": list(self.street_contrib),
            "to_call": self._to_call(seat),
        }


def published(replay, seat: int, board=()) -> dict:
    view = replay.view(list(board))
    view["to_call"] = replay._to_call(seat)
    return view


def assert_matches(replay, table: Table, where: str = "") -> None:
    """Every field the verifier compares, plus the two it keeps internally (bet, raise size)."""
    tag = f"{where}: " if where else ""
    assert replay.chips == table.chips, f"{tag}chips"
    assert replay.hand_contrib == table.hand_contrib, f"{tag}contrib"
    assert replay.street_contrib == table.street_contrib, f"{tag}street_contrib"
    assert replay.folded == table.folded, f"{tag}folded"
    assert replay.all_in == table.all_in, f"{tag}all_in"
    assert replay.can_raise == table.can_raise, f"{tag}can_raise"
    assert replay.current_bet == table.current_bet, f"{tag}current_bet"
    assert replay.last_raise == table.last_raise, f"{tag}last_raise"
    assert replay.raise_count == table.raise_count, f"{tag}raise_count"
    assert replay.street == table.street, f"{tag}street"
    for s in range(SEATS):
        assert published(replay, s) == table.view(s), f"{tag}published view of seat {s}"


# ---------------------------------------------------------------- R1
def test_r1_busted_seat_resets_folded_out_and_cannot_raise():
    """_resetHand :930: folded = chips == 0, canRaise = !folded, allIn = false."""
    chips = [0, 2000, 2000, 2000, 2000, 2000]
    table = Table(2, 5, chips)
    replay = _Replay(2, 5, chips)
    assert table.folded[0] and not table.can_raise[0] and not table.all_in[0]
    assert replay.folded[0] is True and replay.can_raise[0] is False, (
        "a busted seat must start the hand folded and unable to raise")
    assert published(replay, 0)["seats"][0] == {
        "can_raise": False, "chips": 0, "contrib": 0, "folded": True,
        "seat": 0, "state": "out", "street_contrib": 0}, "a busted seat publishes 'out'"
    assert_matches(replay, table, "R1 hand 2")


# ---------------------------------------------------------------- R2
def test_r2_blinds_skip_busted_seats():
    """startHand :398-406: SB and BB are the next seats WITH CHIPS after the button."""
    chips = [2000, 0, 2000, 2000, 2000, 2000]
    table = Table(3, 0, chips)
    replay = _Replay(3, 0, chips)
    assert table.street_contrib[1] == 0
    assert table.street_contrib[2] == table.sb and table.street_contrib[3] == table.bb
    assert replay.street_contrib[1] == 0, "the dead seat between button and SB posts nothing"
    assert replay.street_contrib[2] == replay.sb, "SB is the next seat with chips, not button+1"
    assert replay.street_contrib[3] == replay.bb, "BB is the next seat with chips"
    assert replay.last_aggressor == 3
    assert_matches(replay, table, "R2 hand 3")


# ---------------------------------------------------------------- R3
def test_r3_heads_up_button_posts_small_blind():
    """startHand :400: with two live seats the button is the small blind."""
    chips = [2000, 0, 0, 2000, 0, 0]
    table = Table(4, 3, chips)
    replay = _Replay(4, 3, chips)
    assert replay.street_contrib[3] == replay.sb, "heads-up: the button posts the SB"
    assert replay.street_contrib[0] == replay.bb
    assert replay.last_aggressor == 0
    assert_matches(replay, table, "R3 hand 4 heads-up")


# ---------------------------------------------------------------- R4
def test_r4_ante_from_a_short_stack_contributes_what_was_taken():
    """startHand :408-410: the ante is min(ante, chips) and it counts toward hand_contrib."""
    chips = [5, 2000, 2000, 2000, 2000, 2000]
    table = Table(16, 0, chips)
    replay = _Replay(16, 0, chips)
    assert table.ante == 5 and table.hand_contrib[0] == 5
    assert replay.chips[0] == 0
    assert replay.all_in[0] is True
    assert replay.hand_contrib[0] == 5, (
        "a 5-chip seat posting its 5-chip ante contributes 5, not 0 (contract :410)")
    assert published(replay, 1)["seats"][0]["state"] == "all_in"
    assert published(replay, 1)["pot"] == table.pot
    assert_matches(replay, table, "R4 hand 16")


# ---------------------------------------------------------------- R5
def test_r5_raise_over_a_sub_minimum_bet_completes_to_the_big_blind():
    """_apply :660: minTo = bb when currentBet < bb; never currentBet + lastRaise.

    IMD-7: the raise to 25 is measured from the street's last FULL bet level (0 on the flop):
    25 - 0 = 25 >= lastRaise 20, so it is a full raise and reopens the action. The old rule
    measured 25 - 7 = 18 and called it short."""
    chips = [2000, 27, 2000, 2000, 2000, 2000]
    table = Table(1, 0, chips)
    replay = _Replay(1, 0, chips)
    moves = [(3, 0, 15), (4, 0, 15), (5, 0, 15), (0, 0, 15), (1, 2, 15), (2, 1, 15)]
    for seat, kind, size in moves:  # folds to the SB, SB completes, BB checks
        table.apply(seat, kind, size)
        replay.apply(seat, kind, size)
        assert_matches(replay, table, f"R5 preflop seat {seat}")
    assert table.street_contrib == [0, 20, 20, 0, 0, 0] and table.pot == 40
    table.advance()
    replay.advance()
    assert replay.current_bet == 0 and replay.last_raise == 20
    # SB shoves its last 7 on the flop: a sub-minimum bet (7 < bb 20).
    table.apply(1, 3, 3)
    replay.apply(1, 3, 3)
    assert replay.street_contrib[1] == 7 and replay.chips[1] == 0
    assert replay.current_bet == 7, "the live bet is what was posted, not the nominal bb"
    assert replay.last_raise == 20, "a sub-minimum bet leaves lastRaise at the minimum"
    # BB raises a third of the pot: 7 + (47+7)//3 = 25. The contract clamps up to bb (20) when
    # the menu is under it, then takes the menu; the pre-fix replay jumped to currentBet+lastRaise.
    table.apply(2, 4, 0)
    replay.apply(2, 4, 0)
    assert table.current_bet == 25 and replay.current_bet == 25, (
        "a third-pot raise to 25 stands; it is not forced to 27 by the 20-chip lastRaise")
    assert replay.last_raise == 25 and replay.raise_count == 2, (
        "a raise to a full bet over a short shove is a full raise (IMD-7)")
    assert_matches(replay, table, "R5 flop raise")


# ---------------------------------------------------------------- R6
def test_r6_sub_minimum_bet_does_not_reopen_the_betting():
    """_apply :652 (POKER-F5): only a bet of at least bb reopens."""
    chips = [2000, 2000, 2000, 27, 2000, 2000]
    table = Table(1, 0, chips)
    replay = _Replay(1, 0, chips)
    for seat, kind, size in [(3, 2, 15), (4, 0, 15), (5, 0, 15), (0, 0, 15),
                             (1, 2, 15), (2, 1, 15)]:
        table.apply(seat, kind, size)
        replay.apply(seat, kind, size)
        assert_matches(replay, table, f"R6 preflop seat {seat}")
    table.advance()
    replay.advance()
    table.apply(1, 1, 15)  # SB checks   (acted, cannot raise)
    replay.apply(1, 1, 15)
    table.apply(2, 1, 15)  # BB checks
    replay.apply(2, 1, 15)
    assert replay.can_raise[1] is False and replay.can_raise[2] is False
    table.apply(3, 3, 3)   # seat 3 shoves 7 on the flop: a sub-minimum bet
    replay.apply(3, 3, 3)
    assert replay.street_contrib[3] == 7 and replay.current_bet == 7
    assert replay.can_raise[2] is False, "a 7-chip bet into a 20 bb does not reopen the betting"
    assert replay.can_raise[1] is False
    assert_matches(replay, table, "R6 flop sub-minimum bet")
    with pytest.raises(ValueError):
        table.apply(2, 4, 0)  # the contract reverts: canRaise is false
    with pytest.raises(ValueError):
        replay.apply(2, 4, 0)


# ------------------------------------------------ random tables, move by move
def test_random_tables_agree_on_every_field_after_every_move():
    """The guard for combinations R1-R6 do not spell out: random stacks (busted, short, deep),
    random hands (every level), random buttons and random legal moves — the replay must equal the
    contract's table after each one, including the moves the contract refuses."""
    rng = random.Random(20261214)
    for case in range(60):
        hand = rng.choice((1, 7, 15, 16, 20, 30, 31, 45))
        button = rng.randrange(SEATS)
        style = case % 3
        if style == 0:
            chips = [rng.choice((0, 3, 7, 19, 40, 2500)) for _ in range(SEATS)]
        elif style == 1:
            chips = [rng.choice((0, 0, 5, 27, 120, 2500)) for _ in range(SEATS)]
        else:
            chips = [rng.choice((500, 800, 2500)) for _ in range(SEATS)]
        if sum(1 for c in chips if c > 0) < 2:
            chips[0] = chips[0] or 500
            chips[1] = chips[1] or 500
        table = Table(hand, button, chips)
        replay = _Replay(hand, button, chips)
        assert_matches(replay, table, f"case {case} hand {hand} start")
        for _ in range(40):
            seat = next((s for s in range(SEATS) if table._needs_action(s)), None)
            if seat is None:
                if table.street >= 3:
                    break
                table.advance()
                replay.advance()
                assert_matches(replay, table, f"case {case} advance")
                continue
            to_call = table._to_call(seat)
            legal = [0, 2] + ([1] if to_call == 0 else [])
            if table.current_bet == 0 and table.chips[seat] > 0:
                legal.append(3)
            if table.current_bet > 0 and table.can_raise[seat]:
                legal.append(4)
            kind = rng.choice(legal)
            size = rng.choice((0, 1, 2, 3))
            try:
                table.apply(seat, kind, size)
            except ValueError:
                with pytest.raises(ValueError):
                    replay.apply(seat, kind, size)
                continue
            replay.apply(seat, kind, size)
            assert_matches(replay, table, f"case {case} seat {seat} kind {kind} size {size}")


# ------------------------------------------------ the whole table, hand after hand
def test_a_scripted_bust_and_heads_up_replay_agrees_end_to_end():
    """The live shape: six seats, seat 1 busts, the table plays on five then four then heads-up.

    `stacks` carry from hand to hand the way `_check_state` carries the chain's `HandEnded`
    balances, and every post is compared before the first move of each hand.
    """
    stacks = [100, 40, 100, 100, 100, 100]
    buttons = [0, 1, 2, 3, 4, 5]
    for index, button in enumerate(buttons):
        hand = index + 1
        table = Table(hand, button, stacks)
        replay = _Replay(hand, button, stacks)
        assert_matches(replay, table, f"hand {hand} start")
        # Every live seat folds to the big blind, who takes it: the cheapest legal hand.
        for rec in _fold_to_bb(table):
            table.apply(*rec)
            replay.apply(*rec)
            assert_matches(replay, table, f"hand {hand} seat {rec[0]}")
        # The chain's view after the hand: the sole survivor takes the whole pot. `table.chips`
        # already has every contribution deducted, so adding the pot back is what `_resolveHand`
        # pays when nobody contests.
        winner = table.last_aggressor
        stacks = list(table.chips)
        stacks[winner] += table.pot


def _fold_to_bb(table: Table) -> list[tuple[int, int, int]]:
    """Folds in `_nextNeedingAction` order until only the BB is live."""
    moves = []
    seat = table.last_aggressor
    guard = 0
    while True:
        guard += 1
        assert guard < 20
        live = [s for s in range(SEATS)
                if not table.folded[s] and not table.all_in[s]]
        if len(live) <= 1:
            return moves
        seat = (seat + 1) % SEATS
        while table.folded[seat] or table.all_in[seat]:
            seat = (seat + 1) % SEATS
        if seat == table.last_aggressor and table.street_contrib[seat] >= table.current_bet:
            return moves  # the BB checks its option instead of folding to itself
        if table.street_contrib[seat] >= table.current_bet:
            moves.append((seat, 1, 15))
        else:
            moves.append((seat, 0, 15))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
