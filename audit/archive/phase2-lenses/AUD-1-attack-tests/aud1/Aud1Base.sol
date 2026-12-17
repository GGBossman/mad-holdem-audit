// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {MockFinalityJudge} from "../../../contracts/mocks/MockFinalityJudge.sol";
import {MockTableBond} from "../../../contracts/mocks/MockTableBond.sol";

/// @title Aud1Base — the shared harness for the money-path audit (lens 1).
/// @notice The numbers are the reference deploy's: a 6-decimal token at $1/seat, six seats
///         (6_000_000 units of escrow), the 5% protocol fee, a 24h escape delay and a 7-day
///         fraud/dispute window, with the e2e's 0.006 ETH bond. The only things a test changes are
///         the things it is about (registration length, bond size, token shape).
abstract contract Aud1Base is Test {
    uint96 internal constant ENTRY = 1e6; // $1 at six decimals
    uint96 internal constant FEE_BPS = 500;
    uint64 internal constant T0 = 1_700_000_000;
    uint64 internal constant ESCAPE = 24 hours;
    uint64 internal constant FRAUD = 7 days;
    uint256 internal constant BOND = 0.006 ether;

    bytes32 internal constant MODEL = keccak256("aud1/model");
    bytes32 internal constant PARAMS = keccak256("{}");
    bytes32 internal constant CANON = keccak256("mad-holdem/canon/v4");

    MockERC20 internal token;
    PromptVault internal vault;
    MockFinalityJudge internal finality;
    MockTableBond internal bondStub;

    address internal treasury;
    address internal operatorAddr;
    address internal teeAddr;
    address[6] internal seat;

    function _baseSetUp() internal {
        vm.warp(T0);
        treasury = makeAddr("aud1-treasury");
        operatorAddr = makeAddr("aud1-operator");
        teeAddr = makeAddr("aud1-tee");
        for (uint8 i; i < 6; i++) {
            seat[i] = makeAddr(string.concat("aud1-seat-", vm.toString(i)));
        }
        token = new MockERC20("Audit USD", "aUSD", 6);
        finality = new MockFinalityJudge();
        // The vault's referee in these tests is a switch that says "not final"; the vault is only
        // used for escrow paths here unless a test says otherwise.
        finality.setFinalizable(false);
        vault = new PromptVault(address(token), treasury, address(finality), FEE_BPS, ESCAPE, FRAUD);
        bondStub = new MockTableBond();
        bondStub.setBond(BOND);
    }

    /// @dev A paid table wired to the harness vault. `regSeconds` is the deploy parameter the
    ///      escape-clock finding is about; `requiredBond` is the number `seal()` enforces.
    function _deployTable(uint64 regSeconds, uint96 entryFee, uint256 requiredBond)
        internal
        returns (PromptTable t)
    {
        t = new PromptTable(
            address(token),
            address(vault),
            operatorAddr,
            address(bondStub),
            teeAddr,
            entryFee,
            requiredBond,
            90, // the capped turn clock; the worst-case game uses it
            regSeconds,
            MODEL,
            PARAMS,
            CANON,
            keccak256("aud1-salt")
        );
    }

    function _commit(uint8 i) internal pure returns (PromptTable.Commit memory) {
        uint256 secret = 1000 + i;
        return PromptTable.Commit({
            promptHash: keccak256(abi.encode("aud1-prompt", i)),
            modelId: MODEL,
            paramsHash: PARAMS,
            canonVersion: CANON,
            promptLen: 400,
            secretCommit: keccak256(abi.encode(secret))
        });
    }

    /// @dev Approve + consent + register six seats. Consent is per table (PV-1), and the grant is
    ///      exactly one entry fee, so all three calls are required before `register` can pull.
    function _seatAndRegister(PromptTable t, uint96 fee) internal {
        for (uint8 i; i < 6; i++) {
            token.mint(seat[i], 100_000e6);
            vm.startPrank(seat[i]);
            token.approve(address(vault), type(uint256).max);
            vault.authorizeTable(address(t), fee);
            t.register(_commit(i), "fp");
            vm.stopPrank();
        }
    }

    function _revealAndSeal(PromptTable t) internal {
        for (uint8 i; i < 6; i++) {
            vm.prank(seat[i]);
            t.revealSecret(1000 + i);
        }
        vm.roll(block.number + 1);
        vm.setBlockhash(block.number - 1, keccak256("aud1-seed"));
        t.seal();
    }

    /// @dev Fund and approve six seats for an arbitrary vault implementation. Registration is what
    ///      a game test adds; a token test only needs the wallet side.
    function _fundSeats(address vaultAddr, address tokenAddr) internal {
        for (uint8 i; i < 6; i++) {
            MockERC20(tokenAddr).mint(seat[i], 100_000e6);
            vm.prank(seat[i]);
            MockERC20(tokenAddr).approve(vaultAddr, type(uint256).max);
        }
    }

    function _sumPayerCredits(address table) internal view returns (uint256 sum) {
        for (uint8 i; i < 6; i++) {
            sum += vault.creditOf(table, seat[i]);
        }
    }
}
