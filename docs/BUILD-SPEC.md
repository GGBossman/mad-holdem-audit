# BUILD-SPEC — Mad Holdem v1

> **Status (2026-12-14).** Contract v2 has landed and this spec now describes the **canon-v6** tree:
> the leaf is nine words (the last is `sigHash`), the signature is 0G's EIP-191 text, the bond is ETH
> paid to the operator after both dispute windows, `settle` requires every hand anchored and every
> bundle referenced, and `voidHand`/F1/F5 are gone (ADR-0011, ADR-0017). The historical work order is
> `docs/archive/CONTRACT-V2-SPEC.md`; the live findings register is `audit/OPEN-FINDINGS.md`. The
> inference proof is recorded in `docs/TEEML-VERIFICATION.md`.

Status: normative for the build session of 2026-12-10. Derived from `MAD-HOLDEM-CONCEPT.md`
(sha256 `e70a162f…67cf`) and `BUILD-PROMPT-MAD-HOLDEM.md` (sha256 `219e4839…3405`), both pinned by
tag `spec-v1`. Where this document and the concept doc disagree, the concept doc wins and this
document has a bug.

This is the **only** document `pp-verify` may implement from (ADR-0002). Anything not written here
is not checkable by a third party, and is therefore not part of the claim.

---

## 0. Scope of this session

Backend through Phase 2. **Not built:** the spectator UI (GP-09 stays `to-build`), A1–A4, any
mainnet deploy. **Built here:** GP-01, 02, 03, 04, 05, 06, 07, 08.

## 1. Decisions taken to resolve ambiguity (gap list)

Each is a decision, not a preference. `G-n` is referenced by the rules table.

