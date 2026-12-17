# Seat 3 — The Skeptic: is the per-leaf evidence machinery over-engineered?

**Question put by the owner:** "am I over-engineering the contracts?"

**Answer:** Yes — but not where the panel is looking. The *evidence core* (rolling leaf
chain, bond, F2–F4, two-clock release) is roughly the right size for the claim it makes.
The **ABI** is over-engineered by about 2.0 KB, the **signature story** is over-engineered in
the wrong direction (it tries to buy at anchor time what it should buy at dispute time), and
there is a layer of **generality no caller uses** (multi-payee escrow, a second copy of the
TEE key, selector-probing to avoid editing eight mocks).

**Verdict: ADOPT-WITH-CHANGE.** Adopt the panel's goal, reject the framing that six fixes are
competing for 872 bytes. After the deletions measured below there are ~2.9 KB spare, and the
two hardest items (D1-1, D1-2) do not belong in `PromptTable` at all.

Every byte figure in §2 is measured on this repo's own compiler settings (`runs=200`,
`via_ir`, `cancun`) by deleting the code and rebuilding. Method and caveats in §6.

---

## 1. What binding a signature actually buys, given the TEE signs only the hash pair

### 1.1 The nine words, and who chooses each one

`PromptTable._apply` builds the leaf at `contracts/PromptTable.sol:673-685` and folds it into
`_h.chain` at `:686`. The words and their provenance:

| # | word | who supplies it | can the operator lie about it? |
|---|------|-----------------|-------------------------------|
| 0 | `reqHash` | calldata `act()` `:469` | **yes, today entirely** |
| 1 | `respHash` | calldata `act()` `:469` | **yes, today entirely** |
| 2 | `MODEL_ID` | immutable `:132`, assigned `:288` | no — deployment constant |
| 3 | `PARAMS_HASH` | immutable `:133`, assigned `:289` | no — deployment constant |
| 4 | `turn` | `_h.turn += 1` `:665`, reset `:907` | **no** — a counter, one per leaf |
| 5 | `seat` | `_h.actor` passed at `:474` / `:486` | **no** — computed by the rules engine |
| 6 | `kind` | calldata, or derived for a timeout `:485` | it *is* the move; `_apply` executes it |
| 7 | `size` | calldata, or `SIZE_NONE` for a timeout | same |
| 8 | `sigHash` | calldata `:469` | **yes, today entirely** |

Three things follow immediately, and two of them contradict a premise the panel may be
carrying:

1. **Turn and seat are not forgeable at anchor.** `act()` never takes a seat or a turn from the
   caller; it passes `_h.actor` (`:474`) and `_apply` increments `_h.turn` itself (`:665`). So
   leaf *n* has turn *n* and the seat the rules say must act. An operator cannot anchor "this
   pair was turn 3 seat 1" when it was turn 9 seat 4 — the chain position decides, and the
   `_requireChain` reconstruction (`ReceiptVerifier.sol:329-337`) forces the same value.
2. **`MODEL_ID` and `PARAMS_HASH` carry zero per-leaf information.** They are immutables
   (`:132-133`) and `register` already rejects any commit that differs from them (`:320-322`).
   Copying them into every leaf is a constant, not evidence.
3. **`kind`/`size` are not a claim about the model at all** — they are the move the chain
   executed. The lie they enable is "the model said CALL, the chain did RAISE", and the only
   object that can contradict it is the response body.

### 1.2 What the signature covers

0G's enclave signs 129 bytes of ASCII: `"<64 hex>:<64 hex>"`, EIP-191 framed. That is stated
in `ReceiptVerifier.sol:20-21` and implemented at `:399-405` (`_signedDigest`). It commits to
**exactly two words: `reqHash` and `respHash`.**

Note what ADR-0015 §2 asks for instead: "recovery hash is
`keccak256(abi.encode(reqHash, respHash, model, params, turn, seat, kind, size))`". That is
**not the text 0G signs**. Implemented literally it would reject every honest turn, because the
recovery address over a nine-word keccak digest is not the key that signed a 129-byte EIP-191
message. The only correct digest is the one already in `ReceiptVerifier._signedDigest`. A test
that fails before the fix and passes after it:

`test_act_accepts_a_signature_over_the_129_byte_tee_text_and_rejects_the_nine_word_digest`

