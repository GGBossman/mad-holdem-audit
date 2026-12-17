# Audit scope — Mad Holdem v1 (6-seat prompt-locked NLHE on Base)

Audit commit: the commit tagged `v0.9.1-audit` (`git rev-parse v0.9.1-audit^{commit}`). Production
target is Base; the reference deployment is 0G Galileo testnet (chain 16602), which runs code OLDER
than this tag until it is redeployed (verify/handoff.md H-02).

## 0. What changed since `v0.9.0-audit`

The previous audit (imd.fun job 88614145) found seven issues in `PromptTable.sol` and
`ReceiptVerifier.sol`; all seven are fixed in `f049ca1`, ruled in
`docs/adr/0021-imd-swarm-audit-batch.md`, and proved by `tests/contracts/ImdAudit.t.sol` (each test
fails on the `v0.9.0-audit` tree and passes here). `audit/OPEN-FINDINGS.md` is the narrative,
`audit/FINDINGS.tsv` the ledger (119 rows, none open). Line anchors in this document are refreshed
to this commit.

The code changes an auditor should read first, because they are new ground:

- **IMD-1** `ReceiptVerifier._forfeit` reverts `InsufficientGas` below `ON_FRAUD_GAS_FLOOR = 750,000`
  (ReceiptVerifier.sol:212, checked at :593): a slash with too little gas to run the table's
  confiscation would otherwise land with the escrow locked.
- **IMD-2** the F2 cards read requires the content string to close into `,"role":"system"}` and the
  needle `"role":"system"` to occur exactly once (`_closesAsSystem`/`_countRoleSystem`, :659–:679).
- **IMD-3** `cancel()` refunds only when the escrow is still open (PromptTable.sol:381–384).
- **IMD-4** the court's move grammar now accepts only the size characters canon accepts and a bare
  form requires a literal 0x0a terminator (ReceiptVerifier.sol:141–172).
- **IMD-5** an orphan pot carry goes to the winner set of the highest layer that actually paid,
  split in button order (PromptTable.sol:952–998).
- **IMD-6** `_runOutDue()` (at most one live seat that is not all-in, and it has matched) ends
  betting and runs the board out, in `_afterAction` and `startHand` (PromptTable.sol:456, :781,
  :792–800).
- **IMD-7** a new `fullBet` tracks the last full bet/raise level; a raise reopens only when
  `to - fullBet >= lastRaise` (PromptTable.sol:62–65, :448, :704–713).

Deliberate behaviour changes (correct poker, not defects): the chip result of a hand that hits
IMD-5 differs from the old code; a lone seat that matched an all-in no longer gets a turn; a player
who checked and faces a short all-in followed by a full raise may re-raise. Gas rose by roughly
1,000 per `startHand` and 200 per `act` (≈0.1M per table against the 86.9M ceiling). The old
verifier must be used to check games played on the old contract.

This document is the engagement's boundary. It says which files are in scope and what each one is
trusted to do, what is deliberately out of scope and why, the invariants an auditor should try to
break, and the commands that reproduce a green tree. Everything it asserts is derived from the code
at the commit above and cites `file:line`; a line number is a fact at that commit, not in `main`.

## 1. What the protocol claims

Six seats each commit one prompt at registration (`PromptTable.PROMPT_MAX = 6_000` code points) and
nothing else. After `seal()` no seat decides anything: the operator calls a model per turn, submits
one transaction per turn carrying the request/response hashes and the enclave signature hash, and the
chain validates every bet against standard no-limit rules. At hand end the operator anchors
`keccak256(hand-NN.bundle.json)`; at `settle()` the escrow is named to the operator and released only
after the dispute window. A stranger may then replay the published bundle and, on a proven view,
signature or move fault, forfeit the operator's bond with `ReceiptVerifier.slash()`.

The product claim is narrow and should be audited as written: **the prompt is the only player input,
and a third party can check from public data alone that the game that was played is the game the
chain recorded.**

## 2. In scope

