// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";

/// @dev Same harness pattern as `PromptTableRules.t.sol`: a paid table must name the wei bond it
///      requires (CONTRACT-V2-SPEC B.7), and the vault/referee are stubs because these two cases
///      are about the betting rules, not about money.
uint256 constant HARNESS_BOND_WEI = 1 ether;

contract XVault is IPromptVault {
    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external {}
    function refund(address) external {}
    function escape(address) external {}
    function release(address) external {}
    function confiscate(address) external {}

    function state(address) external pure returns (uint8) {
        return 0; // ESCROW_OPEN
    }
}

/// @dev A subclass, not a fork of the rules: every assertion below runs the production code.
contract Harness is PromptTable {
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

    function hBet() external view returns (uint16) {
        return _h.currentBet;
    }

    function hRaise() external view returns (uint16) {
        return _h.lastRaise;
    }

    function hStreet(uint8 s) external view returns (uint16) {
        return _h.streetContrib[s];
    }

    function hCanRaise(uint8 s) external view returns (bool) {
        return _h.canRaise[s];
    }

    function hButtonNow() external view returns (uint8) {
        return _buttonOf(_h.hand);
    }

    /// @dev `_pot()` is private; the live pot is the sum of the hand's contribution ledger.
    function hPot() external view returns (uint32 p) {
        for (uint8 i = 0; i < SEATS; i++) {
            p += _h.handContrib[i];
        }
    }
}

