// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test, console2} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {PromptVault} from "../../../contracts/PromptVault.sol";
import {MockERC20} from "../../../contracts/mocks/MockERC20.sol";
import {Constants, IPromptVault} from "../../../contracts/interfaces/Types.sol";

/// @dev The project's standard test shape (tests/contracts/ContractV2.t.sol): a subclass, not a
///      fork of the rules. The only things it exposes are `internal` fields the production
///      contract already owns, and every external call in a test still runs production code.
contract Aud2Harness is PromptTable {
    constructor(
        address token,
        address vault,
        address operator,
        address referee,
        uint96 entryFee,
        uint256 requiredBondWei,
        uint32 turnSeconds,
        uint64 regSeconds
    )
        PromptTable(
            token,
            vault,
            operator,
            referee,
            address(0x7EE),
            entryFee,
            requiredBondWei,
            turnSeconds,
            regSeconds,
            keccak256("aud2/model"),
            keccak256("aud2/params"),
            keccak256("aud2/canon"),
            keccak256("aud2-salt")
        )
    {}

    /// @dev Chips are public state (`chips()`); setting them arranges a distribution that play
    ///      could reach. Every test that uses it keeps SUM == START_STACK * SEATS, so the
    ///      arrangement never creates a stack total that play could not produce.
    function setChips(uint8 seat, uint32 amount) external {
        _chips[seat] = amount;
    }

    function setHandCount(uint16 n) external {
        handCount = n;
    }

    /// @dev Ends the live hand the way `_resolveHand` does at its tail, without the pot work.
    function endHand() external {
        _h.inProgress = false;
        _h.actor = NO_ACTOR;
    }

    function setDeadline(uint64 d) external {
        _h.deadline = d;
    }

    function liveTurn() external view returns (uint16) {
        return _h.turn;
    }

    function liveChain() external view returns (bytes32) {
        return _h.chain;
    }

    function liveStreetContrib(uint8 seat) external view returns (uint16) {
        return _h.streetContrib[seat];
    }

    function liveCanRaise(uint8 seat) external view returns (bool) {
        return _h.canRaise[seat];
    }
}

/// @dev A vault that answers `state()` from a switch and counts calls: enough for every
///      settlement branch, and it never moves a token.
contract Aud2Vault is IPromptVault {
    uint8 public escrowState;
    uint256 public settleCalls;
    uint256 public refundCalls;
    uint256 public confiscateCalls;
    address public lastWinner;
    uint16 public lastBps;

    function setState(uint8 s) external {
        escrowState = s;
    }

    function open(address, uint96, uint8) external {}
    function deposit(address) external {}

    function settle(address[] calldata winners, uint16[] calldata bps) external {
        settleCalls++;
        lastWinner = winners[0];
        lastBps = bps[0];
    }

    function release(address) external {}
    function confiscate(address) external {
        confiscateCalls++;
    }

    function refund(address) external {
        refundCalls++;
        escrowState = 4; // ESCROW_ESCAPED
    }

    function escape(address) external {}

    function state(address) external view returns (uint8) {
        return escrowState;
    }
}

/// @dev Answers `tableBondOf` with a number that clears REQUIRED_BOND_WEI, so a paid table can
///      seal without a full ReceiptVerifier (the tests that need the real one deploy it).
contract Aud2Referee {
    uint256 public bond = 1 ether;

    function setBond(uint256 b) external {
        bond = b;
    }

    fallback(bytes calldata) external returns (bytes memory) {
        if (msg.sig != bytes4(keccak256("tableBondOf(address)"))) revert();
        return abi.encode(bond);
    }
}

