# Seam closed: the request body IS the inference body

**Status:** decided · 2026-12-13 · **partly implemented: the receipt half is proven on chain
(docs/TEEML-VERIFICATION.md, live_tee_proof.py); the canon rewrite in §"Why this is a contract
change" is still to do**
**Blocks:** ADR-0015 (as written), genuine TeeML receipts at play time, D1-1, R-05
**Depends on:** ADR-0013 (the TeeML receipt is the trust root)

## The problem, stated exactly

Three facts, none of them negotiable, that do not currently fit together:

1. **The enclave signs what it receives.** Measured live 2026-12-13 against `glm-5.3-flash`
   pinned to `0x2161583F…348c`: the receipt's `text` is
   `sha256(sorted-compact JSON body) : sha256(response minus x_0g_trace)`, EIP-191 over
   `"<req>:<resp>"`. Both hashes reproduced locally; `REQ MATCH True`, `RESP MATCH True`;
   recovery is the on-chain `teeSigner 0x878d58…6c96`.

2. **The chain anchors `sha256(request bytes)`.** `PromptTable.act` takes `reqHash`, and
   `ReceiptVerifier._requireChain` rebuilds the root from the leaves it is handed, so a leaf's
   `reqHash` must equal `sha256` of some body the prover can present.

3. **F3 derives the signed text from the anchored leaf.**
   `_signedDigest(w[i], respHash)` builds `"<reqHash>:<respHash>"` and recovers against
   `TEE_SIGNER`. If `reqHash` were not the enclave's own request hash, an HONEST turn would
   recover to a random address and **every honest table would look like fraud**.

Conclusion: **`reqHash` must be the enclave's request hash.** There is no third option — the
recovery check is what decides it, not a preference. (Measured: today `reqHash` is
`sha256(MH1|…header… + JSON)`; the enclave's is `sha256(JSON only)`. They differ.)

## The decision

**The canonical request becomes exactly the body sent to the inference provider.**

- `canon.build_request` returns the inference body (sorted-compact JSON, UTF-8, no header) as
  the canonical request, and that is what `reqHash` covers.
- The `MH1|seat|c0c1|` header moves into the body as a field (F2 does not need the binary
  header — it reads `seat`, `hole_cards` and `view_root` from the JSON, which is what
  `pp-verify` already does at line 991: `parse_body(receipt["body"][HEADER_LEN:])`).
- `runner` sends that exact body verbatim to the provider. **Do not re-serialise it.** The
  measured failure mode is a one-byte drift producing a receipt that is valid for a different
  pair — `ReceiptTee.sign_receipt` already hard-fails that case rather than anchoring it.

### Two valid shapes for the provider call

Whatever carries the body, the bytes hashed must be the bytes received.

- **Shape A (preferred while spend is unmetered):** `messages: [{role:"user", content:<body>}]`
  with the body as a plain string. The `messages` envelope is then part of the hashed object,
  which is fine — it is fixed and reproducible — and the enclave sees our JSON untouched.
- **Shape B (`response_format`/JSON mode):** requires byte-identical re-serialisation by the
  provider; upstream format support varies per listing (0G drops unsupported params silently
  and returns 200). Rejected for the game lane; keep for research only.

## Why this is a contract change and not a patch

`docs/archive/CONTRACT-V2-SPEC.md` B.8 fixed the request layout, and `docs/canon-v2.txt` froze the
manifest at the time; canon-v6 (`docs/canon-v6.txt`) now governs (v5,
`docs/canon-v5.txt`, remains in the tree as the deployed historical record). A
different body changes `REQ_HASH` for every turn, the stored view contract, the F2 evidence the
referee parses, and `pp-verify`'s header slicing (line 991 and the `HEADER_LEN` assumption at
859/1499/1561). That is a **new canon version** (`canon_version` is already an immutable passed
at deploy and recorded per table), not an edit to the old one — a deployed table keeps the canon
it was sealed with, which is exactly what that field is for.

## Consequences

- **ADR-0015 must be amended before implementation**, not after. As written it requires `act()`
  to recover the enclave signature over `keccak256(abi.encode(reqHash, respHash, model, params,
  turn, seat, kind, size))` — our own nine-word preimage. The enclave will never sign that: it
  signs `sha256(json):sha256(json)`. Implementing ADR-0015 verbatim would reject **every**
  honest turn, and the failure would appear as "the TEEs are broken", not as a design error.
  The recovery check has to be over `_signedDigest(reqHash, respHash)` — the EIP-191 text the
  enclave actually emits — with `TEE_SIGNER` as the expected signer.
- **D1-1 and R-05 stay open until that amended binding lands.** Today `act()` stores
  `keccak256(sig)`; a hash with no preimage is unfalsifiable, so F3 and R-05 are unproven on
  chain. This is unchanged by today's work and is the next batch's whole content.
- **The mock lane is unaffected** (it signs the text the verifier derives, by design), so the
  fork e2e and all 169 forge tests keep their meaning.
- **`ReceiptTee` stays as shipped:** it refuses a turn with no receipt or a drifted body. With
  this decision the drift cannot happen silently; it surfaces as a clear error at the turn.

## Acceptance criteria for the implementing batch

1. `canon.build_request` emits the inference body as the request; header fields are in the body.
2. `runner` sends `req_bytes` verbatim; a byte-drift test proves the sent body hashes to the
   anchored `reqHash` and to the enclave's `text` prefix.
3. `slash(3, …)` recovers `TEE_SIGNER` over `_signedDigest` for honest turns (positive test) and
   not for a forged one (negative test).
4. `pp-verify` reads F2 fields from the body without a header offset; its `HEADER_LEN` slicing
   is gone, and a bundle from the new canon verifies end to end.
5. A live 3-hand game on Base Sepolia with `--model-lane 0g --tee-mode receipt`, whose
   `pp-verify` SIGNER check passes on receipts 0G produced.
6. ADR-0015 amended and marked accordingly; GP-03/GP-06 spec versions bumped.
