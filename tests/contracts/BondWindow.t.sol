// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptVault} from "../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../contracts/mocks/MockERC20.sol";

/// @dev The smallest table shape the referee reads: a settled timestamp, the vault its escrow sits
///      in, and the three members the slash path needs. Real PromptTable exposes all of them; this
///      keeps the test about the referee's window arithmetic and nothing else.
contract F1Table {
    PromptVault public immutable VAULT;
    uint64 public settledAt;
    bytes32 public chain;
    address public payee;
    address public OPERATOR;

    constructor(PromptVault v, uint96 fee) {
        VAULT = v;
        payee = address(this);
        OPERATOR = msg.sender;
        v.open(address(this), fee, 6);
    }

    function setChain(bytes32 c) external {
        chain = c;
    }

    function settleNow() external {
        address[] memory w = new address[](1);
        w[0] = payee;
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        VAULT.settle(w, b);
        settledAt = uint64(block.timestamp);
    }

    function onFraud() external {
        VAULT.confiscate(address(this));
    }

    function setOperator(address op) external {
        OPERATOR = op;
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return chain;
    }

    function holeCards(uint16, uint8) external pure returns (uint8, uint8) {
        return (0, 0);
    }
}

/// @notice DELTA-2 F-1, positively: the bond may not be withdrawn while the escrow it underwrites
///         is still disputable, even after the referee's own DISPUTE_WINDOW has elapsed.
///
///         This file exists because the audit's PoC asserted the *bug* — `assertTrue(ok, "the bond
///         leaves…")` — before checking the consequence, so it can never pass once the bug is
///         fixed. That makes it a reproduction, not a regression test. A fix needs a test that
///         fails before the change and passes after, and that is this one.
contract F1BondWindow is Test {
    uint96 internal constant ENTRY = 1e6; // six seats = 6_000_000 units of escrow
    uint96 internal constant FEE_BPS = 500;
    uint64 internal constant ESCAPE = 24 hours;
    uint64 internal constant REFEREE_WINDOW = 7 days;
    uint64 internal constant VAULT_WINDOW = 14 days;  // longer than REFEREE_WINDOW to test the boundary
    uint64 internal constant T0 = 1_700_000_000;
    uint256 internal constant BOND = 0.06 ether;

    MockERC20 internal token;
    PromptVault internal vlt;
    ReceiptVerifier internal v;
    F1Table internal t;
    address internal treasury = address(0xA11CE);
    address internal operator = address(0x0BE7);

    function setUp() public {
        vm.warp(T0);
        token = new MockERC20("Escrow", "ESC", 6);
        // Order matters: the referee must name the table, and the vault must name the referee, so
        // the table's address is predicted from the next nonce and the table is deployed last.
        address tableAddr = vm.computeCreateAddress(address(this), vm.getNonce(address(this)) + 2);
        v = new ReceiptVerifier(tableAddr, treasury, address(0x7EE), BOND, REFEREE_WINDOW);
        vlt = new PromptVault(address(token), treasury, address(v), FEE_BPS, ESCAPE, VAULT_WINDOW);
        require(address(vlt) != address(0), "vault deployed");
        t = new F1Table(vlt, ENTRY);
        require(address(t) == tableAddr, "table address prediction drifted");
        t.setOperator(operator);  // The bond will be paid to this address.
    }

    function test_bond_cannot_leave_while_the_escrow_is_disputable() public {
        _settleAndBond();

        // The referee's own window has passed...
        vm.warp(T0 + REFEREE_WINDOW + 1);
        assertTrue(v.canFinalize(address(t)), "the referee considers the payout final");

        // ...but the vault's has not, so the escrow can still be confiscated — and the bond is the
        // only thing that makes a slash collectable.
        vm.expectRevert(PromptVault.NotYet.selector);
        vlt.release(address(t));

        vm.prank(operator);
        vm.expectRevert(ReceiptVerifier.NotFinal.selector);
        v.withdrawBond(BOND);
    }

    function test_bond_leaves_once_every_window_has_closed() public {
        _settleAndBond();

        // One second past the LONGER of the two windows: both are closed and the money may move.
        vm.warp(T0 + VAULT_WINDOW + 1);
        vm.prank(operator);
        v.withdrawBond(BOND);
        assertEq(operator.balance, BOND, "the bond goes home once nothing can be disputed");
    }

    function _settleAndBond() private {
        t.settleNow();
        vm.deal(operator, BOND);
        vm.prank(operator);
        v.depositBond{value: BOND}();
    }
}
