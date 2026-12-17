# The TEE lane cannot carry a strategy — measured, 2026-12-13

**Status:** resolved for play, 2026-12-13 — canon-v4/canon-v5 carry the strategy and the cards in
the attested messages, and a live TeeML game verifies (see "Resolution", below). The broker's
field-dropping limit still bounds what a receipt proves; it no longer blocks the lane.

## What was tried

After canon-v3 the request *is* the JSON body, and `ReceiptTee` compares the enclave's signed
`<reqHash>:<respHash>` against what we intend to anchor. It refused every turn. The guard is
correct — it is reporting a real mismatch. Five focused probes, each repeated:

| probe | result |
|---|---|
| baseline body `{model, messages, max_tokens, temperature, top_p, stream}` | **hash MATCHES** |
| baseline + any of our canon keys (`seat`, `hand`, `turn`, `table`, `rnd`, `view_root`, `turn_nonce`, `public_state`, `prompt`, `hole_cards`, `params`, `canon`, `envelope_version`) | **no match, one key at a time** |
| baseline + `reasoning_effort: "low"` | **no match** |
| all 2^20 subsets of the full 20-key canon body | **no subset matches** |
| 16 optional OpenAI keys × plausible value sets, every combination | **no combination matches** |
| `extra_body` (non-standard) | dropped: the signed hash is **identical to the baseline** |

## The measurements that settle it

**The broker drops unknown keys before hashing.** Two requests differing only by `seat: 3` produced
**byte-identical signatures** (`7b4854f9…`). The value never reached the enclave, so it could not
have been hashed. That is not a canonicalisation difference we can adapt to — the information is
gone by the time signing happens.

**The broker forwards and hashes a fixed OpenAI-shaped struct.** Adding `seed`, `stop`,
`frequency_penalty`, `presence_penalty`, `n` or `user` changes the signed hash **and our local hash
matches each one exactly** — so our canonicaliser is right, and those fields genuinely reach the
enclave. Our own fields do not.

**`reasoning_effort` is transformed, not forwarded.** It changes the signed hash but no form of it
(reworded, nested, lowercase, minimal, none, `thinking`, `chat_template_kwargs`) reproduces the
hash, alone or in any combination. Its effect on the *output* is real and necessary (see below),
but its effect on the *bytes* is opaque.

## Why this blocks the lane rather than merely annoying it

The game needs both halves at once, and they are mutually exclusive through this broker:

1. **The strategy must be in the hashed body.** Otherwise the enclave signs a request that does not
   contain the player's prompt, and F3-anchored verification says nothing about what the model was
   told. That is the entire point of the seat commitment.
2. **`reasoning_effort: low` must be set**, or the model spends the whole `max_tokens` budget
   thinking and returns **empty content**: measured at 256 tokens (`out=256, finish=length, ''`)
   and at 320 (`out=320, finish=length, ''`). Every turn would be a timeout.
3. **Setting it changes the signed bytes in a way no local construction reproduces** (above), so the
   receipt cannot be predicted, and `ReceiptTee` correctly refuses to anchor a pair it cannot check.

There is no ordering of these three that satisfies all of them through `router-api.0g.ai`.

## What this means for the product

The trust story does not break — it narrows, and the narrowing must be stated rather than papered
over:

- **What a receipt proves here:** the enclave signed *the inference request it received*, and the
  chain anchors exactly that hash pair. The response is genuinely the provider's.
- **What it does not prove:** that the request contained this seat's strategy, because the router
  strips non-OpenAI fields before the enclave sees them. A prompt commitment is therefore an
  on-chain claim about intent, not an enclave-attested fact, under this broker.

That is F-STRATEGY in its exact form, and `pp-verify`'s new SILO check only catches the *body* case
(a body whose `prompt` is not the committed one). It cannot catch a broker that drops the field
after we hash it.

## The three ways forward, each with a cost