| File | What an auditor is asked to look at | Depth |
|---|---|---|
| `contracts/PromptTable.sol` (21 KB) | escrow lifecycle, registration/seal, betting rules, per-hand anchor, `settle`/`cancel`/`settleAbandoned`, timeouts | full security review |
| `contracts/PromptVault.sol` (7.2 KB) | escrow custody, `settle`/`release`/`confiscate`/`refund`/`escape`, fee split, windows | full security review |
| `contracts/ReceiptVerifier.sol` (9.1 KB) | bond custody, `slash` classes F2–F4, the `JudgeParse` library (body/move/cards parsing), `canFinalize` | full security review |
| `contracts/lib/HandEval.sol`, `contracts/lib/Cards.sol` | hand evaluation and card encoding the table's showdown uses | correctness review |
| `pp-verify` | the independent verifier: nine checks, the verdict, and the only code that decides "FRAUD" | security (detection layer): a false negative lets a proven fault go unpunished, a false positive fines an honest operator |
| `deploy.py` | bond sizing, the ticket-cost gate, address prediction, `--check` | security: every economic guard that has no bytecode lives here |
| `runner.py` | the dealer: which move is submitted on a seat's behalf, and the view that seat saw | security (operator side): a bug here is either an honest operator losing its bond or the house deciding what a seat does |
| `publish.py` | where each hand bundle lives, and the ref recomputation | integrity/provability, not custody |
| `docs/adr/0001`–`0021` | the design decisions the code is held to | read, not reviewed for correctness |

Sizes above are from `forge build --sizes` (PromptTable, PromptVault) and the compiled artifact
length for `ReceiptVerifier`; see §9.

`library JudgeParse` is part of `ReceiptVerifier.sol` (`contracts/ReceiptVerifier.sol:120`) and is in
scope *as a parser*: it reads bytes the operator anchored and decides whether they are readable, so
a parsing bug is a court verdict, not a display bug.

## 3. Out of scope, with reasons

- **`pp-verify`'s detection being off-chain.** ADR-0017 (`docs/adr/0017-minimal-enforcement.md`)
  rules that the chain does four jobs — escrow, per-hand anchor, bet legality, and a court that
  turns a replayable proof into a forfeited bond — and that everything else is pp-verify. Asking for
  on-chain detection is a scope change, not a finding.
- **D1-1 / R-05: no act-time signature recovery.** Accepted permanently by the owner on 2026-12-15
  and recorded in `docs/adr/0020-findings-ledger-and-accepted-risk.md`. Recovery per turn measured
  30–42k gas, 14–19M per table against a used 84.4M of an 86.9M ceiling. The chain anchors
  `sigHash` as given; `pp-verify` SIGNER recomputes `keccak(sig) == anchored sigHash` and recovers
  every signature to `TEE_SIGNER`. So a withheld or crafted preimage is *detected* by the verifier
  and *not collectable* by the bond. Review the detection; do not score the absence of the on-chain
  check as a new finding.
- **The indexer** (`services/indexer/`), the read API, the seat API, the prover service, any UI and
  the second TeeML listing: not built or not part of the security claim. `docs/TEE-LANE-BLOCKER.md`
  records that only one listing is used and nothing calls `escape` in practice — a liveness risk
  stated in `docs/THREAT-MODEL.md`, not a code defect here.
- **The 0G provider, its router and its enclave.** Trusted as a black box per ADR-0013; the
  protocol's claim is about what it can *prove*, not about the provider behaving.
- **Legal, tax and regulatory posture.** Deferred by the owner; nothing here is a legal opinion.
- **Gas golf and bytecode size.** `PromptTable` carries 2,582 B of runtime margin; efficiency is
  welcome but is not a finding unless it changes a rule.

## 4. The trust boundary, in one sentence

**The operator may EXECUTE a seat's action; it may never DECIDE one.**

Everything the operator does must trace to a move that seat's locked strategy emitted in an anchored
response, and to bytes any third party can re-fetch. Concrete consequences an auditor should hold the
code to:

1. No operator-only function changes game state on a seat's behalf (there is no `showCard`; it was
   deleted, ADR-0017).
2. `act()` accepts a move only if it is legal for that seat *and* the operator submits the anchored
   (`reqHash`, `respHash`, `sigHash`) triple for the live turn (`contracts/PromptTable.sol:640–745`).
