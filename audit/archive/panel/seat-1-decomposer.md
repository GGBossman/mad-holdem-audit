# Seat 1 — Decomposer: the structural answer to 24,576

**Date:** 2026-12-12 · **Build:** solc 0.8.34, `optimizer_runs=200`, `via_ir=true`, `evm_version=cancun`
**Method:** every number below is measured in a copy of this repo under `/home/garvis108/.hermes/cache/scratch/sz/`,
one variable changed per variant, `forge build --sizes --json` for bytes and `forge snapshot` for gas.
The copy reproduces the baseline exactly (23,704 / 872 spare), so the instrument is calibrated.
**Verdict: ADOPT-WITH-CHANGE** — make `lib/HandEval.sol` an external library (2,137 bytes, measured), keep an
`internal` overload so all 156 forge tests compile untouched, and add a link step + guard entry.

---

## 1. The headline: the six fixes do not fit today, by measurement

I built the ADR-0015 Phase-2.1 contract change **on the current source** (`act()` takes `bytes calldata sig`,
`_signedDigest`/`_hex`/`_hexChar`/`_recover` copied verbatim from `ReceiptVerifier`, `ErrBadSignature`, the
canonical-`s` constant) and measured the table:

```
base                                   23,704   margin    872
base + ADR-0015 in-table verification  25,545   margin   -969   <-- 969 bytes OVER EIP-170
```

Note this is the *cheapest* honest implementation of fix 1: it reuses the exact helper code the repo already
ships, it does not add any of the other five fixes, and it is already 969 bytes past the hard limit. The
measured +111 bytes of compiler-knob headroom cannot close that; nothing else in the current layout can either.
**So the decomposition is not an optimisation, it is a precondition.** Any panel answer that keeps the table's
current shape is arithmetic that does not build.

With the recommended decomposition applied first, the same fix-1 patch lands at:

```
base + HandEval-external + ADR-0015 in-table   23,041   margin 1,535   <-- fits, 1,535 for fixes 2-6
```

That is the number the rest of the panel should spend: **1,535 bytes of headroom after fix 1 is paid for.**

---

## 2. Size-vs-gas frontier (all measured, same source, one edit per row)

| # | Structural change | Runtime | Δ bytes | Margin | Δ `act()` gas | Δ per showdown | Δ per 45-hand game |
|---|---|---|---|---|---|---|---|
| — | baseline | 23,704 | — | 872 | — | — | — |
| knobs | `runs=1`, `metadata=none` (pack) | 23,593 | +111 | 983 | positive (runs↓) | — | — |
| c | delete `showCard` + `shown` + `shownOf` + `CardShown` | 23,292 | **+412** | 1,284 | 0 | 0 | 0 |
| s1 | stub out `_awardPots` only | 22,189 | +1,515 | 2,387 | 0 | — | — |
| a | `HandEval.score7` **external**, board as `uint8[5]` | 21,514 | **+2,190** | 3,062 | 0 | not measured | not measured |
| a | `HandEval.score7` **external**, board packed `uint40` | 21,567 | **+2,137** | 3,009 | **0** | +2,406 | **+22,280** |
| — | remove the evaluator call entirely (upper bound) | 21,324 | +2,380 | 3,252 | 0 | — | — |
| s2 | stub out the whole `_resolveHand` | 19,527 | +4,177 | 5,049 | 0 | — | — |
| b | **`Showdown` external library**, `Live storage` args | 19,469 | **+4,235** | 5,107 | −91 | +43,967 | +1,082,890 |
| b′ | same, arrays cached in memory at library entry | 19,469 | **+4,235** | 5,107 | −91 | +19,194 | **+737,975** |
| d | thin router over a hand-level engine | **UNMEASURED** — a full rewrite; mechanism is identical to (b) (delegatecall library), so its marginal byte saving over (b) is unknown and its risk is unbounded. Dominated. | | | | | |

Row `c` is priced but not recommended (see §6). Row `d` is dominated by (b): a router is (b) applied to every
function including the hot path, at 10× the migration cost for no measured additional byte saving.

**Read the last column against the 2.2M e2e headroom.** Option (a) costs 1.0% of it; option (b′) costs 33.5%.
That ratio is the whole decision.

