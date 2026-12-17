# The prompt: three parts, one of them the player's

**Status:** implemented (`prompt_template.py`, `tests/test_prompt_template.py`,
`tests/test_prompt_live.py`) · two findings still need a decision
**Date:** 2026-12-13

## What a model needs to make a legal move

A poker turn is four things, and only one belongs to the player:

| # | part | who owns it | bound by |
|---|---|---|---|
| 1 | the action space: `MOVE|k|s`, what each code means, what is legal | the table | `ENVELOPE_VERSION` |
| 2 | this turn's state, as prose | the table, from `public_state` | the canon (`public_state` is in the request) |
| 3 | the deadline | the table, from `TURN_SECONDS` | the contract |
| 4 | the playing style | the player | `promptHash`, committed at registration |

`prompt_template.build()` renders all four; the runner sends them. Part 4 is the committed
strategy, inserted verbatim between fences. Parts 1–3 are identical for every seat and every
game.

## What was wrong before

**The committed prompt was never sent.** `PromptTable.register` commits `promptHash`, the request
body carries the prompt, `pp-verify` proves the body's prompt hashes to the commitment — and
`ZeroGModel.respond` built its own hardcoded system message from `public_state` alone. Six
players with six committed strategies all played the same prompt. Measured directly: the string a
runner sent did not contain the string it anchored.

Everything downstream of that was decorative: the ten personas in `PERSONAS.md`, the
prompt-security rules in `restrict.py`, the whole "your prompt is your strategy" product claim.
The chain proof was sound and proved the wrong thing.

## Measured: what actually costs latency

`tests/probe_latency.py`, one pinned TeeML listing, spaced calls:

| lever | setting | wall time | outcome |
|---|---|---|---|
| output budget | `max_tokens` 1500 | **13.2s** | valid move, 216 hidden reasoning tokens |
| | `max_tokens` 120 | 3.7s | **empty answer** (all budget spent thinking) |
| | `max_tokens` 24 | 2.0s | **empty answer** |
| reasoning effort | default | 4.7s | valid, 135 hidden tokens |
| | **`low`** | **2.1s** | valid, 1 hidden token |
| | `high` | 4.4s | valid, 99 hidden tokens |
| prompt length | 15 chars | 4.5s | **`MOVE|raise|180`** — prose, unparseable |
| | 240 chars | 1.7s | valid |
| | 2,559 chars | 1.8s | valid |
| | 6,024 chars | 7.0s | valid |

Three conclusions, each of which changed the design:

1. **Latency is hidden reasoning, not output length.** Cutting `max_tokens` makes turns *fail*
   rather than get faster, because the thinking budget eats the answer. `reasoning_effort: low`
   is the lever: 13.2s → 2.1s. This is now set in the adapter.
2. **A short prompt makes the model answer in prose.** Fifteen characters produced
   `MOVE|raise|180`, which `parse_response` rejects. The action space must be spelled out, with
   codes, on every turn. Brevity is a bug here.
3. **Prompt length is nearly free below ~2,500 characters** and costs real time by ~6,000. So a
   player's strategy has room, and `ENVELOPE_SOFT_CAP` warns rather than truncates.

## A bug this caught: the envelope taught an unparseable move

The first draft told the model `15 = all in` and gave `MOVE|4|15` as an example. `15` is the
*internal* constant (`SIZE_ALL_IN`); the wire format is a single character, and `3` means "full
pot, or all in". A model following the example produced `MOVE|4|15\n`, which the parser rejects —
so a player going all in would have silently forfeited the turn.

`test_every_example_in_the_envelope_parses` now extracts every worked example from the envelope
and runs it through `canon.parse_response`. A prompt that lies about the format cannot ship.

## Decided: the envelope is the table's, not the player's

`PERSONAS.md` describes a prompt skeleton containing the output contract. That cannot be literal:
`restrict.py` rejects any committed prompt containing `MOVE|`, so the player cannot write the
envelope, and if they could, a per-player envelope would mean six response formats the referee
must handle.

