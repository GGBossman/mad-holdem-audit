// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

/// @title Cards — deck derivation, exactly as docs/BUILD-SPEC.md 3.1 states it.
/// @notice The deck is a pure function of (seed, hand). The contract, the runner and pp-verify all
///         derive it independently; any disagreement is a stop-the-line bug. Cards 0..51:
///         rank = c >> 2 (0 = deuce .. 12 = ace), suit = c & 3 (0 = club, 1 = diamond, 2 = heart,
///         3 = spade). Hole cards for seat s are deck[2s], deck[2s+1]; the board is deck[12..16].
library Cards {
    function deckFor(uint256 seed, uint16 hand) internal pure returns (uint8[52] memory d) {
        bytes32 seedHand = keccak256(abi.encode(seed, hand));
        for (uint8 i = 0; i < 52; i++) {
            d[i] = i;
        }
        for (uint8 i = 51; i > 0; i--) {
            uint256 j = uint256(keccak256(abi.encode(seedHand, i))) % (uint256(i) + 1);
            uint8 tmp = d[i];
            d[i] = d[uint8(j)];
            d[uint8(j)] = tmp;
        }
    }

    function hole(uint256 seed, uint16 hand, uint8 seat) internal pure returns (uint8, uint8) {
        uint8[52] memory d = deckFor(seed, hand);
        return (d[2 * seat], d[2 * seat + 1]);
    }

    function board(uint256 seed, uint16 hand) internal pure returns (uint8[5] memory b) {
        uint8[52] memory d = deckFor(seed, hand);
        for (uint8 i = 0; i < 5; i++) {
            b[i] = d[12 + i];
        }
    }

    function rankOf(uint8 card) internal pure returns (uint8) {
        return card >> 2;
    }

    function suitOf(uint8 card) internal pure returns (uint8) {
        return card & 3;
    }
}