3. The view a seat saw is derivable from `(seed, hand, seat, public_state)`; `pp-verify` SILO and
   STATE compare it to the dealt cards and to a replay of the chain's own moves.
4. The chain never reads the prompt's content — only its hash (`promptHash`) — so a prompt that is
   published and matches its hash is proven, and one that does not is a verifier finding.

## 5. Contract invariants, as assertions

Each is written as the assertion an auditor should try to falsify, with the code that is supposed to
make it true and the test that proves it today.

**PromptTable**

| Invariant | Code | Proof |
|---|---|---|
| `sum(chips) == SEATS * START_STACK` at every hand end, and `sum(chips) + sum(handContrib) == 15000` mid-hand | `_resolveHand` refunds the uncalled excess (`contracts/PromptTable.sol:832–837`, the credit at `:834`), pot layers pay out (`:931–998`, the share credit at `:942`); `START_STACK` `:84`, `SEATS` `:82` | `tests/contracts/AuditRegressions.t.sol:325` (fuzz over random legal play, asserts at `:405`, `:410`, `:415`), `tests/contracts/PromptTableFlow.t.sol:227` |
| `chips[s]` never exceeds what a legal action can produce: `bet/raise` clamps to the stack, `call` clamps to `min(to_call, chips)` | `:669`, `:673–676`, `:693–699` | `tests/contracts/PromptTableRules.t.sol` |
| A seat that is all-in is never the actor and is never published as able to raise | `_resetHand` `:1022`, `startHand` recomputes after blinds `:431–437`, `advanceStreet` `:804` | `tests/test_state_replay_parity.py`, `docs/STATE-REPLAY-PARITY.md` |
| `TURN_SECONDS_MIN <= TURN_SECONDS <= TURN_SECONDS_MAX`, i.e. `30 <= TURN_SECONDS <= 90` at deploy | `:106`, `:112`, constructor `:278` | `tests/contracts/Adr0017Lifecycle.t.sol`, `tests/contracts/ContractV2.t.sol` |
| A paid table cannot be constructed below the bond floor: `ENTRY_FEE > 0 => REQUIRED_BOND_WEI >= MIN_BOND_WEI` (0.001 ETH) | `:118`, `:292` | `tests/contracts/BondFloor.t.sol:65`, `:71` |
| A paid table cannot `seal()` without the bond actually posted: `bond >= REQUIRED_BOND_WEI` | `:357` (`tableBondOf`), referee `:303` | `tests/contracts/ContractV2.t.sol:475`, `:500` |
| `seal()` only from six seats, and the deck commitment exists only after the sixth | `:352–365` | `tests/contracts/PromptTableFlow.t.sol` (`testSealRequiresEveryReveal`), driven by `tests/test_gp02_deal.py` |
| Play must start inside `REG_SECONDS <= 8h`; `seal` refuses after the window | `:126`, `:282` | `tests/contracts/Adr0017Lifecycle.t.sol` |
| Every turn is a leaf, timeouts included: `chain = keccak(chain ‖ leaf)` with `kind = 5, size = 15` for a timeout | `:730–749` | `tests/contracts/*` leaf vectors; `pp-verify` CHAIN recomputes them |
| `anchorHand` is once per hand and rejects `bytes32(0)` | `:506–516` | `tests/contracts/ContractV2.t.sol` |
| `settle()` reverts if any hand in `1..handCount` lacks a root or a bundle ref: `ErrHandNotAnchored` / `ErrBundleNotAnchored` | `:587`, `:588` | `tests/contracts/ContractV2.t.sol:229` |
| `settle()` refuses a live game: `handCount < HANDS && alive > 1` unless the escrow has already escaped | `:573–585` | `tests/contracts/HeldPayout.t.sol` |
| `settleAbandoned()` is reachable only after `ABANDON_WINDOW` (10 days) of no operator activity, and it clears the hand so nothing acts on a refunded table | `:123`, `:630`, `:638–639` | `tests/contracts/Adr0017Lifecycle.t.sol` |
| `onFraud()` is callable only by the referee | `:616` | `tests/contracts/ReceiptVerifier.t.sol` |
| Escrow money moves only through the vault, and the table's payout is 100% to `OPERATOR` (no pot, no rake) | `:598–604` | `tests/contracts/HeldPayout.t.sol` |

