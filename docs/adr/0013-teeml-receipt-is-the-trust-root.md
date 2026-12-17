# ADR-0013 — the TeeML receipt is the trust root

**Status:** accepted, 2026-12-11

## Decision

A turn is proven by the provider enclave's EIP-191 signature over
`"<sha256(request)>:<sha256(response)>"`, recovered against the provider's `teeSigner` from
`InferenceServing.getService`. The operator does not sign the turn; it signs transactions only. The
chain anchors the two hashes into the hand root, and the signature hash is anchored with them so a
prover cannot substitute a signature.

The canonicalisation is fixed and recorded in `docs/TEEML-VERIFICATION.md`: sorted keys, compact
separators, no ASCII escaping; the response hash drops `x_0g_trace`.

## Why

- **It is verifiable today, with no dependency on 0G shipping anything.** Measured live: four calls,
  including multi-turn Unicode and a fixed seed, reproduced both hashes exactly and recovered the
  on-chain signer.
- **Model and sampling parameters are inside the request hash.** The signed hash commits to the
  whole body, so "which model answered" and "with what temperature" are proven transitively. The
  EIP-712 receipt we asked 0G for would be a convenience, not a prerequisite.
- **Direct mode is therefore unnecessary.** The router rewrites requests, but the rewrite is
  deterministic (sorted-compact), so the hash is reproducible from what we sent. That removes a
  per-provider ledger deposit and an `app-sk` wallet session from the operator's path.

## Consequences

- `ReceiptVerifier._checkSigner` must verify 0G's format, not our digest. Until it does, F3 would
  reject every honest turn **and** accept any forged one.
- The signature hash joins the leaf (9 words), which is the only thing that stops a stranger forging
  a slash over a public digest (`audit/PHASE1-REGISTER.md` R-01).
- **Per-listing preflight is mandatory**: 0GM listings are router-sealed, and at least one `glm-5.3`
  listing matched neither hash. A listing that fails the preflight never opens a table.
- The signature carries no expiry or domain separation; in-game the hand anchor binds it, but it is
  not a general-purpose receipt. If 0G adds EIP-712 with expiry, this ADR is superseded by a
  tightening, not a rewrite.
- What remains unproven is stated, not implied: that the request held only that seat's cards is F2's
  job, and it depends on the published body hashing to the signed request.
