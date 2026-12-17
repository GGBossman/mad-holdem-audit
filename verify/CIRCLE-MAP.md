# CIRCLE-MAP: reopened finding -> causing fix -> why -> guard

_(Phase 2)_

## Accepted-risk cluster

Read-only pass at HEAD `0294bf2`, 2026-12-15. The live register's own header says
"Current as of 2026-12-13, against `2265f8a`"; HEAD is 78 commits later, so every acceptance
below was re-checked against HEAD code rather than the register's stated baseline. Verdicts:
**(a)** explicit and current, **(b)** explicit but superseded, **(c)** implicit/undocumented.

| Finding | Accepted? | Where | Enforcement today | Guard that would make it real |
|---|---|---|---|---|
| AUD3-F4 | a | ADR-0017 L87-89; register L125-126 | ordering in `_forfeit` | gas-burning `onFraud` test |
| AUD1-03 | a, overstated | ADR-0017 L87-89; register L123 | floor only (`MIN_BOND_WEI`) | `deploy.py` bond-vs-escrow refusal |
| AUD1-04 | a, bypassable | ADR-0017 L87-89; register L124 | `token_probe`, skippable | make a SKIP fatal |
| AUD2-02 | a | ADR-0017 L85-86; register L121 | none | clear `inProgress` + test |
| D2-F-4 / D3-03 / AUD1-02 | a, convention only | ADR-0017 L87-89; register L127-128 | none (script always builds fresh) | `PromptVault.open` one-table check |
| AUD5-F8-RESIDUAL | c, mis-filed as Closed | register L96 (under "Closed") | optional compare, never fires | report `view_root_anchors == 0` |
| ERASURE-RESIDUAL | c | register L101-105; no ADR | fixture `hand_count` only | refuse fixture CHAIN as a pass |

### AUD3-F4 — `_forfeit` uncapped `TABLE.call` (Info) — (a)

- Acceptance: ADR-0017 L87-89, "AUD3-F4 (prover gas grief) ... deploy-time or accepted. No
  contract code."; register L125-126. Unamended since `bbf1144` except the `showCard` rewrite
  (`9157ba6`), which does not touch this line. Current.
- HEAD: `ReceiptVerifier._forfeit` zeroes `bond`, credits `penalties[TREASURY]`, pays the prover,
  **then** `TABLE.call(abi.encodeWithSelector(...onFraud))` with no gas cap. The payout therefore
  precedes the grief: a hostile `onFraud` can burn the 63/64 it is forwarded, costing the prover
  gas, never the slash. The prover also chooses the outer gas limit, so the 1/64 residue is
  theirs to size.
- Missing piece: the only tests cover an `onFraud` that *reverts* (`tests/contracts/AuditFixes.t.sol`
  `test_a_failed_on_fraud_does_not_block_the_slash`). Nothing exercises the burn.
- Guard: `tests/contracts/GasGrief.t.sol` — a `MockRefereeTable` whose `onFraud` loops until it
  exhausts forwarded gas; assert `slashed()`, `bond == 0` and the prover's credit after the call.
  (Capping the forward gas `TABLE.call{gas: 200_000}` would close it too but is new bytecode, which
  ADR-0017 rejects for an accepted limit.)

### AUD1-03 — `MIN_BOND_WEI` 0.001 ETH adequacy (Low) — (a), but the acceptance overstates what ships

- Acceptance: ADR-0017 L87-89, "AUD1-03 (bond size) ... deploy-time or accepted"; register L123.
- HEAD: `PromptTable.sol:108` `MIN_BOND_WEI = 0.001 ether`; L280 is the only use —
  `entryFee > 0 && requiredBondWei < MIN_BOND_WEI`. `seal()` L345 compares the posted bond to
  `REQUIRED_BOND_WEI`, i.e. to the constructor argument, so a 6,000,000-unit escrow still seals on
  a 0.001 ETH bond. The comment at L277-279 concedes no oracle, but frames the shortfall as "the
  operator's own risk"; the actual loser is the stranger whose 5% no longer pays for the proof, so
  the rationale is stated in the wrong direction.