**PromptVault**

| Invariant | Code | Proof |
|---|---|---|
| `FEE_BPS <= 1000` (10%) at deploy | `:97`, declaration `:25` | `tests/contracts/Vault.t.sol` |
| `ESCAPE_DELAY >= 24h` at deploy, and `escape()` is unreachable before `openedAt + ESCAPE_DELAY` | `:27`, `:101`, `:292` | `tests/contracts/ContractV2.t.sol:461` (`test_escape_floor_outlasts_the_slowest_legal_game`) |
| `FRAUD_WINDOW >= 1h`; `release()` refuses until the referee's `canFinalize` agrees | `:102`, `:209` | `tests/contracts/BondWindow.t.sol:93`, `:110` |
| `confiscate()` refunds the payers, before or after settlement, and blocks `release` | `:249` | `tests/contracts/HeldPayout.t.sol` |
| `refund()`/`escape()`/`release()` never pay a table twice, and `fee = gross * FEE_BPS / 10000` with the remainder to treasury | `:200`, `:217`, `:249`, `:279`, `:288` | `tests/contracts/Vault.t.sol` |
| No owner, no setter, no pause: every money parameter is `immutable` | `:21–28` | read the file; there is no `onlyOwner` |

**ReceiptVerifier**

| Invariant | Code | Proof |
|---|---|---|
| `slash` accepts only classes 2..4 (F5 is removed; absent bodies are priced by `settle`) | `:412`, doc `:91–93` | `tests/contracts/ReceiptVerifier.t.sol` |
| A table is slashed at most once, and only while it holds a bond | `:413` | `tests/contracts/ReceiptVerifier.t.sol:800` |
| Forfeit is the whole bond: `PROVER_BPS = 500` to `msg.sender`, the rest to `penalties[TREASURY]`, then `TABLE.onFraud()` is called and a failing table cannot undo the slash | `:205`, `:576–596` | `tests/contracts/ReceiptVerifier.t.sol` |
| The bond cannot leave before `settledAt + DISPUTE_WINDOW`, nor after a slash | `:322–328`, `:344–357` | `tests/contracts/BondWindow.t.sol`, `ReceiptVerifier.t.sol:350` |
| A body that matches no leaf moves no bond (position naming, D1-2) | `:409–435` | `tests/contracts/DuplicateHash.t.sol:109` |
| An anchored-but-unreadable body/signature/move is a violation, not a refusal (no refusal pays the accused) | `_checkView` `:471–485`, `_checkSigner` `:498–508`, `_checkMove` `:511–537` | `tests/contracts/ReceiptVerifier.t.sol`, `tests/contracts/V4CourtGap.t.sol` |
| The CARDS read is bounded to the system message and must end it (AUD-5 F2) | `_tryParseCardsLine` `:611–697` | `tests/contracts/ReceiptVerifier.t.sol` |

## 6. Off-chain trust components

**`pp-verify`** (twelve codes: SEED, DECK, HEADER, VIEW_ROOT, REQ_HASH, RESP_HASH, MOVE, SILO, CHAIN,
SIGNER, MODEL, STATE — `pp-verify:162–163` is the list; the prose definitions start at `:26`). Invariants: it imports
nothing from `runner.py` (ADR-0002); a check that examined zero items FAILS rather than skips where
the record could have been checked; live mode requires `--verifier` to answer the same `TABLE()` and
`TEE_SIGNER()` as the table (R-09). Exit codes are 0 (pass), 1 (FRAUD), 2 (bad input).

**`deploy.py`.** Every economic guard that has no bytecode: `--eth-price-usd` is required for a paid
token table unless the bond is already in the token's own 18-decimal unit, and the bond's USD value
must cover `6 × entry fee` (`deploy.py:478–507`); `--allow-unproven-token` is the only way past a
skipped token probe and it records `token_probe: skipped-by-flag` in the registry
(`deploy.py:413–417`); the vault is always `CREATE`d fresh, with no flag to reuse one
(`deploy.py:516–524`).

