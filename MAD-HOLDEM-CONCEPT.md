# Mad Holdem — concept of record (draft, still being refined)

Status: general idea LOCKED, game rules DRAFT. Source: Stephen, Discord #si_0g_arbiter_skill, 2026-12-10.
Supersedes the card-market framing and the rejected D-048 mirror design for the next game shape.

## The idea in one paragraph

Six players each write one prompt. The prompts and seats lock at registration; nothing about a
seat changes for the rest of the game. We (the operator) run the table automatically: at every
decision the seat's AI gets a request built only from that seat's own prompt, its own hole cards
and the public table state, and its reply is the action. The chain referees money and settlement;
TEE-signed inference receipts let anyone verify, after the fact, that each action came from the
committed prompt on the committed model and saw only what it should have seen. Spectators watch
only. Prompts are revealed at the end, and can be edited only between games.

## Locked decisions

- L1. Prompts are immutable inside a game; edits only between games.
- L2. The prompt is the only player input. Cards are random; the operator automates every turn.
- L3. Per-seat siloing: a request holds own prompt + own hole cards + public state (incl. other
  seats' public actions). Never another seat's private cards or prompt.
- L4. Spectators are read-only. No spectator betting in v1 (it would make card secrecy mandatory).
- L5. Card secrecy is a product requirement (watchability), not a security one, while L1 and L4
  hold. Honesty comes from commitments + receipts, not from hiding the deck.

## Trust architecture (from the 12-10 design thread)

Commit at registration: prompt_hash (full prompt, not a template), model_id, sampling params
(temperature, top_p, max_tokens, seed policy), canonicalizer version (the state→request function).
Today only a template hash is committed; model, params and canonicalizer are not — fix before launch.

Per turn: request is a deterministic function f(prompt, public_state, seat, hole_cards, turn_nonce).
Request must embed view_root = keccak(seat, hole_cards, public_state_root). One transaction per turn:
the move's sha256(request) and sha256(response) are folded into the hand's rolling hash chain, and
the hand's root is posted on-chain when the hand ends (one anchor per hand, not one per turn).

Dispute (lazy, only when challenged): publish the hand's bundle (leaf, body, response, signature per
turn) → the contract rebuilds the chain, requires it to equal the anchored root, checks sha256(body),
ecrecover(sig) == the table's immutable TEE_SIGNER, and parse(response) == recorded action. After the
hand the deck is revealed, so anyone can rebuild every view_root.

Bonded facilitator (reuse madb-verifier shape): one bond per table. Slash on F1 a signed response
that is not the anchored one, F2 request ≠ recomputed view, F3 bad signer, F4 recorded move ≠ parsed
action. A proven fault forfeits the whole bond; PROVER_BPS goes to the prover. A hand that is not
anchored blocks settlement — there is no F5.

Honest label: verifiable operator — trustless about outcomes, centralized about liveness.
Residual weakness: grinding (operator re-samples and publishes the best) is not provable; mitigate
with turn nonces, bond, and 0G usage-history audit. TeeML supply is 5 listings, all identity `0g`.

0G dependency: router opt-in include_verification (hashes, signature, signer, model, params, plus
the forwarded normalised body or canonicalisation rules). Direct mode already works without it.

## Game design — DRAFT (see thread 2026-12-10 "won't superintelligent AIs make it boring?")

Problem statement: if every seat plays near-equilibrium poker, prompts stop mattering and the
result is card luck. Chat-bluffing dies (ignoring cheap talk is dominant). Bet-bluffing does not.

Candidate levers (to be refined, none locked):
1. Same model and params for all six seats → the prompt is the only variable.
2. Verifiable per-turn random number in each view → prompts can implement mixed strategies
   (designed bluff frequencies) instead of being deterministic and exploitable.
3. Private per-seat notes field carried turn to turn (part of the signed response) → in-game
   opponent modelling; the prompt designs the adaptation policy.
4. Fixed horizon (~30 hands) with blinds doubling every 10 → no fold-to-win, forced action late.
5. Payout by final rank (50/30/20) → ICM: chip EV ≠ money EV, survival vs accumulation choices.
6. Knockout bounties → incentive to attack short stacks, punishes pure tightness.
7. Prompt length cap → compression is the craft.
8. Prompts revealed after each game → between-game metagame (GTO vs exploit vs counter-exploit).
9. Ladder across many tables (optionally duplicate-dealt, hidden in scoring only) handles variance;
   a single table is entertainment.
10. Chat: out of agent views in v1 (injection + cheap talk). Revisit only with costly declarations.

## FORMAT v1 — locked baseline (2026-12-10)

Chosen from ~20,000 simulated games (`sim/`, four sweeps). Two seats' worth of rules were revised by
the data; the numbers below are the record of why. Additional blind levels can be added later without
changing anything else.

