# Phase 2 audit scope — pinned at `b9f0225`

Written before the swarm, per `solidity-audit-swarm/references/audit-lens-design.md`. This is the
children's source of truth for surface, rules and debts. It is self-contained: a lens reads this,
its own brief, and the tree. Nothing else.

**Audited SHA: `b9f0225`** (branch `main`). Last audited commit was `96984f6`; everything in
"the delta" below is unaudited. Each lens works in its own worktree at this SHA.

---

## 1. Baseline — re-run by the orchestrator on this tree, this session

| Gate | Command | Result |
|---|---|---|
| Foundry | `forge test` | **204 passed, 0 failed, 0 skipped** (16 suites) |
| Python | `.venv/bin/python -m pytest tests -q` | **257 passed, 20 skipped, 61 subtests passed** (205 s) |
| Registry gate | `/usr/bin/python3 ci/gate.py --report` | **GATE PASSED**, 10/10 paths built |
| Gate self-test | `pytest tests/test_gate_catches_bugs.py` | green (copies the tree; ~5 min) |
| 45-hand e2e | `.venv/bin/python e2e/run_e2e.py --fraud-hand 7` | slash lands; `VERDICT: FRAUD (MOVE)`; **85,498,537 gas / 721 txs / 468 turns** |

Runtime bytecode, `forge build --sizes` at this SHA:

| Contract | Runtime | EIP-170 margin |
|---|---|---|
| `PromptTable` | 22,335 B | **2,241 B** (the scarce budget) |
| `ReceiptVerifier` | 8,034 B | 16,542 B |
| `PromptVault` | 6,943 B | 17,633 B |
| `HandEval` (library) | 2,662 B | 21,914 B |

Measured per-function gas (`act` ≈ 79–97k, `showdown` ≈ 368k, `startHand` ≈ 142k) is in
`references/gas-and-fee-baseline.md` of the build skill. **Do not quote an analytic estimate**;
`forge test --gas-report` on this tree is the only number.

## 2. Debts paid before dispatching (do not re-report these as findings)

- **C-01 F4 half is closed in this commit.** The court reads a canon-v4 response document by the
  structural needle `"content":"` and accepts the terminator as `0a` or Go's `5c 6e`. Five tests in
  `tests/contracts/V4CourtGap.t.sol` hold it, including two controls that a *spoofed* needle in the
  model's prose cannot slash and cannot shadow the real key. If you believe you can defeat the
  needle, that is a real finding — say so with a PoC, do not restate the design.
- **C-01 F2 half is OPEN and deliberately not fixed** — blocked on an owner decision. `_checkView`
  still parses the retired `MH1|` header, so it reverts `BadBody` on every live turn. This is
  recorded, not forgotten: **do not spend lens time re-deriving it.** Anything new *about* the F2
  fix options is welcome; the gap itself is known.
- D1-1 / R-05 (signature binding at anchor, ADR-0015) landed; `test_repro_*` in
  `tests/contracts/R05Fabricated.t.sol` flipped to assert the anchor now refuses.
- DELTA-2 F-1 (bond outlives the escrow window) and F-3 (`MIN_BOND_WEI` floor) are closed with
  failing-then-passing proof in `tests/contracts/BondWindow.t.sol` and `BondFloor.t.sol`.
- DELTA-1 D1-2 (ambiguous leaf) is **code fixed, proof weak** — see §5.

## 3. The delta you are auditing

Contracts changed since `96984f6` (+304 / −81):

