// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {ReceiptVerifier} from "../../../contracts/ReceiptVerifier.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {Constants, ITableVerdict} from "../../../contracts/interfaces/Types.sol";

/// @dev Production PromptTable with three arrangement setters. Nothing here changes a rule: the
///      setters write the same storage the contract writes, and every settle/release/escape path
///      under test is the deployed one.
contract D3Table is PromptTable {
    constructor(
        address token,
        address vault,
        address operator,
        address referee,
        address teeSigner,
        uint96 entryFee,
        uint256 requiredBondWei,
        uint32 turnSeconds
    )
        PromptTable(
            token,
            vault,
            operator,
            referee,
            teeSigner,
            entryFee,
            requiredBondWei,
            turnSeconds,
            3600,
            keccak256("d3/model"),
            keccak256("{}"),
            keccak256("d3/canon"),
            keccak256("d3-salt")
        )
    {}

    function forceChips(uint8 seat, uint32 amount) external {
        _chips[seat] = amount;
    }

    function forceSettledAt(uint64 t) external {
        settledAtTimestamp = t;
    }
}

/// @dev A table for the vault/referee clock tests: the only thing `release` reads from a table is
///      `settledAt`, and the only thing it needs is a funded escrow it can settle.
contract D3TableStub is ITableVerdict {
    PromptVault public immutable vault;
    uint96 public immutable fee;
    uint64 private _settledAt;

    constructor(PromptVault vault_, uint96 fee_) {
        vault = vault_;
        fee = fee_;
        vault_.open(address(this), fee_, 6);
    }

    function pull(address payer) external {
        vault.deposit(payer);
    }

    function doSettle() external {
        address[] memory w = new address[](1);
        w[0] = address(this);
        uint16[] memory b = new uint16[](1);
        b[0] = 10_000;
        vault.settle(w, b);
        _settledAt = uint64(block.timestamp);
    }

    function settledAt() external view returns (uint64) {
        return _settledAt;
    }

    function receiptChainOf(uint16) external pure returns (bytes32) {
        return keccak256("stub-chain");
    }

    function holeCards(uint16, uint8) external pure returns (uint8, uint8) {
        return (0, 1);
    }
}

/// @dev Shared fixture: one real vault, one real table, one real verifier, six funded players.
///      Addresses are predicted because the three contracts are mutually referential, exactly as
///      `e2e/run_e2e.py` does it.
abstract contract D3Fixture is Test {
    uint96 internal constant ENTRY = 1e6; // 1.00 in a 6-decimal token
    uint256 internal constant BOND = 0.006 ether;
    uint64 internal constant FRAUD_WINDOW = 1 hours;
    uint64 internal constant DISPUTE_WINDOW = 2 hours;
    uint64 internal constant ESCAPE_DELAY = 24 hours;
    uint32 internal constant TURN = 30;

    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant RAISE = 4;
    uint8 internal constant SIZE_ALL_IN = 3;
    uint8 internal constant SIZE_NONE = 15;

    bytes32 internal constant REQ = keccak256("d3/request");
    bytes32 internal constant RESP = keccak256("d3/response");
    bytes32 internal constant SIG = keccak256("d3/signature");

    MockERC20 internal token;
    PromptVault internal vault;
    D3Table internal table;
    ReceiptVerifier internal verifier;
    address internal treasury = makeAddr("d3-treasury");
    address internal bondOwner;
    address[6] internal players;

    function _deployStack() internal {
        vm.warp(1_700_000_000);
        token = new MockERC20("USD Coin", "USDC", 6);

        uint64 n = vm.getNonce(address(this));
        address predictedVault = vm.computeCreateAddress(address(this), n);
        address predictedTable = vm.computeCreateAddress(address(this), n + 1);
        address predictedVerifier = vm.computeCreateAddress(address(this), n + 2);

        vault = new PromptVault(
            address(token), address(this), predictedVerifier, 500, ESCAPE_DELAY, FRAUD_WINDOW
        );
        table = new D3Table(
            address(token),
            predictedVault,
            address(this), // operator == the test contract, so it can `act`
            predictedVerifier,
            address(0x7EE),
            ENTRY,
            BOND,
            TURN
        );
        verifier = new ReceiptVerifier(predictedTable, treasury, address(0x7EE), BOND, DISPUTE_WINDOW);
        assertEq(address(vault), predictedVault, "vault address prediction");
        assertEq(address(table), predictedTable, "table address prediction");
        assertEq(address(verifier), predictedVerifier, "verifier address prediction");

        vm.deal(address(this), 10 ether);
        bondOwner = makeAddr("d3-bond-owner");
        vm.deal(bondOwner, 10 ether);
        vm.prank(bondOwner);
        verifier.depositBond{value: BOND}();

        for (uint8 i = 0; i < 6; i++) {
            players[i] = makeAddr(string.concat("d3-player-", vm.toString(i)));
            token.mint(players[i], 1_000 * uint256(ENTRY));
            vm.prank(players[i]);
            token.approve(address(vault), type(uint256).max);
            vm.prank(players[i]);
            vault.authorizeTable(address(table), ENTRY);
        }
    }

    function _commit(uint8 i) internal pure returns (PromptTable.Commit memory) {
        return PromptTable.Commit({
            promptHash: keccak256(abi.encode("d3-prompt", i)),
            modelId: keccak256("d3/model"),
            paramsHash: keccak256("{}"),
            canonVersion: keccak256("d3/canon"),
            promptLen: 400,
            secretCommit: keccak256(abi.encode(uint256(9000 + i)))
        });
    }

    /// @dev Deploy + six registrations + reveal + seal + hand 1 dealt. All production calls.
    function _sealAndStart() internal {
        _deployStack();
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(players[i]);
            table.register(_commit(i), "d3-fp");
            vm.prank(players[i]);
            table.revealSecret(9000 + i);
        }
        vm.roll(block.number + 10);
        vm.setBlockhash(block.number - 1, keccak256("d3-seed"));
        table.seal();
        table.startHand();
    }

    /// @dev Fold the live hand out. Every fold is one production `act`.
    function _foldHandOut() internal {
        uint256 guard;
        while (table.inProgress() && guard++ < 20) {
            table.act(FOLD, SIZE_NONE, REQ, RESP, SIG);
        }
        require(!table.inProgress(), "hand did not end");
    }

    /// @dev Anchor the current hand's bundle reference (the operator's own call).
    function _anchorCurrent() internal {
        table.anchorHand(table.handCount(), keccak256(abi.encode("d3-bundle", table.handCount())));
    }

    function _nextHand() internal {
        _anchorCurrent();
        table.startHand();
    }

    function _state() internal view returns (uint8) {
        return vault.state(address(table));
    }
}
