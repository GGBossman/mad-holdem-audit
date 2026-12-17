// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {IFinalityJudge} from "../interfaces/Types.sol";

/// @notice The one read PromptVault makes of its referee before it releases money
///         (CONTRACT-V2-SPEC C.13). A vault test cares about the *gate*, not about how a real
///         referee decides, so the answer is a switch: `setFinalizable(false)` is "a dispute is
///         still open" and `release` must refuse.
///
///         ReceiptVerifier's own `test_release_waits_for_dispute_window` exercises the real
///         implementation (settledAt, slashed, window) against a table mock, which is where the
///         arithmetic is actually proved.
contract MockFinalityJudge is IFinalityJudge {
    bool public finalizable = true;

    function setFinalizable(bool value) external {
        finalizable = value;
    }

    function canFinalize(address) external view returns (bool) {
        return finalizable;
    }
}