**`runner.py`.** The operator's whole trust surface: it composes each seat's view, submits the move
the model emitted, and (since P-23) anchors `keccak256(bundle file)` at hand end — a commitment
that reveals nothing — then, with `--publish-to-0g`, uploads every hand bundle immediately before
the single `settle()` call (`runner.py:961–1005`). Prompts are not public while a table is live
(decision 2026-12-12). Invariants: it never rewrites a model reply, a failed turn loses the turn
and not the game, and with a publisher configured it never sends `settle()` before every bundle has
a root (fail closed, `PublicationFailed`).

**`publish.py`.** `bundleRef` is `keccak256(file)`, and 0G's file id is a merkle root — neither
derives from the other, so `published.json` is the mapping, and `verify` re-downloads and re-hashes to
make the resolver untrusted (`publish.py:77–91`, `:307–339`).

## 7. Economic invariants

- **Bond ≥ escrow value, enforced at deploy.** A paid table's bond must be worth at least
  `6 × entry fee` in USD (`deploy.py:478–507`), and the contract refuses any paid table whose bond is
  below `MIN_BOND_WEI` (`contracts/PromptTable.sol:288`). This is the AUD1-03 fix: before it, a
  1 wei bond underwrote a six-seat escrow.
- **Ticket ≥ cost, enforced by a printed gate.** `tools/fee_model.py` prices gas + inference + the
  storage publish per seat and refuses a ticket below cost:

  ```
  .venv/bin/python tools/fee_model.py --entry-fee 1.00
    cost / seat   $0.50   × 1.5 safety = MIN FEE $0.75
    fee $1.00  pool $6.00  cost 49.8% of the fee  -> COVERED
  ```

  The numbers are a 0.009 gwei / $3,000 ETH scenario; the honest statement is the ratio, not the
  dollar figure. `docs/ECONOMICS.md` carries a STALE banner and is not an input to the audit.
- **Fee ≤ cap.** `FEE_BPS <= 1000` (`contracts/PromptVault.sol:97`), and it splits
  `operator : treasury` at release, never per-hand.
- **The bond is the only thing a proven fraud can collect.** Players are made whole by the vault
  refund (`confiscate`), never by the bond; the prover gets `PROVER_BPS = 500` (5%).

## 8. Known accepted findings

The ledger is `audit/FINDINGS.tsv`: one row per finding (119 rows: the 112 at the tag plus the seven IMD findings, ADR-0021), with the severity, the status,
the commit that closed it, the test that proves it and the ADR that records the decision. It is
linted by GP-12, which fails the gate when a row names a commit that does not exist, marks a row
fixed without a code commit, or cites a test or path that is not in the tree. The prose register is
`audit/OPEN-FINDINGS.md`; the claim-by-claim record of what was checked and how is
`verify/CLAIM-MATRIX.tsv`, indexed by `verify/CIRCLE-MAP.md`. If this table and the TSV disagree, the
TSV wins. Accepted items an auditor will meet:

| ID | Severity | Status | Why it is accepted |
|---|---|---|---|
| D1-1 | High | accepted (owner, 2026-12-15) | No act-time signature recovery: 14–19M gas/table against an 86.9M ceiling. pp-verify SIGNER detects it; the bond cannot collect it. `docs/adr/0020-findings-ledger-and-accepted-risk.md` |
| R-05 | High | accepted (same decision) | A withheld preimage is undetectable on chain for the same gas reason; `settle` only requires the ref, pp-verify checks `REQ_HASH`. `docs/adr/0020-findings-ledger-and-accepted-risk.md` |
| D3-01 / D3-02 | Medium | property, not a bug | With the 8h registration cap and the 24h escape floor, `escape` is reachable only after the operator has stalled; `settleAbandoned` refunds after `ABANDON_WINDOW` |
| AUD3-F1 | Medium | closed `4f081e2` | An anchored but unreadable body/signature/move is a violation, not a refusal |
| D1-D1-2 | Medium | closed `af89153` | The faulty leaf is named by position, not by hash |
| AUD1-01 | Medium | closed `f403854` | `REG_SECONDS <= 8h`, `seal` refuses after the window |
| AUD1-03 | High | closed (P-05, `7a63e33`) | Bond ≥ escrow enforced at deploy via `--eth-price-usd` |
| AUD1-04 | Medium | deploy-guard `7a63e33` | A skipped token probe needs `--allow-unproven-token` and is recorded in the registry |
| CANRAISE-1 | Low | closed (P-01, `9871614`) | `canRaise` recomputed after blinds (`contracts/PromptTable.sol:424–430`) |

