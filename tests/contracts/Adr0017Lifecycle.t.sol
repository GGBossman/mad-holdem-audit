// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {AbandonVault, AbandonReferee} from "./AbandonedTable.t.sol";

/// @notice ADR-0017 lifecycle rules, each a fails-before / passes-after pair against `4d9e20b`.
///
///   AUD1-01  The escape clock starts at deploy. Play must start early enough that the longest
///            legal game (554 turns x 90 s = 13.85 h) ends inside the 24 h escape delay, so:
///            (1) the constructor refuses a registration window above 8 h, and
///            (2) `seal` refuses once the window has closed (a late seal would bypass (1)).
///   (3)      Because a full table can no longer seal late, `cancel` must accept a FULL table
///            after the window, or six payers have no exit but the 24 h escape.
///   AUD2-01  `cancel` must stamp `settledAtTimestamp`, or the referee's `withdrawBond` reverts
///            `TableNotSettled` for ever and a stranger's cancel strands the operator's bond.
///
/// Errors are referenced by literal selector so this file compiles on the pre-fix tree too.
contract Adr0017LifecycleTest is Test {
    bytes4 internal constant ERR_ILLEGAL = bytes4(keccak256("ErrIllegalAction()"));
    bytes4 internal constant ERR_REG_CLOSED = bytes4(keccak256("ErrRegistrationClosed()"));

    uint96 internal constant ENTRY = 1e6;
    uint64 internal constant WINDOW = 1 hours;

    AbandonVault internal vault;
    AbandonReferee internal referee;
    address[6] internal w;

    function setUp() public {
        vault = new AbandonVault();
        referee = new AbandonReferee();
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x5000 + i));
    }

    function _deploy(uint64 regSeconds) internal returns (PromptTable) {
        return new PromptTable(
            address(0xdead),
            address(vault),
            address(this),
            address(referee),
            address(0x7EE),
            ENTRY,
            0.001 ether,
            30,
            regSeconds,
            keccak256("v2/model"),
            keccak256("{}"),
            keccak256("v2/canon"),
            keccak256("v2-salt")
        );
    }

    function _fill(PromptTable t) internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed"));
    }

    // ------------------------------------------------------------------ AUD1-01 (1)

    /// The cap is read from the contract's own arithmetic, not retyped: 8 h deploys, 8 h + 1 s
    /// does not. At HEAD the second deploy succeeds (only 0 is refused).
    function test_registration_window_above_eight_hours_is_refused() public {
        PromptTable ok = _deploy(8 hours);
        assertEq(ok.REG_SECONDS(), 8 hours, "precondition: the 8 h window deploys");
        vm.expectRevert(ERR_ILLEGAL);
        _deploy(8 hours + 1);
    }

    /// The arithmetic the cap exists for, stated with live values: window + worst game must
    /// leave room for anchors and settle inside the 24 h escape floor.
    function test_cap_plus_slowest_game_fits_the_escape_floor() public {
        PromptTable t = _deploy(8 hours);
        uint256 worstGame = 554 * uint256(t.TURN_SECONDS_MAX());
        assertLt(8 hours + worstGame + 1 hours, 24 hours, "8 h + 13.85 h + 1 h of anchors < 24 h");
    }

    // ------------------------------------------------------------------ AUD1-01 (2)

    /// A late seal bypasses any cap. At HEAD this seal succeeds a day after the window closed.
    function test_seal_after_the_window_is_refused() public {
        PromptTable t = _deploy(WINDOW);
        _fill(t);
        vm.warp(block.timestamp + WINDOW + 1);
        vm.expectRevert(ERR_REG_CLOSED);
        t.seal();
    }

    /// Polarity control: a seal inside the window still works.
    function test_seal_inside_the_window_still_works() public {
        PromptTable t = _deploy(WINDOW);
        _fill(t);
        t.seal();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Sealed));
    }

    /// Registration is closed by the same window that bounds `seal`: a late seat would otherwise
    /// extend the table past the escape floor.
    function test_register_after_the_window_is_refused() public {
        PromptTable t = _deploy(WINDOW);
        vm.warp(block.timestamp + WINDOW + 1);
        vm.prank(w[0]);
        vm.expectRevert(ERR_REG_CLOSED);
        t.register(keccak256(abi.encode("prompt", 0)), 400);
    }

    // ------------------------------------------------------------------ (3) full table exit

    /// A full table that missed its window must be cancellable, or its payers wait 24 h for
    /// `escape`. At HEAD `cancel` reverts ErrFull on a full table.
    function test_a_full_table_that_missed_its_window_can_be_cancelled() public {
        PromptTable t = _deploy(WINDOW);
        _fill(t);
        vm.warp(block.timestamp + WINDOW + 1);
        vm.prank(address(0xBEEF)); // anyone
        t.cancel();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Cancelled));
        assertEq(vault.refundCalls(), 1, "every payer refunded");
    }

    /// Polarity control: inside the window a cancel is still refused.
    function test_cancel_inside_the_window_is_still_refused() public {
        PromptTable t = _deploy(WINDOW);
        _fill(t);
        vm.expectRevert(ERR_REG_CLOSED);
        t.cancel();
    }

    // ------------------------------------------------------------------ AUD2-01

    /// `withdrawBond` reads `settledAt()`; a cancelled table must report a non-zero time. At
    /// HEAD it reports 0, so the bond can never leave.
    function test_cancel_records_settledat_so_the_bond_can_leave() public {
        PromptTable t = _deploy(WINDOW);
        vm.prank(w[0]);
        t.register(keccak256(abi.encode("prompt", 0)), 400);
        vm.warp(block.timestamp + WINDOW + 1);
        assertEq(t.settledAt(), 0, "precondition: unsettled before cancel");
        vm.prank(address(0xBEEF));
        t.cancel();
        assertEq(t.settledAt(), uint64(block.timestamp), "cancel stamps the terminal time");
    }
}
