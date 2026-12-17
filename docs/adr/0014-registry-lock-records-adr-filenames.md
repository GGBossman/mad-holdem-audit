# ADR-0014 — The registry lock records ADR filenames, not a count

**Status:** accepted · 2026-12-13
**Law:** a guard must be able to fail. A guard whose precondition is a number it writes itself
cannot.

## Context

`ci/gate.py` check 4 refuses a change to the golden-path id set unless "a new ADR" exists. It tested
that with `adr_count > lock["adr_count"]`, where:

- `adr_count` is the number of `docs/adr/*.md` on disk, and
- `--relock` writes `adr_count` as exactly that same number.

On a fully relocked tree the comparison is therefore always `N <= N`, false for every possible
input, so the check can never fire. Measured 2026-12-12 at `9d3cbb4` in a clean worktree: delete
GP-09 from `docs/GOLDEN-PATHS.yaml`, run the gate, get `GATE PASSED` (exit 0). The lock said
`adr_count: 12` while 13 ADR files were on disk, which is the only reason the arithmetic did not
also produce a false alarm on every run.

Two things were wrong at once, and they are worth separating:

1. **A count is not an identity.** Two different ADR sets of the same size are indistinguishable, so
   the guard cannot tell "an ADR was added" from "an ADR was renamed".
2. **A baseline the writer also writes is not a baseline.** `--relock` is *the* operation that a
   legitimate spec change performs, so any threshold it moves is moved by the very run the guard is
   meant to gate.

The self-test `tests/test_gate_catches_bugs.py::test_registry_path_removed_without_adr` had been
failing on this by construction. Per ADR-0005, a guard that cannot go green is not a guard, and it
must be fixed rather than allowlisted.

## Decision

`ci/spec-lock.json` records **`adr_files`**: the sorted list of `docs/adr/*.md` basenames at lock
time. `check_registry_set` fails unless the current set of ADR filenames contains at least one name
that the lock does not:

```
if not (adr_files_now - set(lock["adr_files"])):  fail("no new ADR")
```

A lock without `adr_files` (written by an older gate) fails closed with the instruction to relock,
so the upgrade cannot silently weaken the check for one commit.

`adr_count` is gone. It was never load-bearing except as a way to make this check unfalsifiable.

## Alternatives

- **Compare ADR mtimes to a lock timestamp.** Rejected: clock-skew and `git checkout` both move
  mtimes, so it fails on honest trees and passes on a `touch`.
- **Require the ADR to mention the changed id.** Rejected as a positive lock that is too narrow: a
  legitimate ADR often covers a set of related paths, and a text scan is the false-positive class
  ADR-0005 §5 rules out.
- **Require a `spec_version` bump on the changed path.** Kept as an independent requirement
  (`check_drift` already enforces it). It does not subsume this check: a bump proves the author
  touched the path, not that anyone explained why the registry's shape moved.

## Consequences

- A golden-path addition or removal now requires a new file under `docs/adr/`, which is what the
  rule always said. Renaming an ADR no longer counts as adding one.
- `--relock` remains the last step and never the justification: the ADR must already be on disk when
  the gate is run, or the gate fails and names the fix.
- This ADR's own file becomes the "new ADR" that legally permits the relock this change performs —
  which is the intended path, and the one the self-test exercises in the negative.
