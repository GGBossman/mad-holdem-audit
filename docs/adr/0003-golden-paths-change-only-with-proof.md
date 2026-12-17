# ADR-0003 — A golden path changes only with its proof

**Status:** accepted · 2026-12-10
**Law:** code that a golden path depends on may not change without that path's spec version moving
in the same commit. The registry is the list; the drift lock is the mechanism.

## Context

The failure this prevents is specific and observed. In `mad-bounty`, 404 test files passed while the
public site reported zero claimable bounties: the explorer read the v1 core only, because the v2
manifest's shape differed from the one the loader was written against. Every test was green. The
golden path — "a visiting agent sees every claimable bounty" — had no test at all, so nothing failed.

A suite proves things you thought to assert. A registry plus a drift lock forces the question
"which path does this change touch?" at the moment of the change, which is the only moment anyone
knows the answer.

## Decision

1. `docs/GOLDEN-PATHS.yaml` lists every path, its owner files (`owns`), and the files whose change
   should raise a flag (`guards`).
2. `ci/spec-lock.json` stores a sha256 per guard file plus the `spec_version` it was locked at.
3. If a guard file's hash changed and the path's `spec_version` did not, **the gate fails**.
   The fix is: re-read the spec, bump `spec_version`, run `ci/gate.py --relock`, commit together.
4. Adding, removing or re-scoping a path requires an ADR. The gate fails on a registry whose set of
   ids changed without a new file under `docs/adr/`.
5. `status: built` means the path's test exists and passes. `to-build` is honest and printed; it is
   never quietly green. `deferred` needs a stated reason.

## Consequences

- A one-line typo fix inside a guard file costs a `spec_version` bump. That is deliberate friction on
  exactly the files where a change can cost money or trust.
- The gate does not judge *whether* the spec is right. It only refuses to let code and spec drift
  apart silently.
- Relocking is a visible act (`--relock` changes a committed file), so it appears in review rather
  than happening as a side effect.
