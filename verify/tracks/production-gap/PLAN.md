# Production gap plan — audited contracts → live product

Baseline `0294bf2`, read-only, 2026-12-15. Phase 3 of the verifier mission. This is the list of
everything that stands between "the contracts reproduce their claims" and "a stranger can pay for a
seat on mainnet, play, and collect a fraud". It also carries every process gap from Phase 1/2 that
would block an external audit from starting.

Inputs read at `0294bf2`: `verify/CLAIM-MATRIX.tsv` (153 rows: 106 HOLDS, 23 OPEN, 18 HOLDS-WEAK,
4 CANNOT-TEST, 2 REMOVED), `verify/CIRCLE-MAP.md`, `docs/PRODUCTION-PLAN.md`, `docs/HANDOFF.md`,
`docs/AUDIT-READINESS.md`, `docs/ECONOMICS.md`, `docs/TEE-LANE-BLOCKER.md`,
`docs/0G-INFRA-ISSUES.md`, `docs/LIVE-LANE-MEASUREMENT.md`, `audit/OPEN-FINDINGS.md`,
`docs/adr/0015`, `docs/adr/0017`, `docs/adr/0018`, `ci/gate.py`, `deploy.py`, `runner.py`,
`publish.py`, `pp-verify`, `services/indexer/follow.py`, `contracts/*.sol`.

Every item below was re-pointed at the tree, not copied from the docs. Where a doc and the code
disagree, the item says so and the code wins.

## Scales

- **Severity** — `blocker`: an external audit cannot start (or its output would be worthless)
  until this is done. `high`: blocks mainnet, or blocks audit sign-off. `medium`: real, contained,
  fix in the first post-launch batch. `low`: hygiene.
- **Effort** — `S` ≤ 1 day, `M` 2–5 days, `L` > 1 week (one pair of hands).
- **Owner decision** — a question only the owner can answer. "no" means the work is mechanical and
  the decision is already recorded somewhere in the tree.

## Counts

| Severity | Items |
|---|---|
| blocker | 6 — P-01, P-13, P-24, P-26, P-27, P-29 |
| high | 18 — P-02, P-05, P-11, P-14–P-23, P-25, P-28, P-30–P-32 |
| medium | 10 — P-03, P-04, P-06, P-08, P-10, P-33–P-37 |
| low | 3 — P-07, P-09, P-12 |

Group index: contract/code P-01–P-12 · deploy/ops P-13–P-18 · product P-19–P-23 · process
P-24–P-30 · economics P-31–P-33 · test P-34–P-37.

---

# 1. Contract and code gaps

### P-01 · CANRAISE-1 ships as a one-line fix and a redeploy
- **Severity** blocker
- **Evidence** `contracts/PromptTable.sol:933` (`_h.canRaise[i] = !_h.folded[i];` in `_resetHand`),
  `:506` (the correct form in `advanceStreet`), `audit/OPEN-FINDINGS.md:12-20`,
  `docs/AUDIT-READINESS.md:32-34`. Matrix row CANRAISE-1 (A-0001).
- **Exists** The bug is diagnosed, the one-line fix is written into the register, and
  `advanceStreet` already computes `!folded && !allIn`, so the intended value is unambiguous.
- **Missing** The fix in `startHand` after antes/blinds, a test that deals a hand whose blind
  empties a stack and asserts `actionState().canRaise[sb] == false`, and a redeploy + new registry.
  No such test exists today (`grep -rn test_a_blind_emptied_seat tests/` → 0).
- **Owner** yes — open one contract batch before the freeze (this fix plus the cheap guards P-03,
  P-04, P-10, P-12, one redeploy), or freeze today's bytecode and hand the auditor a line we know
  is wrong?
- **Effort** S · **Depends** —

### P-02 · Record the D1-1 / R-05 acceptance with its consequence, or fund the close
- **Severity** high
- **Evidence** `contracts/PromptTable.sol:452` (`act` takes a bare `bytes32 sigHash`), `:445`
  ("anchored as given"), zero `ecrecover` in `PromptTable`; `audit/OPEN-FINDINGS.md:116-119`;
  `docs/adr/0017` (act-time recovery measured 30–42k gas/turn). Matrix A-0019, A-0020, B-0014.
- **Exists** ADR-0017 accepts the limit in one paragraph and the live register repeats it. The
  limit is real and measured, not assumed: F3 is inert when the operator anchors a chosen hash, so
  a fabricated record cannot be punished on chain — pp-verify can only report it.
- **Missing** A statement anywhere that a buyer or auditor would read, in the form "this is what
  the bond does not buy". The archive register still claims the opposite (P-26). The alternative —
  anchor-time recovery — is costed (14–19M gas/table against an 86.9M ceiling) but never decided
  against.
- **Owner** yes — accept the limit in writing (the bond does not collect a fabricated record), or
  spend 14–19M gas per table to make F3 unimpeachable?
- **Effort** S (doc) / L (code) · **Depends** P-29 (the statement is scope-doc material)

### P-03 · AUD2-02: a settled-abandoned table still accepts a turn
- **Severity** medium
- **Evidence** `contracts/PromptTable.sol:600-614` (`settleAbandoned` writes `Finished`, stamps
  `settledAt`, clears no `inProgress`), `act()` gates only on `inProgress/actor/deadline`
  (`:452-457`); `audit/OPEN-FINDINGS.md:121`; `tests/contracts/AbandonedTable.t.sol:156` calls
  `endHand()` on the line before, so the test arranges around the gap. Matrix A-0022, A-0082.
