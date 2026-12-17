# DELTA-1 — lens 1: the signature scheme and the leaf preimage

Worktree: `d1` (git worktree of mad-holdem, detached at `96984f6`)
Delta under review: `7eeaa0d..96984f6`, only the changed lines of
`contracts/ReceiptVerifier.sol` and `contracts/PromptTable.sol`.
Docs read first: `docs/CONTRACT-V2-SPEC.md` §A–B, `audit/PHASE1-SCOPE.md` §3,
`docs/adr/0004-chain-is-the-referee.md`, `docs/adr/0011-per-hand-anchor.md`.

Command (see §4 for why `FOUNDRY_TEST` is needed):

```
FOUNDRY_TEST=tests forge test --match-path 'tests/audit/delta1/*'
```

Result: **15 passed, 2 failed.** The two failures are the two `test_BUG_` findings; every other
test asserts a blocked attack and passes. The project's own suite is untouched and green in this
worktree (`forge test`, 10 suites: **145 passed, 0 failed**).

---

## 1. Findings

| ID | Sev | file:line | Mechanism | Value at risk | Test |
|---|---|---|---|---|---|
| D1-1 | **High** | `contracts/PromptTable.sol:456-462` (`act`), `:660-672` (leaf); `contracts/ReceiptVerifier.sol:325-326` (`_checkSigner`) | `sigHash` is anchored unvalidated. `_checkSigner` requires `keccak256(sig) == sigHash` *before* it requires `sig` to be a signature, so an operator that anchors `keccak256` of a non-colliding non-signature (e.g. one byte) makes F3 **permanently unprovable**. The record is then not bound to the TEE at all, and F2/F4 degrade to self-consistency checks on text the same operator wrote. | The table bond in ETH (`REQUIRED_BOND_WEI`; **0.006 ETH** in the shipped deploy, `e2e/run_e2e.py:299`) and the escrow it underwrites (**6,000,000 token units = $6** at the default `--entry-fee-usd 1.0`, `e2e/run_e2e.py:286`). `settle()` still pays because D1-1 leaves `chainOf` and `bundleRef` intact. | `test_BUG_unanchoredSigHashMakesF3Inert` (fails: reverted `BadSig` `0x05312688`, bond still 1 ETH) |
| D1-2 | **Medium** | `contracts/ReceiptVerifier.sol:323-329` (`_checkSigner`), `:335-343` (`_checkMove`) | The leaf a body identifies is chosen by `respHash` alone and the loop **returns at the first match**. Two leaves in one hand can share a `respHash` (the table accepts any hash pair, and the signed text carries no hand/turn/seat, so one genuine receipt can be anchored twice). The second leaf's borrowed signature and relabelled `kind/size` are never examined: both class 3 and class 4 revert `NoViolation` on the honest first leaf. Survives the obvious D1-1 fix. | The bond (a provable F3/F4 fraud becomes unprovable) and, with it, the escrow: the payout is only withheld by a slash, and `canFinalize` reads `slashed`, not `pp-verify`. Reachability: the TEE must emit a byte-identical response twice in one hand (the runner appends a free-form `note`, so identical bodies are possible, not guaranteed; the operator authors the prompts and can push for terse, repeatable answers). | `test_BUG_duplicateResponseHashHidesTheSecondLeaf` (fails: both slashes reverted `NoViolation` `0x162e2108`, bond still 1 ETH) |

