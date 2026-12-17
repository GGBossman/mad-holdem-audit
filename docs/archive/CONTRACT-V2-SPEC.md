# CONTRACT V2 SPEC — TeeML receipt verification and the audit fixes

Base: `ae985f9` (contracts identical to audited `7eeaa0d`).
Why now: F3 verifies the wrong message (0G signs `sha256(req):sha256(resp)` as EIP-191), F3 is
forgeable by any stranger, the bond is denominated in token units paid as wei, `withdrawBond` pays
the caller, and the payout window can precede the dispute window. All five were reproduced by
execution. Everything here is provable on chain with what 0G ships today — see
`docs/TEEML-VERIFICATION.md`.

## A. `ReceiptVerifier.sol`

1. **Signature check (F3) verifies 0G's format.** Replace the digest-based recovery with:
   - `bytes text = abi.encodePacked(_hex(leaf.reqHash), ":", _hex(leaf.respHash));`
   - `recover(keccak256("\x19Ethereum Signed Message:\n129", text), v, r, s) == TEE_SIGNER`
   `_hex(bytes32)` writes lowercase ASCII, no `0x`. `digestOf` is deleted (F1 is retired; nothing
   else uses it).
2. **The signature is committed at anchor time.** The leaf becomes 9 words:
   `keccak(reqHash, respHash, MODEL_ID, PARAMS_HASH, turn, seat, kind, size, sigHash)`.
   `act` gains `bytes32 sigHash` (keccak256 of the 65-byte signature). `LEAF_WORDS = 9`, and
   `PromptTable._apply` must build the identical preimage (same order, same types) — assert equality
   with a test that cross-checks a real anchor from both sides.
   *Why:* today any address signs the public digest and slashes an honest table (`AUD1-1`). With
   `sigHash` anchored, the prover cannot substitute a signature, and F3's evidence must match what
   the operator committed.
3. **Bond ownership.** `address public bondOwner;` set on the first `depositBond` (revert
   `AlreadyOwned` on a second owner). `withdrawBond` pays `bondOwner` and reverts `NotOwner`
   otherwise. *Why:* `withdrawBond` currently pays `msg.sender` — a stranger takes the bond.
4. **Bond is ETH-denominated.** `constructor(address table, address treasury, address teeSigner,
   uint256 requiredBondWei, uint64 disputeWindow)`, and `tableBondOf` returns the balance. The table
   compares against its own `REQUIRED_BOND_WEI`; the verifier no longer decides the size.
5. **`canFinalize(address table) view returns (bool)`** — true when `settledAt != 0`,
   `!slashed`, and `now > settledAt + DISPUTE_WINDOW`. The vault calls this before releasing. *Why:*
   `FRAUD_WINDOW` and `DISPUTE_WINDOW` are independent immutables today, so a payout can be released
   before a proven fraud can confiscate it (`AUD4 F-3`).
6. Keep: whole-bond forfeit (5% prover / 95% `penalties[TREASURY]`), `onFraud` low-level call, F2 and
   F4 unchanged.

## B. `PromptTable.sol`

7. **`REQUIRED_BOND_WEI`** is a constructor argument (not `ENTRY_FEE * SEATS`). `seal` requires
   `IReceiptReferee(REFEREE).tableBondOf(address(this)) >= REQUIRED_BOND_WEI`, else `ErrUnderBonded`.
   Deploy value: `ENTRY_FEE * SEATS` converted at the deploy-time ETH price, rounded up, with a
   documented floor.
8. **`act(uint8 kind, uint8 size, bytes32 reqHash, bytes32 respHash, bytes32 sigHash)`** — the
   signature hash joins the leaf (see A.2).
9. **`bundleRef[uint16 hand]`** — `bytes32`, set from a new `act`-adjacent call or at hand end from
   the operator (`anchorHand(uint16 hand, bytes32 bundleRef)`), emitted in `HandEnded`.
   `settle()` requires `chainOf[h] != 0 && bundleRef[h] != 0` for every hand. *Why:* "the bundle was
   never published" currently has no on-chain referent (`AUD4 F-4`).
10. **Escape must not brick settlement.** `settle()` reads `IPromptVault(VAULT).state(address(this))`;
    when the escrow is `Escaped`, skip `VAULT.settle`, still set `settledAt`, emit
    `SettledWithoutPayout(hands)`. *Why:* today an `escape` during play makes `settle` revert
    forever and locks the bond (`AUD6-2`).
11. **Orphan pot layer.** In `_resolveHand`, a layer whose contributors have all folded is paid to
    the highest live seat before the next layer is computed, or merged into the next layer; chips
    must always conserve. *Why:* a short all-in survivor currently loses the folded layer
    (`AUD-2 F1`: 220 pot paid 180, `Σ chips` 14,960).