| File | Δ | What changed and why |
|---|---|---|
| `contracts/ReceiptVerifier.sol` | +239/−81 | ADR-0015 challenge-time signature check; `_soleMatch` ambiguity fix (D1-2); `_escrowWindowEnds` two-hop selector staticcall (F‑1); `MIN_BOND_WEI` floor (F‑3); **`_parseMove` document read + `_findContentValue` (C‑01)** |
| `contracts/PromptTable.sol` | +78 | **CORRECTED (AUD2-P1): `act` takes five hashes and verifies NO signature (`PromptTable.sol:488-494`); the claim this line used to make was wrong, and D1-1/R-05 stay open**; `settleAbandoned`/`ABANDON_WINDOW`; `settle` gates on `bundleRef` |
| `contracts/PromptVault.sol` | +7 | `MIN_ESCAPE_DELAY` 24h; escape floor |
| `contracts/lib/HandEval.sol` | +25 | extracted evaluator (ADR-0016); `score7` correctness |
| `contracts/mocks/*` | +36 | harness growth for the above |

Everything else in the tree is unchanged from an already-audited commit and is **out of scope
except where a changed contract depends on it**.

## 4. The surface, with the facts a lens must respect

Read BUILD-SPEC (rules of record), `docs/adr/` (frozen decisions), `docs/canon-v4.txt` (the
canonicaliser's identity — the request is the six-key wire body and nothing else), and
`audit/OPEN-FINDINGS.md`.

- **`PromptTable`** (rules + clock, 1,220 lines): `register/reveal/seal/startHand/act/actTimeout/
  showdown/anchorHand/settle/settleAbandoned/escape/onFraud`. One transaction per turn; the leaf is
  the commitment (`keccak(abi.encode(reqHash, respHash, modelId, paramsHash, turn, seat, kind, size,
  sigHash))`, 9 words) and a hand's rolling chain is what `settle` requires. **2,241 bytes of headroom
  — a new external function plus its error and event costs several hundred, so cost a contract-side
  fix before proposing it.**
- **`PromptVault`** (escrow): `open/deposit/authorizeTable/settle/release/confiscate/refund/escape`.
  Permissionless `release` only after `canFinalize`; payers made whole by `confiscate`, never by the
  bond. Consent is one entry fee for one table.
- **`ReceiptVerifier`** (court): one ETH bond per table; `slash(class, hand, evidence)` with
  `evidence = abi.encode(bytes32[] leaves, uint256 index, bytes body, bytes sig)`; classes
  2 (F2 view), 3 (F3 signature), 4 (F4 move); 5% prover / 95% `penalties[TREASURY]` pull claim; the
  bond is paid to the table's `OPERATOR`, never the depositor; `withdrawBond` waits for the later of
  `DISPUTE_WINDOW` and the vault's `FRAUD_WINDOW`.
- Measured on-chain facts: 45 hands, 468 turns, 85.5M gas, ~470 leaves/table; one bond underwrites
  one table's whole escrow.

## 5. Still-open register items to seed (each needs an independent verdict)

| ID | Sev | Status you must re-derive |
|---|---|---|
| DELTA-1 D1-2 | Medium | **code fixed, proof weak.** `_soleMatch` scans every leaf and reverts `AmbiguousLeaf`. `tests/contracts/DuplicateHash.t.sol` passes on the UNFIXED contract too (a test cannot construct a body whose sha256 is a chosen hash), so it shows the refusal path, not the closed hole. A real proof needs a fixture built back-to-front from a chosen body. |
| DELTA-2 F-2 | Medium | a stranger's 1 wei deposit sets `bondOwner`, so the operator can never top up and `seal()` reverts for ever. Is this still reachable on this tree? |
| DELTA-2 F-4 / D3-03 | Low | a shared vault strands a second table's escrow (`canFinalize` answers for one `TABLE`). |
| C-01 F2 | High | known, blocked on a decision. Do not re-derive; new information welcome. |

## 6. Standing rules — verbatim in every brief, because a child sees only its own brief

1. **Polarity.** A blocked attack is written `vm.expectRevert(<NamedError>.selector)` and **PASSES**.
   Only a genuine finding may fail, and it must be named `test_BUG_<short>`, with the violated
   invariant and the value at risk in `audit/AUD-N.md`. The whole `forge test` must be green
   otherwise. Never write a `test_BUG_` that asserts the bug exists.
2. **Write path allowlist.** You may create or edit files **only** under `test/attack/audN/` and
   `audit/AUD-N.md`. Do not touch `contracts/`, `tests/contracts/`, `docs/`, `ci/`, `runner.py`,
   `canon.py`, `pp-verify` or the registry. If a fix is needed, report it; the orchestrator lands it.
3. **No git state changes.** No `git add`, `commit`, `checkout`, `stash`, `worktree`, no branch or
   tag writes. Read-only git (`git log`, `git show`, `git diff`) is fine.
4. **No network, no keys, no secrets.** No mainnet, no RPC, no deploys. Foundry local only. Never
   print or reference an API key.
5. **Cite or don't claim.** Every finding names `file:line` and a reproducing artifact (a test path
   that passes on this tree, or an exact command with its output). Findings you could not reproduce
   go in a separate "unproven" section with the reason.