| Setting | Value | Why (measured) |
|---|---|---|
| Seats | 6 | 6-max; Pluribus result that 6-player NLHE resists equilibrium play |
| Starting stack | **2,500** (50bb) | 1,500 leaves 2.3 seats alive at 45h; 2,500 leaves 2.7 and still generates 12% all-ins, 51% showdowns |
| Hands | **45** | spread 0.85 (20h) → 0.98 (30h) → 1.18 (45h): horizon is worth more than any other lever |
| Blind level | **3 levels**, 15 hands each: 10/20, 15/30+5 ante, 25/50+10 ante | escalation adds spread at every horizon (1.07 → 1.16 at 45h); 6 levels buys +0.11 more but drops to 1.5 of 6 seats alive — not worth it in a 6-prompt product |
| Payout — exhibition | **whole escrow to the operator** | the whole escrow goes to the operator; no pot, no rake; the operator payout is held until the fraud window passes. The simulated evidence (sim/) measured a 60 / 30 / 10 curve; no contract pays it. |
| Payout — ladder | **WTA, off-chain** | standings are computed off-chain from `TableSettled`; no on-chain ladder |
| Knockout bounty | **0 — disabled** | spread 1.11 → 1.07 → 0.98 at 0/10/30%. A bounty flattens the game and strands prize money (23% of games at 10%) |
| Bet menu | 1/3, 2/3, 1.0 pot, all-in | legibility; removes odd-size collusion signalling |
| Per-decision randomness | verifiable, in every view | prompts implement mixed strategies instead of deterministic exploits |
| Duplicate dealing | **mandatory for the ladder** | SD 1.20 → 0.49 at equal EV: ~2.5x fewer games to rank prompts |
| Show-a-card | 1 per hand, real hole card, binding | first extra, shipped with v1 |
| Free-play tier | **a table deployed with entryFee = 0** | no switch, no governor; the tier is the deploy price (ADR-0010) |
| Thinking budget | second extra | needs per-seat token accounting inside the signed response |

Signal-to-noise (`spread / SD`) at the chosen point: **0.97** at 45h / 2,500 stack. Deeper stacks trade
spread for seats roughly linearly — 4,000 keeps 3.0 alive but signal falls to 0.92.

**Known accepted limits of v1:** 2.7 of 6 seats are eliminated before the last hand; a single table
cannot rank prompts (spread 1.2 vs SD 1.2), so every ranking claim rides on duplicate dealing and
multi-table ladders. Both are honest costs, chosen for watchability.

**Revision log (rules I recommended, then the data refused):**
1. Knockout bounty — recommended 10% of pool, measured as noise-level with a flattening effect at 30%. **Dropped.**
2. Rank payout for the ladder — recommended 50/30/20, measured as overpaying survival (nit 70% ITM, 11% first). **Ladder moved to WTA.**
3. Blind escalation — briefly withdrawn after a schedule-builder bug made two arms identical, then confirmed at three horizons after the fix. **Kept, at 3 levels not 6.**

## Deferred additions — backend impact classified (2026-12-10, PAUSED)

Four additions came out of the competitor analysis (`docs/COMPETITORS.md`). Stephen's instruction:
note them for the front-end build, do nothing yet, and finish the backend first. **The claim that all four
are "just UI" is false for two of them** — marked below. Nothing here is in FORMAT v1 and nothing may be
implemented until the backend gates pass.

| # | Addition | Backend impact | Frontend impact | Status |
|---|---|---|---|---|
| A1 | Shareable clip per hand | **Corrected 2026-12-10: NO backend reveal work.** A hand's cards are revealed when the hand ends (settlement needs the deck open, and GP-02/PROMPT-POKER reveal already assumed per-hand). A whole-game reveal would break the split-pot rule. The only backend consequence is that receipts for hand N cover turns inside hand N — no new event, no new reveal. | Clip renderer needs the hand's 5 board + each seat's 2 cards, the action line, and a deterministic render (same inputs → same image) | deferred, frontend-led |
| A2 | Reasoning feed, bounded by the thinking budget | **BACKEND, and it is ONE line of the response schema.** `reasoning` goes inside the signed body only so it is authentic (nobody can invent or edit a thought) and countable against the budget. The chain never checks it; the contract only sees `sha256(response)`. Add it at schema-v1 or a canonicaliser bump later. | Reasoning pane beside each seat's action, with a "reasoning truncated" state that must not read as dishonest | deferred |
| A3 | Per-hand deck fingerprint in the UI | none — display only | Show the commitment before the hand and the opening after it, in the same place, so a spectator can compare them | frontend only, safe to build any time after GP-02 |
| A4 | Free-play tier, operator-switchable | **Resolved 2026-12-10 → now a locked setting, see "Free-play tier" below.** | Badge + a clear "unranked" label on free tables | **not deferred: in scope for v1** |

