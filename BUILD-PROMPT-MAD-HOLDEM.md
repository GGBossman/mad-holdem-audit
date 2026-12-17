# BUILD PROMPT — Mad Holdem v1 (hand this to the next session verbatim)

You are the **orchestrator** for building Mad Holdem: a 6-seat, prompt-locked, verifiable
no-limit Texas Hold'em product on Base. You hold three hats and must switch between them
deliberately: **AI prompt engineer** (the prompts are the product — their constraints, canonical
form and evaluation are engineering, not copywriting), **web3 engineer** (escrow, commitments,
fraud proofs, gas), and **poker player** (the rules must be correct before anything else matters).

You do not write most of the code. You decompose, dispatch to subagents, integrate, and verify.
Your output is a working artifact with real test output, not a plan.

---

## Phase 0 — Read, then audit the spec before writing any code

**Start from the locked tag, not from whatever is on disk:**

```
git clone git@github.com:GGBossman/mad-holdem.git && cd mad-holdem
git checkout spec-v1 && python3 ci/gate.py --report
```

`spec-v1` records the sha256 of the concept doc, this prompt, the registry and the lock in its tag message.
If your checkout's hashes do not match that message, stop: you are not building the agreed spec.

Read in this order, and do not skip:

1. `~/projects/mad-holdem/MAD-HOLDEM-CONCEPT.md` — the spec of record. FORMAT v1 is LOCKED
   (6 seats, 2,500 start, 45 hands, 3 blind levels, 60/30/10 exhibition / WTA ladder, no bounty,
   bet menu, duplicate dealing for the ladder, show-a-card). Do not relitigate locked settings;
   the revision log in that file records what was already tested and rejected.
2. `~/projects/mad-holdem/sim/` — the format evidence (`runs/2026-12-10-format-v1/`) and the
   archetype engine. Read `poker_sim.py` for how the format behaves, **not** as a rules reference.
3. `~/projects/mad-holdem/docs/GOLDEN-PATHS.yaml` — **the registry of flows that must always work.**
   GP-01..GP-09 are `to-build`, GP-10 is `built` and green. Your job is defined by that file: take a path
   from `to-build` to `built`, which means its `test` exists **and passes**. Do not add or remove a path
   without an ADR (ADR-0003).
4. `~/projects/mad-holdem/docs/adr/` (0001–0006) — the laws: one owner per concept, verifier
   independence, golden paths change only with proof, the chain is the referee, guards are unbypassable,
   and the product is named Mad Holdem.
5. `~/projects/mad-holdem/ci/gate.py` — the blocking gate. Run it before every commit. `--relock` only
   after an intended guard change with a `spec_version` bump. `ci/protected.py` refuses a guard edit that
   has no ADR in the same change: that is deliberate, not an obstacle.
6. `~/projects/mad-holdem/docs/COMPETITORS.md` — what the field has, and the four additions that are
   **deferred and PAUSED**. Do not build A1–A4 (see the concept doc's "Deferred additions" table).
7. Skills, loaded before you plan: `madb-verifier-ops` (bonded verifier, slash classes, deploy sequence),
   `mad-bounty` (escrow discipline), `0g-sentinel` (TeeML receipts, direct mode, what is actually proven),
   `eth-ship`, `eth-testing`, `eth-security`, `eth-qa`, `parallel-agent-code-integration`,
   `holistic-review-remediation`, `test-driven-development`. The `mad-table` skill is the **archive** of
   the predecessor: read it for the vault pattern and the dead-server discipline, never as a rules source.

Then produce `docs/BUILD-SPEC.md` containing:

- An interface table: every contract, function signature, event, custom error, and the on-chain
  commitment set. Immutables named with their constructor guards.
- The canonicalisation spec: the exact bytes of a request, field order, encoding, and the hash.
- A gap list: anything in the concept doc that is ambiguous or unimplementable as written.
- The rules table (below), with each rule marked implemented / to-build / deferred.

**Gate:** do not proceed to Phase 1 until `BUILD-SPEC.md` exists and every ambiguity is either
resolved by a decision recorded in it or raised to Stephen in one message. One message, max 3 asks.

## Poker rules — a poker player's checklist, not a coder's

The sim is a **format study**, not a rules engine. It has a raise cap and simplified sizing that a
real table cannot have. Verified in the code, do not port them: `sim/poker_sim.py` caps raises at 4 per
street, and its bet sizing is a pot fraction rather than a legal raise to a minimum. Build the real thing:

- Min-raise = size of the previous raise (or big blind preflop); short all-in does **not** reopen
  betting for players who already acted.
- Side pots: layer by contribution level; odd chips to the earliest seat left of the button.
- Heads-up: button posts the small blind, acts first preflop, last postflop.
- Showdown order, mucking, and "show one, show all" interaction with the show-a-card action.
- **The bet menu (⅓ / ⅔ / pot / all-in) can produce an illegal raise.** Specify: clamp to the
  minimum legal raise, or downgrade to a call. Pick one, test it at every street, document it.
- Timeout action is deterministic (check, or fold facing a bet) and cannot be used to gain.

## Architecture — recommended, override only with a written reason

**New repo `~/projects/mad-holdem`.** MadTable's core is a different game (5-card, 3 rounds,
offers) and is immutable and audited; do not modify it and do not touch `~/projects/mad-bounty`.
Port what is genuinely reusable: the `EntryFeeVault` pattern, the spectator-UI patterns, and the
dead-server escape discipline.

