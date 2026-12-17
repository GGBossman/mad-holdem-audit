// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {PromptVault} from "../../../contracts/PromptVault.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {Aud1Base} from "./Aud1Base.sol";

/// @dev The smallest table the vault talks to: it opens from its constructor, pulls, names a
///      payee, and closes. No game rules — the vault's state machine is what is under test.
contract VaultActor {
    PromptVault public immutable vault;

    constructor(PromptVault v, uint96 entryFee, uint8 seats) {
        vault = v;
        v.open(address(this), entryFee, seats);
    }

    function deposit(address payer) external {
        vault.deposit(payer);
    }

    function settleOne(address payee) external {
        address[] memory w = new address[](1);
        w[0] = payee;
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        vault.settle(w, b);
    }

    function settleSplit(address[3] memory payees, uint16[3] memory bps) external {
        address[] memory w = new address[](3);
        uint16[] memory b = new uint16[](3);
        for (uint256 i; i < 3; i++) {
            w[i] = payees[i];
            b[i] = bps[i];
        }
        vault.settle(w, b);
    }

    function confiscate() external {
        vault.confiscate(address(this));
    }

    function refund() external {
        vault.refund(address(this));
    }
}

/// @notice AUD-1 lens: the vault's five terminal verbs, walked in the orders that could pay twice.
contract Money1VaultPaths is Aud1Base {
    VaultActor internal table;

    function setUp() public {
        _baseSetUp();
        table = new VaultActor(vault, ENTRY, 6);
        for (uint8 i; i < 6; i++) {
            token.mint(seat[i], 100_000e6);
            vm.startPrank(seat[i]);
            token.approve(address(vault), type(uint256).max);
            vault.authorizeTable(address(table), ENTRY);
            vm.stopPrank();
        }
    }

    function _depositSix() internal {
        for (uint8 i; i < 6; i++) {
            table.deposit(seat[i]);
        }
    }

    function _drainSix() internal {
        for (uint8 i; i < 6; i++) {
            vm.prank(seat[i]);
            vault.withdraw();
        }
    }

    // ---------------------------------------------------- (a) escape → settle → confiscate

    /// @notice The exact order in the brief: `escape()` refunds the payers mid-game, `settle()`
    ///         tries to name a payee, `confiscate()` tries the settled branch. Every step after the
    ///         escape must be closed by the same flag that paid the refund.
    function test_escape_then_settle_then_confiscate_pays_each_payer_once() public {
        _depositSix();
        assertEq(vault.state(address(table)), 0, "escrow open");

        vm.warp(T0 + ESCAPE);
        vm.prank(makeAddr("stranger"));
        vault.escape(address(table)); // permissionless, 24h after open
        assertEq(vault.state(address(table)), 4, "escaped");

        // 1. settle() cannot name a payee against an escaped escrow.
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.settleOne(operatorAddr);

        // 2. confiscate() cannot take the pre-settlement branch a second time.
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.confiscate();

        // 3. refund() cannot refund again either.
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.refund();

        // 4. Every payer was credited exactly one entry fee, once.
        for (uint8 i; i < 6; i++) {
            assertEq(vault.creditOf(address(table), seat[i]), ENTRY, "one credit per seat");
        }
        assertEq(_sumPayerCredits(address(table)), 6 * uint256(ENTRY), "no credit was doubled");
        assertEq(token.balanceOf(address(vault)), 6 * uint256(ENTRY), "the vault holds exactly the gross");

        _drainSix();
        assertEq(token.balanceOf(address(vault)), 0, "the escrow drains exactly once");
        assertEq(token.balanceOf(seat[0]), 100_000e6, "payer restored to its pre-game balance");
    }

    /// @notice The other half of the same order: confiscate first, then the settle and refund
    ///         doors must be shut as well.
    function test_confiscate_before_settle_then_settle_escape_refund_revert() public {
        _depositSix();
        table.confiscate(); // the pre-settlement branch: refund + mark escaped

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.settleOne(operatorAddr);

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.escape(address(table));

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.refund();

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.confiscate();

        assertEq(_sumPayerCredits(address(table)), 6 * uint256(ENTRY));
    }

    /// @notice The post-settlement branch: confiscate refunds the payers and kills release.
    function test_confiscate_after_settle_then_release_reverts() public {
        _depositSix();
        table.settleOne(operatorAddr);
        assertEq(vault.state(address(table)), 1, "settled");

        table.confiscate();
        assertEq(vault.state(address(table)), 3, "confiscated");

        finality.setFinalizable(true);
        vm.warp(T0 + FRAUD + 1);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));

        for (uint8 i; i < 6; i++) {
            assertEq(vault.creditOf(address(table), seat[i]), ENTRY);
        }
        assertEq(vault.creditOf(address(table), treasury), 0, "the fee never reaches the treasury");
    }

    function test_settle_without_finality_cannot_be_released() public {
        _depositSix();
        table.settleOne(operatorAddr);
        vm.warp(T0 + FRAUD + 1);
        vm.expectRevert(PromptVault.NotFinal.selector);
        vault.release(address(table)); // the judge still says no
    }

    // ------------------------------------------------------------- terminal verbs twice

    function test_release_twice_reverts() public {
        _depositSix();
        table.settleOne(operatorAddr);
        finality.setFinalizable(true);
        vm.warp(T0 + FRAUD + 1);
        vault.release(address(table));
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));
    }

    function test_settle_twice_reverts() public {
        _depositSix();
        table.settleOne(operatorAddr);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.settleOne(operatorAddr);
    }

    function test_escape_after_settle_reverts() public {
        _depositSix();
        table.settleOne(operatorAddr);
        vm.warp(T0 + ESCAPE + 1);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.escape(address(table));
    }

    function test_withdraw_without_a_credit_reverts() public {
        vm.prank(makeAddr("nobody"));
        vm.expectRevert(PromptVault.NothingToWithdraw.selector);
        vault.withdraw();
    }

    // -------------------------------------------------------------- conservation equality

    /// @notice The conservation equality, stated as a number: credits + uncredited balance +
    ///         paid out == gross taken in. Before any withdrawal the uncredited remainder is zero
    ///         and the vault holds the whole gross.
    function test_conservation_on_escape() public {
        _depositSix();
        uint256 gross = 6 * uint256(ENTRY);
        assertEq(token.balanceOf(address(vault)), gross, "gross taken in");

        vm.warp(T0 + ESCAPE);
        vault.escape(address(table));

        uint256 credits = _sumPayerCredits(address(table));
        uint256 balance = token.balanceOf(address(vault));
        assertLe(credits, balance, "I1: every credit is backed");
        assertEq(credits + (balance - credits) + 0, gross, "credits + uncredited == gross (nothing paid yet)");
        assertEq(credits, gross, "every unit is credited");
        assertEq(balance, gross, "and still held until withdrawn");

        _drainSix();
        assertEq(token.balanceOf(address(vault)) + gross, gross, "I2: balance + paid out == gross");
    }

    /// @notice The same equality through release: the operator's net plus the treasury's fee is the
    ///         gross, to the unit.
    function test_conservation_on_release() public {
        _depositSix();
        uint256 gross = 6 * uint256(ENTRY);
        table.settleOne(operatorAddr);
        finality.setFinalizable(true);
        vm.warp(T0 + FRAUD + 1);
        vault.release(address(table));

        uint256 fee = gross * FEE_BPS / 10_000; // 300_000
        uint256 net = gross - fee; // 5_700_000
        assertEq(vault.creditOf(address(table), operatorAddr), net, "operator net");
        assertEq(vault.creditOf(address(table), treasury), fee, "treasury fee");
        assertEq(vault.creditOf(address(table), operatorAddr) + vault.creditOf(address(table), treasury), gross);

        vm.prank(treasury);
        vault.withdraw();
        vm.prank(operatorAddr);
        vault.withdraw();
        assertEq(token.balanceOf(address(vault)), 0, "the vault holds nothing after both pulls");
        assertEq(token.balanceOf(treasury) + token.balanceOf(operatorAddr), gross, "gross paid out once");
    }

    function test_conservation_on_confiscate_after_settle() public {
        _depositSix();
        uint256 gross = 6 * uint256(ENTRY);
        table.settleOne(operatorAddr);
        table.confiscate();

        uint256 credits = _sumPayerCredits(address(table));
        uint256 balance = token.balanceOf(address(vault));
        assertLe(credits, balance, "I1: claims are backed");
        assertEq(credits + (balance - credits) + 0, gross, "credits + uncredited == gross (nothing paid yet)");
        assertEq(credits, gross, "refunded in full");
        assertEq(balance, gross, "the vault still holds the gross");
        assertEq(vault.creditOf(address(table), operatorAddr), 0, "the named payee gets nothing");
    }

    /// @notice A three-way split under release: floors plus the treasury's dust equal the net.
    function test_conservation_three_way_split() public {
        _depositSix();
        address a = makeAddr("w-a");
        address b = makeAddr("w-b");
        address c = makeAddr("w-c");
        table.settleSplit([a, b, c], [5000, 3000, 2000]);
        finality.setFinalizable(true);
        vm.warp(T0 + FRAUD + 1);
        vault.release(address(table));

        uint256 fee = 6 * uint256(ENTRY) * FEE_BPS / 10_000;
        uint256 net = 6 * uint256(ENTRY) - fee;
        uint256 credited = vault.creditOf(address(table), a) + vault.creditOf(address(table), b)
            + vault.creditOf(address(table), c);
        assertLe(credited, net, "floors never exceed the net");
        assertEq(vault.creditOf(address(table), treasury), fee + (net - credited), "fee + dust");
    }
}

