// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {console2} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {Aud2Base, Aud2Harness, Aud2Vault} from "./Aud2Base.sol";

/// @notice Lens 2, seed (d) and (f): a hand flip must leave no stale live field, and the chips must
///         conserve across every branch — all-in calls, side pots, the uncalled-bet refund, and a
///         short-stacked big blind.
contract Aud2ChipsTest is Aud2Base {
    // ------------------------------------------------------------------ helpers

    uint256 internal checks;

    /// @dev The conservation invariant has two phases. While a hand is live, committed chips sit
    ///      in `handContrib`, not in the stack, so the sum is stacks + contributions. Once the hand
    ///      resolves the pot has been awarded and the contributions are stale, so the sum is stacks.
    function _assertSum(Aud2Harness t, string memory where) internal {
        uint256 s = _sumChips(t);
        if (t.inProgress()) {
            for (uint8 i = 0; i < 6; i++) {
                s += t.contribOf(i);
            }
        }
        checks++;
        assertEq(s, TOTAL_CHIPS, string.concat("chips conserved at ", where));
    }

    /// @dev One scripted move. Deterministic in (hand, turn), covering shoves, calls, checks and
    ///      folds so every all-in / side-pot branch is reached without hand-arranging a board.
    function _scriptedMove(Aud2Harness t, uint8 handIdx) internal {
        uint8 a = t.liveActor();
        PromptTable.ActionState memory s = t.actionState();
        uint256 mode = (uint256(t.turnIndex()) * 7 + uint256(handIdx) * 3 + uint256(a)) % 7;

        if (mode <= 2) {
            if (s.currentBet == 0) {
                t.act(BET, ALLIN, REQ, RESP, SIG);
            } else if (
                s.canRaise[a] && uint256(s.streetContrib[a]) + s.chips[a] > s.currentBet
            ) {
                t.act(RAISE, ALLIN, REQ, RESP, SIG);
            } else {
                // An all-in that cannot exceed the current bet is a call, not a raise: the
                // contract refuses to record it as one (`to <= currentBet`).
                t.act(CALL, NONE, REQ, RESP, SIG);
            }
        } else if (mode <= 4) {
            if (s.streetContrib[a] < s.currentBet) t.act(CALL, NONE, REQ, RESP, SIG);
            else t.act(CHECK, NONE, REQ, RESP, SIG);
        } else {
            t.act(FOLD, NONE, REQ, RESP, SIG);
        }
    }

    function _countAllIn(Aud2Harness t) internal view returns (uint8 n) {
        PromptTable.ActionState memory s = t.actionState();
        for (uint8 i = 0; i < 6; i++) {
            if (s.allIn[i]) n++;
        }
    }

    // ------------------------------------------------------------------ seed (f)

    /// @notice Eight hands of scripted play. After every single action and every resolution, the
    ///         six stacks must still sum to 15,000. The run is required to contain at least one
    ///         hand with two or more all-ins, so the all-in and side-pot branches are non-vacuous.
    function test_chip_conservation_across_a_scripted_game() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerSealAndStart(t);

        uint256 actions;
        uint256 hands = 1;
        uint256 allInHands;

        for (uint8 h = 0; h < 12; h++) {
            if (h > 0) {
                try t.startHand() {} catch {
                    break; // fewer than two seats left: the game is over
                }
                hands++;
            }
            uint256 guard;
            while (t.inProgress() && guard++ < 80) {
                uint8 a = t.liveActor();
                if (a == 255) {
                    if (t.liveStreet() < 3) t.advanceStreet();
                    else t.showdown();
                    _assertSum(t, "a street flip");
                    continue;
                }
                _scriptedMove(t, h);
                actions++;
                _assertSum(t, "an action");
            }
            require(!t.inProgress(), "the scripted hand did not resolve");
            if (_countAllIn(t) >= 2) allInHands++;
        }

        console2.log("hands played:", hands);
        console2.log("actions:", actions);
        console2.log("hands with 2+ all-ins:", allInHands);
        console2.log("conservation checks:", checks);

        assertGe(actions, 15, "the run is not trivially short");
        assertGe(allInHands, 1, "at least one multi-way all-in was exercised");
    }

    /// @notice A shove nobody calls returns the uncalled part before the pot is awarded. Exact
    ///         numbers: the winner of a preflop fold-out ends 30 up (the two blinds), not 2,500 up.
    function test_an_uncalled_all_in_is_returned_to_the_shover() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerSealAndStart(t);

        uint8 shover = t.liveActor();
        t.act(RAISE, ALLIN, REQ, RESP, SIG);

        uint256 guard;
        while (t.inProgress() && guard++ < 10) {
            t.act(FOLD, NONE, REQ, RESP, SIG);
        }

        uint32[6] memory c = t.chips();
        assertEq(c[shover], 2_530, "the shover keeps its stack and wins exactly the blinds");
        assertEq(_sumChips(t), TOTAL_CHIPS, "and the table still sums to 15,000");
        assertEq(t.contribOf(shover), 20, "the uncalled 2,480 was returned, not left in the pot");
        assertEq(t.potOf(1), 50, "the pot that was actually paid is 20 + 10 + 20");
    }

    /// @notice A short big blind posts what it has, the small blind posts in full, and the field
    ///         owes the nominal big blind. This is the behaviour the project's own regression test
    ///         asserts (`PromptTables.t.sol::testShortBigBlindDoesNotUnderflowTheSmallBlind`), and
    ///         it is NOT what BUILD-SPEC D-3 says the code does. The test pins the numbers so the
    ///         disagreement is a fact, not a reading. See AUD-2 finding L-1.
    function test_short_big_blind_prices_the_field_at_the_nominal_blind() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerN(t, 6);
        _revealAll(t);
        _seal(t);

        uint8 button = t.buttonNow();
        uint8 sb = uint8((uint256(button) + 1) % 6);
        uint8 bb = uint8((uint256(button) + 2) % 6);
        uint8 field = uint8((uint256(bb) + 1) % 6);

        // SUM == 15,000 still: the short blind is short, the rest of the table holds the chips.
        t.setChips(sb, 2_500);
        t.setChips(bb, 5); // cannot post the 20
        t.setChips(field, 4_995);
        for (uint8 i = 0; i < 6; i++) {
            if (i != sb && i != bb && i != field) t.setChips(i, 2_500);
        }
        assertEq(_sumChips(t), TOTAL_CHIPS, "the arrangement conserves chips");

        t.startHand();

        assertEq(t.streetContribOf(sb), 10, "small blind posts in full");
        assertEq(t.streetContribOf(bb), 5, "big blind posts what it has");
        assertEq(t.currentBet(), 20, "currentBet is the nominal BB, not the largest posted (10)");
        assertEq(t.currentBet() - t.streetContribOf(field), 20, "the field owes 20");
        // If D-3 ("the largest blind actually posted") were implemented, currentBet would be 10 and
        // the small blind would owe nothing. It owes 10.
        assertEq(t.currentBet() - t.streetContribOf(sb), 10, "the small blind owes the difference");
        assertEq(t.lastRaise(), 20, "lastRaise is the BB, so the minimum raise is to 40");

        _assertSum(t, "the short-blind deal");
    }

    // ------------------------------------------------------------------ seed (d)

    /// @notice The hand flip: hand 2 starts with no inherited live state, and in particular the
    ///         live chain is zero while hand 1's anchored root is not (the stale-leaf-pointer shape
    ///         that landed once before).
    function test_hand_flip_resets_every_live_field() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerSealAndStart(t);

        t.act(CALL, NONE, REQ, RESP, SIG);
        _resolve(t);
        bytes32 hand1 = t.receiptChainOf(1);
        assertTrue(hand1 != bytes32(0), "hand 1 anchored a root");

        t.startHand();

        assertEq(t.handNow(), 2, "hand 2 is live");
        assertEq(t.turnIndex(), 0, "turn counter reset");
        assertEq(t.liveStreet(), 0, "street reset");
        assertEq(t.liveChain(), bytes32(0), "no leaf pointer inherited from hand 1");
        assertTrue(hand1 != t.liveChain(), "the live chain is not hand 1's root");
        assertEq(t.receiptChainOf(2), bytes32(0), "hand 2 is not anchored before it is played");
        for (uint8 i = 0; i < 6; i++) {
            assertEq(t.shownOf(i), 0, "no shown card is inherited");
            assertEq(t.chips()[i] > 0 ? !t.foldedOf(i) : t.foldedOf(i), true, "folded mirrors chips");
        }
        assertGt(t.liveDeadline(), block.timestamp, "hand 2 has its own clock");
        _assertSum(t, "the hand flip");
    }

    /// @notice The three blind levels and their antes, at their boundaries.
    function test_the_three_levels_and_their_boundaries() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        (uint16 sb, uint16 bb, uint16 ante) = t.levelOf(1);
        assertEq(sb, 10);
        assertEq(bb, 20);
        assertEq(ante, 0);
        (sb, bb, ante) = t.levelOf(15);
        assertEq(sb, 10, "hand 15 is still level 1");
        (sb, bb, ante) = t.levelOf(16);
        assertEq(sb, 15, "hand 16 opens level 2");
        assertEq(bb, 30);
        assertEq(ante, 5);
        (sb, bb, ante) = t.levelOf(30);
        assertEq(bb, 30, "hand 30 is still level 2");
        (sb, bb, ante) = t.levelOf(31);
        assertEq(sb, 25, "hand 31 opens level 3");
        assertEq(bb, 50);
        assertEq(ante, 10);
        (sb, bb, ante) = t.levelOf(45);
        assertEq(bb, 50, "hand 45 is still level 3");
    }

    /// @notice G-5's clamp, up only: a third-pot raise that computes to 36 is lifted to the legal
    ///         minimum 40, never downgraded to a call.
    function test_the_bet_menu_clamps_up_to_the_minimum() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerSealAndStart(t);

        uint8 actor = t.liveActor();
        // pot 30 + toCall 20 = 50; a third is 16; currentBet 20 + 16 = 36 < min-raise 40.
        t.act(RAISE, THIRD, REQ, RESP, SIG);
        assertEq(t.streetContribOf(actor), 40, "clamped up to currentBet + lastRaise");
        assertEq(t.currentBet(), 40);
        _assertSum(t, "the clamped raise");
    }

    /// @notice An unknown menu size is refused rather than treated as a fraction (`_menuAmount`
    ///         reverts `ErrIllegalAction` on anything that is not third / two-thirds / pot).
    function test_an_unknown_bet_size_is_refused() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerSealAndStart(t);

        // Check the preflop down so the flop opens with no bet to face.
        while (t.liveStreet() == 0 && t.liveActor() != 255) {
            uint8 a = t.liveActor();
            if (t.streetContribOf(a) < t.currentBet()) t.act(CALL, NONE, REQ, RESP, SIG);
            else t.act(CHECK, NONE, REQ, RESP, SIG);
        }
        t.advanceStreet();
        assertEq(t.currentBet(), 0, "the flop opens unbet");

        vm.expectRevert(PromptTable.ErrIllegalAction.selector);
        t.act(BET, 9, REQ, RESP, SIG);
    }

    /// @notice A seated player who reaches 0 is folded from the next hand, and cannot be dealt in.
    ///         (Elimination is by chips, not by a flag anyone writes.)
    function test_a_busted_seat_is_folded_from_the_next_hand() public {
        (Aud2Harness t,) = _freeTable(30, 3600);
        _registerSealAndStart(t);
        t.setChips(0, 0); // a stack that play could reach
        t.endHand();
        t.startHand();

        assertTrue(t.foldedOf(0), "seat 0 is out");
        uint256 folded;
        for (uint8 i = 0; i < 6; i++) {
            if (t.foldedOf(i)) folded++;
        }
        assertEq(folded, 1, "exactly the busted seat is folded");
    }
}
