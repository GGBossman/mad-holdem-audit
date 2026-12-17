# Token budget A/B — why ~2% of turns end `finish=length`, and what converts them

Status: **measured on the real 0G lane**, 2026-12-14, `glm-5.3-flash` on the pinned listing
`0x2161583F…348c`, turn clock 90 s. Every number below comes from the committed JSONL
(`measurements/token-budget-ab-2026-12-14.jsonl`, one row per call) or from the runner logs it
names — not from a model's summary.

## What was measured

| Arm | Messages | `max_tokens` | Protocol footprint if shipped |
|---|---|---|---|
| A1 (control) | envelope/3, untouched | 1,500 | today's table |
| A2 | envelope/3, untouched | 2,500 | **deploy parameter only** (`PARAMS_HASH` per table) |
| B | envelope/3 + a stopping rule in SYSTEM | 1,500 | canon v7 + pp-verify re-render |
| C | B + one deterministic made-hand fact line in SYSTEM | 1,500 | B's cost + a self-contained evaluator in pp-verify |

The candidate texts live in `tools/envelope_candidates.py` (scratch module, not wired into the
runner). B appends 487 characters to SYSTEM; C appends 560. Both keep every envelope/3 line
byte-identical, keep the user message untouched, and keep `CARDS` the last SYSTEM line (the court
parser reads it there). `prompt_template.check` passes for both. B states the turn's output budget
(the deploy value, formatted in) and gives a procedural stop signal ("if you notice you are
reopening a question you have already settled … take the move your strategy already points to").
C adds `YOUR MADE HAND RIGHT NOW: two pair, queens and sevens; kicker jack.` — category and ranks
only, no draws, equity or advice, and no line before the flop. 38 unit tests pin the byte
identity, the cards-last rule, thirteen board cases (including Q-J on T-7-5-Q), the absence of
advice words, and agreement with `treys` on random seven-card hands.

**States.** The live phase used two states that actually truncate, plus six controls that did not:

- **X (EXACT)** — hand 26 turn 11 seat 4 of the 45-hand run that was live when the A/B started.
  The signed request body was recovered from `hand-26.bundle.json` before a later run wiped the
  artifacts directory, so the A arms send the **identical bytes** that truncated in production.
  Ante 5, bb 30, board Qd Jh 2d Ah, hole 5d 9d, pot 900, 360 to call, 2,834 behind, two players.
  The production attempt truncated at 1,500 (29.4 s); the runner's re-ask answered in 407 tokens.
- **S5 (SYNTHETIC)** — Ah Kd on Qh Jh Th 2c, 200 to call into 1,180, Trapper strategy. Chosen for
  the made-straight-plus-flush-draw ambiguity and because its first control call truncated.
- **S1–S4, S6, S7 (SYNTHETIC)** — the parent's named hard shapes (Q-J on T-7-5-Q, flush on board,
  counterfeited pair, wheel on board, QQ over JJ99, straight plus flush draw). All answered at
  1,500 in both samples; they are controls, not evidence for any arm.

Hard-state selection is post hoc: a state is "hard" because it truncated at least once at 1,500,
so the control rate below is an upper bound on the field rate, not the field rate.

Calls were sequential (concurrency 1) on the shared lane, `temperature 0.7`, `top_p 0.95`,
`stream false`, production adapter (`runner.ZeroGModel`), receipts checked against the
enclave-signed `<reqHash>:<respHash>`. **Latency was measured with one 45-hand game running on the
same key** (and, after that game exited, a second run that started on it), so the timings below are
upper bounds on an idle lane, not lane capacity.

## What the failing turns are

`live45-attempt2.log` and `live45-attempt3.log` hold 12 `finish=length` lines (6 distinct turns;
one turn failed six times in a row). **None of them can be rebuilt exactly**: `e2e/run_e2e.py`
deletes `e2e/artifacts` at the start of every run, so the bundles those turns were written to no
longer exist, and the log line carries only hand, turn and seat. The one exact state above came
from the run that was still live. A second failure in that run (h40 t13) had a bundle entry with
no signed body — a turn that timed out before any response was recorded — so it is unusable.

Across 1,075 production calls (the probe corpus plus four live runs) there are 19 `finish=length`
results, **1.8%**, matching the parent's 1.9%. The tail is a cliff, not a slope:

| Completion tokens, answered calls | count |
|---|---|
| 1,300–1,399 | 7 |
| 1,400–1,449 | 1 |
| 1,450–1,499 | **0** |
| exactly 1,500 (`finish=length`) | **19** |

