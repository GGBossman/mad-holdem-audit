// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

/// @title Types — the one copy of every cross-contract interface.
/// @notice ADR-0001 and the parallel-build seam rule: a caller imports this file, it never
///         declares its own copy of a callee's signature. Any change here is a change to a seam
///         and must be made by the orchestrator, never by a lane.
library Constants {
    uint8 internal constant SEATS = 6;
    uint16 internal constant HANDS = 45;
    uint32 internal constant START_STACK = 2_500;
    uint16 internal constant PROMPT_MAX = 6_000;

    // Betting kinds, recorded on chain and matched by the response envelope (G-9).
    uint8 internal constant KIND_FOLD = 0;
    uint8 internal constant KIND_CHECK = 1;
    uint8 internal constant KIND_CALL = 2;
    uint8 internal constant KIND_BET = 3;
    uint8 internal constant KIND_RAISE = 4;
    uint8 internal constant KIND_TIMEOUT = 5;

    // Bet menu (G-5).
    uint8 internal constant SIZE_THIRD = 0;
    uint8 internal constant SIZE_TWO_THIRDS = 1;
    uint8 internal constant SIZE_POT = 2;
    uint8 internal constant SIZE_ALL_IN = 3;
    uint8 internal constant SIZE_NONE = 15;

    // PromptVault lifecycle, as `state(address)` reports it (CONTRACT-V2-SPEC C.14).
    uint8 internal constant ESCROW_OPEN = 0;
    uint8 internal constant ESCROW_SETTLED = 1;
    uint8 internal constant ESCROW_RELEASED = 2;
    uint8 internal constant ESCROW_CONFISCATED = 3;
    uint8 internal constant ESCROW_ESCAPED = 4;
}

interface IERC20 {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function balanceOf(address who) external view returns (uint256);
    function decimals() external view returns (uint8);
}

/// @notice Adapter A is 0G's InferenceServing `teeSigner`; adapter B is a mock for tests.
///         ReceiptVerifier must not know about 0G (portability red line).
interface ITeeRegistry {
    function teeSigner(bytes32 provider, bytes32 model) external view returns (address);
}

interface IPromptTableReferee {
    /// @notice Called only by the receipt referee after a proven F2-F4 slash. Reverts if the table
    ///         has nothing left to confiscate (unsettled and already refunded, or released); the
    ///         referee treats a revert as a report, never as a reason for the slash to fail.
    function onFraud() external;
}

/// @notice The vault seam (BUILD-SPEC 2.1). PromptTable imports this, it never declares its own.
interface IPromptVault {
    function open(address table, uint96 entryFee, uint8 seats) external;
    function deposit(address payer) external;
    function settle(address[] calldata winners, uint16[] calldata bps) external;
    function release(address table) external;
    function confiscate(address table) external;
    function refund(address table) external;
    function escape(address table) external;
    /// @notice The escrow's lifecycle for `table` (Constants.ESCROW_*). `settle()` reads it so an
    ///         escape during play cannot brick the table's own settlement (CONTRACT-V2-SPEC B.10).
    function state(address table) external view returns (uint8);
}

/// @notice What a reader may ask the vault about a settled table (the ladder used to be the only
///         consumer; the operator's own payout is the only one left, so this is read-only colour).
interface ISettlementSource {
    /// @return gross     the escrowed total at settlement (0 for a free table, which never pays in)
    /// @return seatsPaid how many entry fees were actually taken
    /// @return settled   true only after the table called `settle`
    function settlementOf(address table) external view returns (uint96 gross, uint8 seatsPaid, bool settled);
}

/// @notice The part of ReceiptVerifier that PromptTable reads before it opens play (ADR-0011):
///         the bond posted for this table. The table compares it against REQUIRED_BOND_WEI.
interface IReceiptReferee {
    function tableBondOf(address table) external view returns (uint256);
}

/// @notice The part of ReceiptVerifier that PromptVault reads before it releases money: the payout
///         may not move while a proven fraud could still confiscate it (CONTRACT-V2-SPEC A.5/C.13).
interface IFinalityJudge {
    function canFinalize(address table) external view returns (bool);
}

/// @notice The reads ReceiptVerifier makes of the table it referees (F2–F4). PromptTable
///         implements all three; the mock in tests implements the same shape.
interface ITableVerdict {
    /// @notice Block time of `PromptTable.settle()`, or 0 while the table is unsettled.
    function settledAt() external view returns (uint64);

    /// @notice The anchored rolling hash of one hand's leaves (0 while the hand is live).
    function receiptChainOf(uint16 hand) external view returns (bytes32);

    /// @notice The seat's two dealt cards for a hand, derived from the sealed seed.
    function holeCards(uint16 hand, uint8 seat) external view returns (uint8, uint8);
}