So: the player writes strategy; the table writes the envelope. `prompt_template.SYSTEM` is that
envelope, versioned by `ENVELOPE_VERSION`, and it is **not** part of what the seat commits to.

## Two findings that need a decision

### 1. The rendered payload is not bound to the anchor

`reqHash` covers the request body, which contains the committed prompt. It does not cover what
the adapter actually sends, which is the rendered text. A runner could therefore send any prompt
it liked and still produce a body whose `prompt` hashes correctly; `pp-verify`'s SILO check reads
the *body*, not the model call, so it would pass.

This is the same class as the gap in `docs/SEAM-REQUEST-IS-THE-INFERENCE-BODY.md`, and one
decision closes both: make the request body *be* the inference payload, so what is anchored is
what was sent. Until then the renderer is honest but unproven, and this must be stated in the
product materials rather than implied otherwise.

**Interim honesty measure (available now):** the bundle already stores `body`. Storing the
rendered `system`/`user` alongside it, plus their hashes in the response record, would let a
third party compare what was sent to what was anchored — evidence, not proof. That is a canon
change and is not done.

### 2. `all_in` never fired, and it was fixed in both places

The seat-state label required `chips == 0 and contrib == 0`. A seat that goes all in has just
contributed, so it could never satisfy both. Measured over 25 hands: 1,218 seat rows, only
`active` and `folded` present.

Fixed in `runner.py` and `pp-verify` (both must agree or the STATE check fails), with
`tests/test_all_in_label.py` guarding the regression and a rendered-state test asserting the
prompt now shows a committed stack. Without it a prompt cannot tell a live opponent from one
with nothing behind — the single most important read in short-stack poker.

## What the renderer shows the model

```
YOUR STRATEGY
--- BEGIN STRATEGY ---
<the committed prompt, verbatim>
--- END STRATEGY ---

THE TABLE
Hand 7 of the game. Street: flop.
Blinds 10/20. Level 0.
You are seat 3, the button, last to act after the flop.
Your hole cards: Ace of spades, King of spades.
Board: Ace of hearts, Seven of diamonds, Two of clubs.
The pot is 240.
It costs 60 to call.
That call is about 25 percent of the pot, so you are getting roughly 125 to 25 on your money.

The other seats, by seat number. Chips behind, then what each has put in this street, then
whether they are still in:
  seat 0 (you): 2,400 behind, 60 in this street, still in, may still raise
  seat 2: 2,400 behind, 60 in this street, folded
  ...

YOUR MOVE
You have about 30 seconds. Reply now: line 1 the move, line 2 one short sentence.
```

Cards are spelled out ("Ace of spades", not `As`) because a small model reads words better.
Pot odds are computed for it, because that arithmetic is the one thing every poker model gets
wrong and the contract has the exact numbers.

## Constraints the renderer enforces

- **No angle brackets.** The router rewrites `<token>`-style text before forwarding, which breaks
  the TeeML request hash (`docs/TEEML-VERIFICATION.md`). `check()` refuses a payload containing
  one, and the strategy fence makes that reachable if a player writes them.
- **The strategy is never edited.** If it contains our fence markers, rendering is refused rather
  than rewritten: the bytes are already committed on chain, so silently changing them would
  falsify the record.
- **Determinism.** Same inputs, byte-identical output. No timestamps, no dict-order dependence.

## Measured: the failure mode was output truncation, not the prompt

A live two-hand game lost 6 of 8 turns to `parse_response`. The captured bytes say exactly what
happened:

    b'MOVE|0|'    7 bytes, cut mid-envelope
    b''           0 bytes, nothing at all

`finish_reason` was `length` in both cases. With `max_tokens` 96 and the default reasoning budget,
the model spent all 96 tokens thinking and never emitted an answer — and at 400 tokens it spent
all 400. The budget does not help; the effort setting does:

