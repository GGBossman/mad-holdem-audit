# Live lane measurement — the shipped turn, 2026-12-14

Status: **measured on the real 0G TeeML lane**, one pinned listing, one model, one day. Every
number below comes from `measurements/live-lane-probe-2026-12-14.jsonl` (committed, one JSON
line per call) and is computed by `tools/probe_live_lane.py --summarise`, not by hand.

## What was sent

The request is the production turn shape, not a hand-written prompt:

| Part | Value | Source |
|---|---|---|
| Adapter | `runner.ZeroGModel`, pinned provider `0x2161583F…348c`, identity `0g` | runner.py |
| Model | `glm-5.3-flash` | pinned TeeML listing |
| Body | `canon.build_request` with `prompt_template.build` messages | canon.py, prompt_template.py |
| Params | `max_tokens 1500`, `temperature 0.7`, `top_p 0.95`, `stream false` | same as `tools/capture_0g_document.py` |
| `reasoning_effort` | **not sent** | the broker rewrites it, which breaks the enclave hash |
| Receipt | provider `/v1/proxy/signature/<ZG-Res-Key>`, resolved through `teeml_registry` | `ZeroGModel._fetch_signature` |
| Turn clock | 90 s (`TURN_SECONDS_MAX`) | PromptTable |

States: 110 distinct mid-hand snapshots derived from the `public_state` records inside
`e2e/artifacts/hand-0N.bundle.json` (the only real hands that have run on this lane), then varied
across street (28 preflop / 28 flop / 27 turn / 27 river), board, pot, `to_call`, `raise_count`,
stacks, hero seat and hole cards. Strategy text cycles through the ten presets described in
`docs/PERSONAS.md`, with `&`, `<` and `>` removed because the renderer refuses them. Every state
was rendered and passed `prompt_template.check` and `canon.build_request` before any call; the
rendered envelope is 2,410–2,722 characters.

Phases:

- **A — sequential, concurrency 1, 30 calls.** One table's real turn pattern: each turn waits for
  the previous one.
- **B — concurrency 5, 80 calls.** Several tables sharing one key: queueing and 429 behaviour.

Budget and safety: at most 150 inference attempts, at most 2 retries per call, and the run aborts
on the first 401/402/403 (auth/quota) response. The production adapter retries 429/5xx up to eight
times with backoff; the probe bounds that loop at 3 attempts so an outage cannot spend the budget
silently, and records every HTTP attempt. Each row is appended when it finishes.

Quota was checked before spending, read-only, with the management key against
`/v1/account/balance`: **$1,730.75** available credit (`credit_balance` 1,730,746,044 micro-USD).
The inference key itself is scoped out of that endpoint (403 `insufficient_scope`), which is why
the management key was used. Neither key is printed or written anywhere.

Pricing, read from `GET /v1/models` and `GET /v1/providers` for the pinned listing:
**$0.15/M input, $0.50/M output** (`pricing_usd` `0.00000015` / `0.0000005` per token), cached
input $0.03/M. This is the listing the product ships against, not a catalogue average.

## Results

105 rows were written; **103 inference calls were attempted** (2 rows were skipped when the
phase-B sub-run hit its 50-attempt cap, and are not counted as calls). 99 calls returned HTTP 200
and 90 of them produced a parseable move. Latency below is over the 99 calls that answered;
failures are counted separately because a turn that never answers has no model latency to report.

| Phase | calls | answered | p50 s | p90 s | p95 s | p99 s | max s | mean s | >30 s | >60 s | >90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A sequential | 30 | 27 | 16.5 | 34.6 | 38.1 | 38.3 | 38.3 | 18.0 | 3 (11.1%) | 0 | 0 |
| B concurrency 5 | 73 | 72 | 12.7 | 49.0 | 68.7 | 112.1 | 112.1 | 21.7 | 18 (25.0%) | 4 (5.6%) | 1 (1.4%) |
| **overall** | **103** | **99** | **13.3** | **46.7** | **57.7** | **112.1** | **112.1** | **20.7** | **21 (21.2%)** | **4 (4.0%)** | **1 (1.0%)** |

Phase B is two windows on the same listing (25 calls, then 48) because the first hit the probe's
runtime guard. Both are concurrency 5 on the same key.

### Reliability — the bigger finding is not latency

| Outcome | Count | Share of 103 calls |
|---|---|---|
| answered with a parseable MOVE | 90 | 87.4% |
| answered 200, `finish_reason: length`, **zero content** | 9 | 8.7% |
| read timeout at 90 s (then 429s), no answer | 2 | 1.9% |
| HTTP 429 on all 3 attempts, no answer | 2 | 1.9% |