---

## 3. `via_ir = false` is not an option — measured, not argued

`FOUNDRY_VIA_IR=false` on this source **does not compile**:

```
Error: Compiler error (/solidity/libyul/backends/evm/AsmCodeGen.cpp:63): Stack too deep.
       Try compiling with `--via-ir` … Variable dataEnd is 1 slot(s) too deep
```

That is with `--skip 'tests/**'`, so it is the production contracts that fail, not a test harness. There is no
size comparison to make: the mode does not exist for this codebase.

On the library question the prompt raises: **disabling via-IR would not have exfiltrated anything anyway.**
Linkage is decided by visibility, not by the pipeline. An `internal` library function is inlined into the
caller under both pipelines; a `public`/`external` one becomes a separately deployed contract behind a
DELEGATECALL. I confirmed the mechanism is available *with* via-IR on: variant (a) produces

```
PromptTable  linkReferences: { contracts/lib/HandEval.sol: HandEval @18304, len 20 }
HandEval     runtime 2,658 bytes (its own deployment, its own 24,576 budget)
```

So the exfiltration lever works today, and no compiler-setting change is needed to use it.

---

## 4. Recommended target: `lib/HandEval.sol` → external library

**What moves.** `score7` becomes `external`; `score` and the seven private helpers (`_straightHigh`,
`_highestAtLeast`, `_highestAtLeastExcluding`, `_highestExcluding`, `_highestExcludingTwo`, `_topN`,
`_topNExcludingRank`, `_pack`) move with it. `Cards` stays in the table (it is used by `advanceStreet`,
`boardOf`, `holeCards`, `showCard`).

**The call shape matters.** Pass the board packed, because `_packBoard` already exists and the packed form is a
single static word:

```solidity
// lib/HandEval.sol
function score7(uint8 c0, uint8 c1, uint40 packed) external pure returns (uint32) { … }

// PromptTable._resolveHand
scores[i] = HandEval.score7(c0, c1, _packBoard(b));
```

Two ABI shapes were measured and they are within 53 bytes of each other (2,137 packed vs 2,190 array), so
choose the packed one on gas, not bytes: it puts 3 static words on the stack instead of ABI-encoding a
`uint8[5]` (length word + 5 words) on every call.

**Keep the internal overload.** `tests/contracts/PromptTableRules.t.sol:488` and
`tests/contracts/AuditRegressions.t.sol:260,262` call `HandEval.score7(c0, c1, b)` directly to compute expected
scores. Keeping `function score7(uint8,uint8,uint8[5] memory) internal` alongside the external one costs the
table **nothing** (an uncalled internal function is not inlined) and is why the measured variant passes
**156/156 forge tests with zero test edits**. Do not delete it.

**Byte arithmetic.**
```
table today                                     23,704   (872 spare)
evaluator call + score/helpers inlined          −2,137   -> 21,567  (3,009 spare)
+ ADR-0015 in-table verification (measured)     +1,474   -> 23,041  (1,535 spare)
```
The 1,474 is the *measured* combined cost, not 25,545−23,704=1,841; the optimizer's inlining decisions differ
once the evaluator is out of the unit, which is itself an argument for doing the exfil first.

**Gas arithmetic.**
```
act()                     97,187 -> 97,096   (−91, i.e. unchanged; the evaluator is not on the turn path)
side-pot showdown test   +2,406 gas           (one delegatecall + up to 6 scoring calls)
45-hand full game        +22,280 gas          (24.24M -> 24.26M; 0.026% of the 84.68M baseline)
table deploy             −428,731 gas         (2,137 bytes × 200 + the ops removed with it)
HandEval deploy          +~563,000 gas        (2,658 bytes × 200 + CREATE)
net deployment           ≈ +134,000 gas, once
```
+22,280 is **1.0% of the 2.2M e2e headroom**. That is the price of 2,137 bytes.

---

## 5. Escalation: the settlement split, priced

If the remaining five fixes need more than 1,535 bytes, the next measured step is (b), not (d).