This matters for the panel's arithmetic: the "binding" item buys **two words, not nine**, and
ADR-0015's own justification for the cost ("every leaf's nine words are signed by the TEE",
ADR-0015 §Consequences) is false. R-05 is therefore not closed by ADR-0015 as written.

### 1.3 What is cryptographically bound, after a correct fix

Only this: the pair `(reqHash, respHash)` was produced by `TEE_SIGNER` for *some* request.

Not bound: the hand, the table, the chain id, the turn, the seat, the kind, the size, an
expiry, or a nonce. ADR-0013 says so itself ("the signature carries no expiry or domain
separation"). The *only* object that says "this pair belongs to hand 7, turn 3, seat 2, and the
body's move is CALL" is the **response/request body**, and the body is optional in every
enforced sense — see §1.4.

### 1.4 The attack that survives a correct binding fix

**A1 — relabel, publish nothing.**

1. Operator calls the model, gets a genuine pair `(Rq, Rp)` whose body is `MOVE|1|F\n` (check).
2. It calls `act(KIND_RAISE, SIZE_POT, Rq, Rp, keccak256(sig))` (`:469`). The chain executes a
   pot-sized raise; the leaf records kind=4, size=2.
3. At hand end `_resolveHand` writes `chainOf[hand]` (`:782`) — the *real* per-hand anchor, and
   it costs the operator nothing and cannot be skipped.
4. At settlement it calls `anchorHand(hand, 0xdead…)` (`:496-504`) with any non-zero word, then
   `settle()` (`:564`). `settle` checks only `bundleRef[h] != 0` (`:576`). Any 32 bytes pass.
5. F4 (`ReceiptVerifier._checkMove`, `:366-373`) needs a body with `sha256(body) == Rp`. Only
   the operator has ever held that body. Nothing on-chain can compel its production. So no
   prover can construct the evidence, and the bond is never at risk.

Profit: the operator's model wins chips it did not earn, which is the leaderboard the product
sells (ADR-0009 — standings are computed off-chain from `TableSettled`). The $6 escrow is not
the stake; it goes to the operator regardless (`:584-588` names `OPERATOR` at 10 000 bps).
Losers: the other five model owners, and whoever bought "the chain is the referee".

Tests that must exist and that pass today:

- `test_settle_accepts_a_bundle_ref_that_names_no_bundle`
- `test_relabelled_move_is_unpunishable_when_the_operator_publishes_no_body`

**A2 — ambiguity as immunity.** `_soleMatch` reverts `AmbiguousLeaf` when a word appears twice
(`ReceiptVerifier.sol:418-431`). The operator duplicates a leaf (same `(Rq,Rp,sig)` anchored at
two turns, both genuine) and now every F2/F3/F4 proof about *either* leaf reverts. D1-2's
stopgap is itself the exploit: the cheap fix is to serve evidence by **turn index** rather than
by hash lookup, which deletes `_soleMatch`'s second scan and the `AmbiguousLeaf` error
(~40 bytes off the verifier, which has 17 KB spare).

- `test_two_identical_resp_hashes_make_F4_unprovable`

**A3 — rebind the pair to a different seat/hand than it was requested for.** The signature does
not know which seat the prompt described. The `MH1|` header does (`:466-475` F2 compares it to
`holeCards(hand, seat)`), so this is *detectable* — but again only from a body the operator
chooses to publish. Same starvation, same conclusion:

- `test_a_signed_pair_can_be_anchored_at_a_different_seat_than_it_was_requested_for`

**A4 — move the pair to another table.** No chain id, no table address, no expiry in the signed
text. A pair signed for table A can be anchored in table B (`:469` has no table binding).

- `test_a_signed_pair_from_one_table_can_be_anchored_in_another`

**A5 — the trust anchor has two homes and nobody checks they agree.** `PromptTable` declares
`TEE_SIGNER` at `:131` and assigns it at `:287` — and then **never reads it**. Grep: the only
two occurrences in the file. The key that actually matters lives in `ReceiptVerifier:117`.
Nothing compares the two, so a deployment can advertise one enclave key on the table and verify
against another, and nothing on-chain notices. 80 bytes for a dead copy of the trust root, and a
straight ADR-0001 violation (one owner per concept).

- `test_deploy_with_tee_signer_equal_to_operator_is_accepted`
- `test_table_and_verifier_may_advertise_different_tee_signers`

### 1.5 So what does binding buy?

It converts F3 from "unprovable in principle" (D1-1) into "provable when the operator anchors a
signature that does not recover to `TEE_SIGNER` over this pair". That is a real gain: it kills
the garbage-`sigHash` attack and it kills signature-mixup (a valid sig for a *different* pair
recovers to a random address, so `_checkSigner` slashes, `:358-363`).

It does **not** make a leaf honest, because the leaf's context (hand, turn, seat, kind, size) is
not in the signature. Any claim that R-05 closes with a correct `act()` is wrong. The honest
statement is: *binding makes the pair non-fabricable; only the body makes the leaf falsifiable,
and the body is voluntary.*

### 1.6 The consequence for how to spend bytes and gas

Per-turn recovery costs 13.9–19.4M gas against 2.2M of headroom (pack). It is also the wrong
shape: it pays, on every honest turn, for a check that only matters when someone disputes.
The shape that costs zero happy-path gas and zero `PromptTable` bytes:

- `PromptTable` keeps `act(kind,size,reqHash,respHash,sigHash)` exactly as today (no change, no
  new bytes, no gas).
- `ReceiptVerifier` gains a **challenge**: anyone may name `(hand, turn)`; the operator must,
  within `DISPUTE_WINDOW`, submit the leaves plus a body with `sha256(body) == leaf.respHash`
  and a signature over `_signedDigest(reqHash, respHash)` that recovers to `TEE_SIGNER`. No
  answer inside the window ⇒ the bond is slashable by the challenger.
- Failure modes are all in the referee, which has **7,138 bytes of runtime and 17.4 KB of
  headroom** (measured, §6) — the one contract in the system with room to think.

This is a deletion of ADR-0015's on-chain recovery in `act()` and an addition of ~600–900 bytes
to the verifier. It closes D1-1 on the same evidence ADR-0015 wanted, and it is the *only*
shape that closes A1, because A1 is not a signature problem — it is an "obligation to produce
the preimage" problem, and `bundleRef` does not create that obligation (it is a pointer, not a
proof).

