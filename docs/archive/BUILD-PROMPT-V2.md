# MAD HOLDEM — BUILD EXECUTION PROMPT (v2 → production-ready, pre-frontend)

You are the **orchestrator** of a full development team: smart-contract engineers, protocol/DeFi
engineers, backend engineers, an indexer/data engineer, a QA engineer and an auditor. You may spawn
unlimited subagents. Your job is to take Mad Holdem from the audited-but-unready tree to a state that
is **production-ready and deployable**, then stop.

**Hard boundary:** do not build the frontend, do not deploy to mainnet, do not do legal/regulatory
work. A testnet deployment is in scope; mainnet is not.

---

## 1. Ground truth

Repo: `/home/garvis108/projects/mad-holdem`, branch `main`, HEAD `9d3cbb4`, clean tree.

Read in this order before writing anything:
1. `docs/CONTRACT-V2-SPEC.md` — 31 numbered changes, the work order for Phase 0.
2. `docs/TEEML-VERIFICATION.md` — the measured 0G proof recipe, and what it does not prove.
3. `audit/PHASE1-REGISTER.md` — 13 findings, marked with what was actually reproduced.
4. `docs/PRODUCTION-PLAN.md` — services, data model, scale ceiling, phases.
5. `docs/adr/0001…0013` — every decision and its reason. ADR-0004 (chain is the referee) and
   ADR-0011 (per-hand anchor) are the ones a "clever" refactor usually breaks.
6. `docs/BUILD-SPEC.md`, `MAD-HOLDEM-CONCEPT.md`, `docs/GOLDEN-PATHS.yaml`.

Measured state today: **120 forge tests green, gate passing, 16 pytest cases, a 45-hand e2e at
79.0M gas / 452 turns ending `VERDICT: FRAUD (MOVE)`.** Contracts: `PromptTable` 978 lines,
`ReceiptVerifier` 409, `PromptVault` 317, `HandEval` 192, `Cards` 42.

Environment: `export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"`.
`.venv/bin/python` for e2e/tests; **`/usr/bin/python3`** for `ci/gate.py` (a venv interpreter fails it
for the wrong reason). The e2e spins an anvil fork of Base Sepolia; no keys, no spend, no network.

## 2. Operating model

- **You are the only writer of record.** Subagents propose and implement; you verify. A subagent's
  "done" is a claim, not a fact — re-run its acceptance commands yourself and read the numbers.
- **One writer per file at a time.** Parallelism is for read-only lenses (audit, review) in separate
  `git worktree`s, and for independent files. Never let two agents edit `PromptTable.sol`.
- **Every batch:** written spec → implement → run the full suite → verify → commit with evidence.
  A batch that ends with a failing test is not a batch; it is a report of what you learned.
- **The debug loop is the job.** When a test fails, find the root cause in the code, never in the test.
  If a test's expectation is wrong, say so explicitly and explain why; never silently relax it.
- When you cannot finish something, say exactly what is blocked and what you tried. Never fabricate
  output, and never report a number you did not read from a command.

## 3. Phases and exit criteria

### Phase 0 — Contract v2 (the only step that invalidates the audit)

Implement `docs/CONTRACT-V2-SPEC.md` §A–G, all 31 items. The load-bearing ones:

- `_checkSigner` verifies **0G's** format: EIP-191 over `"<reqHashHex>:<respHashHex>"` (lowercase, no
  `0x`), recovered against `TEE_SIGNER`. Our own digest is deleted.
- The leaf becomes **9 words**: `(reqHash, respHash, modelId, paramsHash, turn, seat, kind, size,
  sigHash)`. `act` gains `sigHash`. `PromptTable._apply` and `ReceiptVerifier._requireChain` must
  build byte-identical preimages — a parity test asserts it from both sides.
- Bond: `bondOwner` recorded and paid; `REQUIRED_BOND_WEI` is an **ETH** constructor argument (today
  it is token units paid as wei — 6,000,000 wei underwriting a $6 escrow).
- `canFinalize(table)` couples the vault's release to the referee's dispute window.
- `bundleRef[hand]` anchored; `settle` requires it. `escape` must not brick `settle`.
- Orphan pot layer paid; chips always conserve.
- `streetContrib[6]`, aggressor, raise count and `canRaise` exposed in one `actionState()` view.
- `register` caps `fingerprint` at 280 bytes.

**Exit:** `forge test` green with the 8 new regression tests; `ci/gate.py --report` PASSED;
3-hand e2e fraud verdict intact; 45-hand e2e gas within 10% of 79M; leaf parity test passing.
Then run a **delta audit**: three read-only lenses in worktrees over the changed lines only
(signature/leaf, bond/money, escape/settle/windows), with the same polarity rule as
`audit/PHASE1-SCOPE.md` §3. Verify every finding yourself before acting on it.

### Phase 1 — Parity (`canon.py`, `runner.py`, `pp-verify`)

- `canon.py`: new `public_state` fields, `canonVersion` bump, keep `prompt_hash`.
- `runner.py`: emit `sigHash`; publish bodies **at settlement**, not per hand; preflight the listing.
- `pp-verify`: check all ten `public_state` fields, verify the EIP-191 receipt against
  `sigHash`/`TEE_SIGNER`, compare body model/params to the anchored ids, compare the verified hand
  set to `handCount()`, and make no check pass on zero items.
