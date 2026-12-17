// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

/// @notice The slice of PromptTable that ReceiptVerifier reads and calls, faked for tests:
///         `holeCards(uint16,uint8)` (F2), `receiptChainOf(uint16)` (the anchor every proof is
///         checked against), `settledAt()` (when a bond becomes final) and `onFraud()`.
///         Signatures match BUILD-SPEC §2.3 exactly; the real table is another lane's file and
///         is never deployed here.
contract MockRefereeTable {
    mapping(uint16 => mapping(uint8 => uint8[2])) private _holes;
    mapping(uint16 => bytes32) private _chains;

    uint64 public settledAt;
    uint256 public fraudCalls;
    bool public failFraud;
    /// @dev Who `withdrawBond` pays. A settable stand-in for PromptTable's immutable OPERATOR.
    address public OPERATOR;

    receive() external payable {}

    function setHole(uint16 hand, uint8 seat, uint8 c0, uint8 c1) external {
        _holes[hand][seat][0] = c0;
        _holes[hand][seat][1] = c1;
    }

    function setChain(uint16 hand, bytes32 chain) external {
        _chains[hand] = chain;
    }

    /// @dev Pretend the table settled at `at`; 0 means it has not settled.
    function setSettledAt(uint64 at) external {
        settledAt = at;
    }

    function setFailFraud(bool fail) external {
        failFraud = fail;
    }

    /// @dev Who the referee pays on bond withdrawal.
    function setOperator(address operator) external {
        OPERATOR = operator;
    }

    function holeCards(uint16 hand, uint8 seat) external view returns (uint8, uint8) {
        uint8[2] storage h = _holes[hand][seat];
        return (h[0], h[1]);
    }

    function receiptChainOf(uint16 hand) external view returns (bytes32) {
        return _chains[hand];
    }

    /// @dev F1–F4: the table only ever sees this from the referee after a proven cheat.
    function onFraud() external {
        if (failFraud) revert("nothing to confiscate");
        fraudCalls += 1;
    }
}