**9 of 99 answers (9.1%) were empty.** Every one of them burned the entire `max_tokens 1500` on
hidden reasoning — `reasoning_tokens == 1500`, `completion_tokens == 1500`, `finish_reason:
length`, `content` empty — and `canon.parse_response` correctly failed. In production that turn is
recorded as a malformed move and the seat auto-checks or folds. This is the known glm-5.3 failure
mode the 0G skill documents ("reasoning models need max_tokens of 1500 or more, or they return 200
with empty content"); at 1500 with no `reasoning_effort` the model still hits the ceiling on
roughly one turn in eleven. The shipped lane cannot raise the ceiling without changing the wire
body, and it cannot send `reasoning_effort` without breaking the hash.

Reasoning is not a rounding error: mean completion is 589.6 tokens of which **564.8 are reasoning
(95.8%)**. For the 90 good answers the means are 498.5 completion / 471.3 reasoning; the nine
truncated calls pull the average up.

Transport and rate limits: four calls produced no answer. Two (one in phase A, one in phase B)
waited 90.4 s for a read timeout and then took two 429s each; two more phase-A calls got 429 on
all three attempts and never reached the model. The 429s may be partly external — this key is
shared with other work on the host, so they are not purely the probe's own rate. A production
adapter retries up to eight times with backoff, which would push those turns past the 90 s clock
regardless.

### Reproduction — 99 of 99

Every one of the 99 answers carried a signed receipt. All 99 fetched from the provider's
`/v1/proxy/signature` endpoint; **99/99 signatures recovered to the registry's TEE signer**
(`0x878d588e92abedE728fE6E76dd46C4d7d1626c96`); **99/99 request hashes and 99/99 response hashes
equalled the locally computed canonical hashes**. Receipt fetch cost is small and stable: mean
0.46 s, max 0.52 s, against a mean model call of 20.2 s. Zero receipt failures, zero hash
mismatches, zero signer mismatches — including the calls that returned empty content.

### What this implies for a 45-hand table (~460 turns)

1. **Timeouts over 90 s.** 1 of 99 answered calls took 112.1 s → 1.0%. At 460 turns that is
   **4.6 turns expected, 95% interval 0.8–25.3** (Wilson). Counting the two 90.4 s transport
   timeouts as turn-clock losses as well: 3 of 103 = 2.9%, about 13 turns.
2. **Turns with no legal move.** 13 of 103 calls (12.6%) produced no parseable move — empty
   answers, rate limits, timeouts. At 460 turns that is **about 58 lost turns per table**
   (Wilson 95%: roughly 34–94). That is the number that decides whether `TURN_SECONDS = 90` is
   the binding constraint: it is not. The model returning nothing is.
3. **Sequential wall clock.** Phase A mean 18.0 s × 460 = **8,283 s ≈ 2.3 h** per table; the
   overall mean gives 2.65 h. At the 90 s cap for every turn it would be 11.5 h, so the cap is
   not what a normal table experiences.
4. **Inference cost.** Measured 748.8 prompt and 589.6 completion tokens per answered call, at
   the pinned listing's $0.15/M in and $0.50/M out:
   - $0.000407 per call, **$0.032 per seat** (79 turns), **$0.193 per table** (6 seats).
   - Including the wasted calls (79 good turns ÷ 87.4% ≈ 90.4 calls per seat): **$0.035 per seat**.

### Does ECONOMICS.md's assumption hold?

**No.** `docs/ECONOMICS.md` assumes 600 input and 200 output tokens per turn and $0.015 per seat.
Measured: **748.8 input (+25%) and 589.6 output (+195%)**, and **$0.032–0.035 per seat, about
2.2× the assumption**. Nearly all of the extra output is hidden reasoning billed at the output
rate. The input figure is close because the rendered envelope is 2.4–2.7 k characters; the output
figure is not, because glm-5.3-flash thinks before answering and the lane does not send
`reasoning_effort`.

The cost conclusion still stands: $0.035 per seat is 3.5% of the $1.00 ticket, and the gas leg
($0.37/seat) still dominates. What is wrong is the line item, not the viability. The price used,
$0.15/M in and $0.50/M out, is read from `GET /v1/providers` for the pinned listing
`0x2161…348c` (`pricing_usd` 0.00000015 / 0.0000005 per token); cached input is $0.03/M and was
not used by these calls.


## Honest limits

- One provider listing, one model (`glm-5.3-flash`), one day. Provider capacity and model
  behaviour both drift; the 0G catalogue churned repeatedly through November.
- Concurrency 5 is not a load test. It is one key's worth of five tables, which is the shape the
  next phase plans to run, not the 300-concurrent target.
- **Two runs, one dataset.** The first phase-A attempt (28 calls) lost its JSONL when another
  process replaced `e2e/artifacts/` mid-run; those calls were spent but are not in the dataset.
  The probe now rewrites both copies atomically on every row and mirrors outside the repo. The
  retained dataset is 115 HTTP attempts; with the 28 lost calls the run spent about 143 of the
  150-call budget (retries inside the lost attempt were not recorded, so the exact total is not
  recoverable).
- The two `abort` rows in the JSONL (indices 103–104) are budget skips, not calls; the six
  `abort`-labelled failures are the probe's per-call retry cap firing on 429, not a run abort.
- The key is shared with other work on this host, so phase-B 429s are an upper bound on this
  probe's own rate, not a clean measurement of it.
- Latency is wall time through `ZeroGModel.respond`: model time plus the receipt fetch plus any
  capped retry backoff. `model_s` (wall minus receipt) is recorded separately per row.
- p99 on ~100 calls is the 99th of 100: one call moves it. The p99 column is reported because the
  plan asks for it, not because n is large enough to trust it to a second.
- The strategy text is reconstructed from `docs/PERSONAS.md`; the shipped preset copy is not in
  this repository, so prompt length may differ by a few hundred characters from production.
