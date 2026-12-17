// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Constants, IERC20, IFinalityJudge, IPromptVault} from "./interfaces/Types.sol";

/// @title PromptVault — per-table escrow for Mad Holdem.
/// @notice BUILD-SPEC §2.1. One escrow per table, keyed by the table address; the table opens
///         it from its constructor (so msg.sender is the identity). Settlement records the payout
///         but credits nothing; a permissionless `release` credits it only after FRAUD_WINDOW *and*
///         only once the table's referee agrees the payout can no longer be disputed
///         (`canFinalize`), and a table may `confiscate` it inside that window to refund the payers
///         instead. No callbacks and no ETH ever leave this contract, so a hostile recipient
///         cannot block anything.
///
///         v2 (CONTRACT-V2-SPEC C.13/C.14, R-04): `FRAUD_WINDOW` here and `DISPUTE_WINDOW` in the
///         referee used to be independent immutables, so `release` could move the operator's fee
///         before a proven fraud could confiscate it. `release` is now gated on BOTH: the local
///         window (this vault's own clock) and the referee's `canFinalize` (which knows whether the
///         bond was slashed and whether its own, possibly longer, window has closed).
contract PromptVault is IPromptVault {
    IERC20 public immutable TOKEN;
    address public immutable TREASURY;
    /// @notice The per-table referee that must agree a payout is final (ReceiptVerifier).
    address public immutable REFEREE;
    uint96 public immutable FEE_BPS; // <= 1000
    uint64 public immutable ESCAPE_DELAY; // >= MIN_ESCAPE_DELAY
    uint64 public constant MIN_ESCAPE_DELAY = 24 hours;
    uint64 public immutable FRAUD_WINDOW; // >= 1 hours

    struct Escrow {
        address table;
        uint96 entryFee;
        uint8 seatsExpected;
        uint8 seatsPaid;
        uint96 total;
        bool settled;
        bool escaped;
        uint64 settledAt;
        bool released;
        bool confiscated;
        address[] payoutTo;
        uint16[] payoutBps;
    }

    mapping(address => Escrow) private _escrow;
    mapping(address => uint64) private _openedAt;
    mapping(address => address[]) private _payers;
    mapping(address => mapping(address => uint96)) private _credit; // table => who => credit
    mapping(address => uint256) private _balance; // who => total withdrawable

    /// @dev payer => table => remaining entry fees the payer has consented to pay into THAT table.
    ///      An ERC-20 allowance to this contract is not consent for an arbitrary table to spend it
    ///      (PV-1): the token allowance only ever authorises the vault, so the vault needs its own
    ///      per-table consent or "a table" is whatever contract asks.
    mapping(address => mapping(address => uint96)) private _authorized;

    event EscrowOpened(address indexed table, uint96 entryFee, uint8 seats);
    event Deposited(address indexed table, address indexed payer, uint96 amount);
    event Settled(address indexed table, uint96 gross, uint96 fee);
    event Released(address indexed table);
    event Confiscated(address indexed table, uint96 refunded);
    event Escaped(address indexed table, uint96 refunded);
    event Withdrawn(address indexed who, uint96 amount);
    event TableAuthorized(address indexed payer, address indexed table, uint96 amount);

    error NotTable();
    error AlreadyOpen();
    error UnknownTable();
    error ZeroAddress();
    error BadSeats();
    error BadFee();
    error EscrowClosed();
    error NotYet();
    error NothingToWithdraw();
    // PV-1: the payer has not consented to pay this particular table.
    error NotAuthorized();
    /// @dev The grant is one seat at one table, for that table's own fee.
    error BadAuthorization();
    // Named rather than anonymous for the same reason every other failure is: a test and a client
    // both need to tell a bad delay/window from a failed token transfer.
    error BadDelay();
    error BadWindow();
    error TransferFailed();
    /// @dev The referee does not agree this payout is final (unsettled, slashed, or still inside
    ///      its own dispute window). Release is fail-closed: no answer means no money moves.
    error NotFinal();

    constructor(
        address token,
        address treasury,
        address referee,
        uint96 feeBps,
        uint64 escapeDelay,
        uint64 fraudWindow
    ) {
        if (token == address(0) || treasury == address(0) || referee == address(0)) revert ZeroAddress();
        if (feeBps > 1000) revert BadFee();
        // A game must not become escapable while it is still being played. Worst measured game:
        // 554 turns x 90s (TURN_SECONDS_MAX) = 13.9h, plus up to 8h of registration
        // (`PromptTable.REG_SECONDS_MAX`); 8h + 13.9h still ends inside the 24h floor below.
        if (escapeDelay < MIN_ESCAPE_DELAY) revert BadDelay();
        if (fraudWindow < 1 hours) revert BadWindow();
        TOKEN = IERC20(token);
        TREASURY = treasury;
        REFEREE = referee;
        FEE_BPS = feeBps;
        ESCAPE_DELAY = escapeDelay;
        FRAUD_WINDOW = fraudWindow;
    }

    /// @notice Called by the table's constructor; msg.sender must be the table itself.
    function open(address table, uint96 entryFee, uint8 seats) external {
        if (msg.sender != table) revert NotTable();
        if (_escrow[table].table != address(0)) revert AlreadyOpen();
        if (seats == 0 || seats > 6) revert BadSeats();

        Escrow storage e = _escrow[table];
        e.table = table;
        e.entryFee = entryFee;
        e.seatsExpected = seats;
        _openedAt[table] = uint64(block.timestamp);

        emit EscrowOpened(table, entryFee, seats);
    }

    /// @notice The payer's consent for one seat at one table. It is consumed by the deposit it pays
    ///         for, so a table can never draw twice from the same grant; `amount = 0` revokes.
    ///
    ///         Exactly one entry fee: a grant large enough for several seats would let a table pull
    ///         several fees out of one wallet, and a wallet can only hold one seat anyway. The
    ///         amount is checked against the escrow's own fee, so a client cannot mis-quote it.
    ///
    ///         This does not replace the ERC-20 approval — the vault still pulls the tokens — it
    ///         narrows it: an allowance to this vault is now spendable only by a table the payer
    ///         named, for a fee the payer saw (PV-1).
    function authorizeTable(address table, uint96 amount) external {
        if (table == address(0)) revert ZeroAddress();

        Escrow storage e = _escrow[table];
        if (e.table == address(0)) revert UnknownTable();
        if (amount != 0 && amount != e.entryFee) revert BadAuthorization();

        _authorized[msg.sender][table] = amount;
        emit TableAuthorized(msg.sender, table, amount);
    }

    /// @notice Only the table. Pulls exactly entryFee from `payer`, who must have authorised this
    ///         table. Free tables never call this.
    // slither-disable-next-line arbitrary-send-erc20 — the payer approved this vault AND authorised this table
    function deposit(address payer) external {
        Escrow storage e = _escrow[msg.sender];
        if (e.table == address(0)) revert NotTable();
        if (e.settled || e.escaped) revert EscrowClosed();
        if (e.entryFee == 0) revert BadFee();
        if (e.seatsPaid >= e.seatsExpected) revert BadSeats();
        if (payer == address(0)) revert ZeroAddress();

        uint96 granted = _authorized[payer][msg.sender];
        if (granted < e.entryFee) revert NotAuthorized();
        _authorized[payer][msg.sender] = granted - e.entryFee;

        e.seatsPaid += 1;
        e.total += e.entryFee;
        _payers[msg.sender].push(payer);

        if (!TOKEN.transferFrom(payer, address(this), e.entryFee)) revert TransferFailed();

        emit Deposited(msg.sender, payer, e.entryFee);
    }

    /// @notice Only the table. Records the payout against the gross — fee = total * FEE_BPS /
    ///         10000 to treasury, total - fee split by bps (must sum to 10000), integer-division
    ///         remainder also to treasury — but credits nothing yet. `release` performs the credit
    ///         once FRAUD_WINDOW has passed, so money cannot move before it can no longer be
    ///         disputed (D-13).
    function settle(address[] calldata winners, uint16[] calldata bps) external {
        Escrow storage e = _escrow[msg.sender];
        if (e.table == address(0)) revert NotTable();
        if (e.settled || e.escaped) revert EscrowClosed();
        if (winners.length == 0 || winners.length != bps.length) revert BadFee();

        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint256 sum;
        for (uint256 i; i < bps.length; ++i) {
            sum += bps[i];
        }
        if (sum != 10_000) revert BadFee();

        e.settled = true;
        e.settledAt = uint64(block.timestamp);

        // The table names one payee today (the operator); the array shape keeps the old seam.
        for (uint256 i; i < winners.length; ++i) {
            if (winners[i] == address(0)) revert ZeroAddress();
            e.payoutTo.push(winners[i]);
            e.payoutBps.push(bps[i]);
        }

        uint96 gross = e.total;
        uint256 fee = (uint256(gross) * FEE_BPS) / 10_000;

        emit Settled(msg.sender, gross, uint96(fee));
    }

    /// @notice Permissionless. Credits a settled payout once BOTH clocks agree it is final:
    ///         this vault's FRAUD_WINDOW has passed, and the referee's `canFinalize` says the
    ///         table is settled, unslashed and past its own dispute window. Fee and dust to
    ///         treasury, the rest split by the recorded bps.
    function release(address table) external {
        Escrow storage e = _escrow[table];
        if (e.table == address(0)) revert UnknownTable();
        if (!e.settled || e.released || e.confiscated) revert EscrowClosed();
        if (block.timestamp < uint256(e.settledAt) + FRAUD_WINDOW) revert NotYet();
        if (!IFinalityJudge(REFEREE).canFinalize(table)) revert NotFinal();

        uint96 gross = e.total;
        uint256 fee = (uint256(gross) * FEE_BPS) / 10_000;
        uint256 net = uint256(gross) - fee;

        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint256 credited;
        for (uint256 i; i < e.payoutTo.length; ++i) {
            uint96 amount = uint96((net * e.payoutBps[i]) / 10_000);
            _credit[table][e.payoutTo[i]] += amount;
            _balance[e.payoutTo[i]] += amount;
            credited += amount;
        }

        uint256 dust = net - credited;
        uint256 toTreasury = fee + dust;
        if (toTreasury != 0) {
            _credit[table][TREASURY] += uint96(toTreasury);
            _balance[TREASURY] += toTreasury;
        }

        e.released = true;
        emit Released(table);
    }

    /// @notice Only the table (its `onFraud()` path). Inside the fraud window the recorded payout
    ///         is undone: every payer gets its entry fee back and the escrow is empty. Once
    ///         released — or already confiscated — the escrow is closed and this reverts.
    ///
    ///         Before settlement there is no payout to undo, but a proven fraud still has to
    ///         return the money: the payers are refunded and the escrow is marked CONFISCATED, so
    ///         a cheat proven while the game is live cannot sit on the entry fees (ADR-0011). It
    ///         is deliberately not marked `escaped`: `Escaped` says the operator walked away with
    ///         the fees, and a proven F2–F4 is the opposite claim about the same money.
    function confiscate(address table) external {
        if (msg.sender != table) revert NotTable();
        Escrow storage e = _escrow[table];
        if (e.table == address(0)) revert UnknownTable();
        // `confiscated` is part of the closed test: a second call would refund every payer twice.
        if (e.released || e.confiscated || e.escaped) revert EscrowClosed();
        if (!e.settled) {
            e.confiscated = true;
            emit Confiscated(table, _refundPayers(table, e));
            return;
        }

        uint96 fee = e.entryFee;
        address[] storage payers = _payers[table];
        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint256 refunded;
        for (uint256 i; i < payers.length; ++i) {
            _credit[table][payers[i]] += fee;
            _balance[payers[i]] += fee;
            refunded += fee;
        }
        e.total = 0;
        e.confiscated = true;

        emit Confiscated(table, uint96(refunded));
    }

    /// @notice Only the table (its `cancel()` path). Immediate full refund of every payer's
    ///         entryFee — no delay — because a table that never filled must not make players
    ///         wait for ESCAPE_DELAY (ADR-0004 rule 3).
    function refund(address table) external {
        if (msg.sender != table) revert NotTable();
        Escrow storage e = _escrow[table];
        if (e.table == address(0)) revert UnknownTable();
        if (e.settled || e.escaped || e.confiscated) revert EscrowClosed();
        _refundEscrow(table, e);
    }

    /// @notice Permissionless after openedAt + ESCAPE_DELAY, only if neither settled nor escaped.
    function escape(address table) external {
        Escrow storage e = _escrow[table];
        if (e.table == address(0)) revert UnknownTable();
        if (e.settled || e.escaped || e.confiscated) revert EscrowClosed();
        if (block.timestamp < uint256(_openedAt[table]) + ESCAPE_DELAY) revert NotYet();

        _refundEscrow(table, e);
    }

    /// @dev Pays every payer its entry fee back and empties the escrow. It stamps NO terminal
    ///      flag and emits no event: the caller owns the label (Escaped vs Confiscated), because
    ///      the same refund is a different fact depending on why it ran.
    function _refundPayers(address table, Escrow storage e) private returns (uint96 refunded) {
        uint96 fee = e.entryFee;
        address[] storage payers = _payers[table];
        for (uint256 i; i < payers.length; ++i) {
            _credit[table][payers[i]] += fee;
            _balance[payers[i]] += fee;
            refunded += fee;
        }
        e.total = 0;
    }

    function _refundEscrow(address table, Escrow storage e) private {
        e.escaped = true;
        emit Escaped(table, _refundPayers(table, e));
    }

    /// @notice Pull payment. No callback, no ETH: a recipient that reverts on receipt cannot
    ///         block anyone else's withdrawal or any settlement.
    function withdraw() external {
        uint256 amount = _balance[msg.sender];
        if (amount == 0) revert NothingToWithdraw();
        _balance[msg.sender] = 0;

        if (!TOKEN.transfer(msg.sender, amount)) revert TransferFailed();

        emit Withdrawn(msg.sender, uint96(amount));
    }

    function creditOf(address table, address who) external view returns (uint96) {
        return _credit[table][who];
    }

    /// @notice The one read a settlement reader is allowed (ISettlementSource). It answers from the
    ///         escrow that actually holds the money, so it cannot be fabricated by a contract that
    ///         merely claims to be a table.
    function settlementOf(address table) external view returns (uint96 gross, uint8 seatsPaid, bool settled) {
        Escrow storage e = _escrow[table];
        return (e.total, e.seatsPaid, e.settled);
    }

    /// @notice The escrow lifecycle as one byte (CONTRACT-V2-SPEC C.14): 0 Open, 1 Settled,
    ///         2 Released, 3 Confiscated, 4 Escaped. `PromptTable.settle` reads it so an escape
    ///         during play cannot brick its own settlement (B.10), and a client can tell "the
    ///         operator is waiting" from "the money is already gone".
    function state(address table) external view returns (uint8) {
        Escrow storage e = _escrow[table];
        if (e.table == address(0)) revert UnknownTable();
        if (e.released) return Constants.ESCROW_RELEASED;
        if (e.confiscated) return Constants.ESCROW_CONFISCATED;
        if (e.escaped) return Constants.ESCROW_ESCAPED;
        if (e.settled) return Constants.ESCROW_SETTLED;
        return Constants.ESCROW_OPEN;
    }

    /// @notice How much of `payer`'s consent for `table` is still unspent. A view for the client;
    ///         the deposit path reads the mapping directly.
    function authorizationOf(address payer, address table) external view returns (uint96) {
        return _authorized[payer][table];
    }

    function escrowOf(address table) external view returns (Escrow memory) {
        return _escrow[table];
    }
}
