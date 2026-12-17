// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";
import {HandEval} from "../../contracts/lib/HandEval.sol";

/// @dev These harnesses deploy a PAID table (entryFee = 1), so they must name the wei bond it
///      requires: a paid table with no bond size is refused at construction (CONTRACT-V2-SPEC B.7).
uint256 constant HARNESS_BOND_WEI = 1 ether;

contract TVault is IPromptVault {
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
        return 0; // ESCROW_OPEN
    }
}

/// @dev Test harness: exposes position helpers and live state. It is a subclass, not a fork of the
///      rules — every assertion below executes the production code.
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

    function hInProgress() external view returns (bool) {
        return _h.inProgress;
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

    function hButtonOf(uint16 hand) external view returns (uint8) {
        return _buttonOf(hand);
    }

    function hButtonNow() external view returns (uint8) {
        return _buttonOf(_h.hand);
    }

    function hOrder() external view returns (uint8[6] memory) {
        return _orderFromButton(_h.hand);
    }
}

contract PromptTableRulesTest is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant BET = 3;
    uint8 internal constant RAISE = 4;
    uint8 internal constant THIRD = 0;
    uint8 internal constant TWO_THIRDS = 1;
    uint8 internal constant POT = 2;
    uint8 internal constant ALL_IN = 3;
    uint8 internal constant NONE = 15;

    Harness internal t;
    TVault internal vault;
    address internal referee;
    address[6] internal w;

    bytes32 internal constant REQ = keccak256("req");
    bytes32 internal constant RESP = keccak256("resp");
    bytes32 internal constant SIG = keccak256("sig");

    /// @dev A free harness table requires no ETH bond but still declares the size it would need:
    ///      the number is only enforced for a paid table, and this suite is about the rules engine.

    function setUp() public {
        vault = new TVault();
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

    function _open(uint32[6] memory stacks) internal {
        _registerAll();
        _seal();
        uint32 stackSum;
        for (uint8 i = 0; i < 6; i++) {
            stackSum += stacks[i];
        }
        t.setAllChips(stacks);
        t.startHand();
    }

    function _openDefault() internal {
        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) {
            s[i] = 2500;
        }
        _open(s);
    }

    function _act(uint8 kind, uint8 size) internal {
        t.act(kind, size, REQ, RESP, SIG);
    }

    /// @dev Records the move FIRST (there is no receipt to arm any more), then arms
    ///      `expectRevert`: a cheatcode expects the very next call to revert.
    function _actReverts(uint8 kind, uint8 size, bytes4 selector) internal {
        vm.expectRevert(selector);
        t.act(kind, size, REQ, RESP, SIG);
    }

    function _turn(uint8 kind, uint8 size) internal {
        _act(kind, size);
    }

    /// @dev Calls every seat to the current bet (check when already matched), one street.
    function _limRound() internal {
        uint256 guard;
        while (t.hInProgress() && guard++ < 10) {
            uint8 a = t.liveActor();
            if (a == 255) break;
            if (t.hStreet(a) == t.hBet()) _turn(CHECK, NONE);
            else _turn(CALL, NONE);
        }
    }

    // -------------------------------------------------------- min-raise / clamp

    /// Preflop the menu is clamped UP to the minimum legal raise (G-5): a 1/3-pot raise into 30 is
    /// 16 chips, below the 20-chip min-raise, so the bet is 40 (2xBB), not 36.
    function testPreflopMenuClampsUpToMinRaise() public {
        _openDefault();
        assertEq(t.hBet(), 20);
        _turn(RAISE, THIRD);
        assertEq(t.hBet(), 40, "clamped to currentBet + BB");
        assertEq(t.hRaise(), 20);
    }

    /// A full raise sets the new min-raise: 1/3 pot after a raise to 70 is exactly the legal min.
    function testFullRaiseSetsTheNewMinRaise() public {
        _openDefault();
        _turn(RAISE, POT); // base 30+20 = 50 -> to 70
        assertEq(t.hBet(), 70);
        assertEq(t.hRaise(), 50);
        // (pot 100 + toCall 70)/3 = 56 -> to 126, which is above the 120 minimum: the menu is not
        // clamped when it is already legal.
        _turn(RAISE, THIRD);
        assertEq(t.hBet(), 126);
        assertEq(t.hRaise(), 56);
    }

    /// A short all-in raises the amount to call but does not reopen betting for a seat that has
    /// already acted (BUILD-SPEC 5). The sim does not have this rule.
    function testShortAllInDoesNotReopen() public {
        _openDefault();

        uint8 first = t.liveActor();
        _turn(RAISE, POT); // to 70
        assertEq(t.hBet(), 70);

        uint8 second = t.liveActor();
        t.setChips(second, 90); // makes the shove short: increment < 50
        _turn(RAISE, ALL_IN);
        assertLt(t.hBet(), 120, "short all-in is less than a full raise");
        assertGt(t.hBet(), 70, "short all-in still raises the amount to call");
        assertEq(t.hRaise(), 50, "min-raise unchanged");

        assertFalse(t.hCanRaise(first), "short all-in must not reopen betting");

        // Drive to the original raiser: seats between may call, but none of it reopens the betting.
        uint256 guard;
        while (t.hInProgress() && t.liveActor() != first && guard++ < 8) {
            uint8 a = t.liveActor();
            if (a == 255) break;
            if (t.hStreet(a) < t.hBet()) _turn(CALL, NONE);
            else _turn(CHECK, NONE);
        }
        if (t.hInProgress() && t.liveActor() == first) {
            _actReverts(RAISE, POT, PromptTable.ErrIllegalAction.selector);
        }
    }

    /// A full raise by a short stack does reopen.
    function testFullRaiseReopens() public {
        _openDefault();
        uint8 first = t.liveActor();
        _turn(RAISE, POT); // 70
        uint8 second = t.liveActor();
        t.setChips(second, 300);
        _turn(RAISE, ALL_IN); // increment far above 50
        assertGe(t.hRaise(), 50);
        assertTrue(t.hCanRaise(first), "a full raise reopens betting");
    }

    // ------------------------------------------------------------ bet / check

    function testFlopBetIsAThirdOfThePot() public {
        _openDefault();
        _limRound(); // everyone calls to 20, BB checks its option
        t.advanceStreet();
        assertEq(t.liveStreet(), 1);

        uint8 a = t.liveActor();
        _turn(BET, THIRD); // pot 120 -> 40
        assertEq(t.hStreet(a), 40);
        assertEq(t.hBet(), 40);
    }

    function testCheckIsIllegalFacingABet() public {
        _openDefault();
        _turn(RAISE, POT);
        _actReverts(CHECK, NONE, PromptTable.ErrIllegalAction.selector);
    }

    function testBetIsIllegalFacingABet() public {
        _openDefault();
        _turn(RAISE, POT);
        _actReverts(BET, POT, PromptTable.ErrIllegalAction.selector);
    }

    function testRaiseWithNoBetIsIllegal() public {
        _openDefault();
        _limRound();
        t.advanceStreet();
        _actReverts(RAISE, POT, PromptTable.ErrIllegalAction.selector);
    }

    // ------------------------------------------------------------------ timeout

    function testTimeoutChecksWhenFree() public {
        _openDefault();
        _limRound();
        t.advanceStreet();

        uint8 a = t.liveActor();
        vm.warp(block.timestamp + 61);
        t.actTimeout();

        assertTrue(t.hInProgress());
        assertEq(t.hStreet(a), 0, "a free timeout is a check");
        assertEq(t.hBet(), 0);
    }

    function testTimeoutFoldsFacingABet() public {
        _openDefault();
        uint8 a = t.liveActor();
        vm.warp(block.timestamp + 61);
        t.actTimeout();
        assertEq(t.contribOf(a), 0, "a timeout facing a bet is a fold");
    }

    function testTimeoutCannotBeCalledEarly() public {
        _openDefault();
        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        t.actTimeout();
    }

    function testActAfterDeadlineReverts() public {
        _openDefault();
        vm.warp(block.timestamp + 61);
        _actReverts(CALL, NONE, PromptTable.ErrTurnExpired.selector);
    }

    /// After everyone limps in, the BB may check — the option is real, not auto-checked.
    function testBigBlindOption() public {
        _openDefault();
        for (uint8 i = 0; i < 5; i++) {
            uint8 a = t.liveActor();
            if (t.hStreet(a) == t.hBet()) _turn(CHECK, NONE);
            else _turn(CALL, NONE);
        }
        assertEq(t.liveStreet(), 0, "still preflop until the BB acts");
        _turn(CHECK, NONE);
        assertEq(t.liveActor(), 255, "round complete after the BB checks");
    }

    function testPreflopActionStartsLeftOfBigBlind() public {
        _openDefault();
        uint8[6] memory order = t.hOrder(); // from the button's left: SB, BB, UTG...
        assertEq(order[0], uint8((uint256(t.hButtonNow()) + 1) % 6));
        assertEq(t.liveActor(), order[2], "UTG acts first preflop");
    }

    // ---------------------------------------------------------------- side pots

    /// Differential test: the test computes the expected stack vector from the spec (layering by
    /// contribution, best hand per layer, uncalled bet returned) and compares it to the contract's.
    function testSidePotsAndUncalledRefund() public {
        // Register and seal first: with every seat live, the button (and therefore the preflop
        // order) does not depend on the stacks we are about to set.
        _registerAll();
        _seal();

        uint8 button = t.hButtonOf(1);
        uint8[6] memory order;
        for (uint8 i = 1; i <= 6; i++) {
            order[i - 1] = uint8((uint256(button) + i) % 6);
        }
        uint8 a = order[2]; // UTG, first to act: the deep stack
        uint8 b = order[3]; // 500
        uint8 c = order[4]; // 200

        uint32[6] memory stacks;
        for (uint8 i = 0; i < 6; i++) {
            stacks[i] = 2500;
        }
        stacks[a] = 1000;
        stacks[b] = 500;
        stacks[c] = 200;
        uint32 stackSum;
        for (uint8 i = 0; i < 6; i++) {
            stackSum += stacks[i];
        }
        t.setAllChips(stacks);
        t.startHand();

        bool[6] memory folded;
        bool[6] memory acted;
        uint256 guard;
        while (t.hInProgress() && guard++ < 100) {
            uint8 actor = t.liveActor();
            if (actor == 255) {
                if (t.liveStreet() < 3) {
                    t.advanceStreet();
                    continue;
                }
                break;
            }
            uint32[6] memory live = t.chips();
            bool trio = actor == a || actor == b || actor == c;
            if (trio && !acted[actor]) {
                acted[actor] = true;
                if (uint256(t.hStreet(actor)) + live[actor] > t.hBet()) _turn(RAISE, ALL_IN);
                else _turn(CALL, NONE);
            } else {
                folded[actor] = true;
                _turn(FOLD, NONE);
            }
        }

        uint16[6] memory contrib;
        for (uint8 i = 0; i < 6; i++) {
            contrib[i] = t.contribOf(i);
        }
        uint32[6] memory before = t.chips();
        t.showdown();
        uint32[6] memory got = t.chips();
        uint32[6] memory want = _expectedStacks(before, contrib, folded);

        uint32 total;
        for (uint8 i = 0; i < 6; i++) {
            assertEq(got[i], want[i], "side-pot split");
            total += got[i];
        }
        assertEq(total, stackSum, "chips conserved");
    }

    /// @dev Spec layering, written independently of PromptTable's implementation.
    function _expectedStacks(uint32[6] memory before, uint16[6] memory contrib, bool[6] memory folded)
        internal
        view
        returns (uint32[6] memory out)
    {
        out = before;

        uint8 top;
        uint16 topAmt;
        uint16 second;
        for (uint8 i = 0; i < 6; i++) {
            if (contrib[i] > topAmt) {
                second = topAmt;
                topAmt = contrib[i];
                top = i;
            } else if (contrib[i] > second) {
                second = contrib[i];
            }
        }
        if (topAmt > second) {
            out[top] += topAmt - second;
            contrib[top] = second;
        }

        uint32[6] memory scores;
        // The deployed library, reached the way PromptTable reaches it: packed board, DELEGATECALL.
        uint40 board = t.boardPackedOf(1);
        for (uint8 i = 0; i < 6; i++) {
            if (folded[i]) continue;
            (uint8 c0, uint8 c1) = t.holeCards(1, i);
            scores[i] = HandEval.score7(c0, c1, board);
        }

        uint16 prev;
        while (true) {
            uint16 next = type(uint16).max;
            for (uint8 i = 0; i < 6; i++) {
                if (contrib[i] > prev && contrib[i] < next) next = contrib[i];
            }
            if (next == type(uint16).max) break;

            uint32 part;
            for (uint8 i = 0; i < 6; i++) {
                uint16 c = contrib[i];
                part += (c < next ? c : next) - (c < prev ? c : prev);
            }

            uint32 best;
            bool any;
            for (uint8 i = 0; i < 6; i++) {
                if (folded[i] || contrib[i] < next) continue;
                if (!any || scores[i] > best) {
                    best = scores[i];
                    any = true;
                }
            }
            if (any) {
                uint8 winners;
                for (uint8 i = 0; i < 6; i++) {
                    if (!folded[i] && contrib[i] >= next && scores[i] == best) winners++;
                }
                uint32 share = part / winners;
                for (uint8 i = 0; i < 6; i++) {
                    if (!folded[i] && contrib[i] >= next && scores[i] == best) out[i] += share;
                }
            }
            prev = next;
        }
    }

    // ------------------------------------------------------- positions / heads-up

    /// Heads-up: the button posts the SB, acts first preflop and last postflop.
    function testHeadsUpButtonPostsSmallBlind() public {
        _registerAll();
        _seal();

        uint8 button = t.hButtonOf(1);
        uint8 other = uint8((uint256(button) + 1) % 6);
        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) {
            s[i] = 0;
        }
        s[button] = 2500;
        s[other] = 2500;
        t.setAllChips(s);
        t.startHand();

        assertEq(t.liveActor(), button, "heads-up: button acts first preflop");
        assertEq(t.contribOf(button), 10, "heads-up: button posts the small blind");
        assertEq(t.contribOf(other), 20, "heads-up: the other seat posts the big blind");

        _turn(CALL, NONE);
        _turn(CHECK, NONE);
        t.advanceStreet();
        assertEq(t.liveActor(), other, "heads-up: non-button acts first postflop");
    }

    /// A short-stacked big blind posts what it has; the live bet must still cover the small
    /// blind's full post, or the small blind's `toCall` underflows and every action after it is
    /// rejected as illegal. Found by the anvil e2e on a late hand.
    function testShortBigBlindDoesNotUnderflowTheSmallBlind() public {
        _registerAll();
        _seal();
        uint8 button = t.hButtonOf(1);
        uint8 sb = uint8((uint256(button) + 1) % 6);
        uint8 bb = uint8((uint256(button) + 2) % 6);

        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) {
            s[i] = 2500;
        }
        s[sb] = 100;
        s[bb] = 5; // cannot post the full 20
        t.setAllChips(s);
        t.startHand();

        assertEq(t.hStreet(sb), 10, "small blind posts in full");
        assertEq(t.hStreet(bb), 5, "big blind posts what it has");
        // Spec: the BB is the initial currentBet. A short big blind shortens the *big* blind's own
        // contribution, it does not discount the bring-in for the whole field.
        assertEq(t.hBet(), 20, "the bring-in stays the nominal big blind");
        uint8 actor = t.liveActor();
        assertEq(actor, uint8((uint256(bb) + 1) % 6), "action starts left of the big blind");
        assertEq(t.hBet() - t.hStreet(sb), 10, "no underflow: the small blind owes the difference");
        assertEq(t.hBet() - t.hStreet(actor), 20, "the field owes the full big blind");
    }

    /// The odd-chip order is clockwise from the button's left, button last.
    function testOddChipOrderStartsLeftOfButton() public {
        _openDefault();
        uint8 button = t.hButtonNow();
        uint8[6] memory order = t.hOrder();
        assertEq(order[0], uint8((uint256(button) + 1) % 6));
        assertEq(order[5], button);
    }
}