I built it: `Live` moves to `interfaces/Types.sol` (ADR-0001: one copy, and a library needs to name the type),
`contracts/lib/Showdown.sol` gets `resolve(Live storage h, uint32[6] storage chips, uint256 seed) external
returns (uint8 winnerMask)`, `_resolveHand` shrinks to the call plus the four mapping writes and the event, and
`_awardPots`+`_orderFromButton` move wholesale. Storage-pointer parameters in an external library compile and
are DELEGATECALLed, so the library mutates the table's own storage — no setter surface, no new trust boundary.
**Result: 19,469 bytes (−4,235), 156/156 forge tests pass, library is 5,460 bytes of its own.**

Two things I learned building it, both measured:

1. **Naive storage-pointer passing costs 43,967 gas per showdown** (45-hand game +1,082,890). Copying
   `handContrib`/`folded`/`chips` into memory at library entry and writing `chips` back once recovers more than
   half: **19,194 per showdown, +737,975 per game**. The loss is the optimizer's cross-boundary CSE for storage
   reads — inside one function it hoists `handContrib[i]`; across a delegatecall it cannot.
2. **The via-IR stack limit is nearer than the byte limit.** Adding a single `uint40 bp` local to `_resolveHand`
   produced `Stack too deep … var_anyLive … too deep by 1 slots`. Anything added near `_awardPots` must not add
   locals; that is a compile-time wall, not a size wall.

Even at b′, the split costs **33.5% of the e2e gas headroom for 4,235 bytes** — 33× the gas of option (a) for 2×
the bytes. Take it only if the number in §1 (1,535) is not enough.

---

## 6. Candidates priced and argued down

**(c) `showCard`/`showdown` "publish-only views" — 412 bytes, and the premise is half wrong.**
`showdown()` is not a view: it calls `_resolveHand`, which writes `chips`, `chainOf`, `boardPackedOf`,
`winnerMaskOf`, `potOf` and emits `HandEnded`. It cannot move behind a bundle; it is a state transition and it
is already inside the 4,235-byte block. Only `showCard` is publish-only, and deleting it (with `_h.shown`,
`shownOf`, `CardShown`) frees **412 bytes, measured** — while deleting the G-8 rule that ADR-0012 governs
("showing forfeits the right to muck"). That is a product decision priced at 412 bytes; it is not free and it is
not a view relocation. If the panel wants the bytes, the honest trade is stated as "we drop the show rule",
not "we move a view".

**(d) thin router — rejected on dominance, not on gas.** A router *is* (b) with the hot path moved too. The
per-turn delegatecall itself is affordable (~100 warm / 2,600 cold), so gas does not kill it; the fact that it
buys no measured bytes over (b) while rewriting all 26 external functions and 60 members does.

**(b) is not recommended today for one reason:** +738k gas, +283k deploy, a struct moved across a file
boundary, two test harnesses re-pointed and every deploy path linked — for 4,235 bytes when 2,137 buys the same
outcome with zero test changes.

---

## 7. Migration path that keeps `ci/gate.py` green

### 7.1 What the gate actually checks (read from `ci/gate.py`)

* `check_drift` hashes **`guards` only**. `owns` is used solely by `check_skips`.
* **No `.sol` file appears in any `guards` list** (verified across all 10 paths). `PromptTable.sol` is in the
  `owns` of GP-01, GP-02, GP-04, GP-05 and GP-08, and guarded by none.
* `check_registry_set` fires only when the **set of path ids** changes.
* `check_built` shells out to the path's `.py` test; those tests call `forge test --match-path`, which auto-links
  libraries, so they are transparent to this change.

**Consequence: strictly, zero `spec_version` bumps are required for this decomposition, because the gate cannot
see a Solidity file change at all.** Shipping it that way would be using a hole in the gate, not passing it.
The decomposition rewrites settlement behaviour, and GP-05 is the path that promises settlement.

### 7.2 The registry edits

