// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {PromptVault} from "../../../contracts/PromptVault.sol";
import {Aud1Base} from "./Aud1Base.sol";

/// @dev The consent consumer: a table that pulls exactly one fee from a payer, with no game rules.
contract ConsentTable {
    PromptVault public immutable vault;

    constructor(PromptVault v, uint96 fee) {
        vault = v;
        v.open(address(this), fee, 6);
    }

    function deposit(address payer) external {
        vault.deposit(payer);
    }

    function settleNow() external {
        address[] memory w = new address[](1);
        w[0] = address(this);
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        vault.settle(w, b);
    }

    function refund() external {
        vault.refund(address(this));
    }
}

/// @notice AUD-1 lens (d): `authorizeTable` is one seat at one table for that table's own fee. The
///         questions are replay, survival past a cancelled order, and cross-table spending.
contract Money3Consent is Aud1Base {
    ConsentTable internal a;
    ConsentTable internal b;

    function setUp() public {
        _baseSetUp();
        a = new ConsentTable(vault, ENTRY);
        b = new ConsentTable(vault, ENTRY);
        for (uint8 i; i < 6; i++) {
            token.mint(seat[i], 100_000e6);
            vm.prank(seat[i]);
            token.approve(address(vault), type(uint256).max);
        }
    }

    function _authorize(address payer, ConsentTable t) internal {
        vm.prank(payer);
        vault.authorizeTable(address(t), ENTRY);
    }

    function test_one_grant_pays_exactly_one_seat() public {
        _authorize(seat[0], a);
        assertEq(vault.authorizationOf(seat[0], address(a)), ENTRY);

        a.deposit(seat[0]);
        assertEq(vault.authorizationOf(seat[0], address(a)), 0, "the grant is consumed by the deposit");
        assertEq(vault.escrowOf(address(a)).seatsPaid, 1);

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.deposit(seat[0]);
    }

    function test_a_consumed_grant_cannot_be_replayed() public {
        _authorize(seat[0], a);
        a.deposit(seat[0]);

        // Same payer, same table, same block: the second pull has nothing left to spend.
        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.deposit(seat[0]);
        assertEq(vault.escrowOf(address(a)).total, ENTRY, "one fee taken, not two");
    }

    function test_grant_survives_cancel_but_cannot_be_spent() public {
        _authorize(seat[0], a);
        a.deposit(seat[0]);
        // A second payer fills a seat so the table is not empty when it cancels.
        _authorize(seat[1], a);
        a.deposit(seat[1]);

        a.refund(); // the cancel path: immediate full refund, escrow marked escaped

        // The grant is still recorded (refund does not touch _authorized)...
        assertEq(vault.authorizationOf(seat[0], address(a)), 0, "the first grant was consumed");
        _authorize(seat[0], a);
        assertEq(vault.authorizationOf(seat[0], address(a)), ENTRY, "a fresh grant survives the cancel");
        // ...but the closed escrow refuses the deposit, so the stale consent is unspendable.
        vm.expectRevert(PromptVault.EscrowClosed.selector);
        a.deposit(seat[0]);
        assertEq(vault.escrowOf(address(a)).seatsPaid, 2, "no third seat was ever paid");
    }

    function test_grant_is_not_cross_spendable_between_tables() public {
        _authorize(seat[0], b); // consent for B only

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.deposit(seat[0]); // A cannot spend B's grant

        b.deposit(seat[0]);
        assertEq(vault.escrowOf(address(b)).seatsPaid, 1);
        assertEq(vault.escrowOf(address(a)).seatsPaid, 0);
    }

    function test_authorize_requires_the_tables_own_fee() public {
        vm.prank(seat[0]);
        vm.expectRevert(PromptVault.BadAuthorization.selector);
        vault.authorizeTable(address(a), ENTRY + 1);

        vm.prank(seat[0]);
        vm.expectRevert(PromptVault.BadAuthorization.selector);
        vault.authorizeTable(address(a), ENTRY - 1);

        vm.prank(seat[0]);
        vm.expectRevert(PromptVault.UnknownTable.selector);
        vault.authorizeTable(makeAddr("no-such-table"), ENTRY);
    }

    function test_revoke_blocks_the_deposit() public {
        _authorize(seat[0], a);
        vm.prank(seat[0]);
        vault.authorizeTable(address(a), 0); // revoke
        assertEq(vault.authorizationOf(seat[0], address(a)), 0);

        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.deposit(seat[0]);
    }

    function test_authorize_after_settle_is_inert() public {
        _authorize(seat[0], a);
        a.deposit(seat[0]);
        a.settleNow();

        _authorize(seat[1], a); // granted, but the escrow is closed
        assertEq(vault.authorizationOf(seat[1], address(a)), ENTRY);

        vm.expectRevert(PromptVault.EscrowClosed.selector);
        a.deposit(seat[1]);
    }

    /// @notice The ERC-20 allowance alone is not consent: a payer that approved the vault but never
    ///         named the table cannot be pulled from (PV-1).
    function test_allowance_alone_is_not_consent() public {
        // seat[2] approved the vault in setUp and named nobody.
        assertEq(token.allowance(seat[2], address(vault)), type(uint256).max);
        vm.expectRevert(PromptVault.NotAuthorized.selector);
        a.deposit(seat[2]);
    }
}