- Two comments claim a guard that does not exist:
  - `deploy.py:405-407` — "the only honest comparison is a price: refuse a bond below one entry fee
    per seat in ETH terms unless the operator states the ETH price explicitly", implemented four
    lines later as `if escrow_units and bond_wei == 0` (zero only). `--eth-price` does not exist.
  - `e2e/run_e2e.py:657` — "seal() refuses a paid table below ENTRY_FEE * SEATS". The contract does
    not; it compares to `REQUIRED_BOND_WEI`. Only the native lane happens to satisfy it by setting
    `table_bond = entry_fee * SEATS` (`abae4fd`, owner rule 12-14).
- Guard: `deploy.py` refuses unless `bond_wei * eth_price >= entry_fee_usd * SEATS`, defaulting to
  refusal when `--eth-price` is unset, with a test beside
  `test_deploy_refuses_a_bond_below_the_contract_floor`; and correct the e2e comment. Today the only
  bond test is the 0.001 ETH floor.

### AUD1-04 — fee-on-transfer (Low) — (a), guard exists and is skippable

- Acceptance: ADR-0017 L87-89; register L124. Current.
- HEAD: `deploy.py:178-205` `token_probe` sends `max(entry_fee,1)` then reads the vault's
  `balanceOf` and `SystemExit`s if the balance moved less, naming AUD1-04. Runs at L466 before the
  registry is written. Real guard, no bytecode.
- Bypass: when the deployer cannot fund the probe the function returns `None` and prints
  `token probe SKIPPED`; `main()` (L466-468) continues and writes the registry. A `--token` deploy
  from a key holding no entry fee therefore ships an unproven token — the exact state the
  docstring calls "worse than one that admits the gap", admitted to stdout and nothing else.
- Guard: treat `creditable is None` as fatal when `--token` names a real token (override only by an
  explicit `--allow-unproven-token`), or probe a dust amount the deployer always holds.

### AUD2-02 — `settleAbandoned` never clears `inProgress` (Low) — (a), and the acceptance is accurate

- Acceptance: ADR-0017 L85-86, "AUD2-02, a finished table still accepts a turn: no fix. No money
  moves, and only the operator's own record is affected."; register L121. Explicit and current —
  this is a decision, not an undocumented side effect.
- HEAD: `settleAbandoned` (L600-614) sets `Finished` and refunds, and writes no `inProgress`;
  `act()` guards only `msg.sender`, `inProgress`, `actor`, `deadline`. Bounded tighter than the
  finding says: `startHand()` requires `Sealed`/`Playing`, so exactly **one** further hand can be
  finished (it writes `chainOf[hand]`, `handCount++`) after `TableAbandoned(handCount)` named the
  older count; `settle()` is then blocked by state, so no payout or fee can follow. The hand's
  `act()` returns true against a refunded escrow.
- Guard: `_h.inProgress = false;` in `settleAbandoned`, plus
  `test_act_after_settle_abandoned_reverts` in `AbandonedTable.t.sol`. No such test exists — the
  suite arranges around it by ending the hand first (matrix note A-0082).

### D2-F-4 / D3-03 / AUD1-02 — shared-vault stranding (Low) — (a), but the rule is a convention

- Acceptance: ADR-0017 L87-89, "DELTA-2 F-4 (shared vault): deploy-time or accepted ... No contract
  code"; register L127-128; `deploy.py:19-20` states the rule in its header.
- HEAD: `PromptVault.open` (L112-124) refuses only the *same* table twice (`AlreadyOpen`); a second
  table opens its own escrow and pays in. `ReceiptVerifier.canFinalize` (L306-312) returns false for
  `table != TABLE`, so once the second table settles its escrow can never release — but
  `escape(table)` (vault L288) is permissionless after `ESCAPE_DELAY`, so the stranding is
  **post-settlement only**. That is exactly AUD1-02's "no exit after settlement" and narrower than
  the register's "a second table escrow" reads.
- "which the deploy path already does" is true by construction, not by check: `deploy.py` has no
  `--vault` flag and CREATEs a fresh vault every run (L417). Nothing refuses a hand-built
  `PromptTable(existingVault)`, and `ci/gate.py` has no bond/vault/escrow check at all.
