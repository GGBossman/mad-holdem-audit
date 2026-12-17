// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

/// @dev The smallest table `ReceiptVerifier` can referee: it reads `receiptChainOf(hand)` to
///      prove the evidence reproduces the anchor, and calls `onFraud()` when a slash lands.
///      Used by live_tee_proof.py, where the "table" is a single leaf holding a real 0G receipt:
///      one hand, one turn, the chain root fixed at construction.
contract ProofTableStub {
    address public immutable OPERATOR;
    bytes32 public immutable CHAIN;
    uint256 public fraudCalls;

    constructor(bytes32 chainRoot, address operator) {
        CHAIN = chainRoot;
        OPERATOR = operator;
    }

    function receiptChainOf(uint16) external view returns (bytes32) {
        return CHAIN;
    }

    function settledAt() external pure returns (uint64) {
        return 1;
    }

    function onFraud() external {
        fraudCalls += 1;
    }
}