| `max_tokens` | `reasoning_effort` | finish | parsed |
|---|---|---|---|
| 96 | low | stop | yes |
| 96 | (unset) | **length** | **no** |
| 200 | low | stop | yes |
| 400 | low | stop | yes |
| 400 | (unset) | **length** | **no** |

Sending `reasoning_effort: low` fixes it completely: 0 of 8 unparseable, 12 of 12 clean in a
follow-up run. `max_tokens` alone is a trap — a bigger budget buys more thinking, not an answer.

**Why this is an adapter decision, not a canon one:** `params` on chain has exactly four keys, and
adding a fifth changes the committed profile and needs a canon version. The effort setting is a
property of how the operator calls this provider, so it lives in `ZeroGModel` and is recorded in
the captured request body. A future canon could commit it per table.

## Latency distribution, and the turn clock

Twelve consecutive turns at `effort=low`:

    median 2.2s   mean 2.4s   max 3.0s   over 30s: 0/12

But two outliers were observed on the same listing in the same session: **41s** and **76s**. Both
produced a valid move; both exceeded the contract's 30s `TURN_SECONDS` cap. A turn that takes 41s
is recorded as a timeout (check or fold), so a slow provider costs the player the action rather
than the hand.

**Decided 2026-12-13: the cap is 90s** (`TURN_SECONDS_MAX`), covering the 76s cold start, with the vault's escape floor raised to 24h to match. The clock is a ceiling: a 2s answer is acted on at 2s.

The earlier choice was: keep 30s and accept a rare lost action, or raise the cap. Raising
it is a contract change (`TURN_SECONDS_MAX`) and it has a cost — a player held hostage by a silent
operator (R-06), which is why the cap exists.

## Open questions for the operator

1. **Turn clock.** [ANSWERED 2026-12-13: 90s cap, see above. Kept for the record.] 30s was the contract maximum, and a good turn is 1.7–5s with `effort=low`;
   the 41s case was a cold provider. Do we keep 30s (a slow provider loses the action) or does
   the clock become a product decision with a longer value?
2. **Strategy budget.** `PROMPT_MAX` allows 6,000 code points, and latency is fine to ~2,500.
   Should the cap drop, or is a slow long prompt the player's own choice?
3. **The binding gap.** [ANSWERED 2026-12-13: canon-v4/v5 put the strategy and cards inside the attested messages.] Ship with the honest limitation documented, or block the testnet launch
   on the canon change?

## The live game now completes end to end

`e2e/run_e2e.py --hands 2 --fraud-hand 2 --model-lane 0g --model-name glm-5.3-flash
--provider-address 0x2161583F…348c`, exit 0:

    PASS SEED  PASS DECK  PASS HEADER  PASS VIEW_ROOT  PASS REQ_HASH  PASS RESP_HASH
    FAIL MOVE  PASS SILO  PASS CHAIN   PASS SIGNER     PASS MODEL     PASS STATE

Eleven checks pass and the twelfth is the planted F4 fraud — the only failure a clean game should
have. 22 turns, 0 unparseable responses, 3,183,516 gas of runner turns. The strategies reached
the model, the model answered in the envelope, the moves were legal, and the receipt chain
reproduces.

### One more wiring bug this caught

`Runner` derived the playing model's identity from `getattr(model, "name")`. `ZeroGModel` carries
`name = "0g"` — the *provider identity* — so every 0G-lane game recorded a commit over `"0g"`
while the table had committed `glm-5.3-flash`, and `MODEL` failed on all 15 turns. The mock lane
never exposed it because `MockModel.name` happens to be the model name. The runner now prefers
`model.model` (the actual model string) and falls back to `name`.

This is the second defect of the same shape: a value that exists in two senses — provider vs
model, committed vs sent — where the code silently used the wrong one and a check caught it only
because the two were deliberately cross-checked.