- Guard: one line in `PromptVault.open` — `if (table != IFinalityJudge(REFEREE).TABLE())
  revert NotTable();` (needs `TABLE()` on the judge interface) — which makes the deploy rule
  bytecode-true for any deployer. Bytecode-free fallback: a `deploy.py` assertion plus a
  GOLDEN-PATHS entry, which still binds only the shipped script.

### AUD5-F8-RESIDUAL — optional `view_root`/`turn_nonce` anchors — (c), mis-filed as Closed

- No ADR mentions `view_root` or the residual (zero hits across `docs/adr/`). The live register
  files it under **"Closed — pp-verify detection"** (L96) while the bullet itself says "fully
  closed/partly not" — a false closure by placement, denied by its own sentence.
- HEAD: `pp-verify` L123-124 documents both as optional; L1012-1016 read them when present;
  L1490-1509 count `view_root_anchors` and fail on disagreement. Nothing on the wire carries them,
  so the counter stays 0 and the check is dormant in every real run.
- Version drift in the acceptance text: the register says "gone from the wire body (canon-v3)";
  `docs/canon-v4.txt:15` says v3's body carried them and v4 removed them, which is what
  `pp-verify:1012`'s comment says. The register's version is wrong.
- Guard already written: `tests/test_gp06_verify.py:604` (disagreeing anchor fails) and `:611`
  (matching anchor passes). What is missing is the zero-anchor case: emit
  `view_root_anchors=0` and have the report name it as not examined in live mode (standing rule
  D-20), so the dormancy is stated rather than silent. An anchored root in the body is a canon v7
  change, not a fix.

### ERASURE-RESIDUAL — fixture erasure is indistinguishable from a shorter game — (c)

- No ADR. Only the register, L101-105: "Residual, stated rather than hidden ... a property of what
  the record is, not a bug to fix." That is an assertion in a findings file, not an accepted
  decision; it is not in "Closed by ADR-0017" and cites no ADR.
