// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {console2} from "forge-std/console2.sol";
import {PromptTable} from "../../contracts/PromptTable.sol";
import {IPromptVault} from "../../contracts/interfaces/Types.sol";
import {HandEval} from "../../contracts/lib/HandEval.sol";
import {Cards} from "../../contracts/lib/Cards.sol";
import {MockTableBond} from "../../contracts/mocks/MockTableBond.sol";

/// @dev These harnesses deploy a PAID table (entryFee = 1), so they must name the wei bond it
///      requires: a paid table with no bond size is refused at construction (CONTRACT-V2-SPEC B.7).
uint256 constant HARNESS_BOND_WEI = 1 ether;

contract AVault is IPromptVault {
    address[] public lastWinners;
    uint16[] public lastBps;
    uint256 public settleCalls;

    function open(address, uint96, uint8) external {}
    function deposit(address) external {}

    function settle(address[] calldata winners, uint16[] calldata bps) external {
        settleCalls++;
        delete lastWinners;
        delete lastBps;
        for (uint256 i; i < winners.length; i++) {
            lastWinners.push(winners[i]);
            lastBps.push(bps[i]);
        }
    }

    function release(address) external {}
    function confiscate(address) external {}
    function refund(address) external {}
    function escape(address) external {}

    function state(address) external pure returns (uint8) {
        return 0; // ESCROW_OPEN
    }

    function winnersLen() external view returns (uint256) {
        return lastWinners.length;
    }
}

contract AHarness is PromptTable {
    constructor(
        address token,
        address vault,
        address op,
        address ref,
        address teeSigner,
        uint32 turnSeconds,
        uint64 regSeconds
    )
        PromptTable(
            token,
            vault,
            op,
            ref,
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
        for (uint8 i = 0; i < 6; i++) _chips[i] = c[i];
    }
    function setChips(uint8 seat, uint32 c) external { _chips[seat] = c; }
    function hInProgress() external view returns (bool) { return _h.inProgress; }
    function hBet() external view returns (uint16) { return _h.currentBet; }
    function hRaise() external view returns (uint16) { return _h.lastRaise; }
    function hStreet(uint8 s) external view returns (uint16) { return _h.streetContrib[s]; }
    function hCanRaise(uint8 s) external view returns (bool) { return _h.canRaise[s]; }
    function hActiveCount() external view returns (uint8) { return _h.activeCount; }
    function hAllIn(uint8 s) external view returns (bool) { return _h.allIn[s]; }
    function hButtonOf(uint16 hand) external view returns (uint8) { return _buttonOf(hand); }
    function hChain() external view returns (bytes32) { return _h.chain; }
    function hTurn() external view returns (uint16) { return _h.turn; }
}

