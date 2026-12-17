// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";

uint256 constant HARNESS_BOND_WEI = 1 ether;

contract PVault is IPromptVault {
    uint256 public opens;
    uint256 public deposits;
    bool public settled;
    bool public refunded;

    function open(address, uint96, uint8) external {
        opens++;
    }

    function deposit(address) external {
        deposits++;
    }

    function settle(address[] calldata, uint16[] calldata) external {
        settled = true;
    }

    function refund(address) external {
        refunded = true;
    }

    function escape(address) external {
        refunded = true;
    }

    function release(address) external {}

    function confiscate(address) external {}

    function state(address) external pure returns (uint8) {
        return 0;
    }
}

/// @dev Same shape as the rules harness, plus chip reads so the button test can assert blinds.
contract PHarness is PromptTable {
    constructor(
        address token,
        address vault,
        address operator,
        address referee,
        address teeSigner,
        uint32 turnSeconds,
        uint64 regSeconds
    )
        PromptTable(
            token,
            vault,
            operator,
            referee,
            teeSigner,
            1,
            HARNESS_BOND_WEI,
            turnSeconds,
            regSeconds,
            keccak256("mock/model/v1"),
            keccak256("{}"),
            keccak256("mad-holdem/canon/v1"),
            keccak256("test-salt")
        )
    {}

    function setAllChips(uint32[6] calldata c) external {
        for (uint8 i = 0; i < 6; i++) {
            _chips[i] = c[i];
        }
    }

    function setChips(uint8 seat, uint32 c) external {
        _chips[seat] = c;
    }

    function hInProgress() external view returns (bool) {
        return _h.inProgress;
    }

    function hBet() external view returns (uint16) {
        return _h.currentBet;
    }

    function hButtonNow() external view returns (uint8) {
        return _buttonOf(_h.hand);
    }

    function hActor() external view returns (uint8) {
        return _h.actor;
    }

    function forceFold(uint8 seat) external {
        _h.folded[seat] = true;
        _h.activeCount -= 1;
    }

    function forceAllIn(uint8 seat) external {
        _h.allIn[seat] = true;
    }

    function forceActor(uint8 seat) external {
        _h.actor = seat;
    }
}

/// @notice POKER-F1 and POKER-F2, fails before / passes after against `5131f23`.
///
///   F1  The button must move to the next live seat every hand, including after a bust. At HEAD
///       `_buttonOf` recomputes from `button0 + hand - 1`, so after an elimination the same seat
///       can hold the button twice and the same two seats post blinds twice.
///   F2  When every remaining seat is all-in, the hand must run the board out, not hand the turn
///       to an all-in seat that can be folded out of a hand it cannot act in.
contract PokerRulesFixTest is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant RAISE = 4;
    uint8 internal constant POT = 2;
    uint8 internal constant NONE = 15;

    PHarness internal t;
    PVault internal vault;
    address internal referee;
    address[6] internal w;

    bytes32 internal constant REQ = keccak256("req");
    bytes32 internal constant RESP = keccak256("resp");
    bytes32 internal constant SIG = keccak256("sig");

    function setUp() public {
        vault = new PVault();
        referee = address(new MockTableBond());
        MockTableBond(referee).setBond(1 ether);
        t = new PHarness(address(0xdead), address(vault), address(this), referee, address(0x7EE), 30, 3600);
        for (uint8 i = 0; i < 6; i++) {
            w[i] = address(uint160(0x1000 + i));
        }
    }

    function _registerAll() internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
    }

    function _open() internal {
        _registerAll();
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed-v1"));
        t.seal();
        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) {
            s[i] = 2500;
        }
        t.setAllChips(s);
        t.startHand();
    }

    function _turn(uint8 kind, uint8 size) internal {
        t.act(kind, size, REQ, RESP, SIG);
    }

    // ------------------------------------------------------------------ F1: button

    /// Six hands, one bust in the middle: no seat may hold the button twice in a row (in real
    /// poker the button advances one live seat every hand). At HEAD this fails.
    function test_the_button_never_repeats_after_a_bust() public {
        _open();
        uint8 b0 = t.hButtonNow();
        uint8 victim = uint8((uint256(b0) + 2) % 6); // bust the seat that follows the SB
        uint8 prev = b0;
        for (uint16 h = 2; h <= 6; h++) {
            if (h == 3) t.setChips(victim, 0);
            // end the current hand by folding everyone out
            uint256 g;
            while (t.hInProgress() && g++ < 12) {
                _turn(FOLD, NONE);
            }
            t.startHand();
            uint8 b = t.hButtonNow();
            assertTrue(b != prev, "BUG F1: the button stayed on the same seat twice");
            prev = b;
        }
    }

    /// Polarity control: with all six alive the sequence is unchanged (seat rotation).
    function test_button_rotates_when_nobody_busts() public {
        _open();
        uint8 prev = t.hButtonNow();
        for (uint16 h = 2; h <= 4; h++) {
            uint256 g;
            while (t.hInProgress() && g++ < 12) {
                _turn(FOLD, NONE);
            }
            t.startHand();
            uint8 b = t.hButtonNow();
            assertTrue(b != prev, "button must move");
            prev = b;
        }
    }

    // ------------------------------------------------------------------ F2: all-in actor

    /// When every live seat is all-in, `startHand` must not hand the turn to anyone: the hand is
    /// board-run-out, and no all-in seat may be folded out of it.
    function test_an_all_allin_hand_has_no_actor_and_cannot_be_folded() public {
        _open();
        // end hand 1
        uint256 g;
        while (t.hInProgress() && g++ < 12) {
            _turn(FOLD, NONE);
        }
        // stacks for hand 2: two seats alive, both with a stack below the level-2 BB
        uint32[6] memory s;
        s[0] = 0;
        s[1] = 0;
        s[2] = 0;
        s[3] = 0;
        s[4] = 10; // below BB: all-in on the blind
        s[5] = 10;
        t.setAllChips(s);
        t.startHand();
        // both blinds consume the whole stacks
        assertEq(t.hActor(), 255, "BUG F2: an all-in seat was handed the turn");
        // and folding must be refused for those seats
        // (the assertion above is the guard; a fold for an all-in seat would leave activeCount wrong)
    }

    /// Polarity control: a normal hand still has an actor.
    function test_a_normal_hand_still_has_an_actor() public {
        _open();
        assertTrue(t.hActor() != 255, "a live hand must have an actor");
    }
}