Eight answers land above 1,300 — the model does sometimes need 1,400 tokens — but nothing lands in
the last fifty tokens, and nineteen calls run through the cap. That shape says the failing calls
are not "slightly too long"; they are calls that never stop.

## Why they end at the cap

The provider returns `reasoning_content`, so the A/B recorded the last 800 characters of every
truncated call's reasoning. Five truncations, five tails, one pattern: **the hand is read
correctly in the first sentence, and the model then re-litigates a decision it has already made.**

- `X` A1 s4: *"semi-bluff shoving with a flush draw is standard … I'm not calling, I'm shoving …
  But wait — is shoving here good? My equity when called by an ace …"* — the hand ("flush draw")
  was named at token 1; the loop is shove-vs-call equity arithmetic.
- `X` A1 s6: *"Pot odds need 360/1260 = 28.6% … wait no … 360/(900+360) … Direct odds don't
  justify."* — the same pot-odds computation restarted three times.
- `X` B s1: *"… need 35% — roughly breakeven with 33% … Fold is safer per strict reading. But the
  pot is essentially a third of"* — a fold/call oscillation.
- `X` B s8: *"… not nut flush draw … Fold might be right. But fold equity via shove …"* — same.
- `S5` A1 s1: *"The strategy explicitly says slow-play only when a preflop raiser is still in the
  hand … instead, take the aggressive line — raise … Or raise all in for 1,400. Hmm"* — a
  strategy-compliance and sizing loop on a nut straight.

The near-miss shows the same signature without dying: `X` A1 s0 finished at **1,477 tokens** with
*"I'll call. Actually, hmm … I'll call … Alternatively fold to be safe … I'll call."* And the one
2,500-token rescue below ends *"Decision: MOVE|2|F … One more consideration: should I raise all
in … I'll call."* The model keeps re-opening a settled question; nothing in envelope/3 gives it a
reason to stop, and the decision it re-opens is **what to do**, not **what it holds**.

That contradicts the hand-strength hypothesis for every failure we could read. The parent's
Q-J-on-T-7-5-Q board was rebuilt (S1): both samples name it correctly at token 1 — *"I have top
pair (Queens with J kicker) on the turn"* — and answer in 129 and 489 tokens. If hand-category
confusion were the engine, that board is exactly where it should fire; it does not.

## Results

Hard states only (X and S5), 2 samples per state per round, three rounds:

| Arm | calls | answered | `length` | transport error | legality | receipts | med reasoning | p90 reasoning | med wall | p90 wall |
|---|---|---|---|---|---|---|---|---|---|---|
| A1 @1500 | 20 | 16 (80%) | **3 (15%)** | 1 (HTTP 429) | 16/16 | 19/19 | 618 | 1,039 | 23.8 s | 72.3 s |
| A2 @2500 | 20 | **20 (100%)** | **0** | 0 | 20/20 | 20/20 | 478 | 950 | 19.7 s | 58.4 s |
| B @1500 | 20 | 18 (90%) | 2 (10%) | 0 | 18/18 | 20/20 | 370 | 636 | 15.5 s | 30.7 s |
| C @1500 | 20 | 18 (90%) | **0** | 2 (HTTP 429) | 18/18 | 18/18 | 412 | 962 | 11.2 s | 26.3 s |

Fisher exact, truncations vs answered, against A1: **A2 p=0.11, B p=0.66, C p=0.23.** With n=20 per
arm and a 15% control rate, a zero arm's one-sided 95% upper bound is 14–15% — the experiment can
exclude a *halving* of the failure rate only weakly, and cannot rank A2 against C.

Per state (`answered/truncated`, errors in brackets):

| State | A1 @1500 | A2 @2500 | B @1500 | C @1500 |
|---|---|---|---|---|
| X (exact, production bytes) | 8/2 | 10/0 | 8/2 | 8/0 (2 err) |
| S5 (synthetic, straight + draw) | 8/1 | 10/0 | 10/0 | 10/0 |
| six control states | 12/0 total | not run | not run | not run |

Two facts matter more than the p-values:

1. **A rescue was observed.** `S5` A2 s4 used **2,370 completion tokens** (2,332 reasoning) and
   answered legally (`MOVE|2|F`, 60.5 s at 39 tok/s). At 1,500 that call would have truncated. So
   some loops do terminate between 1,500 and 2,500 — the cap is part of the problem, not just the
   clock. One such event in 20 calls is a point estimate of 5%; the corpus says the 1,450–2,500
   band is otherwise empty, so the true rescue rate is probably small.
