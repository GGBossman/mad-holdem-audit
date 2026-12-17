// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";

uint256 constant BOND = 1 ether;

contract RVault is IPromptVault {
    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external {}
    function refund(address) external {}
    function escape(address) external {}
    function release(address) external {}
    function confiscate(address) external {}
    function state(address) external pure returns (uint8) { return 0; }
}

/// @notice Removal regression for the two approved subtractions:
///   - the commit-reveal ceremony (revealSecret / secretCommit / Commit)
///   - showCard (the operator showing a player's card)
/// Both must hold on the post-removal tree: registration is one call and `showCard` is not in the
/// ABI at all.
contract RemovalProbeTest is Test {
    RVault vault;
    address referee;
    address[6] w;

    function _deploy(uint64 reg) internal returns (PromptTable) {
        return new PromptTable(
            address(0xdead),
            address(vault),
            address(this),
            referee,
            address(0x7EE),
            0,     // free table
            0,
            30,
            reg,
            keccak256("v2/model"),
            keccak256("{}"),
            keccak256("v2/canon"),
            keccak256("v2-salt")
        );
    }

    function setUp() public {
        vault = new RVault();
        referee = address(new MockTableBond());
        MockTableBond(referee).setBond(BOND);
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x9000 + i));
    }

    // ------------------------------------------------------------------ commit-reveal removal

    /// After the removal, `register` accepts a wallet + prompt without secrets, and `seal` works
    /// without `revealSecret`.
    function test_seal_works_without_reveal_secret_ceremony() public {
        PromptTable t = _deploy(3600);
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
        // No revealSecret calls: the ceremony no longer exists.
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed"));
        t.seal();
        assertEq(uint8(t.state()), uint8(PromptTable.State.Sealed));
    }

    // ------------------------------------------------------------------ showCard removal

    /// After the removal, `showCard` does not exist. Prove absence through the ABI itself with a
    /// low-level call, which compiles whether or not the function is there.
    function test_showCard_is_removed() public {
        (bool ok,) = address(_deploy(3600)).call(abi.encodeWithSignature("showCard(uint8,uint8)", 0, 0));
        assertFalse(ok, "showCard must not exist after removal");
    }
}
