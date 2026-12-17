// SPDX-License-Identifier: MIT
pragma solidity 0.8.34;

import {Constants, IPromptTableReferee, ITableVerdict} from "./interfaces/Types.sol";

/// @title ReceiptVerifier — per-table bond and dispute court for Mad Holdem, one hand at a time.
/// @notice BUILD-SPEC §2.5, ADR-0011, CONTRACT-V2-SPEC §A. There is no per-turn receipt registry:
///         every turn is one transaction on `PromptTable`, and its hashes are folded into that
///         hand's rolling chain, which the table anchors when the hand ends. The operator posts ONE
///         ETH bond for the table. Anyone may prove one of three faults (F2–F4) from a hand's
///         published bundle and the table's anchored root, and takes a share of the whole bond.
///         No owner, no pause, no proxy, no upgrade, no parameter that can be raised after deploy.
///
///         Portability red line: this contract does not know what 0G is. The signing key is an
///         immutable constructor argument; nothing here asks a registry who the TEE is.
///
/// ---------------------------------------------------------------------------------------------
/// THE SIGNED TEXT (v2 — what 0G actually signs; see docs/TEEML-VERIFICATION.md)
///
///   text   = "<reqHash 64 lowercase hex, no 0x>:<respHash 64 lowercase hex, no 0x>"   (129 bytes)
///   digest = keccak256("\x19Ethereum Signed Message:\n129" || text)
///
///   `sig` is 65 bytes `r || s || v`, `v ∈ {27,28}` (0/1 accepted and normalised). The signature
///   covers exactly the two hashes the table anchored — that is the whole proof: the enclave saw
///   this request and produced this response. Because the router hashes the canonical
///   (sorted-key, compact) request and drops `x_0g_trace` from the response, this text is
///   reproducible by a third party from the published body. `v1` verified a digest nobody signed,
///   which is why any stranger's signature used to be able to slash an honest table (R-01).
///
/// ---------------------------------------------------------------------------------------------
/// THE LEAF (9 words — CONTRACT-V2-SPEC A.2)
///
///   keccak256(abi.encode(reqHash, respHash, MODEL_ID, PARAMS_HASH, turn, seat, kind, size, sigHash))
///
///   `sigHash` is the last word, so the operator commits to ONE signature per turn at anchor time
///   and a prover cannot substitute a different one later. `PromptTable._apply` builds the identical
///   preimage; `test_the_anchored_leaf_is_the_leaf_the_verifier_recomputes` anchors a real turn on
///   one side and rebuilds it on the other.
///
/// ---------------------------------------------------------------------------------------------
/// SLASH EVIDENCE (`slash(uint8 class, uint16 hand, bytes calldata evidence)`):
///
///   evidence = abi.encode(bytes32[] leaves, uint256 index, bytes body, bytes sig)
///
///   `index` names the leaf the fault is about by its position in the hand (0-based). The body
///   must hash to THAT leaf's reqHash (F2) or respHash (F3/F4), else `BadBody`. Naming by
///   position, not by hash, is DELTA-1 D1-2's fix: a duplicated receipt can no longer hide a
///   relabelled twin, nor make the evidence ambiguous.
///
///   `leaves` is the hand's leaf preimages, in turn order, flattened: nine 32-byte words per leaf.
///   The contract recomputes the hand's rolling chain from them:
///
///       c = 0; for each leaf: c = keccak256(abi.encode(c, keccak256(abi.encode(<the 9 words>))))
///
///   and requires `c == ITableVerdict(TABLE).receiptChainOf(hand)`, else `BadRecord()`. Because the
///   table encoded canonical uint16/uint8 values, a non-canonical word cannot reproduce the root;
///   after this check every word is the value the table hashed.
///
///   class 2 (F2, view). `sha256(body)` is one leaf's `reqHash`; the canon-v5 cards line
///            `CARDS Ah 5c` (envelope-v2) is the machine-readable fact, and it must be the LAST
///            line of the SYSTEM message — exactly one marker, nothing after it. Its two tags must
///            be `ITableVerdict.holeCards(hand, seat)` in dealt order, so a swapped pair is a
///            mismatch rather than an ambiguity to rule on. A line that matches is not a violation
///            (`NoViolation`); an ANCHORED request with no readable line (zero markers, two, or
///            trailing bytes) is a violation. A body that matches no anchored request is `BadBody`.
///
///   class 3 (F3, signature). `sha256(body)` is one leaf's `respHash`; `keccak256(sig)` must equal
///            that leaf's anchored `sigHash` (else `BadRecord` — the evidence is not about the
///            anchored turn); and the EIP-191 recovery of the text above must be a key other than
///            `TEE_SIGNER`. A genuine signature is not a violation (`NoViolation`). This is the
///            polarity that the v1 test inverted: proving F3 now needs the anchored signature to
///            NOT be the TEE's, and no stranger can reach that state.
///
///   class 4 (F4, move). `sha256(body)` is one leaf's `respHash`, and the move the body carries
///            differs from the leaf's `(kind, size)`. The move is read from the body in either of
///            the two shapes an honest turn can produce:
///
///              * the bare `"MOVE|" k "|" s "\n"` prefix at byte 0 (the offline fixture, and an
///                honest retry after a malformed model reply), or
///              * inside the provider's response document — the shape canon-v4 signs — located by
///                the structural needle `"content":"` at `choices[0].message.content`. Inside a
///                JSON string a quote is escaped, so that needle is PART OF THE DOCUMENT'S
///                STRUCTURE, not of its text: a model's own prose cannot manufacture one. Its
///                newline is Go-escaped (`\n` as backslash + 'n'), so the terminator is accepted
///                in either spelling.
///
///            A matching move is not a violation; a move that differs is the fraud. If NO move can
///            be located (no key, a short body, a non-hex kind, a size outside 0..3/F) in a body the
///            operator ANCHORED, that is also the fraud: see "NO REFUSAL PAYS THE ACCUSED" below.
///
///   class 5 (F5, missing body) is REMOVED. A body nobody published is not a slash: `settle`
///   requires every hand to be anchored AND its bundle reference posted, and pp-verify reports a
///   hand whose bundle does not reproduce its root as a CHAIN/MOVE finding.
///
///   On a proven violation the whole bond is forfeited: `PROVER_BPS` to the caller, the rest to
///   `penalties[TREASURY]`, `bond = 0`, `slashed = true`, and `ITableVerdict(TABLE).onFraud()` is
///   called in a low-level call so a table that cannot confiscate can never revert the slash the
///   prover paid gas for.
///
/// ---------------------------------------------------------------------------------------------
/// ECONOMICS. The bond is one ETH balance for the table; `REQUIRED_BOND_WEI` is the deploy
/// argument that sizes it, and the table holds the same number as its own immutable. v1 sized the
/// bond as `ENTRY_FEE * SEATS` in token units and paid it in wei — a 6,000,000 wei bond (~$0.00002)
/// underwriting a $6 escrow, so every fraud was free (R-03). A proven F2–F4 forfeits all of it.
/// `PROVER_BPS = 500` (5%) goes to `msg.sender`; the remainder is credited to
/// `penalties[TREASURY]`, a pull-payment claim the treasury withdraws. `withdrawBond` pays the
/// recorded `bondOwner` only — v1 paid `msg.sender`, so anyone took the bond (R-02) — and only
/// after the table has settled and its dispute window has passed.