2. **B's instruction is ignored once the loop starts.** Both B truncations run to 1,500 without
   the tail mentioning the budget or the stopping rule; the model simply keeps deliberating.
   C's fact line cannot be credited either: every truncated tail already names the hand correctly,
   and C differs from B only by that line (C 0/18 vs B 2/20 is 2 events — noise, p=0.49). The
   stopping-rule text does appear to shorten deliberation overall (median reasoning 618 → 370),
   but that is a cost effect, not a reliability effect, and the arms ran at different times on a
   loaded lane.

All 84 parsed moves were legal against the envelope's own menu; 89 of 89 HTTP-200 responses
carried a matching request hash, response hash and TEE signer. Three calls failed on HTTP 429
after three bounded retries (the lane was shared), and are counted as transport, not model,
failures.

## What each fix costs in protocol terms

- **A — `max_tokens` 2,500.** A deploy parameter, inside the signed body and the table's
  `PARAMS_HASH`; no canon or contract change, and `pp-verify` already re-derives params from the
  bundle. It applies to new tables only (an in-flight table's hash is fixed). Cost: a truncated
  call now burns 2,500 output tokens instead of 1,500 (≈ $0.00125 at $0.50/M) and up to 105 s of
  generation at the measured p10 rate.
- **B — stopping rule.** Any SYSTEM change is a canon change: a new manifest (`canon-v7.txt`),
  envelope/4, and `pp-verify` must re-render the text without importing
  runner/canon/prompt_template (ADR-0002). The text is static apart from the budget number, which
  pp-verify renders from the bundle's `params.max_tokens`; that is ~15 lines of duplicated
  rendering plus a golden vector.
- **C — B + made-hand fact.** Additionally requires `pp-verify` to carry its own hand evaluator:
  the 21-combination best-five score and the category/rank description in
  `tools/envelope_candidates.py` (~110 lines, no imports, pinned against `treys` by
  `tests/test_envelope_candidates.py`). The fact line is deterministic from `public_state.board`
  plus the hole cards (already in the bundle), so it adds no new trust assumption — but it is
  verifier code that must stay byte-identical for every honest turn, bought for a fact the model
  demonstrably already computes.

## Recommendation

**Ship A: `max_tokens` 2,500, no text change.** It is the only arm with zero truncations in 20
calls (control 3/19, p=0.11), it produced the one observed rescue (2,370 tokens, 60.5 s, legal),
and it costs nothing in canon or verifier complexity. Set the expectation honestly: the effect is
a point estimate, not a proven halving, and the corpus suggests most loops would also run past
2,500.

**Do not ship B or C yet.** B measured 2/20 (p=0.66 vs control) and its instruction is not
referenced in either truncation. C measured 0/18 but is statistically indistinguishable from B
(p=0.49), its mechanism is contradicted by the tails, and it is the only option that adds an
evaluator to the verifier. Keep `tools/envelope_candidates.py` as the instrument: if production
still shows `finish=length` at 2,500, the next experiment should test a *decision* stopping rule
(answer first, justify after), not a hand-strength fact.

Worst-case clock arithmetic (90 s clock, measured p10 rate 23.7 tok/s, p50 44.5):

| Budget | one attempt at p10 | with the re-ask | at p50 |
|---|---|---|---|
| 1,500 | 63 s | 126 s — over | 34 s / 67 s |
| 2,500 | 105 s — over | 211 s — over | 56 s / 112 s — over |

The re-ask already cannot fit at p10 with today's 1,500 cap, so A does not create a new failure
class: a p10-speed maximal answer loses the turn either way (today it truncates at 63 s; with A it
times out at 90 s). The observed rescue took 60.5 s and the near-miss 51.2 s, both inside the
clock. The real mitigation for the p10 tail is not the cap — it is not re-asking a call that
already spent most of the clock (a runner change, out of scope here).

## Honest limits

- n=20 per arm on two hard states; selection is post hoc (states were chosen because they failed),
  so the 15% control rate is an upper bound on the field rate.
- One model, one provider listing, one day. The provider's speed moved by 10× during the run
  (4–98 tok/s), and latency was measured with a concurrent game on the key.
- Synthetic states carry preset strategies, not the original seats' committed prompts; only X
  sends the production seat's own bytes.
- Reasoning tails are the last 800 characters of `reasoning_content`, not the whole trace.
- The attempt-2/3 failures could not be rebuilt: run_e2e wipes its artifacts directory at start.
  That is a reproducibility defect in the harness, worth fixing separately.
