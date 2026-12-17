# ADR-0015 — Signature binding at anchor time, not at proof time

**Status:** SUPERSEDED by ADR-0017 (2026-12-13). Act-time signature checks measured 30–42k gas per turn (14–19M per table) and do not fit the 86.9M ceiling; D1-1 is an accepted, documented limit. Do not implement this ADR.
**Decision:** `act()` accepts the full TEE signature and verifies recovery on-chain. Closes D1-1 and R-05.

> ⚠️ **The body of this ADR cannot be implemented as written.** Point 2 below requires the
> enclave to sign our nine-word leaf preimage. Measured live 2026-12-13: 0G's enclave signs
> `EIP-191("<sha256(canonical JSON request)>:<sha256(response)>")` — it never sees our nine
> words. Implementing point 2 verbatim rejects every honest turn and would look like "the TEEs
> are broken". Read `docs/SEAM-REQUEST-IS-THE-INFERENCE-BODY.md` and the amendment below first.

## Context

**D1-1 (High, delta audit):** `act()` accepts only `keccak256(sig)`, a fingerprint of the signature. An operator can anchor a garbage hash (e.g., `keccak256("x")`), making F3 (`slash(3,...)` — "that signature isn't the TEE's") permanently unprovable. The only way to prove a signature matches the hash is to produce the signature itself, and a random hash has no preimage.

**R-05 (High, Phase 1 register, still open):** A table can anchor hashes of moves that never happened (`reqHash = respHash = keccak256("never sent")`). Every slash class needs evidence reproducing a leaf the chain holds, and a leaf whose hash was chosen has no preimage in reality. Punishment is off-chain only.

**Root cause:** The anchor binds nothing to the TEE. `sigHash` is a bare word with no load-bearing meaning.

**Current state:** The TEEML (TEE running the model) is independent of the operator. The operator cannot forge the TEE's signature or its key. This independence is a hard requirement and is verified by deployment.

## Decision

1. **Change `act()` signature:** Accept `bytes calldata sig` (the full 65-byte EIP-191 signature) instead of only `bytes32 sigHash`.

2. **On-chain verification:** `act()` recovers the signer from the signature and requires it to equal `TEE_SIGNER`. The recovery hash is `keccak256(abi.encode(reqHash, respHash, model, params, turn, seat, kind, size))` (the nine-word leaf preimage, excluding `sigHash` itself).

3. **Consequence for `slash()`:** The slash proofs now have load-bearing signatures:
   - F3 (`slash(3,...)`) checks `keccak256(sig) == w[i+8]` as before, but now `w[i+8]` is a hash the operator cannot fake.
   - F4 is unchanged (relabelled moves).
   - F2 is unchanged (foreign data).

4. **Storage:** Keep `sigHash` in the nine-word leaf (no change to the leaf shape or the chain), but it is now proven to match the `sig` sent at anchor time.

5. **Calldata cost:** Full signatures cost ~100 gas per move in calldata (65 bytes @ ~16 gas/byte). Recovery costs ~3,000 gas. Total cost per move increases from ~80 gas (hashing a hash) to ~180 gas. For a 400-turn game: ~40k additional gas, acceptable within the 86M gas ceiling.

## Consequences

- **This ADR proposed to close D1-1; it did not.** It was superseded before implementation and no
  anchor-time recovery exists on chain. D1-1 is an **ACCEPTED**, documented limit — see ADR-0017
  and `audit/FINDINGS.tsv`.

- **This ADR proposed to close R-05 if TEE independence held; it did not.** It was superseded
  before implementation; R-05 is **ACCEPTED** under the same measured gas limit, recorded in
  ADR-0017, ADR-0020 and `audit/FINDINGS.tsv`.

- **Trade-off:** Calldata cost increases ~2.3x for the move-recording path. This would have been the price of the two Highs this ADR proposed to close.

- **Trust model is now explicit.** The fix assumes the TEEML is genuinely independent. If it is not (operator controls both keys), the binding proves only consistency, not honesty. That assumption must be verified at deployment and stated in operational docs.

- **Thin-leaf design becomes possible.** Once every leaf is proven to come from the TEE, some redundancy (model/params per-leaf, derivable turn/seat) can be safely removed in a later batch. This ADR does not remove them, but it unblocks that future work.

## Related findings

- **D3-01 / D3-02:** Game-end logic (stuck bond). Unrelated; fixed separately.
- **F-2 / F-4 / D3-03:** Mechanical findings. Unrelated; fixed separately.
- **F-1 / F-3:** Bond window and floor. Unrelated; fixed in prior batch.

## Implementation scope

1. **Contracts:** `PromptTable.act()`, `ReceiptVerifier` (no change to slash logic, only to meaning of sigHash).
2. **Runner:** `runner.py` sends full signature instead of only hash.
3. **E2E:** Plumb signature through the test harness.
4. **Tests:** Existing tests pass; new tests verify recovery on bad/missing signatures.
5. **Docs:** Update CONTRACT-V2-SPEC to reflect the new anchor-time guarantee.

## Acceptance criteria

- All tests pass.
- 45-hand e2e measures final gas and shows the increase is acceptable.
- CONTRACT-V2-SPEC updated with the new binding guarantee.
- TEEML independence assumption documented in PRODUCTION-PLAN.

---

## Amendment (2026-12-13) — what the enclave actually signs

Point 2 above says recovery is over `keccak256(abi.encode(reqHash, respHash, model, params,
turn, seat, kind, size))`. **That preimage is ours, not 0G's.** Measured live the same day, a
pinned `glm-5.3-flash` call returns a `ZG-Res-Key` whose receipt signs

    EIP-191("<sha256(canonical-JSON request)>:<sha256(response minus x_0g_trace)>")

and recovers to the on-chain `teeSigner`. The enclave never sees the nine-word leaf, so it can
never sign it. Taken literally, point 2 would make every honest move fail recovery.

**Revised decision.** `act()` still takes the full 65-byte signature and still verifies recovery
on chain, but the digest is the one the enclave produces:

    expected signer:  TEE_SIGNER
    digest:           keccak256("\x19Ethereum Signed Message:\n129" ++
                                "<hex(reqHash)>:<hex(respHash)>")
    where reqHash is sha256(the inference body the enclave received)

This is `ReceiptVerifier._signedDigest`, which the contract already implements for F3 — so the
on-chain check and the proof-side check can be the same function, and the prover's evidence and
the anchor's guarantee agree by construction instead of by convention.

`reqHash` therefore has to be the enclave's request hash, which forces the request-body decision
in `docs/SEAM-REQUEST-IS-THE-INFERENCE-BODY.md` (the canonical request becomes the inference
body; the seat/card header moves into the JSON; a new canon version, not an edit).

Everything else in this ADR stands: full signature at anchor time, `sigHash` retained in the
nine-word leaf, on-chain recovery, the calldata and gas trade-off, and the TEEML-independence
assumption. Acceptance criteria gain one item: a positive recovery test over
`_signedDigest` using a receipt produced by the live enclave, not a local signer.
