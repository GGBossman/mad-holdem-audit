# Handoff — read this first (replaces dated handoffs; older ones are in docs/archive/)

Repo `~/projects/mad-holdem`, private `GGBossman/mad-holdem`, branch `main`. Load skills
`mad-holdem-build`, `holistic-review-remediation`, `subagent-orchestration`.

## The rule that ends the recurring debates
`docs/adr/0017-minimal-enforcement.md`. Seats are prompts, the operator runs everything after
seal, and it earns the same escrow whoever wins. The chain does four jobs: escrow, per-turn anchor,
betting rules, and a court that turns a replayable proof into a forfeited bond. Everything else is
pp-verify (replay) or an indexer. A new on-chain check must either stop an honest operator being
fined/locked, or let a stranger prove AND collect a fault in chips, cards or model. If it does
neither, it does not ship. Read the ADR before proposing any check, test family or audit lens.

## State (2026-12-15, `191329d` + this batch)

The 12-14 section below is still accurate about the protocol and is superseded on four points:
`runner.py main()` is config-driven (it builds `ReceiptTee`/`ZeroGModel` and prints the pair it
built), the longest live game is 45 hands on Galileo, bundles **are** published now, and the
deployment registry reads correctly on the live chain.

- Live 45-hand game on 0G Galileo: 399 turns, pp-verify 11 PASS + the one planted MOVE, a real F4
  slash from a stranger wallet, bond forfeited, all six seats refunded.
- Bundle publication (`publish.py`, ADR-0019): `refs` → 45/45 anchored refs match the files;
  23/45 hands uploaded to 0G Storage before the testnet wallet ran out of gas. A 519 KB table bundle
  round-tripped byte-identically in 7.2 s; ~$0.00013/table on mainnet. The runner caused the gap: it
  anchored `keccak(file)` as soon as the hand ended and published later. P-23 keeps that early
  anchor (a hash reveals nothing) and, with `--publish-to-0g`, uploads every bundle immediately
  before `settle()` — three tries, then settlement stops (`PublicationFailed`) rather than settling
  on a record nobody can fetch. Prompts stay private while the table is live.
- `deployments/16602.json` is the real registry: `deploy.py --check` reports 0 problems against the
  live chain and the indexer resolves its start block. The old files said `base-sepolia` while
  holding a Galileo deployment, and both readers crashed on them.
- A restart mid-hand no longer loses that hand's bundle (per-turn journal, `tests/test_bundle_journal.py`).
- 0G testnet infrastructure issues, with evidence and asks: `docs/0G-INFRA-ISSUES.md`.


Canon v6 has landed (`59b4c45` encoder + manifest + fixtures, `f4aab03` live probe). It bundles
three owner-approved changes: request strings are escaped exactly as Go `encoding/json` with
`SetEscapeHTML(true)` (ENCODER-1), envelope/3 is the canonical facilitator text, and the CARDS line
is stated as eleven characters (AUD-5 F9). `docs/canon-v5.txt` is untouched (its bytes are a
deployed `canonicalizer_version`); `CANON_VERSION` is `0xa5ba325a…`.

- forge and `ci/gate.py --report` GATE PASSED (11/11 golden paths) on the fix batch's merge
  commit. Suite counts move every batch: take them from `docs/AUDIT-SCOPE.md` §9, which names the
  exact commands and is the only place the tag-time counts are recorded.
- **Live 0G 2-hand game, post-v6** (`--hands 2 --fraud-hand 2 --model-lane 0g --tee-mode receipt
  --provider-address 0x2161…348c --model-name glm-5.3-flash`): 20 turns, 386.6 s wall, 12 checks
  with exactly one FAIL — the planted MOVE on hand 2 turn 1 — and VERDICT: FRAUD (MOVE). REQ_HASH,
  RESP_HASH, SIGNER, MODEL, STATE, SILO, CHAIN and SEED all PASS. 21 inference calls: 0 empty
  answers, 0 illegal-move re-asks, 1 timeout (hand 1 turn 4 seat 2, 167.6 s against the 90 s
  clock; the runner re-read state and let `actTimeout` take the turn). Gas 14,516,041 over 64 txs.
  The 45-hand e2e at `7107a51` (class-4 slash, 466 turns) predates v6 and is still the slash
  reference.
