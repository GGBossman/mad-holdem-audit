// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {D3Fixture} from "./D3Base.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {Constants} from "../../../contracts/interfaces/Types.sol";

/// @notice Lens 3, area 1/3/4: escape → settle → release, the terminal states, and the anchor gate.
///         Every passing test here is a blocked attack written with the named error; the two
///         `test_BUG_` tests are the findings and are expected to FAIL.
contract D3EscapeSettleTest is D3Fixture {
    // --------------------------------------------------------------- helpers

    function _alive() internal view returns (uint8 n) {
        uint32[6] memory c = table.chips();
        for (uint8 i = 0; i < 6; i++) if (c[i] > 0) n++;
    }

    function _allInHand() internal {
        // Preflop: the first actor shoves, everybody else is forced to call all-in (a raise above
        // the shover's stack is capped to a call by the rules). One action per seat, all-in.
        table.act(RAISE, SIZE_ALL_IN, REQ, RESP, SIG);
        uint256 guard;
        while (table.inProgress() && table.liveActor() != 255 && guard++ < 10) {
            table.act(CALL, SIZE_NONE, REQ, RESP, SIG);
        }
        if (table.inProgress()) table.showdown();
        require(!table.inProgress(), "all-in hand did not resolve");
    }

    function _normaliseToOneSurvivor() internal {
        // The hand-count gate (`handCount < HANDS && alive > 1`) is not what these tests are about:
        // zero five stacks so the table is settleable on hand count, exactly the arrangement
        // `tests/contracts/ContractV2.t.sol::test_escape_does_not_brick_settle` uses.
        for (uint8 i = 1; i < 6; i++) table.forceChips(i, 0);
    }

    // =============================================================== FINDING 1
    /// @dev INVARIANT VIOLATED (ADR-0004 law 1): "something anyone can call can always reach a
    ///      terminal, funds-releasing state". A mid-game escape refunds the six players but leaves
    ///      the table at hand 2 of 45 with chips in more than one stack; `settle()` then reverts
    ///      `ErrNothingToSettle` for ever, `settledAt == 0`, and `ReceiptVerifier.withdrawBond`
    ///      reverts `TableNotSettled` for ever. Value at risk: the whole bond (0.006 ETH here,
    ///      i.e. one entry fee per seat converted at the deploy price), held by ReceiptVerifier
    ///      with no sweep. The new `escrowLive` branch in `settle` is never evaluated.
    function test_BUG_escapeMidGameLeavesTheBondLocked() public {
        _sealAndStart();
        _foldHandOut();
        _nextHand();
        _foldHandOut();
        _anchorCurrent();
        assertGt(_alive(), 1, "two hands played, chips are spread over several seats");

        vm.warp(block.timestamp + ESCAPE_DELAY);
        vault.escape(address(table));
        assertEq(_state(), Constants.ESCROW_ESCAPED, "the escrow is gone (players refunded)");

        try table.settle() {} catch (bytes memory err) {
            emit log_named_bytes("settle() reverted with", err);
        }
        assertGt(
            table.settledAt(),
            0,
            "INVARIANT: after an escape the bond must still be recoverable; settle() is bricked by ErrNothingToSettle so settledAt is 0 and withdrawBond reverts TableNotSettled for ever"
        );
    }

    /// @dev Characterises the damage of the finding above without failing: the players are whole,
    ///      the bond is not. This is the mechanism half of `test_BUG_escapeMidGameLeavesTheBondLocked`.
    function test_escapeMidGame_playersWhole_bondUnrecoverable() public {
        _sealAndStart();
        _foldHandOut();
        _nextHand();
        _foldHandOut();
        _anchorCurrent();

        vm.warp(block.timestamp + ESCAPE_DELAY);
        vault.escape(address(table));
        assertEq(_state(), Constants.ESCROW_ESCAPED, "escaped");

        for (uint8 i = 0; i < 6; i++) {
            assertEq(vault.creditOf(address(table), players[i]), ENTRY, "every payer is credited");
            vm.prank(players[i]);
            vault.withdraw();
            assertEq(token.balanceOf(players[i]), 1_000 * uint256(ENTRY), "every payer is made whole");
        }

        assertEq(table.settledAt(), 0, "the table never reached a terminal, timestamped state");
        assertEq(verifier.bond(), BOND, "the bond is still held by the referee");

        vm.warp(block.timestamp + 365 days);
        vm.prank(bondOwner);
        vm.expectRevert(ReceiptVerifier.TableNotSettled.selector);
        verifier.withdrawBond(BOND);

        vm.expectRevert(PromptTable.ErrNothingToSettle.selector);
        table.settle();
    }

    // =============================================================== FINDING 2
    /// @dev INVARIANT VIOLATED (CONTRACT-V2-SPEC B.10 / R-11): "An escrow that is already gone — a
    ///      permissionless escape during play — does not brick this call". `settle()` still requires
    ///      `bundleRef[h] != 0` for every hand, and only the operator may set it (`anchorHand`,
    ///      ErrNotOperator). When the operator is the party that vanished — the only reason
    ///      `escape` exists — the bundle can never be anchored, `settle` reverts
    ///      `ErrBundleNotAnchored(1)` for ever, and the bond is permanently locked even though the
    ///      hand-count gate is satisfied. Value at risk: the whole bond (0.006 ETH).
    function test_BUG_departedOperatorBundleRefLocksTheBond() public {
        _sealAndStart();
        _allInHand();
        _normaliseToOneSurvivor();
        assertTrue(table.receiptChainOf(1) != bytes32(0), "hand 1 is anchored by the contract itself");

        vm.warp(block.timestamp + ESCAPE_DELAY);
        vault.escape(address(table)); // the operator is gone; a stranger frees the players
        assertEq(_state(), Constants.ESCROW_ESCAPED, "escaped");

        try table.settle() {} catch (bytes memory err) {
            emit log_named_bytes("settle() reverted with", err);
        }
        assertGt(
            table.settledAt(),
            0,
            "INVARIANT: the departed operator's bundleRef must not be the last lock on the bond; settle() reverts ErrBundleNotAnchored(1) and no other address may call anchorHand"
        );
    }

    /// @dev Control for FINDING 2: with the operator present, one anchor is all it takes and the
    ///      bond walks out after the referee's window. This is the half of B.10 that works.
    function test_escape_then_settle_then_bond_withdraw_when_settleable() public {
        _sealAndStart();
        _allInHand();
        _normaliseToOneSurvivor();
        _anchorCurrent();
        assertEq(_alive() <= 1, true, "settleable on hand count");

        vm.warp(block.timestamp + ESCAPE_DELAY);
        vault.escape(address(table));
        assertEq(_state(), Constants.ESCROW_ESCAPED, "escaped");

        vm.expectEmit(true, false, false, true, address(table));
        emit PromptTable.SettledWithoutPayout(1);
        table.settle();
        assertEq(uint8(table.state()), uint8(PromptTable.State.Finished), "settlement lands");
        assertGt(table.settledAt(), 0, "a timestamp is recorded");

        uint256 before = bondOwner.balance;
        vm.warp(block.timestamp + DISPUTE_WINDOW + 1);
        vm.prank(bondOwner);
        verifier.withdrawBond(BOND);
        assertEq(bondOwner.balance, before + BOND, "the bond comes back to its owner");
        assertEq(verifier.bond(), 0, "and the referee holds nothing");

        // And nobody else can take it, before or after.
        vm.prank(makeAddr("thief"));
        vm.expectRevert(ReceiptVerifier.NotOwner.selector);
        verifier.withdrawBond(0);
    }

    // =============================================================== area 3
    /// @dev B.9: an unanchored bundle is a named revert, and it names the hand.
    function test_settle_without_bundle_ref_reverts_named() public {
        _sealAndStart();
        _allInHand();
        _normaliseToOneSurvivor();

        vm.expectRevert(abi.encodeWithSelector(PromptTable.ErrBundleNotAnchored.selector, uint16(1)));
        table.settle();

        _anchorCurrent();
        table.settle();
        assertEq(uint8(table.state()), uint8(PromptTable.State.Finished), "anchored: settlement lands");
    }

    /// @dev Area 3, second half: no other door reaches a settled state with a zero chain. A hand
    ///      that ends by folding around preflop, and one that ends only by timeouts, both anchor a
    ///      non-zero root, and both settle after one bundle reference.
    function test_hand_endings_always_anchor_a_nonzero_chain() public {
        _sealAndStart();
        _foldHandOut();
        assertTrue(table.receiptChainOf(1) != bytes32(0), "fold-around preflop leaves a leaf");
        _nextHand();
        assertEq(uint256(table.liveDeadline()), block.timestamp + uint256(TURN), "hand 2's clock is armed");

        // Timeout-only hand: every action is a permissionless `actTimeout` one second after the
        // deadline. No operator transaction is involved in the record.
        // NB: the clock is carried in a local — `vm.warp(block.timestamp + ...)` inside a loop
        // reads a stale `block.timestamp` under this project's via-IR profile, which is a harness
        // artefact, not a contract behaviour.
        uint256 clock = block.timestamp;
        uint256 guard;
        while (table.inProgress() && guard++ < 60) {
            if (table.liveActor() == 255) {
                if (table.liveStreet() < 3) table.advanceStreet();
                else table.showdown();
                continue;
            }
            clock += uint256(TURN) + 1;
            vm.warp(clock);
            table.actTimeout();
        }
        assertFalse(table.inProgress(), "timeouts alone finish a hand");
        assertTrue(table.receiptChainOf(2) != bytes32(0), "a timeout is a leaf too");

        _anchorCurrent();
        _normaliseToOneSurvivor();
        table.settle();
        assertEq(uint8(table.state()), uint8(PromptTable.State.Finished), "and it settles");
    }

    /// @dev After `settle` the vault's only door is `confiscate` (proven fraud): escape is closed,
    ///      release is closed once confiscated, and each payer is credited exactly once.
    function test_after_settle_escape_is_closed_and_confiscate_refunds_once() public {
        _sealAndStart();
        _allInHand();
        _normaliseToOneSurvivor();
        _anchorCurrent();
        table.settle();
        assertEq(_state(), Constants.ESCROW_SETTLED, "the payout is recorded, not paid");

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.escape(address(table));

        vm.prank(address(table));
        vault.confiscate(address(table));
        assertEq(_state(), Constants.ESCROW_CONFISCATED, "a proven fraud refunds the payers");
        assertEq(vault.escrowOf(address(table)).total, 0, "the escrow is empty");

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));

        for (uint8 i = 0; i < 6; i++) {
            vm.prank(players[i]);
            vault.withdraw();
            assertEq(token.balanceOf(players[i]), 1_000 * uint256(ENTRY), "refunded once, in full");
            vm.prank(players[i]);
            vm.expectRevert(PromptVault.NothingToWithdraw.selector);
            vault.withdraw();
        }
    }

    /// @dev A sealed table with no hand played has no settleable hand count: the gate is the
    ///      hand-count rule, not the anchor rule.
    function test_no_hands_played_cannot_settle() public {
        _sealAndStart();
        // No hand has ended but hand 1 is live; settle refuses for the in-play hand first.
        vm.expectRevert(PromptTable.ErrHandInPlay.selector);
        table.settle();

        _foldHandOut();
        vm.expectRevert(PromptTable.ErrNothingToSettle.selector);
        table.settle();
    }

    /// @dev B.9: the bundle reference is the operator's, once, for an ended hand only. These are
    ///      the guards that make `settle`'s anchor gate an operator gate.
    function test_anchorHand_guards() public {
        _sealAndStart();
        vm.expectRevert(PromptTable.ErrHandInPlay.selector);
        table.anchorHand(1, keccak256("early"));

        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        table.anchorHand(0, keccak256("zero"));

        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        table.anchorHand(2, keccak256("future"));

        vm.prank(makeAddr("stranger"));
        vm.expectRevert(PromptTable.ErrNotOperator.selector);
        table.anchorHand(1, keccak256("stranger"));

        _foldHandOut();
        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        table.anchorHand(1, bytes32(0));

        _anchorCurrent();
        vm.expectRevert(PromptTable.ErrBadBundleRef.selector);
        table.anchorHand(1, keccak256("again"));
    }

    // =============================================================== area 4
    /// @dev A table that never fills: registration closes, anyone cancels, every payer is refunded
    ///      with no delay.
    function test_abandoned_before_fill_refunds_via_cancel() public {
        _deployStack();
        for (uint8 i = 0; i < 3; i++) {
            vm.prank(players[i]);
            table.register(_commit(i), "d3-fp");
        }
        vm.warp(block.timestamp + 3601);
        table.cancel();
        for (uint8 i = 0; i < 3; i++) {
            vm.prank(players[i]);
            vault.withdraw();
            assertEq(token.balanceOf(players[i]), 1_000 * uint256(ENTRY), "refunded in full");
        }
    }

    /// @dev A table that fills but never seals (one seat silent): `cancel` refuses (seatCount == 6),
    ///      so the permissionless vault escape is the only door — and it opens after ESCAPE_DELAY.
    function test_abandoned_before_reveal_refunds_via_escape() public {
        _deployStack();
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(players[i]);
            table.register(_commit(i), "d3-fp");
        }
        vm.warp(block.timestamp + ESCAPE_DELAY);
        vault.escape(address(table));
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(players[i]);
            vault.withdraw();
            assertEq(token.balanceOf(players[i]), 1_000 * uint256(ENTRY), "refunded in full");
        }
    }

    /// @dev The escape window is `openedAt + ESCAPE_DELAY`, inclusive (`<` reverts).
    function test_escape_window_boundary_is_inclusive() public {
        _sealAndStart();
        uint256 opened = uint256(table.OPENED_AT());
        vm.warp(opened + ESCAPE_DELAY - 1);
        vm.expectRevert(PromptVault.NotYet.selector);
        vault.escape(address(table));

        vm.warp(opened + ESCAPE_DELAY);
        vault.escape(address(table));
        assertEq(_state(), Constants.ESCROW_ESCAPED, "exactly at the boundary the refund opens");
    }

    /// @dev Escape twice, refund twice, release after escape, confiscate after escape: every
    ///      duplicate is a named revert, and the payer list is credited exactly once.
    function test_escape_and_refund_are_one_shot() public {
        _sealAndStart();
        _foldHandOut();
        _anchorCurrent();
        vm.warp(block.timestamp + ESCAPE_DELAY);

        vault.escape(address(table));
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.escape(address(table));

        vm.prank(address(table));
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.refund(address(table));

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));

        vm.prank(address(table));
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.confiscate(address(table));

        for (uint8 i = 0; i < 6; i++) {
            assertEq(vault.creditOf(address(table), players[i]), ENTRY, "credited once, exactly the fee");
        }
    }
}
