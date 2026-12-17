// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";

/// @dev A vault that records nothing: this suite measures `act`, it does not settle.
contract CostVault is IPromptVault {
    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external {}
    function release(address) external {}
    function confiscate(address) external {}
    function refund(address) external {}
    function escape(address) external {}

    function state(address) external pure returns (uint8) {
        return 0; // ESCROW_OPEN
    }
}

/// @notice The cost of a turn is a product constraint, not a metric: one transaction per turn is
///         the whole point of removing the receipt registry (ADR-0011). A turn that creeps above
///         the budget is a silent return to the four-transaction table, so the budget is a test.
contract AnchorCostTest is Test {
    uint8 internal constant CALL = 2;
    uint8 internal constant NONE = 15;

    bytes32 internal constant MODEL = keccak256("mock/model/v1");
    bytes32 internal constant PARAMS = keccak256("{}");
    bytes32 internal constant CANON = keccak256("mad-holdem/canon/v1");
    bytes32 internal constant REQ = keccak256("request");
    bytes32 internal constant RESP = keccak256("response");

    /// @dev Measured on this build: a preflop `act` uses ~92k gas. 120k leaves room for a cold
    ///      slot map and compiler drift while still refusing a second transaction's worth of work.
    uint256 internal constant TURN_BUDGET = 120_000;

    PromptTable internal t;
    address[6] internal w;

    function setUp() public {
        CostVault vault = new CostVault();
        // entryFee 0: a free table needs no bond to seal, and the turn's cost does not depend
        // on which kind of table it is.
        t = new PromptTable(
            address(0xdead),
            address(vault),
            address(this),
            address(new MockTableBond()),
            address(0x7EE),
            0,
            0,
            30,
            3600,
            MODEL,
            PARAMS,
            CANON,
            keccak256("salt")
        );
        for (uint8 i = 0; i < 6; i++) {
            w[i] = address(uint160(0x3000 + i));
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed-v1"));
        t.seal();
        t.startHand();
    }

    function test_a_normal_preflop_turn_costs_under_120k_gas() public {
        assertTrue(t.liveActor() != 255, "a preflop turn is live");
        uint256 before = gasleft();
        t.act(CALL, NONE, REQ, RESP, keccak256("sig"));
        uint256 used = before - gasleft();

        emit log_named_uint("act gas", used);
        assertLt(used, TURN_BUDGET, "a turn must stay one cheap transaction");
    }

    /// The same budget on a timeout, which is the other way a turn can happen: the leaf append is
    /// unconditional now, so the forced path must not cost more than the played one (D-16).
    function test_a_timeout_turn_costs_under_120k_gas() public {
        vm.warp(block.timestamp + 61);
        uint256 before = gasleft();
        t.actTimeout();
        uint256 used = before - gasleft();

        emit log_named_uint("actTimeout gas", used);
        assertLt(used, TURN_BUDGET, "a timeout is a leaf, not a settlement");
    }
}