- **Exists** Acceptance is explicit and accurate; the damage is bounded (one further hand can be
  finished against a refunded escrow; `settle()` is blocked by state, so no payout follows).
- **Missing** Either `_h.inProgress = false;` in `settleAbandoned` (one line) or a `state == Playing`
  gate, plus `test_act_after_settle_abandoned_reverts`. Neither exists.
- **Owner** yes — fold the one-line fix into the same batch as P-01, or keep the acceptance and
  pin it with a test that fails closed?
- **Effort** S · **Depends** P-01 (if batched)

### P-04 · Shared-vault stranding is a convention, not a check
- **Severity** medium
- **Evidence** `contracts/PromptVault.sol:112-124` (`open` refuses only the same table),
  `contracts/ReceiptVerifier.sol:306-307` (`canFinalize` false for `table != TABLE`),
  `contracts/PromptVault.sol:288-295` (permissionless `escape`), `deploy.py:417` (a fresh vault per
  run, no `--vault` flag), `ci/gate.py` (zero deploy/vault/escrow checks — `grep -n deploy` → 0).
  CIRCLE-MAP "Family 5"; matrix A-0026/27/28, A-0070/71/76.
- **Exists** ADR-0017's deploy-time rule, implemented by construction: `deploy.py` always CREATEs a
  new vault, and `tests/test_deploy_script.py` exercises the wiring.
- **Missing** Any refusal of a hand-built `PromptTable(existingVault)`. CIRCLE-MAP's
  `test_two_registries_may_not_share_a_vault` does not exist. The rule binds only our script.
- **Owner** yes — the bytecode check in `PromptVault.open` (needs `TABLE()` on the referee
  interface, new bytecode), or a `deploy.py --check` duplicate-vault assertion (script-only)?
- **Effort** S · **Depends** P-01 (if bytecode)

### P-05 · AUD1-03: the bond-vs-escrow guard is a comment, not code
- **Severity** high
- **Evidence** `deploy.py:405-407` promises "refuse a bond below one entry fee per seat in ETH terms
  unless the operator states the ETH price explicitly"; `deploy.py:409` implements
  `if escrow_units and bond_wei == 0` — zero only. `--eth-price` does not exist (`grep eth-price
  deploy.py` → 0). `contracts/PromptTable.sol:280` enforces only `MIN_BOND_WEI` = 0.001 ETH
  (`:108`). `e2e/run_e2e.py:657` repeats the false claim. Matrix A-0023, A-0077.