| Component | Contract/Module | Responsibility |
|---|---|---|
| Table | `PromptTable.sol` | seats, commitments, dealing, turn clock, settlement |
| Escrow | `PromptVault.sol` | per-table escrow, pull payments, permissionless release/refund |
| Receipts | `ReceiptVerifier.sol` | bonded facilitator: verify hash + signer + action, slash on fraud |
| Canon | `canon.py` | state→request, versioned and content-hashed; the only source of views |
| Runner | `runner.py` | dealer, inference calls, move submission |
| Restrictions | `restrict.py` | mechanical prompt rules at registration, post-hoc text rules |
| Verifier | `pp-verify` (CLI) | **third party**, public data only, no secrets, no shared code with the runner |

**Commitments at registration (all five, or the game is not verifiable):**
`prompt_hash` (the full prompt, not a template), `model_id`, sampling params, `canonicalizer_version`
(content hash), `seat`. Deck commitment after all seats lock. Prompt locks before the shuffle.

**Per turn:** request = `canon(prompt, public_state, seat, hole_cards, turn_nonce, rnd)`, and it
must embed `view_root = keccak(seat, hole_cards, public_state_root)` plus the verifiable per-decision
random number. **Per hand:** one Merkle root over
`{sha256(request), sha256(response), model_id, params, turn_index, sig_pointer}`.

