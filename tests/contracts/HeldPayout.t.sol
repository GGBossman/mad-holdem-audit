// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test, Vm} from "forge-std/Test.sol";
import {PromptVault} from "../../contracts/PromptVault.sol";
import {Constants} from "../../contracts/interfaces/Types.sol";
import {MockERC20} from "../../contracts/mocks/MockERC20.sol";
import {MockFinalityJudge} from "../../contracts/mocks/MockFinalityJudge.sol";

/// @dev Stands in for a table: opens the vault from its constructor, and is the only address the
///      vault will let settle or confiscate its own escrow.
contract PayoutTable {
    PromptVault public immutable VAULT;

    constructor(PromptVault vault_, uint96 entryFee) {
        VAULT = vault_;
        vault_.open(address(this), entryFee, 6);
    }

    function deposit(address payer) external {
        VAULT.deposit(payer);
    }

    function settleOperator(address operator) external {
        address[] memory w = new address[](1);
        w[0] = operator;
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        VAULT.settle(w, b);
    }

    function confiscate() external {
        VAULT.confiscate(address(this));
    }
}

/// @notice D-13 held as properties: settlement records a payout but moves nothing; a permissionless
///         release moves it only after FRAUD_WINDOW; the table may confiscate inside the window and
///         refund the payers instead; every other ordering reverts EscrowClosed.
contract HeldPayoutTest is Test {
    uint96 constant FEE_BPS = 500;
    uint96 constant ENTRY = 1001;
    uint64 constant ESCAPE = 24 hours;
    uint64 constant FRAUD = 1 hours;
    uint64 constant T0 = 1_700_000_000;

    MockERC20 token;
    PromptVault vault;
    MockFinalityJudge finality;
    PayoutTable table;
    address treasury;
    address operator;
    address[6] payers;

    function setUp() public {
        vm.warp(T0);
        token = new MockERC20("Mock USD", "mUSD", 18);
        treasury = makeAddr("treasury");
        operator = makeAddr("operator");
        finality = new MockFinalityJudge();
        vault = new PromptVault(address(token), treasury, address(finality), FEE_BPS, ESCAPE, FRAUD);
        table = new PayoutTable(vault, ENTRY);

        for (uint256 i; i < 6; ++i) {
            payers[i] = makeAddr(string.concat("payer", vm.toString(i)));
            token.mint(payers[i], 100_000 ether);
            vm.prank(payers[i]);
            token.approve(address(vault), type(uint256).max);
            vm.prank(payers[i]);
            vault.authorizeTable(address(table), ENTRY);
        }
        // gross 6006, fee 300, net 5706.
        for (uint256 i; i < 6; ++i) {
            table.deposit(payers[i]);
        }
    }

    // ------------------------------------------------------- 1. settle is a promise

    function test_settle_credits_nothing() public {
        table.settleOperator(operator);

        assertTrue(vault.escrowOf(address(table)).settled);
        assertEq(vault.creditOf(address(table), operator), 0, "settlement credits nothing");
        assertEq(vault.creditOf(address(table), treasury), 0, "not even the fee");
        assertEq(token.balanceOf(address(vault)), 6006, "the escrow is still in the vault");

        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), 0);
        }
    }

    // --------------------------------------------------- 2. release after the window

    function test_release_before_the_window_reverts_not_yet() public {
        table.settleOperator(operator);
        uint64 settledAt = vault.escrowOf(address(table)).settledAt;

        vm.warp(uint256(settledAt) + FRAUD - 1);
        vm.expectRevert(PromptVault.NotYet.selector);
        vault.release(address(table));

        assertEq(vault.creditOf(address(table), operator), 0);
    }

    function test_release_at_the_window_credits_operator_and_treasury() public {
        table.settleOperator(operator);
        uint64 settledAt = vault.escrowOf(address(table)).settledAt;

        vm.warp(uint256(settledAt) + FRAUD);
        vault.release(address(table));

        assertEq(vault.creditOf(address(table), operator), 5706, "the full gross less the 300 fee");
        assertEq(vault.creditOf(address(table), treasury), 300, "the protocol fee");
        assertEq(token.balanceOf(address(vault)), 6006, "credits are pull payments");
        assertTrue(vault.escrowOf(address(table)).released);

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));
    }

    // -------------------------------------------------- 3. confiscation inside the window

    function test_confiscate_refunds_every_payer_and_blocks_release() public {
        table.settleOperator(operator);

        table.confiscate();

        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), ENTRY, "payer made whole");
        }
        assertEq(vault.creditOf(address(table), operator), 0, "the operator gets nothing");
        assertEq(vault.creditOf(address(table), treasury), 0, "and neither does the treasury");
        assertEq(vault.escrowOf(address(table)).total, 0, "the escrow is empty");
        assertTrue(vault.escrowOf(address(table)).confiscated);

        uint256 before = token.balanceOf(payers[2]);
        vm.prank(payers[2]);
        vault.withdraw();
        assertEq(token.balanceOf(payers[2]), before + ENTRY);

        vm.warp(T0 + FRAUD);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));
    }

    function test_confiscate_twice_reverts() public {
        table.settleOperator(operator);
        table.confiscate();

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.confiscate();
    }

    /// A fraud proven BEFORE settlement has no payout to undo, but the entry fees are still the
    /// cheater's money: confiscate refunds every payer and closes the escrow as CONFISCATED
    /// (ADR-0011). It must not be labelled an escape — `Escaped` tells every reader (and the
    /// indexer) that the operator walked away with the fees, which is the opposite of a proven
    /// F2–F4 on an operator that was still playing.
    function test_confiscate_before_settlement_refunds_the_payers() public {
        vm.recordLogs();
        table.confiscate(); // never settled
        Vm.Log[] memory logs = vm.getRecordedLogs();

        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), ENTRY, "payer made whole");
        }
        assertEq(vault.escrowOf(address(table)).total, 0, "the escrow is empty");
        assertTrue(vault.escrowOf(address(table)).confiscated, "closed as a confiscation");
        assertFalse(vault.escrowOf(address(table)).escaped, "a proven fraud is not an operator escape");
        assertFalse(vault.escrowOf(address(table)).settled);
        assertEq(
            vault.state(address(table)),
            Constants.ESCROW_CONFISCATED,
            "the escrow reports the confiscated state, not the escaped one"
        );

        // The label itself: one Confiscated(table, refunded), and no Escaped at all.
        bytes32 escapedTopic = keccak256("Escaped(address,uint96)");
        bytes32 confiscatedTopic = keccak256("Confiscated(address,uint96)");
        bool sawConfiscated;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter != address(vault)) continue;
            assertTrue(logs[i].topics[0] != escapedTopic, "a proven fraud must not emit Escaped");
            if (logs[i].topics[0] == confiscatedTopic) sawConfiscated = true;
        }
        assertTrue(sawConfiscated, "the refund is recorded as a confiscation");

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.confiscate();

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.release(address(table));

        // The refund is complete: neither remaining refund door may pay the payers a second time.
        vm.warp(T0 + ESCAPE);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.escape(address(table));

        vm.prank(address(table));
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.refund(address(table));

        assertEq(vault.creditOf(address(table), payers[0]), ENTRY, "exactly one refund per payer");
    }

    // ------------------------------------------------------ 4. too late to confiscate

    function test_confiscate_after_release_reverts() public {
        table.settleOperator(operator);
        vm.warp(T0 + FRAUD);
        vault.release(address(table));

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.confiscate();
    }

    // --------------------------------------------------------- 5. table-only power

    function test_a_non_table_caller_cannot_confiscate() public {
        table.settleOperator(operator);

        vm.prank(makeAddr("stranger"));
        vm.expectRevert(PromptVault.NotTable.selector);
        vault.confiscate(address(table));

        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), 0, "nothing was refunded");
        }
    }

    // ------------------------------------------------------------ 6. free tables

    /// A free table escrows nothing, so the held-payout path has no money to hold: settle, release
    /// and the fee arithmetic all run on a zero gross without reverting or dividing by zero.
    function test_free_table_path_is_unaffected() public {
        PayoutTable free = new PayoutTable(vault, 0);

        assertEq(vault.escrowOf(address(free)).entryFee, 0);
        assertEq(vault.escrowOf(address(free)).total, 0);

        vm.expectRevert(PromptVault.BadFee.selector);
        free.deposit(payers[0]);

        free.settleOperator(operator);
        assertTrue(vault.escrowOf(address(free)).settled);

        vm.warp(T0 + FRAUD);
        vault.release(address(free));
        assertEq(vault.creditOf(address(free), operator), 0);
        assertEq(vault.creditOf(address(free), treasury), 0);
    }
}
