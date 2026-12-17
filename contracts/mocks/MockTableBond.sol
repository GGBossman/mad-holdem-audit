// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

/// @notice The one read PromptTable makes of its referee before opening play (ADR-0011):
///         `tableBondOf(address)` for `seal()`'s bond gate. Faked for table tests, which care
///         about the gate, not about the bond's balance.
///
/// @dev `tableBondOf` is served from the fallback rather than as a named function: Foundry 1.5
///      treats any `table*` function as a table-test fixture and fails the suite with
///      "Table test should have fixtures defined". The selector is the contract between the two.
contract MockTableBond {
    uint256 public bond;

    function setBond(uint256 amount) external {
        bond = amount;
    }

    fallback(bytes calldata) external returns (bytes memory) {
        if (msg.sig != bytes4(keccak256("tableBondOf(address)"))) revert();
        return abi.encode(bond);
    }
}