| # | Ambiguity in the concept doc | Decision |
|---|---|---|
| G-1 | "Hole cards must stay secret during play, and they will" (via 0G engram) vs GP-02's `seed = keccak(secrets, blockhash)` | **The deck is derivable by anyone from public chain data.** A seed-derived shuffle cannot also be secret. Secrecy is therefore an *interface* property: no view, event or API call carries another seat's hole cards, and the attested system message carries only the acting seat's two cards. A prompt author cannot exploit this (the seed mixes a blockhash that does not exist when the prompt is written, and no view contains the seed). The engram claim ("operator cannot read cards in flight") is **v1.5, not v1** and is not made anywhere in v1. Recorded as a product-limit line, not a bug. |
| G-2 | Duplicate dealing is mandatory for the ladder, but per-table seat secrets make two tables' seeds differ | **Not implemented in the v1 contracts.** Duplicate dealing is a *scheduler* property: two tables must share a deck series. A per-seat-secret seed forbids it. v1 ships a `seedSalt` constructor arg (bytes32) that mixes into the seed; two tables launched with the same salt and the *same seat set* duplicate. Cross-table duplication with different seats needs a v2 seed design. Standings in v1 are computed off-chain from `TableSettled` (see §6), not written on chain. |
| G-3 | Who submits moves — the seat's wallet or the operator? | **`act()` is operator-only.** The seat's wallet owns registration and nothing else. The move's hash pair is anchored on chain at act time and folded into the hand's rolling leaf chain, so a lying operator is caught by F4 from the bundle (ADR-0011). Liveness escape is permissionless `actTimeout()`. |
| G-4 | Position vs seat index | `seat` is the registration index 0–5 and is committed. **Positions are random**: `button(hand) = (seed % 6 + hand - 1) % 6`. Blind seating means the *field* is unknown until six commits, not that positions are unassigned. |
| G-5 | The bet menu can produce an illegal size | **Clamp up to the minimum legal size.** Bet: if menu amount < BB → BB. Raise: if `to` < `currentBet + lastRaise` → that minimum. If the clamped amount exceeds the stack, it is **all-in** (a short all-in if below the minimum). Never downgrade a bet/raise to a call: that would change the meaning of the recorded move. |
| G-6 | Fee, token, amounts | Any ERC-20 at deploy (`TOKEN` immutable). `FEE_BPS ≤ 1000`, applied to the gross pool; dust to treasury. Tests use an 18-decimal mock token and a 6-decimal mock to catch decimal assumptions; Sepolia uses a mock USDC. No real funds in this session. |
| G-7 | Governor: EOA or timelock | **Neither: there is no governor.** The only admin-shaped decision (a table's price) is a constructor argument (`ENTRY_FEE`); `setFreePlay`, `Timelock.sol` and `FreePlaySwitch.sol` are deleted (ADR-0010). |
| G-8 | "Show one, show all" vs the show-a-card action | **Withdrawn (ADR-0017, owner decision 2026-12-13).** There is no show-a-card action: letting the operator choose to reveal a player's card is a house power real poker forbids. Mucking still affects *publication only*, never settlement. If show-a-card returns, it is an AI-chosen move inside the response line, where the card is the player's to show. |
| G-9 | Response format is unspecified, but F4 requires move == parsed action | **The response envelope is fixed and part of the game.** Every model response must begin with `MOVE|k|s\n` (§4.3). The runner parses the prefix; it never rewrites it. A response that does not carry a legal prefix is not an action: the runner re-asks once, then the deterministic timeout applies. This is what makes F4 mechanically checkable on-chain. |
| G-10 | Ladder: where is "unranked enforced on-chain"? | **Nowhere, because there is no on-chain ladder.** `settle()` emits `TableSettled(hands, chips)` and nothing else; standings are computed off-chain from that event (ADR-0009). A free table settles with `gross == 0` and produces the same event, so an indexer can tell it apart without a contract to ask. |
| G-11 | Hands per level and ante timing | Level boundaries by hand number: 1–15 10/20 ante 0 · 16–30 15/30 ante 5 · 31–45 25/50 ante 10. **Antes are posted by every active seat at hand start**, before blinds, and count toward that hand's contribution. |
| G-12 | Poker hand evaluation language | One packed `uint32` score, §5.3. The contract is authoritative; the spec encoding exists so `pp-verify` and the evaluator fixture can be written independently. |

## 2. Contract interfaces

Solidity `0.8.34`, no proxy, no external dependency. Errors are custom and named. Events carry
everything a third party needs; storage is the minimum a dispute needs.

Shared types live in `contracts/interfaces/Types.sol`. **No contract declares its own copy of a
cross-contract interface** — the seam types are in that one file.

> **Removed by the subtraction pass:** §2.2 (`FreePlaySwitch`), §2.4 (`Ladder`) and §2.6
> (`Timelock`) described contracts that no longer exist (ADR-0009, ADR-0010) and are deleted here.
> Their section numbers are left unused so the surviving cross-references (§2.3, §2.5) stay valid.

### 2.1 `PromptVault.sol`

```solidity
contract PromptVault {
    IERC20  public immutable TOKEN;
    address public immutable TREASURY;
    uint96  public immutable FEE_BPS;        // constructor: <= 1000
    uint64  public immutable ESCAPE_DELAY;   // constructor: >= MIN_ESCAPE_DELAY (24 hours)
    uint64  public immutable FRAUD_WINDOW;   // constructor: >= 1 hours (tests pass 1 hours)

    struct Escrow {
        address table;
        uint96  entryFee;
        uint8   seatsExpected;
        uint8   seatsPaid;
        uint96  total;
        bool    settled;
        bool    escaped;
        uint64  settledAt;
        bool    released;
        bool    confiscated;
        address[] payoutTo;                  // recorded by settle(); one entry today
        uint16[]  payoutBps;
    }

    event EscrowOpened(address indexed table, uint96 entryFee, uint8 seats);
    event Deposited(address indexed table, address indexed payer, uint96 amount);
    event Settled(address indexed table, uint96 gross, uint96 fee);
    event Released(address indexed table);
    event Confiscated(address indexed table, uint96 refunded);
    event Escaped(address indexed table, uint96 refunded);
    event Withdrawn(address indexed who, uint96 amount);

    error NotTable(); error AlreadyOpen(); error UnknownTable(); error ZeroAddress();
    error BadSeats(); error BadFee(); error EscrowClosed(); error NotYet(); error NothingToWithdraw();
    error BadDelay(); error BadWindow();

    function open(address table, uint96 entryFee, uint8 seats) external;   // called by the table's constructor
    function authorizeTable(address table, uint96 amount) external;       // payer's per-table consent (D-7)
    function deposit(address payer) external;                             // onlyTable; pulls entryFee from payer
    function settle(address[] calldata winners, uint16[] calldata bps) external; // onlyTable; records, credits nothing
    function release(address table) external;                             // permissionless after settledAt + FRAUD_WINDOW
    function confiscate(address table) external;                          // onlyTable; refunds payers before release
    function refund(address table) external;                              // onlyTable, pre-settle
    function escape(address table) external;                              // permissionless after ESCAPE_DELAY, not settled
    function withdraw() external;                                         // pull payment, any credit
    function creditOf(address table, address who) external view returns (uint96);
    function settlementOf(address table) external view returns (uint96 gross, uint8 seatsPaid, bool settled);
    function authorizationOf(address payer, address table) external view returns (uint96);
    function escrowOf(address table) external view returns (Escrow memory);
}
```

Rules: `open` is idempotent-by-revert (a second open for the same table reverts `AlreadyOpen`); it
is called by the table in its constructor, so `msg.sender == table` is the identity.
`deposit` reverts when `entryFee == 0` (**free tables never call it**), when `seatsPaid ==
seatsExpected`, and when the payer has not consented to **this** table (`NotAuthorized`, D-7): an
ERC-20 allowance to the vault is not consent for an arbitrary contract that calls `open` about
itself. Each `authorizeTable` grant pays for exactly one seat and is consumed by that deposit.

**Settlement is a promise, not a payment (D-13).** `settle` validates the `bps` (sum 10 000),
records `settledAt`, the gross and the payout list, and emits `Settled` — it credits nobody.
`release` is permissionless and performs the credit maths once, at or after
`settledAt + FRAUD_WINDOW`: `fee = total * FEE_BPS / 10_000` to treasury, `total - fee` split by the
recorded bps, integer-division dust also to treasury. `confiscate` is table-only (its `onFraud()`
path) and only before release: it credits every payer its `entryFee`, zeroes `total` and sets
`confiscated`, after which `release` reverts `EscrowClosed`. Before settlement there is no payout to
undo, so `confiscate` instead refunds every payer through `_refundEscrow` and marks the escrow
`escaped` (ADR-0011). `settle` reverts if already settled or
escaped; `escape` reverts if settled or already escaped, and is allowed only after
`openedAt + ESCAPE_DELAY`. Withdrawals never revert on a hostile recipient (no callback).
Constructor asserts `TREASURY != 0`, `FEE_BPS <= 1000`, `ESCAPE_DELAY >= MIN_ESCAPE_DELAY`
(24 hours), `FRAUD_WINDOW >= 1 hours`.

### 2.3 `PromptTable.sol`

```solidity
contract PromptTable {
    enum State { Open, Sealed, Playing, Finished, Cancelled }

    // constructor
    constructor(address token, address vault, address operator, address referee,
                address teeSigner, uint96 entryFee, uint32 turnSeconds,
                uint64 registrationSeconds, bytes32 modelId, bytes32 paramsHash,
                bytes32 canonVersion, bytes32 seedSalt);
```
Constructor: `ENTRY_FEE` is the deploy price and the whole definition of the tier — `0` is a legal
free table that escrows nothing, `> 0` is paid for life (ADR-0010). No switch, no governor and no
`TIER` state are read or stored. `TEE_SIGNER` is the only key whose signatures count as inference
(F3), immutable per deployment (ADR-0011). It opens the vault
(`vault.open(address(this), ENTRY_FEE, 6)`) and asserts `token/vault/operator/referee/teeSigner != 0`,
`0 < registrationSeconds <= REG_SECONDS_MAX` (8 hours), and `0 < turnSeconds <= TURN_SECONDS_MAX`
(90 s) (ADR-0017).

Registration — all six commitments, or the game is not verifiable:

```solidity
event Registered(uint8 indexed seat, address indexed wallet, bytes32 promptHash, uint16 promptLen);
event Sealed(bytes32 seed, uint8 button);
event DealCancelled(bytes32 reason);

function register(bytes32 promptHash, uint16 promptLen) external;
function seal() external;                         // permissionless, six seated, bond posted
function cancel() external;                       // permissionless after registrationSeconds; a full table cancels too
function promptHashOf(uint8 seat) external view returns (bytes32);
function promptLenOf(uint8 seat) external view returns (uint16);
```

ADR-0017 removed the per-seat secret ceremony: there is no `Commit` struct, no `secretCommit`, and
no `revealSecret`. The seat record is the wallet, the digest of its committed strategy and that
strategy's code-point length.

`register` reverts: after six seats; when `promptHash` is zero or `promptLen` is zero; after
`OPENED_AT + REG_SECONDS` (`ErrRegistrationClosed`); when the wallet already holds a seat; when the
table is not Open; and for a paid table when the vault deposit fails. Free tables escrow nothing.
The model, params and canon are pinned once on the table (constructor immutables), so every seat
necessarily plays the same profile — the old per-seat `ErrProfileMismatch` has nothing to compare.

`seal()`: `seed = keccak256(abi.encode(blockhash(block.number - 1), seedSalt))`;
`button = uint8(seed % 6)`; state → Sealed. Emits `Sealed(seed, button)`. `seal` refuses after
`OPENED_AT + REG_SECONDS` (`ErrRegistrationClosed`), so a late seal cannot bypass the cap and arm
`escape` mid-game (ADR-0017). The seed is public: the deck must be reproducible (§3.1). It is never
placed in a request (§4.1). On a paid table `seal` also reverts `ErrUnderBonded` unless the referee
reports `tableBondOf(address(this)) >= REQUIRED_BOND_WEI`; free tables skip the check (ADR-0011).

Play:

```solidity
event HandStarted(uint16 indexed hand, uint8 button, uint16 sb, uint16 bb, uint16 ante);
event Acted(uint16 indexed hand, uint16 turn, uint8 seat, uint8 kind, uint8 size,
            uint32 to, uint32 stackAfter, bytes32 reqHash, bytes32 respHash);
event TimedOut(uint16 indexed hand, uint16 turn, uint8 seat, uint8 kind);
event StreetAdvanced(uint16 indexed hand, uint8 street, uint8[5] board, uint16 pot);
event HandEnded(uint16 indexed hand, uint8[5] board, uint8 winnerMask, uint32[6] chips,
                bytes32 receiptChain);
event TableSettled(uint16 hands, uint32[6] chips);
event FraudConfirmed();                        // the referee proved F2–F4; the payout was confiscated

function startHand() external;                 // permissionless; arms the first actor's clock
function act(uint8 kind, uint8 size, bytes32 reqHash, bytes32 respHash) external; // OPERATOR — the one server-gated door
function actTimeout() external;                // permissionless once the deadline has passed
function advanceStreet() external;             // permissionless when the round is complete
function showdown() external;                  // permissionless when betting is complete
function anchorHand(uint16 hand, bytes32 bundleRef) external; // OPERATOR, once per finished hand (B.9)
function settle() external;                    // permissionless after hand 45 / one seat left; names OPERATOR
function settleAbandoned() external;           // permissionless after ABANDON_WINDOW of operator silence
function onFraud() external;                   // REFEREE only, after a proven F2–F4 (D-13)
```

**The clock lives in `act` (D-14).** There is no `beginTurn`. `startHand` sets the first actor and
`deadline = now + TURN_SECONDS`; `advanceStreet` does the same for the new street; `act` requires a
live actor and `now <= deadline`, applies the move, appends the turn's leaf, computes the next actor
and arms `deadline = now + TURN_SECONDS` (0 when the hand ends or the round is complete).
`actTimeout` requires a live actor and `now > deadline` and applies the deterministic move. A turn
is therefore **one transaction**.

`act` kinds: `0 fold, 1 check, 2 call, 3 bet, 4 raise`. Sizes: `0 third, 1 two_thirds, 2 pot,
3 all_in`. `kind` must be legal in the current state (`bet` only with `toCall == 0`, `raise` only
with `toCall > 0` and `canRaise`), otherwise `ErrIllegalAction`. The contract computes the amount
from the menu (G-5) and emits it; the recorded move is `(kind, size)`, never a rewritten one.

**Every turn is a leaf (D-16).** `_apply` appends
`leaf = keccak256(abi.encode(reqHash, respHash, modelId, paramsHash, turn, seat, kind, size))` to the
hand's rolling chain `chain = keccak256(abi.encode(chain, leaf))`, for a played move and for a
timeout alike (`kind = 5`, `size = 15`, both hashes 0). The hand's chain is written to
`chainOf[hand]` when the hand resolves; `receiptChainOf(hand)` is the anchor every dispute is
checked against.

**`settle` requires every hand anchored and its bundle referenced (D-14, B.9).** For `h = 1..handCount`, `chainOf[h]` must be
non-zero, else `revert ErrHandNotAnchored(h)`, and `bundleRef[h]` must be non-zero, else
`revert ErrBundleNotAnchored(h)`. This replaces F5's teeth: an unanchored hand blocks
the operator's payout, and `PromptVault.escape` still refunds the players after `ESCAPE_DELAY`.
`anchorHand` is operator-only and writes one reference per finished hand; `settleAbandoned` is the
permissionless exit after `ABANDON_WINDOW` of operator silence.

Views a verifier needs:

```solidity
function seats() external view returns (address[6] memory);
function commitOf(uint8 seat) external view returns (Commit memory);
function chips() external view returns (uint32[6] memory);
function TEE_SIGNER() external view returns (address);              // the verifier's F3 source
function holeCards(uint16 hand, uint8 seat) external view returns (uint8, uint8); // derived from seed
function boardOf(uint16 hand) external view returns (uint8[5] memory);
function receiptChainOf(uint16 hand) external view returns (bytes32);
function state() external view returns (State);
function tier() external view returns (uint8);      // 0 free, 1 paid — derived from ENTRY_FEE
function settledAt() external view returns (uint64); // 0 until settle()
function handCount() external view returns (uint16);
function currentBet() external view returns (uint16);
function lastRaise() external view returns (uint16);
function streetContribOf(uint8 seat) external view returns (uint16);
function foldedOf(uint8 seat) external view returns (bool);
function handNow() external view returns (uint16);
function buttonNow() external view returns (uint8);
function turnIndex() external view returns (uint16);
function inProgress() external view returns (bool);
function liveActor() external view returns (uint8);       // 255 = no actor
function liveDeadline() external view returns (uint64);
function levelOf(uint16 hand) external pure returns (uint16 sb, uint16 bb, uint16 ante);
```

These read-only views are what the runner and pp-verify need to reconstruct public state; none of
them can change it.

### 2.5 `ReceiptVerifier.sol`

```solidity
contract ReceiptVerifier {
    uint16  public constant PROVER_BPS = 500;
    uint256 public constant LEAF_WORDS = 9;  // the ninth word is sigHash (docs/archive/CONTRACT-V2-SPEC.md A.2)
    address public immutable TABLE;
    address public immutable TREASURY;       // receives the 95% remainder (pull payment)
    address public immutable TEE_SIGNER;     // constructor; the only key whose signatures count (F3)
    uint256 public immutable REQUIRED_BOND_WEI; // the bond `seal` requires, in WEI not token units
    uint64  public immutable DISPUTE_WINDOW; // constructor: >= 7 days
    uint256 public bond;                     // one ETH balance for the table
                                             // no owner: withdrawal pays TABLE.OPERATOR()
    mapping(address => uint256) public penalties;
    bool public slashed;

    event BondDeposited(address indexed depositor, uint256 amount, uint256 balance);
    event BondWithdrawn(address indexed operator, uint256 amount, uint256 balance);
    event PenaltiesWithdrawn(address indexed table, uint256 amount);
    event Slashed(uint8 indexed class, uint16 indexed hand, uint256 amount, address prover);
    event FraudReported(address indexed table, bool ok);   // F2–F4: onFraud() was called

    function depositBond() external payable;               // anyone tops up; credited to the operator
    function withdrawBond(uint256 amount) external;        // after both windows; pays TABLE.OPERATOR()
    function withdrawPenalties() external;                 // the treasury pulls its remainder
    function slash(uint8 class, uint16 hand, bytes calldata evidence) external; // permissionless
    function tableBondOf(address table) external view returns (uint256); // bond for TABLE, else 0
    function canFinalize(address table) external view returns (bool);    // PromptVault's release gate
}
```

One verifier per table. It is a **per-table bond and a dispute court**, not a receipt registry
(ADR-0011): there is no `postReceipt`/`publishBody`/`receiptOf`/`moveOf`, no per-turn bond slice,
and no registry lookup — `TEE_SIGNER` is an immutable constructor argument.

`withdrawBond` is permissionless: it reverts `TableNotSettled` while `settledAt() == 0`, and
`NotFinal` until the later of `settledAt + DISPUTE_WINDOW` and the vault's `settledAt +
FRAUD_WINDOW` has passed. It pays `TABLE.OPERATOR()`, never the caller or the depositor, so a
stranger's one-wei deposit cannot own the bond (R-02, DELTA-2 F-1/F-2).

`canFinalize(table)` is the one answer `PromptVault.release` needs: settled, not slashed, and past
`DISPUTE_WINDOW`. Two independent windows were how v1 could release a payout before a proven fraud
could confiscate it (R-04).

Slash evidence is `abi.encode(bytes32[] leaves, uint256 index, bytes body, bytes sig)`: `index`
names the leaf the body is about; `leaves` is the hand's leaf
preimages flattened, **nine** 32-byte words per leaf (reqHash, respHash, modelId, paramsHash, turn,
seat, kind, size, **sigHash**) in turn order. The contract recomputes the rolling chain exactly as
`PromptTable._apply` does and requires it to equal `receiptChainOf(hand)`, else `BadRecord()`. Only
then do the class checks apply to the leaf the body identifies. Each slash forfeits the **whole
bond**; `PROVER_BPS` goes to the caller, the rest to `penalties[TREASURY]`.

**The signed text.** 0G's enclave signs an EIP-191 `personal_sign` over
`"<reqHash hex>:<respHash hex>"` — 129 bytes, lowercase, no `0x` (`docs/TEEML-VERIFICATION.md`,
measured live). The contract verifies that text, not a digest of the leaf's other words. Anchoring
`sigHash` is what makes F3 unforgeable: evidence must present the signature the operator committed
to, so a stranger's signature over a public digest can no longer slash an honest table (R-01).

| Class | Proof supplied | Contract check |
|---|---|---|
| F1 equivocation | — | **retired.** The anchor commits to exactly one response per turn, so a second answer is unrepresentable rather than slashed (D-18). |
| F2 view | the request body | `sha256(body) == leaf.reqHash` **and** the canon-v6 `CARDS Ah 5c` line that must end the SYSTEM message names cards ≠ the table's `holeCards(hand, leaf.seat)`; an unreadable line is a violation (AUD3-F1) |
| F3 signer | the response body + `sig` | `keccak256(sig) == leaf.sigHash` (else `BadRecord`) **and** the EIP-191 recovery of the 129-byte text `!= TEE_SIGNER` |
| F4 move | the response body | `sha256(body) == leaf.respHash` **and** the `MOVE|k|s` prefix ≠ `(leaf.kind, leaf.size)` |
| F5 missing body | — | **deleted.** A body nobody published is no longer a slash: `settle` refuses an unanchored hand, and pp-verify reports a bundle that does not reproduce its root as a CHAIN/MOVE finding. `slash(5, ...)` reverts `BadClass`. |

The digest is `keccak256(abi.encode(bytes32 reqHash, bytes32 respHash, bytes32 modelHash,
uint16 hand, uint16 turn, uint8 seat))` — the seat is signed, so a leaf's seat cannot be relabelled
without breaking the signature (D-15).

F2–F4 additionally call `table.onFraud()` after the slash, in a low-level call: the table
confiscates its held payout and refunds the payers (D-13), or — before settlement — refunds the
entry fees and marks the escrow escaped; a table that cannot is reported as
`FraudReported(table, false)` and never reverts the slash.

## 3. Cards, decks, evaluation

### 3.1 Deck derivation (normative — implemented by the contract, the runner and `pp-verify`)

```
seed_hand = keccak256(abi.encode(uint256 seed, uint16 hand))          # hand is 1-based
deck[i] = i for i in 0..51
for i = 51 down to 1:
    j = uint256(keccak256(abi.encode(bytes32 seed_hand, uint8 i))) % (i + 1)
    swap(deck[i], deck[j])
hole(seat s)  = (deck[2s], deck[2s+1])
board         = (deck[12], deck[13], deck[14], deck[15], deck[16])
```
`abi.encode` is standard Solidity encoding: `uint256`/`bytes32` as 32 bytes, `uint16`/`uint8`
left-padded to 32 bytes. No burns; cards 17–51 are unused in the hand. Card `c` has
`rank = c >> 2` (0 = deuce … 12 = ace) and `suit = c & 3` (0 = ♣, 1 = ♦, 2 = ♥, 3 = ♠).

`rnd(hand, turn) = keccak256(abi.encode(uint256 seed, uint16 hand, uint16 turn))` — the verifiable
per-decision random number. It is public, fixed before the turn, and never chosen by the operator.

### 3.2 Positions

`active` = seats with `chips > 0` at hand start. `button(h) = (seed % 6 + h - 1) % 6`, then advanced
to the first active seat at or after that index. Blinds are the next two active seats clockwise;
with two active seats the button posts SB and acts first preflop / last postflop. Preflop order:
first active left of BB, ending at BB. Postflop: first active left of the button.

### 3.3 Hand score (G-12)

```
category (4 bits) << 20 | k0<<16 | k1<<12 | k2<<8 | k3<<4 | k4
categories: 8 straight flush · 7 quads · 6 full house · 5 flush · 4 straight
            3 trips · 2 two pair · 1 pair · 0 high card
```
`k0..k4` are rank nibbles 2..14 in descending significance, unused slots 0. Straights and straight
flushes carry only the top card (wheel = 5). Quads carry quad + kicker; full house trip + pair;
trips trip + two kickers; two pair high pair, low pair, kicker; pair pair + three kickers.
**Higher score wins.**

The evaluator ships as a deployed library (`contracts/lib/HandEval.sol`, ADR-0016): `PromptTable`
calls `score7(uint8,uint8,uint40)` by DELEGATECALL with the five board cards packed one per byte,
low byte first. The linkage is a bytecode-budget decision, not a format one — the packed score and
the rules above are unchanged, and the table's `boardPackedOf(hand)` storage uses the same packing.

## 4. Canonicalisation (normative — the only source of request bytes)

### 4.1 Request = the provider's wire body

```
{"max_tokens":96,"messages":[{"content":"<SYSTEM … CARDS Ah 5c>","role":"system"},
 {"content":"<USER: strategy + table state>","role":"user"}],"model":"mock/policy-v1",
 "stream":false,"temperature":0.7,"top_p":0.95}
```

Exactly six top-level keys: `model`, `messages`, `max_tokens`, `temperature`, `top_p`, `stream`.
No binary header and no game field at the top level: canon-v3 removed `MH1`, canon-v4 made the
request the body the provider receives, canon-v5 added the cards line, and canon-v6 pinned the
facilitator text to envelope/3. These bytes are both what the provider is sent and what
`sha256(request_bytes)` hashes.

- `messages` has exactly two entries, each `{"content","role"}`, system first and user second.
- The SYSTEM message is dealer-composed and **ends** with `CARDS Ah 5c`: marker, space, the seat's
  two hole cards in dealt order, space-separated, 11 bytes. Nothing follows it. The line is inside
  `messages`, hence inside `reqHash` and inside the anchored leaf (canon-v5; the width is stated
  correctly from v6 — AUD-5 F9).
- The USER message carries the seat's committed strategy (whitespace-normalised by the renderer)
  and the table state rendered from `public_state`.
- `hole_cards`, `public_state`, `params`, `rnd`, `view_root`, `turn_nonce`, `seat`, `hand` and
  `table` are bundle facts, not wire fields. `pp-verify` re-derives the model's view from them;
  `hole_cards` must agree with the cards line.
- A legacy `MH1|` request is refused.

JSON is canonical: object keys sorted by byte value, no insignificant whitespace, integers only (no
floats, no exponents), UTF-8, and Go `encoding/json` string escaping with `SetEscapeHTML(true)` —
`"`→`\"`, `\`→`\\`, U+0008/U+000C/U+000A/U+000D/U+0009 as `\b \f \n \r \t`, other code points below
U+0020 as `\u00xx` (lowercase), `&`→`\u0026`, `<`→`\u003c`, `>`→`\u003e`, U+2028/U+2029 escaped,
everything else raw UTF-8 (canon-v6 §2; measured: the enclave hashes the request with Go's default
encoder). The RESPONSE is hashed separately with `json.dumps(ensure_ascii=False)` — the raw rule —
which matched the enclave 99/99 live and which v6 does not change.

`public_state` (fixed key set; a bundle fact):
```json
{"ante":0,"bb":20,"board":["Ah","7c","2d"],"button":3,"hand":7,"level":0,"pot":480,
 "raise_count":1,"seats":[{"can_raise":true,"chips":2400,"contrib":60,"folded":false,"seat":0,
 "state":"active","street_contrib":20}, … 6 entries …],"street":"flop",
 "street_contrib":[20,20,40,0,20,20],"to_call":40}
```
`state` ∈ `active|folded|all_in|out`; `out` = chips 0 at hand start. `board` has 0, 3, 4 or 5
cards. `turn_nonce = keccak256(abi.encode(rnd, uint8 seat))`. `view_root =
keccak256(abi.encode(uint8 seat, uint8 c0, uint8 c1, bytes32 psr))`.

**Versioning:** `canonicalizer_version = keccak256(bytes(canon_manifest))` where the manifest is
`docs/canon-v6.txt` (v2's header retired; v3 removed it, v4 moved to the wire body, v5 added the
cards line, v6 adopted the enclave's request escaping, pinned envelope/3 and corrected the cards
width). Adding a field is a new manifest and a new version, not a redesign. The JSON parser
**rejects unknown keys** in the bundle envelope (`strict=True`), so a verifier never silently
ignores a field it does not know.

### 4.2 Determinism

Same `(prompt, public_state, seat, cards, seed, hand, turn)` ⇒ byte-identical request, on any machine,
any Python 3.11+, any locale. No dict-order dependence, no floats in output, no timestamps.

### 4.3 Response envelope (G-9)

```
MOVE|k|s\n<freeform>
```
`k` = 1 hex digit: 0 fold, 1 check, 2 call, 3 bet, 4 raise. `s` = 1 hex digit: 0 third, 1 two_thirds,
2 pot, 3 all_in, `F` = none (required for fold/check/call; any other value is illegal). The prefix is
9 bytes including the newline. Everything after it is the model's own text and is never parsed by
the chain. `sha256(response_bytes)` is `respHash`.

## 5. Poker rules (normative)

- **Blinds/antes:** every active seat posts the ante into the pot first; SB and BB post after. The
  BB is the initial `currentBet`; `lastRaise = BB`; action starts left of BB.
- **Min-raise:** `to ≥ currentBet + lastRaise`; preflop `lastRaise = BB`. A full raise updates
  `currentBet = to` and `lastRaise = to - previousCurrentBet`. **Completion (POKER-F6):** when the
  amount to call is a sub-minimum all-in bet (`currentBet < BB`), the minimum raise is TO the
  minimum bet (`to ≥ BB`), not `currentBet + lastRaise`.
- **Short all-in does not reopen:** if a shove raises by less than `lastRaise`, or a shove BET is
  below the minimum bet (POKER-F5), seats that already acted may call or fold but not re-raise.
  Implemented with a per-seat `canRaise` flag: set true for everyone at street start; cleared when
  the seat acts; re-set for all seats except the aggressor only on a **full** raise or a bet of at
  least the minimum.
- **Full-bet level (IMD-7):** the street tracks `fullBet`, the level of the last full bet or raise
  (`bb` preflop, 0 on a later street). A raise is a **full** raise when `to − fullBet ≥ lastRaise`
  — measured from that level, not from a sub-minimum all-in that moved `currentBet` part of the
  way — and then sets `lastRaise = to − fullBet` and `fullBet = to`. A raise to a full bet over a
  short shove (25 over 15, bb 20) therefore reopens action for a seat that only checked.
- **Run-out (IMD-6):** betting is over when at most one non-folded seat is not all-in and that seat
  has matched `currentBet`. The board then runs out (`street = 3`, no actor), at the deal or after
  any action: the cards decide a called pot, never a lone seat's fold.
- **Bet menu (G-5):** `base = pot_total + to_call`; bet = `base * {1/3, 2/3, 1}`; raise-by =
  `base * {1/3, 2/3, 1}` then `to = currentBet + raise-by`; then clamp up to the legal minimum, then
  to the stack (all-in). Integer math, floor division, no rounding up except the clamp.
- **Side pots:** layer by contribution. `levels` = unique `handContrib > 0` ascending; per level the
  pot is `Σ_seats min(contrib, level) − prev`; eligible = not folded and `contrib ≥ level`; best
  score among eligible takes it. Uncalled excess is returned to the sole top contributor before
  layering.
- **Odd chips:** to the earliest eligible winner clockwise from the button (the button itself last).
- **Showdown:** river aggressor shows first, else first active left of the button. Winners always
  revealed; a loser may muck (not published). Settlement compares every non-folded hand
  regardless of publication.
- **Timeout:** facing a bet → fold; else check. Recorded as `kind = 5` with `reqHash = respHash = 0`;
  a leaf in the hand's chain like any other turn, never a raise, never a choice (D-16).
- **Elimination:** chips 0 at hand end are out from the next hand. One seat left ⇒ `settle()`.
- **Payout:** the whole escrow goes to the operator; no pot, no rake, no player split. `settle()`
  names one payee at 10 000 bps, because there is no rank to pay from. The payout is held by the
  vault until the fraud window passes (D-13).

## 6. Standings (off-chain)

The chain emits `TableSettled(hands, chips)` and nothing else. An indexer ranks a season from that
event: WTA points for the winner of a paid table, duplicate dealing and multi-table scoring are
rules of the indexer, not of the contract (ADR-0009). A free table produces the same event with
`gross == 0`, so a standings page can exclude it without asking a contract.

## 7. Free-play tier

- The tier **is** the deploy price: `ENTRY_FEE == 0` is a free table, `> 0` is paid (ADR-0010).
- Free table: no vault deposit, no payout, no standings entry, identical deals/receipts/shows.
- There is no switch and no governor: `setFreePlay`, `FreePlaySwitch.sol` and `Timelock.sol` are
  deleted. The only privileged callers left are the operator (`act`/`anchorHand`) and the
  referee (`onFraud`); `startHand`, `advanceStreet`, `showdown`, `actTimeout`, `settle` and
  `settleAbandoned` are permissionless once their preconditions hold.

## 8. Rules table — status

| Rule | Owner | Status |
|---|---|---|
| Six commitments at registration (prompt, model, params, canon, seat) + secret commit | PromptTable | to-build (GP-01) |
| Same model/params/canon across seats; prompt ≤ 6000 chars; blind seating | PromptTable + restrict.py | to-build (GP-01/07) |
| Seed from six committed secrets + blockhash; deck derived, button random | PromptTable | to-build (GP-02) |
| Per-seat view: own prompt, own cards, public state only; view_root in the header | canon.py + runner.py | to-build (GP-03) |
| Per-turn move: one transaction anchoring sha256(request) and sha256(response) in the hand's rolling chain | PromptTable `act` | built (GP-03) |
| Per-hand root anchored on-chain (`receiptChainOf`), bundle published per hand | PromptTable + runner.py | built (GP-03) |
| Min-raise, short all-in no-reopen, side pots, odd chips, heads-up order | PromptTable | to-build (GP-04) |
| Bet menu clamped to the minimum legal size | PromptTable | to-build (GP-04) |
| Showdown order and mucking | PromptTable | to-build (GP-04) |
| Escrow, held operator payout, fee, permissionless release, confiscate and escape | PromptVault | to-build (GP-05) |
| Third-party verification from public data only | pp-verify | to-build (GP-06) |
| Mechanical prompt restrictions at registration, text rules at reveal | restrict.py | to-build (GP-07) |
| Deterministic timeout and round advance | PromptTable + runner.py | to-build (GP-08) |
| Spectator read-only surface | ui | to-build (GP-09, not this session) |
| Reasoning feed (A2), shareable clips (A1), deck fingerprint (A3) | — | deferred, PAUSED |
| Duplicate dealing across tables | — | deferred (G-2) |
| Engram-sealed hole cards / operator cannot read the deck | — | deferred to v1.5 (G-1) |

## 9. Open items raised to Stephen (max 3)

**None blocking.** Three decisions were taken here instead (G-1 card secrecy, G-2 duplicate dealing,
G-6 denominations) because each has a default that does not spend money and does not change a locked
format constant. If any is wrong, it is a one-line change before the Sepolia run, not a redesign.

---

## 10. As-built deltas (implementation refined the spec; each is a recorded decision)

These were found while building against this document. They change the *text* here, not a locked
format constant.

| # | Spec said | Built | Why |
|---|---|---|---|
| D-1 | request header 143 bytes; response prefix 11 bytes | **142** and **9** | Arithmetic error in the first draft of this file, caught independently by `canon.py` and by `ReceiptVerifier._parseHeader`. The field layout is unchanged. |
| D-2 | one verifier referees any table, receipts carry the table | **one `ReceiptVerifier` per table**, `TABLE` immutable, `PROVIDER` immutable | F2 must read *that* table's dealt cards, and F5 must void *that* table's hand. Binding the table at construction removes an address argument from every check and makes the referee address in `PromptTable` exact rather than advisory. Deploy order is broken by predicting the verifier's CREATE address (see `e2e/run_e2e.py`). |
| D-3 | `currentBet` after blinds = the BB's blind | **the largest blind actually posted** | With a short-stacked BB, the small blind's contribution exceeds the nominal BB and `toCall` underflowed, rejecting every action. Found by the anvil e2e on a late hand; regression test `testShortBigBlindDoesNotUnderflowTheSmallBlind`. |
| D-4 | `setFreePlay` just schedules | **folds a change that has already come due before scheduling the next** | Scheduling B while A is in force but never `commit()`ed made `isFreePlay()` fall back to a stale `active` and report the opposite of the truth for one delay. Found by `FreePlayIntegrationTest`. |
| D-5 | bond shape from madb-verifier | `SLICE` (constructor immutable, 0.01 ether on mainnet) locked per live receipt, `PROVER_BPS = 500`, penalties withdrawable by the table — **superseded by D-14** (one table bond, no slices) | The operator's bond is what makes F1–F5 enforceable; a slice per receipt sizes the exposure to the number of live turns. |
| D-6 | the table calls `Ladder.record` | unchanged, and the Ladder is the enforcement point | Superseded by D-8: the ladder no longer asks the calling table anything, it reads the settlement out of the vault. `PromptTable` still calls it inside `try/catch`, so settlement never depends on scoring. |
| D-7 | `deposit(payer)` is onlyTable; the payer's ERC-20 approval to the vault is the consent | **the payer must first call `authorizeTable(table, amount)`**: exactly one entry fee, for a table whose escrow already exists, consumed by the deposit it pays for | PV-1 (Critical, internal audit, executed): `open` only checks `msg.sender == table`, and any contract is a table, so a twelve-line contract could `open` an escrow about itself, `deposit(victim)` and `settle` to itself — draining any approval to the vault. An allowance can only ever authorise the vault, so the vault needs its own per-table consent. Cost: one extra transaction per seat per game (`approve` → `authorizeTable` + `register`, same count as before). |
| D-8 | `Ladder.record` reverts unless the caller's `settledAt() != 0` and `tier() == PAID` | **the ladder is constructed with the canonical vault and reads `settlementOf`/`creditOf` from it**; it also requires `MIN_PAYERS` entry fees taken, the winner credited by that escrow, and writes one record per table | LD-1 (High, internal audit, executed): both old checks were the caller's own words, so a contract returning `(1, 1)` minted 5000 points in 50 calls. A free table still cannot score (it never pays in, so `gross == 0`), now enforced by the escrow rather than by a comment. |
| D-9 | `act` records the move the operator submits; F4 compares the published body to that recorded move | **on a paid table `act` reads `moveOf(idOf(table, hand, turn))` from the referee and reverts `ErrNoReceipt` / `ErrMoveNotReceipt` unless all four recorded fields match** — **superseded by D-14**: `act` no longer reads a referee; the anchored pair and the bundle are the binding | RV-1 (High, internal audit, executed): the operator could post a truthful "call" receipt and fold on chain — F4 compared the body to a kind the operator had also chosen, so the check was circular. The receipt is now the authority and `act` is plumbing. Free tables post no receipts and `actTimeout` derives its own move, so both bypass by construction. |
| D-10 | `locked` rises per live receipt and falls when the receipt is resolved | **`release`/`releaseMany` are permissionless after `postedAt + BODY_WINDOW + RELEASE_GRACE`; a released receipt is final** — **deleted with the registry by D-14** | The only decrement sat inside `_applySliceSlash`, so an honest receipt locked its slice forever (`free = bond - locked` never recovered) and a 45-hand game starved on its own capital. Finality is the price: F1–F4 must be filed inside the window. The in-game float is still `turns per window × SLICE`, which is why `SLICE` is a constructor parameter (0.01 ether on mainnet assumes a bond that covers a whole game). |
| D-11 | standings are written by `Ladder.record` on a paid settlement | **no on-chain ladder**: `settle()` emits `TableSettled(hands, chips)` and the rank/payout machinery is deleted | Anything a verifiable indexer can compute does not need to be on chain. The ladder was a second copy of numbers already in the settlement event, and its only security-relevant surface (LD-1) existed because it was a contract. Cost: a standings page must trust its own indexer or recompute from events. (ADR-0009) |
| D-12 | a table's tier comes from a timelocked `FreePlaySwitch` behind a governor | **the tier is the deploy price**: `ENTRY_FEE > 0` is paid, `ENTRY_FEE == 0` is free; `TIER`, `setFreePlay`, the governor, the switch and the timelock are deleted | The only thing the switch controlled was a constructor argument. Removing it removes the system's only admin surface, so there is no address that can move a table's price. Cost: a promotion is a deploy at `entryFee = 0`, not a flag flip. (ADR-0010) |
| D-13 | `settle` pays the winners immediately; a proven fraud only slashes the operator's bond | **the whole escrow is named to the operator, and held**: `settle` records the payout (`settledAt`, `payoutTo`, `payoutBps`) and credits nothing; permissionless `release` credits it after `FRAUD_WINDOW`; table-only `confiscate` (called by `PromptTable.onFraud()` after an F2–F4 slash) refunds every payer and permanently blocks release | Money must not move before it can no longer be disputed. A cheat caught by F2–F4 would otherwise keep the fee it earned by cheating, because the bond is smaller than a table's escrow. The window is a constructor immutable and must be `>= 1 hours`. Cost: the operator waits one window for revenue, and a table that is never settled stays releasable through `escape`. |
| D-14 | a turn is four transactions (`beginTurn`, `postReceipt`, `publishBody`, `act`) and F5 penalises a missing per-turn body | **one transaction per turn**: `beginTurn` is folded into `act` (which owns the counter and the deadline), the receipt registry is deleted, and the hand's rolling chain is anchored at hand end. F5 is deleted; `settle()` requires every hand's `chainOf[h] != 0` (`ErrHandNotAnchored`) and `confiscate` refunds the payers even before settlement | Measured 241.8M gas / 456 turns / 45 hands before; `act` alone was 92k and the other three transactions ~300k. The per-turn hashes were already being folded into the hand root, so provability is unchanged while the registry, its bond slices and its gas disappear (ADR-0011). Cost: no per-turn on-chain row (the bundle is off-chain), and a cheat proven after settlement can no longer void a hand. |
| D-15 | `digestOf(reqHash, respHash, modelHash, hand, turn)` | **`digestOf(..., uint8 seat)`** — the seat is inside the signed digest — **superseded by D-19**: `digestOf` is deleted; the enclave signs 0G's two-hash text and `seat` is in the leaf | A leaf's `seat` is a word of the anchored preimage; without it in the digest, a table that mislabelled the seat would still show a valid TEE signature. D-19 keeps the property (the whole leaf is the commitment) and drops a digest nobody signed. |
| D-16 | a timeout is recorded as `kind = 5` but never enters the receipt chain | **a timeout appends a leaf**: `(reqHash = 0, respHash = 0, modelId, paramsHash, turn, seat, 5, 15)` | A hand's root must account for every turn it took, or a forced timeout becomes a hole in the record: the operator could delete a timeout from the bundle and still reproduce the root. Cost: one keccak and one leaf slot per forced turn. |
| D-18 | F1 equivocation is a slash class | **F1 is retired.** The anchor commits to exactly one response per turn (`sigHash` is in the leaf), so a second answer is unrepresentable rather than punishable | F1's evidence — a signature over a response the chain did not anchor — is also produced by honest behaviour: a model that returns a malformed reply is re-asked, and the first signature then exists and is not anchored. A class whose proof punishes disclosure is worse than no class. The property it was trying to protect is now structural. Cost: an operator who grinds before anchoring is not slashed for it (the fixed `rnd` mitigates, `docs/TEEML-VERIFICATION.md` states the limit). |
| D-19 | the TEE signs `keccak(abi.encode(reqHash, respHash, modelId, hand, turn, seat))` | **the TEE signs 0G's EIP-191 receipt over `"<reqHash hex>:<respHash hex>"`**, `LEAF_WORDS = 9` with `sigHash` last, and `digestOf` is deleted | Measured live (`docs/TEEML-VERIFICATION.md`): the enclave signs the two-hash text, reproducible from the published body because the broker sorts/compacts the request and drops `x_0g_trace` from the response. v1 verified a digest nobody signed, so any stranger's signature over a public digest slashed an honest table (R-01). Anchoring `sigHash` makes the evidence must-match-the-record. Cost: every signer (runner, fixture generator, pp-verify) changes; a provider that does not reproduce both hashes cannot list. |
| D-20 | pp-verify reports a check as PASS when it examined zero items | **no check may PASS on zero items**: a hand with no signed turn is a SIGNER finding, and a bundle with no signature is a CHAIN finding | A check that prints PASS after examining nothing is a check that does not exist, and the live e2e proved it: SIGNER said "0 turn(s) recover the TEE_SIGNER" and exited clean. Fail closed or say why (ADR-0002). |
| D-21 | `FRAUD_WINDOW` (vault) and `DISPUTE_WINDOW` (referee) are independent immutables | **the vault's `release` requires BOTH**: its own window and `IFinalityJudge(REFEREE).canFinalize(table)` | Two clocks that can disagree are one clock that is never checked: v1 released the operator's fee once the vault's window closed, which could precede the referee's window, so a proven fraud could arrive after the money left (R-04). Cost: the vault constructor takes the referee address, so the three contracts are deployed in a fixed order with a predicted CREATE address. |
| D-22 | the bond is `ENTRY_FEE * SEATS` in token units, paid in wei, and `withdrawBond` pays the caller | **`REQUIRED_BOND_WEI` is an ETH constructor argument on both contracts; `withdrawBond` pays `TABLE.OPERATOR()` once both the referee's `DISPUTE_WINDOW` and the vault's `FRAUD_WINDOW` have passed** | 6,000,000 wei (~$0.00002) underwrote a $6 escrow, so every fraud was free (R-03), and any address could take the bond after the window (R-02). Cost: the deploy path converts a fiat amount at the deploy price and must record the rate it used. |
| D-17 | the fee must cover gas + inference with a 1.5× safety multiple, checked only on mainnet | **the ticket is $1.00 and the deploy gate refuses any table whose measured cost per seat exceeds the ticket after the 5% protocol fee** (`cost_per_seat <= entry_fee * (1 - 500/10000)`); the gate prints the derived floor either way and runs on every deploy, fork included | At a measured 79.7M–82.3M gas per 45-hand table, 0.009 gwei and $3,000 ETH, cost is ~$0.50/seat, so $1 leaves ~$0.45 of headroom. The 1.5× multiple is gone at this price because the fee is now the product's price point, not a quote; the gate is the line that cannot be crossed. Cost: a busy chain makes the table undeployable at $1 rather than subsidised. |
| D-24 | F1 (equivocation) was a slash class; the forfeited bond remainder was credited to `penalties[table]`; `voidHand` was the referee's F5 door | **F1 retired; the remainder is credited to `penalties[TREASURY]`; `voidHand`, `voidedHands` and `HandVoided` deleted** | F1's evidence was a signature over a response that is *not* anchored — which is exactly what an honest retry produces, so the class punished disclosure rather than equivocation; the anchor already makes two answers unrepresentable. The 95% remainder had no caller (the table has no claim path), so every forfeit would have stranded in the verifier; it is now a treasury pull-payment, per the owner's rule that forfeits go to the treasury for redistribution. `voidHand` had no caller after F5's removal and a voided hand would leave `chainOf[hand] == 0`, permanently tripping the new settle gate. |
| D-23 | `HandEval` is a library of `internal` functions, inlined into `PromptTable` | **`score7(uint8,uint8,uint40)` is `external` and ships as a deployed library; `PromptTable` links it and calls it with the board packed** — the score format, the rules and the settle path are unchanged | EIP-170 left `PromptTable` 872 bytes of headroom at 23,704, and the accepted fixes ahead of it (D3-01, D3-02, ADR-0015's measured 1,474) do not fit. Moving the evaluator frees **2,137 bytes → 21,567, margin 3,009** (D3-01's +31 lands on top: 21,598, margin 2,978) at **zero gas on the turn path** (`act` is unchanged) and **+3,594 per showdown** (measured, 207 calls; the panel's estimate was +2,406). Cost: every deploy now has a link step, and a stale library address silently misprices hands — the e2e deploys and links it before the nonce-predicted trio and refuses an unlinked bytecode. The `internal` array overload is kept for harnesses and is the reference the packed entry is tested against on all 500 vectors. (ADR-0016) |


---

## 11. Pricing rule (operator, 2026-12-10; ticket $1.00, D-17)

The ticket is **$1.00 per seat** and it must cover **gas plus inference per seat after the 5%
protocol fee**. The arithmetic, the measured inputs and the sensitivity live in `docs/ECONOMICS.md`;
`tools/fee_model.py` is the single implementation, and `e2e/run_e2e.py` refuses to deploy unless

```
cost_per_seat <= entry_fee_usd * (1 - 500 / 10_000)
```

evaluated at the chain's gas price at deploy time. No safety multiple is applied at this price: the
gate is the line, and it prints the derived floor either way. The contract cannot enforce this (no
USD oracle, no gas view); it is a deploy-path gate, and the enforced value is recorded in
`deployments/`.

`ReceiptVerifier.REQUIRED_BOND_WEI` and `PromptTable.REQUIRED_BOND_WEI` are constructor immutables
for the same reason the fee is a decision: the bond is operator capital. It is **one wei bond for
the table, sized at deploy from one entry fee per seat converted at the deploy-time ETH price,
rounded up with a documented floor** — not `ENTRY_FEE * SEATS`, which read a token amount as wei and
underwrote a $6 escrow with 6,000,000 wei (R-03). Both contracts carry the same number, so the table
and the referee cannot disagree about it. Posted before `seal()` and forfeited whole by any proven
F2–F4 (ADR-0011).