```yaml
# docs/GOLDEN-PATHS.yaml — GP-05
spec_version: 7          -> 8
owns:                    # no relock needed (owns is not hashed)
  - contracts/PromptTable.sol
  - contracts/PromptVault.sol
  - contracts/lib/HandEval.sol        # moved code now lives here
guards:                  # NEW — this is the relock
  - MAD-HOLDEM-CONCEPT.md
  - contracts/PromptTable.sol
  - contracts/lib/HandEval.sol
```
Then `python3 ci/gate.py --relock` in the same commit. Adding a *guard* to an existing path does not change the
id set, so no new ADR is demanded by `check_registry_set` — but ADR-0003 §4 and §1 mean the ADR that records
this decomposition must also record the new guard, or the next reader cannot tell why a `.sol` file started
being hashed on GP-05 only. Bump GP-01/GP-02/GP-04/GP-08 `owns` to include `contracts/lib/HandEval.sol` if you
want the no-skip scan to cover it there too; no version bump, no relock.

If the panel instead takes (b), the same shape applies with `contracts/lib/Showdown.sol` and
`contracts/interfaces/Types.sol` added, GP-05 `spec_version: 7 -> 8`, one relock.

### 7.3 Forge tests

* **Option (a): zero of the 156 move.** Measured — the internal `score7` overload keeps
  `PromptTableRules.t.sol:488` and `AuditRegressions.t.sol:260,262` compiling, and `forge test` auto-links.
* **Option (b): two harnesses re-point**, both measured failing at compile time:
  `tests/contracts/ContractV2.t.sol:113` and `tests/audit/delta2/Delta2Conservation.t.sol:91`, which expose
  `_awardPots` through a subclass. Each becomes a call to `Showdown.awardPots(_h, _chips, scores)`; the
  production assertions then run against the library, which is what ADR-0008 ("proofs run the real code")
  wants. Every other test is untouched.

### 7.4 Deployment (this is the part that will bite)

`e2e/run_e2e.py:43` reads `out/<Name>.sol/<Name>.json` and `Deployer.deploy` uses `bytecode["object"]`
directly. With a link reference that string contains `__$<hash>$__` placeholders and the constructor call
fails. The e2e needs: deploy the library first, substitute the 20-byte placeholder, then deploy the table.
That is ~15 lines, and it must land in the same commit as the contract change or `test_full_table` goes red
for a reason that looks unrelated.

---

## 8. Risks (ranked)

1. **Every deployment now depends on a link step.** A stale or wrong library address silently changes the
   referee's behaviour — the table keeps working and prices hands wrong. Mitigation: link at build time, record
   the library address in the deployment manifest, verify both contracts on the explorer, and make the e2e's
   deploy assert `code.length > 0` at the library address before deploying the table.
2. **The contract is now a compile-time, not just a size, edge case.** Measured: one added local in
   `_resolveHand` produced `Stack too deep` under via-IR on this source. Any follow-on fix touching showdown
   must avoid new locals in that function or it will not build at all.
3. **The gate cannot see this change.** Until §7.2 lands, `ci/gate.py` stays green through a rewrite of
   settlement. Ship the guard edit in the same commit as the contract change or the gate's evidence for GP-05
   is fiction.

---

## 9. Reproduce

```bash
rsync -a --exclude .git --exclude out --exclude cache /home/garvis108/projects/mad-holdem/ /tmp/base/
# per variant, edit one thing, then:
forge build --sizes --json | head -1        # PromptTable runtime_size / runtime_margin
forge snapshot --snap /tmp/v.gas            # per-test gas; diff against /tmp/base.gas
```

Variants used: `base`, `e1` (evaluator call removed), `e2` (array ABI), `e3` (packed ABI), `e4` (e3 + fix 1),
`e5` (base + fix 1), `s1` (`_awardPots` stubbed), `s2` (`_resolveHand` stubbed), `lib1`/`lib2` (`Showdown`
split), `c1` (`showCard` deleted), `v0` (`via_ir = false`). All under
`/home/garvis108/.hermes/cache/scratch/sz/`.

---

## 10. One-line verdict

**ADOPT-WITH-CHANGE** — ship `lib/HandEval.sol` as an external library with a packed-board ABI and a retained
`internal` overload: **2,137 bytes measured, 0 gas per turn, +22,280 per 45-hand game (1.0% of headroom),
156/156 tests unchanged**; it converts `−969 over the limit` into `1,535 spare after fix 1`, and the guard
list must change in the same commit or the gate will not notice the table at all.
