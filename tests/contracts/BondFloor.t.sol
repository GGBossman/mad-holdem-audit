// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";

/// @dev A vault that does nothing: this suite is about the constructor's bond arithmetic, so the
///      escrow is never touched.
contract F3Vault is IPromptVault {
    function open(address, uint96, uint8) external {}

    function deposit(address) external {}

    function settle(address[] calldata, uint16[] calldata) external {}

    function release(address) external {}

    function confiscate(address) external {}

    function refund(address) external {}

    function escape(address) external {}

    function state(address) external pure returns (uint8) {
        return 0;
    }
}

/// @notice DELTA-2 F-3: B.7 promised a documented floor on the bond and the floor was never
///         implemented, so `requiredBondWei == 1` sealed a table whose escrow is 6,000,000 units —
///         the original R-03 defect, reachable through the constructor this batch introduced.
///
///         The rule this file fixes is a relationship, not a magic number: dust must not underwrite
///         a real escrow, and the value the project actually ships must still deploy.
contract F3BondFloor is Test {
    /// @dev The contract's own documented floor, restated here so a change to it must be a
    ///      deliberate two-place edit rather than a silent widening of the accepted bond range.
    uint256 internal constant FLOOR = 0.001 ether;

    F3Vault internal vault;

    function setUp() public {
        vault = new F3Vault();
    }

    function _deploy(uint96 entryFee, uint256 bondWei) private returns (PromptTable) {
        return new PromptTable(
            address(0xdead), // token
            address(vault),
            address(this), // operator
            address(0x7EE), // referee
            address(0x5EE), // tee signer
            entryFee,
            bondWei,
            30, // turn seconds
            1 hours, // registration seconds
            keccak256("m"),
            keccak256("p"),
            keccak256("c"),
            keccak256("s")
        );
    }

    function test_a_one_wei_bond_cannot_underwrite_a_real_escrow() public {
        // The exact shape DELTA-2 reproduced: 1 wei against 6,000,000 units of escrow.
        vm.expectRevert(PromptTable.ErrUnderBonded.selector);
        _deploy(1e6, 1);
    }

    function test_dust_bonds_are_refused_at_every_size_below_the_floor() public {
        uint256 floor = FLOOR;
        assertGt(floor, 0, "the floor exists");
        for (uint256 b = 1; b < floor; b *= 10) {
            vm.expectRevert(PromptTable.ErrUnderBonded.selector);
            _deploy(1e6, b);
        }
    }

    function test_the_floor_itself_is_accepted() public {
        PromptTable t = _deploy(1e6, FLOOR);
        assertEq(t.REQUIRED_BOND_WEI(), FLOOR, "the floor is a floor, not an exclusive bound");
    }

    function test_the_shipped_deploy_value_still_works() public {
        // 0.006 ETH is what e2e deploys and what ContractV2 asserts. A floor above this would have
        // broken the project's own configuration, which is a worse bug than the one being fixed.
        PromptTable t = _deploy(1e6, 0.006 ether);
        assertEq(t.REQUIRED_BOND_WEI(), 0.006 ether);
    }

    function test_a_free_table_needs_no_bond_at_all() public {
        // The floor is a rule about paid tables only: a free game has no escrow to underwrite.
        PromptTable t = _deploy(0, 0);
        assertEq(t.REQUIRED_BOND_WEI(), 0);
    }
}