6. **Read the source before quoting it.** Contract and variable names must exist in THIS tree;
   swarms have leaked names from other engagements into reports before.
7. **A verifier that examined zero items has not passed.** For every check you call clean, name the
   count it examined and the fixture that makes it non-zero.
8. **`via_ir = true` is on.** A second relative `vm.warp(block.timestamp + X)` in one test is a
   silent no-op; warp to an absolute stored timestamp instead.

## 7. Lens briefs

Each lens gets a self-contained brief repeating §6 and its own seed hypotheses in attack order.
Lenses run in pairs, read-only, each in `git worktree add <dir>/audN -b audit/audN b9f0225`.

| Lens | Dir | Write path | Its characteristic failure to rule out |
|---|---|---|---|
| 1 Money contract | `aud1` | `test/attack/aud1/`, `audit/AUD-1.md` | a path that pays twice, or pays nobody, under some interleaving of `release`/`confiscate`/`escape`/`refund`/`withdrawBond`/`withdrawPenalties` |
| 2 Rules & clock | `aud2` | `test/attack/aud2/`, `audit/AUD-2.md` | a state reachable through the public API that the rules exclude — after `act` gained a signature, `settleAbandoned` gained a window, and the clock is 90s/24h |
| 3 Dispute court | `aud3` | `test/attack/aud3/`, `audit/AUD-3.md` | evidence a prover can manufacture, or that honest behaviour also produces — **including the new document read: can `_findContentValue` be made to read a byte range that is not `message.content`?** |
| 4 Economics / trust | `aud4` | `test/attack/aud4/`, `audit/AUD-4.md` | a lie neither prevented nor punished; is max extractable per rigged table larger than the forfeit (0.006 ETH vs a $6 escrow)? |
| 5 Chain↔off-chain parity | `aud5` | `test/attack/aud5/`, `audit/AUD-5.md` | the verifier checks less than the anchor binds, or passes with nothing to check — **must cover canon-v4: pp-verify vs the court, field by field** |
| 6 Seams | `aud6` | `test/attack/aud6/`, `audit/AUD-6.md` | a bug in no single contract's own logic: access control, deploy order, the predicted-CREATE cycle, reentrancy, codeless collaborators, bytecode margin |

## 8. Round plan and exit gate

1. Dispatch lens 1 + 3 first (money and court — the two that decide whether the guarantee is real),
   then 5 + 6, then 2 + 4. Pairs, not six at once: each worktree needs its own build.
2. On return, per worktree: `git status --short` shows only the allowlisted paths; re-run the full
   `forge test` there; run each headline PoC individually with `-vv` and read its logged numbers.
3. One deduplicated register: `R-nn | Sev | Finding | Source IDs | Status`, plus a "verified clean,
   with the artifact" section (invariant runs, reentrancy rejections, fuzz counts). Clean results
   with evidence are part of the deliverable.
4. Anything the orchestrator cannot reproduce moves to "unproven / refuted" with the reason, not into
   the report. Findings sharing one root cause merge into one row listing every lens.
5. Exit gate: every register row is either reproduced-by-orchestrator or refuted-with-reason, the
   gate and both suites are green at the fix commit, and a fresh clone of the fix commit passes
   `ci/gate.py`.
