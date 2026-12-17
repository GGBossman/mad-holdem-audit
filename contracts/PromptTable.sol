// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Constants, IERC20, IPromptVault, IReceiptReferee} from "./interfaces/Types.sol";
import {Cards} from "./lib/Cards.sol";
import {HandEval} from "./lib/HandEval.sol";

/// @title PromptTable — one game of Mad Holdem: six seats, 45 hands, three blind levels.
/// @notice The chain is the referee (ADR-0004). It does not run the model; it holds the escrow of
///         commitments, deals, validates every bet against real no-limit rules, chains a leaf per
///         turn into one rolling hash per hand, and names the operator as the sole payee at
///         settlement. Standings are computed off-chain from `TableSettled`: there is no on-chain
///         ladder (ADR-0009).
///
///         One server-gated door: act(). It owns the turn clock, so a turn is one transaction and
///         the hand root is anchored when the hand ends (ADR-0011). Everything else that can
///         release money or advance the game is permissionless once its precondition holds.
contract PromptTable {
    // ---------------------------------------------------------------- types

    /// @notice Everything a player (and the model) needs about the table's current betting state,
    ///         in one read. `public_state` in the request carries these (CONTRACT-V2-SPEC F.23).
    struct ActionState {
        uint8 street;
        uint8 actor;
        uint8 button;
        uint8 lastAggressor;
        uint8 raiseCount;
        uint16 currentBet;
        uint16 lastRaise;
        uint16[6] streetContrib;
        uint32[6] chips;
        bool[6] folded;
        bool[6] allIn;
        bool[6] canRaise;
        uint32 pot;
    }

    enum State {
        Open,
        Sealed,
        Playing,
        Finished,
        Cancelled
    }

    struct SeatInfo {
        address wallet;
        bytes32 promptHash;
        uint16  promptLen;
    }

    /// @dev Live hand state. Reset at the start of every hand.
    struct Live {
        uint16 hand;
        uint8 street; // 0 preflop, 1 flop, 2 turn, 3 river
        uint8 actor;
        uint8 button; // snapshot from the deal: settlement must not recompute it from live stacks
        uint8 activeCount; // seats not folded
        uint16 currentBet;
        uint16 lastRaise;
        /// @dev The level of the last FULL bet or raise on this street (bb preflop, 0 on a new
        ///      street). A raise reopens when it is a full raise measured from THIS level, not
        ///      from a sub-minimum all-in that pushed currentBet part of the way (IMD-7).
        uint16 fullBet;
        uint8 lastAggressor;
        uint16 turn;
        uint8 raiseCount; // raises + bets this street; resets on advanceStreet (F.23)
        bytes32 chain;
        bool inProgress;
        uint64 deadline;
        uint16[6] handContrib;
        uint16[6] streetContrib;
        bool[6] folded;
        bool[6] allIn;
        bool[6] acted;
        bool[6] canRaise;
    }

    // ------------------------------------------------------------ constants

    uint8 public constant SEATS = 6;
    uint16 public constant HANDS = 45;
    uint32 public constant START_STACK = 2_500;
    uint16 public constant PROMPT_MAX = 6_000;

    uint8 public constant KIND_FOLD = 0;
    uint8 public constant KIND_CHECK = 1;
    uint8 public constant KIND_CALL = 2;
    uint8 public constant KIND_BET = 3;
    uint8 public constant KIND_RAISE = 4;
    uint8 public constant KIND_TIMEOUT = 5;

    uint8 public constant SIZE_THIRD = 0;
    uint8 public constant SIZE_TWO_THIRDS = 1;
    uint8 public constant SIZE_POT = 2;
    uint8 public constant SIZE_ALL_IN = 3;
    uint8 public constant SIZE_NONE = 15;


    /// @dev The turn clock is a liveness promise, so it is capped at deploy rather than tuned per
    ///      table: a 10-minute clock is a player held hostage 7.5 hours across 45 hands (R-06).
    ///      90s, not 30: a TeeML turn without `reasoning_effort` (which breaks the enclave hash)
    ///      measured 28-44s, and cold starts 41s and 76s. The clock is a ceiling, not a wait:
    ///      `act` is accepted the moment the model answers, any time before the deadline.
    uint32 public constant TURN_SECONDS_MAX = 90;

    /// @notice The clock's other edge (P-10, R-06). A cap alone let `turnSeconds = 1` deploy, and
    ///         every turn would then be over before the model can answer: every move a timeout, the
    ///         operator's clock a rigged coin. The floor is the measured TeeML turn (28-44s without
    ///         `reasoning_effort`), and 30 sits below the 90 every deploy in this repo uses.
    uint32 public constant TURN_SECONDS_MIN = 30;

    /// @notice The smallest bond a paid table may carry, in wei. B.7's documented floor, made real
    ///         (DELTA-2 F-3). Set BELOW the reference deploy's own bond (0.006 ETH, as e2e deploys
    ///         and ContractV2 asserts) so the shipped path is unaffected, while a 1 wei bond — the
    ///         R-03 shape that let a 6,000,000-unit escrow be underwritten by dust — cannot seal.
    uint256 public constant MIN_BOND_WEI = 0.001 ether;

    /// @notice How long the operator may be silent before anyone can close the table (D3-02).
    ///         A 45-hand game runs in hours — even ~550 turns × 90s is under 14 hours — so ten
    ///         days of no anchored hand means the operator is not coming back.
    uint64 public constant ABANDON_WINDOW = 10 days;

    /// @notice Longest registration window a table may deploy with (ADR-0017, AUD1-01).
    uint64 public constant REG_SECONDS_MAX = 8 hours;

    uint8 internal constant NO_ACTOR = 255;

    // ------------------------------------------------------------ immutables

    IERC20 public immutable TOKEN;
    IPromptVault public immutable VAULT;
    address public immutable OPERATOR;
    address public immutable REFEREE;
    /// @dev The only key whose signatures count as inference (F3). Immutable per deployment, so
    ///      the referee cannot be asked to vouch for a key after the fact (ADR-0011).
    address public immutable TEE_SIGNER;
    bytes32 public immutable MODEL_ID;
    bytes32 public immutable PARAMS_HASH;
    bytes32 public immutable CANON_VERSION;
    bytes32 public immutable SEED_SALT;
    uint96 public immutable ENTRY_FEE;
    /// @notice The ETH bond `seal()` requires, in wei. A constructor argument, not
    ///         `ENTRY_FEE * SEATS`: the fee is a token amount and a bond is ETH, so the deployer
    ///         converts at the deploy-time price and rounds up (CONTRACT-V2-SPEC B.7, R-03).
    uint256 public immutable REQUIRED_BOND_WEI;
    uint32 public immutable TURN_SECONDS;
    uint64 public immutable REG_SECONDS;
    uint64 public immutable OPENED_AT;

    // ---------------------------------------------------------------- state

    State public state;
    uint8 public seatCount;
    bytes32 public seed;
    uint8 public button0;
    uint64 public sealedAt;
    uint64 public settledAtTimestamp;
    uint16 public handCount;
    /// @notice Block time of the last proof the operator was still working: `seal()` and every
    ///         `anchorHand()`. Read by `settleAbandoned()` to time out a departed operator.
    ///         Written once per HAND, never per turn — a per-turn write is ~5,000 gas, and 461
    ///         turns would spend the whole e2e gas budget on a clock.
    uint64 public operatorSeenAt;

    SeatInfo[6] private _seats;
    mapping(address => uint8) private _seatOf; // wallet => seat + 1 (0 = not seated)
    uint32[6] internal _chips;

    Live internal _h;

    mapping(uint16 => bytes32) public chainOf;
    mapping(uint16 => uint40) public boardPackedOf;
    mapping(uint16 => uint8) public winnerMaskOf;
    mapping(uint16 => uint16) public potOf;
    /// @notice Where hand `hand`'s bundle is published (0g.fs CID root, or any content address).
    ///         Anchored by the operator at hand end, required by `settle`: "the bundle was never
    ///         published" needs an on-chain referent (CONTRACT-V2-SPEC B.9, R-05).
    mapping(uint16 => bytes32) public bundleRef;

    // --------------------------------------------------------------- events

    event Registered(uint8 indexed seat, address indexed wallet, bytes32 promptHash, uint16 promptLen);
    event Sealed(bytes32 seed, uint8 button);
    event DealCancelled(bytes32 reason);
    event HandStarted(uint16 indexed hand, uint8 button, uint16 sb, uint16 bb, uint16 ante);
    event Acted(
        uint16 indexed hand,
        uint16 turn,
        uint8 seat,
        uint8 kind,
        uint8 size,
        uint32 to,
        uint32 stackAfter,
        bytes32 reqHash,
        bytes32 respHash,
        bytes32 sigHash
    );
    event TimedOut(uint16 indexed hand, uint16 turn, uint8 seat, uint8 kind);
    event StreetAdvanced(uint16 indexed hand, uint8 street, uint8[5] board, uint16 pot);
    event HandEnded(
        uint16 indexed hand, uint8[5] board, uint8 winnerMask, uint32[6] chips, bytes32 receiptChain
    );
    /// @dev The operator names where this hand's bundle is published (CONTRACT-V2-SPEC B.9).
    event BundleAnchored(uint16 indexed hand, bytes32 bundleRef);
    /// @dev The table settled while its escrow was already gone (an `escape` during play), so
    ///      `settle` recorded finality without a payout (CONTRACT-V2-SPEC B.10).
    event SettledWithoutPayout(uint16 hands);
    /// @dev The operator went silent for ABANDON_WINDOW and anyone closed the table. The payers
    ///      were refunded instead of a payout being named, so no winner was invented (D3-02).
    event TableAbandoned(uint16 hands);
    /// @dev Settlement names no ranks: the settlement event is the off-chain indexer's input, and
    ///      chips are the only on-chain standing (ADR-0009).
    event TableSettled(uint16 hands, uint32[6] chips);
    /// @dev Emitted when the referee has proven an F2–F4 violation for this table: the payout is
    ///      confiscated and the payers are refunded (BUILD-SPEC D-13).
    event FraudConfirmed();

    // --------------------------------------------------------------- errors

    error ErrNotOpen();
    error ErrFull();
    error ErrAlreadySeated();
    error ErrRegistrationClosed();
    error ErrNotSeated();
    error ErrNotSealed();
    error ErrNotPlaying();
    error ErrHandInPlay();
    error ErrNoHandsLeft();
    error ErrGameOver();
    error ErrNotOperator();
    error ErrTurnExpired();
    error ErrRoundNotOver();
    error ErrRoundOver();
    error ErrShowdownPending();
    error ErrIllegalAction();
    error ErrNotReferee();
    error ErrNothingToSettle();
    /// @dev `settleAbandoned` before the operator has been silent for the full window.
    error ErrNotAbandoned();
    error ErrZeroAddress();
    /// @dev A paid table may not open play until its bond covers one entry fee per seat.
    error ErrUnderBonded();
    /// @dev Settlement names the operator's payout; an unanchored hand is not a finished game.
    error ErrHandNotAnchored(uint16 hand);
    /// @dev Every hand must also name where its bundle was published (CONTRACT-V2-SPEC B.9).
    error ErrBundleNotAnchored(uint16 hand);
    /// @dev `register`'s fingerprint is capped (CONTRACT-V2-SPEC F.25).
    /// @dev The turn clock is capped at deploy (R-06).
    error ErrTurnClock();
    /// @dev A bundle reference may be anchored once, for a hand that has ended.
    error ErrBadBundleRef();

    // ----------------------------------------------------------- constructor

    constructor(
        address token,
        address vault,
        address operator,
        address referee,
        address teeSigner,
        uint96 entryFee,
        uint256 requiredBondWei,
        uint32 turnSeconds,
        uint64 registrationSeconds,
        bytes32 modelId,
        bytes32 paramsHash,
        bytes32 canonVersion,
        bytes32 seedSalt
    ) {
        if (
            token == address(0) || vault == address(0) || operator == address(0) || referee == address(0)
                || teeSigner == address(0)
        ) revert ErrZeroAddress();
        // P-10 (R-06): both edges. `== 0` let a 1-second clock deploy, which no honest turn can
        // meet — and a clock nobody can meet makes every move the chain's timeout, not the model's.
        if (turnSeconds < TURN_SECONDS_MIN || turnSeconds > TURN_SECONDS_MAX) revert ErrTurnClock();
        // ADR-0017 (AUD1-01): the escape clock starts at deploy, so play must start early enough
        // that the slowest legal game (554 turns x 90 s = 13.85 h) ends inside the vault's 24 h
        // escape floor. 8 h + 13.85 h leaves ~2 h for anchors and settle.
        if (registrationSeconds == 0 || registrationSeconds > REG_SECONDS_MAX) revert ErrIllegalAction();
        // A paid table with no bond is a table nobody can collect from; the referee's own
        // constructor has the same rule, so the two cannot be deployed at odds (B.7).
        if (entryFee > 0 && requiredBondWei == 0) revert ErrUnderBonded();
        // B.7 says the deploy value is "ENTRY_FEE * SEATS converted at the deploy-time ETH price,
        // rounded up, with a documented floor". The floor is the part that was never implemented,
        // so a paid table could seal on a 1 wei bond against a 6,000,000-unit escrow — R-03 again,
        // through the new API (DELTA-2 F-3). The floor is a constant rather than a price read: the
        // contract cannot price a token, and an under-sized bond is the operator's own risk to
        // carry publicly, so the rule is a visible minimum, not an oracle.
        if (entryFee > 0 && requiredBondWei < MIN_BOND_WEI) revert ErrUnderBonded();

        TOKEN = IERC20(token);
        VAULT = IPromptVault(vault);
        OPERATOR = operator;
        REFEREE = referee;
        TEE_SIGNER = teeSigner;
        MODEL_ID = modelId;
        PARAMS_HASH = paramsHash;
        CANON_VERSION = canonVersion;
        SEED_SALT = seedSalt;
        ENTRY_FEE = entryFee;
        REQUIRED_BOND_WEI = requiredBondWei;
        TURN_SECONDS = turnSeconds;
        REG_SECONDS = registrationSeconds;
        OPENED_AT = uint64(block.timestamp);

        state = State.Open;
        VAULT.open(address(this), ENTRY_FEE, SEATS);
    }

    /// @dev Paid-ness is the deploy price, not a governor's flag: a table that escrows nothing is a
    ///      free table, and one deployed with a fee is paid for life (ADR-0010).
    function _paid() private view returns (bool) {
        return ENTRY_FEE > 0;
    }

    // ---------------------------------------------------------- registration

    /// @notice Register a seat. The seat's strategy is committed as promptHash over the UTF-8
    ///         bytes of the prompt text; promptLen is the code-point count. The seal block hash
    ///         is the only source of randomness in the deck — no per-seat secret is needed.
    function register(bytes32 promptHash, uint16 promptLen) external {
        if (state != State.Open) revert ErrNotOpen();
        if (seatCount >= SEATS) revert ErrFull();
        if (_seatOf[msg.sender] != 0) revert ErrAlreadySeated();
        if (block.timestamp > OPENED_AT + REG_SECONDS) revert ErrRegistrationClosed();
        if (promptHash == bytes32(0) || promptLen == 0) revert ErrIllegalAction();

        uint8 seat = seatCount;
        _seats[seat] = SeatInfo({wallet: msg.sender, promptHash: promptHash, promptLen: promptLen});
        _seatOf[msg.sender] = seat + 1;
        _chips[seat] = START_STACK;
        seatCount = seat + 1;

        if (_paid()) VAULT.deposit(msg.sender);

        emit Registered(seat, msg.sender, promptHash, promptLen);
    }



    /// @notice Permissionless. The seed is public because the deck must be reproducible by anyone
    ///         (BUILD-SPEC 3.1); it is never placed in a request, so a prompt authored before the
    ///         game cannot use it (G-1).
    ///
    ///         A paid table also needs its bond posted before play: the bond is what makes F2–F4
    ///         worth proving, so an unbonded paid table is a table nobody can collect from
    ///         (ADR-0011). Free tables escrow nothing and skip the check.
       // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function seal() external {
        if (state != State.Open) revert ErrNotOpen();
        if (seatCount != SEATS) revert ErrFull();
        // A late seal would bypass the REG_SECONDS cap and arm `escape` mid-game (ADR-0017).
        if (block.timestamp > OPENED_AT + REG_SECONDS) revert ErrRegistrationClosed();
        if (_paid() && IReceiptReferee(REFEREE).tableBondOf(address(this)) < REQUIRED_BOND_WEI) {
            revert ErrUnderBonded();
        }
        // The deck seed mixes the seal block hash with a fixed salt. Any observer can reproduce
        // the full deck from the published bundle. The operator sees the block hash before sealing,
        // which is the accepted trade-off under ADR-0017 (card secrecy is an interface property).
        uint256 sd = uint256(keccak256(abi.encode(blockhash(block.number - 1), SEED_SALT)));
        seed = bytes32(sd);
        button0 = uint8(sd % SEATS);
        sealedAt = uint64(block.timestamp);
        operatorSeenAt = uint64(block.timestamp);
        state = State.Sealed;
        emit Sealed(seed, button0);
    }

    /// @notice Permissionless. A table that never fills is refunded in full, never forfeited
    ///         (ADR-0004 rule 3).
    function cancel() external {
        if (state != State.Open) revert ErrNotOpen();
        if (block.timestamp <= OPENED_AT + REG_SECONDS) revert ErrRegistrationClosed();
        // A full table that missed its window can no longer seal, so it cancels too (ADR-0017).
        state = State.Cancelled;
        // AUD2-01: the referee's withdrawBond reads settledAt; a terminal state must write it.
        settledAtTimestamp = uint64(block.timestamp);
        // IMD-3: a permissionless escape refunds the payers before cancel is called; `refund`
        // would then revert EscrowClosed and leave the table Open with settledAt 0 forever, the
        // bond locked. The same guard settle() and settleAbandoned() already carry.
        if (_paid() && VAULT.state(address(this)) == Constants.ESCROW_OPEN) VAULT.refund(address(this));
        emit DealCancelled("registration-closed");
    }

    // ------------------------------------------------------------------ play

       // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function startHand() external {
        if (state != State.Sealed && state != State.Playing) revert ErrNotSealed();
        if (_h.inProgress) revert ErrHandInPlay();
        if (handCount >= HANDS) revert ErrNoHandsLeft();

         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint8 active;
        for (uint8 i = 0; i < SEATS; i++) {
            if (_chips[i] > 0) active++;
        }
        if (active < 2) revert ErrGameOver();

        uint16 hand = handCount + 1;
        (uint16 sb, uint16 bb, uint16 ante) = _levelOf(hand);

        _resetHand(hand, active);

        // POKER-F1: the button moves one live seat from the PREVIOUS hand's button. The old
        // absolute formula (`button0 + hand - 1`, then skip dead seats) repeated a button after a
        // bust. `_resetHand` leaves `_h.button` alone, so here it still holds the last hand's.
        uint8 button = hand == 1 ? _firstActiveFrom(button0) : _nextActive(_h.button);
        _h.button = button;
        uint8 sbSeat;
        uint8 bbSeat;
        if (active == 2) {
            sbSeat = button;
            bbSeat = _nextActive(button);
        } else {
            sbSeat = _nextActive(button);
            bbSeat = _nextActive(sbSeat);
        }

        if (ante > 0) {
            for (uint8 i = 0; i < SEATS; i++) {
                if (_chips[i] > 0) _commitAnte(i, uint16(_min(ante, _chips[i])));
            }
        }
        _commit(sbSeat, uint16(_min(sb, _chips[sbSeat])));
        _commit(bbSeat, uint16(_min(bb, _chips[bbSeat])));

        // P-01 (CANRAISE-1): `_resetHand` publishes `canRaise = !folded` BEFORE the antes and
        // blinds post, so a seat whose blind (or ante) takes its last chip stayed advertised as
        // able to raise with 0 chips. Recompute from the post-action state, in the same form
        // `advanceStreet` uses, so the menu a prompt reads matches what `act` will accept.
        for (uint8 i = 0; i < SEATS; i++) {
            _h.canRaise[i] = !_h.folded[i] && !_h.allIn[i];
        }

        // The live bet is the largest blind actually posted, not the nominal BB: a short-stacked
        // big blind must not make the small blind's contribution look like an overbet.
         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint16 posted;
        for (uint8 i = 0; i < SEATS; i++) {
            if (_h.streetContrib[i] > posted) posted = _h.streetContrib[i];
        }
        _h.currentBet = posted > bb ? posted : bb;
        _h.lastRaise = bb;
        _h.fullBet = bb;
        _h.lastAggressor = bbSeat;
        _h.actor = _nextNeedingAction(bbSeat, false);
        // POKER-F2 / IMD-6: when the blinds leave at most one seat that can still bet (and it has
        // matched the live bet), no opponent can answer it — the board runs out instead of handing
        // that seat a turn on which it could fold a pot the cards must decide.
        if (_h.actor == NO_ACTOR) {
            _h.street = 3; // blinds put every live seat all-in: run the board out; showdown() pays
        } else if (_runOutDue()) {
            _h.actor = NO_ACTOR;
            _h.street = 3;
        } else {
            _h.deadline = uint64(block.timestamp) + TURN_SECONDS;
        }

        handCount = hand;
        state = State.Playing;

        emit HandStarted(hand, button, sb, bb, ante);
    }

    /// @notice The operator plays the move the model emitted, for the turn it is currently the
    ///         actor's. `act` owns the turn clock: it advances the turn counter, appends the
    ///         turn's leaf to the hand's rolling chain and arms the next deadline. The hash pair
    ///         and the signature hash are anchored as given; the bundle published at hand end must
    ///         reproduce it (ADR-0011, CONTRACT-V2-SPEC B.8).
    ///
    ///         `sigHash` is `keccak256(sig)` over the 65-byte EIP-191 signature 0G's enclave
    ///         produced for this turn. Anchoring it is what makes F3 unforgeable: the prover can
    ///         only ever present the signature the operator committed to, instead of any
    ///         signature it likes over a public digest (R-01).
    function act(uint8 kind, uint8 size, bytes32 reqHash, bytes32 respHash, bytes32 sigHash) external {
        if (msg.sender != OPERATOR) revert ErrNotOperator();
        if (!_h.inProgress) revert ErrNotPlaying();
        if (_h.actor == NO_ACTOR) revert ErrRoundOver();
        if (block.timestamp > _h.deadline) revert ErrTurnExpired();
        _apply(_h.actor, kind, size, reqHash, respHash, sigHash, false);
    }

    /// @notice Permissionless. The deterministic timeout: check when it is free, fold when facing a
    ///         bet (BUILD-SPEC 5). Never a raise, never a choice. A timeout has no signature — the
    ///         chain, not the model, made the move — so its leaf's `sigHash` is zero.
    function actTimeout() external {
        if (!_h.inProgress) revert ErrNotPlaying();
        if (_h.actor == NO_ACTOR) revert ErrRoundOver();
        if (block.timestamp <= _h.deadline) revert ErrTurnExpired();
        uint8 seat = _h.actor;
        uint8 kind = _h.streetContrib[seat] >= _h.currentBet ? KIND_CHECK : KIND_FOLD;
        _apply(seat, kind, SIZE_NONE, bytes32(0), bytes32(0), bytes32(0), true);
    }

    /// @notice The operator names where this hand's bundle was published, once, after the hand has
    ///         ended. `settle` requires a non-zero reference for every hand, so "the bundle was
    ///         never published" has an on-chain answer instead of a plausible story (B.9, R-05).
    ///
    ///         Anchoring is separate from `act` on purpose: the bundle contains the prompts, and
    ///         bodies publish at settlement (F.24), so the reference is posted when the bundle
    ///         exists rather than when the last turn lands.
    function anchorHand(uint16 hand, bytes32 bundleRef_) external {
        if (msg.sender != OPERATOR) revert ErrNotOperator();
        if (hand == 0 || hand > handCount) revert ErrBadBundleRef();
        if (hand == _h.hand && _h.inProgress) revert ErrHandInPlay();
        if (bundleRef_ == bytes32(0)) revert ErrBadBundleRef();
        if (bundleRef[hand] != bytes32(0)) revert ErrBadBundleRef();
        bundleRef[hand] = bundleRef_;
        // Anchoring is the operator's once-per-hand proof of life: `settleAbandoned` measures
        // silence from here, not from each turn (which would cost ~5,000 gas per move).
        operatorSeenAt = uint64(block.timestamp);
        emit BundleAnchored(hand, bundleRef_);
    }

       // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function advanceStreet() external {
        if (!_h.inProgress) revert ErrNotPlaying();
        if (!_bettingComplete()) revert ErrRoundNotOver();
        if (_h.street >= 3) revert ErrShowdownPending();

        _h.street += 1;
        _h.currentBet = 0;
        _h.lastRaise = _bb();
        _h.fullBet = 0;
        _h.raiseCount = 0;
        _h.actor = NO_ACTOR;
        for (uint8 i = 0; i < SEATS; i++) {
            _h.streetContrib[i] = 0;
            _h.acted[i] = false;
            _h.canRaise[i] = !_h.folded[i] && !_h.allIn[i];
        }
        _h.actor = _firstNeedingActionFromButton();
        // POKER-F2: if no seat needs action (everyone all-in), leave actor = NO_ACTOR so the
        // board is run out without handing the turn to an all-in seat.
        // A new street opens a new turn: the first actor's clock starts now, exactly as it does
        // at hand start.
        _h.deadline = uint64(block.timestamp) + TURN_SECONDS;

        uint8[5] memory b = Cards.board(uint256(seed), _h.hand);
        emit StreetAdvanced(_h.hand, _h.street, b, uint16(_pot()));
    }



    function showdown() external {
        if (!_h.inProgress) revert ErrNotPlaying();
        if (!_bettingComplete()) revert ErrRoundNotOver();
        if (_h.activeCount > 1 && _h.street < 3) revert ErrRoundOver();
        _resolveHand();
    }

    /// @notice Permissionless. The whole escrow goes to the operator; the vault holds the payout
    ///         until its fraud window has passed, so a proven cheat can never keep the fee
    ///         (BUILD-SPEC D-13). Standings are not written on chain (ADR-0009).
    ///
    ///         Every hand must be anchored AND name its bundle: an unanchored hand means no
    ///         verifiable record of at least one hand exists, so the operator's payout waits until
    ///         it does (the players' refund path stays open through `PromptVault.escape`).
    ///
    ///         An escrow that is already gone — a permissionless `escape` during play — does not
    ///         brick this call: the table still becomes Finished with a timestamp, it just has
    ///         nothing to name as a payout (CONTRACT-V2-SPEC B.10, R-11). The alternative, which
    ///         v1 shipped, locks the bond for ever.
    function settle() external {
        if (state != State.Sealed && state != State.Playing) revert ErrNotSealed();
        if (_h.inProgress) revert ErrHandInPlay();

        // Check if the escrow is still open before checking game state. If the escrow is gone
        // (permissionless escape during play), the game can be marked finished regardless of
        // who still has chips (B.10, R-11). This prevents the escaped-game deadlock where the
        // bond would be locked forever.
        bool escrowLive = !_paid() || VAULT.state(address(this)) == Constants.ESCROW_OPEN;

        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint8 alive;
        for (uint8 i = 0; i < SEATS; i++) {
            if (_chips[i] > 0) alive++;
        }
        // Only require the game to be over (all-in or finished) if the escrow is still live.
        // If the escrow is gone, we can mark the table finished immediately (no payout to protect).
        if (escrowLive && handCount < HANDS && alive > 1) revert ErrNothingToSettle();
        for (uint16 h = 1; h <= handCount; h++) {
            if (chainOf[h] == bytes32(0)) revert ErrHandNotAnchored(h);
            if (bundleRef[h] == bytes32(0)) revert ErrBundleNotAnchored(h);
        }

        state = State.Finished;
        settledAtTimestamp = uint64(block.timestamp);

        // Only name a payout if the escrow is still live. If it's gone, emit without payout.
        // `_paid()` stays in this condition: a free table has `escrowLive == true` by construction
        // (`!_paid()`), and naming a payout against a vault that never escrowed anything is the
        // state the two free-table controls exist to forbid.
        if (_paid() && escrowLive) {
            address[] memory w = new address[](1);
            w[0] = OPERATOR;
            uint16[] memory b = new uint16[](1);
            b[0] = 10_000;
            VAULT.settle(w, b);
        } else if (_paid()) {
            emit SettledWithoutPayout(handCount);
        }

        emit TableSettled(handCount, _chips);
    }

    /// @notice Only the receipt referee, only after a proven F2–F4 slash. The escrow has already
    ///         been named to the operator but not yet released, so confiscating refunds the payers
    ///         instead. Reverts if the table is unsettled or the payout has left (EscrowClosed);
    ///         the referee reports that, never reverts the slash itself.
    function onFraud() external {
        if (msg.sender != REFEREE) revert ErrNotReferee();
        if (_paid()) VAULT.confiscate(address(this));
        emit FraudConfirmed();
    }

    /// @notice Permissionless. When the operator has been silent for ABANDON_WINDOW, anyone can
    ///         close the table, refund the payers, and unblock the bond withdrawal (D3-02).
    ///         Requires the table to be sealed (open play means there is an escrow to hold), and
    ///         the hand counter is never reset, so the escrow's refund is reachable once per table.
    ///         No game state check: an in-progress hand does not block settlement if the operator
    ///         is gone (the hand is unfinishable without the operator, so the escrow cannot be
    ///         released any other way).
    function settleAbandoned() external {
        if (state != State.Sealed && state != State.Playing) revert ErrNotSealed();
        if (block.timestamp < operatorSeenAt + ABANDON_WINDOW) revert ErrNotAbandoned();

        state = State.Finished;
        settledAtTimestamp = uint64(block.timestamp);
        // P-03 (AUD2-02): a refunded table must not stay actionable. `state = Finished` alone left
        // `_h.inProgress` true, so `act`, `actTimeout` (permissionless) and `showdown` still ran on
        // a hand whose escrow is back with the payers — a timeout could even fold a seat after the
        // refund. Clear the hand, the way `_resolveHand` does.
        _h.inProgress = false;
        _h.actor = NO_ACTOR;

        // Refund the payers, never name a winner. The table is now unsettleable (state == Finished)
        // so this is the only payout path. An escrow that already escaped (a permissionless escape
        // during play) has nothing left to refund, and `refund()` would revert `EscrowClosed` —
        // which would brick the hatch that exists to unblock a departed operator.
        if (_paid() && VAULT.state(address(this)) == Constants.ESCROW_OPEN) VAULT.refund(address(this));

        emit TableAbandoned(handCount);
    }

                // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function _apply(
        uint8 seat,
        uint8 kind,
        uint8 size,
        bytes32 reqHash,
        bytes32 respHash,
        bytes32 sigHash,
        bool isTimeout
    ) private {
        uint16 toCall = _h.streetContrib[seat] >= _h.currentBet ? 0 : _h.currentBet - _h.streetContrib[seat];
        uint32 before = _chips[seat];

        if (kind == KIND_FOLD) {
            _h.folded[seat] = true;
            _h.activeCount -= 1;
        } else if (kind == KIND_CHECK) {
            if (toCall != 0) revert ErrIllegalAction();
        } else if (kind == KIND_CALL) {
            uint32 amt = _min(toCall, _chips[seat]);
            if (amt > 0) _commit(seat, uint16(amt));
        } else if (kind == KIND_BET) {
            if (_h.currentBet != 0) revert ErrIllegalAction();
            uint32 amt = size == SIZE_ALL_IN ? _chips[seat] : _menuAmount(_pot(), 0, size);
            uint32 bb = _bb();
            if (amt < bb) amt = bb;
            if (amt > _chips[seat]) amt = _chips[seat];
            if (amt == 0) revert ErrIllegalAction();
            _commit(seat, uint16(amt));
            _h.currentBet = _h.streetContrib[seat];
            _h.lastRaise = _h.streetContrib[seat] < bb ? uint16(bb) : _h.streetContrib[seat];
            _h.lastAggressor = seat;
            _h.raiseCount += 1;
            // POKER-F5: a sub-minimum all-in BET is not a full bet, so it does not reopen the
            // betting for a seat that already acted. `lastRaise` stays at the minimum bet so a
            // later raise is a COMPLETION to it (POKER-F6), not bet + BB. A full bet moves the
            // full-bet level (IMD-7).
            if (_h.streetContrib[seat] >= bb) {
                _h.fullBet = _h.streetContrib[seat];
                _reopen(seat);
            }
        } else if (kind == KIND_RAISE) {
            if (_h.currentBet == 0 || !_h.canRaise[seat]) revert ErrIllegalAction();
            uint32 raiseBy = size == SIZE_ALL_IN ? _chips[seat] : _menuAmount(_pot(), toCall, size);
            uint256 to = uint256(_h.currentBet) + raiseBy;
            // POKER-F6: over a sub-minimum all-in bet, a raise COMPLETES to the minimum bet
            // (`bb`), it is not `currentBet + lastRaise`. Above the minimum, the normal rule
            // applies: a full raise must match the last full raise.
            uint256 minTo = _h.currentBet < _bb() ? uint256(_bb()) : uint256(_h.currentBet) + _h.lastRaise;
            uint256 maxTo = uint256(_h.streetContrib[seat]) + _chips[seat];
            if (to < minTo) to = minTo;
            if (to > maxTo) to = maxTo;
            if (to <= _h.currentBet) revert ErrIllegalAction();
            _commit(seat, uint16(to - _h.streetContrib[seat]));
            // IMD-7: a raise is a FULL raise when it is at least `lastRaise` above the street's
            // last full bet level — not above a sub-minimum all-in that moved currentBet part of
            // the way. A checker facing a completion to a full bet (25 over a 15 shove, bb 20) is
            // therefore reopened. The new last raise is the increase over that level.
            if (to - _h.fullBet >= _h.lastRaise) {
                _h.lastRaise = uint16(to - _h.fullBet);
                _h.fullBet = uint16(to);
                _h.raiseCount += 1;
                _reopen(seat);
            }
            _h.currentBet = uint16(to);
            _h.lastAggressor = seat;
        } else {
            revert ErrIllegalAction();
        }

        _h.acted[seat] = true;
        _h.canRaise[seat] = false;
        _h.turn += 1;

        uint8 recordedKind = isTimeout ? KIND_TIMEOUT : kind;
        uint8 recordedSize = isTimeout ? SIZE_NONE : size;

        // Every turn is a leaf, including a forced timeout: a timeout is a move the chain made,
        // and the hand root has to account for it (ADR-0011). Nine words — `sigHash` last — and
        // `ReceiptVerifier` rebuilds this exact preimage (CONTRACT-V2-SPEC A.2).
        bytes32 leaf = keccak256(
            abi.encode(
                reqHash,
                respHash,
                MODEL_ID,
                PARAMS_HASH,
                _h.turn,
                seat,
                recordedKind,
                recordedSize,
                sigHash
            )
        );
        _h.chain = keccak256(abi.encode(_h.chain, leaf));

        if (isTimeout) {
            emit TimedOut(_h.hand, _h.turn, seat, recordedKind);
        } else {
            emit Acted(
                _h.hand,
                _h.turn,
                seat,
                recordedKind,
                recordedSize,
                _h.streetContrib[seat],
                _chips[seat],
                reqHash,
                respHash,
                sigHash
            );
        }
        if (before > 0 && _chips[seat] == 0) _h.allIn[seat] = true;

        _afterAction(seat);

        // The clock moves with the actor: no separate beginTurn(), so a turn is one transaction.
        _h.deadline = _h.inProgress && _h.actor != NO_ACTOR
            ? uint64(block.timestamp) + TURN_SECONDS
            : 0;
    }

    function _afterAction(uint8 seat) private {
        if (_h.activeCount <= 1) {
            _resolveHand();
            return;
        }

        if (_bettingComplete()) {
            // IMD-6: zero or one seat left that can still bet, and it has matched. No opponent
            // can answer it, so betting is over and the cards decide: run the board out rather
            // than hand the lone seat a turn on which it could fold a called pot.
            if (_runOutDue() && _h.street < 3) _h.street = 3;
            _h.actor = NO_ACTOR;
            return;
        }

        _h.actor = _nextNeedingAction(seat, false);
    }

    /// @dev True when no seat can answer a bet: at most one non-folded seat is not all-in, and
    ///      that seat (if there is one) has already matched the live bet. Used by `_afterAction`
    ///      and `startHand` to switch to a board run-out (IMD-6).
    function _runOutDue() private view returns (bool) {
        uint8 live;
        for (uint8 i = 0; i < SEATS; i++) {
            if (_h.folded[i] || _h.allIn[i]) continue;
            live += 1;
            if (_h.streetContrib[i] < _h.currentBet) return false;
        }
        return live <= 1;
    }

    function _reopen(uint8 exceptSeat) private {
        for (uint8 i = 0; i < SEATS; i++) {
            if (i != exceptSeat && !_h.folded[i] && !_h.allIn[i]) _h.canRaise[i] = true;
        }
    }

    // ------------------------------------------------------------- settlement

       // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function _resolveHand() private {
        uint16 hand = _h.hand;
        uint8[5] memory b = Cards.board(uint256(seed), hand);

        // Return an uncalled bet before layering pots.
         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint8 top;
         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint16 topAmt;
         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint16 second;
        for (uint8 i = 0; i < SEATS; i++) {
            uint16 c = _h.handContrib[i];
            if (c > topAmt) {
                second = topAmt;
                topAmt = c;
                top = i;
            } else if (c > second) {
                second = c;
            }
        }
        if (topAmt > second) {
            uint16 refund = topAmt - second;
            _chips[top] += refund;
            _h.handContrib[top] -= refund;
            if (_h.allIn[top]) _h.allIn[top] = _chips[top] == 0;
        }

        // Scores for every live hand.
        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint32[6] memory scores;
        for (uint8 i = 0; i < SEATS; i++) {
            if (!_h.folded[i]) {
                (uint8 c0, uint8 c1) = Cards.hole(uint256(seed), hand, i);
                scores[i] = HandEval.score7(c0, c1, _packBoard(b));
            }
        }

        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint8 winnerMask = _awardPots(scores);
        chainOf[hand] = _h.chain;
        boardPackedOf[hand] = _packBoard(b);
        winnerMaskOf[hand] = winnerMask;
        potOf[hand] = _totalContrib();

        _h.inProgress = false;
        _h.actor = NO_ACTOR;

        emit HandEnded(hand, b, winnerMask, _chips, _h.chain);
    }

    // ----------------------------------------------------------------- helpers

    /// @dev Pot layering, extracted so the conservation rule has one implementation and one test.
    ///      Layers are contribution bands; a layer whose contributors all folded has no winner, and
    ///      its chips roll into the next layer that does. Any carry left at the top goes to the best
    ///      live hand: a pot with no claimant is chips destroyed (CONTRACT-V2-SPEC B.11, AUD-2 F1).
    function _awardPots(uint32[6] memory scores) internal returns (uint8 winnerMask) {
        uint8[6] memory order = _orderFromButton(_h.hand);

         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
         uint16 prev;
         // A layer whose contributors have all folded has no winner to pay; its chips roll into the
         // next layer that does. Without this, a short all-in survivor loses the folded layer and
         // `Σ chips` no longer conserves (AUD-2 F1: 220 pot paid 180 — CONTRACT-V2-SPEC B.11).
         // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint32 carry;
        // IMD-5: the winner set of the highest layer that actually paid (its threshold and its
        // best score). An orphan layer above every live stake belongs to that set — the seats
        // still contesting the pot — not to the best hand overall.
        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint16 paidNext;
        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        uint32 paidBest;
        // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
        bool paid;
        for (uint8 lvl = 0; lvl < SEATS; lvl++) {
             uint16 next = type(uint16).max;
             for (uint8 i = 0; i < SEATS; i++) {
                 uint16 c = _h.handContrib[i];
                 if (c > prev && c < next) next = c;
             }
             if (next == type(uint16).max) break;

             // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
             uint32 potPart;
             for (uint8 i = 0; i < SEATS; i++) {
                 uint16 c = _h.handContrib[i];
                 potPart += (c < next ? c : next) - (c < prev ? c : prev);
             }

             // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
             uint32 best;
             // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
             bool any;
             for (uint8 i = 0; i < SEATS; i++) {
                 if (_h.folded[i] || _h.handContrib[i] < next) continue;
                 if (!any || scores[i] > best) {
                     best = scores[i];
                     any = true;
                 }
             }
             if (potPart == 0) {
                 prev = next;
                 continue;
             }
             if (!any) {
                 carry += potPart;
                 prev = next;
                 continue;
             }

             // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
             uint32 layerPot = potPart + carry;
             carry = 0;

             // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
             uint8 winners;
             // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
             uint8 firstWinner;
             for (uint8 k = 0; k < SEATS; k++) {
                 uint8 i = order[k];
                 if (_h.folded[i] || _h.handContrib[i] < next || scores[i] != best) continue;
                 winners++;
                 if (winners == 1) firstWinner = i;
             }
             uint32 share = layerPot / winners;
             uint32 rem = layerPot - uint32(uint256(share) * winners);
             for (uint8 k = 0; k < SEATS; k++) {
                 uint8 i = order[k];
                 if (_h.folded[i] || _h.handContrib[i] < next || scores[i] != best) continue;
                 _chips[i] += share;
                 winnerMask |= uint8(1) << i;
             }
             _chips[firstWinner] += rem;
            paidNext = next;
            paidBest = best;
            paid = true;
            prev = next;
        }

        // Every layer above the last winner was folded out. Those chips go to the winner set of
        // the highest layer that had an eligible live seat — split, and the odd chip in button
        // order, like any other layer (IMD-5). A pot with no claimant is chips destroyed, and
        // `Σ chips` is a hard invariant.
        if (carry != 0) {
            if (paid) {
                // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
                uint8 winners;
                // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
                uint8 firstWinner;
                for (uint8 k = 0; k < SEATS; k++) {
                    uint8 i = order[k];
                    if (_h.folded[i] || _h.handContrib[i] < paidNext || scores[i] != paidBest) continue;
                    winners++;
                    if (winners == 1) firstWinner = i;
                }
                uint32 share = carry / winners;
                uint32 rem = carry - uint32(uint256(share) * winners);
                for (uint8 k = 0; k < SEATS; k++) {
                    uint8 i = order[k];
                    if (_h.folded[i] || _h.handContrib[i] < paidNext || scores[i] != paidBest) continue;
                    _chips[i] += share;
                    winnerMask |= uint8(1) << i;
                }
                _chips[firstWinner] += rem;
            } else {
                // No layer had a live claimant: the best live hand takes the orphan money.
                // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
                uint32 bestLive;
                // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
                bool anyLive;
                // slither-disable-next-line uninitialized-local — Solidity zero-initialises locals
                uint8 bestSeat;
                for (uint8 i = 0; i < SEATS; i++) {
                    if (_h.folded[i]) continue;
                    if (!anyLive || scores[i] > bestLive) {
                        bestLive = scores[i];
                        anyLive = true;
                        bestSeat = i;
                    }
                }
                if (anyLive) {
                    _chips[bestSeat] += carry;
                    winnerMask |= uint8(1) << bestSeat;
                }
            }
        }
    }

          // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function _resetHand(uint16 hand, uint8 active) private {
        _h.hand = hand;
        _h.street = 0;
        _h.actor = NO_ACTOR;
        _h.activeCount = active;
        _h.currentBet = 0;
        _h.lastRaise = 0;
        _h.fullBet = 0;
        _h.lastAggressor = NO_ACTOR;
        _h.turn = 0;
        _h.raiseCount = 0;
        _h.chain = bytes32(0);
        _h.inProgress = true;
        _h.deadline = 0;
        for (uint8 i = 0; i < SEATS; i++) {
            _h.handContrib[i] = 0;
            _h.streetContrib[i] = 0;
            _h.folded[i] = _chips[i] == 0;
            _h.allIn[i] = false;
            _h.acted[i] = false;
            _h.canRaise[i] = !_h.folded[i];
        }
    }

    /// @dev A bet: counts toward the street and the hand.
          // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function _commit(uint8 seat, uint16 amount) private {
        if (amount == 0) return;
        _chips[seat] -= amount;
        _h.handContrib[seat] += amount;
        _h.streetContrib[seat] += amount;
        if (_chips[seat] == 0) _h.allIn[seat] = true;
    }

    /// @dev An ante counts toward the hand but not toward the street's current bet, so the BB is
    ///      the preflop `currentBet` and a min-raise is to 2×BB (G-11).
          // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function _commitAnte(uint8 seat, uint16 amount) private {
        if (amount == 0) return;
        _chips[seat] -= amount;
        _h.handContrib[seat] += amount;
        if (_chips[seat] == 0) _h.allIn[seat] = true;
    }

    function _bettingComplete() internal view returns (bool) {
        for (uint8 i = 0; i < SEATS; i++) {
            if (_needsAction(i)) return false;
        }
        return true;
    }

    function _needsAction(uint8 seat) internal view returns (bool) {
        if (_h.folded[seat] || _h.allIn[seat]) return false;
        return !_h.acted[seat] || _h.streetContrib[seat] < _h.currentBet;
    }

             // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function _nextNeedingAction(uint8 from, bool inclusive) private view returns (uint8) {
        uint8 start = inclusive ? 0 : 1;
        for (uint8 k = start; k < SEATS + start; k++) {
            uint8 s = uint8((uint256(from) + k) % SEATS);
            if (_needsAction(s)) return s;
        }
        return NO_ACTOR;
    }

          // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function _firstNeedingActionFromButton() private view returns (uint8) {
        uint8 button = _buttonOf(_h.hand);
        for (uint8 k = 1; k <= SEATS; k++) {
            uint8 s = uint8((uint256(button) + k) % SEATS);
            if (_needsAction(s)) return s;
        }
        return NO_ACTOR;
    }

           // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function _firstActiveFrom(uint8 from) internal view returns (uint8) {
        for (uint8 k = 0; k < SEATS; k++) {
            uint8 s = uint8((uint256(from) + k) % SEATS);
            if (_chips[s] > 0) return s;
        }
        revert ErrGameOver();
    }

           // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function _nextActive(uint8 from) internal view returns (uint8) {
        for (uint8 k = 1; k <= SEATS; k++) {
            uint8 s = uint8((uint256(from) + k) % SEATS);
            if (_chips[s] > 0) return s;
        }
        revert ErrGameOver();
    }

           // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function _buttonOf(uint16 hand) internal view returns (uint8) {
        // Once the hand is dealt its button is a fact, not a function of who still has chips.
        if (hand != 0 && hand == _h.hand) return _h.button;
        // Only hand 1's button is knowable in advance; later ones depend on who busts (POKER-F1).
        return _firstActiveFrom(button0);
    }

    /// @dev Seat order from the button's left, button last — the odd-chip order.
             // slither-disable-next-line weak-prng — deterministic seat rotation derived from the committed seed, not randomness
    function _orderFromButton(uint16 hand) internal view returns (uint8[6] memory order) {
        uint8 button = _buttonOf(hand);
        for (uint8 i = 1; i <= SEATS; i++) {
            order[i - 1] = uint8((uint256(button) + i) % SEATS);
        }
    }

    function _levelOf(uint16 hand) private pure returns (uint16 sb, uint16 bb, uint16 ante) {
        if (hand <= 15) return (10, 20, 0);
        if (hand <= 30) return (15, 30, 5);
        return (25, 50, 10);
    }

           // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function _bb() private view returns (uint16 bb) {
        (, bb,) = _levelOf(_h.hand == 0 ? 1 : _h.hand);
    }

    function _menuAmount(uint32 pot, uint16 toCall, uint8 size) private pure returns (uint32) {
        uint256 base = uint256(pot) + toCall;
        if (size == SIZE_THIRD) return uint32(base / 3);
        if (size == SIZE_TWO_THIRDS) return uint32((base * 2) / 3);
        if (size == SIZE_POT) return uint32(base);
        revert ErrIllegalAction();
    }

    function _pot() private view returns (uint32 p) {
        for (uint8 i = 0; i < SEATS; i++) {
            p += _h.handContrib[i];
        }
    }

    function _totalContrib() private view returns (uint16 p) {
        for (uint8 i = 0; i < SEATS; i++) {
            p += _h.handContrib[i];
        }
    }

    function _packBoard(uint8[5] memory b) private pure returns (uint40) {
        return uint40(b[0]) | (uint40(b[1]) << 8) | (uint40(b[2]) << 16) | (uint40(b[3]) << 24)
            | (uint40(b[4]) << 32);
    }

    function _min(uint256 a, uint256 b) private pure returns (uint32) {
        return uint32(a < b ? a : b);
    }

    // ----------------------------------------------------------------- views

    function seats() external view returns (address[6] memory out) {
        for (uint8 i = 0; i < SEATS; i++) {
            out[i] = _seats[i].wallet;
        }
    }

    /// @notice The strategy digest seat `seat` committed to. What pp-verify hashes the published
    ///         prompt against (SILO). Replaces `commitOf`, whose struct no longer exists.
    function promptHashOf(uint8 seat) external view returns (bytes32) {
        return _seats[seat].promptHash;
    }

    /// @notice The committed prompt length in code points, so a published prompt can be checked
    ///         for the same size the seat committed to (SILO).
    function promptLenOf(uint8 seat) external view returns (uint16) {
        return _seats[seat].promptLen;
    }



    function chips() external view returns (uint32[6] memory) {
        return _chips;
    }

    /// @dev Kept for the reader (pp-verify prints it): paid-ness is the deploy price, so the tier
    ///      is a fact of the escrow, not a flag anyone can flip (ADR-0010).
    function tier() external view returns (uint8) {
        return _paid() ? 1 : 0;
    }

    function settledAt() external view returns (uint64) {
        return settledAtTimestamp;
    }

    function holeCards(uint16 hand, uint8 seat) external view returns (uint8, uint8) {
        return Cards.hole(uint256(seed), hand, seat);
    }

    function boardOf(uint16 hand) external view returns (uint8[5] memory) {
        return Cards.board(uint256(seed), hand);
    }

    function receiptChainOf(uint16 hand) external view returns (bytes32) {
        return chainOf[hand];
    }

    function liveActor() external view returns (uint8) {
        return _h.actor;
    }

    function liveDeadline() external view returns (uint64) {
        return _h.deadline;
    }

    function liveStreet() external view returns (uint8) {
        return _h.street;
    }

    function contribOf(uint8 seat) external view returns (uint16) {
        return _h.handContrib[seat];
    }

    function streetContribOf(uint8 seat) external view returns (uint16) {
        return _h.streetContrib[seat];
    }

    function currentBet() external view returns (uint16) {
        return _h.currentBet;
    }

    function lastRaise() external view returns (uint16) {
        return _h.lastRaise;
    }

    function handNow() external view returns (uint16) {
        return _h.hand;
    }

          // slither-disable-next-line incorrect-equality — internal counters compared to a constant; no rebasing token is involved
    function buttonNow() external view returns (uint8) {
        return _buttonOf(_h.hand == 0 ? 1 : _h.hand);
    }

    function inProgress() external view returns (bool) {
        return _h.inProgress;
    }



    function turnIndex() external view returns (uint16) {
        return _h.turn;
    }

    /// @notice Everything a real player sees about the current betting state, in one call
    ///         (CONTRACT-V2-SPEC F.23). Without per-street contributions, the aggressor and the
    ///         raise count, a prompt cannot express "as the preflop aggressor", "facing a 3-bet"
    ///         or "after the flop checks through" — the six personas collapse into three
    ///         behaviours and the product becomes a style dial. `canRaise` carries the short-all-in
    ///         no-reopen rule, so a prompt can tell "I may raise" from "I may only call".
    function actionState() external view returns (ActionState memory a) {
        a.street = _h.street;
        a.actor = _h.actor;
        a.button = _buttonOf(_h.hand == 0 ? 1 : _h.hand);
        a.lastAggressor = _h.lastAggressor;
        a.raiseCount = _h.raiseCount;
        a.currentBet = _h.currentBet;
        a.lastRaise = _h.lastRaise;
        a.streetContrib = _h.streetContrib;
        a.chips = _chips;
        a.folded = _h.folded;
        a.allIn = _h.allIn;
        a.canRaise = _h.canRaise;
        a.pot = _pot();
    }

    function foldedOf(uint8 seat) external view returns (bool) {
        return _h.folded[seat];
    }

    function levelOf(uint16 hand) external pure returns (uint16 sb, uint16 bb, uint16 ante) {
        return _levelOf(hand);
    }
}
