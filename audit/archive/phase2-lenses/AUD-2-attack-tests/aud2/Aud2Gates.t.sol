// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {console2} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {Aud2Base, Aud2Harness, Aud2Vault, Aud2Referee} from "./Aud2Base.sol";

/// @notice Lens 2, seed (c) and (e): a terminal gate that can never be satisfied, and the order of
///         `settle()`'s branches. The rule for every test here: the claimed branch must be reached
///         with the state a real game produces — no zeroed stacks, no hand-count nudges.
contract Aud2GatesTest is Aud2Base {
    receive() external payable {}

    // ------------------------------------------------------- (e) settle branch order

    /// @notice The B.10 branch with the state that matters: a real vault, a real `escape`, a real
    ///         `refund` of six payers, and SIX LIVE STACKS. `ContractV2.t.sol:319` zeroes five
    ///         stacks first, which makes `alive == 1` and lets the old (wrong) gate pass — that
    ///         test would pass on the pre-fix ordering too. This one would not.
    function test_settle_reaches_the_escaped_branch_with_six_live_stacks() public {
        uint64 t0 = uint64(block.timestamp);
        MockERC20 token = new MockERC20("USD", "USD", 18);
        Aud2Referee referee = new Aud2Referee();
        PromptVault vault = new PromptVault(
            address(token), address(0x7100), address(0xBEEF), 0, 24 hours, 7 days
        );
        Aud2Harness t = new Aud2Harness(
            address(token), address(vault), address(this), address(referee), 1e6, 0.001 ether, 90, 3600
        );

        for (uint8 i = 0; i < 6; i++) {
            token.mint(w[i], 1e6);
            vm.startPrank(w[i]);
            token.approve(address(vault), 1e6);
            vault.authorizeTable(address(t), 1e6);
            t.register(_commit(10_000 + i), "fp");
            vm.stopPrank();
        }
        _revealAll(t);
        _seal(t);

        t.startHand();
        _checkDown(t); // nobody folds: every seat still has chips afterwards
        t.anchorHand(1, keccak256("bundle-1"));

        uint256 alive;
        uint32[6] memory c = t.chips();
        for (uint8 i = 0; i < 6; i++) {
            if (c[i] > 0) alive++;
        }
        assertEq(alive, 6, "six live stacks: the old gate would revert ErrNothingToSettle");
        assertEq(_sumChips(t), TOTAL_CHIPS, "chips conserved through the hand");
        assertLt(t.handCount(), HANDS, "and the game is not over");

        // The players give up waiting: any stranger may escape after ESCAPE_DELAY.
        vm.warp(t0 + 24 hours + 1); // absolute: a read of block.timestamp after a call is cached
        vault.escape(address(t));
        assertEq(vault.state(address(t)), 4, "the escrow is gone");

        vm.expectEmit(true, false, false, true, address(t));
        emit PromptTable.SettledWithoutPayout(1);
        t.settle();

        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "settlement lands");
        assertGt(t.settledAt(), 0, "and records the timestamp the bond gate reads");
        (,, bool named) = vault.settlementOf(address(t));
        assertFalse(named, "no payout was named");
    }

    /// @notice Control: the reorder did not remove the gate. A live escrow and a game that is not
    ///         over still refuses to settle.
    function test_settle_still_refuses_an_unfinished_game_with_a_live_escrow() public {
        (Aud2Harness t, Aud2Vault v) = _paidTable(1e6, 0.001 ether, 90, 3600);
        _registerSealAndStart(t);
        _checkDown(t);
        t.anchorHand(1, keccak256("bundle-1"));

        assertEq(v.state(address(t)), 0, "escrow open");
        vm.expectRevert(PromptTable.ErrNothingToSettle.selector);
        t.settle();
    }

    /// @notice Control: the loop is not vacuous. Hand 1 resolved and un-anchored blocks settle at
    ///         hand 1; anchoring it releases the gate.
    function test_settle_requires_the_bundle_for_every_hand() public {
        (Aud2Harness t, Aud2Vault v) = _paidTable(1e6, 0.001 ether, 90, 3600);
        _registerSealAndStart(t);
        _checkDown(t);
        v.setState(4); // escaped: the game-over gate is not what we are testing

        vm.expectRevert(abi.encodeWithSelector(PromptTable.ErrBundleNotAnchored.selector, uint16(1)));
        t.settle();

        t.anchorHand(1, keccak256("bundle-1"));
        t.settle();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished));
    }

    // ------------------------------------------------------- (c) terminal gates

    /// @notice `settledAtTimestamp` has exactly two writers: `settle` and `settleAbandoned`. The
    ///         third terminal path, `cancel`, writes none — and `withdrawBond` refuses while
    ///         `settledAt() == 0`. A table that never fills therefore locks the operator's bond
    ///         for ever, and `cancel` is permissionless.
    function test_BUG_cancel_strands_the_bond_for_ever() public {
        Aud2Vault v = new Aud2Vault();

        // The verifier binds one table at construction, so the table's address is predicted.
        uint64 nonce = vm.getNonce(address(this));
        address predicted = vm.computeCreateAddress(address(this), nonce + 1); // one create for the verifier
        ReceiptVerifier ref = new ReceiptVerifier(predicted, address(0x7100), address(0x7EE), 0.006 ether, 7 days);
        Aud2Harness t = new Aud2Harness(
            address(0xdead), address(v), address(this), address(ref), 1e6, 0.006 ether, 90, 3600
        );
        assertEq(address(t), predicted, "the verifier referees this table");

        // The operator bonds the table before it fills (that is what `seal` needs and what a
        // client shows), then only five players register.
        ref.depositBond{value: 0.006 ether}();
        assertEq(ref.tableBondOf(address(t)), 0.006 ether);
        _registerN(t, 5);

        uint64 afterWindow = uint64(block.timestamp) + 3601;
        vm.warp(afterWindow);
        t.cancel(); // permissionless: any stranger can land this
        assertEq(uint8(t.state()), uint8(PromptTable.State.Cancelled));
        assertEq(t.settledAt(), 0, "cancel never writes the field the bond gate reads");

        // Long past both windows, the bond is still inside the referee.
        vm.warp(afterWindow + 30 days);
        assertEq(address(ref).balance, 0.006 ether, "the bond is still held");

        (bool ok, bytes memory ret) =
            address(ref).call(abi.encodeWithSignature("withdrawBond(uint256)", uint256(0.006 ether)));
        bytes4 sel;
        if (ret.length >= 4) {
            assembly {
                sel := mload(add(ret, 32))
            }
        }
        console2.log("withdrawBond succeeded:", ok);
        console2.logBytes4(sel);
        assertTrue(
            ok,
            "BUG: a cancelled table strands its ETH bond for ever - cancel() leaves settledAt == 0, "
            "so ReceiptVerifier.withdrawBond reverts TableNotSettled and nothing else can write it"
        );
    }

    /// @notice Aggravating variant of AUD1-01 (the escape clock is anchored at deploy, already on
    ///         the register). Because `REG_SECONDS` has no upper bound, a table can be escapable
    ///         before its registration window closes; `cancel()` then reverts from inside the vault
    ///         (`EscrowClosed`) and the table never reaches ANY terminal state — so not even the
    ///         Cancelled path that strands the bond is available.
    function test_escape_before_the_registration_window_closes_blocks_cancel() public {
        uint64 t0 = uint64(block.timestamp);
        MockERC20 token = new MockERC20("USD", "USD", 18);
        Aud2Referee referee = new Aud2Referee();
        PromptVault vault = new PromptVault(
            address(token), address(0x7100), address(0xBEEF), 0, 24 hours, 7 days
        );
        Aud2Harness t = new Aud2Harness(
            address(token), address(vault), address(this), address(referee), 1e6, 0.001 ether, 90, 48 hours
        );

        for (uint8 i = 0; i < 5; i++) {
            token.mint(w[i], 1e6);
            vm.startPrank(w[i]);
            token.approve(address(vault), 1e6);
            vault.authorizeTable(address(t), 1e6);
            t.register(_commit(10_000 + i), "fp");
            vm.stopPrank();
        }

        vm.warp(t0 + 24 hours + 1); // ESCAPE_DELAY is 24h; the registration window is 48h
        vault.escape(address(t));
        assertEq(vault.state(address(t)), 4, "the escrow is refunded inside the registration window");

        vm.warp(t0 + 48 hours + 1);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        t.cancel(); // refund() inside the vault refuses an already-escaped escrow
        assertEq(uint8(t.state()), uint8(PromptTable.State.Open), "the table never left Open");
    }

    /// @notice The paired positive: the OTHER terminal path does write the field, so the bond is
    ///         recoverable after an abandonment. This is what makes the cancel gap a gap and not a
    ///         design choice.
    function test_abandon_writes_the_field_the_bond_gate_reads() public {
        (Aud2Harness t, Aud2Vault v) = _paidTable(1e6, 0.001 ether, 90, 3600);
        _registerN(t, 6);
        _revealAll(t);
        _seal(t);
        t.startHand();
        t.act(CALL, NONE, REQ, RESP, SIG);

        uint64 abandonAt = uint64(block.timestamp) + 10 days + 1;
        vm.warp(abandonAt); // no prior warp in this test, so the read is fresh
        t.settleAbandoned();

        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished));
        assertGt(t.settledAt(), 0, "settleAbandoned writes settledAt: the bond can leave");
        assertEq(v.refundCalls(), 1, "and the payers were refunded");
    }

    /// @notice `settleAbandoned` closes the table but leaves the live hand open: `act`,
    ///         `actTimeout` and `showdown` only check `_h.inProgress`, which is still true. A
    ///         Finished, refunded table therefore still accepts moves and emits `HandEnded`.
    function test_BUG_abandoned_table_keeps_a_live_hand() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerSealAndStart(t);
        t.act(CALL, NONE, REQ, RESP, SIG);

        uint64 abandonAt = uint64(block.timestamp) + 10 days + 1;
        vm.warp(abandonAt); // no prior warp in this test, so the read is fresh
        t.settleAbandoned();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Finished), "the table is terminal");

        bool accepted;
        try t.actTimeout() {
            accepted = true;
        } catch {}

        console2.log("timeout accepted on a Finished table:", accepted);
        console2.log("turn after the abandon:", t.turnIndex());
        console2.log("actor after the abandon:", t.liveActor());

        assertFalse(t.inProgress(), "BUG: a terminal table still has a live hand and a live actor");
    }

    /// @notice `onFraud` is referee-only, and on a paid table it calls the vault's confiscate exactly
    ///         once. Anyone else — including the operator — is refused.
    function test_onFraud_is_referee_only_and_confiscates_once() public {
        (Aud2Harness t, Aud2Vault v) = _paidTable(1e6, 0.001 ether, 90, 3600);
        _registerSealAndStart(t);

        address referee = t.REFEREE();
        vm.expectRevert(PromptTable.ErrNotReferee.selector);
        t.onFraud(); // this test contract is the operator, not the referee

        vm.prank(referee);
        vm.expectEmit(false, false, false, false, address(t));
        emit PromptTable.FraudConfirmed();
        t.onFraud();
        assertEq(v.confiscateCalls(), 1, "the escrow was confiscated once");
    }

    /// @notice Control: `cancel` is only legal after the registration window and only for a table
    ///         that did not fill.
    function test_cancel_needs_the_window_and_a_short_table() public {
        (Aud2Harness t,) = _freeTable(90, 3600);
        _registerN(t, 5);

        vm.expectRevert(PromptTable.ErrRegistrationClosed.selector);
        t.cancel();

        vm.warp(10_000);
        t.cancel();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Cancelled));

        (Aud2Harness full,) = _freeTable(90, 3600);
        _registerN(full, 6);
        vm.warp(20_000); // absolute: OPENED_AT is 10_000, the window is 3600
        vm.expectRevert(PromptTable.ErrFull.selector);
        full.cancel();
    }
}
