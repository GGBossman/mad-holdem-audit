# GATE FINDING G-01 — the "path removed without an ADR" self-test cannot fire

Found while verifying the contract-v2 batch, 2026-12-12. **Pre-existing on the ground-truth
commit `9d3cbb4`** — reproduced in a clean worktree at that commit, not caused by the batch.

## What the guard promises

`ci/gate.py` check 4 ("registry set") is meant to refuse a change that adds or removes a golden path
without a new ADR. Its own self-test, `tests/test_gate_catches_bugs.py::test_registry_path_removed_without_adr`,
deletes GP-09 from `docs/GOLDEN-PATHS.yaml` and requires the gate to fail.

## What it does

```
$ cd /tmp/wt-base   # clean worktree at 9d3cbb4
$ python3 -e 'delete GP-09 from docs/GOLDEN-PATHS.yaml'
$ python3 ci/gate.py
GATE PASSED          # exit 0 — it should be 1
```

The reason is a one-line invariant that cannot hold:

| file | value |
|---|---|
| `docs/adr/` (files on disk at `9d3cbb4`) | **13** |
| `ci/spec-lock.json` → `adr_count` | **12** |

`check_registry_set` fires only when `adr_count <= lock["adr_count"]`. `--relock` writes
`adr_count` as the number of ADR files **at lock time**, so on a tree that is fully locked the
comparison is always `13 <= 13` → the guard returns without failing. Any removal of a path is
therefore invisible to CI, and `test_registry_path_removed_without_adr` fails every run.

## Why this matters beyond a red test

A green self-test suite is the only evidence the gate's checks are live. This one is not: a path
could be deleted from the registry and CI would stay green. Three docs/ADR items in the batch below
require `--relock`, and relocking a gate whose anti-tamper ckeck is dead is exactly the move
ADR-0005 exists to prevent.

## Fix (needs an ADR — `ci/gate.py` is a protected path)

The guard needs a baseline that a relock cannot move. `--relock` should store an
`adr_baseline` that is the high-water mark of ADR count ever seen by a relock, and the check should
require a **new ADR file** relative to the lock's recorded list of ADR filenames, not a count. A count
of files on disk is satisfied by a number the lock itself wrote.

Proposed: lock stores `adr_files: [names...]`; the check fails unless `set(now) - set(lockadrs)`
is non-empty. That is decidable, cannot be satisfied by the lock itself, and does not depend on how
many ADRs existed when someone last relocked.

## Status: FIXED — 2026-12-13, ADR-0014

The fix landed as ADR-0014, in the order the rule requires: the ADR was written before the guard
changed, and the guard was not edited to make a red build green — it was edited to make a check that
had always been vacuous actually decide something.

`ci/spec-lock.json` now records `adr_files` (the sorted basenames), and `check_registry_set` fails
unless the current ADR set contains a name the lock does not. A lock from before ADR-0014 fails
closed with the instruction to relock, so the upgrade cannot quietly disable the check.

Measured on a detached worktree that carries this batch:

```
remove GP-09, no ADR          -> GATE FAILED (exit 1): "[registry] ... with no new ADR"
remove GP-09 + docs/adr/0015  -> GATE PASSED (exit 0)
clean tree                    -> GATE PASSED (exit 0)
tests/test_gate_catches_bugs.py -> 13 tests, OK
```

The pytest failure this finding recorded is gone: `tests/test_gate_catches_bugs.py` is 13/13 and the
full suite is green.