- Live encoder probe (`f4aab03`): one request carrying `&`, `<`, `>` and U+2028; signed reqHash
  `372a52d1…` and respHash `dfbeb9ed…` both equal canon's local bytes.
- Runner legality judges bet/raise on `currentBet` like the contract (`64486ec`); the envelope/3
  menu is held to the real `Runner.play_turn` move by move (`2421440`).
- `--model-lane 0g` now defaults the model to `glm-5.3-flash` (`e8e6c76`); the mock name 404'd.
- Open findings: none blocked on a canon version. ENCODER-1 and AUD-5 F9 are CLOSED in
  `audit/OPEN-FINDINGS.md`.

## Found 12-14, resolved by v6
- **REG-RENDER-1:** registration accepted `&`, `<`, `>` while the renderer refused them, so a paid
  seat could stop the operator's run. The lockstep fix made both layers share one table; canon-v6
  then removed the bans entirely (those characters now hash identically on both sides), so the
  divergence that motivated the refusal no longer exists. `A&K`, `< 20bb` and `> 40bb` register
  and render (`tests/test_prompt_template.py::test_the_v6_characters_register_and_render`).
- The "router rewrites angle brackets" hypothesis was ENCODER-1 seen earlier; it was never a
  separate rule, and no rule in the tree depends on it now.

## What "built" does and does not mean
All ten golden paths are green. That proves the protocol on an anvil fork. It does not prove the
product runs. The production gap, in dependency order:

1. **Live lane at scale.** Measured on 103 + 123 calls (`docs/LIVE-LANE-MEASUREMENT.md`,
   `docs/ENVELOPE-V3-AB.md`). Under envelope/3: 0 empty answers, median reasoning 169 tokens,
   p50 latency 6.9 s, p90 18.4 s. The tail is the provider, not the prompt: 1 of 21 live v6 calls
   took 167.6 s and timed out. The longest real game is still 2 hands; a 45-hand live game is next.
2. **No public-chain deployment.** `deploy.py` has only run on anvil. Testnet wallet for all
   testing is the Mad Table burner `0x8E5F…47fe` (key `~/.secrets/mad-holdem-testnet.key`, 600):
   90.22 0G on Galileo, 0.0032 ETH on Base Sepolia (12-14). The bond floor is 0.001 ETH, so a
   first Sepolia table runs at the floor (`--bond-eth 0.001`) or after a top-up.
3. **No full 45-hand LIVE game on a public chain.** `runner.py main()` is config-driven: it prints
   the tee/model pair it built, `choose_lane` refuses a mock lane on a real model id and a real lane
   without a key/provider, and `build_lane` builds `ReceiptTee` + `ZeroGModel`
   (`runner.py:1582–1750`). The longest live game is still 2 hands; the 45-hand game exists only on
   anvil, because a public-chain run needs a funded wallet and ~50 0G of Galileo storage budget.
4. **Services that do not exist:** the prover service, the seat payment/registration API, the UI,
   and the collusion/standings indexer over `TableSettled` (ADR-0009). The chain follower and the
   read API **do** exist (`services/indexer/follow.py`, `serve.py`, GP-11), and the bundle record
   builder + storage **do** exist (`publish.py`, ADR-0019, with `runner.py --publish-to-0g` able to
   publish every hand bundle at settlement since P-23).

## Working rules that still bind
- Money-path contract edits stay in session, test first, run against the previous tree.
- A subagent's "done" is a claim: re-run its tests and read its diff before committing.
- Do not edit pp-verify, the runner or the schema while a 45-hand e2e is running.
- Registration and the turn renderer must refuse the same characters.