**A. Two-request proof (no spend, works today).** Send the strategy in the `system` message as
ordinary prose — which the broker *does* forward — and drop the canon fields from the wire body.
`messages` is already hashed, so the strategy becomes enclave-attested. What is lost is the rest of
the canon document: `seat`, `hand`, `table`, `rnd`, `view_root` would no longer be covered by the
enclave's hash, only by our own `reqHash` for them. Cheaper than it sounds: those fields are already
anchored on chain independently (the leaf carries `turn`, `seat`, `kind`, `size`), so the enclave
adds nothing by repeating them. **This is the option I would take.**

**B. Ask 0G for a passthrough.** A header or flag that makes the router forward the body verbatim.
Correct and cheap, but it is someone else's roadmap, and the game cannot wait on it. Worth raising
as a product finding — this is precisely the kind of router-UX issue Stephen already reports to 0G.

**C. Verify against the provider directly.** Bypass the router and call the provider's own endpoint,
where the body we hash is the body the enclave is given. Best technically; needs a provider that
exposes a signed endpoint, and moves us off the router's rate-limit protection.

## Correction, same day: effort is a latency choice, not a correctness one

Probe `~/.hermes/cache/scratch/effort_probe.py`, strategy in the `system` message, standard keys only,
pinned glm-5.3-flash @ 0x2161583F:

| body | finish | reasoning tokens | wall | valid | reqHash matches enclave |
|---|---|---|---|---|---|
| effort=low, max_tokens 96 (x3) | stop | 1 | 2.2-11.3s | yes | **no** |
| no effort, max_tokens 96 | length | 96 | 4.6s | **no (empty)** | yes |
| no effort, max_tokens 1500 (x7) | stop | 358-733 | **28.4-43.7s** | yes | **yes** |

So the strategy-in-system body is already enclave-attested today. The real conflict is
`reasoning_effort` against the 30s `TURN_SECONDS` cap: without the effort setting the model thinks
for 28-44s, and 6 of 7 turns would have timed out.

## Decision needed

A, B or C. Until one is chosen, the honest state is: **the mock lane is production-ready and verifies
11/12; the genuine-receipt lane is proven at the single-turn level (`live_tee_proof.py`) but cannot
play a game under this broker**, and the reason is measured, not assumed.

## Resolution, 2026-12-13: canon-v4 ships and a live TeeML game verifies

Option A was taken, with one change. The wire body is only `model`, `messages`, `max_tokens`,
`temperature`, `top_p`, `stream` (see `docs/canon-v4.txt`). The strategy sits in `messages`, so the
enclave's own hash covers it. The game facts (`public_state`, `prompt`, seat, cards) travel in the
bundle, and `pp-verify` re-derives the model's view from them.

Two byte-level drifts had to be fixed before the enclave hash matched. Both were measured against
the pinned glm-5.3-flash listing, not inferred:

- Go's `encoding/json` writes a newline as `\n` (tab `\t`, CR `\r`). Our canonical writer emitted
  `\u000a`, so every message containing a newline hashed differently.
- The enclave signs sha256 of the whole response document (without `x_0g_trace`), not the MOVE
  text. The runner now hashes and publishes that document, and `parse_response` reads the MOVE line
  out of `choices[0].message.content`.

Live result (`e2e/run_e2e.py --hands 2 --fraud-hand 2 --model-lane 0g --tee-mode receipt`, 17
turns): REQ_HASH, RESP_HASH, SIGNER, MODEL, STATE, SILO, CHAIN all pass. The only failing check is
the planted F4 fraud (MOVE). Model latency 4.6-28.3s, 127-1448 completion tokens, every call
`finish=stop`. An earlier live run lost one turn to `finish=length` at max_tokens 1500, so the cap
is thin: one turn used 1448 of 1500.

Not resolved: why hand 1 turn 2 of the first v4 run became a timeout (the `act` reverted; the old
error text did not name the revert). `runner.py` now names the custom error, logs per-call latency
and prints how late an expired clock was, so the next occurrence can be diagnosed from the log.
