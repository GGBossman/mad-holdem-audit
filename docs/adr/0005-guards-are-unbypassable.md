# ADR-0005 — Guards are unbypassable, and a guard that cannot stay green is not a guard

**Status:** accepted · 2026-12-10
**Law:** the gate cannot be skipped, and every check in it must be able to pass today.

## Context

This ADR exists because the alternative was measured. `house-protocol` implemented this exact
pattern — prose rules pushed into four CI guard scripts — and its CI has been red since
**2026-09-22**: 158 runs, 73 failures, no green run in three weeks. Three of its four guards fail on
`main` right now, and each failure audits to a false positive: an unannotated literal inside ABI
plumbing (`revert(add(reason, 32), …)`), the word "payout" inside a test assertion message, a stale
bytecode hash.

A guard that cannot go green teaches the team to ignore red. At that point it is worse than no guard,
because it also destroys the signal a real breakage would produce. Enforcement without calibration
is theatre.

## Decision

1. **Every guard must pass on `main`, today.** A guard that cannot is either fixed or narrowed to a
   dated allowlist with a named owner and an expiry. A guard may not sit red.
2. **Skipping is a failure, not a choice.** The gate fails on `skip`/`xfail`/`.only` markers inside
   any file a golden path owns, and on a `--no-verify`-style bypass in the repo's own scripts.
3. **The guards are protected paths.** A change to `ci/gate.py`, this directory, or
   `docs/GOLDEN-PATHS.yaml`'s id set requires an ADR in the same change. Editing the guard to make a
   red build green is the exact move this law exists to prevent.
4. **Failures name the fix.** Every gate message states what to run or change. "Check failed" is a
   bug in the gate.
5. **Accuracy over coverage.** A rule that fires on a false positive is removed, not tolerated. The
   guards target what is mechanically decidable: ownership, drift, imports, determinism, invariants.
   Judgement calls stay human.
6. **Fast by default.** The blocking gate runs in seconds with no network: unit-level checks on
   committed data. Slow proofs (fork tests, fuzz campaigns, full 300-game sim) run on a separate,
   non-blocking job and are cited by the report — never by a green tick that would take 15 minutes.

## Consequences

- The gate is small on purpose. Adding a check means proving it can pass on `main` first.
- Prefer a positive lock ("this file may not change without its spec") over a negative ban ("this
  word may not appear"). Locks fail only when something real moved; bans fail on prose.
- `ci/gate.py --report` prints what is enforced, what is advisory, and what is still `to-build`, so
  the honest state is one command away rather than a belief.