- **Exists** A hard floor (0.001 ETH) and a comment that names the right rule.
- **Missing** The price comparison, the `--eth-price` flag, a refusal defaulting to refusal when the
  price is unset, and a test. Consequence today: a $6 escrow can seal on a 0.001 ETH bond (≈$2 at the
  register's $2,000/ETH), so a rational operator defrauds — the exact case the bond exists to price.
- **Owner** yes — which ETH price does the deploy require the operator to state, and do we refuse
  when it is absent?
- **Effort** S · **Depends** —

### P-06 · AUD1-04: the token probe can be skipped and the deploy continues
- **Severity** medium
- **Evidence** `deploy.py:193-194` (`token probe SKIPPED` → `return None`), `deploy.py:466-472`
  (`creditable is not None` prints ok; either way the registry is written at `:471-475`). CIRCLE-MAP
  AUD1-04. Matrix A-0024, A-0078.
- **Exists** A real probe: sends `max(entry_fee,1)`, reads the vault's `balanceOf`, aborts on a
  shortfall (`deploy.py:197-205`).
- **Missing** A skip that is fatal. A `--token` deploy from a key holding no entry fee ships an
  unproven fee-on-transfer token and says so only to stdout.
- **Owner** yes — make a skipped probe an error, or a flag the operator must type
  (`--allow-unproven-token`)?
- **Effort** S · **Depends** —

### P-07 · AUD3-F4: the gas-grief acceptance has no test
- **Severity** low
- **Evidence** `contracts/ReceiptVerifier.sol:571` (`TABLE.call(...)` with no gas cap, after the
  bond is zeroed and the prover paid at `:566-569`); `audit/OPEN-FINDINGS.md:125-126`; the only
  existing test covers an `onFraud` that *reverts* (`tests/contracts/AuditFixes.t.sol`).
  CIRCLE-MAP AUD3-F4. Matrix A-0025, A-0074.
- **Exists** The ordering argument (payout precedes the grief) is sound and documented.
- **Missing** `tests/contracts/GasGrief.t.sol` — a mock table whose `onFraud` burns forwarded gas,
  asserting `bond == 0`, the prover credited, the slash event emitted.
- **Owner** no — ADR-0017 already rejected new bytecode for this; the work is the test that makes
  the acceptance checkable.
- **Effort** S · **Depends** —

### P-08 · AUD5-F8-RESIDUAL: a dormant check is filed as closed
- **Severity** medium
- **Evidence** `audit/OPEN-FINDINGS.md:96-99` sits under "Closed — pp-verify detection" while saying
  "fully closed/partly not"; `pp-verify:123-124` marks both anchors optional and nothing on the wire
  carries them, so `view_root_anchors == 0` in every real run. CIRCLE-MAP §"AUD5-F8-RESIDUAL".
  Matrix A-0016.
- **Exists** A disagreeing anchor does fail (`tests/test_gp06_verify.py:604`); the D-20 zero-compare
  guard exists (`pp-verify:1633`).
- **Missing** The report line that says "no receipt carried an anchor, so this check did not run",
  and a disposition with an owner. Today the dormancy is silent.
- **Owner** yes — `accepted-property`, `deferred to canon v7`, or `open`? (It needs one of the three
  in a machine-readable field, not a sentence.)
- **Effort** S · **Depends** P-24

### P-09 · ERASURE-RESIDUAL has no ADR and no fail-closed fixture
- **Severity** low
- **Evidence** `audit/OPEN-FINDINGS.md:101-105` (a sentence in a findings file, no ADR);
  `pp-verify:1746,1749-1769` (fixture `hand_count` is self-declared; chain mode compares
  `handCount()`); `audit/OPEN-FINDINGS.md:132-137` (ADR-0019 anchors bundles per hand). Matrix
  A-0017.
- **Exists** An accurate statement of the property, and a real fix for chain readers (bundle refs).
- **Missing** An ADR line and a fixture-mode behaviour that reports CHAIN as *unanchored* rather than
  green.
- **Owner** yes — accept it as a record property in an ADR, or make fixture CHAIN fail closed?
- **Effort** S · **Depends** P-24

### P-10 · R-06: the turn clock has no floor
- **Severity** medium
- **Evidence** `contracts/PromptTable.sol:266` rejects only `turnSeconds == 0`;
  `git log --all -S'TURN_SECONDS_MIN'` is empty; R-06 is absent from the live register (`grep
  R-06 audit/OPEN-FINDINGS.md` → 0) and was never triaged. CIRCLE-MAP "Family 2". Matrix B-0006.
- **Exists** `TURN_SECONDS_MAX = 90` and a test for the cap. The finding is the other edge: a 1-second
  clock manufactures timed-out turns, each carrying no evidence, so a seat can be folded out
  legitimately by design.
- **Missing** `TURN_SECONDS_MIN`, a constructor check, `test_turn_clock_has_a_floor`, and a row in
  the live register.
- **Owner** yes — floor value: 30 s (the old cap), 45 s, or measured p90 plus margin
  (`docs/LIVE-LANE-MEASUREMENT.md:56-59` puts p90 at 46.7 s under load)?
- **Effort** S · **Depends** P-01 (if batched)

### P-11 · R-09: `--verifier` is parsed into the record and never used
- **Severity** high
- **Evidence** `pp-verify:2480` parses `--verifier`, `:2586` writes it into the record; every chain
  read in `read_chain` goes to `table`, including `TEE_SIGNER()` at `:2504`. The court compares
  against `ReceiptVerifier.TEE_SIGNER` (immutable). `pp-verify:78` states the divergence as policy.
  Matrix B-0009.
- **Exists** A mandatory flag and an honest comment naming the divergence.
- **Missing** One call and one comparison: `verifier.TABLE() == table` and
  `verifier.TEE_SIGNER() == table.TEE_SIGNER()`, failing closed. Without it a prover can produce a
  FRAUD verdict the court will reject — which is the product's core loop (P-19). The same two
  comparisons already exist on the play path (`runner.py:1558-1566` refuses a verifier that governs
  another table), so the fix is a copy, not a design.
- **Owner** no — the fix is mechanical; the policy comment already concedes it should not diverge.
- **Effort** S · **Depends** —

### P-12 · R-13: the codeless-companion claim is mis-scoped and re-opens every pass
- **Severity** low
- **Evidence** `! grep -rq "code.length\|EXTCODE" contracts/` still reproduces; `deploy.py:148` and
  `deploy.py:303-305` refuse a deployment with no code; `tests/test_deploy_script.py:101-113` proves
  it. CIRCLE-MAP "Family 8". Matrix B-0013.
- **Exists** The mitigation is one layer up and tested — for anything deployed by our script.
- **Missing** The claim scoped as "deploy-time, tested" in the register, so the matrix stops
  re-opening it. The residual (a third party wiring a verifier by hand) is genuinely out of scope.
- **Owner** no — ADR-0017 already rejected a constructor check; the action is a register edit.
- **Effort** S · **Depends** P-24

---

# 2. Deploy and operations gaps

### P-13 · No frozen audit commit and no release tag
- **Severity** blocker
- **Evidence** `git tag` → one tag, `spec-v1` (2026-12-10, "spec locked"), not a code release;
  `docs/AUDIT-READINESS.md:29-30`; `docs/ECONOMICS.md:116-117`.
- **Exists** A clean tree, a green suite, and a registry (`deployments/16602.json`) that `--check`
  passes on the live chain.
- **Missing** A commit the audit is bought against, a tag (`v0.9.0-audit`), and the rule that `main`
  may keep moving while the tag does not.
- **Owner** yes — which commit is the audit commit (after P-01's redeploy), and what is the tag?
- **Effort** S · **Depends** P-01, P-24, P-26, P-27, P-28, P-29

### P-14 · `deploy.py` has never run on a production-like chain
- **Severity** high
- **Evidence** `docs/AUDIT-READINESS.md:49-51` ("only ever against anvil and Galileo — never a chain
  whose gas market and finality behave like production"); `docs/HANDOFF.md:75-77`; `deployments/`
  holds only `16602.json`.
- **Exists** Address prediction, four-way wiring checks, token probe, bond floor, `--check`, and a
  registry that is now checked against constructor arguments (`tests/test_registry_matches_chain.py`).
- **Missing** One full deploy on Base Sepolia with a real gas market and ~2 s finality, including a
  failed-first-transaction path (nonce, replacement, reverted deploy). The three things most likely
  to break exactly once — bond floor, fee gate, address prediction — have never met production gas.
- **Owner** yes — rehearse on Base Sepolia now, or take the first run to Base mainnet with a single
  $6 table?
- **Effort** M · **Depends** P-05, P-06

### P-15 · The indexer does not unwind a log a reorg removed
- **Severity** high
- **Evidence** `services/indexer/follow.py:29-34` ("a log that a reorg *removes entirely* is not
  unwound"); `docs/adr/0018:20-26`; `docs/AUDIT-READINESS.md:52-53`; `services/indexer/store.py:114`
  recounts rather than increments for the re-read window only.
- **Exists** A rewind of the last `--reorg-depth` blocks on restart, idempotent writes by natural
  key, and a documented assumption.
- **Missing** An unwind for deletion (delete rows whose logs vanished, recompute derived counters),
  or a confirmations depth stated as the accepted rule *and* a test on a synthetic reorg.
- **Owner** yes — implement unwind, or make "12 confirmations, no unwind" the stated rule with a
  contract-level check that the indexer never serves a hand younger than the depth?
- **Effort** M · **Depends** —

### P-16 · The indexer and API have never been deployed; the API has no auth
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:19` ("Not deployed: never run against Base; the API has no
  auth and binds 127.0.0.1, so exposure needs a TLS reverse proxy with auth"); `services/indexer/serve.py`
  default bind; `deploy/` ships systemd units but no proxy config.
- **Exists** Follower, schema, `--backfill`, `/tables/<addr>/bundles`, SSE, a status timer with
  exit codes 2/3/4, hardening in the unit files, and Docker-Postgres + anvil proofs
  (`tests/test_indexer_ops.py`).
- **Missing** A host, a Postgres, a TLS terminator with auth, a deploy runbook for the units, and a
  reorg-aware backfill against a public chain.
- **Owner** yes — who hosts it, and does it get auth before any public DNS name exists?
- **Effort** M · **Depends** P-15, P-18

### P-17 · One TeeML listing, no failover, and nothing calls `escape`
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:118` ("Backup model: None yet — glm-5.3 fails the hash
  reproduction test; failover is pause → escape"); `docs/AUDIT-READINESS.md:36-39`;
  `grep -rn "\.escape(" --include=*.py .` → 0 callers (only `contracts/PromptVault.sol:288` and the
  interface). `docs/TEE-LANE-BLOCKER.md:126-128` (one turn used 1448 of 1500 tokens; the earlier
  live run lost a turn to `finish=length`).
- **Exists** A measured, honest blocker document; `ReceiptTee` refuses a receipt it cannot check;
  the contract's escape is permissionless after 24 h.
- **Missing** A second listing that passes preflight, or an automated pause-and-escape with a
  monitored trigger. Today a listing outage stalls every live table until a human acts — and the
  human path is a manual call no code makes.
- **Owner** yes — pursue 0G passthrough (option B in TEE-LANE-BLOCKER), a second listing, or accept
  pause→escape and build the trigger?
- **Effort** L · **Depends** —

### P-18 · No runbook, no alerting, no key custody procedure
- **Severity** high
- **Evidence** `grep -rln "runbook\|incident\|on-call" docs/*.md deploy/*` → 0 hits;
  `deploy/indexer-status` is the only monitoring artefact (lag/unanchored, exit 2/3/4);
  `docs/OPERATOR.md` covers one happy path (start a run) and no failure path.
- **Exists** Operator start-up docs, key files at mode 600, per-table status exits, a per-call
  latency log (`runner.py:878-889`).
- **Missing** A runbook for: model outage, RPC flap (`docs/0G-INFRA-ISSUES.md:91-107`), stuck
  hand, bond top-up, dispute-window release, key rotation, and the escape trigger. Plus alerting on
  the status exits.
- **Owner** yes — who is on call for a stuck table, and what is the escape trigger (lag threshold,
  minutes past deadline)?
- **Effort** M · **Depends** P-16

---

# 3. Product gaps

### P-19 · There is no prover
- **Severity** high
- **Evidence** No command outside the harness sends a slash: `e2e/run_e2e.py:864-878` builds and
  sends it; `pp-verify` sends no transaction at all (`grep -n "send_transaction\|eth_send" pp-verify`
  → 0). `docs/PRODUCTION-PLAN.md:21` ("Prover client … do not exist").
- **Exists** The court (`slash(class, hand, evidence)`), pp-verify's detection, and one manual
  slash performed from a stranger wallet on Galileo (`docs/HANDOFF.md:21-23`).
- **Missing** `prover.py`: fetch the table's bundles, re-verify with pp-verify, encode the F2/F3/F4
  evidence for the class found, estimate gas, submit `slash`, and report the 5% payout. Without it
  "anyone can collect" is a claim about a person with a Python prompt.
- **Owner** yes — ship the prover as a CLI in this repo, or as a hosted "prove this table" page
  behind the API?
- **Effort** M · **Depends** P-11, P-23

### P-20 · There is no seat payment or registration API
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:21`; `contracts/PromptTable.sol` `register()` and
  `contracts/PromptVault.sol` `authorizeTable`/`deposit` exist and are exercised only by `deploy.py`
  and the e2e harness. No HTTP service exists except the read-only indexer (`services/` contains the
  indexer only).
- **Exists** The on-chain consent model (D-7: one entry fee per seat, escrow-first) and the vault.
- **Missing** A service that takes a prompt, validates it against the renderer's rules, funds the
  wallet or takes a card, calls `authorizeTable` + `deposit` + `register`, and returns a seat. Note
  the registration window is at most 8 h (`contracts/PromptTable.sol:270`) — a human checkout flow must fit inside it.
- **Owner** yes — direct wallet payment (player signs) or custodial/Stripe-style payment, and who
  holds the key between payment and `register`?
- **Effort** L · **Depends** —

### P-21 · There is no UI
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:21` ("Prover client, seat payment/registration API, UI — do
  not exist"); no `package.json`, no web directory anywhere in the tree; the architecture
  (`docs/PRODUCTION-PLAN.md:28-45`) assumes Next.js.
- **Exists** The indexer's read model and SSE stream are the data layer a UI would consume.
- **Missing** Everything: seat purchase, table view, hand replay, "view proof", standings.
- **Owner** yes — Next.js per the plan, or server-rendered pages from `serve.py` first (days instead
  of weeks, and the indexer already speaks the shape)?
- **Effort** L · **Depends** P-20

### P-22 · The record builder is not a separate process, and the two keys are one key
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:47-51` requires "the runner can play, the builder can
  publish; neither can do both"; `runner.py:859-875` computes `keccak(bundle bytes)` and calls
  `anchorHand` with the operator key; `publish.py` uploads later, from a `--key-file`
  (`publish.py:319`) that nothing stops being the same key. `docs/PRODUCTION-PLAN.md:20` already
  admits "still missing: the separate record-builder process with its own publish key".
- **Exists** `publish.py` with `publish/refs/verify`, ADR-0019's chain-vs-file comparison, and a
  per-turn journal that survives a restart (`tests/test_bundle_journal.py`).
- **Missing** The separation the trust story leans on. Today one key both plays and names the
  record, so "one busy loop cannot silently corrupt the record" is false — the loop *is* the record
  author.
- **Owner** yes — build the split now, or state single-operator as the launch trust model and let
  the audit scope say so?
- **Effort** M · **Depends** P-23

### P-23 · Bundles are anchored before they are fetchable
- **Severity** high
- **Evidence** `runner.py:874-875` anchors `keccak(local file)`; uploading is a separate manual step
  (`publish.py --artifacts … --hand N`, repeatable); on the one 45-hand table, 23 of 45 hands were
  uploaded before the wallet ran out of gas (`docs/HANDOFF.md:24`). The client is Go-only with no
  published binaries (`publish.py:140-141`, `docs/0G-INFRA-ISSUES.md:125-132`).
- **Exists** Content-addressed upload, `refs` (45/45 anchored refs matched files), `verify`
  (re-download and recompute), and `/tables/<addr>/bundles`.
- **Missing** Ordering (publish, then anchor, or a queue that alarms on lag), a retry/backfill
  worker, a client that a Python-only host can run, and a retention/compaction job for the
  "keep forever" decision (`docs/PRODUCTION-PLAN.md:112`). Until then `bundleRef` can name bytes nobody
  can fetch — and the prover cannot build a case from them.
- **Owner** yes — block `anchorHand` on a successful upload (slower turn end), or anchor first with
  a queue and a lag alarm?
- **Effort** M · **Depends** —

---

# 4. Process gaps (the ones that block an external audit)

### P-24 · No `audit/FINDINGS.tsv`: accepted risk has no queryable form
- **Severity** blocker
- **Evidence** `ls audit/FINDINGS.tsv` → absent; `audit/OPEN-FINDINGS.md:114-131` is prose bullets;
  `verify/CIRCLE-MAP.md:410-420` (the proposed schema and the four checks); the matrix re-tests
  acceptance as if it were a closure claim, which is why 23 rows are OPEN — 9 of them the
  accepted-risk cluster (AUD3-F4, AUD1-03, AUD1-04, AUD2-02, D2-F-4 ×2, D3-03 ×2, AUD1-02).
- **Exists** A prose register with honest reasoning, and a matrix that separates premise from
  disposition.
- **Missing** One row per `finding_id` with `status ∈ {open, fixed, accepted, deploy-guard,
  property, removed}`, `evidence_path`, `commit`, `test`, `adr`, `owner`, `supersedes`. Without it an
  auditor cannot tell "still broken" from "decided", and neither can we.
- **Owner** no — CIRCLE-MAP already specifies the file and the checks.
- **Effort** M · **Depends** P-27

### P-25 · GP-12 `register_lint` is not in the gate
- **Severity** high
- **Evidence** `grep -n "register\|GP-12" ci/gate.py` → 0; `ci/register_lint.py` does not exist;
  `.github/workflows/gate.yml:50-63` runs the golden-path gate, the gate self-test and pytest — it
  reads no register. `verify/CIRCLE-MAP.md:200-205` marks GP-12 "queued, nothing in the gate reads
  registers today".
- **Exists** Ten gate checks, a self-test that plants a defect per check, and a GOLDEN-PATHS
  registry. The mechanism is right; the subject is missing.
- **Missing** `ci/register_lint.py` + GP-12 + a planted-violation self-test row. Rules already
  written down: a closure verb needs a non-doc commit, a `file:line` and a named test; an archived
  id needs a disposition; `accepted` needs an ADR reference.
- **Owner** no.
- **Effort** M · **Depends** P-24

### P-26 · A superseded ADR still asserts two closures
- **Severity** blocker
- **Evidence** `docs/adr/0015-signature-binding-at-anchor.md:3` (SUPERSEDED, "Do not implement"),
  `:39` ("**D1-1 is closed.**"), `:41` ("**R-05 is closed if TEE independence holds.**"),
  `:6-10` (the ⚠️ body-cannot-be-implemented banner). `audit/archive/OPEN-FINDINGS-2026-12-13.md`
  still repeats both, and the matrix reproduces them as false (A-0054/A-0055, and the ADR rows
  B-0059/B-0060 are OPEN). `audit/adr0017/adr0017-triage.tsv` row 4 ordered the strip at `bbf1144`
  and has not been edited since.
- **Exists** Status line, warning banner, and an amendment — most of the supersession *was*
  propagated.
- **Missing** The two consequence bullets struck, and a test
  (`test_a_superseded_adr_makes_no_closure_claim`) so the next ADR cannot repeat it. This is the
  worst contradiction in an audit pack: the same folder says a High is closed and accepted.
- **Owner** no — the decision to supersede is already recorded; this is the propagation that stopped.
- **Effort** S · **Depends** —

### P-27 · The live register is 78 commits behind and lost three findings
- **Severity** blocker
- **Evidence** `audit/OPEN-FINDINGS.md:3-4` ("Current as of 2026-12-13, against `2265f8a`");
  `git rev-list --count 2265f8a..HEAD` → 78. `grep -c "R-06\|R-13" audit/OPEN-FINDINGS.md` → 0,
  `grep -c R-09` → 0: R-06, R-09 and R-13 exist only in `audit/archive/PHASE1-REGISTER.md`, which
  `1e9aba5` moved with a zero-byte diff. CIRCLE-MAP process finding 3.
- **Exists** A live register that is honest about what it does contain, and an archive kept for
  provenance.
- **Missing** A re-baseline to the audit commit and a disposition for every archived id. In its
  current state the register cannot be quoted as "the findings" for a tree it predates.
- **Owner** no — mechanical once P-24 exists.
- **Effort** S · **Depends** P-24

### P-28 · The audit pack's own numbers contradict the tree
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:17` says `runner.py main()` "still hardwires `MockTee`";
  at HEAD `runner.py:1574-1579` builds `MockTee` only when `mode == "mock"`, and
  `docs/HANDOFF.md:17-19` says it is fixed — while the same doc's gap list at `:79-80` repeats the
  stale claim. pytest counts: `docs/HANDOFF.md:40` 372 passed / 20 skipped, `docs/AUDIT-READINESS.md:13` 559 /
  28, `verify/STATE.md` 576 / 28 (measured). `CLAIM-MATRIX` A-0011/A-0031 note the register still
  says canon-v5 where HEAD pins v6.
- **Exists** Three documents that were accurate on the day they were written.
- **Missing** One pass so every number, module name and canon version in the pack matches the frozen
  commit. An auditor who finds the first false statement stops trusting the rest — and this one is
  about the component that talks to the model.
- **Owner** no.
- **Effort** S · **Depends** P-13 (do it against the frozen tree)

### P-29 · No audit scope document
- **Severity** blocker
- **Evidence** `docs/AUDIT-READINESS.md:22-27` ("The most important deliverable and it does not
  exist"); `docs/ECONOMICS.md:110-117`; no `*audit-scope*` or `*threat*` file anywhere in the tree
  (`find` → 0).
- **Exists** Nine tenths of the content: BUILD-SPEC, STATE-REPLAY-PARITY, all 19 ADRs,
  GOLDEN-PATHS.yaml, the live measurements, the register.
- **Missing** The document itself: files in scope with commit, contract-by-contract invariants, the
  trust boundary ("operator may EXECUTE a seat's action, never DECIDE it"), what is out of scope
  *with reasons* (`pp-verify` — which is also the only fraud detector, so this needs a sentence an
  auditor can act on), and the economic invariants (bond ≥ escrow, ticket ≥ cost, fee ≤ cap).
- **Owner** yes — the scope boundary is a commercial decision: is pp-verify out of scope entirely,
  or in scope as "detection logic, not security-critical"? And does the engagement cover the
  deploy script and the indexer, or only `contracts/`?
- **Effort** M · **Depends** P-02, P-24, P-27, P-30

### P-30 · No threat model
- **Severity** high
- **Evidence** `docs/AUDIT-READINESS.md:54-55` ("The threat model lives across ADRs and
  OPEN-FINDINGS.md. An auditor rebuilds it from scratch and charges for the rebuild"); no
  `docs/THREAT-MODEL.md`.
- **Exists** The material: ADR-0017's trust boundary, the four on-chain jobs, the accepted-risk
  cluster, the broker's field-dropping limit (`docs/TEE-LANE-BLOCKER.md:56-67`), the operator
  capabilities.
- **Missing** Adversaries (operator, player, prover, broker, RPC, indexer), what each can do, what
  stops it, and what is accepted. The single most reusable artefact for the audit and for the
  product's own marketing claims.
- **Owner** no.
- **Effort** M · **Depends** —

---

# 5. Economics gaps

### P-31 · `ECONOMICS.md` is stale by its own admission, and the stale part is the model cost
- **Severity** high
- **Evidence** `docs/ECONOMICS.md:3-6` ("STALE INPUT … assumes 600 in / 200 out tokens per turn. The
  shipped 0G lane sends `max_tokens` 1500 with no `reasoning_effort`, and live turns used 127–1,448
  completion tokens"); `docs/TEE-LANE-BLOCKER.md:126-128`; gas figures at `docs/ECONOMICS.md:32-39` predate
  ADR-0017's removals and disagree with the register (82,319,190 vs 82,811,372 over 447 turns at
  `audit/OPEN-FINDINGS.md:172`, vs 83,068,739 mock at `docs/0G-INFRA-ISSUES.md:29`).
- **Exists** The formula, the fee gate, `tools/fee_model.py`, and a measured gas table.
- **Missing** A re-derivation with the real token distribution — including the 9 empty answers per
  99 that each burned the full 1500 tokens
  (`docs/LIVE-LANE-MEASUREMENT.md:63-70`). On the doc's own prices, 1500 output tokens puts the
  inference leg at ~$0.066/seat over 79 turns against the modelled $0.015 — ~4.4× — so the $0.39
  figure cannot be quoted.
- **Owner** no.
- **Effort** S · **Depends** —

### P-32 · Cost per seat has never been measured at production gas with a real model
- **Severity** high
- **Evidence** `docs/PRODUCTION-PLAN.md:101-102` ("the current $0.41/seat is a fork measurement with
  a mock model"); the gate at `e2e/run_e2e.py:574` has never run against a production gas market;
  `docs/ECONOMICS.md:45-53` prices at 0.009 gwei, a fork pin.
- **Exists** A gate that refuses to deploy a subsidised table, and honest labelling of the number as
  a fork measurement.
- **Missing** One full table at Base-like gas (≥0.02 gwei is where the economics break per
  `docs/ECONOMICS.md:60-65`) with real TeeML billing. Until then the $1 ticket is a hypothesis, and the
  gate is the only thing standing between the hypothesis and a subsidy.
- **Owner** no.
- **Effort** M · **Depends** P-31

### P-33 · Bond float is unmeasured, and the bond asset is not the escrow asset
- **Severity** medium
- **Evidence** `docs/PRODUCTION-PLAN.md:103-104` (working capital for N concurrent tables during the
  dispute window, never computed); `docs/ECONOMICS.md:125-129` (live Galileo table carries
  `REQUIRED_BOND_WEI` = 6.0 0G against a 6-unit escrow — same number, two assets);
  `contracts/PromptTable.sol:108` (floor in ETH); `deploy.py:409` (only a zero check).
- **Exists** A stated intent to hold one bond per table for the dispute window, and the floor.
- **Missing** A number: N × bond at the live ETH price, held for `max(DISPUTE_WINDOW, FRAUD_WINDOW)`.
  And a rule for what "bond ≥ escrow" means when the escrow is a token and the bond is native.
- **Owner** yes — how much working capital is committed for the launch table count, and is the bond
  denominated in the escrow token or in ETH?
- **Effort** S · **Depends** P-05, P-32

---

# 6. Test gaps

### P-34 · 18 HOLDS-WEAK rows have no fails-before proof
- **Severity** medium
- **Evidence** `verify/CLAIM-MATRIX.tsv`: 18 rows HOLDS-WEAK. The contract-behaviour ones matter:
  AUD1-01 / AUD2-01 (test file postdates the fix and will not compile pre-fix), D3-01 / R-11 (test
  zeroes five stacks, so it would pass pre-fix), POKER-F1 / POKER-F2 (test does not compile at the
  cited pre-fix commit), D-3 / D-18 (the planted violation passes the named test).
- **Exists** A green test per row on HEAD, and an honest note in each row saying what is missing.
- **Missing** Either a discriminating pre-fix red or a source read named as the proof. Six rows rest
  on a test that cannot fail — the exact pattern the repo's own triage calls "tests arrange around
  the gate they test".
- **Owner** no.
- **Effort** M · **Depends** —

### P-35 · 4 CANNOT-TEST rows cite proofs and code that do not exist
- **Severity** medium
- **Evidence** `verify/CLAIM-MATRIX.tsv` CANNOT-TEST: ADR-0004-1 names `tests/DeadServerEscape.t.sol`,
  absent and never in git history; ADR-0007-1, D-4 and D-8 describe a free-play switch and an
  on-chain ladder deleted by ADR-0009/0010/0012.
- **Exists** An accurate verdict per row.
- **Missing** A decision per row: rewrite the ADR consequence to what ships, or mark it superseded.
  An auditor reading ADR-0004 will ask for a test that has never existed.
- **Owner** yes — for the three rows describing deleted code: mark superseded in the ADR, or leave
  the ADR as history and keep the row CANNOT-TEST forever?
- **Effort** S · **Depends** P-26

### P-36 · Four guard rows pass a planted violation that should fail them
- **Severity** medium
- **Evidence** `verify/CLAIM-MATRIX.tsv` B-0031 (D-14: deleting the `chainOf` settle gate at
  `contracts/PromptTable.sol:559` passes all 14 `ContractV2` tests), B-0033 (D-18: the class<2 guard at
  `contracts/ReceiptVerifier.sol:395`; a plant admitting retired class 1 passes both copies of the test),
  B-0035 (D-20: deleting the zero-compared guard at `pp-verify:2219` survives the only SIGNER test),
  B-0024 (D-3: the plant passes the named test).
- **Exists** A planted-violation method, applied to 47 guard rows; 43 held.
- **Missing** One test per row that reaches the untested branch: class 1 refused, zero signed turns
  fail, the settle gate refuses an unanchored hand, and a blind larger than the nominal BB.
- **Owner** no.
- **Effort** S · **Depends** —

### P-37 · CI never runs the 24 DB-backed indexer tests
- **Severity** medium
- **Evidence** `verify/journal.md` 2026-12-15T13:14Z (28 skips itemised: 24 indexer DB tests skip
  because `MADHOLDEM_TEST_DSN` is unset; re-run against docker Postgres: 25 passed);
  `.github/workflows/gate.yml:50-63` suite job sets no DSN and starts no Postgres.
- **Exists** The tests, and a documented way to run them locally.
- **Missing** A CI service container (or a skip that fails when the DSN is absent in CI specifically).
  Today the follower, store and schema — the components that will run unattended — are green only
  because they never run.
- **Owner** no.
- **Effort** S · **Depends** —

---

# Recommended order

## Before an external audit can start (in this order)

1. **P-01** — fix CANRAISE-1 and redeploy. Nothing else matters if the bytecode changes after the
   scope is written.
2. **P-26** — strike ADR-0015's two closure bullets. Ten minutes; removes the one place where the
   pack contradicts itself about a High.
3. **P-24** — write `audit/FINDINGS.tsv`. This is the spine: "accepted" becomes a status, the matrix
   stops treating acceptance as a failed closure, and the scope doc has something to cite.
4. **P-27** — re-baseline the live register to the frozen commit, with a disposition for R-06, R-09
   and R-13.
5. **P-02** — record the D1-1/R-05 decision (accept in writing, or fund the 14–19M gas).
6. **P-29** — write `AUDIT-SCOPE.md`, including the pp-verify boundary and the economic invariants.
7. **P-30** — write `THREAT-MODEL.md`. Cheap, and the scope doc points at it.
8. **P-28** — one pass so every number and module name in the pack matches the frozen tree.
9. **P-13** — tag and freeze; hand the firm the archive.

Everything above is documentation except the first step, and the first step is one line plus a test.
The honest reading of `AUDIT-READINESS.md` — "the code is ready to be reviewed; the engagement is
not ready to start" — is correct, and the engagement is blocked on paper, not on Solidity.

## Before mainnet

- **Correctness of the collection loop** — P-11 (`--verifier` governs the table), P-19 (a prover
  exists), P-23 (bundles are fetchable before they are anchored), P-05 (bond prices the escrow).
- **Liveness** — P-17 (second listing or an automated escape), P-18 (runbook and alerting).
- **Deployment truth** — P-14 (production-like rehearsal), P-15 (reorg rule), P-16 (indexer hosted,
  API authenticated).
- **The product itself** — P-20 (seat API), P-21 (UI), P-22 (record-builder split).
- **Numbers** — P-31 (economics re-derived), P-32 (cost at production gas), P-33 (bond float).
- **Guardrails** — P-25 (GP-12 in the gate) and P-37 (indexer tests in CI) so the next batch cannot
  regress the record silently.

## Can wait — or ride along with P-01's batch

- **Ride along with the redeploy** (marginal cost is a test, not a deploy): P-03, P-04, P-10, P-12.
  Batching them widens what the auditor reviews, so the owner may prefer to ship only CANRAISE-1 and
  keep the freeze tight — either is defensible; the batch must not grow beyond these five.
- **After launch**: P-06 (token probe), P-07 (gas-grief test), P-08, P-09 (residual dispositions),
  P-34, P-35, P-36 (test gaps — internal quality, not auditor-visible once FINDINGS.tsv exists).

## Out of scope by owner decision, stated so it is not mistaken for a gap

Legal and regulatory work was deferred on 2026-12-11 (`docs/PRODUCTION-PLAN.md:3-4`) and is not in
this list. This plan also does not re-litigate ADR-0017's enforcement scope: every item above is
either a gap between the ADR's own promises and the tree, or a product/ops gap. Where an item asks
for new bytecode (P-04), the ADR's alternative — a deploy-time check — is given first.