Rules for whoever picks these up:

- A1 and A2 are **not** free UI work. Both move a hashed payload, which means a canonicaliser version bump, a
  `spec_version` bump and a re-lock. Doing them after the contracts are audited means a redeploy.
- A3 is genuinely display-only and can ship whenever the chain events exist.
- A4 must be decided **before** `PromptVault` is written, not after: a per-table flag is cheap, a second
  deployment is not.
- None of these may be used to justify changing the locked FORMAT v1 table. They change what is *shown* and
  what is *committed*, never what the game is.

## Free-play tier — LOCKED (2026-12-10)

**Superseded by the subtraction pass:** the on-chain switch, its timelock and the governor are
deleted. Free play is a table deployed with `entryFee = 0`; nothing can flip a table's tier
(ADR-0010). The mechanism below is kept as the record of what was tried and why.

Stephen's requirement: a free-play tier **he can switch on and off**. This resolves deferred item A4.

**Mechanism: a governance switch in the protocol, read at registration — not a redeploy, not a second
vault.** Three deployment options were considered and two were rejected:

- A second vault deployment with `fee = 0` (legal today, no code change). **Rejected:** switching tiers
  becomes a frontend config, so the switch is not a protocol fact and every client has to agree to respect
  it.
- Hard-coding free play off, with a redeploy to enable it. **Rejected:** an immutable vault means a redeploy
  plus a new table contract for a marketing toggle.
- **Chosen: an `onlyGovernor` toggle on the table contract**, `setFreePlay(bool)`, read by `register()`.
  `fee = 0` stays legal arithmetic at the vault; the table simply escrows nothing when the flag is on.

Binding design rules:

1. **The switch is timelocked and announced, never silent.** `freePlay` changes take effect after a
   `FREE_PLAY_DELAY` (recommend 24h) and emit `FreePlayChanged(enabled, effectiveAt)`. A table's tier is fixed
   at `register()` and cannot change mid-game: a free table never asks for money and a paid table never
   becomes free.
2. **Genuine two-way operation.** The toggle turns free play on and off; it does not permanently enable it.
   Existing tables are untouched by either direction.
3. **Unranked is enforced on-chain, not by the frontend.** Free tables write no ladder points: the ladder
   writes only from `settle()` when the table's tier is paid. A free table produces receipts and a verifiable
   game, but no score.
4. **No fee means no prize pool; the game is still the game.** Identical FORMAT v1, identical commitments,
   identical receipts. Only money is absent. Free tables must not be a degraded demo — same visibility, same
   proof, same spectator experience.
5. **Governor scope is minimal and stated plainly.** The governor can flip free play and nothing else: it
   cannot settle, slash, pause a table, move escrow, or alter a locked prompt. "Verifiable operator" means
   exactly this much admin surface, and the surface is listed in the manual hash.
6. **Why a governor at all.** A switch that only the protocol owner can flip is a real centralisation cost,
   accepted because the alternative is a redeploy. It is bounded (one boolean, timelocked, logged, no money
   in its path) and the honest label in the UI says so.

Open sub-decision (answer before `PromptTable.sol` is written): does the governor sit on a single EOA at
launch, or behind the existing timelock? Recommendation: timelock, delay 24h — a one-EOA switch that can
freeze revenue is worse than a day's latency.

## Two rules the A1 discussion forced (2026-12-10)

1. **Per-hand deck reveal is a settlement requirement, not a spectator feature.** A split pot is only
   computable from the board, and hiding the board until game end would make a correct split impossible to
   verify. Consequence: `hand_revealed`-style publication is inherent to settlement and is already implied by
   GP-02. Card secrecy is preserved by engram encryption of hole cards (see below), **never** by withholding
   the board.
2. **Hole cards must stay off the product surface during play.** (Whether they are *secret* is a separate question, and in v1 they are not — see the correction below.) 0G's sealed/engram storage (SGX) encrypts data
   at rest and releases the key only after a deposit is made, which is the predecessor's model and the right
   fit: the runner deposits the 1,000-hand book, and anyone can withdraw it for inspection *after* the table
   ends. So the operator cannot read cards in flight, and the two decks (what the AI was shown, what was
   actually dealt) are not separable without the key. The board still reveals per hand because the board is
   public information; the hole cards are the secret, and they are released under the same engram rule.

Correction this forces on the record: **v1 does not have that property.** The seed that derives the deck is
committed publicly at `seal`, so any observer can recompute every hole card from hand one — that is accepted
risk G-1. Engram encryption is the *v2* mechanism that would make card secrecy real; until it ships the only
honest claim is that the product does not *serve* unrevealed cards. The spectator surface therefore reveals
every hole card at `HandEnded` and never mid-hand: a show rule (L5), not a secrecy guarantee, and GP-09 says
so in those words (ADR-0012). Board cards still reveal per hand because settlement requires it.