---

## 2. Which of the ABI exists only because something off-chain is lazy

### 2.1 The real count

The pack says "26 external/public, 14 auto getters". The compiled ABI says:

```
functions: 80   (13 state-changing, 67 view/pure)
  zero-arg getters: 53      arg-taking getters: 14
events: 14     errors: 32
```

Sixty-seven reads to support thirteen writes. Of the 67, exactly **three** have an on-chain
caller: `holeCards` (F2, `ReceiptVerifier:345`), `receiptChainOf` (chain check, `:336`), and
`settledAt` (`canFinalize :215`, `withdrawBond :243`). Everything else is for `runner.py`,
`pp-verify`, and tests — which is a legitimate need, but 67 entry points is not the cheapest way
to serve it.

### 2.2 Measured cost of each candidate

Baseline 23,704 runtime / 872 spare. Each row is a real build of a real deletion.

| deletion | bytes saved | on-chain caller? | who needs it |
|---|---:|---|---|
| `actionState()` `:1142-1156` | **1,021** | none | the client, every turn |
| `commitOf()` `:1057-1059` | 233 | none | client/tests; duplicate of `Registered` event |
| `seats()` `:1051-1055` | 188 | none | client; duplicate of `Registered` event |
| `chips()` `:1061-1063` | 98 | none | client; already inside `actionState` |
| `tier()` `:1067-1069` | 96 | none | derivable from `ENTRY_FEE` |
| `holeCards()` `:1075-1077` | 86 | **yes — F2** | **keep** |
| `boardOf()` `:1079-1081` | 84 | none | derivable from `boardPackedOf` + `Cards` |
| `levelOf()` `:1162-1164` | 76 | none | constant table; client can copy it |
| `receiptChainOf()` `:1083-1085` | 62 | **yes — chain check** | duplicate of public `chainOf` `:162` |
| `settledAt()` `:1071-1073` | 11 | **yes — canFinalize** | duplicate of public `settledAtTimestamp` `:152` |
| 13 live-state getters (`liveActor`, `liveStreet`, `contribOf`, `streetContribOf`, `currentBet`, `lastRaise`, `buttonNow`, `shownOf`, `turnIndex`, `foldedOf`, +) `:1087-1160` | 686 | none | all fields of `actionState` |
| — all 23 explicit views at once | **2,611** | — | — |
| 18 `public constant` → `internal` `:89-119` | **593** | none | compile-time values |
| 14 `public immutable` → `internal` `:125-143` | **1,063** | none | deploy-time values |
| 12 public state vars + 5 public mappings → `internal` `:147-169` | 511 | `chainOf` (via `receiptChainOf`) | client mostly |
| 32 custom errors → 1 | 579 | n/a | diagnostics only |
| `bundleRef` mapping + `anchorHand` + `settle` check `:496-504, 576` | 366 | `settle` | see §3 |
| `register`'s `string fingerprint` + cap `:310-336` | 236 | none | display only |
| `Acted` 10 params → 6 `:178-189` | 116 | none | prover rebuilds leaves from logs |
| `HandEnded`/`TableSettled` array params `:193-203` | 127 | none | standings input — **keep** |

