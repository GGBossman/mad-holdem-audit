# Envelope v3 — paired A/B on the live 0G lane (2026-12-14)

Spec: `docs/ENVELOPE-V3-SPEC.md`. Branch `envelope-v3`, base `5842a06`.
Model `glm-5.3-flash`, provider `0x2161583F7Ba3A01C011987e418f8cE957649348c`, `max_tokens` 1500,
no `reasoning_effort`. Same 90 states and 10 presets under both arms, interleaved (state i under
v2 then v3, order flipped on odd i), concurrency 2, one 0G key. Raw rows:
`measurements/envelope-v2-v3-ab-2026-12-14.jsonl`. Summary: `tools/probe_live_lane.py --summarise <file>`.

## Calls spent — read this before the numbers

Budget was 180 inference attempts and the run spent exactly 180. The lane rate-limited hard:
123 attempts reached the provider, 16 aborted after three 429s, and the last 41 calls were never
sent because the budget guard fired. Attempts per arm are balanced (61 answered under v2, 62 under
v3; 20/21 budget aborts; 9/7 429 aborts), and every answered state has its partner in 59 complete
pairs. Denominators below are ANSWERED calls, never planned ones.

## Headline (per arm)

| metric | envelope/2 | envelope/3 |
|---|---|---|
| answered calls | 61 | 62 |
| empty answers (finish length, no content) | 6 — 9.84% [4.59, 19.84] | 0 — 0.00% [0.00, 5.83] |
| parse rate of non-empty | 55/55 = 100% | 62/62 = 100% |
| legal rate (runner `_illegal`) | 55/55 = 100% | 62/62 = 100% |
| legal rate (contract `_apply`) | 49/55 = 89.1% | 62/62 = 100% |
| reasoning tokens, median (n) | 477 (61) | 169 (62) |
| reasoning tokens, p90 | 1,415 | 422 |
| reasoning tokens, mean | 604.5 | 225.5 |
| latency p50 / p90 / max (s) | 13.9 / 46.2 / 86.1 | 7.3 / 18.8 / 121.9 |
| receipts: signer / reqHash / respHash | 61/61 / 61/61 / 61/61 | 62/62 / 62/62 / 62/62 |
| prompt tokens, mean | 749.0 | 780.0 |

Paired (59 states answered in both arms): 5 states were empty under v2 and answered under v3,
0 the other way. Median per-state reasoning delta −195 tokens; mean −349.6.

Reasoning by preset, median → p90 (v2 / v3): Bully 305→1500 / 194→526 · Grinder 599→1415 /
186→316 · Iceman 561→1500 / 259→477 · Maniac 346→1500 / 214→310 · Professor 403→1347 / 167→1326 ·
Rock 765→1500 / 161→621 · Shark 617→1500 / 123→338 · Station 179→280 / 149→485 · Trapper
447→1500 / 178→377 · Wildcard 390→1035 / 182→243. By street (median → p90): preflop 244→1258 /
143→485 · flop 435→1179 / 171→377 · turn 477→1415 / 210→316 · river 547→1500 / 182→627.

## Acceptance

- **A1 PASS.** `tests/test_envelope_v3.py::test_size_codes_match_the_contract` parses
  `SIZE_THIRD=0, SIZE_TWO_THIRDS=1, SIZE_POT=2, SIZE_ALL_IN=3` out of `PromptTable.sol` and asserts
  the names and wire characters against them; the SYSTEM mapping is asserted separately. The probe
  vectors are hand-computed from `_apply` (bb floor, stack ceiling, min-raise floor, all-in).
- **A2 PASS.** 6/61 (9.84%) → 0/62 (0.00%); Wilson 95% upper bound 5.83% is below the 4.92%
  half-of-baseline line, and the paired set moves 5 states from empty to answered with 0 the other
  way. n is one table's worth of calls, not a thousand.
- **A3 PASS.** Median 477 → 169, p90 1,415 → 422, mean 604.5 → 225.5. Lower in all ten presets and
  all four streets; the only p90 that did not fall is Professor's (1,347 → 1,326, n=6).
