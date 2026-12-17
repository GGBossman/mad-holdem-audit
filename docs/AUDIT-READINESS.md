# Audit readiness — what an external auditor needs, and what we have

Assessed 2026-12-15 against `main`. The question this answers: **can we hand this to an external
firm today, and if not, what exactly is missing?**

Short answer: **the pack is ready to send; the engagement is not ready to start.** Of the four things
that must exist before an auditor's first hour is billable, three do (scope, threat model,
CANRAISE-1) and one does not: a frozen commit.

## Ready now

| Requirement | State |
|---|---|
| Test suite an auditor can run themselves | `forge test`, `ci/gate.py --report` and `pytest tests` — the exact commands and the tag-time counts are in `docs/AUDIT-SCOPE.md` §9 (counts move every batch; do not quote a remembered one). All three pass on the fix batch's merge commit. |
| A reproducible proof per protocol claim | `docs/GOLDEN-PATHS.yaml` — 11 paths, each naming the test that proves it and the exact thing it promises. |
| Accepted findings with reasons | `audit/OPEN-FINDINGS.md` — "Closed by ADR-0017" carries the why, not just the what. An auditor who disagrees can see the reasoning instead of re-deriving it. |
| Live evidence | 45-hand game on 0G Galileo: 399 turns, 403 model calls, a genuine F4 fraud caught and slashed from a stranger wallet, bond forfeited, six seats refunded. Receipts in `measurements/galileo-live-2026-12-14/`. |
| Contract sizes | `forge build --sizes` on the fix batch's merge commit: `PromptTable` 21,028 B runtime (3,548 B under EIP-170), `PromptVault` 7,200 B; `ReceiptVerifier` 8,677 B from its artifact. No contract is near the limit. The command is in `docs/AUDIT-SCOPE.md` §9. |
| No build-from-scratch step | Auditors do not need to trust our toolchain; `forge build` + the two test commands is the whole setup. |

## Not ready — blocking

1. ~~**No audit scope document.**~~ **DONE** — `docs/AUDIT-SCOPE.md` (P-29, `3ea48a3`): files in
   scope with the depth asked of each, per-contract invariants as assertions with `file:line`, the
   trust boundary in one sentence, out-of-scope with reasons (including D1-1/R-05 accepted), the
   economic invariants, the accepted-findings table and the reproduce-green commands. The commit
   line is a `<filled at tag>` placeholder until the release is cut.

2. **No frozen commit.** `main` moves. An audit of a moving target is an audit of nothing — findings
   land against code that changed underneath. Tag a release (`v0.9.0-audit`), freeze it, audit that.

3. ~~**1 open finding that is a one-line contract change (CANRAISE-1, Low).**~~ **DONE** — fixed in
   the contract batch (P-01, `9871614`): `startHand` recomputes `canRaise` after the blinds and antes
   (`contracts/PromptTable.sol:424–430`). `audit/OPEN-FINDINGS.md` still lists it as open and is
   stale on this point; the register is not in this batch's owned files, so the correction is
   recorded here and in `docs/AUDIT-SCOPE.md` §8.

4. **No second TEE listing / no failover.** `docs/TEE-LANE-BLOCKER.md` records one pinned listing;
   `TEE_SIGNER` is immutable per table, so a provider swap cannot continue a game. That is a
   liveness risk an auditor will (correctly) flag as availability. The answer now exists in prose:
   `docs/THREAT-MODEL.md` L-1..L-4 (escape at 24 h, `settleAbandoned` at 10 days). Still open as a
   *capability* — a second signer needs a contract change (ADR-0015).

## Not ready — worth fixing before they find it

- **`deploy.py --check` had a hole** (found and closed 12-15): it proved addresses had code and that
  the four contracts referenced each other, but never compared recorded constructor arguments to the
  chain. The live registry therefore recorded a `vault`, a `referee` and a `tee_signer` from other
  runs, and `--check` said "0 problems". An auditor reading that registry would have concluded the
  deployment was self-inconsistent. It is now a 20-problem catch and `tests/test_registry_matches_chain.py`
  proves it fails on each kind of lie.
- **`deploy.py` has only ever run against anvil and Galileo** — never a chain whose gas market and
  finality behave like production. The bond floor, the fee gate and the address prediction are the
  three things most likely to break exactly once, on the day.
- **Indexer reorg unwind is not implemented** (`follow.py` docstring, ADR-0018). Accepted, documented,
  but an auditor will ask.
- ~~**No `docs/THREAT-MODEL.md`.**~~ **DONE** — `docs/THREAT-MODEL.md` (P-30, `c1f08cc`): six actors,
  six assets, 36 attacks with the guard that stops each and its residual, plus liveness.

## What to send an auditor

A single archive containing: the tagged commit, `docs/BUILD-SPEC.md` (the contract spec),
`docs/STATE-REPLAY-PARITY.md`, `docs/adr/` (all of them — the decisions are the design rationale),
`audit/OPEN-FINDINGS.md`, `docs/GOLDEN-PATHS.yaml`, the live measurements, and the three commands that
prove the tree is green. Everything except the scope document and the threat model already exists.

## The honest sentence for a buyer

> The protocol has been proven end-to-end in a live game on public infrastructure, including a real
> fraud caught and slashed by an unrelated wallet. It has not been audited by a third party, and the
> one open finding is a display-only inconsistency with a one-line fix. Do not put real money behind
> this until an external audit is complete and those findings are closed.