/// @notice The table-level half of (a) and (b): what `settle()` does when the escrow is already
///         gone, and whether the branch that exists for that case is reachable without staging.
contract Money1bTableSettle is Aud1Base {
    function setUp() public {
        _baseSetUp();
    }

    /// @notice (b) — the "escrow is already gone" branch is evaluated at PromptTable.sol:594,
    ///         BEFORE the hands-still-stand gate at :603. Reached here with zero stack surgery:
    ///         six live stacks, handCount 0, and a permissionless escape.
    function test_escaped_escrow_lets_settle_finish_without_a_payout() public {
        PromptTable t = _deployTable(3600, ENTRY, BOND);
        _seatAndRegister(t, ENTRY);
        _revealAndSeal(t);
        assertEq(uint8(t.state()), 1, "sealed");

        vm.warp(T0 + ESCAPE + 1);
        vault.escape(address(t));
        assertEq(uint8(vault.state(address(t))), 4, "escaped");

        // Six stacks alive and 0 of 45 hands played: the gate at :603 would fire if escrowLive.
        vm.expectEmit(true, false, false, true, address(t));
        emit PromptTable.SettledWithoutPayout(0);
        t.settle();

        assertEq(uint8(t.state()), 3, "finished");
        assertNotEq(t.settledAt(), 0, "the bond clock has a start");
        for (uint8 i; i < 6; i++) {
            assertEq(vault.creditOf(address(t), seat[i]), ENTRY, "refunded once");
        }
        assertEq(token.balanceOf(address(vault)), 6 * uint256(ENTRY), "the refund is a credit, not a transfer");
    }

    /// @notice Control: with the escrow live, the same state (sealed, 0 hands, 6 alive stacks)
    ///         still refuses to settle. The escape is what makes the branch reachable, not a
    ///         changed game state.
    function test_live_escrow_still_gates_settle_on_the_hands() public {
        PromptTable t = _deployTable(3600, ENTRY, BOND);
        _seatAndRegister(t, ENTRY);
        _revealAndSeal(t);

        vm.expectRevert(PromptTable.ErrNothingToSettle.selector);
        t.settle();
    }

    /// @notice A referee that confirms fraud after an escape must not refund a second time; the
    ///         bond-side report is swallowed by `_forfeit`'s low-level call, so this asserts the
    ///         table's own path reverts rather than paying twice.
    function test_referee_onfraud_after_escape_cannot_refund_again() public {
        PromptTable t = _deployTable(3600, ENTRY, BOND);
        _seatAndRegister(t, ENTRY);
        _revealAndSeal(t);
        vm.warp(T0 + ESCAPE + 1);
        vault.escape(address(t));

        vm.prank(address(bondStub)); // the table's REFEREE
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        t.onFraud();

        assertEq(_sumPayerCredits(address(t)), 6 * uint256(ENTRY), "still exactly one refund each");
    }

    /// @notice D3-02 re-derived on this tree: the departed-operator case is not a permanent strand.
    ///         `settleAbandoned` (PromptTable.sol:646-660) is permissionless, waits ABANDON_WINDOW
    ///         (10 days) from the last `anchorHand`/`seal`, and calls `VAULT.refund`, which credits
    ///         every payer. The bond's clock starts at the same `settledAt`.
    function test_departed_operator_escrow_is_recoverable_after_the_abandon_window() public {
        PromptTable t = _deployTable(3600, ENTRY, BOND);
        _seatAndRegister(t, ENTRY);
        _revealAndSeal(t);

        vm.warp(T0 + 10 days + 1);
        vm.prank(makeAddr("anyone")); // permissionless
        t.settleAbandoned();

        assertEq(uint8(t.state()), 3, "finished");
        assertGt(t.settledAt(), 0, "the bond clock starts here");
        for (uint8 i; i < 6; i++) {
            assertEq(vault.creditOf(address(t), seat[i]), ENTRY, "every payer refunded");
        }
    }

    /// @notice **AUD1-01** — the escape clock starts at `open` (PromptVault.sol:120) and is
    ///         checked against `_openedAt` (:288), not against `seal`. `MIN_ESCAPE_DELAY` is 24h
    ///         (:27) and the worst-case game is 554 turns x 90s = 13.85h, so any registration
    ///         window longer than ~10.1h lets `escape()` refund a live hand. The constructor
    ///         comment at :98-99 claims the opposite invariant.
    function test_BUG_escape_is_available_mid_hand_when_registration_runs_long() public {
        PromptTable t = _deployTable(24 hours, ENTRY, BOND); // a legal deploy: no upper bound on REG
        _seatAndRegister(t, ENTRY);

        vm.warp(T0 + 24 hours - 60); // seal one minute before the escape clock matures
        _revealAndSeal(t);
        t.startHand();
        assertTrue(t.inProgress(), "a hand is live");

        vm.warp(T0 + 24 hours);
        bool escaped;
        try vault.escape(address(t)) {
            escaped = true;
        } catch {
            escaped = false;
        }
        if (escaped) {
            // The consequence, recorded before the property assertion fails: the live hand's
            // escrow is already refunded and the game has nothing left to settle.
            assertEq(vault.state(address(t)), 4, "escrow escaped one minute into a live hand");
            assertEq(_sumPayerCredits(address(t)), 6 * uint256(ENTRY), "every payer refunded mid-hand");
        }
        assertFalse(escaped, "AUD1-01: escape() must not be callable while a hand is live");
    }
}