/// @title PokerEdgeCasesTest — POKER-F5 / POKER-F6.
///
///        POKER-F5: a short all-in BET (below the minimum bet) must not reopen the betting for a
///        seat that has already acted on the street. The short all-in RAISE already behaves
///        (`testShortAllInDoesNotReopen`); the BET branch did not.
///
///        POKER-F6: a raise over that sub-minimum all-in bet must be to COMPLETION — the minimum
///        bet — not `currentBet + BB`. With a 4-chip shove into a 20 BB, completion is 20; the
///        buggy rule asks for 24.
///
///        Both cases need a sub-BB stack (the register's "edge cases needing a sub-BB stack below
///        the BB"), and both are built on a two-handed flop so the pot is 40 and the 1/3-pot menu
///        lands where the two rules disagree.
contract PokerEdgeCasesTest is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant BET = 3;
    uint8 internal constant RAISE = 4;
    uint8 internal constant THIRD = 0;
    uint8 internal constant POT = 2;
    uint8 internal constant ALL_IN = 3;
    uint8 internal constant NONE = 15;

    Harness internal t;
    XVault internal vault;
    address internal referee;
    address[6] internal w;

    bytes32 internal constant REQ = keccak256("req");
    bytes32 internal constant RESP = keccak256("resp");
    bytes32 internal constant SIG = keccak256("sig");

    function setUp() public {
        vault = new XVault();
        referee = address(new MockTableBond());
        MockTableBond(referee).setBond(1 ether);
        t = new Harness(address(0xdead), address(vault), address(this), referee, address(0x7EE), 30, 3600);
        for (uint8 i = 0; i < 6; i++) {
            w[i] = address(uint160(0x1000 + i));
        }
    }

    // ---------------------------------------------------------------- helpers

    function _registerAll() internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(keccak256(abi.encode("prompt", i)), 400);
        }
    }

    function _seal() internal {
        vm.roll(100);
        vm.setBlockhash(99, keccak256("seed-v1"));
        t.seal();
    }

    function _act(uint8 kind, uint8 size) internal {
        t.act(kind, size, REQ, RESP, SIG);
    }

    /// @dev Arms `expectRevert` FIRST: a cheatcode expects the very next call to revert.
    function _actReverts(uint8 kind, uint8 size, bytes4 selector) internal {
        vm.expectRevert(selector);
        t.act(kind, size, REQ, RESP, SIG);
    }

    /// @dev Drives hand 1 to a flop with exactly two live seats (SB and BB, 20 chips each) and
    ///      returns (smallBlindSeat, bigBlindSeat). The button has folded, so the SB is out of
    ///      position postflop and acts first — the ordinary two-handed pot, not a preflop
    ///      heads-up table.
    ///
    ///      Level 1 posts 10/20, so folding the four non-blind seats, completing from the SB and
    ///      checking the BB's option leaves a pot of exactly 40 with two seats.
    function _twoHandedFlop() internal returns (uint8 sb, uint8 bb) {
        uint32[6] memory stacks;
        for (uint8 i = 0; i < 6; i++) {
            stacks[i] = 2500;
        }
        _registerAll();
        _seal();
        t.setAllChips(stacks);
        t.startHand();

        uint8 button = t.hButtonNow();
        sb = uint8((uint256(button) + 1) % 6);
        bb = uint8((uint256(button) + 2) % 6);

        // Preflop order with six live seats: the four seats left of the BB fold, then SB, BB.
        _act(FOLD, NONE);
        _act(FOLD, NONE);
        _act(FOLD, NONE);
        _act(FOLD, NONE);
        assertEq(t.liveActor(), sb, "action reaches the small blind after four folds");
        _act(CALL, NONE); // SB completes to 20
        _act(CHECK, NONE); // BB's option
        assertEq(t.liveActor(), 255, "preflop round complete");

        t.advanceStreet();
        assertEq(t.liveStreet(), 1, "flop");
        assertEq(t.hPot(), 40, "two seats x 20 chips is the whole pot");
    }

    // ------------------------------------------------------------------- F5

    /// POKER-F5. A seat checks, a sub-minimum all-in bet follows, and the checker's betting is
    /// NOT reopened: it may call or fold, not raise (BUILD-SPEC 5, "short all-in does not reopen").
    function testF5_a_short_all_in_bet_does_not_reopen_the_checker() public {
        (uint8 sb, uint8 bb) = _twoHandedFlop();

        assertEq(t.liveActor(), sb, "the button folded, so the SB acts first postflop");
        _act(CHECK, NONE); // the seat whose rights this test is about

        // The BB shoves what it has: 15 chips, below the 20-chip minimum bet.
        t.setChips(bb, 15);
        _act(BET, ALL_IN);
        assertEq(t.hStreet(bb), 15, "a sub-minimum all-in bet posts what the seat has");
        assertEq(t.hBet(), 15, "the amount to call is the short bet, and no more");
        (, uint16 bbNow,) = t.levelOf(1);
        assertEq(bbNow, 20, "level 1 posts a 20-chip big blind");
        assertLt(t.hBet(), bbNow, "the bet really is short of the minimum");

        assertFalse(
            t.hCanRaise(sb),
            "POKER-F5: a sub-minimum all-in BET must not reopen betting for a seat that checked"
        );
        _actReverts(RAISE, POT, PromptTable.ErrIllegalAction.selector);

        // The rights it does keep: calling the short bet is still legal, and it is not a re-raise.
        _act(CALL, NONE);
        assertEq(t.hStreet(sb), 15, "the checker may still call the short all-in");
    }

    // ------------------------------------------------------------------- F6

    /// POKER-F6. After a sub-minimum all-in bet, a raise is to COMPLETION (the 20-chip minimum
    /// bet), not `currentBet + BB`. The 1/3-pot menu here is 4 + (44 + 4)/3 = 20 — exactly the
    /// minimum — so the clamp decides the posted total: 20 after the fix, 24 (= bet + BB) before.
    function testF6_a_raise_over_a_short_all_in_bet_completes_the_bet() public {
        (uint8 sb, uint8 bb) = _twoHandedFlop();

        // The SB opens all-in for 4: a bet below the 20-chip minimum.
        assertEq(t.liveActor(), sb);
        t.setChips(sb, 4);
        _act(BET, ALL_IN);
        assertEq(t.hBet(), 4, "the short all-in sets the amount to call");
        assertEq(t.hPot(), 44, "the short bet joins the preflop pot");

        // The BB has not acted on this street, so it may raise. Menu: (44 + 4) / 3 = 16, to = 20.
        assertEq(t.liveActor(), bb);
        _act(RAISE, THIRD);

        assertEq(
            t.hBet(),
            20,
            "POKER-F6: a raise over a sub-minimum all-in bet completes to the minimum bet, not bet + BB"
        );
    }
}