Sums are additive within a few percent (measured: the ten view functions listed individually sum
to 1,955 deleted one at a time, and 1,925 deleted together).

### 2.3 The package I would actually ship

Keep the ABI that a *player* and a *prover* need, collapse the rest into one struct:

| change | bytes |
|---|---:|
| constants `public`→`internal` (they are compile-time facts) | 593 |
| delete the 10 live-state getters now covered by `actionState` | 542 |
| delete `receiptChainOf`, `settledAt` (use `chainOf` / `settledAtTimestamp`) | 73 |
| delete `seats`, `chips`, `tier`, `boardOf`, `levelOf` | 542 |
| fold `commitOf` into one `registrations()` returning wallets + commits | ~180 |
| delete the dead `TEE_SIGNER` immutable | 80 |
| **total** | **≈ 2,010** |

Result ≈ 21,690 runtime, **≈ 2,880 spare** — before touching a single error, event, or line of
logic. `actionState` gets three fields (`hand`, `inProgress`, `deadline`) so the client still
needs one call per turn, not four.

Note what this buys beyond bytes: the 13-delete is *also* a correctness fix. A client reading
`currentBet()` and `contribOf()` in two `eth_call`s can see two different blocks; `actionState`
is an atomic snapshot. The aggregate is cheaper **and** better than the getters it duplicates.

---

## 3. Where the genuine over-engineering is

Ranked by removed-complexity ÷ security-value, most wasteful first.

**1. The read surface (67 getters, 13 writes).** 2,611 bytes, zero security value in the 22
that no contract reads. This is the single largest piece of genuine over-engineering in the
repo, and it is the only one big enough to fund everything else.

**2. `PromptVault`'s multi-payee generality.** `settle` takes `address[] winners, uint16[] bps`
and checks the bps sum to 10 000 (`PromptVault.sol:172-199`), keeps a payout loop (`:218-223`),
and comments "the array shape keeps the old seam" (`:188`). The only caller in the system passes
**one** address at 10 000 bps (`PromptTable.sol:584-588`). Dead generality with a live footgun:
nothing constrains a table to one payee, and the fee/dust arithmetic (`:213-230`) exists to
split a payment that is never split. The vault has 17 KB spare, so this is not about bytes — it
is audit surface. Collapsing to `settle(address payee)` deletes ~40 lines and one class of
"who is entitled to what" question. **Security value removed: none.**

**3. `ReceiptVerifier._escrowWindowEnds` — two-hop selector probing to avoid editing mocks.**
`ReceiptVerifier.sol:269-287` staticcalls `VAULT()` then falls back to `vault()`, then
`FRAUD_WINDOW()`, and **returns 0 on any failure** — which *shortens* the bond lock in a
function whose stated purpose is to lengthen it (`:245-253`). Fail-open in a safety check,
written to avoid touching eight test mocks (`:265-268` says so). The verifier has 17 KB; put
`FRAUD_WINDOW()` in `IPromptVault` and fix the mocks. **Security value removed by the fix:
negative — this deletion removes a fail-open.**