Read `audit/OPEN-FINDINGS.md` for the full prose; if it and this table disagree, the register wins
and this table is stale.

## 9. Reproduce green

Setup: `git submodule update --init` (forge-std), `forge` 1.5.1, `solc` 0.8.34 via `foundry.toml`
(`via_ir = true`, optimizer 200 runs), Python 3.14 venv from `requirements.txt`
(`python -m venv .venv && .venv/bin/pip install -r requirements.txt`).

```
# 1. contracts
export PATH="$HOME/.foundry/bin:$PATH"; forge test
#    -> Ran 28 test suites: 259 tests passed, 0 failed, 0 skipped

# 2. the design gate (run with the REPO venv: a different python3 fails GP-10 on an import)
.venv/bin/python ci/gate.py --report
#    -> golden paths: 12 total · 12 built · 0 to-build · 0 deferred / GATE PASSED

# 3. the off-chain suite (~13 min). Needs a Postgres for the indexer tests, e.g.
#    docker run -d -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=<pw> -e POSTGRES_DB=madholdem postgres:15
MADHOLDEM_TEST_DSN=postgresql://postgres:<pw>@127.0.0.1:55432/madholdem \
  .venv/bin/python -m pytest tests -q -p no:randomly -rs
#    -> 635 passed, 4 skipped, 63 subtests passed, 0 failed   (measured at this commit)
#    The 4 skips: 3 x tests/test_prompt_live.py (need MADHOLDEM_LIVE=1, spend model credits) and
#    tests/test_pp_verify_vs_chain.py:569 (cases (d)/(e) are unreachable on chain; covered by
#    tests/test_state_replay_parity.py r4-r6). A fresh clone skips a 5th, test_court_conformance.py,
#    until e2e/run_e2e.py has written artifacts: that is the shape CI runs (634 passed / 5 skipped).
#    WITHOUT the DSN, 24 more indexer DB tests skip silently - so: 4 or 5 skips is the expected
#    count, and anything above 5 is a red run.
```

Bytecode sizes at this commit, reproducible in one pass:

```
export PATH="$HOME/.foundry/bin:$PATH"; forge build --sizes | grep -E '^\| (PromptTable|PromptVault) '
#  PromptTable 21,994 B runtime (margin 2,582 B under EIP-170), PromptVault 7,200 B
.venv/bin/python -c "import json;print(len(json.load(open('out/ReceiptVerifier.sol/ReceiptVerifier.json'))['deployedBytecode']['object'])//2-1)"
#  9,149  (ReceiptVerifier)
```

## 10. Where to aim

The three surfaces most worth an auditor's time, in order:

1. **`ReceiptVerifier.slash` and `JudgeParse`.** The court reads operator-chosen bytes to decide
   whether a bond is forfeit. Try to construct an honest turn it calls a violation, and a dishonest
   one it refuses. `tests/contracts/V4CourtGap.t.sol` and the polarity tests are the existing
   attempts; the AUD3-F1 rule (a refusal must never pay the accused once the bytes are proven the
   operator's) is the invariant to attack.
2. **Pot arithmetic.** Side pots, a short all-in, the uncalled-bet refund, and the odd-chip carry
   (`contracts/PromptTable.sol:817–998`, refund at `:834`, shares at `:942`). Chips are conserved; find a branch where they are not.
3. **The windows.** `settle` → `release` → `confiscate` → `escape` ordering: money must never move
   before it stops being disputable, and no path may lock the bond forever
   (`contracts/PromptVault.sol:209–300`, `contracts/PromptTable.sol:556–640`).