- **A4 PASS.** Parse 100% of non-empty in both arms; runner-legal 100% in both. Contract-legal rose
  89.1% → 100%: under v2 six answered moves were bets with nothing to call but a live current bet
  (the big blind's option), which `_apply` reverts. v3 never offered that bet.
- **A5 FAIL.** Station: 0 raises in either arm (7 calls each), so its rule is not exercised — no
  evidence, not a pass. Rock preflop: v2 1/1 folded, v3 3/4 folded; v3 checked 8d Ah (non-premium,
  nothing to call) once, so the obeying share is 100% → 75% on n=1 vs n=4. Iceman under 20bb: one
  short-stack state in each arm, and both arms checked it (1/1 violation each) — equal, neither
  obeys. The one strategy with a real sample is not worse; Rock is lower on a sample too small to
  decide, and the spec says not to soften it.
- **A6 PASS.** 123/123 answered calls reproduce request hash, response hash and the registry signer
  (61/61 v2, 62/62 v3).
- **A7 PASS.** `ci/gate.py --report`: GATE PASSED, 10/10 golden paths built. `forge test`: 240
  passed, 0 failed. Pytest on prompt_template, gp06, gp07, cards-spelling, encoder parity/divergence,
  envelope-v3 and pp-verify-prompt-clean: 132 passed. E2E `--hands 3 --fraud-hand 2 --port 8561`:
  12 checks, exactly one failed, `VERDICT: FRAUD (MOVE)`, 27 turns, 74 txs.

## What was built, and where the spec could not be followed exactly

`prompt_template.build(..., envelope="v2"|"v3")`; v2 is byte-identical to the shipped renderer and
pinned by `tests/fixtures/envelope2_golden.json`, created before the edit. v3 is the default on this
branch. The v3 additions are appended AFTER every v2 state line, inside THE TABLE block, so
pp-verify's anchored parser still matches each existing line; a test runs its `parse_state_block` on
a v3 render. No pp-verify change was needed, so there is no new parsed field to plant.

The amount rule follows `_apply`, not a simplified copy: `base = pot + to_call`, thirds, bet clamps
up to `bb` and down to the stack, raise `to = currentBet + raiseBy` clamped up to
`minTo = currentBet + lastRaise` (or `bb` under a sub-minimum bet) and down to
`streetContrib + chips`, all-in the whole stack. `currentBet` and `lastRaise` are not in
`public_state`; `runner._turn_context` now returns them from `ActionState` (fields 5 and 6, plus
`lastAggressor` at 3) and `build` takes them as `chain`. When `lastRaise` is absent the menu says
"raise, amount not shown" for any size that could be clamped, never a number.

Two deviations, both deliberate:
1. **"Yet to act" is rendered as "Seats behind you in the action order who can still act".** Exact
   "yet to act" needs `acted[]` (`_needsAction = !acted || contrib < currentBet`), and `ActionState`
   does not publish it. Counting live seats behind is exact; calling it "yet to act" would be false
   on any street that opens with checks or a limped pot, so the line says what it can prove.
2. **The legal list is the intersection of the runner's and the contract's legality.** They disagree
   twice: a bet with `to_call == 0` but `currentBet != 0` (runner submits, contract reverts — the six
   v2 moves above), and a raise with `to_call == 0` (contract accepts, runner refuses to submit).
   The menu lists neither.

Cost: the v3 block adds ~31 prompt tokens per turn (749 → 780, +4.1%). Latency fell anyway.

A canon note, not a bug: `docs/canon-v5.txt` rule 1 pins SYSTEM to envelope/1's constant, so shipping
v3 changes `canonicalizer_version` and belongs in a canon v6 with ENCODER-1 and AUD-5 F9. This
branch only measures; no deployed table moved. (Landed in canon-v6: `docs/canon-v6.txt` pins
envelope/3's SYSTEM text and corrects the CARDS width.)