contract AuditRegressions is Test {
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

    AHarness internal t;
    AVault internal vault;
    address internal referee;
    address[6] internal w;

    bytes32 internal constant REQ = keccak256("req");
    bytes32 internal constant RESP = keccak256("resp");
    bytes32 internal constant SIG = keccak256("sig");

    function setUp() public {
        vault = new AVault();
        referee = address(new MockTableBond());
        MockTableBond(referee).setBond(1 ether);
        t = new AHarness(address(0xdead), address(vault), address(this), referee, address(0x7EE), 30, 3600);
        for (uint8 i = 0; i < 6; i++) w[i] = address(uint160(0x1000 + i));
    }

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

    function _openDefault() internal {
        _registerAll();
        _seal();
        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) s[i] = 2500;
        t.setAllChips(s);
        t.startHand();
    }

    function _act(uint8 kind, uint8 size) internal {
        // `act` anchors the pair it is given; the bundle must reproduce it (ADR-0011).
        t.act(kind, size, REQ, RESP, SIG);
    }

    function _sum(uint32[6] memory c) internal pure returns (uint256 s) {
        for (uint8 i = 0; i < 6; i++) s += c[i];
    }

    function _sumContrib() internal view returns (uint256 s) {
        for (uint8 i = 0; i < 6; i++) s += t.contribOf(i);
    }

    // ------------------------------------------------------------------ 0. all-in freeze

    /// Every seat with chips is all-in => _firstActiveFrom() finds no seat and _resolveHand
    /// reverts ErrGameOver. The pot can never be paid and the table is stuck.
    function test_all_seats_allin_runs_out_and_pays() public {
        _registerAll();
        _seal();
        uint8 button = t.hButtonOf(1);
        uint8 other = uint8((uint256(button) + 1) % 6);

        uint32[6] memory s;
        s[button] = 7500;
        s[other] = 7500;
        t.setAllChips(s);
        t.startHand();

        // heads-up: button posts SB 10 and acts first
        assertEq(t.liveActor(), button);
        _act(RAISE, ALL_IN); // button all-in for 7500
        assertEq(t.liveActor(), other);
        _act(CALL, NONE); // other all-in for 7500

        uint32[6] memory c = t.chips();
        assertEq(c[button], 0);
        assertEq(c[other], 0);
        assertEq(t.liveStreet(), 3, "board should run out");
        assertTrue(t.hInProgress());

        // Regression: the button is snapshotted at the deal, so settlement no longer looks for a
        // seat that still has chips. An all-in field can be paid.
        t.showdown();
        assertFalse(t.hInProgress(), "the hand resolved");
        uint32[6] memory paid = t.chips();
        uint256 total;
        for (uint8 i = 0; i < 6; i++) total += paid[i];
        assertEq(total, 15000, "every chip came back out of the pot");
        assertTrue(paid[button] > 0 || paid[other] > 0, "a player was paid");
        assertTrue(t.buttonNow() < 6, "the button view survives an all-in field");
    }

    /// Six-way all-in on the first hand: same revert, 15,000 chips stuck.
    function test_BUG_six_way_allin_freezes_the_pot() public {
        _openDefault();
        uint256 guard;
        while (t.hInProgress() && guard++ < 12) {
            uint8 a = t.liveActor();
            if (a == 255) break;
            if (t.hBet() == 0 && t.liveStreet() > 0) break;
            bool canAdd = uint256(t.hStreet(a)) + t.chips()[a] > t.hBet();
            if (canAdd) _act(RAISE, ALL_IN);
            else _act(CALL, NONE);
        }
        uint32[6] memory c = t.chips();
        uint32 sum;
        for (uint8 i = 0; i < 6; i++) sum += c[i];
        console2.log("chips left", sum);
        assertEq(sum, 0, "everyone is all-in");
        t.showdown();
        assertFalse(t.hInProgress(), "a six-way all-in resolves");
        uint32[6] memory afterShove = t.chips();
        uint256 back;
        for (uint8 i = 0; i < 6; i++) back += afterShove[i];
        assertEq(back, 15000, "no chip stuck in the pot");
    }

    // ------------------------------------------------------------------ 1. all-in actor

    /// POKER-F2 (was test_BUG_allin_small_blind_is_folded_by_timeout): when the blinds put every
    /// live seat all-in, nobody is handed a turn. No `act`, no timeout can fold an all-in seat;
    /// the board runs out and showdown pays the best hand.
    function test_an_all_in_seat_is_never_handed_a_turn() public {
        _registerAll();
        _seal();
        uint8 button = t.hButtonOf(1);
        uint8 other = uint8((uint256(button) + 1) % 6);

        uint32[6] memory s;
        s[button] = 10; // posts SB, all-in
        s[other] = 20;  // posts BB, all-in
        t.setAllChips(s);
        t.startHand();

        assertTrue(t.hAllIn(button) && t.hAllIn(other), "precondition: both seats all-in");
        assertEq(t.liveActor(), 255, "no seat is handed the turn");
        assertEq(t.liveStreet(), 3, "the board runs out");

        vm.expectRevert(PromptTable.ErrRoundOver.selector);
        t.actTimeout(); // the clock cannot fold anyone
        vm.expectRevert(PromptTable.ErrRoundOver.selector);
        _act(FOLD, NONE); // nor can the operator

        t.showdown();
        assertFalse(t.hInProgress(), "hand resolved at showdown");
        assertFalse(t.foldedOf(button), "the all-in seat was never folded");
        assertEq(_sum(t.chips()), 30, "chips conserved");
    }

    // ------------------------------------------------------------------ 2. settlement ties

    // The tie-split property is vacuous in this build: there is no player payout at all. The
    // whole escrow is named to the operator at settle(), so 60/30/10 and the tie-sharing rule
    // below it have no subject. `test_settle_tie_is_shared` is deleted with the rank/payout
    // machinery (BATCH 1, ADR-0009).

    // ------------------------------------------------------------------ 3. voidHand horizon
    // ------------------------------------------------------------------ 4. betting invariants

    /// D-3: with a short BB the field calls 10, not the 20 the BB represents.
    function test_short_big_blind_keeps_the_bring_in() public {
        _registerAll();
        _seal();
        uint8 button = t.hButtonOf(1);
        uint8 sb = uint8((uint256(button) + 1) % 6);
        uint8 bb = uint8((uint256(button) + 2) % 6);
        uint8 utg = uint8((uint256(button) + 3) % 6);

        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) s[i] = 2500;
        s[bb] = 5;
        t.setAllChips(s);
        t.startHand();

        assertEq(t.hStreet(bb), 5);
        assertEq(t.liveActor(), utg);
        _act(CALL, NONE);
        // Regression: a short big blind must not discount the bring-in for the field.
        assertEq(t.hStreet(utg), 20, "UTG calls the full 20 blind");
        (uint16 sbu, uint16 bbu,) = t.levelOf(1);
        assertEq(bbu, 20);
        assertEq(sbu, 10);
    }

    /// P-01 (CANRAISE-1). A blind that takes a seat's last chips makes that seat all-in, so
    /// `actionState().canRaise` must say false for it. `_resetHand` sets `canRaise = !folded`
    /// BEFORE the antes and blinds post, and `startHand` never recomputed it afterwards, so the
    /// published menu offered a raise to a seat with 0 chips — a prompt could propose a move the
    /// chain refuses and the table would burn the turn on a timeout.
    ///
    /// MANUFACTURED STATE: the stack is seeded with `setChips` (a sub-blind stack cannot be reached
    /// inside 45 hands from 2_500; folding every hand costs at most a blind). Everything the finding
    /// is about — the posts, the all-in marking, the published flag — runs the production path:
    /// the test writes no `_h.canRaise` entry itself.
    function test_a_blind_emptied_seat_is_published_cannot_raise() public {
        _registerAll();
        _seal();
        uint8 button = t.hButtonOf(1);
        uint8 sb = uint8((uint256(button) + 1) % 6);
        uint8 bb = uint8((uint256(button) + 2) % 6);

        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) s[i] = 2500;
        s[bb] = 20; // exactly the level-1 big blind: the post takes the last chip
        t.setAllChips(s);
        t.startHand();

        PromptTable.ActionState memory a = t.actionState();
        assertEq(a.chips[bb], 0, "the blind took the seat's last chip");
        assertEq(a.streetContrib[bb], 20, "and it was the full nominal blind, not a short one");
        assertTrue(a.allIn[bb], "the table knows the seat is all-in");
        assertFalse(a.canRaise[bb], "P-01: a 0-chip seat must not be published as able to raise");
        assertFalse(t.hCanRaise(bb), "and the internal flag agrees with what the prompt reads");

        // The other direction: the fix must not suppress a seat that still has chips behind.
        assertEq(a.chips[sb], 2490, "the small blind kept its stack");
        assertFalse(a.allIn[sb], "and is not all-in");
        assertTrue(a.canRaise[sb], "P-01: a live seat with chips behind may still raise");
    }

    /// Invariants over random legal play: conservation, no folded+allin seat, no actor that is
    /// folded or all-in, no negative/overflowed contributions.
    function test_fuzz_conservation_and_actor_legality() public {
        for (uint256 seed = 1; seed <= 12; seed++) {
            _runRandomGame(seed);
        }
    }

    function _runRandomGame(uint256 seed) internal {
        setUp();
        _registerAll();
        _seal();
        uint32[6] memory s;
        for (uint8 i = 0; i < 6; i++) s[i] = 2500;
        t.setAllChips(s);

        uint256 r = seed;
        uint256 actions;
        uint16 lastHand;
        uint256 freezes;
        for (uint16 hand = 1; hand <= 45; hand++) {
            uint8 aliveSeats;
            for (uint8 i = 0; i < 6; i++) if (t.chips()[i] > 0) aliveSeats++;
            if (aliveSeats < 2) break;
            t.startHand();
            lastHand = t.handNow();
            uint256 guard;
            while (guard++ < 400) {
                if (!t.hInProgress()) break;
                uint8 actor = t.liveActor();
                if (actor == 255) {
                    if (t.liveStreet() < 3) { t.advanceStreet(); continue; }
                    // known Critical: all-in table cannot resolve
                    uint32[6] memory cc = t.chips();
                    bool anyChips;
                    for (uint8 i = 0; i < 6; i++) if (cc[i] > 0) anyChips = true;
                    if (!anyChips) { freezes++; break; }
                    t.showdown();
                    break;
                }
                // actor legality
                assertFalse(t.foldedOf(actor), "actor is folded");
                assertFalse(t.hAllIn(actor), "actor is all-in");
                assertEq(t.chips()[actor] > 0, true, "actor has no chips");

                r = uint256(keccak256(abi.encode(r)));
                uint16 toCall = t.hBet() - t.hStreet(actor);
                bool canRaise = t.hCanRaise(actor)
                    && uint256(t.hStreet(actor)) + t.chips()[actor] > t.hBet();
                uint8 pick = uint8(r % 100);
                uint8 size = uint8((r >> 8) % 4);
                if (toCall > 0) {
                    if (pick < 25 || !canRaise) {
                        if (pick < 25) _act(FOLD, NONE);
                        else _act(CALL, NONE);
                    } else if (pick < 65) {
                        _act(CALL, NONE);
                    } else {
                        _act(RAISE, size);
                    }
                } else if (t.hBet() == 0) {
                    if (pick < 55) _act(CHECK, NONE);
                    else if (pick < 65) _act(FOLD, NONE);
                    else _act(BET, size);
                } else {
                    if (pick < 80 || !canRaise) _act(CHECK, NONE);
                    else _act(RAISE, size);
                }
                actions++;

                // state invariants
                uint32[6] memory c = t.chips();
                uint8 live;
                for (uint8 i = 0; i < 6; i++) {
                    if (!t.foldedOf(i)) live++;
                }
                assertEq(t.hActiveCount(), live, "activeCount drift");
                if (t.hInProgress()) {
                    for (uint8 i = 0; i < 6; i++) {
                        assertGe(t.hBet(), t.hStreet(i), "currentBet below a contribution");
                        assertLe(t.hStreet(i), t.contribOf(i), "street contrib above hand contrib");
                    }
                    assertEq(_sum(c) + _sumContrib(), 15000, "chips+contrib conserved mid-hand");
                    for (uint8 i = 0; i < 6; i++) {
                        assertFalse(t.foldedOf(i) && t.hAllIn(i), "folded and all-in");
                    }
                } else {
                    assertEq(_sum(c), 15000, "chips conserved at hand end");
                }
            }
            if (freezes > 0) break;
            if (!t.hInProgress()) {
                assertEq(_sum(t.chips()), 15000, "chips conserved between hands");
            }
        }
        assertGt(actions, 0);
        console2.log("seed", seed);
        console2.log("last hand", lastHand);
        console2.log("actions", actions);
        console2.log("freezes", freezes);
        uint32[6] memory c = t.chips();
        if (t.hInProgress()) assertEq(_sum(c) + _sumContrib(), 15000);
        else assertEq(_sum(c), 15000);
    }

    // ------------------------------------------------------------------ 4b. full distance

    /// Small-bet random play all the way to hand 45, then settle. Asserts the payout split is
    /// well formed and the stacks add up.
    function test_fuzz_full_distance_to_settlement() public {
        uint256 settled;
        for (uint256 seed = 100; seed < 106; seed++) {
            setUp();
            _registerAll();
            _seal();
            uint32[6] memory s;
            for (uint8 i = 0; i < 6; i++) s[i] = 2500;
            t.setAllChips(s);

            uint256 r = seed;
            for (uint16 hand = 1; hand <= 45; hand++) {
                uint8 aliveSeats;
                for (uint8 i = 0; i < 6; i++) if (t.chips()[i] > 0) aliveSeats++;
                if (aliveSeats < 2) break;
                t.startHand();
                uint256 guard;
                while (guard++ < 400) {
                    if (!t.hInProgress()) break;
                    uint8 actor = t.liveActor();
                    if (actor == 255) {
                        if (t.liveStreet() < 3) { t.advanceStreet(); continue; }
                        uint32[6] memory cc = t.chips();
                        bool anyChips;
                        for (uint8 i = 0; i < 6; i++) if (cc[i] > 0) anyChips = true;
                        if (!anyChips) break; // known freeze
                        t.showdown();
                        break;
                    }
                    r = uint256(keccak256(abi.encode(r)));
                    uint16 toCall = t.hBet() - t.hStreet(actor);
                    bool canRaise = t.hCanRaise(actor)
                        && uint256(t.hStreet(actor)) + t.chips()[actor] > t.hBet();
                    uint8 pick = uint8(r % 100);
                    if (toCall > 0) {
                        if (pick < 12) _act(FOLD, NONE);
                        else if (pick < 85 || !canRaise) _act(CALL, NONE);
                        else _act(RAISE, THIRD);
                    } else if (t.hBet() == 0) {
                        if (pick < 70) _act(CHECK, NONE);
                        else if (pick < 78) _act(FOLD, NONE);
                        else _act(BET, THIRD);
                    } else {
                        if (pick < 92 || !canRaise) _act(CHECK, NONE);
                        else _act(RAISE, THIRD);
                    }
                    uint32[6] memory c = t.chips();
                    if (t.hInProgress()) {
                        assertEq(_sum(c) + _sumContrib(), 15000, "conserved mid-hand");
                    } else {
                        assertEq(_sum(c), 15000, "conserved at hand end");
                    }
                }
                if (!t.hInProgress()) assertEq(_sum(t.chips()), 15000);
            }
            if (t.hInProgress()) continue; // froze; counted elsewhere
            if (t.handCount() < 45) {
                // game ended early: one seat left
                uint8 aliveSeats;
                for (uint8 i = 0; i < 6; i++) if (t.chips()[i] > 0) aliveSeats++;
                assertEq(aliveSeats, 1, "ended early only with one seat");
            }
            for (uint16 h = 1; h <= t.handCount(); h++) {
                t.anchorHand(h, keccak256(abi.encode("bundle", h)));
            }
            t.settle();
            settled++;
            assertEq(vault.settleCalls(), 1);
            assertEq(vault.winnersLen(), 1, "settlement names exactly one payee");
            assertEq(vault.lastWinners(0), address(this), "the operator takes the whole escrow");
            assertEq(vault.lastBps(0), 10_000, "no split, no rake");
            uint32 total;
            for (uint8 i = 0; i < 6; i++) total += t.chips()[i];
            assertEq(total, 15000, "chips conserved at settle");
        }
        assertEq(settled, 6, "every seed settled");
    }

    // ------------------------------------------------------------------ 5. hand eval differential

    function test_handeval_matches_independent_reference() public pure {
        uint8[7][6] memory cases = [
            // wheel straight A-2-3-4-5 (A♣ 2♣ 3♦ 4♥ 5♠) + K♣ 9♦
            [uint8(48), 0, 5, 10, 15, 44, 29],
            // 5-high straight flush in clubs + K♣ 9♦
            [uint8(48), 0, 4, 8, 12, 44, 29],
            // board plays A K Q J T, hero holds 2♣ 3♦
            [uint8(48), 44, 40, 36, 32, 0, 5],
            // three pairs AA KK QQ + 2♣
            [uint8(48), 49, 44, 45, 40, 41, 0],
            // quads 2222 + A K 3
            [uint8(0), 1, 2, 3, 48, 44, 8],
            // two trips 333 444 + 2
            [uint8(8), 9, 10, 12, 13, 14, 0]
        ];
        for (uint256 i; i < cases.length; i++) {
            uint32 got = HandEval.score(cases[i]);
            uint32 want = _ref7(cases[i]);
            assertEq(got, want, "score mismatch");
        }
    }

    function test_handeval_random_differential() public pure {
        uint256 r = 12345;
        for (uint256 n; n < 400; n++) {
            uint8[7] memory cards;
            uint256 k;
            while (k < 7) {
                r = uint256(keccak256(abi.encode(r)));
                uint8 c = uint8(r % 52);
                bool dup;
                for (uint256 j; j < k; j++) if (cards[j] == c) dup = true;
                if (!dup) { cards[k] = c; k++; }
            }
            assertEq(HandEval.score(cards), _ref7(cards), "random mismatch");
        }
    }

    // Independent reference: enumerate the 21 five-card subsets.
    function _ref7(uint8[7] memory cards) internal pure returns (uint32 best) {
        bool first = true;
        for (uint8 a = 0; a < 7; a++) {
            for (uint8 b = a + 1; b < 7; b++) {
                for (uint8 c = b + 1; c < 7; c++) {
                    for (uint8 d = c + 1; d < 7; d++) {
                        for (uint8 e = d + 1; e < 7; e++) {
                            uint8[5] memory h = [cards[a], cards[b], cards[c], cards[d], cards[e]];
                            uint32 sc = _ref5(h);
                            if (first || sc > best) { best = sc; first = false; }
                        }
                    }
                }
            }
        }
    }

    function _ref5(uint8[5] memory h) internal pure returns (uint32) {
        uint8[13] memory cnt;
        for (uint8 i; i < 5; i++) cnt[h[i] >> 2]++;
        bool flush = true;
        for (uint8 i = 1; i < 5; i++) if ((h[i] & 3) != (h[0] & 3)) flush = false;

        // straight
        int8 high = -1;
        for (int8 s = 12; s >= 4; s--) {
            bool ok = true;
            for (int8 k = 0; k < 5; k++) if (cnt[uint8(s - k)] == 0) ok = false;
            if (ok) { high = s; break; }
        }
        if (high < 0 && cnt[12] > 0 && cnt[0] > 0 && cnt[1] > 0 && cnt[2] > 0 && cnt[3] > 0) high = 3;

        // groups sorted by (count desc, rank desc)
        uint8[5] memory gr; // ranks
        uint8[5] memory gc; // counts
        uint8 n;
        for (int8 rr = 12; rr >= 0; rr--) {
            if (cnt[uint8(rr)] > 0) {
                gr[n] = uint8(rr);
                gc[n] = cnt[uint8(rr)];
                n++;
            }
        }
        for (uint8 i; i < n; i++) {
            for (uint8 j = i + 1; j < n; j++) {
                if (gc[j] > gc[i] || (gc[j] == gc[i] && gr[j] > gr[i])) {
                    (gr[i], gr[j]) = (gr[j], gr[i]);
                    (gc[i], gc[j]) = (gc[j], gc[i]);
                }
            }
        }

        if (high >= 0 && flush) return _pk(8, uint8(high) + 2, 0, 0, 0, 0);
        if (gc[0] == 4) return _pk(7, gr[0] + 2, gr[1] + 2, 0, 0, 0);
        if (gc[0] == 3 && gc[1] == 2) return _pk(6, gr[0] + 2, gr[1] + 2, 0, 0, 0);
        if (flush) {
            // top five of the suit: all five cards are the flush
            uint8[5] memory rk;
            for (uint8 i; i < 5; i++) rk[i] = h[i] >> 2;
            _sortDesc(rk);
            return _pk(5, rk[0] + 2, rk[1] + 2, rk[2] + 2, rk[3] + 2, rk[4] + 2);
        }
        if (high >= 0) return _pk(4, uint8(high) + 2, 0, 0, 0, 0);
        if (gc[0] == 3) return _pk(3, gr[0] + 2, gr[1] + 2, gr[2] + 2, 0, 0);
        if (gc[0] == 2 && gc[1] == 2) return _pk(2, gr[0] + 2, gr[1] + 2, gr[2] + 2, 0, 0);
        if (gc[0] == 2) return _pk(1, gr[0] + 2, gr[1] + 2, gr[2] + 2, gr[3] + 2, 0);
        return _pk(0, gr[0] + 2, gr[1] + 2, gr[2] + 2, gr[3] + 2, gr[4] + 2);
    }

    function _sortDesc(uint8[5] memory a) internal pure {
        for (uint8 i = 1; i < 5; i++) {
            uint8 j = i;
            while (j > 0 && a[j] > a[j - 1]) {
                (a[j], a[j - 1]) = (a[j - 1], a[j]);
                j--;
            }
        }
    }

    function _pk(uint32 cat, uint8 a, uint8 b, uint8 c, uint8 d, uint8 e) internal pure returns (uint32) {
        return (cat << 20) | (uint32(a) << 16) | (uint32(b) << 12) | (uint32(c) << 8) | (uint32(d) << 4) | uint32(e);
    }

    // ------------------------------------------------------------------ 6. cards

    function test_cards_indices_and_permutation() public pure {
        for (uint16 hand = 1; hand <= 60; hand++) {
            for (uint256 sd; sd < 3; sd++) {
                uint256 seed = uint256(keccak256(abi.encode("seed", sd)));
                uint8[52] memory d = Cards.deckFor(seed, hand);
                bool[52] memory seen;
                for (uint8 i; i < 52; i++) {
                    assertFalse(seen[d[i]], "duplicate card in deck");
                    seen[d[i]] = true;
                }
                bool[52] memory used;
                for (uint8 seat; seat < 6; seat++) {
                    (uint8 c0, uint8 c1) = Cards.hole(seed, hand, seat);
                    assertEq(c0, d[2 * seat]);
                    assertEq(c1, d[2 * seat + 1]);
                    assertFalse(used[c0] || used[c1], "hole collision");
                    used[c0] = true;
                    used[c1] = true;
                }
                uint8[5] memory b = Cards.board(seed, hand);
                for (uint8 i; i < 5; i++) {
                    assertEq(b[i], d[12 + i]);
                    assertFalse(used[b[i]], "board collides with a hole card");
                    used[b[i]] = true;
                }
            }
        }
    }

    // ------------------------------------------------------------------ 7. clock

    /// The clock lives in startHand/act: there is no beginTurn to call, and `act` owns the turn
    /// counter. A deadline is inclusive for `act` and exclusive for the permissionless timeout.
    function test_clock_paths() public {
        _openDefault();
        assertGt(t.liveDeadline(), block.timestamp, "startHand arms the first deadline");
        assertEq(t.liveDeadline(), block.timestamp + t.TURN_SECONDS(), "the deploy clock arms the first deadline");

        vm.warp(block.timestamp + t.TURN_SECONDS() + 1);
        vm.expectRevert(PromptTable.ErrTurnExpired.selector);
        t.act(FOLD, NONE, REQ, RESP, SIG);
        t.actTimeout();
        assertGt(t.liveDeadline(), block.timestamp, "the next actor's clock is armed");

        // deadline is inclusive for act
        vm.warp(block.timestamp + t.TURN_SECONDS());
        _act(FOLD, NONE);
    }

    /// A forced timeout is a leaf: the hand's rolling chain moves when the clock moves.
    function test_timeout_produces_a_leaf() public {
        _openDefault();
        assertEq(t.hChain(), bytes32(0), "a fresh hand starts empty");
        vm.warp(block.timestamp + 61);
        t.actTimeout();
        assertTrue(t.hChain() != bytes32(0), "the timeout was chained");
        assertEq(t.hTurn(), 1);
    }

    // ------------------------------------------- 8. the anchored pair is what the chain recorded

    /// RV-1's replacement: `act` no longer reads a receipt, so the binding that remains is that
    /// the hash pair it anchors is exactly the pair the leaf carries. A bundle that disagrees
    /// with the anchored root is F1–F4 evidence (ADR-0011).
    function test_the_anchored_pair_is_the_leaf_the_chain_recorded() public {
        _openDefault();
        uint8 actor = t.liveActor();
        bytes32 before = t.hChain();

        _act(CALL, NONE);

        bytes32 leaf = keccak256(
            abi.encode(REQ, RESP, t.MODEL_ID(), t.PARAMS_HASH(), uint16(1), actor, uint8(CALL), uint8(NONE), SIG)
        );
        assertEq(t.hChain(), keccak256(abi.encode(before, leaf)), "the leaf is the anchored pair");
    }

    /// A hand that has ended has no actor: `act` is not a turn, it is a revert.
    function test_act_after_the_hand_ends_reverts() public {
        _openDefault();
        for (uint8 i = 0; i < 5; i++) {
            _act(FOLD, NONE);
        }
        assertFalse(t.hInProgress(), "five folds leave one live seat");
        assertEq(t.chainOf(1) != bytes32(0), true, "the hand root is anchored at hand end");

        vm.expectRevert(PromptTable.ErrNotPlaying.selector);
        _act(CHECK, NONE);
    }
}
