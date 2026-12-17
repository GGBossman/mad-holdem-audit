// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {console2} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {Aud2Base, Aud2Harness, Aud2Vault} from "./Aud2Base.sol";

/// @notice Lens 2, seed (a) and (b): one act() transaction per turn owns the clock, and
///         actTimeout() is the deterministic fallback. The questions are whether an action can
///         fire twice for one turn, whether a turn can be skipped, and whether the permissionless
///         timeout can race the normal door in the same block.
///
///         The strongest available check is not "did the counter move" but "does the anchored
///         chain still reproduce byte-for-byte": every leaf is rebuilt in the test from the turn
///         and seat the contract itself reported, so a skipped turn, a repeated turn, or an extra
///         leaf changes the root.
contract Aud2ClockTest is Aud2Base {
    // ------------------------------------------------------------------ helpers

    /// @dev One `act`, with the leaf it must have produced. `turn` and `seat` are read from the
    ///      contract before the call, so the test never asserts its own arithmetic.
    function _actAndChain(Aud2Harness t, uint8 kind, uint8 size, bytes32 chain)
        internal
        returns (bytes32 next)
    {
        uint8 seat = t.liveActor();
        uint16 turn = t.turnIndex() + 1;
        t.act(kind, size, REQ, RESP, SIG);
        next = _leaf(chain, REQ, RESP, turn, seat, kind, size, SIG);
    }

    /// @dev A timeout records kind 5, size 15 and two zero hashes into the same chain.
    function _timeoutAndChain(Aud2Harness t, bytes32 chain) internal returns (bytes32 next) {
        uint8 seat = t.liveActor();
        uint16 turn = t.turnIndex() + 1;
        t.actTimeout();
        next = _leaf(chain, bytes32(0), bytes32(0), turn, seat, 5, NONE, bytes32(0));
    }

    /// @dev The deploy-time model/params the harness is constructed with, so a leaf can be rebuilt
    ///      without a live table handle.
    bytes32 internal constant MODEL = keccak256("aud2/model");
    bytes32 internal constant PARAMS = keccak256("aud2/params");

    function _leaf(
        bytes32 chain,
        bytes32 req,
        bytes32 resp,
        uint16 turn,
        uint8 seat,
        uint8 kind,
        uint8 size,
        bytes32 sig
    ) internal pure returns (bytes32) {
        bytes32 leaf = keccak256(
            abi.encode(req, resp, keccak256("aud2/model"), keccak256("aud2/params"), turn, seat, kind, size, sig)
        );
        return keccak256(abi.encode(chain, leaf));
    }

    // ------------------------------------------------------------------ seed (a)

    /// @notice Every act consumes exactly one leaf, in order, with the seat the chain chose. Six
    ///         turns (five moves and one timeout) then three street flips, and the hand root must
    ///         still equal the six-leaf replay: flips add no leaf, no turn is skipped or repeated.
    function test_one_leaf_per_turn_and_no_turn_is_skipped() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);

        bytes32 chain = bytes32(0);

        // Preflop: UTG, UTG+1, UTG+2 all call the 20. Action then reaches the button.
        chain = _actAndChain(t, CALL, NONE, chain);
        chain = _actAndChain(t, CALL, NONE, chain);
        chain = _actAndChain(t, CALL, NONE, chain);

        uint64 deadline = t.liveDeadline();
        vm.warp(deadline + 1); // absolute warp: a second relative warp is a no-op under via_ir
        uint8 timedOut = t.liveActor();
        chain = _timeoutAndChain(t, chain);
        assertTrue(t.foldedOf(timedOut), "a timeout facing a bet folds that seat");

        // Small blind completes, big blind checks.
        chain = _actAndChain(t, CALL, NONE, chain);
        chain = _actAndChain(t, CHECK, NONE, chain);

        assertEq(t.turnIndex(), 6, "6 turns consumed, one leaf each");
        assertEq(t.liveActor(), 255, "the round is over and no seat owns the clock");

        // Check the board down. Every check is a turn and a leaf; each street flip is neither.
        for (uint8 s = 0; s < 4; s++) {
            while (t.liveActor() != 255) {
                chain = _actAndChain(t, CHECK, NONE, chain);
            }
            if (t.liveStreet() < 3) t.advanceStreet();
            else t.showdown();
        }
        assertFalse(t.inProgress(), "the hand resolved");
        assertEq(t.liveStreet(), 3, "three flips reached the river");
        assertEq(t.turnIndex(), 21, "21 leaves: 6 preflop + 5 checks on each of three streets");

        assertEq(t.receiptChainOf(1), chain, "the anchored root is exactly the leaves replayed");
    }

    /// @notice The clock is a deadline, not a wait: an answer 5 seconds in is accepted, and the
    ///         next deadline is measured from that action, not from the hand's start.
    function test_the_deadline_moves_with_the_actor() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);

        uint64 start = uint64(block.timestamp);
        assertEq(t.liveDeadline(), start + 90, "hand start arms 90s");

        vm.warp(start + 5); // answer immediately
        t.act(CALL, NONE, REQ, RESP, SIG);
        assertEq(t.liveDeadline(), start + 5 + 90, "the next deadline is 90s from the action");

        vm.warp(start + 94); // 89s before the new deadline
        t.act(CALL, NONE, REQ, RESP, SIG);
        assertEq(t.turnIndex(), 2, "two accepted turns");
    }

    // ------------------------------------------------------------------ seed (b)

    /// @notice At the deadline exactly, `act` is still in time and `actTimeout` is not. In the same
    ///         block, after the act, the timeout still cannot fire for the *new* turn either, so
    ///         two transactions in one block produce exactly one turn.
    function test_act_and_timeout_cannot_both_land_in_one_block() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);

        uint64 d = t.liveDeadline();
        vm.warp(d);

        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        t.actTimeout(); // 0 seconds too early

        t.act(CALL, NONE, REQ, RESP, SIG); // in time, exactly at the deadline (UTG faces 20)
        assertEq(t.turnIndex(), 1);

        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        t.actTimeout(); // same block: the new turn's clock has just been armed
        assertEq(t.turnIndex(), 1, "the timeout did not add a turn");

        t.act(CALL, NONE, REQ, RESP, SIG); // a second turn in the same block is a second turn
        assertEq(t.turnIndex(), 2, "two turns, two leaves, one transaction each");
    }

    /// @notice One second late, the normal door is closed and the permissionless one is open.
    function test_after_the_deadline_only_the_timeout_can_move() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);

        uint64 d = t.liveDeadline();
        vm.warp(d + 1);

        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        t.act(CHECK, NONE, REQ, RESP, SIG);

        t.actTimeout();
        assertEq(t.turnIndex(), 1, "the timeout is the one move the chain made");
    }

    /// @notice Liveness: a hand the operator walks away from can always be closed by a stranger,
    ///         because every turn is reachable through actTimeout. This is what makes
    ///         `_h.inProgress` a recoverable blocker for `settle` rather than a permanent one.
    ///         Five forced turns close the hand (one of them a check, not a fold).
    function test_a_stranger_can_close_a_hand_the_operator_abandoned() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);

        uint256 forced;
        uint256 guard;
        while (t.inProgress() && guard++ < 30) {
            if (t.liveActor() == 255) {
                if (t.liveStreet() < 3) t.advanceStreet();
                else t.showdown();
                continue;
            }
            uint64 d = t.liveDeadline();
            vm.warp(d + 1);
            vm.prank(address(0xB0B)); // not the operator, not a player
            t.actTimeout();
            forced++;
        }

        assertFalse(t.inProgress(), "the hand closed without the operator");
        assertEq(forced, 5, "five forced turns: the chain, not the operator, finished the hand");
        assertTrue(t.receiptChainOf(1) != bytes32(0), "and the hand root was anchored");
    }

    /// @notice A resolved round refuses both doors: the timeout cannot be used to fire an action
    ///         after the last actor has folded the hand out.
    function test_no_door_acts_when_the_round_is_over() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);
        _foldOut(t);

        assertEq(t.liveActor(), 255, "no actor after resolution");

        vm.expectRevert(PromptTable.ErrNotPlaying.selector);
        t.act(CHECK, NONE, REQ, RESP, SIG);

        vm.expectRevert(PromptTable.ErrNotPlaying.selector);
        t.actTimeout();
    }

    /// @notice A fresh hand starts with turn 0 and a 90s clock; the previous hand's turn count is
    ///         not inherited (the "stale counter after a hand flip" check, repaired once before).
    function test_a_new_hand_starts_with_a_clean_turn_counter() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);
        t.act(CALL, NONE, REQ, RESP, SIG);
        t.act(CALL, NONE, REQ, RESP, SIG);
        _resolve(t);

        assertGt(t.turnIndex(), 0, "the fold-out consumed turns");
        uint16 before = t.turnIndex();
        t.startHand();
        assertGt(before, 0, "hand 1 had turns to inherit");
        assertEq(t.handNow(), 2);
        assertEq(t.turnIndex(), 0, "hand 2 starts at turn 0, not at hand 1's last leaf index");
        assertEq(t.liveStreet(), 0, "and at preflop");
        assertTrue(t.liveDeadline() > block.timestamp, "with a fresh 90s clock");
    }

    /// @notice The cap is enforced at deploy, in both directions: 0 and 91 both revert.
    function test_the_turn_clock_is_capped_at_deploy() public {
        Aud2Vault v = new Aud2Vault();
        Aud2RefereeForClock r = new Aud2RefereeForClock();

        vm.expectRevert(PromptTable.ErrTurnClock.selector);
        new Aud2Harness(address(0xdead), address(v), address(this), address(r), 0, 0, 0, 3600);

        vm.expectRevert(PromptTable.ErrTurnClock.selector);
        new Aud2Harness(address(0xdead), address(v), address(this), address(r), 0, 0, 91, 3600);
    }

    /// @notice Registration has no upper bound, which is the enabler of AUD1-01 (already recorded).
    ///         This test pins the observed value so a future fix to either clock is visible here.
    function test_registration_window_has_no_upper_bound() public {
        (Aud2Harness t,) = _freeTable(90, 30 days);
        assertEq(t.REG_SECONDS(), 30 days, "30 days is accepted: only 0 is rejected");
    }
}

contract Aud2RefereeForClock {
    fallback(bytes calldata) external returns (bytes memory) {
        return abi.encode(uint256(1 ether));
    }
}
