# ADR-0002 — Verification must not share code with what it verifies

**Status:** accepted · 2026-12-10
**Law:** `pp-verify` reads public data only. It may not import the runner, the canon module, or any
shared "utils" package.

## Context

The product claim is: a spectator can prove that no prompt cheated, trusting the operator only for
liveness. That claim collapses if the verifier and the runner are the same code — a bug in request
assembly would be invisible to a verifier that assembles requests the same way. The two would agree
on a wrong answer.

This is not a style preference. It is the difference between a proof and a tautology.

## Decision

1. `pp-verify` re-implements the canonicalisation from the **written spec** (`docs/BUILD-SPEC.md`),
   not from `canon.py`.
2. A divergence between the two is a finding in either direction. Neither is assumed correct.
3. Where the two must agree, a checked-in fixture holds the expected bytes, produced independently
   and reviewable by eye.
4. The gate enforces non-import mechanically: `ci/gate.py` fails if `pp-verify` imports anything
   from the runner tree.

## Consequences

- Duplicated canonicalisation is *intended*. ADR-0001's "one owner" law stops at the verification
  boundary; that is the one documented exception, and the reason is here.
- The independence check must be a test, not a review habit: `tests/test_gp06_verify.py` runs the
  verifier against a game produced by the runner and asserts it agrees, and against a *tampered*
  game and asserts it disagrees.