12. **Signer list (defer if time-boxed).** `TEE_SIGNERS[4]` + `MODEL_IDS[4]` set at deploy, leaf gains
    `uint8 providerIdx`. Enables a verifiable failover instead of a dead table. If not built, document
    that a provider rotation ends the table.

## C. `PromptVault.sol`

13. Constructor gains the referee address; `release` requires
    `IReceiptVerifier(referee).canFinalize(table)` **and** `now >= settledAt + FRAUD_WINDOW`.
14. `state(address)` view returning `Open | Settled | Released | Confiscated | Escaped` for the
    table's settlement check (B.10).
15. No other change — the vault survived its lane clean (56 tests, 128,000 invariant calls).

## D. `pp-verify`

16. Check **all** `public_state` fields, not three: `pot`, `to_call`, `chips`, `contrib`, `folded`,
    `street`, `level`, `ante`, `bb` in addition to board/button/hand. *Why:* `pot = 99_999` currently
    verifies (`AUD5-2`).
17. Verify the EIP-191 receipt against `TEE_SIGNER()` and require `keccak(sig) == leaf.sigHash`.
18. Compare `body.model` / `body.params` against the anchored `MODEL_ID` / `PARAMS_HASH`.
19. Compare the verified hand set to `handCount()`; a missing hand is a `CHAIN` finding.
20. `SIGNER` must not report PASS on zero items — a hand with no signed turn is a finding.

## E. Deploy path

21. **Listing preflight** before any table opens: one call through the game's exact path, both hash
    checks and the signer check. Fail → refuse the table. Record the result in `last_run.json`.
22. The e2e funds the bond in wei at the constructed size and asserts `tableBondOf == REQUIRED_BOND_WEI`.

## Acceptance — paste output for each

1. `forge test` — all green; report the count.
2. `ci/gate.py --report` — `GATE PASSED`.
3. `e2e/run_e2e.py --hands 3 --fraud-hand 2` — preflight PASS, `pp-verify` verdict, gas line.
4. A 45-hand run — gas line and verdict.
5. The new regression tests, named: `test_BUG_F3_forgedSignatureCannotSlash` (must now revert
   `BadRecord`/`NoViolation`), `test_bond_pays_owner_only`, `test_bond_is_eth_denominated`,
   `test_release_waits_for_dispute_window`, `test_settle_requires_bundle_ref`,
   `test_escape_does_not_brick_settle`, `test_orphan_layer_is_paid`, and a 9-word-leaf parity test
   between `PromptTable._apply` and `ReceiptVerifier._requireChain`.

## Rules

- The leaf is the contract between the two files: change `LEAF_WORDS` in one and the parity test must
  fail until the other matches.
- Do not weaken a test to pass. Delete only tests whose subject no longer exists, and list them.
- Leave the tree uncommitted for review.

## F. Player-visible state, publication and abuse (decided 2026-12-12)

23. **`public_state` must carry what a real player sees.** Add to `PromptTable`: `streetContrib[6]`
    (reset when the street changes), the current aggressor seat, the raise count this street, and a
    per-seat `canRaise` flag honouring the short-all-in no-reopen rule. Expose them in one view
    (`actionState()`). `canon.build_request` puts them in `public_state`, which is a **`canonVersion`
    bump**. *Why:* without per-street contributions and the aggressor, no prompt can express "as the
    preflop aggressor", "facing a 3-bet" or "after the flop checks through" — six of the ten personas
    collapse into three behaviours, and the product becomes a style dial instead of a skill dial.
24. **Bodies publish at settlement, not at `HandEnded`.** The runner holds bundles locally and
    publishes them when `settle()` lands; the per-hand `bundleRef` anchor is unchanged. *Why:* the
    request body contains the prompt verbatim, so publishing per hand makes every prompt public from
    hand 1 — copying the winner would cost one hand. The dispute path still discloses on challenge.
25. **`register` caps `fingerprint` at 280 bytes** (`ErrFingerprintLength`). *Why:* it is currently an
    uncapped, unfiltered string written on chain and emitted in `Registered`, and no off-chain rule
    can protect a field the contract accepts any length of.

23a. **Shipped as the v2 manifest.** `docs/canon-v2.txt` (`mad-holdem/canon/v2`) adds exactly
    `public_state.raise_count`, `public_state.street_contrib[6]`, `seats[].can_raise` and
    `seats[].street_contrib`. The header stays 142 bytes. `canonicalizer_version` moves with the
    file, so a v1 body does not verify against a v2 table. `actionState()` is the view the runner
    reads these from; the contract decides `canRaise`, the prompt only sees it.

## G. Standings (indexer, no contract change)

26. Rank by the **95% lower bound** of bb/100 and print `n` beside every name. Per-table SD is
    ~160 bb/100, so ±20 needs ~250 tables; a leaderboard of point estimates is a coin flip with a
    name on it. Labels: <20 tables "provisional", 50+ "ranked".
