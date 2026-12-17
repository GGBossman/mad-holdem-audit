# ADR-0008 — A contract path's proof runs its Foundry suite; the gate self-test carries the build

**Status:** accepted · 2026-12-10

## Context

GP-01, 02, 04, 05, 08 and 11 are owned by Solidity contracts. Their proof has to execute the
contract, not describe it: a Python re-implementation of the rules would prove only that the Python
agrees with itself, which is the failure ADR-0002 exists to prevent in the verifier and would be the
same failure here.

So those paths' `test` files are thin Python wrappers that run one Foundry suite and fail when it
fails (ADR-0005: the gate treats every path the same way).

That exposed a second problem. `tests/test_gate_catches_bugs.py` builds a minimal copy of the tree
and plants one defect per check, asserting the gate fails for the right reason and passes on a clean
copy. The minimal copy did not contain `contracts/`, `foundry.toml` or the build artefacts, so every
contract-backed proof would fail in the copy for the wrong reason and the self-test's "clean copy
passes" assertion would be the only thing that broke.

## Decision

1. `copy_repo()` in the self-test carries `contracts/`, `foundry.toml`, `foundry.lock`, `lib/`,
   `out/` and `cache/` as well as the documents, CI and tests it already carried. Copying the build
   artefacts is deliberate: the copy's sources are byte-identical, so Foundry reuses the cache and a
   proof costs milliseconds instead of a cold `via-ir` compile. A gate that takes minutes is a gate
   people skip (ADR-0005 §6).
2. A contract-backed proof may not be weakened to keep the self-test fast. If a proof becomes slow,
   the fix is the build, not the assertion.
3. The proof wrappers live in `tests/` (or `tests/rules/`), name their suite, and print the suite
   summary so a failing gate message contains the real Foundry output.

## Consequences

- The self-test copies ~7 MB per test instead of ~1 MB. Measured cost: well under a second per copy.
- `out/` is normally generated and ignored; here it is only *copied* when present. A clean clone
  without artefacts still passes — the first proof compiles, the rest reuse the cache.
- A change to a contract now fails the gate through its proof's exit code, which is the same
  mechanism every other path uses.
