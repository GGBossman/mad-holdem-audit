// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptVault} from "../../contracts/PromptVault.sol";
import {MockERC20} from "../../contracts/mocks/MockERC20.sol";
import {MockFinalityJudge} from "../../contracts/mocks/MockFinalityJudge.sol";

/// @dev Stands in for a table: opens the vault from its constructor so msg.sender == this.
contract VaultTableActor {
    PromptVault public immutable vault;

    constructor(PromptVault vault_, uint96 entryFee, uint8 seats) {
        vault = vault_;
        vault_.open(address(this), entryFee, seats);
    }

    function deposit(address payer) external {
        vault.deposit(payer);
    }

    function settle(address[] calldata winners, uint16[] calldata bps) external {
        vault.settle(winners, bps);
    }

    function refund() external {
        vault.refund(address(this));
    }
}

/// @dev Has no receive/fallback that succeeds: any ETH send or callback would revert.
contract HostileReceiver {
    function withdrawFrom(PromptVault vault) external {
        vault.withdraw();
    }

    fallback() external payable {
        revert("no callbacks");
    }

    receive() external payable {
        revert("no eth");
    }
}

contract VaultTest is Test {
    uint96 constant FEE_BPS = 500;
    uint96 constant ENTRY = 1001;
    uint64 constant ESCAPE = 24 hours;
    uint64 constant FRAUD = 1 hours;
    uint64 constant T0 = 1_700_000_000;

    MockERC20 token;
    PromptVault vault;
    MockFinalityJudge finality;
    address treasury;
    VaultTableActor table;
    address[6] payers;

    function setUp() public {
        vm.warp(T0);
        token = new MockERC20("Mock USD", "mUSD", 18);
        treasury = makeAddr("treasury");
        finality = new MockFinalityJudge();
        vault = new PromptVault(address(token), treasury, address(finality), FEE_BPS, ESCAPE, FRAUD);
        table = new VaultTableActor(vault, ENTRY, 6);

        for (uint256 i; i < 6; ++i) {
            payers[i] = makeAddr(string.concat("payer", vm.toString(i)));
            token.mint(payers[i], 100_000 ether);
            vm.prank(payers[i]);
            token.approve(address(vault), type(uint256).max);
            // PV-1: an allowance to the vault is not consent for a table; the payer names it.
            vm.prank(payers[i]);
            vault.authorizeTable(address(table), ENTRY);
        }
    }

    function _depositSix() internal {
        for (uint256 i; i < 6; ++i) {
            table.deposit(payers[i]);
        }
    }

    // ---------------------------------------------------------------- open

    function testOpenStoresEscrowAndEmits() public view {
        PromptVault.Escrow memory e = vault.escrowOf(address(table));
        assertEq(e.table, address(table));
        assertEq(e.entryFee, ENTRY);
        assertEq(e.seatsExpected, 6);
        assertEq(e.seatsPaid, 0);
        assertEq(e.total, 0);
        assertFalse(e.settled);
        assertFalse(e.escaped);
        assertEq(e.settledAt, 0);
        assertFalse(e.released);
        assertFalse(e.confiscated);
    }

    function testOpenRevertsWhenCallerIsNotTable() public {
        address fake = makeAddr("fakeTable");
        vm.expectRevert(PromptVault.NotTable.selector);
        vault.open(fake, 1, 6);
    }

    function testOpenSecondTimeReverts() public {
        vm.prank(address(table));
        vm.expectRevert(PromptVault.AlreadyOpen.selector);
        vault.open(address(table), ENTRY, 6);
    }

    function testOpenRevertsBadSeats() public {
        vm.expectRevert(PromptVault.BadSeats.selector);
        this.rawOpen(0);
        vm.expectRevert(PromptVault.BadSeats.selector);
        this.rawOpen(7);
    }

    /// @dev Helper so `open` is called with msg.sender == the table argument.
    function rawOpen(uint8 seats) external {
        vault.open(address(this), 10, seats);
    }

    // ------------------------------------------------------------- deposit

    function testDepositSixPayers() public {
        _depositSix();

        PromptVault.Escrow memory e = vault.escrowOf(address(table));
        assertEq(e.seatsPaid, 6);
        assertEq(e.total, ENTRY * 6);
        assertEq(token.balanceOf(address(vault)), ENTRY * 6);
        for (uint256 i; i < 6; ++i) {
            assertEq(token.balanceOf(payers[i]), 100_000 ether - ENTRY);
        }
    }

    function testDepositRevertsWhenFull() public {
        _depositSix();
        address late = makeAddr("late");
        token.mint(late, ENTRY);
        vm.prank(late);
        token.approve(address(vault), type(uint256).max);
        vm.prank(late);
        vault.authorizeTable(address(table), ENTRY);

        vm.expectRevert(PromptVault.BadSeats.selector);
        table.deposit(late);
    }

    function testDepositRevertsOnFreeTable() public {
        VaultTableActor freeTable = new VaultTableActor(vault, 0, 6);
        vm.expectRevert(PromptVault.BadFee.selector);
        freeTable.deposit(payers[0]);
    }

    function testDepositRevertsForNonTable() public {
        vm.prank(payers[0]);
        vm.expectRevert(PromptVault.NotTable.selector);
        vault.deposit(payers[0]);
    }

    // -------------------------------------------------------------- settle

    function testSettleSplitsFeeAndDistributesDust() public {
        _depositSix();

        address w1 = makeAddr("w1");
        address w2 = makeAddr("w2");
        address w3 = makeAddr("w3");
        address[] memory winners = new address[](3);
        winners[0] = w1;
        winners[1] = w2;
        winners[2] = w3;
        uint16[] memory bps = new uint16[](3);
        bps[0] = 6000;
        bps[1] = 3000;
        bps[2] = 1000;

        // gross 6006, fee 300, net 5706 -> 3423 + 1711 + 570, dust 2 to treasury.
        vm.expectEmit(true, false, false, true, address(vault));
        emit PromptVault.Settled(address(table), 6006, 300);
        table.settle(winners, bps);

        // Held: settlement records the payout and credits nothing (D-13).
        assertEq(vault.creditOf(address(table), w1), 0);
        assertEq(vault.creditOf(address(table), treasury), 0);
        assertEq(token.balanceOf(address(vault)), 6006, "the escrow is still in the vault");

        vm.warp(T0 + FRAUD);
        vm.expectEmit(true, false, false, true, address(vault));
        emit PromptVault.Released(address(table));
        vault.release(address(table));

        assertEq(vault.creditOf(address(table), w1), 3423);
        assertEq(vault.creditOf(address(table), w2), 1711);
        assertEq(vault.creditOf(address(table), w3), 570);
        assertEq(vault.creditOf(address(table), treasury), 302); // fee 300 + dust 2
        assertEq(
            vault.creditOf(address(table), w1) + vault.creditOf(address(table), w2)
                + vault.creditOf(address(table), w3) + vault.creditOf(address(table), treasury),
            6006
        );

        assertTrue(vault.escrowOf(address(table)).settled);
        assertTrue(vault.escrowOf(address(table)).released);
    }

    function testReleaseRevertsBeforeTheFraudWindow() public {
        _depositSix();
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;
        table.settle(winners, bps);

        vm.warp(T0 + FRAUD - 1);
        vm.expectRevert(PromptVault.NotYet.selector);
        vault.release(address(table));

        vm.warp(T0 + FRAUD);
        vault.release(address(table));
        assertEq(vault.creditOf(address(table), winners[0]), 5706, "gross less the 300 fee");
    }

    function testReleaseRevertsUnknownTable() public {
        vm.expectRevert(PromptVault.UnknownTable.selector);
        vault.release(makeAddr("nobody"));
    }

    /// CONTRACT-V2-SPEC C.13 / R-04: the local window and the referee's dispute window are
    /// independent clocks, so passing one is not enough. v1 released the operator's fee as soon as
    /// the vault's own window closed, which could be before a proven fraud could confiscate it.
    function test_release_waits_for_dispute_window() public {
        _depositSix();
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;
        table.settle(winners, bps);

        // The local window has passed but the referee still says a dispute is open.
        finality.setFinalizable(false);
        vm.warp(T0 + FRAUD);
        vm.expectRevert(PromptVault.NotFinal.selector);
        vault.release(address(table));
        assertEq(vault.creditOf(address(table), winners[0]), 0, "nothing moved");

        // The referee agrees: now the same call credits.
        finality.setFinalizable(true);
        vault.release(address(table));
        assertEq(vault.creditOf(address(table), winners[0]), 5706, "and only then does it pay");
    }

    /// The vault reads the real gate, not a remembered answer: a second release after a slash is
    /// still refused because `canFinalize` is still false.
    function test_release_refuses_after_the_referee_slashed() public {
        _depositSix();
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;
        table.settle(winners, bps);

        vm.warp(T0 + FRAUD + 1);
        finality.setFinalizable(false); // a proven fraud landed inside the window
        vm.expectRevert(PromptVault.NotFinal.selector);
        vault.release(address(table));
    }

    /// The escrow lifecycle is one byte a client can read (C.14).
    function testStateReportsTheLifecycle() public {
        assertEq(vault.state(address(table)), 0, "open");
        _depositSix();

        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;
        table.settle(winners, bps);
        assertEq(vault.state(address(table)), 1, "settled");

        vm.warp(T0 + FRAUD);
        vault.release(address(table));
        assertEq(vault.state(address(table)), 2, "released");

        vm.expectRevert(PromptVault.UnknownTable.selector);
        vault.state(makeAddr("nobody"));
    }

    function testSettleRevertsDoubleSettle() public {
        _depositSix();
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;

        table.settle(winners, bps);

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.settle(winners, bps);
    }

    function testSettleRevertsBadBps() public {
        _depositSix();
        address[] memory winners = new address[](2);
        winners[0] = makeAddr("w1");
        winners[1] = makeAddr("w2");
        uint16[] memory bps = new uint16[](2);
        bps[0] = 6000;
        bps[1] = 3999;

        vm.expectRevert(PromptVault.BadFee.selector);
        table.settle(winners, bps);

        // lengths must match too
        uint16[] memory shortBps = new uint16[](1);
        shortBps[0] = 10_000;
        vm.expectRevert(PromptVault.BadFee.selector);
        table.settle(winners, shortBps);
    }

    function testSettleRevertsForNonTable() public {
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;

        vm.prank(makeAddr("stranger"));
        vm.expectRevert(PromptVault.NotTable.selector);
        vault.settle(winners, bps);
    }

    function testSettleRevertsAfterEscape() public {
        _depositSix();
        vm.warp(T0 + ESCAPE);
        vault.escape(address(table));

        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.settle(winners, bps);
    }

    // -------------------------------------------------------------- escape

    function testRefundReturnsEveryPayerImmediately() public {
        _depositSix();
        assertEq(block.timestamp, T0); // no delay at all

        vm.expectEmit(true, false, false, true, address(vault));
        emit PromptVault.Escaped(address(table), 6006);
        table.refund();

        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), ENTRY);
        }
        PromptVault.Escrow memory e = vault.escrowOf(address(table));
        assertTrue(e.escaped);
        assertFalse(e.settled);
        assertEq(e.total, 0);

        uint256 before = token.balanceOf(payers[0]);
        vm.prank(payers[0]);
        vault.withdraw();
        assertEq(token.balanceOf(payers[0]), before + ENTRY);
    }

    function testRefundAfterSettleReverts() public {
        _depositSix();
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;
        table.settle(winners, bps);

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        table.refund();
    }

    function testRefundOnlyByTable() public {
        _depositSix();
        vm.prank(makeAddr("stranger"));
        vm.expectRevert(PromptVault.NotTable.selector);
        vault.refund(address(table));
    }

    function testEscapeRevertsBeforeDelay() public {
        _depositSix();
        vm.warp(T0 + ESCAPE - 1);
        vm.expectRevert(PromptVault.NotYet.selector);
        vault.escape(address(table));
    }

    function testEscapeRefundsAllPayersAtExactDelay() public {
        _depositSix();

        vm.warp(T0 + ESCAPE);
        vm.prank(makeAddr("anyone"));
        vm.expectEmit(true, false, false, true, address(vault));
        emit PromptVault.Escaped(address(table), 6006);
        vault.escape(address(table));

        for (uint256 i; i < 6; ++i) {
            assertEq(vault.creditOf(address(table), payers[i]), ENTRY);
        }
        assertTrue(vault.escrowOf(address(table)).escaped);

        uint256 before = token.balanceOf(payers[3]);
        vm.prank(payers[3]);
        vault.withdraw();
        assertEq(token.balanceOf(payers[3]), before + ENTRY);
    }

    function testEscapeRevertsAfterSettle() public {
        _depositSix();
        address[] memory winners = new address[](1);
        winners[0] = makeAddr("w1");
        uint16[] memory bps = new uint16[](1);
        bps[0] = 10_000;
        table.settle(winners, bps);

        vm.warp(T0 + ESCAPE);
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        vault.escape(address(table));
    }

    function testEscapeRevertsUnknownTable() public {
        vm.expectRevert(PromptVault.UnknownTable.selector);
        vault.escape(makeAddr("nobody"));
    }

    // ------------------------------------------------------------ withdraw

    function testWithdrawMovesOnlyCallerCredit() public {
        _depositSix();
        address w1 = makeAddr("w1");
        address w2 = makeAddr("w2");
        address[] memory winners = new address[](2);
        winners[0] = w1;
        winners[1] = w2;
        uint16[] memory bps = new uint16[](2);
        bps[0] = 5000;
        bps[1] = 5000;
        table.settle(winners, bps);
        vm.warp(T0 + FRAUD);
        vault.release(address(table));

        // gross 6006, fee 300, net 5706 -> 2853 each, no dust.
        uint256 before1 = token.balanceOf(w1);
        uint256 before2 = token.balanceOf(w2);
        uint256 vaultBefore = token.balanceOf(address(vault));

        vm.prank(w1);
        vm.expectEmit(true, false, false, true, address(vault));
        emit PromptVault.Withdrawn(w1, 2853);
        vault.withdraw();

        assertEq(token.balanceOf(w1), before1 + 2853);
        assertEq(token.balanceOf(w2), before2);
        assertEq(token.balanceOf(address(vault)), vaultBefore - 2853);
        assertEq(vault.creditOf(address(table), w2), 2853);

        vm.prank(w1);
        vm.expectRevert(PromptVault.NothingToWithdraw.selector);
        vault.withdraw();
    }

    function testWithdrawRevertsWhenNothing() public {
        vm.prank(makeAddr("empty"));
        vm.expectRevert(PromptVault.NothingToWithdraw.selector);
        vault.withdraw();
    }

    function testHostileRecipientCannotBlockSettleOrWithdraw() public {
        _depositSix();
        HostileReceiver hostile = new HostileReceiver();
        address w2 = makeAddr("w2");

        address[] memory winners = new address[](2);
        winners[0] = address(hostile);
        winners[1] = w2;
        uint16[] memory bps = new uint16[](2);
        bps[0] = 5000;
        bps[1] = 5000;

        table.settle(winners, bps); // no callback, no ETH: hostile cannot revert this
        vm.warp(T0 + FRAUD);
        vault.release(address(table));

        assertEq(address(vault).balance, 0);
        assertEq(vault.creditOf(address(table), address(hostile)), 2853);

        hostile.withdrawFrom(vault); // recipient-side call still works; token move has no callback
        assertEq(token.balanceOf(address(hostile)), 2853);

        vm.prank(w2);
        vault.withdraw();
        assertEq(token.balanceOf(w2), 2853);
    }

    // ---------------------------------------------------------- constructor

    function testConstructorRejectsZeroTreasury() public {
        vm.expectRevert(PromptVault.ZeroAddress.selector);
        new PromptVault(address(token), address(0), address(finality), FEE_BPS, ESCAPE, FRAUD);
    }

    function testConstructorRejectsHighFee() public {
        vm.expectRevert(PromptVault.BadFee.selector);
        new PromptVault(address(token), treasury, address(finality), 1001, ESCAPE, FRAUD);
    }

    function testConstructorRejectsShortEscapeDelay() public {
        vm.expectRevert(PromptVault.BadDelay.selector);
        new PromptVault(address(token), treasury, address(finality), FEE_BPS, 24 hours - 1, FRAUD);
    }

    function testConstructorRejectsShortFraudWindow() public {
        vm.expectRevert(PromptVault.BadWindow.selector);
        new PromptVault(address(token), treasury, address(finality), FEE_BPS, ESCAPE, 1 hours - 1);
    }

    // --------------------------------------------------------- six decimals

    function testSixDecimalTokenUsesSameIntegerMath() public {
        MockERC20 usdc = new MockERC20("Mock USDC", "mUSDC", 6);
        PromptVault v6 = new PromptVault(address(usdc), treasury, address(finality), 250, ESCAPE, FRAUD);
        VaultTableActor t6 = new VaultTableActor(v6, 10e6, 6);

        address p = makeAddr("usdcPayer");
        usdc.mint(p, 100e6);
        vm.prank(p);
        usdc.approve(address(v6), type(uint256).max);
        vm.prank(p);
        v6.authorizeTable(address(t6), 10e6);
        t6.deposit(p);

        assertEq(usdc.decimals(), 6);
        assertEq(v6.escrowOf(address(t6)).total, 10e6);
        assertEq(usdc.balanceOf(address(v6)), 10e6);
    }
}