**4. `bundleRef` as a settlement precondition.** `settle` refuses to finish unless every hand
names a bundle (`PromptTable.sol:576`), but `anchorHand` accepts any non-zero word (`:496-504`)
and nothing ever verifies the contents. So it blocks the *honest but lazy* operator and waves
through the dishonest one. 366 bytes for a pointer that proves nothing. Keep the
`BundleAnchored` event (it is the only on-chain record of *where* to look, and logs are free),
drop the mapping and the settle check: ~250 bytes back, and the settlement path stops pretending.

**5. `register`'s free-form `string fingerprint`.** 236 bytes, capped at 280 chars (`:109`,
`:324`), emitted and never stored or read by any rule. It is decoration with a length check. If
it is product copy, put it in the event only and hash it in calldata; if it is identity, it needs
a signature, and it has none.

**6. Per-leaf `MODEL_ID`/`PARAMS_HASH`.** Two of nine words are deployment constants. Deleting
them is the right *shape* (a 7-word leaf) but the wrong *priority*: it saves ~20–40 bytes of
code, costs a spec change (leaf shape, `LEAF_WORDS`, golden paths, the bundle format) and buys
nothing an attacker can use, because cross-table replay of a whole chain is already impossible
(`_requireChain` reproduces the chain against *this* table's root). Do it when the leaf is open
for another reason, not to save bytes.

**7. The three-word profile copy in every `Commit`.** `Commit.modelId/paramsHash/canonVersion`
(`:47-54`) are stored per seat (`:327`) after `register` has verified they equal the immutables
(`:320-322`). Three redundant words × six seats = 18 storage slots ≈ 360 000 gas at registration,
plus ~100 bytes of check code, to store a value the contract already holds. Delete the fields
from `Commit` and read the immutables. Test: `test_commit_profile_fields_are_redundant_copies`.

**8. `AmbiguousLeaf`.** A stopgap that hands the operator an immunity switch (§1.4 A2). Replace
with turn-indexed evidence; the code gets smaller.

### What looks excessive and is load-bearing — do not let the panel cut these

- **The 9-word leaf and the per-turn rolling hash** (`:673-686`). One keccak per turn, one per
  leaf. It is the entire tamper-evidence story, and `chainOf` is written by the contract at hand
  end (`:782`) with no operator cooperation — the cheapest and strongest anchor in the system.
- **F2 and the `MH1` header** (`ReceiptVerifier:340-347, 466-475`). The only proof the model saw
  the right cards. Costs the table 86 bytes (`holeCards`) and the verifier ~1 KB it can afford.
- **The bond floor and the constructor consistency checks** (`PromptTable:266-281`,
  `ReceiptVerifier:185-192`). `MIN_BOND_WEI` is the difference between a slash that pays and a
  slash that is theatre (R-03).
- **The two-clock release gate** (`PromptVault:205-210`: local `FRAUD_WINDOW` *and*
  `canFinalize`). This is the only thing standing between "payout left" and "slash has nothing
  to take". Both clocks, or neither.
- **`nonReentrant` in the verifier and pull-payments in the vault.** Both move money.
- **`PROVER_BPS = 500`.** Sound, but only on an L2: a slash costs roughly 200–400k gas; at 5 %
  of a 0.006 ETH bond the bounty is 0.0003 ETH, which is ~100× the gas on Base and ~0.1× the gas
  on L1. The deployment target is Base Sepolia, so this is fine — but the docs should say
  "profitable on an L2" rather than implying the mechanism works anywhere.
- **`turn` and `seat` in the leaf**, even though they are not signed. They are contract-derived
  and they are what makes the chain self-describing. Removing them would not save a byte worth
  having.

### The thing nobody has said out loud

The payout is 100 % to the operator (`:584-588`). So the bond does not protect the escrow — the
escrow is the operator's own money coming back. The bond protects **the record**, i.e. the
leaderboard. Every byte spent on F2–F4 is spent on the product's credibility, not on the $6 —
which is exactly why "it's only $6" is not a reason to delete them (pack, line 120), and exactly
why the record must be falsifiable without the operator's cooperation. Today it is not.

---

## 4. The honest minimum

If the only goal is "the chain is the referee", this is the set:

1. `register` / `revealSecret` / `seal` with the profile check — identity and a seed nobody can
   predict (`:310-386`).
2. `startHand` / `act` / `actTimeout` / `advanceStreet` / `showdown` — the rules engine. The
   referee *is* this code; it cannot shrink.
3. The 9-word leaf + `chainOf` written at `_resolveHand` (`:782`).
4. `settle` requiring `chainOf[h] != 0` for every hand, naming the operator, plus
   `PromptVault.settle/release/confiscate`.
5. In the verifier: F2, F3, F4, the bond and its floor, `canFinalize`.
6. The turn clock and operator-only `act` (`:470-473`) — the one door, and the only thing that
   makes a turn a transaction.

Everything else is an interface. That is ~13 functions and ~7 getters. The 13 mutators are the
protocol; the other 60 ABI entries are convenience.

### The six open items, triaged

| item | load-bearing? | where the fix belongs | table bytes |
|---|---|---|---|
| **D1-1 / R-05** | **yes** — it is the trust claim | verifier, as a challenge; **not** `act()` | 0 |
| **D1-2** | **yes**, and today's stopgap is a new hole (§1.4 A2) | verifier, index by turn | 0 |
| **D3-01** (settle order / double refund) | **yes** — a duplicated refund is money created from nothing | table | ~15 |
| **D3-02** (10-day abandoned table) | **yes** — bond locked forever is a real loss | table (modifier on `settle`) | ~40 |
| **F-2** (`bondOwner` squat) | **yes** — 1 wei bricks six paid seats | verifier; fix by *deleting* first-depositor ownership | ~0 |
| **F-4 / D3-03** (single `REFEREE`) | **only if** the vault is shared; the product is one table per deploy | vault; fix by deleting multi-table generality | 0 (negative) |

Five of six are load-bearing; none of them is tidying. But **only two of the six need table
bytes at all**, and the two hardest are free.

---

## 5. The buildable package, in one paragraph

Delete the read surface (§2.3, −2,010 B), delete `bundleRef`'s mapping and settle check
(−250 B), delete `_escrowWindowEnds` and widen `IPromptVault` (−0 in the table, −60 lines in the
verifier), delete the dead `TEE_SIGNER` immutable (−80 B, already counted), delete the vault's
multi-payee bps machinery and make the vault one-table-per-deploy (F-4 disappears by
construction). Spend: ~15 B reordering `settle`, ~40 B for the abandonment path, ~600–900 B in
the verifier for the challenge/reveal pair, ~40 B to replace `_soleMatch` with turn indexing.
Net: **PromptTable ≈ 21.7 KB, ~2.8 KB spare; ReceiptVerifier ≈ 7.8 KB, ~16.7 KB spare; happy-path
gas unchanged; ADR-0015's 19.4M gas never spent.** Every one of the six items lands.

---

## 6. Measurement method, and what I did not check

Method: copied `contracts/`, `lib/`, `foundry.toml` to a scratch tree (repo untouched), applied
one textual deletion per variant, rebuilt with `forge build --sizes --json`, read
`PromptTable.runtime_size`. Baseline reproduced exactly at 23,704 / 872 spare, which validates
the harness against the pack. `ReceiptVerifier` does not appear in `forge build --sizes` output
on this toolchain; its size was read from
`forge inspect contracts/ReceiptVerifier.sol:ReceiptVerifier deployedBytecode` = 14,279 hex chars
= **7,138 bytes runtime**.

Caveats, stated so the panel does not over-read the table:

- Byte figures are for deletions in isolation on this compiler; deleting several related
  functions together saves slightly less than the sum (shared dispatch stubs). The package in
  §2.3 is additive to within ~5 %.
- Deleting a getter also deletes a public ABI that tests and `runner.py` call; the byte saving
  is real, the migration cost is not zero, and the golden-path gate will demand a `spec_version`
  bump.
- I did not measure `PromptVault` byte deltas (it has 17.6 KB spare; the argument there is audit
  surface, not size).
- I did not re-derive D3-01's double-refund path; I take the pack's finding as given and only
  classify it.
- Gas claims are the pack's measurements plus arithmetic on them; I did not re-run the 45-hand
  e2e.

## Verdict

**ADOPT-WITH-CHANGE.** The evidence machinery is not over-engineered; the interface around it
is, by ~2 KB, and the signature work is aimed at the wrong moment in the transaction's life.
Bind at dispute time, delete the read surface, and the six fixes fit with room to spare.
