# ADR-0015 Implementation Plan

**Status:** Accepted, not yet implemented
**Decision:** Implement signature binding at anchor time
**Author:** Kiro (design), Stephen (approval 2026-12-13)

## Overview

ADR-0015 closes D1-1 (High) and R-05 (High) by having `act()` accept and verify the full TEE signature on-chain, rather than only storing its hash. This requires a seam change touching the contract, the runner, tests, and the e2e.

## Implementation phases

### Phase 2.1 — Contract foundation (1-2 days)

**Changes to `PromptTable.act()`:**

1. Add error: `ErrBadSignature` (signature verification failure)
2. Add constants: `SECP256K1N_HALF` (curve order / 2 for canonical s)
3. Add helpers: `_signedDigest(reqHash, respHash)`, `_hex(bytes32)`, `_hexChar(bytes1)`, `_recover(digest, sig)`
4. Change signature: `act(uint8, uint8, bytes32, bytes32, bytes32 sigHash)` → `act(uint8, uint8, bytes32, bytes32, bytes sig)`
5. Inside `act()`: verify recovery before calling `_apply()`
   - Compute digest using `_signedDigest(reqHash, respHash)` (matches `ReceiptVerifier._signedDigest`)
   - Recover signer from `sig` using `_recover()`
   - Require `signer == TEE_SIGNER`, else revert `ErrBadSignature`

**Cost:** ~100 gas for calldata (65 bytes @ ~16 gas/byte) + ~3,000 gas for `ecrecover`. Total per move: ~180 gas vs ~80 today.

**Success criteria:** Contract compiles; gas analysis shows acceptable overhead on a 400-turn game (~40k additional gas total, within 86M ceiling).

### Phase 2.2 — Runner update (1 day)

**File:** `runner.py:501`

**Change:**
```python
# OLD:
sig_hash = Web3.keccak(sig)
self.chain.send(self.table.functions.act(recorded_kind, recorded_size, req_hash, resp_hash, sig_hash))

# NEW:
self.chain.send(self.table.functions.act(recorded_kind, recorded_size, req_hash, resp_hash, sig))
```

The signature is already computed; just pass it directly.

**Success criteria:** Runner executes without encoding errors; a 3-hand e2e completes successfully.

### Phase 2.3 — Test updates (2-3 days)

All test harnesses that call `act()` must be updated to pass 65-byte signatures instead of 32-byte hashes. This touches:

- `tests/contracts/ContractV2.t.sol` (the main Foundry suite)
- `tests/contracts/AnchorCost.t.sol` (gas measurement)
- `tests/contracts/AuditRegressions.t.sol` (audit findings)
- `tests/contracts/HeldPayout.t.sol` and other fragments
- `tools/chk_fixture.py` (Python-side verification)

**Strategy:** 
1. Add a `MockTEESigner` harness that can produce valid signatures for test use
2. Create a helper `makeSignature(reqHash, respHash)` that returns a valid 65-byte signature
3. Update all `act()` calls to use the helper
4. Verify signature verification works: bad signatures revert, good ones pass

**Success criteria:** All Foundry tests pass; pytest suite passes; full e2e runs and gas measurement is captured.

### Phase 2.4 — E2E measurement (1 day)

**File:** `e2e/run_e2e.py` or the natural spot in the existing e2e

**What to measure:**
- Gas per move (compare before/after)
- Total gas for 45-hand game (should be ~40k higher, well within ceiling)
- Latency per turn (should be unaffected)

**Success criteria:** E2e completes; gas report shows ~180 gas/move; latency is unchanged.

### Phase 2.5 — Documentation (1 day)

**Files to update:**

1. `docs/CONTRACT-V2-SPEC.md` (A.2 / section on signature binding)
   - Change from "sigHash is anchored" to "signature is verified and anchored"
   - Clarify that recovery to `TEE_SIGNER` happens at anchor time

2. `docs/PRODUCTION-PLAN.md` (Assumption section)
   - Add: "The TEEML is verifiably independent of the operator. This independence is verified at deployment via [X]."
   - Define what verification means (key management audit, HSM attestation, etc.)

3. `docs/TEEML-VERIFICATION.md` (if exists, or create)
   - Document the assumption and its verification procedure

4. `audit/PHASE1-REGISTER.md` (R-05 status)
   - Update to "CLOSED by ADR-0015 implementation" once merged

**Success criteria:** All docs updated and accurate; assumptions are explicit and testable.

## Risk mitigations

- **Calldata cost blowout:** Measure on the 45-hand e2e before commit. If gas is unacceptable, explore option 2 (compressed proofs) or option 3 (optimistic challenge).
- **Signature generation in tests:** Use a mock or borrow logic from `ReceiptVerifier.t.sol`. Do NOT compute live signatures for every test call.
- **Breaking API:** This is an intentional, breaking change. It is scoped to this ADR and must be gated by version control (the commit message, the ADR number, and a note in CHANGELOG).

## Timeline

- **Days 1-2:** Contract + test harness
- **Day 3:** Runner
- **Days 4-5:** Test updates
- **Day 6:** E2E + gas measurement
- **Day 7:** Docs + polish

**Estimate:** 1 week of focused work.

## Open questions

1. **Is the TEEML truly independent?** (Answer: Yes, confirmed by user 2026-12-13)
2. **What is the deployment verification for TEEML independence?** (Needed for PRODUCTION-PLAN)
3. **If gas is unacceptable, is option 2 or 3 preferred?** (Probably won't happen; calldata cost is known and acceptable)

## Prerequisite

This batch is **after** Phase 2 services (runner, indexer, prover). It is a **seam change** and must be its own batch, not mixed with other work.
