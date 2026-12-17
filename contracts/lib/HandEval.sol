// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

/// @title HandEval — best-five-of-seven, packed score, per docs/BUILD-SPEC.md 3.3.
/// @notice score = category << 20 | k0<<16 | k1<<12 | k2<<8 | k3<<4 | k4, where k0..k4 are rank
///         values 2..14 in descending significance and unused slots are 0. Higher wins.
///         rank index r in a card is 0 (deuce) .. 12 (ace); rank value = r + 2.
library HandEval {
    uint32 internal constant CAT_HIGH = 0;
    uint32 internal constant CAT_PAIR = 1;
    uint32 internal constant CAT_TWO_PAIR = 2;
    uint32 internal constant CAT_TRIPS = 3;
    uint32 internal constant CAT_STRAIGHT = 4;
    uint32 internal constant CAT_FLUSH = 5;
    uint32 internal constant CAT_FULL_HOUSE = 6;
    uint32 internal constant CAT_QUADS = 7;
    uint32 internal constant CAT_STRAIGHT_FLUSH = 8;

    /// @notice Production entry point. `external` is load-bearing: it puts the evaluator in this
    ///         library's own deployed code, reached by DELEGATECALL, instead of inlining ~2.1 kB
    ///         into every caller. The table passes the board packed (`PromptTable._packBoard`) so
    ///         the call is three static words rather than an ABI-encoded array.
    function score7(uint8 c0, uint8 c1, uint40 packed) external pure returns (uint32) {
        // The board is packed little-endian (card i in byte i, PromptTable._packBoard); `bytes5`
        // indexes big-endian, and `uint40` -> `bytes5` is a same-width reinterpretation while
        // `bytes1` -> `uint8` is widening, so the unpacking needs no truncating cast.
        bytes5 raw = bytes5(packed);
        uint8[7] memory cards = [
            c0,
            c1,
            uint8(raw[4]),
            uint8(raw[3]),
            uint8(raw[2]),
            uint8(raw[1]),
            uint8(raw[0])
        ];
        return score(cards);
    }

    /// @dev Inlined overload, retained for harnesses that want the array form without a link step.
    ///      Nothing in PromptTable calls it, so it costs the table no bytecode (an uncalled internal
    ///      function is not inlined); it is the reference the packed entry is tested against.
    function score7(uint8 c0, uint8 c1, uint8[5] memory board) internal pure returns (uint32) {
        uint8[7] memory cards = [c0, c1, board[0], board[1], board[2], board[3], board[4]];
        return score(cards);
    }

    function score(uint8[7] memory cards) internal pure returns (uint32) {
        uint8[13] memory rankCount;
        uint8[4] memory suitCount;
        uint16 rankMask;
        uint16[4] memory suitMask;

        for (uint8 i = 0; i < 7; i++) {
            uint8 r = cards[i] >> 2;
            uint8 s = cards[i] & 3;
            rankCount[r] += 1;
            suitCount[s] += 1;
            rankMask |= uint16(1) << r;
            suitMask[s] |= uint16(1) << r;
        }

        // Straight flush, highest suit wins if two exist (only one suit can have 5+ of 7 cards,
        // but the loop is harmless and keeps the code total).
        for (uint8 s = 0; s < 4; s++) {
            if (suitCount[s] >= 5) {
                (bool ok, uint8 highIdx) = _straightHigh(suitMask[s]);
                if (ok) return _pack(CAT_STRAIGHT_FLUSH, highIdx + 2, 0, 0, 0, 0);
            }
        }

        // Quads.
        for (int8 r = 12; r >= 0; r--) {
            if (rankCount[uint8(r)] == 4) {
                uint8 kicker = _highestExcluding(rankCount, uint8(r), 1);
                return _pack(CAT_QUADS, uint8(r) + 2, kicker + 2, 0, 0, 0);
            }
        }

        // Full house.
        int8 trip = _highestAtLeast(rankCount, 3);
        if (trip >= 0) {
            int8 pair = _highestAtLeastExcluding(rankCount, 2, uint8(trip));
            if (pair >= 0) {
                return _pack(CAT_FULL_HOUSE, uint8(trip) + 2, uint8(pair) + 2, 0, 0, 0);
            }
        }

        // Flush.
        for (uint8 s = 0; s < 4; s++) {
            if (suitCount[s] >= 5) {
                uint8[5] memory top = _topN(suitMask[s], 5);
                return _pack(CAT_FLUSH, top[0] + 2, top[1] + 2, top[2] + 2, top[3] + 2, top[4] + 2);
            }
        }

        // Straight.
        (bool sOk, uint8 sHigh) = _straightHigh(rankMask);
        if (sOk) return _pack(CAT_STRAIGHT, sHigh + 2, 0, 0, 0, 0);

        // Trips.
        if (trip >= 0) {
            uint8 k1 = _highestExcluding(rankCount, uint8(trip), 1);
            uint8 k2 = _highestExcluding(rankCount, uint8(trip), 2);
            // k2 must skip the same trip rank and the first kicker's rank is counted once; the
            // helper counts occurrences, so asking for the 2nd highest outside the trip rank is
            // correct even when two kickers share a rank.
            return _pack(CAT_TRIPS, uint8(trip) + 2, k1 + 2, k2 + 2, 0, 0);
        }

        // Two pair.
        int8 p1 = _highestAtLeast(rankCount, 2);
        if (p1 >= 0) {
            int8 p2 = _highestAtLeastExcluding(rankCount, 2, uint8(p1));
            if (p2 >= 0) {
                uint8 kicker = _highestExcludingTwo(rankCount, uint8(p1), uint8(p2));
                return _pack(CAT_TWO_PAIR, uint8(p1) + 2, uint8(p2) + 2, kicker + 2, 0, 0);
            }
            uint8[5] memory kickers = _topNExcludingRank(rankMask, uint8(p1), 3);
            return _pack(CAT_PAIR, uint8(p1) + 2, kickers[0] + 2, kickers[1] + 2, kickers[2] + 2, 0);
        }

        uint8[5] memory high = _topN(rankMask, 5);
        return _pack(CAT_HIGH, high[0] + 2, high[1] + 2, high[2] + 2, high[3] + 2, high[4] + 2);
    }

    /// @dev Straight detection over a rank bitmask (bit r = rank index r present).
    ///      Returns the index of the highest card of the straight (wheel returns index 3 = five).
    function _straightHigh(uint16 mask) private pure returns (bool, uint8) {
        for (int8 h = 12; h >= 4; h--) {
            uint16 need = uint16(0x1F) << uint8(h - 4);
            if (mask & need == need) return (true, uint8(h));
        }
        // Wheel: A,2,3,4,5 -> bits 12,0,1,2,3.
        uint16 wheel = (uint16(1) << 12) | 0x000F;
        if (mask & wheel == wheel) return (true, 3);
        return (false, 0);
    }

    function _highestAtLeast(uint8[13] memory counts, uint8 atLeast) private pure returns (int8) {
        for (int8 r = 12; r >= 0; r--) {
            if (counts[uint8(r)] >= atLeast) return r;
        }
        return -1;
    }

    function _highestAtLeastExcluding(uint8[13] memory counts, uint8 atLeast, uint8 exclude)
        private
        pure
        returns (int8)
    {
        for (int8 r = 12; r >= 0; r--) {
            if (uint8(r) == exclude) continue;
            if (counts[uint8(r)] >= atLeast) return r;
        }
        return -1;
    }

    /// @dev The n-th (1-based) highest rank outside `exclude`, counting multiplicity.
    function _highestExcluding(uint8[13] memory counts, uint8 exclude, uint8 nth)
        private
        pure
        returns (uint8)
    {
        uint8 seen;
        for (int8 r = 12; r >= 0; r--) {
            if (uint8(r) == exclude) continue;
            seen += counts[uint8(r)];
            if (seen >= nth) return uint8(r);
        }
        return 0;
    }

    function _highestExcludingTwo(uint8[13] memory counts, uint8 e1, uint8 e2)
        private
        pure
        returns (uint8)
    {
        for (int8 r = 12; r >= 0; r--) {
            if (uint8(r) == e1 || uint8(r) == e2) continue;
            if (counts[uint8(r)] > 0) return uint8(r);
        }
        return 0;
    }

    function _topN(uint16 mask, uint8 n) private pure returns (uint8[5] memory out) {
        uint8 k;
        for (int8 r = 12; r >= 0 && k < n; r--) {
            if (mask & (uint16(1) << uint8(r)) != 0) {
                out[k] = uint8(r);
                k++;
            }
        }
    }

    function _topNExcludingRank(uint16 mask, uint8 exclude, uint8 n)
        private
        pure
        returns (uint8[5] memory out)
    {
        uint8 k;
        for (int8 r = 12; r >= 0 && k < n; r--) {
            if (uint8(r) == exclude) continue;
            if (mask & (uint16(1) << uint8(r)) != 0) {
                out[k] = uint8(r);
                k++;
            }
        }
    }

    function _pack(uint32 cat, uint8 a, uint8 b, uint8 c, uint8 d, uint8 e) private pure returns (uint32) {
        return (cat << 20) | (uint32(a) << 16) | (uint32(b) << 12) | (uint32(c) << 8) | (uint32(d) << 4)
            | uint32(e);
    }
}