- HEAD, and narrower than stated: `pp-verify` takes `hand_count` from `handCount()` in chain mode
  (L2499, L2599) and compares it to the hands carried (L1749-1769), so a total erasure is caught
  whenever the verifier reads the chain. The residual holds only in fixture mode, where
  `hand_count` is a self-declared record field — which L1746 already says ("the count alone cannot
  prove a self-consistent deletion was not edited"). ADR-0019 supplies the external anchor that
  closes it (`bundleRef = keccak(file bytes)` per hand, `settle` refuses a missing ref), but only
  for a chain reader.
- Guard: make the fixture path report its CHAIN pass as *unanchored* rather than green — fail
  closed or name the gap (D-20). The property is real; the acceptance belongs in an ADR line, not a
  sentence in the register, because the register is what a stranger reads to know what was decided.

### Cluster reading

- Nothing here is a false closure claim except AUD5-F8-RESIDUAL's placement under "Closed"; the
  rest are correctly OPEN because ADR-0017 accepted them, and the matrix's `result` column is about
  the *premise*, not the disposition.
- Three of the five accepted items (AUD1-03, AUD1-04, shared vault) are accepted *because* a deploy
  guard answers them; two of those guards are weaker than the comment above them implies
  (AUD1-03: not implemented; AUD1-04: skippable). The acceptance is sound; its enforcement is not
  yet what the file says it is.
- The two residuals have no ADR at all. AUD5-F8-RESIDUAL is filed as closed while saying it is not;
  ERASURE-RESIDUAL is real but only in fixture mode.

---

# CIRCLE-HUNT — eight families, traced

Baseline `0294bf2`, read-only. 23 OPEN rows; the 20 below group into the eight families the parent
named. The remaining 3 (`AUD3-F4`, `AUD1-03`, `AUD1-04`) are the accepted-risk cluster above. Every
`reproduce_cmd` in the matrix was re-run on HEAD and all still reproduce. Every sha was confirmed
with `git log -1 --format='%h %s'`.

| # | Family | Rows | Commit that claimed the fix | Verdict |
|---|---|---|---|---|
| 1 | D1-1 / R-05 / AUD2-P1 / ADR-0015-1/-2 | 8 | `384b164` (docs only) | premature closure, never implemented, never corrected |
| 2 | R-06 | 1 | none; cap `d730b94`, raise `255ba66` | dropped at register migration; floor never built |
| 3 | CANRAISE-1 | 1 | none (deferred) | real one-line bug, no contract batch opened |
| 4 | AUD5-F8-RESIDUAL / ERASURE-RESIDUAL | 2 | `ae45922`, `583d017` | residual stated, never dispositioned |
| 5 | D2-F-4 / D3-03 / AUD1-02 | 5 | `962b65c` (deploy only) | decision real; rule is a convention |
| 6 | AUD2-02 | 1 | none (accepted) | real code gap; test arranges around it |
| 7 | R-09 / B-0009 | 1 | none since `08f207f` | flag parsed, never called |
| 8 | R-13 / B-0013 | 1 | `962b65c` (deploy only) | premise mis-scoped to `contracts/` |

## Family 1 — D1-1 / R-05 / AUD2-P1 / ADR-0015-1 / ADR-0015-2

**Reopened claim_ids:** `D1-1` (3 rows: archive OPEN-FINDINGS twice, DELTA-1), `R-05` (2 rows:
archive OPEN-FINDINGS, PHASE1-REGISTER), `AUD2-P1`, `ADR-0015-1`, `ADR-0015-2`.

**Commits that claimed the fix**
- `384b164` — ADR-0004: signature binding at anchor time closes D1-1 and R-05 (2026-12-12 16:19 +0800)
- `799d875` — Fix an ADR number collision: 0004 was already taken by "the chain is the referee"
- `d13b712` — Decide the canon seam: the request body is the inference body (amends the ADR's preimage)
- `bbf1144` — ADR-0017: minimal enforcement — replay plus bond; ADR-0015 superseded
- `1e9aba5` — ADR-0017 cleanup...; live register rewritten (moves the old register to `audit/archive/` unchanged)

**WHY it recurred.** `384b164` is documentation only: three files (`audit/OPEN-FINDINGS.md`,
`audit/PHASE1-REGISTER.md`, `docs/adr/0004-*.md`), zero lines of Solidity, yet it rewrote the register
to "**Addressed by ADR-0004: D1-1 and R-05**" and "`act()` accepts the full signature and verifies
recovery on-chain". On the same tree the ADR's own header said "**Status: proposed** · 2026-12-13",
so the register claimed an acceptance the ADR did not; the commit is authored 2026-12-12 while the
text it writes says accepted 2026-12-13. No commit ever changed `act()`: it has taken
`bytes32 sigHash` since `d730b94` (four args at `e142f60`), and `ecrecover` exists only in
`ReceiptVerifier.sol:721` for slash proofs. `bbf1144` then changed two lines of the ADR — the status
header, "SUPERSEDED ... Do not implement this ADR" — and left the body's "**D1-1 is closed**" and
"**R-05 is closed if TEE independence holds**" standing. `1e9aba5` moved the false register into
`audit/archive/` byte-for-byte. The recurrence was predicted in the same commit as ADR-0017:
`audit/adr0017/adr0017-triage.tsv` row 4, "ADR-0015 vs ADR-0017 — opposite decisions on the same
seam", High (process), OPEN, action "strip its 'closes D1-1/R-05' claims, or the next session ...
re-opens D1-1". That file has not been edited since `bbf1144`. So the archive's claim is neither a
lie nor merely stale: a closure asserted before implementation, superseded instead of corrected, now
frozen as provenance (`audit/archive/README.md`: status is "historical").

**Guard.** `ci/register_lint.py` (new GP-12 in `ci/gate.py`) fails when a closure verb
(`closes|closed|addressed by|fixed by`) in any register or ADR row lacks all of: a commit touching a
path outside `audit/` and `docs/`, a `file:line`, a named test. Paired with
`tests/test_adr_supersession.py::test_a_superseded_adr_makes_no_closure_claim` (`grep -q
'Status: SUPERSEDED'` and no "is closed" in the body). **Status: (b) queued production-gap** —
nothing in `ci/gate.py` or `.github/workflows/gate.yml` reads registers today.

## Family 2 — R-06

**Reopened claim_id:** `R-06` (`audit/archive/PHASE1-REGISTER.md`).

**Commits:** `d730b94` — contract v2 + the STATE check... (adds `TURN_SECONDS_MAX = 30`, 2026-12-12);
`255ba66` — Turn clock cap 30s -> 90s; vault escape floor 1h -> 24h (2026-12-13).

**WHY it stayed open.** `git log -p audit/OPEN-FINDINGS.md | grep R-06` returns nothing: R-06 was
never in the live register. It lived only in `audit/PHASE1-REGISTER.md`, which `1e9aba5` renamed into
`audit/archive/` with a zero-byte content diff, and `adr0017-triage.tsv` has no R-06 row, so it was
never triaged. Both times the repo does mention it, it is misread as the *upper* bound:
`audit/adr0017/ADR-0017-AUDIT.tsv:13` labels `TURN_SECONDS_MAX` "R-06 deploy cap", and
`docs/PROMPT-DESIGN.md:196-201` says a player "held hostage by a silent operator (R-06) ... is why the
cap exists". The finding is the other edge — a 1-second clock manufactures timed-out turns with no
evidence — and `contracts/PromptTable.sol:266` still rejects only `== 0`, so `TURN_SECONDS = 1`
deploys. `git log --all -S'TURN_SECONDS_MIN'` is empty: the cap went 30 -> 90 for latency outliers
(`docs/PROMPT-DESIGN.md:189-193`), never because a floor was weighed.

**Guard.** `forge test --match-test test_turn_clock_has_a_floor` — the constructor reverts for
`1..TURN_SECONDS_MIN-1`, accepts the floor, and an honest turn at the floor still lands before
`deadline`. Plus `ci/register_lint.py --require-disposition`: every `finding_id` in any
`audit/archive/*` file must have a row in `audit/OPEN-FINDINGS.md`. **Status: (b) queued
production-gap.**

## Family 3 — CANRAISE-1

**Reopened claim_id:** `CANRAISE-1` (`audit/OPEN-FINDINGS.md`).

**Commits:** `e142f60` — feat(table): PromptTable core... (introduces `_resetHand`; `git blame -L933`
gives `e142f606` for `_h.canRaise[i] = !_h.folded[i];`); `d730b94` — contract v2... (adds
`bool[6] canRaise` to `ActionState` and exposes it via `actionState()`, which made the wrong value
externally visible); `e9c5923` — audit: register CANRAISE-1..."waits for the next contract batch".

**WHY it recurred.** Nothing touched the flag after the reset line: `git log -S'canRaise' --
contracts/PromptTable.sol` returns only `e142f60` and `d730b94`, and the latter's hunks add the struct
field and the getter, not a rebuild. `startHand` (`contracts/PromptTable.sol:376-435`) posts antes and
blinds *after* `_resetHand` and never recomputes, so a seat whose stack equals its blind publishes
`can_raise: true` with 0 chips. The fix is written down (`audit/OPEN-FINDINGS.md:12-21`, one line
after the blinds) but needs a guarded-contract change and no batch was opened. The last contract
batch is itself evidence of weak commit-level verification: `0b472c6` claims three contract/runner
fixes and contains only test files; the source arrived one commit later in `143ecf5`, "source files
missed in 0b472c6". The `canRaise` tests (`ContractV2.t.sol:387-407`, `AuditRegressions.t.sol:334-439`)
read it after an `act` or a street advance, never after a blind that empties a stack.

**Guard.** `forge test --match-test test_a_blind_emptied_seat_is_published_cannot_raise` — deal a hand
where the small blind's stack is exactly the small blind, assert `actionState().canRaise[sb] == false`
and that a raise from that seat reverts. **Status: (b) queued with the next contract batch.**

## Family 4 — AUD5-F8-RESIDUAL / ERASURE-RESIDUAL

**Reopened claim_ids:** `AUD5-F8-RESIDUAL`, `(UNNAMED)-ERASURE-RESIDUAL`.

**Canon history.** v2 `d730b94` (binary header carries seat/cards/rnd/turn_nonce/view_root); v3
`d1ed3fb` (header gone; those facts move *into* the body — `docs/canon-v3.txt:24-25`); v4 `0a6128c`
(request is the wire body only; the broker drops non-OpenAI keys, so the game facts — `view_root`
included — leave the request; `docs/canon-v4.txt:15-19`); v5 `5ffef79` (CARDS line); v6 `59b4c45`
(Go escaping). **The register's "gone from the wire body (canon-v3)" is the wrong version: they left
at v4**, as `pp-verify:1010` itself says.

**Commits:** `ae45922` — pp-verify: close five detection gaps where a check could pass having
compared nothing (optional read `:1013-1016`, compare-when-present `:1497-1508`, D.20 fail-if-nothing
`:1633-1637`); `583d017` — pp-verify: close AUD-5 F8, F10, F11 (the canon-identity half of F8, not
this one).

**WHY it stayed open.** The check is not silent: `pp-verify:1633` fails when neither a view field nor
a root anchor was compared. But the root-anchor arm is conditional and no wire body carries them, so
in every real run `view_root_anchors == 0` (the sibling section's "dormant" reading is right). The
register text then cancels itself — "**AUD-5 F8 residual, fully closed/partly not**"
(`audit/OPEN-FINDINGS.md:96-99`) — and sits under "Closed — pp-verify detection" with no owner, no
ACCEPTED tag and no ADR reference, so every pass reads it as open. F8 was closed twice
(`ae45922` comparison, `583d017` canon identity), which is how the anchor half got appended to an
already-closed row instead of getting its own id. The erasure residual (`:101-106`) is a genuine
disposition ("a property of what the record is, not a bug to fix") but exists only in the register;
no ADR mentions it, and it holds only in fixture mode (chain mode compares `handCount()`).

**Guard.** `tests/test_pp_verify_view_anchor_residual.py::test_a_wrong_view_root_fails_and_an_absent_one_is_named`
— a wrong `view_root` must FAIL `VIEW_ROOT`; an absent one must print the "no receipt carries
view_root/turn_nonce" note rather than pass silently. Plus the register rule that a row containing
both "closed" and "not" carries `disposition: accepted-property|deferred|open` and an owner.
**Status: (b) queued production-gap** (the disagreeing-anchor case is already covered at
`tests/test_gp06_verify.py:604`; the zero-anchor report is not).

## Family 5 — D2-F-4 / D3-03 / AUD1-02

**Reopened claim_ids:** `D2-F-4` (2 rows), `D3-03` (2 rows), `AUD1-02`.

**Commits:** `bbf1144` — ADR-0017: "AUD1-03 ..., DELTA-2 F-4 (shared vault): deploy-time or accepted.
Guard them in the deploy script (no bytecode)"; `962b65c` — deploy.py: a real deploy path with the
ADR-0017 deploy-time guards and an address registry (fresh `PromptVault` per table at `deploy.py:416`,
four-way wiring asserted at `443-445`).

**WHY it stayed open.** Never revisited in code and never needed to be: `contracts/PromptVault.sol:24`
is still `address public immutable REFEREE`, and `canFinalize` (`contracts/ReceiptVerifier.sol:306`)
answers for one `TABLE`. The sibling section is right that `escape(table)` keeps a stranded second
escrow reachable until settlement, so the stranding is post-settlement only — narrower than the
register's "a second table escrow" reads. ADR-0017 chose a deploy-time rule; `962b65c` implemented it
and `tests/test_deploy_script.py` exercises it. The gap is that the rule is true by construction, not
by check: `deploy.py` has no `--vault` flag and CREATEs a fresh vault every run, nothing refuses a
hand-built `PromptTable(existingVault)`, and `ci/gate.py` has no vault/escrow assertion. Because the
matrix re-tests the claim against contract code, the row is OPEN by construction every pass.

**Guard.** `tests/test_deploy_script.py::test_two_registries_may_not_share_a_vault` — `deploy.py
--check` over two registries whose `PromptVault` address is identical must exit non-zero naming the
duplicate (belongs beside the "no code at" loop, `deploy.py:303-305`); the bytecode-true version is
`PromptVault.open` refusing `table != IFinalityJudge(REFEREE).TABLE()`. **Status: (a) partially in
CI** — wiring and code checks run in the `suite` job; the duplicate-vault assertion is **(b)**.

## Family 6 — AUD2-02

**Reopened claim_id:** `AUD2-02`.

**Commits:** `c3d762e` — D3-02 + F-4: 10-day abandoned-table hatch and deploy guard (adds
`settleAbandoned`, 2026-12-12); `bbf1144` — ADR-0017: "AUD2-02, a finished table still accepts a
turn: no fix."

**WHY it stayed open.** `git log -L600,614:contracts/PromptTable.sol` returns only `c3d762e`: the
function has never been touched. It sets `state = State.Finished` (`:604`) and writes no
`inProgress`; the flag is set true at `:925` and cleared only in the showdown path (`:802`).
`act`/`actTimeout`/`showdown` gate on `_h.inProgress` alone (`:454`, `:464`, `:494`, `:522`) with no
`state == Playing` check. As the sibling section notes, `startHand` still requires `Sealed`/`Playing`,
so exactly one further hand can be finished against a refunded escrow (and `settle()` is blocked by
state) — bounded, but real. The test that looks like coverage arranges around it:
`tests/contracts/AbandonedTable.t.sol:156`, `test_settle_abandoned_closes_a_hand_left_in_progress`,
calls `t.endHand()` on the line before `settleAbandoned()`, so no hand is in progress — the exact
pattern the repo's own triage names as "Methodological finding — tests arrange around the gate they
test" (`adr0017-triage.tsv` row 2, OPEN since `bbf1144`).

**Guard.** `forge test --match-test test_act_after_settle_abandoned_reverts` — leave `_h.inProgress`
true, warp past `ABANDON_WINDOW`, `settleAbandoned()`, then `vm.expectRevert` on `act`, `actTimeout`
and `showdown`; fix is `_h.inProgress = false;` in `settleAbandoned` or a state gate. **Status: (b)
production-gap** — an accepted risk still needs a test that pins the acceptance.

## Family 7 — R-09 / B-0009

**Reopened claim_id:** `R-09` (`audit/archive/PHASE1-REGISTER.md`).

**Commits:** `08f207f` — feat: vault, verifier, ladder, timelock, canon, runner, pp-verify, e2e; 8
paths built (adds `--verifier` to pp-verify's CLI, 2026-12-10). `git log --all -S'--verifier' --
pp-verify` returns only that commit: the flag has never changed.

**WHY it stayed open.** `--verifier` is parsed at `pp-verify:2480`, written into
`record["chain"]["verifier"]` at `:2586`, and never used: every chain read in `read_chain` goes to
`table`, including `TEE_SIGNER()` at `:2504`. The comment at `pp-verify:78` states the divergence as
policy — "Live mode reads TEE_SIGNER() from the table" — while the court compares against its own
immutable `TEE_SIGNER`; if they differ, pp-verify passes a record the court rejects. It is not a
runner gap: `runner.py` has no `--verifier` (argparse `:1584-1586`) and *does* call the verifier
(`:1561`, `:1567`), so the brief's "runner" is where the flag belongs conceptually, not where it
lives. No test can catch it because every test passes the correct verifier
(`tests/test_gp06_verify.py:657,694`, `tests/test_pp_verify_vs_chain.py:586`).

**Guard.** `tests/test_gp06_verify.py::test_a_verifier_that_does_not_govern_the_table_is_refused` —
`--verifier` at a contract whose `TABLE()` is another table, and at one whose `TEE_SIGNER()` differs,
must exit 1 with a named check. One call and one comparison in `read_chain` closes both halves of
R-09. **Status: (b) production-gap.**

## Family 8 — R-13 / B-0013

**Reopened claim_id:** `R-13` (`audit/archive/PHASE1-REGISTER.md`).

**Commits:** `962b65c` — deploy.py: a real deploy path with the ADR-0017 deploy-time guards and an
address registry. No commit has ever added a code-length check to `contracts/` (`! grep -rq
"code.length\|EXTCODE" contracts/` still reproduces).

**WHY it stayed open.** The premise is true but mis-scoped: `ReceiptVerifier`'s constructor
(`contracts/ReceiptVerifier.sol:271-285`) checks zero addresses only, so a verifier built against a
codeless table accepts ETH and every `TABLE.call` fails silently. The mitigation is one layer up and
tested: `deploy.py:148` refuses a deployment that produced no code, `deploy.py:303-305` makes
`--check` report "no code at `<addr>`", and `tests/test_deploy_script.py:101-113` proves a registry
pointing at nothing fails, with the happy path at `:75-98`. Because the matrix's reproduce command
greps only `contracts/`, the finding re-opens every pass even though the deploy path has held since
2026-12-14. The real residual is a third party wiring a verifier with `forge create` and no registry
check — outside `deploy.py` and outside ADR-0017's four jobs.

**Guard.** Existing: `pytest tests/test_deploy_script.py::test_check_refuses_a_registry_pointing_at_nothing`
plus `deploy.py --check` in the `suite` job. Residual: `forge test --match-test
test_a_verifier_refuses_a_codeless_table` would need `table.code.length == 0` in the constructor.
**Status: (a) for the deploy guard; (c) rejected for the constructor check** — ADR-0017: "never
answer a finding by adding a second check for something one check already proves", and a ctor check
does not stop an honest operator being fined. The fix is to scope the claim as "deploy-time, tested",
not to add bytecode.

---

## Process finding — code problem or process problem?

**5 process, 3 code.** Code: CANRAISE-1, AUD2-02, R-09 — all small, all known. Process: family 1,
R-06, the residuals, shared vault, R-13. The three code items are not why findings keep reopening; the
mechanism is documentary, and the repo already states it: ADR-0017 opens with "It exists because the
same questions were re-opened every session once context was lost."

1. **A closure is written before the code, and nothing pairs them.** `384b164` closed two Highs in a
   commit that touched no Solidity; `0b472c6` claimed three contract/runner fixes and contained only
   test files, with the source one commit later in `143ecf5` ("source files missed"). `799d875`'s own
   message admits the same one commit earlier ("I reported BUILD-DECISIONS as updated, but the commit
   only touched the ADR"). Commit messages here are not evidence, and no gate treats them as claims.
2. **Supersession stops at the status line.** `bbf1144` added "SUPERSEDED ... Do not implement this
   ADR" and left "D1-1 is closed" in the body; the triage row that ordered the strip has not been
   edited since the commit that created it.
3. **Register migration loses rows silently.** `1e9aba5` rewrote `OPEN-FINDINGS.md` (485 -> ~100
   lines) and moved `PHASE1-REGISTER.md` to `audit/archive/` with a zero-byte diff. R-06, R-09 and
   R-13 lived only there, none is in `adr0017-triage.tsv`, and all three vanished without a
   disposition. The live register header still says "Current as of 2026-12-13, against `2265f8a`"
   while HEAD is `0294bf2`.
4. **Accepted risk has no durable, queryable form.** `audit/OPEN-FINDINGS.md:112-131` is prose
   bullets, not rows, so the matrix re-tests acceptance as if it were a closure claim and marks it
   OPEN — which is what "accepted" means. Only a status field distinguishes "still broken" from
   "decided".

**One fix would have caught most of it:** `audit/FINDINGS.tsv`, one row per `finding_id`, columns
`status ∈ {open, fixed, accepted, deploy-guard, property, removed}`, `evidence_path`, `commit`,
`test`, `adr`, `owner`, `supersedes`. GP-12 in `ci/gate.py` fails on: (a) an id in any archived
register with no row; (b) `fixed` with no commit touching a non-doc path or no named test; (c)
`accepted` with no ADR reference; (d) `deploy-guard` with no check in `deploy.py --check`.
`CLAIM-MATRIX.tsv` should read that file, and Gate 1 should test the register, not only the claims
inside it.