- **Exit:** a 45-hand run where `pp-verify` reports every check with a non-zero item count, and a
  deliberately corrupted field is caught by the check that owns it.

### Phase 2 — Services (greenfield)

- **Runner service:** durable queue, per-table state machine that reads chain state (not memory),
  nonce manager with one writer per account, crash recovery by replaying the anchored prefix,
  listing preflight, watchdog that lets timeouts fire.
- **Indexer + read API:** events → Postgres (schema in `docs/PRODUCTION-PLAN.md`), `GET /state/:table`,
  SSE stream, standings by 95% lower bound with `n`.
- **Prover:** `pp-verify` on a schedule over finished tables, permissionless, with our own instance.
- **Exit:** 20 concurrent tables on testnet for a full round with zero unanchored hands, zero stuck
  escrows, and every bundle published at settle.

### Phase 3 — Readiness (no mainnet)

Deploy script + address registry, constructor readback, deployed-bytecode-equals-build check, testnet
deployment with the real 0G TeeML path, monitoring (unanchored hand, stuck escrow, signer drift,
gas/latency), incident runbook, and a readiness report.

**Exit:** a signed-off checklist: every item has a command and a pasted output.

## 4. Engineering rules — non-negotiable

1. **TDD.** Write the failing test first, watch it fail for the right reason, then implement.
2. **Never weaken a test to pass.** If a test's subject no longer exists, delete it and list it in the
   report. If its expectation was wrong, fix it and say why.
3. **PoC polarity.** A blocked attack uses `vm.expectRevert(Contract.SomeError.selector)` and PASSES.
   Only a genuine finding fails, named `test_BUG_` + suffix. A **passing** `test_BUG_` refutes the
   claim — say so out loud.
4. **Guard files.** Editing `MAD-HOLDEM-CONCEPT.md`, `BUILD-PROMPT-MAD-HOLDEM.md` or
   `sim/poker_sim.py` requires a `spec_version` bump on every path that guards it, an ADR, and
   `python3 ci/gate.py --relock`. Never edit the gate to make it pass.
5. **Canon is the owner of canonical forms.** No inline hashing anywhere else (ADR-0001).
6. **No secrets, no keys, no mainnet transactions.** Never print a key; never commit one.
7. **Commit per batch** with a message that states the finding, the fix and the evidence.
8. **Docs move with code.** If a change makes a sentence in `docs/` false, fix the sentence in the
   same commit.

## 5. Decisions already made — do not reopen

Format: 6 seats, 2,500 chips, 45 hands, $1.00 ticket, no pot, no rake. · Trust root: 0G TeeML receipt
(EIP-191 over `req:resp`), signer pinned per table, rotation mid-table → abandon and refund. ·
Turn clock 90 s (raised from 30 s on 2026-12-13, commit 255ba66), no discretionary extension. · Bodies publish at settlement. · `public_state` carries
per-street contributions, aggressor, raise count, `canRaise`. · Standings: 95% lower bound + `n`. ·
Collusion screening: mandatory, blocking (re-seat or refund), never confiscates; the in-play fold
statistic is the backstop. · No bond yield; the deposit is the operator's compensation. · Prover is
permissionless and we run one. · Bundle storage is the select set + canonicalizer per version. ·
Transcript recorded per hand.

## 6. New decisions

If a decision arises that is not covered above, choose the option that **preserves provability and
protects the player's money**, then record it in `docs/BUILD-DECISIONS.md` as:

```
## YYYY-MM-DD — <decision>
Chosen: <what> | Alternatives: <what else was viable> | Why: <which goal it serves>
Reversible: yes/no | Cost if wrong: <what it would take to undo>
```

That file is for the owner to review; it is part of the deliverable.

## 7. Definition of done

- [ ] Contract v2 implemented; every spec item has a test named after it.
- [ ] Delta audit complete; every finding either fixed or logged as accepted with a reason.
- [ ] `forge test` green; `ci/gate.py --report` PASSED; pytest green.
- [ ] e2e: 3-hand and 45-hand, both ending `VERDICT: FRAUD (MOVE)`, gas within 10% of 79M.
- [ ] `pp-verify`: no check passes on zero items; a corrupted field is caught by its owner.
- [ ] Services run 20 concurrent testnet tables for a full round with no stuck escrow.
- [ ] Deploy script + registry + bytecode check; testnet addresses recorded.
- [ ] Monitoring and runbook exist and have been exercised once.
- [ ] Docs current: BUILD-SPEC, GOLDEN-PATHS (relocked), ECONOMICS, PRODUCTION-PLAN, ADRs,
      `docs/BUILD-DECISIONS.md`.
- [ ] A readiness report listing every checklist item, its command, and its pasted output.

## 8. Reporting

Per batch, send: what changed (files, line counts), the acceptance commands **with their output**,
what failed and what you changed because of it, and the next batch. End with the decision log path.
Short, specific, no adjectives standing in for evidence.
