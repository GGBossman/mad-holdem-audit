// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Test} from "forge-std/Test.sol";
import {HandEval} from "../../contracts/lib/HandEval.sol";
import {EvalVectors} from "../fixtures/EvalVectors.sol";

contract HandEvalTest is Test {
    function _c(string memory s) internal pure returns (uint8) {
        bytes memory b = bytes(s);
        uint8 rank;
        bytes1 r = b[0];
        if (r == "A") rank = 12;
        else if (r == "K") rank = 11;
        else if (r == "Q") rank = 10;
        else if (r == "J") rank = 9;
        else if (r == "T") rank = 8;
        else rank = uint8(r) - 50; // '2'..'9'
        bytes1 st = b[1];
        uint8 suit = st == "c" ? 0 : st == "d" ? 1 : st == "h" ? 2 : 3;
        return rank * 4 + suit;
    }

    function _score(string[7] memory cards) internal pure returns (uint32) {
        uint8[7] memory c;
        for (uint8 i = 0; i < 7; i++) {
            c[i] = _c(cards[i]);
        }
        return HandEval.score(c);
    }

    function testCategoriesByEye() public {
        // Straight flush, royal.
        assertEq(_score(["As", "Ks", "Qs", "Js", "Ts", "2c", "3d"]), uint32((8 << 20) | (14 << 16)));
        // Wheel straight flush: ace plays low, the straight is five-high.
        assertEq(_score(["5s", "4s", "3s", "2s", "As", "Kh", "Qd"]), uint32((8 << 20) | (5 << 16)));
        // Quads with a king kicker.
        assertEq(_score(["Ah", "Ad", "Ac", "As", "Kh", "2d", "3c"]), uint32((7 << 20) | (14 << 16) | (13 << 12)));
        // Full house, aces full of kings.
        assertEq(_score(["Ah", "Ad", "Ac", "Kh", "Kd", "2c", "3s"]), uint32((6 << 20) | (14 << 16) | (13 << 12)));
        // Flush, ace high.
        assertEq(
            _score(["Ah", "Jh", "9h", "5h", "2h", "Kd", "Qc"]),
            uint32((5 << 20) | (14 << 16) | (11 << 12) | (9 << 8) | (5 << 4) | 2)
        );
        // Wheel straight: five-high, not ace-high.
        assertEq(_score(["5h", "4d", "3c", "2s", "Ah", "Kd", "Qc"]), uint32((4 << 20) | (5 << 16)));
        // Trips with two kickers.
        assertEq(
            _score(["7h", "7d", "7c", "As", "Kd", "2c", "3s"]),
            uint32((3 << 20) | (7 << 16) | (14 << 12) | (13 << 8))
        );
        // Two pair, aces and kings, queen kicker.
        assertEq(
            _score(["Ah", "Ad", "Kh", "Kd", "Qc", "2c", "3s"]),
            uint32((2 << 20) | (14 << 16) | (13 << 12) | (12 << 8))
        );
        // One pair, aces, K Q J kickers.
        assertEq(
            _score(["Ah", "Ad", "Kh", "Qd", "Jc", "2c", "3s"]),
            uint32((1 << 20) | (14 << 16) | (13 << 12) | (12 << 8) | (11 << 4))
        );
        // High card, ace-high.
        assertEq(
            _score(["Ah", "Kd", "9h", "7d", "5c", "3c", "2s"]),
            uint32((0 << 20) | (14 << 16) | (13 << 12) | (9 << 8) | (7 << 4) | 5)
        );
    }

    /// A seven-card hand beats the same five-card core: the best five of seven wins.
    function testBestFiveOfSevenWins() public {
        // Board is a flush; one hole card adds a straight flush.
        uint32 withStraightFlush = _score(["9h", "8h", "7h", "6h", "5h", "Ah", "2c"]);
        assertEq(withStraightFlush >> 20, 8);
    }

    /// A kicker decides; a lower kicker must score lower.
    function testKickerOrdering() public {
        uint32 acesQueens = _score(["Ah", "Ad", "Kh", "Qd", "Jc", "2c", "3s"]);
        uint32 acesJacks = _score(["Ah", "Ad", "Kh", "Jd", "Tc", "2c", "3s"]);
        assertGt(acesQueens, acesJacks);
    }

    /// The production entry point is `score7(uint8,uint8,uint40)` in a separately deployed library
    /// (PromptTable evicts the evaluator from its 24,576-byte budget). The packed form must score
    /// every fixture vector exactly as the inlined array overload does, or the chain prices hands
    /// differently than these tests do.
    function testPackedEntryMatchesArrayOverloadOnEveryVector() public pure {
        bytes memory data = EvalVectors.DATA;
        for (uint256 v = 0; v < EvalVectors.COUNT; v++) {
            uint8[7] memory cards;
            for (uint8 i = 0; i < 7; i++) {
                cards[i] = uint8(data[v * 11 + i]);
            }
            uint8[5] memory board = [cards[2], cards[3], cards[4], cards[5], cards[6]];
            uint40 packed = _pack(board);
            assertEq(
                HandEval.score7(cards[0], cards[1], packed),
                HandEval.score7(cards[0], cards[1], board),
                "packed entry diverges from the inlined overload"
            );
        }
    }

    /// The packing the table uses (`PromptTable._packBoard`): card i in byte i, low byte first.
    function _pack(uint8[5] memory b) internal pure returns (uint40) {
        return uint40(b[0]) | (uint40(b[1]) << 8) | (uint40(b[2]) << 16) | (uint40(b[3]) << 24)
            | (uint40(b[4]) << 32);
    }

    /// 500 vectors produced by an independent implementation (tools/gen_eval_vectors.py) and
    /// cross-checked against `treys`. Any disagreement is a stop-the-line bug (BUILD-SPEC 3.3).
    function testFixtureVectors() public pure {
        bytes memory data = EvalVectors.DATA;
        assertEq(data.length, EvalVectors.COUNT * 11);
        for (uint256 v = 0; v < EvalVectors.COUNT; v++) {
            uint8[7] memory cards;
            for (uint8 i = 0; i < 7; i++) {
                cards[i] = uint8(data[v * 11 + i]);
            }
            uint32 want;
            for (uint8 i = 0; i < 4; i++) {
                want = (want << 8) | uint8(data[v * 11 + 7 + i]);
            }
            uint32 got = HandEval.score(cards);
            assertEq(got, want, "fixture vector");
        }
    }
}