/// @notice The court's move grammar, callable without deploying anything.
///
///         Exists for ONE reason: `tests/contracts/CourtConformance.t.sol` must pin the court's
///         notion of "readable" to the runner's, against every legal move in the provider's
///         response-document shape (generated from MockModel; no live 0G capture is committed). The
///         two implementations cannot share code (ADR-0002 / no Python in Solidity), so the pin is
///         the guarantee. A copy of the parser in the test would pin nothing at all.
///
/// @dev `ReceiptVerifier._tryParseMove` delegates here, so there is exactly one implementation.
library JudgeParse {
    function move(bytes memory body) internal pure returns (bool ok, uint8 kind, uint8 size) {
    uint256 at;
    if (body.length > 0 && body[0] == "M") {
        at = 0;
    } else if (body.length > 0 && body[0] == "{") {
        (bool okAt, uint256 found) = findContentValue(body);
        if (!okAt) return (false, 0, 0);
        at = found;
    } else {
        return (false, 0, 0);
    }
    // "MOVE|" k "|" s, then the newline in either spelling, then nothing required after it.
    uint256 need = at + 8;
    if (body.length < need) return (false, 0, 0);
    if (
        body[at] != "M" || body[at + 1] != "O" || body[at + 2] != "V" || body[at + 3] != "E"
            || body[at + 4] != "|" || body[at + 6] != "|"
    ) return (false, 0, 0);
    (bool okKind, uint8 k) = nibble(body[at + 5]);
    if (!okKind) return (false, 0, 0);
    // The kind digit goes through `nibble`, which accepts 0..4 and rejects everything else, as
    // canon does. The SIZE digit does NOT: a lower-case `f` used to read as 15 == SIZE_NONE, so
    // "MOVE|2|f" was a move to the court and unparseable to the runner (IMD-4). Accept only the
    // five characters canon accepts.
    uint8 c8 = uint8(body[at + 7]);
    uint8 sz;
    if (c8 == 0x46) {
        sz = Constants.SIZE_NONE; // 'F'
    } else if (c8 >= 0x30 && c8 <= 0x33) {
        sz = c8 - 0x30; // '0'..'3'
    } else {
        return (false, 0, 0);
    }
    if (k > Constants.KIND_RAISE) return (false, 0, 0);
    if (sz == Constants.SIZE_NONE) {
        if (k == Constants.KIND_BET || k == Constants.KIND_RAISE) return (false, 0, 0);
    } else if (sz > Constants.SIZE_ALL_IN) {
        return (false, 0, 0);
    } else if (k == Constants.KIND_FOLD || k == Constants.KIND_CHECK || k == Constants.KIND_CALL) {
        return (false, 0, 0);
    }
    // The terminator: a literal newline in the bare form (byte 8 of the response text is 0x0a in
    // canon), or Go's two-byte `\n` escape inside the JSON document's content string. canon takes
    // the bare form's byte 8 as a literal newline only, so a two-byte backslash-n there is not a
    // move (IMD-4). Any other byte means the "move" is prose that happens to start with MOVE|.
    if (body[0] == "M") {
        return (body.length > at + 8 && body[at + 8] == "\n") ? (true, k, sz) : (false, 0, 0);
    }
    if (body.length > at + 8 && body[at + 8] == "\n") return (true, k, sz);
    if (body.length > at + 9 && body[at + 8] == "\\" && body[at + 9] == "n") return (true, k, sz);
    return (false, 0, 0);
}

    function findContentValue(bytes memory body) internal pure returns (bool ok, uint256 at) {
        for (uint256 i = 0; i + 11 <= body.length; i++) {
            if (
                body[i] == '"' && body[i + 1] == "c" && body[i + 2] == "o" && body[i + 3] == "n"
                    && body[i + 4] == "t" && body[i + 5] == "e" && body[i + 6] == "n"
                    && body[i + 7] == "t" && body[i + 8] == '"' && body[i + 9] == ":"
                    && body[i + 10] == '"'
            ) {
                return (true, i + 11);
            }
        }
        return (false, 0);
    }

    function nibble(bytes1 ch) internal pure returns (bool ok, uint8 value) {
        uint8 c = uint8(ch);
        if (c >= 0x30 && c <= 0x39) return (true, c - 0x30);
        if (c >= 0x61 && c <= 0x66) return (true, c - 0x61 + 10);
        if (c >= 0x41 && c <= 0x46) return (true, c - 0x41 + 10);
        return (false, 0);
    }
}