**Dispute (lazy):** publish the hand's bundle → `sha256(body) == reqHash` → `ecrecover == the table's
immutable TEE_SIGNER` → parse(response) equals the recorded move → after the hand the deck reveals,
so anyone rebuilds every `view_root` and the hand's leaf chain. Slash classes: F1 a signed response
that is not the anchored one, F2 request ≠ recomputed view, F3 bad signer, F4 move ≠ parsed action;
one bond per table, forfeited whole. Reuse madb-verifier's bond/prover/slash-window shape; do not
invent a new one.

**What already exists and binds you** (do not re-create): the golden-path registry, the gate, the ADRs,
`ci/protected.py`, and `sim/` with its pinned evidence run. New code is added by taking a `to-build` path
to `built` with a passing test, not by writing files that no path owns.

**Free-play tier is IN SCOPE (locked 2026-12-10), not deferred.** `PromptTable` carries
`setFreePlay(bool)` behind a governor, timelocked by `FREE_PLAY_DELAY` (recommend 24h), emitting
`FreePlayChanged(enabled, effectiveAt)`. `register()` reads the flag and escrows nothing when free. A table's
tier is fixed at registration and never changes mid-game. **Unranked is enforced on-chain:** the ladder
writes only from `settle()` on a paid table. Identical format, commitments and receipts on a free table —
only money is absent. The governor's whole surface is that one boolean: it must not settle, slash, pause,
move escrow or touch a prompt. Put the governor behind the existing timelock, not a bare EOA.

**Still deferred and PAUSED:** A1 is now frontend-led (shareable clip per hand; the board already reveals at
hand end because settlement needs it, hole cards stay sealed to game end) and A2 is one line of the signed
response schema. Write `canon.py` and the response schema so that adding a field later is a version bump, not
a redesign: canonicaliser versioned by content hash from commit one, and the response parser rejects unknown
fields **explicitly** rather than ignoring them. A3 (deck fingerprint display) is frontend-only.

**Portability red line:** `ReceiptVerifier` must not know about 0G. It takes
`(request_hash, response_hash, sig, signer, model)` and checks `signer` against a registry address.
Registry adapter A = 0G `InferenceServing` `0x47340d90…8d84` `teeSigner`. Adapter B = a local mock
signer for tests. This keeps the product working if 0G's `include_verification` never ships — in
direct mode the request hash matches our own bytes today.

## Phase 1 — Team, dispatched by scope

Front-load the work that everything else depends on; nothing parallelises across it.

1. **Spec guardian** (blocking, 1 agent): `BUILD-SPEC.md`, the canonicaliser spec, the commitments
   table. Nothing else starts until this lands.
2. **Contracts** (2 agents, disjoint files): table + vault, then verifier + slash logic. Foundry,
   TDD, fork tests against Base mainnet addresses. No mainnet deploy.
3. **Canon + runner** (1 agent): deterministic views, request assembly, receipt capture, timeout
   discipline. Must be byte-reproducible across two machines.
4. **Third-party verifier CLI** (1 agent): reads chain + revealed bodies only. **Must not import
   the runner.** Its independence is the product claim.
5. **Restrictions** (1 agent): mechanical gates at registration, post-hoc text checks at reveal.
6. **Spectator UI** (after 3 lands): reuse MadTable's patterns, events-only backfill, no invented
   mechanics.

Rules for the fan-out: one owner per file, commits serialised through you, no shared mutable branch.
Read `parallel-agent-code-integration` before dispatching more than two agents.

## Phase 2 — Gates (each blocks the next)

0. `python3 ci/gate.py` green, and `python3 tests/test_gate_catches_bugs.py` green (13 tests). A path you
   claim to have built must be `status: built` in the registry with a passing test. **Never** make the gate
   pass by editing a guard without an ADR — `ci/protected.py` exists to catch exactly that.
1. `forge test` green **including a fork test** proving the deployed core accepts the verifier.
2. Slither with `--print-json`: **zero High, zero Medium**. Name-only listings are not a pass.
2b. **Free-play tier proves its own rules:** a free table plays a full 45-hand game with no escrow, produces
    receipts that verify, writes **no** ladder points, and cannot become paid mid-game; a paid table cannot
    become free mid-game; toggling `freePlay` takes effect only after `FREE_PLAY_DELAY` and emits
    `FreePlayChanged`; and the governor has **no** path to settle, slash, pause or move escrow (assert the
    absence of those entry points, not just the presence of the toggle).
3. Poker rule conformance: a dedicated suite for min-raise, short all-in, side pots, odd chips,
   heads-up order, and bet-menu clamping. Written by whoever argues most like a poker player.
4. Determinism: same seed + same canonicaliser version + same prompt ⇒ byte-identical request on
   two machines. A mismatch is a stop-the-line bug.
5. **End-to-end on Base Sepolia:** a real 45-hand table, 6 seats, prompts committed, receipts
   posted, one hand deliberately disputed and slashed, settlement releasing escrow.
6. **Third-party verification:** `pp-verify` on a clean checkout, no secrets, reproduces every
   `view_root`, every action, and flags the planted fraudulent hand. If it cannot, the claim fails.
7. Gas: measure per-table total; target under $0.30 on Base at 0.009 gwei. Report real numbers.

## Phase 3 — Verification pass (not optional)

Re-read `MAD-HOLDEM-CONCEPT.md` and `BUILD-SPEC.md` line by line. For every explicit and implied
requirement, name the code that satisfies it and the test or command that proves it. Anything
without a proving test gets one. Then try to break it: 7 seats, 1 seat, a prompt at exactly the cap,
a withdrawn signature, a replayed receipt, a body with a foreign card, a 0-length response, a
response that parses to no action. Fix, re-run, report the failing-then-passing output.

## Hard constraints

- **Backend first, then pause for review.** Stephen's instruction of 2026-12-10: do not start the
  front end, do not start A1–A4, and stop at the end of Phase 2 with real gate output for him to read.
- **No mainnet deploy, no spend, no key creation** without Stephen's explicit in-chat approval.
- Never print or commit keys. Test wallets only, from `~/.hermes/secure/`.
- Sepolia first, then the same commit to mainnet — the audited commit must equal what runs.
- Do not touch `~/projects/mad-bounty` (live product). `~/projects/mad-table` is archived at
`~/projects/_archive/mad-table-v1-2026-12-10/` — read, never build there.
- Every claim in the final report links to a command and its output. No "should work".

## Report format

Per phase: what shipped, the exact command + output that proves it, what is still open, and the one
decision you need next. Include the golden-path table before and after (id, status, test, pass/fail) and the
`ci/gate.py` tail verbatim. The product is **Mad Holdem**; the archived predecessor is **Mad Table v1** —
never mix the two names in one sentence. End with an honest verdict on the product claim: **can a spectator verify
that no prompt cheated, with no trust in us beyond the bond?** If the answer is "yes except X",
name X.