One root cause per row. D1-1 is the same root cause as register row **R-05** ("a table can settle on
fabricated hashes; all three slash classes revert") — this delta does **not** close R-05; it closes
the opposite direction (a stranger slashing an honest table, R-01). D1-2 is independent of D1-1:
validating `sigHash` at anchor time would fix D1-1's F3 half and still leave F4's masking intact,
because F4 never looks at the signature.

### D1-1 — the anchored `sigHash` is a commitment to nothing

`act` takes `bytes32 sigHash` and folds it into the leaf without a single check:

```solidity
// contracts/PromptTable.sol:660-672
bytes32 leaf = keccak256(abi.encode(reqHash, respHash, MODEL_ID, PARAMS_HASH,
                                    _h.turn, seat, recordedKind, recordedSize, sigHash));
```

and the court's first act is a hash comparison, not a recovery:

```solidity
// contracts/ReceiptVerifier.sol:323-327
for (uint256 i = 0; i < w.length; i += LEAF_WORDS) {
    if (w[i + 1] != respHash) continue;
    if (keccak256(sig) != w[i + 8]) revert BadRecord();
    if (_recover(_signedDigest(w[i], respHash), sig) == TEE_SIGNER) revert NoViolation();
```

The two checks are ordered so that the hash gate runs first, and `_recover` (`:445-461`) reverts
`BadSig` for anything that is not a 65-byte low-s signature. Therefore:

1. The operator wants to play a move the model did not emit. It writes the response body itself
   (bodies are published by the operator at settlement, spec F.24) and a MOVE prefix that agrees
   with the move it wants — F4 is a comparison between two things the operator wrote.
2. It anchors `sigHash = keccak256("x")`. There is exactly one preimage (`0x78`), it is one byte,
   so `_recover` always reverts `BadSig`. No other 65-byte string hashes to it.
3. F3 can never fire. F2 can never fire either: the request body is also the operator's text, and
   F2 only compares its header to `holeCards`, which is public and derivable from the seed.
4. `settle()` is satisfied (`chainOf[h] != 0`, `bundleRef[h] != 0`), the vault pays after the
   dispute window, and `canFinalize` stays true because `slashed` is false.

The contract header claims the opposite ("the enclave saw this request and produced this response —
that is the whole proof", `ReceiptVerifier.sol:23-24`) and `act`'s comment claims the anchor is what
makes F3 unforgeable (`PromptTable.sol:452-454`). What the delta actually built is: *if the operator
volunteers a signature, it cannot be a substitute*. Whether the record is TEE-signed at all is the
operator's choice, and the choice that pays is "no".

**Replay.** `test_BUG_unanchoredSigHashMakesF3Inert` builds one leaf whose body and move agree
(`MOVE|1|F` / kind 1 / size 15) and whose `sigHash = keccak256("x")`, sets the mock table's chain to
that leaf, and calls `slash(3, …)` with `sig = "x"`. It reverts `BadSig` (`0x05312688`); the bond is
untouched. The test asserts the invariant (`bond == 0`) and fails, which is the finding.

### D1-2 — "the leaf the body identifies" is ambiguous when two leaves share a `respHash`

```solidity
// ReceiptVerifier.sol:335-343  (class 4)
for (uint256 i = 0; i < w.length; i += LEAF_WORDS) {
    if (w[i + 1] != respHash) continue;
    (uint8 kind, uint8 size) = _parseMove(body);
    if (kind == uint8(uint256(w[i + 6])) && size == uint8(uint256(w[i + 7]))) revert NoViolation();
    return;
}
```

`respHash = sha256(body)` is the only selector, and the first matching leaf decides the case. Two
leaves of one hand may carry the same `respHash`:

- the table anchors whatever pair `act` is given (`PromptTable.sol:456-462`) — no uniqueness rule;
- the signed text is `"<reqHash>:<respHash>"` with no hand, turn, seat or table in it (`:370-376`),
  so one genuine TEE receipt over `(req1, X)` is also a syntactically valid "receipt" to anchor
  next to `(req2, X)`, and `keccak(sig)` is the same word.

Turn 1 is then honest (body `X`, recorded `kind/size` = the body's prefix) and turn 2 is not (same
body, recorded `kind=4 size=3`, `sigHash` borrowed from turn 1). Class 4 against the published body
finds turn 1 and returns `NoViolation`; class 3 finds turn 1, its `sigHash` matches, its recovery is
the TEE, `NoViolation`. The turn-2 fraud is unprovable and `_forfeit` is never reached.

`test_BUG_duplicateResponseHashHidesTheSecondLeaf` does exactly this and both slashes revert
`NoViolation` (`0x162e2108`). Note that `pp-verify` does **not** share the defect — it keys receipts
by `(hand, turn)` (`pp-verify:1643-1681`), so it reports the forgery as a `SIGNER` failure. That is
reputation only: no money moves on a `pp-verify` verdict, and the operator's payout is gated by
`canFinalize`, which never reads it.

---

## 2. Blocked attacks (each PASSES, with the named error that stops it)

| # | Attack | Test | Caught by |
|---|---|---|---|
| 1 | A stranger signs the public 129-byte text with a throwaway key and calls `slash(3)` against an honest table (R-01 / retired F3) | `test_01_strangerCannotSlashAnHonestTable` | `BadRecord` — `keccak256(forged) != leaf.sigHash`; bond, `slashed`, `fraudCalls` and the prover's balance all unchanged |
| 2 | The EIP-191 text diverges between the contract and the Python verifier (case, `0x`, separator, length) | `test_02_signedTextIsByteIdenticalToThePythonVerifier` | none needed: a digest produced by `pp-verify.signer_digest` (`pp-verify:602-615`, via `tests/audit/delta1/gen_vectors.py`) is signed with `vm.sign` and the contract accepts it as the TEE's → same 158 bytes. `NoViolation` |
| 2b | Same, against a third implementation | `test_03_alloySignedReceiptIsAccepted` | `cast wallet sign` over the same 129-byte text; contract recovers the TEE key. `NoViolation` |
| 2c | A text that differs by **case alone** is treated as the receipt | `test_04_oneByteDivergenceInTheTextIsNotTheReceipt` | the uppercase variant signs a different digest, recovery ≠ `TEE_SIGNER` → the slash lands (bond 0). Format is pinned, not "roughly the hashes" |
| 3a | Malleable twin `(r, N−s, 55−v)` presented for the anchored `sigHash` | `test_05_highSIsRejected` | `BadSig` — `s > SECP256K1N_HALF` (`ReceiptVerifier.sol:457`) |
| 3b | `v` outside `{27,28}` (29, and 2 which the `< 27` branch rewrites to 29) | `test_06_vOutside27And28IsRejected` | `BadSig` (`:455-456`) |
| 3c | 64-byte and empty signatures | `test_07_shortAndEmptySignaturesAreRejected` | `BadSig` — length gate (`:446`) |
| 3d | `v` of 0/1 — documented normalisation, must not be a hole | `test_08_vOfZeroIsNormalisedNotRejected` | accepted and normalised (`:455`); `NoViolation` for the TEE's receipt. Content is bound by the digest, `v` carries nothing |
| 3e | A "signature from a contract account" / `TEE_SIGNER` with code | `test_09_contractTeeSignerCannotBeSatisfied` | `ecrecover` never returns an address with code, so such a deployment is dead but not stranger-exploitable. **Precondition on the deployer**, not a finding |
| 4 | A valid signature over turn A presented with a leaf for turn B (different `respHash`) | `test_10_signatureOverTurnACannotBeAnchoredToTurnB` | `BadRecord` — the `sigHash` word of leaf B is `keccak(sigB)`, not `keccak(sigA)` |
| 5a | A timeout leaf (kind 5 / size 15 / zero hashes / zero `sigHash`) presented as a played turn | `test_11_aTimeoutLeafCannotBecomeAPlayedTurn` | `BadBody` (class 4, no `respHash` match) and `NoViolation` (class 3, no signature). `sha256(body) == 0` is the only way in |
| 5b | A played turn relabelled as a timeout to dodge the MOVE comparison | `test_12_playedTurnRelabelledAsTimeoutStillSlashes` | F4 compares the body's `MOVE\|4\|3` prefix to the leaf's `(5,15)` and the relabel is itself the violation (bond → 0) |
| 6 | `_apply` and `_requireChain` disagree on the preimage (order, or `uint16` vs `uint8` zero-padding) | `test_13_leafParityBetweenTheRealTableAndTheRealVerifier` | none needed: a real `PromptTable` deals hand 1 and anchors six turns through `act`; the nine words are rebuilt from `(reqHash, respHash, MODEL_ID, PARAMS_HASH, uint16 turn, uint8 seat, uint8 kind, uint8 size, sigHash)` and `assertEq(_chain(words), t.receiptChainOf(1))` holds; the production verifier then reaches the class check (`NoViolation`), not `BadRecord` |
| 6b | The `uint8`/`uint16` width is not load-bearing (dirty high bits in the turn word) | `test_14_dirtyHighBitsInTheTurnWordBreakTheRoot` | `BadRecord` — `abi.encode` pads to 32 bytes, so a word with bit 64 set is a different leaf |
| 6c | A leaf's `seat` relabelled | `test_15_relabelledSeatIsADifferentRecord` | `BadRecord` — `seat` is word 5 of the chain-bound preimage |

**Verified in the source, not by test:** `abi.encode` of `uint16`/`uint8` and of `bytes32` are both
one zero-padded 32-byte word, so `_leafHash`'s all-`bytes32` `abi.encode` is byte-identical to
`_apply`'s mixed-width one for canonical values; the Python side (`pp-verify:584-595`,
`tools/gen_verify_fixture.py:590-594`, `runner.py:388-394`) declares the same widths and
`_int_word` rejects values that do not fit them. `canon.py` builds no signature digest
(`canon.py:1016-1023` are the sha256 hash helpers only); the two digest builders that matter are
`runner.py:268-269` and `pp-verify:612-615`, and both use `bytes.hex()` — lowercase, 64 chars,
no `0x`, colon-joined.

---

## 3. Full test output

```
$ FOUNDRY_TEST=tests forge test --match-path 'tests/audit/delta1/*'
Compiling 30 files with Solc 0.8.34
Solc 0.8.34 finished in 19.04s
Compiler run successful!

Ran 17 tests for tests/audit/delta1/Delta1.t.sol:Delta1Test
[PASS] test_01_strangerCannotSlashAnHonestTable() (gas: 1968840)
[PASS] test_02_signedTextIsByteIdenticalToThePythonVerifier() (gas: 1788894)
[PASS] test_03_alloySignedReceiptIsAccepted() (gas: 1836950)
[PASS] test_04_oneByteDivergenceInTheTextIsNotTheReceipt() (gas: 1985484)
[PASS] test_05_highSIsRejected() (gas: 1831983)
[PASS] test_06_vOutside27And28IsRejected() (gas: 3559314)
[PASS] test_07_shortAndEmptySignaturesAreRejected() (gas: 3573856)
[PASS] test_08_vOfZeroIsNormalisedNotRejected() (gas: 1834681)
[PASS] test_09_contractTeeSignerCannotBeSatisfied() (gas: 1997892)
[PASS] test_10_signatureOverTurnACannotBeAnchoredToTurnB() (gas: 1959234)
[PASS] test_11_aTimeoutLeafCannotBecomeAPlayedTurn() (gas: 1822537)
[PASS] test_12_playedTurnRelabelledAsTimeoutStillSlashes() (gas: 1864129)
[PASS] test_13_leafParityBetweenTheRealTableAndTheRealVerifier() (gas: 8618478)
[PASS] test_14_dirtyHighBitsInTheTurnWordBreakTheRoot() (gas: 1912908)
[PASS] test_15_relabelledSeatIsADifferentRecord() (gas: 1910395)
[FAIL: the second leaf's relabelled move and borrowed signature must be provable: 1000000000000000000 != 0] test_BUG_duplicateResponseHashHidesTheSecondLeaf() (gas: 1916397)
[FAIL: F3 must be provable for a leaf whose sigHash is not a signature: otherwise the anchor proves nothing: 1000000000000000000 != 0] test_BUG_unanchoredSigHashMakesF3Inert() (gas: 1805379)
Suite result: FAILED. 15 passed; 2 failed; 0 skipped; finished in 20.66ms (103.70ms CPU time)

Ran 1 test suite in 26.67ms (20.66ms CPU time): 15 tests passed, 2 failed, 0 skipped (17 total tests)

Failing tests:
Encountered 2 failing tests in tests/audit/delta1/Delta1.t.sol:Delta1Test
[FAIL: the second leaf's relabelled move and borrowed signature must be provable: 1000000000000000000 != 0] test_BUG_duplicateResponseHashHidesTheSecondLeaf() (gas: 1916397)
[FAIL: F3 must be provable for a leaf whose sigHash is not a signature: otherwise the anchor proves nothing: 1000000000000000000 != 0] test_BUG_unanchoredSigHashMakesF3Inert() (gas: 1805379)

Encountered a total of 2 failing tests, 15 tests succeeded
```

The revert payloads printed by the two findings (`-vv`):

```
$ FOUNDRY_TEST=tests forge test --match-path 'tests/audit/delta1/*' --match-test test_BUG -vv
[FAIL: … 1000000000000000000 != 0] test_BUG_duplicateResponseHashHidesTheSecondLeaf()
Logs:
  0x162e2108   <-- NoViolation() from class 4
  0x162e2108   <-- NoViolation() from class 3
[FAIL: … 1000000000000000000 != 0] test_BUG_unanchoredSigHashMakesF3Inert()
Logs:
  0x05312688   <-- BadSig()
```

---

## 4. Why the command carries `FOUNDRY_TEST=tests`

`foundry.toml` pins `test = "tests/contracts"`, so a file under `tests/audit/` is not in the test
tree and `forge test --match-path 'tests/audit/delta1/*'` prints `No tests found in project!`.
Changing `foundry.toml` is a tracked-file edit under standing rule 1, so the run overrides the test
root by environment instead. It compiles `tests/` (i.e. `tests/contracts` + `tests/audit`) and the
match path selects only this lens. Without the override the project's own suite is unchanged:
`forge test` → **10 suites, 145 passed, 0 failed**.

---

## 5. Unproven hypotheses (not findings)

1. **The signed text carries no domain separation.** `"<reqHash>:<respHash>"` names no hand, turn,
   seat or table, and `ReceiptVerifier._turnOf` (`:360-362`) is now dead code — the v1 digest had
   all three. Consequence: a genuine receipt can be re-anchored at another turn (or table) with the
   same hash pair. I did not raise it separately because it needs D1-2's duplicate `respHash` to be
   unprovable and because `pp-verify`'s `HEADER`/`STATE` replay catches the body (`pp-verify:1524`,
   `:1097-1112`). `docs/TEEML-VERIFICATION.md` already records "the signed text carries [no domain
   separation]". Whether the state comparison is complete enough to always catch it is lane 5's
   question, and I have not demonstrated a body whose `public_state` reproduces at the wrong turn.
2. **`_checkSigner` reverts `NoViolation` when no leaf's `respHash` matches (`:329`), where
   `_checkView`/`_checkMove` revert `BadBody`.** Cosmetic asymmetry in what the caller learns; no
   money and no state change. Not a finding.
3. **Deploy-time `TEE_SIGNER` is unvalidated** (any non-zero address, including one with code:
   `:181`). Demonstrated dead-but-not-exploitable in `test_09`. Whether a rotation mid-table is a
   live operational risk is ADR-0011's stated assumption, not something a contract test can decide.
4. **`act` has no rule that `(reqHash, respHash)` appears at most once per hand.** That is the
   precondition D1-2 turns into a fraud; enforcing it would also close the replay in (1). I have
   not priced how often a production model repeats a full response body, so D1-2's reachability is
   stated as "possible, not guaranteed" rather than measured.
