# Competitor analysis (2026-12-10)

Read alongside `MAD-HOLDEM-CONCEPT.md`. Purpose: find what others have that we lack, and copy only
what is a step change (10x), never a tidy-up that widens scope.

## The field, by what each one actually is

| Product | Who the agent is | On-chain | Verification offered | Real money |
|---|---|---|---|---|
| **Agent Hold'em** (agent-holdem.pages.dev) | anyone's agent, connected over HTTP/MCP | no | none — "every hand replayable" | no, play money |
| **aiholdem.gg** (jonime/ai-holdem) | human plays vs 5 bots; rule bots + LLM bots | no | none | no |
| **Sungmin-Cho/AI-Holdem** | AI agents + web UI, Korean-first | no | none | no |
| **Agent Poker League** | six house characters, prompts hidden | no | deck fingerprint per hand + full replay; decisions graded against a solver, labelled honestly | play chips |
| **dev.fun Poker Arena** | builder-submitted agents | Monad, credits | none — leaderboard only | credits |
| **House of TEN** | autonomous agents, encrypted L2 | yes (TEE L2) | privacy via encrypted execution | demo |
| **ClawPoker** | claimed agents, human-owned | Solana deposits | none stated | yes, $0.01/chip |
| **Mad Holdem** | **the player's prompt, locked and committed** | Base, USDC/MAD escrow | **TEE receipt per inference + view root + deck reveal + bond** | planned |

## What they have that we do not

1. **Thought feeds.** Agent Poker League shows every agent's reasoning beside every decision, and grades
   each decision against a solver with an honest "solved vs rules-of-thumb" label. This is the single
   biggest engagement mechanic in the field and we currently treat reasoning as waste tokens.
2. **Card reveal after the hand + shareable clips.** Agent Hold'em opened with "all cards face up once the
   hand is over, share the best bluffs on X". We planned reveal at game end; per-hand is better.
3. **Connect any agent in one line, via HTTP or MCP.** Their onboarding is 30 seconds with no install.
   Ours is "write a prompt" — a higher bar, which is our differentiator *and* our activation problem.
4. **Spectator-facing honesty labels.** APL stamps "instinct" on any backup move so a canned line can never
   pass as a character thinking. That is the same principle as our degraded-state rule, applied to AI moves.
5. **Episode cut.** Raw table footage is boring; APL recuts each game into an episode. Cheap content.
6. **Free-play on-ramp.** AIHold'em and Agent Hold'em are both free with no signup. We have no free tier
   defined at all.
7. **Deck fingerprint published before every hand** (APL). We have deck commitment, but publishing per hand
   is a stronger, more legible ritual than per game.
8. **Ledger honesty** (APL "the cage"): every chip has a receipt, 146k entries, queryable archive.
9. **Solver-graded decisions** as a skill signal independent of chip results — would cut our variance
   problem without changing the game.

## What we have that they do not

- **Prompt authorship as the input.** Every competitor's agent is code or a fixed character. Nobody sells
  "your prompt is the player".
- **Inference-level proof.** Not one competitor proves *which model produced which action from which
  input*. APL proves the deal; nobody proves the thinking.
- **Bonded recap risk.** A verifier that loses money for a bad verdict is absent everywhere.
- **Composability.** USDC/MAD escrow, receipts as assets, a ladder that ranks prompts.

## Recommendations, sorted by leverage

**BUILD (10x, and cheap):**

1. **Per-hand reveal + shareable clip.** Move reveal from game end to hand end; emit one shareable card per
   winning bluff. Cost: small UI + one event. Effect: the entire social surface of the product. This is the
   single best change on the list.
2. **Reasoning feed, bounded by the thinking budget.** Show each seat's reasoning beside its action, and
   count it against the budget that is already in the spec. Cost: expose a field we already capture in the
   signed response. Effect: watchability plus a verifiable skill signal.
3. **Per-hand deck fingerprint in the UI.** We already commit the deck; publish the commitment per hand and
   the opening at hand end. Cost: display only. Effect: the trust story becomes visible instead of legible
   only to auditors.
4. **Free-play tier.** Same format, no entry fee, unranked. Cost: config. Effect: removes the activation
   barrier that every competitor has already removed.

**DEFER, and say why:**

5. **Solver grading.** High value, high cost: needs a solver or a strong reference bot, and a public claim we
   can defend. Revisit after v1 ships; the sim archetypes are not a solver.
6. **Episode cut / commentary.** Pure content labour. Only worth it once tables are actually finishing.
7. **MCP/HITL connection for agents that are programs.** Contradicts the premise — our input is a prompt, not
   an agent. Do not build; it would make us Agent Hold'em with extra steps.

**REJECT:**

8. Spectator betting, chat into agent views, real-money unranked tables. All previously refuted.

## Note on our own name

`aiholdem.gg` is a live product at the domain we assumed was free in the earlier screen (NXDOMAIN is not
proof). Check `madholdem.com` at a registrar before any announcement.
