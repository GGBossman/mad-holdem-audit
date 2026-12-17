# ADR-0020 — One findings ledger, and accepted risks that name their guard

**Status:** accepted · 2026-12-16 (owner: Stephen)
**Law:** a finding has exactly one status, and that status lives in one machine-checked file. A
closure claim is a code change plus a test; a limit is an ADR; a register that says "closed" while
its own body says "partly not" is a doc bug with the same weight as a code bug.

## Context

Findings accumulated across `audit/OPEN-FINDINGS.md`, `audit/archive/*` (PHASE1-REGISTER, the three
DELTA reports, the archived open register, G-01) and the ADRs, and the same finding carried
different spellings and different statuses in different files. `verify/CLAIM-MATRIX.tsv` re-checked
153 claims at `0294bf2` and found the accepted-risk cluster's two residuals had no ADR at all
(`verify/CIRCLE-MAP.md`, "Accepted-risk cluster"): `AUD5-F8-RESIDUAL` was filed under "Closed"
while its own text said it was not, and `ERASURE-RESIDUAL` was an assertion in a findings file
rather than an accepted decision. A reader could not answer "is this open?" from any single file,
and nothing failed when a register and the code disagreed.

## Decision

1. **`audit/FINDINGS.tsv` is the single source of finding status.** One row per distinct finding id
   (the 112 ids the claim audit enumerated, normalisation variants merged). Columns:
   `finding_id, severity, status, commit, test, adr, evidence, owner, note`; status is one of
   `open, fixed, accepted, deploy-guard, property, removed, superseded`. The markdown registers
   (`audit/OPEN-FINDINGS.md`, `audit/archive/*`) are narrative: they explain a finding and its
   history; they do not decide its status. Where a register disagrees with the ledger, the ledger
   is right and the register is corrected.

2. **D1-1 and R-05 are accepted, permanently** (owner decision, 2026-12-15, `verify/decisions.md`
   D-V02; also recorded in ADR-0017). Per-turn hashes are anchored on chain; the full bodies and
   signatures are published to 0G; `bundleRef = keccak(bundle file)` is anchored per hand and
   `settle()` refuses a hand with no `bundleRef`; `pp-verify` SIGNER recovers every signature to
   `TEE_SIGNER` and checks `keccak(sig) == sigHash`. What remains off chain is *collection*: an
   operator who anchors hashes whose preimages it withholds cannot be fined for it, because
   act-time `ecrecover` measured 30–42k gas per turn (14–19M per table) against an 86.9M ceiling.
   The exposure it hides is a model swap worth under $0.09 per table. `AUD2-P1` is part of the
   same record: its premise (that `act()` verified a signature) was void, and ADR-0017 forbids
   adding one. Implemented in `audit/FINDINGS.tsv` as `accepted`, pointing here and at ADR-0017.

3. **`AUD5-F8-RESIDUAL` and `ERASURE-RESIDUAL` are accepted properties**, not open bugs and not
   silent closures. Both are properties of what the record is, stated in `verify/CIRCLE-MAP.md`
   ("Accepted-risk cluster", verdict (c)): the `view_root`/`turn_nonce` anchors are not in the
   canon-v4+ wire body, so VIEW_ROOT can only compare them when a record carries them; a fixture
   that deletes a hand *and* every recorded move for it is indistinguishable from a shorter game
   without an external anchor. `pp-verify` reports what it examined (`view_root_anchors == 0`,
   fixture `hand_count`) instead of passing on zero items (D-20). Closing either would require a
   record the chain does not hold; reintroducing an anchored root is a later canon version, not a
   late edit to a shipped one.

4. **GP-12: a closure claim cannot land without proof.** `ci/register_lint.py` (run by
   `ci/gate.py` as `check_findings_ledger`) fails when a `fixed` row's commit does not exist or
   touches only `docs/`/`audit/`, when its test path or named test function does not exist or is
   skipped, when an `accepted`/`property` row names no existing ADR, when a `removed` row names no
   commit, or when a finding id that appears in a register has no row. The golden path is GP-12 in
   `docs/GOLDEN-PATHS.yaml`; its own proof is `tests/test_register_lint.py`, which builds a ledger
   that violates each rule and asserts the lint names it, and runs the real ledger clean.

## Consequences

- Marking a finding `fixed` now requires the two things the status means: a commit that changed
  code, and a test that exists. A doc-only commit cannot close a finding; neither can a test name
  that was renamed away.
- An accepted limit is written once, in an ADR the ledger points at, so it cannot be reopened by a
  register that forgot it was decided.
- The narrative registers keep their history. They are allowed to be stale in wording; they are not
  allowed to be the only place a status exists.
- The lint is deterministic and offline: `git cat-file -e` for commits, file reads for tests,
  markdown regexes for register ids. It runs in the gate's seconds, not minutes.

## Alternatives

- **Make the gate parse the markdown registers.** Rejected: prose cannot be a status field, and the
  regexes needed to keep up with it are exactly how the id drift happened.
- **Keep status only in the ledger and delete the registers.** Rejected: the registers carry the
  evidence and the reasoning a status alone cannot (what failed, on which tree, with which
  mechanism), and the archive is provenance kept on purpose.
- **Have the lint re-run every named test.** Rejected: the gate must stay seconds. Existence plus a
  skip check is the cheap part that fails most often (a renamed test left a dead claim); passing is
  already proved by the `built` check for the paths a test belongs to.