abstract contract Aud2Base is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant BET = 3;
    uint8 internal constant RAISE = 4;
    uint8 internal constant THIRD = 0;
    uint8 internal constant TWO_THIRDS = 1;
    uint8 internal constant POT = 2;
    uint8 internal constant ALLIN = 3;
    uint8 internal constant NONE = 15;

    uint16 internal constant HANDS = 45;
    uint32 internal constant START = 2_500;
    uint256 internal constant TOTAL_CHIPS = 15_000; // 6 * START_STACK

    bytes32 internal constant REQ = keccak256("req");
    bytes32 internal constant RESP = keccak256("resp");
    bytes32 internal constant SIG = keccak256("sig");

    address[6] internal w;

    function setUp() public virtual {
        for (uint8 i = 0; i < 6; i++) {
            w[i] = address(uint160(0x1000 + i));
        }
    }

    // ------------------------------------------------------------------ fixtures

    /// @dev A free table against the counting vault. `operator` is this test contract, so `act`
    ///      and `anchorHand` are callable directly.
    function _freeTable(uint32 turnSeconds, uint64 regSeconds)
        internal
        returns (Aud2Harness t, Aud2Vault v)
    {
        v = new Aud2Vault();
        Aud2Referee r = new Aud2Referee();
        t = new Aud2Harness(
            address(0xdead), address(v), address(this), address(r), 0, 0, turnSeconds, regSeconds
        );
    }

    function _paidTable(uint96 fee, uint256 bond, uint32 turnSeconds, uint64 regSeconds)
        internal
        returns (Aud2Harness t, Aud2Vault v)
    {
        v = new Aud2Vault();
        Aud2Referee r = new Aud2Referee();
        r.setBond(bond);
        t = new Aud2Harness(
            address(0xdead), address(v), address(this), address(r), fee, bond, turnSeconds, regSeconds
        );
    }

    function _commit(uint256 secret) internal view returns (PromptTable.Commit memory c) {
        c.promptHash = keccak256(abi.encode("prompt", secret));
        c.modelId = keccak256("aud2/model");
        c.paramsHash = keccak256("aud2/params");
        c.canonVersion = keccak256("aud2/canon");
        c.promptLen = 100;
        c.secretCommit = keccak256(abi.encode(secret));
    }

    function _registerN(Aud2Harness t, uint8 n) internal {
        for (uint8 i = 0; i < n; i++) {
            vm.prank(w[i]);
            t.register(_commit(10_000 + i), string(abi.encodePacked("fp", i)));
        }
    }

    function _revealAll(Aud2Harness t) internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.revealSecret(10_000 + i);
        }
    }

    function _seal(Aud2Harness t) internal {
        vm.roll(block.number + 1);
        vm.setBlockhash(block.number - 1, keccak256("aud2-seed"));
        t.seal();
    }

    function _registerSealAndStart(Aud2Harness t) internal {
        _registerN(t, 6);
        _revealAll(t);
        _seal(t);
        t.startHand();
    }

    /// @dev Resolves a fresh hand by folding every actor in turn: 5 consecutive folds leaves one
    ///      seat, and `_afterAction` resolves the hand there. Only valid at the start of a street
    ///      with every seat still to act.
    function _foldOut(Aud2Harness t) internal returns (uint256 acts) {
        uint256 guard;
        while (t.inProgress() && guard++ < 12) {
            t.act(FOLD, NONE, REQ, RESP, SIG);
            acts++;
        }
        require(!t.inProgress(), "fold-out did not resolve");
    }

    /// @dev Resolves a hand from any state: fold whoever owns the clock, and when the round is over
    ///      but the hand is not, flip the street (permissionless) until showdown.
    function _resolve(Aud2Harness t) internal {
        uint256 guard;
        while (t.inProgress() && guard++ < 40) {
            if (t.liveActor() == 255) {
                if (t.liveStreet() < 3) t.advanceStreet();
                else t.showdown();
            } else {
                t.act(FOLD, NONE, REQ, RESP, SIG);
            }
        }
        require(!t.inProgress(), "resolve did not resolve");
    }

    /// @dev Plays the hand to showdown with the cheapest legal move each turn: a call when facing
    ///      a bet, a check when not. Nobody folds, so all six stacks survive the hand.
    function _checkDown(Aud2Harness t) internal {
        uint256 guard;
        while (t.inProgress() && guard++ < 60) {
            uint8 a = t.liveActor();
            if (a == 255) {
                if (t.liveStreet() < 3) t.advanceStreet();
                else t.showdown();
            } else if (t.streetContribOf(a) < t.currentBet()) {
                t.act(CALL, NONE, REQ, RESP, SIG);
            } else {
                t.act(CHECK, NONE, REQ, RESP, SIG);
            }
        }
        require(!t.inProgress(), "check-down did not resolve");
    }

    function _sumChips(Aud2Harness t) internal view returns (uint256 sum) {
        uint32[6] memory c = t.chips();
        for (uint8 i = 0; i < 6; i++) {
            sum += c[i];
        }
    }

    function _actorCount(Aud2Harness t) internal view returns (uint256 n) {
        // `liveActor` is the only actor read; a hand is actable when it is not NO_ACTOR.
        if (t.liveActor() != 255) n = 1;
    }
}