function courtTryParseMove(bytes memory body) pure returns (bool ok, uint8 kind, uint8 size) {
    return JudgeParse.move(body);
}

contract ReceiptVerifier {
    // ---------------------------------------------------------------------------- constants

    /// @notice Share of a slash paid to the caller that proved it. 5%.
    uint16 public constant PROVER_BPS = 500;

    /// @dev The gas `onFraud()` needs to confiscate a six-payer escrow with cold storage, plus a
    ///      margin. `_forfeit` reverts below it rather than land a slash whose confiscation runs
    ///      out of gas (IMD-1). Measured on the sweep in tests/contracts/ImdAudit.t.sol: a slash
    ///      needs ~600k gas left at this point (728k transaction gas); the floor adds 25% headroom,
    ///      so the confiscation never sits on the edge of running out.
    uint256 private constant ON_FRAUD_GAS_FLOOR = 750_000;

    uint256 public constant BPS = 10_000;

    /// @dev Words per leaf preimage: reqHash, respHash, modelId, paramsHash, turn, seat, kind,
    ///      size, sigHash.
    uint256 public constant LEAF_WORDS = 9;

    /// @dev Length of the text 0G's enclave signs: two 32-byte hashes as 64 hex chars, colon-joined.
    uint256 private constant SIGNED_TEXT_LEN = 129;

    /// @dev secp256k1 group order / 2: the largest `s` a canonical signature may carry.
    uint256 private constant SECP256K1N_HALF =
        0x7fffffffffffffffffffffffffffffff5d576e7357a4501ddfe92f46681b20a0;

    // ---------------------------------------------------------------------------- immutables

    /// @notice The one table this verifier referees: one bond, one chain to compare against.
    address public immutable TABLE;
    /// @notice Where a forfeited bond's non-prover remainder is credited. The treasury holds a
    ///         pull-payment claim, so a hostile treasury cannot block a slash.
    address public immutable TREASURY;
    /// @notice The only key whose signatures count as inference (F3).
    address public immutable TEE_SIGNER;
    /// @notice The bond a table must post before `seal()`, in wei. Sizing is a deploy decision
    ///         (ETH price × one entry fee per seat); the verifier only enforces the balance.
    uint256 public immutable REQUIRED_BOND_WEI;
    /// @notice How long after `settle()` a hand can still be disputed. Constructor: >= 7 days (10 days gives the operator time to settle after games end; 7 days is the proven challenge window).
    uint64 public immutable DISPUTE_WINDOW;

    // ---------------------------------------------------------------------------- storage

    /// @notice The table's bond. One balance: there is no per-turn slice to lock.
    uint256 public bond;
    /// @notice Slash remainders, keyed by the address allowed to withdraw them (the treasury).
    mapping(address => uint256) public penalties;
    /// @notice A table can be slashed once; after that its bond is gone and the payout is closed.
    bool public slashed;

    uint256 private _entered;

    // ---------------------------------------------------------------------------- events

    event BondDeposited(address indexed depositor, uint256 amount, uint256 balance);
    event BondWithdrawn(address indexed operator, uint256 amount, uint256 balance);
    event PenaltiesWithdrawn(address indexed treasury, uint256 amount);
    event Slashed(uint8 indexed class, uint16 indexed hand, uint256 amount, address prover);
    /// @dev The table's `onFraud()` was called after the slash. `ok == false` means the table had
    ///      nothing left to confiscate (already released); the slash stands either way.
    event FraudReported(address indexed table, bool ok);

    // ---------------------------------------------------------------------------- errors

    error ZeroAddress();
    error ZeroAmount();
    error BadClass();
    error BadBody();
    error BadSig();
    error BadRecord();
    error NoViolation();
    error TableNotSettled();
    error NotFinal();
    error BadWindow();
    error InsufficientBond();
    /// @dev A slash sent with too little gas to confiscate the escrow (IMD-1).
    error InsufficientGas();
    error TransferFailed();
    error Reentrant();

    // ---------------------------------------------------------------------------- construction

    /// @param table            the one table this verifier referees.
    /// @param treasury         receives the 95% remainder of a forfeited bond (pull payment).
    /// @param teeSigner        the key whose signatures count for F3; immutable per deployment.
    /// @param requiredBondWei  the bond `seal()` requires, in wei, as ETH not token units.
    /// @param disputeWindow    how long after settlement a hand stays disputable; >= 1 hours.
    constructor(
        address table,
        address treasury,
        address teeSigner,
        uint256 requiredBondWei,
        uint64 disputeWindow
    ) {
        if (table == address(0) || treasury == address(0) || teeSigner == address(0)) revert ZeroAddress();
        if (requiredBondWei == 0) revert ZeroAmount();
        if (disputeWindow < 7 days) revert BadWindow();
        TABLE = table;
        TREASURY = treasury;
        TEE_SIGNER = teeSigner;
        REQUIRED_BOND_WEI = requiredBondWei;
        DISPUTE_WINDOW = disputeWindow;
    }

    modifier nonReentrant() {
        if (_entered != 0) revert Reentrant();
        _entered = 1;
        _;
        _entered = 0;
    }

    // ---------------------------------------------------------------------------- views

    /// @notice What `PromptTable.seal()` reads: the bond posted for this table, and 0 for any
    ///         other address. A table that is not this one has no bond here.
    function tableBondOf(address table) external view returns (uint256) {
        return table == TABLE ? bond : 0;
    }

    /// @notice The one gate `PromptVault.release` reads: a payout may move only once this table's
    ///         hands can no longer be disputed. `settledAt == 0` is unsettled, `slashed` is already
    ///         forfeit, and the window must have closed (CONTRACT-V2-SPEC A.5, R-04).
    function canFinalize(address table) external view returns (bool) {
        if (table != TABLE) return false;
        uint64 settled = ITableVerdict(TABLE).settledAt();
        if (settled == 0) return false;
        if (slashed) return false;
        return block.timestamp > uint256(settled) + DISPUTE_WINDOW;
    }

    // ---------------------------------------------------------------------------- bonding

    /// @notice Post the ETH bond for the table. Anyone may add to it; it is credited to the operator
    ///         on withdrawal, not to any per-depositor balance.
    function depositBond() external payable nonReentrant {
        if (msg.value == 0) revert ZeroAmount();
        bond += msg.value;
        emit BondDeposited(msg.sender, msg.value, bond);
    }

    /// @notice Only once the table has settled AND the dispute window has passed: a bond cannot
    ///         walk away from a hand that can still be disputed. The bond is paid to the operator,
    ///         refunding the original depositor.
    function withdrawBond(uint256 amount) external nonReentrant {
        if (amount == 0) revert ZeroAmount();
        uint64 settled = ITableVerdict(TABLE).settledAt();
        if (settled == 0) revert TableNotSettled();
        // The bond is the only thing a slash can take, so it must outlive EVERY window the escrow
        // it underwrites is exposed to. DISPUTE_WINDOW alone was not enough: an escrow can be held
        // for the vault's own (possibly longer) FRAUD_WINDOW, and a withdrawn bond makes `slash`
        // revert InsufficientBond — so a proven fraud in that gap would be uncollectable and the
        // escrow would release anyway (DELTA-2 F-1).
        uint256 until = uint256(settled) + DISPUTE_WINDOW;
        uint256 escrowUntil = _escrowWindowEnds(settled);
        if (escrowUntil > until) until = escrowUntil;
        if (block.timestamp <= until) revert NotFinal();
        if (amount > bond) revert InsufficientBond();
        bond -= amount;
        address operator = _callAddress(TABLE, "OPERATOR()");
        if (operator == address(0)) revert ZeroAddress();
        emit BondWithdrawn(operator, amount, bond);
        _send(operator, amount);
    }

    /// @dev When the escrow the bond underwrites can last move, read without extending any
    ///      interface: `FRAUD_WINDOW()` is a public immutable on PromptVault, and a staticcall to
    ///      its selector reaches it on the real vault while every mock that does not implement it
    ///      simply returns empty and leaves the referee's own DISPUTE_WINDOW as the floor.
    ///
    ///      The interface route was tried first and rejected: adding a getter to IPromptVault broke
    ///      eight test mocks, which is a real cost paid in the wrong place for a read the referee
    ///      can do defensively (ADR-0001 says a seam change is the orchestrator's, and this is one
    ///      the referee can avoid entirely).
    function _escrowWindowEnds(uint64 settled) private view returns (uint256) {
        // Two hops, both by selector so no interface widens and no mock has to grow: the table's
        // vault address (PromptTable exposes `VAULT()`; a harness may expose `vault()`), then that
        // vault's `FRAUD_WINDOW()`. Anything that does not answer leaves DISPUTE_WINDOW as the
        // floor rather than reverting a withdrawal that is otherwise legal.
        address vault = _callAddress(TABLE, "VAULT()");
        if (vault == address(0)) vault = _callAddress(TABLE, "vault()");
        if (vault == address(0)) return 0;
        (bool ok, bytes memory data) = vault.staticcall(abi.encodeWithSignature("FRAUD_WINDOW()"));
        if (!ok || data.length < 32) return 0;
        uint64 window = uint64(abi.decode(data, (uint256)));
        return uint256(settled) + window;
    }

    function _callAddress(address target, string memory signature) private view returns (address) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSignature(signature));
        if (!ok || data.length < 32) return address(0);
        return abi.decode(data, (address));
    }

    /// @notice Pull the slash penalties credited to the treasury.
    function withdrawPenalties() external nonReentrant {
        if (msg.sender != TREASURY) revert ZeroAddress();
        uint256 amount = penalties[msg.sender];
        if (amount == 0) revert ZeroAmount();
        penalties[msg.sender] = 0;
        emit PenaltiesWithdrawn(msg.sender, amount);
        _send(msg.sender, amount);
    }

    // ---------------------------------------------------------------------------- slashing

    /// @notice Permissionless. `class` is 2..4; `evidence` is encoded per class as documented in
    ///         the contract header. The hand's leaves must reproduce the anchored root first, so a
    ///         fault can only be proven about a record the chain actually holds.
    function slash(uint8 class, uint16 hand, bytes calldata evidence) external nonReentrant {
        // Class 1 (equivocation) is retired: the anchor commits to exactly one response per turn,
        // so a second answer is unrepresentable rather than slashed (D-18).
        if (class < 2 || class > 4) revert BadClass();
        if (slashed || bond == 0) revert InsufficientBond();

        (bytes32[] memory leaves, uint256 index, bytes memory body, bytes memory sig) =
            abi.decode(evidence, (bytes32[], uint256, bytes, bytes));

        _requireChain(hand, leaves);
        // The prover NAMES the leaf by its position in the hand (DELTA-1 D1-2). Matching by hash
        // let two leaves share one response: the first-match loop never examined the second, and
        // refusing on ambiguity let an operator make every proof impossible by duplicating a
        // receipt. A position is unambiguous, and the chain check above has already proven every
        // word of every leaf is the one the table anchored.
        if (index >= leaves.length / LEAF_WORDS) revert BadRecord();
        uint256 at = index * LEAF_WORDS;

        if (class == 2) {
            _checkView(leaves, at, body, hand);
        } else if (class == 3) {
            _checkSigner(leaves, at, body, sig);
        } else {
            _checkMove(leaves, at, body);
        }

        _forfeit(class, hand);
    }

    // ---------------------------------------------------------------------------- F-checks

    /// @dev The whole point of the re-anchoring: the bundle must reproduce the chain the table
    ///      anchored, leaf for leaf, in turn order.
    function _requireChain(uint16 hand, bytes32[] memory w) private view {
        if (w.length == 0 || w.length % LEAF_WORDS != 0) revert BadRecord();
        // slither-disable-next-line uninitialized-local — a hash chain starts at zero by definition
        bytes32 chain;
        for (uint256 i = 0; i < w.length; i += LEAF_WORDS) {
            chain = keccak256(abi.encode(chain, _leafHash(w, i)));
        }
        if (chain != ITableVerdict(TABLE).receiptChainOf(hand)) revert BadRecord();
    }

    /// @dev F2 — the request body fed another seat's cards (or the wrong seat) to the model.
    ///
    ///      canon-v4 removed the v2 header, so the cards reach the model only as prose plus the
    ///      envelope-v2 cards line. The line is the machine-readable fact:
    ///
    ///          CARDS Ah 5c
    ///
    ///      emitted by the renderer into the SYSTEM message, which is dealer-composed from start
    ///      to finish. In canonical JSON `messages[0]` is the system entry, so the FIRST
    ///      `"content":"` in the request is system content by construction, and a player's
    ///      strategy — which lives in the user message — can only appear after it. That is why
    ///      the first marker is the right one and no prompt filter is needed to protect it; the
    ///      reasoning and the rejected alternative are in `cards.py`.
    ///
    ///      Positional comparison: the line's two tags are compared to `holeCards(hand, seat)` in
    ///      DEALT order, so a swapped pair is a mismatch rather than an ambiguity to rule on. An
    ///      ANCHORED body whose line cannot be located or parsed is a violation (the operator
    ///      rendered an envelope it cannot account for); a body that is not the anchored request is
    ///      `BadBody`. A line that names this seat's own cards is `NoViolation`.
    function _checkView(bytes32[] memory w, uint256 i, bytes memory body, uint16 hand) private view {
        if (sha256(body) != w[i]) revert BadBody();
        uint8 seat = _seatOf(w, i);
        // AUD3-F1 rule: the hash check above has just proven these are the bytes the OPERATOR
        // anchored, so from here no refusal may favour it. An unreadable line means the dealer
        // rendered an envelope it cannot account for — the violation, not a reason to leave the
        // bond alone. Before the anchor the refusal remains correct, because there the PROVER
        // chose the bytes and a refusal must never pay an accuser.
        (bool okLine, uint8 lineC0, uint8 lineC1) = _tryParseCardsLine(body);
        // Unreadable: return WITHOUT reverting. `slash` then calls `_forfeit` — the bond goes and
        // the payers are refunded. Returning is the "violation" channel everywhere in this file.
        if (!okLine) return;
        (uint8 t0, uint8 t1) = ITableVerdict(TABLE).holeCards(hand, seat);
        if (lineC0 == t0 && lineC1 == t1) revert NoViolation();
    }

    /// @dev F3 — the anchored response carries a signature that is not 0G's enclave key.
    ///
    ///      Two separate claims, in this order:
    ///        1. `keccak256(sig)` must equal the `sigHash` the table anchored. If it does not, the
    ///           evidence is not about this record at all and the slash is `BadRecord`, not a win.
    ///        2. the EIP-191 recovery over the leaf's own hashes must not be `TEE_SIGNER`.
    ///
    ///      Point 1 is what makes the class unforgeable: a stranger can produce any signature he
    ///      likes, but the chain only accepts the one the operator committed to at anchor time.
    ///      (R-01's fix. Slashing on mismatch instead would let any stranger kill an honest bond
    ///      with one random 65-byte string — see test_BUG_F3_forgedSignatureCannotSlash.)
    function _checkSigner(bytes32[] memory w, uint256 i, bytes memory body, bytes memory sig) private view {
        bytes32 respHash = sha256(body);
        if (respHash != w[i + 1]) revert BadBody();
        if (keccak256(sig) != w[i + 8]) revert BadRecord();
        // Same rule (AUD3-F2). The anchored sigHash is keccak of exactly this signature, so one
        // that will not recover — malleable high-`s`, bad `v`, zero address — is the operator's
        // own record of a non-enclave signer: a violation, not a refusal.
        (bool okSig, address signer) = _tryRecover(_signedDigest(w[i], respHash), sig);
        if (!okSig) return; // the operator's own anchored signature is not a recoverable one
        if (signer == TEE_SIGNER) revert NoViolation();
    }

    /// @dev F4 — the anchored move is not the move the model actually emitted.
    function _checkMove(bytes32[] memory w, uint256 i, bytes memory body) private pure {
        if (sha256(body) != w[i + 1]) revert BadBody();
        // AUD3-F1. The operator's runner re-asks once and then lets the turn TIME OUT rather than
        // anchor a reply it cannot parse, so an illegible anchored move is reachable only by an
        // operator that chose to play a move the model never gave. tests/test_court_conformance.py
        // pins that claim against every legal move's document, and keeps the two grammars in
        // step so a format change fails a test instead of an operator.
        (bool okMove, uint8 kind, uint8 size) = _tryParseMove(body);
        // Unreadable is the VIOLATION, not a refusal: the operator anchored this body, and its own
        // runner would rather time the turn out than anchor something it cannot parse.
        if (!okMove) return;
        if (kind == uint8(uint256(w[i + 6])) && size == uint8(uint256(w[i + 7]))) {
            revert NoViolation();
        }
    }

    // ---------------------------------------------------------------------------- internals

    /// @dev keccak256 of one leaf preimage, hashed over the raw words: `abi.encode` of nine static
    ///      32-byte words is their concatenation, so this is byte-identical to the
    ///      `abi.encode(reqHash, respHash, modelId, paramsHash, turn, seat, kind, size, sigHash)`
    ///      the table performs, for canonical words (which the root check above guarantees).
    function _leafHash(bytes32[] memory w, uint256 i) private pure returns (bytes32) {
        return keccak256(
            abi.encode(
                w[i], w[i + 1], w[i + 2], w[i + 3], w[i + 4], w[i + 5], w[i + 6], w[i + 7], w[i + 8]
            )
        );
    }

    function _turnOf(bytes32[] memory w, uint256 i) private pure returns (uint16) {
        return uint16(uint256(w[i + 4]));
    }

    function _seatOf(bytes32[] memory w, uint256 i) private pure returns (uint8) {
        return uint8(uint256(w[i + 5]));
    }

    /// @dev The exact 32-byte digest 0G's enclave signed for this turn: EIP-191 over
    ///      `"<reqHash hex>:<respHash hex>"`, 129 bytes of lowercase ASCII.
    function _signedDigest(bytes32 reqHash, bytes32 respHash) private pure returns (bytes32) {
        bytes memory text = abi.encodePacked(_hex(reqHash), ":", _hex(respHash));
        // SIGNED_TEXT_LEN is a constant and each side is exactly 64 chars, so this cannot fail in
        // practice; asserting it keeps the literal below honest if a width ever changes.
        assert(text.length == SIGNED_TEXT_LEN);
        return keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n129", text));
    }

    /// @dev 32 bytes as 64 lowercase ASCII hex characters, no `0x`. This is the leaf's own
    ///      spelling, so a third party reproducing the text never has to guess case.
    function _hex(bytes32 value) private pure returns (bytes memory out) {
        out = new bytes(64);
        for (uint256 i = 0; i < 32; i++) {
            uint8 b = uint8(value[i]);
            out[i * 2] = _hexChar(b >> 4);
            out[i * 2 + 1] = _hexChar(b & 0x0f);
        }
    }

    function _hexChar(uint8 nibble) private pure returns (bytes1) {
        return nibble < 10 ? bytes1(uint8(0x30 + nibble)) : bytes1(uint8(0x61 + nibble - 10));
    }

    /// @dev Forfeit the whole bond and report the fraud. The report is a low-level call: the slash
    ///      has already executed, so a failing table must not undo it (ADR-0004).
    function _forfeit(uint8 class, uint16 hand) private {
        uint256 amount = bond;
        bond = 0;
        slashed = true;

        uint256 proverAmount = (amount * PROVER_BPS) / BPS;
        uint256 rest = amount - proverAmount;
        penalties[TREASURY] += rest;

        emit Slashed(class, hand, amount, msg.sender);
        if (proverAmount != 0) _send(msg.sender, proverAmount);

        // IMD-1: the report needs gas in the TABLE frame to confiscate the escrow (six cold payer
        // credits, plus the vault's checks). If it runs out, the slash has already landed —
        // slashed is true, the bond is gone — and nothing can ever retry: release reverts NotFinal
        // and the payers' entry fees are locked for ever. Running short must revert the whole
        // slash so it can be sent again with enough gas; EIP-150 leaves the call 63/64 of this.
        if (gasleft() < ON_FRAUD_GAS_FLOOR) revert InsufficientGas();
        (bool ok,) = TABLE.call(abi.encodeWithSelector(IPromptTableReferee.onFraud.selector));
        emit FraudReported(TABLE, ok);
    }

    /// @dev Read the seat's two hole cards out of a canon-v4 request body, from the envelope-v2
    ///      cards line `CARDS <tag> <tag>` (see `cards.py`).
    ///
    ///      Locates the first `"content":"` — the system message — then scans forward for the
    ///      marker inside that string. The marker is `CARDS` followed by a space; a hit is only
    ///      accepted when it is followed by six characters that form two card tags, so prose
    ///      mentioning the word (which a system message never contains anyway) cannot be mistaken
    ///      for a line. A tag is two characters: rank in `23456789TJQKA`, suit in `cdhs`.
    ///
    ///      Deliberately not a JSON parser: the body is hashed whole and the line's position is
    ///      fixed by the renderer, so a scan is enough, and a full parser would be attack surface
    ///      for no gain. Every failure path returns `ok = false`; the CALLER decides what that means
    ///      (`_checkView`: the body is already proven to be the operator's, so it is a violation).
    function _tryParseCardsLine(bytes memory body) private pure returns (bool ok, uint8 c0, uint8 c1) {
        if (body.length < 11 || body[0] != "{") return (false, 0, 0);
        (bool okAt, uint256 at) = _tryFindContentValue(body);
        if (!okAt) return (false, 0, 0);
        (bool okEnd, uint256 end) = _tryContentValueEnd(body, at);
        if (!okEnd) return (false, 0, 0);
        // IMD-2: the content string must be the SYSTEM message's. The first `"content":"` is the
        // system entry only in a body the dealer's renderer wrote — and the accused operator
        // authors the body. A decoy user message placed first, or a second system message, used
        // to hide foreign cards from the court. Structural rule, un-forgeable from inside a
        // JSON string (quotes are escaped there): the string closes into `,"role":"system"}`,
        // and the needle `"role":"system"` occurs exactly once in the whole body.
        if (!_closesAsSystem(body, end)) return (false, 0, 0);
        if (_countRoleSystem(body) != 1) return (false, 0, 0);
        // `CARDS ` is 6 bytes, then two 2-byte tags separated by one space: 11 bytes total.
        //
        // AUD-5 F2: the scan used to run to `body.length`, so it read the whole document rather
        // than the dealer's message, and it stopped at the FIRST marker. Two frauds therefore
        // passed as honest views: a line written in the USER message (player text, which the court
        // must never honour), and a second contradicting line appended after a correct one (the
        // operator could then say two things and be judged on the one it liked).
        //
        // The rule is now structural and has no false positive on an honest render: EXACTLY ONE
        // marker inside the system string, and it must END that string. `prompt_template.build`
        // emits `SYSTEM + "\n\n" + cards_line`, so an honest body has one hit at the closing quote
        // by construction. Zero, two or a trailing remainder all mean the body is not the envelope
        // the dealer is required to render, so the parse fails and `_checkView` treats it as the
        // operator's violation.
        uint256 hits;
        uint256 hitAt;
        for (uint256 i = at; i + 11 <= end; i++) {
            if (
                body[i] == "C" && body[i + 1] == "A" && body[i + 2] == "R" && body[i + 3] == "D"
                    && body[i + 4] == "S" && body[i + 5] == " " && body[i + 8] == " "
            ) {
                hits += 1;
                hitAt = i;
            }
        }
        if (hits != 1 || hitAt + 11 != end) return (false, 0, 0);
        (bool ok0, uint8 t0) = _tryCardTag(body, hitAt + 6);
        (bool ok1, uint8 t1) = _tryCardTag(body, hitAt + 9);
        if (!ok0 || !ok1) return (false, 0, 0);
        return (true, t0, t1);
    }

    /// @dev True when the content string that closes at `end` is the system message's: the very
    ///      next bytes are `,"role":"system"}`. A decoy message with any other role fails here.
    function _closesAsSystem(bytes memory body, uint256 end) private pure returns (bool) {
        if (body.length < end + 18) return false;
        bytes17 tag = bytes17(',"role":"system"}');
        for (uint256 k = 0; k < 17; k++) {
            if (body[end + 1 + k] != tag[k]) return false;
        }
        return true;
    }

    /// @dev How many times the unescaped needle `"role":"system"` occurs in the body. An honest
    ///      canon wire body carries exactly one (a quote inside a JSON string is escaped, so a
    ///      player's strategy cannot manufacture one); two means a second system message.
    function _countRoleSystem(bytes memory body) private pure returns (uint256 n) {
        bytes15 tag = bytes15('"role":"system"');
        for (uint256 i = 0; i + 15 <= body.length; i++) {
            for (uint256 k = 0; k < 15; k++) {
                if (body[i + k] != tag[k]) break;
                if (k == 14) n++;
            }
        }
    }

    /// @dev Index of the `"` that CLOSES the string whose value begins at `at`, skipping escaped
    ///      quotes. Canonical JSON escapes every interior quote, so the first unescaped one ends
    ///      the value — which is what bounds the cards scan to the dealer's message.
    function _tryContentValueEnd(bytes memory body, uint256 at) private pure returns (bool ok, uint256 end) {
        for (uint256 i = at; i < body.length; i++) {
            if (body[i] != '"') continue;
            // Count the run of backslashes immediately before: an odd count means this quote is
            // escaped and belongs to the value, not to the document structure.
            uint256 backslashes;
            uint256 j = i;
            while (j > at && body[j - 1] == "\\") {
                backslashes += 1;
                j -= 1;
            }
            if (backslashes % 2 == 0) return (true, i);
        }
        return (false, 0);
    }

    /// @dev One two-character card tag at `at`, as a card id 0..51: rank (id >> 2) then suit
    ///      (id & 3), the deck's own arithmetic (BUILD-SPEC 3.1).
    function _tryCardTag(bytes memory body, uint256 at) private pure returns (bool ok, uint8 card) {
        (bool okRank, uint8 rank) = _tryRankIndex(body[at]);
        (bool okSuit, uint8 suit) = _trySuitIndex(body[at + 1]);
        if (!okRank || !okSuit) return (false, 0);
        return (true, rank * 4 + suit);
    }

    /// @dev `2..9`,`T`,`J`,`Q`,`K`,`A` -> 0..12.
    function _tryRankIndex(bytes1 ch) private pure returns (bool ok, uint8 rank) {
        uint8 c = uint8(ch);
        if (c >= 0x32 && c <= 0x39) return (true, c - 0x32); // '2'..'9'
        if (ch == "T") return (true, 8);
        if (ch == "J") return (true, 9);
        if (ch == "Q") return (true, 10);
        if (ch == "K") return (true, 11);
        if (ch == "A") return (true, 12);
        return (false, 0);
    }

    /// @dev `c`,`d`,`h`,`s` -> 0..3.
    function _trySuitIndex(bytes1 ch) private pure returns (bool ok, uint8 suit) {
        if (ch == "c") return (true, 0);
        if (ch == "d") return (true, 1);
        if (ch == "h") return (true, 2);
        if (ch == "s") return (true, 3);
        return (false, 0);
    }

    /// @dev Read the move out of a body, in either shape an honest turn produces.
    ///
    ///      The bare form (byte 0 is `M`) is the fixture's and an honest retry's shape. The document
    ///      form is what canon-v4 signs: the MOVE line is the opening of `choices[0].message.content`,
    ///      so it is found by scanning for the 11-byte structural needle `"content":"`. The needle
    ///      contains a quote, and a quote inside a JSON string must be escaped, so no model-authored
    ///      text can contain the unescaped needle: this is a structural read of the hashed bytes,
    ///      not a search of their prose. `respHash` covers the whole document, so no offset needs to
    ///      travel in the evidence and no byte of the document is taken on trust.
    ///
    ///      The terminator is accepted as a literal newline (the bare form, and a hand-written
    ///      document) or as Go's two-byte escape `\n` (what the provider emits).
    /// @dev Returns a failure flag instead of reverting, so the CALLER decides what a failure means.
    ///      That is the whole AUD3-F1 fix: after the anchor it is a violation, and a parser that
    ///      reverted could pre-empt that verdict. Delegates to `courtTryParseMove` so the
    ///      conformance pin exercises the same implementation the court uses.
    function _tryParseMove(bytes memory body) internal pure returns (bool ok, uint8 kind, uint8 size) {
        return courtTryParseMove(body);
    }

    /// @dev The index of the first byte of `choices[0].message.content`'s value, or `ok = false` when
    ///      the document carries no such key. Scans for `"content":"`; the `s` before the quote is
    ///      part of the needle, so `"content": "` (with a space) and any other key ending in
    ///      `content` do not match. Canonical JSON has no space after a colon, and the provider
    ///      re-marshals with Go's encoder, which emits none either.
    function _tryFindContentValue(bytes memory body) private pure returns (bool ok, uint256 at) {
        return JudgeParse.findContentValue(body);
    }


    /// @dev 65-byte r||s||v over a raw digest, with the malleability guard. `v` of 0/1 is
    ///      normalised to 27/28: some signers emit the bare recovery id, and accepting it costs no
    ///      security here because `v` is not a secret and the digest already binds the content.
    function _tryRecover(bytes32 digest, bytes memory sig) internal pure returns (bool ok, address who) {
        if (sig.length != 65) return (false, address(0));
        bytes32 r;
        bytes32 s;
        uint8 v;
        assembly {
            r := mload(add(sig, 0x20))
            s := mload(add(sig, 0x40))
            v := byte(0, mload(add(sig, 0x60)))
        }
        if (v < 27) v += 27;
        if (v != 27 && v != 28) return (false, address(0));
        if (uint256(s) > SECP256K1N_HALF) return (false, address(0));
        address recovered = ecrecover(digest, v, r, s);
        if (recovered == address(0)) return (false, address(0));
        return (true, recovered);
    }

    // slither-disable-next-line arbitrary-send-eth — pull-payment credit paid to its owner; no callback can reenter
    function _send(address to, uint256 amount) internal {
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed();
    }
}