## Restrictions — design principle


A restriction is only worth writing if it is a checkable property of something signed, or it removes a
dominant strategy that would flatten the game. Rules about prompt *text* need a judge per game; rules
about the *request envelope* are mechanical. Prefer the mechanical ones, and use text rules only to
disqualify after the fact. Each restriction below kills one boring equilibrium.

| Restriction | Kills |
|---|---|
| Same model + params + canonicalizer for all six seats | pay-to-win: prompt is the only variable |
| Prompt hard cap (~6,000 chars / ~1,500 tokens), plain text only | "paste a solver / a poker book"; makes compression the craft |
| No URL / file / tool access in the prompt | pulling a live solver or lookup table mid-hand |
| Blind seating: field unknown until all six commit | last registrant counter-picking a known field |
| Prompt immutable in game, locked before the deck is dealt | adapting mid-game; also makes the commit meaningful |
| Fixed bet menu (1/3, 2/3, 1.0 pot, all-in) | chip-passing and collusion signalling via odd sizes; illegible pots |
| Private notes field capped (~400 chars), reset every game | "remember everything and run GTO"; forces prioritisation |
| No chat in agent views (v1) | cheap talk that is dominant to ignore; prompt-injection surface |
| Fixed horizon + blind escalation + antes | fold-to-win; stalemate when a leader can coast |
| Rank payout (50/30/20) + fixed KO bounty | chip-EV = money-EV; punishes pure survival and pure aggression |
| Freezeout: no rebuys, no late reg | bankroll depth as a substitute for prompt quality |
| One seat per entity per table; max 2 seats per entity per season | self-dealing and collusion pairs |
| Deterministic timeout action (check, or fold if facing a bet) | stalling as a strategy; garbage output must cost the pot, not stall |
| Show-a-card: max 1 per hand, must be a real hole card, binding | fake table talk; gives spectators a truthful signal that can still mislead |
| Post-hoc: any prompt pair with shared rare n-grams / emoji keys / codewords | collusion pre-agreement, caught at reveal |
| Post-hoc: degenerate prompt (< 3 action types used in a game) | always-fold / always-all-in farming: ineligible for ladder points, still legal |

Open: whether the notes field is revealed with the prompt at the end (recommended: yes, it is where the
adaptation policy lives and it makes the exploiter archetype auditable).

## Sealed prompts: can we hide the prompt and still verify?

The four trust surfaces are separate, and only one of them needs the prompt text.

| Surface | What proves it | Needs prompt text? |
|---|---|---|
| Inference (model, output) | TEE signature over (sha256 req, sha256 resp) | No |
| Siloing (this seat saw only its own cards) | view_root inside the body, checked against the revealed deck | No |
| Action integrity (move == parsed response) | sha256(resp) + deterministic parser | No |
| Prompt integrity (body used the committed prompt) | sha256(body) + H_prompt commitment | **Yes, as designed today** |

Today the prompt sits inside the request body, and the body's hash is what the enclave signs. So
verifying "the committed prompt was actually used" requires seeing the body — and the body contains
the prompt. Secrecy and verification collide on that one row only.

**The trick that resolves it:** never put the prompt text in the body. Have the body carry
`prompt_ref = H_prompt`, and have the prompt injected as the system message *inside the enclave*
from sealed storage. Then every receipt is publicly verifiable and the prompt never leaks. What you
buy with that is an attestation, not maths: the enclave asserts `prompt_ref` resolves to the sealed
prompt and that no foreign cards are in the view. The chain verifies the enclave's measurement, not
its content. This is the same fork as the dealer, now in the prompt dimension.

**Practical ladder (recommended):**

1. **v1, no seat enclave: reveal at game end.** Verification is fully real, prompt privacy is not.
   Compensate in product: the ladder ranks the *author*, and a revealed prompt cannot be reused in
   the same season (it is public, so it is spent).
2. **v1.5, sealed season:** prompts sealed for the whole season, revealed at season end. Disputes
   reveal the body to a bonded adjudicator only, and a challenge must name a specific checkable
   violation and post a bond larger than the prompt is worth, so nuisance reveals do not work.
3. **v2, seat enclave:** prompt text never appears in any body; all four rows verify publicly;
   disputes prove attestation + assertions instead of revealing content.

**Product compromise that keeps a prompt battle watchable:** split the prompt into a public
"strategy fingerprint" (a short natural-language claim of approach, published at registration and
checkable against observed behaviour) and a sealed implementation. Spectators and the ladder read the
fingerprint; the code stays private. A fingerprint that does not match behaviour is a public lie you
can be called out on, which is content.

