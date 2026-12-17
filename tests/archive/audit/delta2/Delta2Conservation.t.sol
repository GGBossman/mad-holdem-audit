// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {PromptTable} from "../../../contracts/PromptTable.sol";
import {IPromptVault} from "../../../contracts/interfaces/Types.sol";

/// @dev Minimal vault for a free table: the table only ever reads `state()` and, on a paid
///      table, calls deposit/settle. A free table reads nothing.
contract D2Vault is IPromptVault {
    uint8 public escrowState;

    function setState(uint8 s) external {
        escrowState = s;
    }

    function open(address, uint96, uint8) external {}
    function deposit(address) external {}
    function settle(address[] calldata, uint16[] calldata) external {}
    function release(address) external {}
    function confiscate(address) external {}
    function refund(address) external {}
    function escape(address) external {}

    function state(address) external view returns (uint8) {
        return escrowState;
    }
}

/// @dev Same harness shape as tests/contracts/ContractV2.t.sol: a subclass that arranges the
///      production `_awardPots` inputs. Every assertion runs production code.
contract D2Harness is PromptTable {
    constructor(address vault, address referee, address operator, uint96 entryFee, uint256 bondWei)
        PromptTable(
            address(0xdead),
            vault,
            operator,
            referee,
            address(0x7EE),
            entryFee,
            bondWei,
            30,
            3600,
            keccak256("d2/model"),
            keccak256("{}"),
            keccak256("d2/canon"),
            keccak256("d2-salt")
        )
    {}

    /// @dev A settled-down hand: nobody owes an action, the street is the river, `liveMask` seats
    ///      have not folded. Contribution bands are set explicitly by the test.
    function arrange(uint16 hand, uint8 button, uint8 liveMask) external {
        _h.hand = hand;
        _h.button = button;
        _h.inProgress = true;
        _h.actor = NO_ACTOR;
        _h.street = 3;
        _h.currentBet = 0;
        uint8 active;
        for (uint8 i = 0; i < SEATS; i++) {
            bool live = (liveMask >> i) & 1 == 1;
            if (live) active++;
            _chips[i] = 0;
            _h.handContrib[i] = 0;
            _h.streetContrib[i] = 0;
            _h.acted[i] = true;
            _h.folded[i] = !live;
            _h.allIn[i] = false;
        }
        _h.activeCount = active;
    }

    function setChips(uint8 seat, uint32 amount) external {
        _chips[seat] = amount;
    }

    function setHandContrib(uint8 seat, uint16 amount) external {
        _h.handContrib[seat] = amount;
    }

    function setFolded(uint8 seat, bool value) external {
        _h.folded[seat] = value;
        if (!value) _h.activeCount += 1;
    }

    function setAllIn(uint8 seat, bool value) external {
        _h.allIn[seat] = value;
    }

    function awardPots(uint32[6] calldata scores) external returns (uint8) {
        return _awardPots(scores);
    }

    /// @dev Run the production `showdown()` -> `_resolveHand()` (refund + layering + anchoring) with
    ///      the deal the seed produces. The caller arranges a settled-down hand: every seat folded
    ///      or all-in, one live seat, street 3.
    function resolveNow() external {
        this.showdown();
    }

    function actorNow() external view returns (uint8) {
        return _h.actor;
    }
}

/// @notice DELTA-2 lens 2, area 1 — chip conservation. The invariant under attack is
///         Σ chips + pot == START_STACK * SEATS at every instant of a hand, and Σ chips ==
///         START_STACK * SEATS once a hand ends. The orphan-layer bug (AUD-2 F1) was a violation
///         of exactly this; these tests drive the production engine both synthetically and through
///         real randomized betting.
contract Delta2ConservationTest is Test {
    uint8 internal constant FOLD = 0;
    uint8 internal constant CHECK = 1;
    uint8 internal constant CALL = 2;
    uint8 internal constant BET = 3;
    uint8 internal constant RAISE = 4;
    uint8 internal constant THIRD = 0;
    uint8 internal constant POT = 2;
    uint8 internal constant ALLIN = 3;
    uint8 internal constant NONE = 15;

    uint32 internal constant TOTAL = 15_000; // 6 * START_STACK
    bytes32 internal constant REQ = keccak256("req");
    bytes32 internal constant RESP = keccak256("resp");
    bytes32 internal constant SIG = keccak256("sig");

    D2Vault internal vault;
    D2Harness internal t;
    address[6] internal w;

    function setUp() public {
        vault = new D2Vault();
        t = new D2Harness(address(vault), address(0xB00D), address(this), 0, 0); // free table
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x5000 + i));
    }

    // ------------------------------------------------------------------ helpers

    function _sum(uint32[6] memory a) internal pure returns (uint32 s) {
        for (uint8 i = 0; i < 6; i++) s += a[i];
    }

    function _sumContrib() internal view returns (uint32 s) {
        for (uint8 i = 0; i < 6; i++) s += t.contribOf(i);
    }

    uint32 internal expectTotal = TOTAL;

    function _checkInvariant(string memory where) internal view {
        uint32 chips = _sum(t.chips());
        if (t.inProgress()) {
            assertEq(uint256(chips) + _sumContrib(), expectTotal, string.concat("chips+pot: ", where));
        } else {
            assertEq(chips, expectTotal, string.concat("chips only: ", where));
        }
    }

    function _commit(uint8 i, uint256 secret) internal pure returns (PromptTable.Commit memory) {
        return PromptTable.Commit({
            promptHash: keccak256(abi.encode("prompt", i)),
            modelId: keccak256("d2/model"),
            paramsHash: keccak256("{}"),
            canonVersion: keccak256("d2/canon"),
            promptLen: 400,
            secretCommit: keccak256(abi.encode(secret))
        });
    }

    function _sealOnly() internal {
        for (uint8 i = 0; i < 6; i++) {
            vm.prank(w[i]);
            t.register(_commit(i, 9000 + i), "fp");
            vm.prank(w[i]);
            t.revealSecret(9000 + i);
        }
        vm.roll(100);
        vm.setBlockhash(99, keccak256("d2-seed"));
        t.seal();
    }

    function _sealAndStart() internal {
        _sealOnly();
        t.startHand();
    }

    // ---------------------------------------------------- synthetic layering (scores chosen)

    /// The AUD-2 F1 shape, re-derived: the survivor's 40 is all he covered, the other 180 was
    /// contributed above him by seats that folded. All 220 must land in chips.
    function test_pot_orphan_layer_conserves_220() public {
        t.arrange(1, 0, 0x01);
        t.setHandContrib(0, 40);
        for (uint8 i = 1; i < 6; i++) {
            t.setHandContrib(i, 36);
        }
        uint32[6] memory scores;
        scores[0] = 1;

        uint32 before = _sum(t.chips());
        t.awardPots(scores);
        uint32 afterSum = _sum(t.chips());

        assertEq(afterSum - before, 220, "every contributed chip was distributed");
        assertEq(t.chips()[0], 220, "the short survivor takes the folded layer");
    }

    /// The refund and the layering must agree when the top contributor is FOLDED: his uncalled
    /// excess returns to him, the contested part is paid to the live hand, and nothing is created.
    function test_pot_folded_top_contributor_refund_then_layer_conserves() public {
        t.arrange(1, 0, 0x01);
        t.setHandContrib(0, 100); // live short stack
        t.setHandContrib(1, 1000); // folded over-bettor

        uint32 before = _sum(t.chips()); // 0
        t.resolveNow();
        uint32 afterSum = _sum(t.chips());

        assertEq(afterSum - before, 1100, "sum of contributions conserved");
        assertEq(t.chips()[1], 900, "the uncalled 900 goes back to the folded bettor");
        assertEq(t.chips()[0], 200, "the live hand wins the 200 that was actually contested");
    }

    /// Two folded over-bettors tie at the top, so no single uncalled excess exists: the contested
    /// money is swept to the live hand and the sum still conserves.
    function test_pot_two_folded_over_bettors_conserves() public {
        t.arrange(1, 0, 0x01);
        t.setHandContrib(0, 100);
        t.setHandContrib(1, 300);
        t.setHandContrib(2, 300);
        uint32[6] memory scores;
        scores[0] = 7;

        uint32 before = _sum(t.chips());
        t.awardPots(scores);
        assertEq(_sum(t.chips()) - before, 700, "100 + 300 + 300 distributed");
        assertEq(t.chips()[0], 700, "the only live hand takes a pot nobody contested");
    }

    /// Three-way split with a remainder. Three equal winners put in 10 each and a folded seat puts
    /// in 1: the 31-chip pot is layered as (1 x 3 + 1) then (9 x 3), so the odd chip is paid once,
    /// to the first seat left of the button, and never twice.
    function test_pot_three_way_split_remainder_paid_once() public {
        t.arrange(1, 0, 0x0e); // live 1,2,3; button 0 -> order 1,2,3,4,5,0
        t.setHandContrib(1, 10);
        t.setHandContrib(2, 10);
        t.setHandContrib(3, 10);
        t.setHandContrib(4, 1); // folded, creates the remainder band
        uint32[6] memory scores;
        scores[1] = 100;
        scores[2] = 100;
        scores[3] = 100;

        uint32 before = _sum(t.chips());
        uint8 mask = t.awardPots(scores);
        uint32[6] memory c = t.chips();

        assertEq(_sum(c) - before, 31, "a 31-chip pot stays 31");
        assertEq(c[1], 11, "first seat left of the button takes the odd chip exactly once");
        assertEq(c[2], 10);
        assertEq(c[3], 10);
        assertEq(mask, 0x0e, "all three are winners");

        // The same pot with the button moved must move the odd chip, not duplicate it.
        t.arrange(2, 1, 0x0e);
        t.setHandContrib(1, 10);
        t.setHandContrib(2, 10);
        t.setHandContrib(3, 10);
        t.setHandContrib(4, 1);
        t.awardPots(scores);
        uint32[6] memory c2 = t.chips();
        assertEq(c2[2], 11, "button 1 -> seat 2 is first and takes the odd chip");
        assertEq(c2[1], 10);
        assertEq(c2[3], 10);
        assertEq(_sum(c2), 31, "still exactly 31");
    }

    /// A share can never round to zero: every winner of a layer contributed at least the layer's
    /// whole band, so layerPot >= winners. Six winners of a six-chip layer get exactly one each —
    /// if `share` could be 0 the first winner would take all six.
    function test_pot_share_is_never_zero() public {
        t.arrange(1, 0, 0x3f);
        for (uint8 i = 0; i < 6; i++) t.setHandContrib(i, 1);
        uint32[6] memory scores;
        for (uint8 i = 0; i < 6; i++) scores[i] = 50;

        uint32 before = _sum(t.chips());
        t.awardPots(scores);
        uint32[6] memory c = t.chips();
        assertEq(_sum(c) - before, 6, "a six-chip pot stays six");
        for (uint8 i = 0; i < 6; i++) {
            assertEq(c[i], 1, "the tightest layer still pays every winner one chip");
        }
    }

    // ------------------------------------------------------- real hands, production engine

    /// Every seat is short of the 20 BB, so both blinds post less than the nominal bet and the
    /// small blind calls all-in for 2 into a 20 bet. That is "an all-in smaller than a previous
    /// blind" at once; the invariant is checked after every single action.
    function test_real_hand_short_blind_conserves_every_step() public {
        _sealOnly();
        for (uint8 i = 0; i < 6; i++) t.setChips(i, 12);
        t.startHand();
        expectTotal = _sum(t.chips()) + _sumContrib();
        assertEq(expectTotal, 72, "six 12-chip stacks");

        uint256 steps;
        while (t.inProgress() && steps < 60) {
            _step();
            _checkInvariant("short-blind hand");
            steps++;
        }
        assertFalse(t.inProgress(), "hand finished");
        _checkInvariant("after showdown");
    }

    /// Randomized but deterministic: many hands of legal betting, side pots, short all-ins, folds by
    /// the largest contributor. After every transaction the invariant is re-read from chain state.
    /// Three independent tables, because a bust-out can end a table in a handful of hands.
    function test_real_hands_random_play_conserves() public {
        uint256 totalSteps;
        for (uint256 table = 0; table < 3; table++) {
            totalSteps += _runTable(0xC0FFEE + table * 7919);
        }
        emit log_named_uint("actions checked", totalSteps);
        emit log_named_uint("max contribution bands in a hand", maxBands);
        assertGt(totalSteps, 150, "the run actually played");
        assertGe(maxBands, 3, "the run produced real side pots, not heads-up pots");
    }

    function _runTable(uint256 seed) internal returns (uint256 steps) {
        vault = new D2Vault();
        t = new D2Harness(address(vault), address(0xB00D), address(this), 0, 0);
        _sealAndStart();
        expectTotal = TOTAL;

        for (uint16 hand = 0; hand < 45; hand++) {
            if (!t.inProgress()) {
                try t.startHand() {} catch {
                    break;
                }
            }
            uint256 guard;
            while (t.inProgress() && guard++ < 300) {
                seed = uint256(keccak256(abi.encode(seed, t.handNow(), guard, steps)));
                _stepSeed(seed);
                _checkInvariant("random hand");
                steps++;
            }
            assertFalse(t.inProgress(), "every hand resolves");
            _checkInvariant("between hands");

            // Keep the table alive and make stacks uneven (as a real game does after a split pot):
            // move chips from the biggest stack to the smallest, preserving the total. Short
            // stacks are what create the multi-band pots this test exists to check.
            _rebalance();

            // A side pot exists when the hand ended with at least three distinct positive
            // contribution levels. Track that at least one hand in the run had one, so the
            // conservation result is not a run of heads-up pots.
            uint16[6] memory seen;
            uint8 bands;
            for (uint8 i = 0; i < 6; i++) {
                uint16 c = t.contribOf(i);
                if (c == 0) continue;
                bool dup;
                for (uint8 j = 0; j < bands; j++) if (seen[j] == c) dup = true;
                if (!dup) seen[bands++] = c;
            }
            if (bands > maxBands) maxBands = bands;
        }
        assertEq(_sum(t.chips()), TOTAL, "chips conserved across every hand played");
    }

    uint8 internal maxBands;

    /// @dev Move half the spread from the richest seat to the poorest without changing the total.
    function _rebalance() internal {
        uint32[6] memory c = t.chips();
        uint8 hi;
        uint8 lo;
        for (uint8 i = 1; i < 6; i++) {
            if (c[i] > c[hi]) hi = i;
            if (c[i] < c[lo]) lo = i;
        }
        if (c[hi] <= c[lo] + 400) return;
        uint32 move = (c[hi] - c[lo]) / 2;
        t.setChips(hi, c[hi] - move);
        t.setChips(lo, c[lo] + move);
    }

    // ------------------------------------------------------------------ the bot

    function _step() internal {
        uint256 seed = uint256(keccak256(abi.encode(block.timestamp, t.handNow(), t.turnIndex())));
        _stepSeed(seed);
    }

    function _stepSeed(uint256 seed) internal {
        vm.warp(block.timestamp + 1);
        PromptTable.ActionState memory a = t.actionState();
        if (a.actor == 255) {
            if (a.street < 3) {
                t.advanceStreet();
            } else {
                t.showdown();
            }
            return;
        }

        uint16 toCall = a.streetContrib[a.actor] >= a.currentBet ? 0 : a.currentBet - a.streetContrib[a.actor];
        uint256 r = seed % 100;

        if (toCall == 0) {
            if (a.currentBet == 0) {
                if (r < 60) {
                    t.act(CHECK, NONE, REQ, RESP, SIG);
                } else if (r < 80) {
                    t.act(BET, THIRD, REQ, RESP, SIG);
                } else if (r < 95) {
                    t.act(BET, POT, REQ, RESP, SIG);
                } else {
                    t.act(FOLD, NONE, REQ, RESP, SIG);
                }
            } else if (a.canRaise[a.actor]) {
                t.act(RAISE, r < 70 ? POT : THIRD, REQ, RESP, SIG);
            } else {
                t.act(CHECK, NONE, REQ, RESP, SIG);
            }
        } else {
            bool canCover = uint256(a.streetContrib[a.actor]) + a.chips[a.actor] > a.currentBet;
            if (r < 60) {
                t.act(CALL, NONE, REQ, RESP, SIG);
            } else if (r < 75) {
                t.act(FOLD, NONE, REQ, RESP, SIG);
            } else if (r < 85 && a.canRaise[a.actor] && canCover) {
                t.act(RAISE, ALLIN, REQ, RESP, SIG);
            } else if (a.canRaise[a.actor] && canCover) {
                t.act(RAISE, POT, REQ, RESP, SIG);
            } else {
                t.act(CALL, NONE, REQ, RESP, SIG);
            }
        }
    }
}
