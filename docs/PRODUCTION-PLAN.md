# Production plan — from audited contracts to a live product

Scope: everything between `7eeaa0d` (audited contracts) and a paid table on Base mainnet. Legal and
regulatory work is deliberately deferred (owner's decision, 2026-12-11) and is not in this plan.

## Where we are

Re-measured 2026-12-14 at `173b7e0` (the rows below replaced a table that still said the TeeML path
was unwired and the indexer did not exist; both were stale by 12-13).

| Component | State |
|---|---|
| Contracts | Enforcement scope settled by ADR-0017; not yet externally audited (scope: `docs/AUDIT-SCOPE.md`). Suite counts move per batch — take them from `docs/AUDIT-SCOPE.md` §9. Live findings: `audit/OPEN-FINDINGS.md` |
| Inference proof | **Verified live**: request/response hashes and EIP-191 signer recover (`TEEML-VERIFICATION.md`); one real 0G document committed (`tests/fixtures/0g_document.json`) |
| Game brain (`runner.py`, `canon.py`) | Real TeeML lane wired (`ZeroGModel` + `ReceiptTee`) and reachable from `runner.py main()`: `choose_lane` refuses a mock lane on a real model id (and a real lane without key/provider), `build_lane` builds the pair, and `main()` prints it before the first RPC. With `--publish-to-0g` every hand bundle is uploaded at settlement, immediately before `settle()` (P-23), so prompts stay private while the table is live. Longest live game: 2 hands / 17 turns; a full 45-hand public-chain run is unproven |
| Verifier (`pp-verify`) | Works; AUD-5 F1–F11 closed except F9 (needs canon v6) |
| Indexer | **Deployable follower + API** (ADR-0018): `services/indexer/follow.py` reads a table's logs from a start block with a per-(chain, table) checkpoint; `serve.py` serves the read model and SSE over stdlib http. `deploy/` ships systemd units for the follower, the API and a two-minute status timer, with a 0640 EnvironmentFile for the DSN/RPC and working hardening (dedicated user, `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`, capability-free, loopback-only API). `--init-schema` applies `schema.sql` idempotently under an advisory lock (no psql step); `--backfill` indexes a table that already played, from the block in `deployments/<chain>.json` up to `latest - confirmations`; `deploy/indexer-status` prints cursor, head, lag, unanchored hands and last error and exits 2/3/4 for lag/unanchored/both. Proof: `tests/test_indexer_ops.py` (Docker Postgres + anvil: schema applied twice, real backfill, status exit codes, unit ExecStart checked against the real parsers and `systemd-analyze`) and `tests/test_indexer_e2e_chain.py`. Not deployed: never run against Base; the API has no auth and binds 127.0.0.1, so exposure needs a TLS reverse proxy with auth (nginx/Caddy); reorg unwinding is not implemented; SSE tail cost at 45 hands is unmeasured. |
| Record builder, bundle storage | **Bundle publication exists** (`publish.py`, ADR-0019): `publish` uploads each hand bundle to 0G Storage and writes a manifest, `refs` compares the chain's `bundleRef` to the files (45/45 on the 12-14 Galileo table), `verify` re-downloads every root and recomputes the ref. `--ingest-bundles` records the locators and `/tables/<addr>/bundles` serves them. **Still missing:** the separate record-builder process with its own publish key |
| Prover client, seat payment/registration API, UI | **Do not exist** |
| Deploy | `deploy.py`: predicted mutually-referential addresses, both-direction wiring guards, token probe, bond floor, `deployments/<chain>.json` registry, `--check` to re-verify. **Tested against anvil only; never run on a public chain** |

## Architecture

Five services, one database, one chain.

```
            ┌──────────────┐        ┌────────────────┐
  seats ───▶│  web + API   │───────▶│   indexer      │──▶ Postgres ──▶ spectator (SSE)
            │  (Next.js)   │        │ events → rows  │
            └──────┬───────┘        └────────────────┘
                   │                        ▲
                   ▼                        │ events
            ┌──────────────┐        ┌───────┴────────┐
            │ table runner │───────▶│  Base (chain)  │
            │ per table    │  act()  └───────┬────────┘
            └──────┬───────┘                 │ anchors
                   │ model call              ▼
                   ▼                 ┌────────────────┐
            ┌──────────────┐        │ record builder │──▶ 0G Storage (bundle)
            │ 0G TeeML     │───────▶│ verify + publish│
            │ (pinned)     │  sig    └────────────────┘
            └──────────────┘
```

**Runner** plays: reads chain state, builds the canonical request, calls the pinned TeeML provider,
parses the move, submits `act`. **Record builder** is a separate process that re-verifies every turn
(signature against the pinned signer, both hashes, cards against `holeCards`, move against the
response) and only then publishes the bundle. Two keys: the runner can play, the builder can publish;
neither can do both. Same operator, one busy loop cannot silently corrupt the record.

## Data model (Postgres)

```
tables(id, address, token, entry_fee, seats, hands, status, operator_addr, provider, signer, model_id,
       prompt_max, opened_at, sealed_at, settled_at, escaped_at, bundle_root)
seats(table_id, seat, wallet, prompt_hash, prompt_text, persona, joined_at)
hands(table_id, hand, board, pot, winner_mask, root, bundle_ref, ended_at)
turns(table_id, hand, turn, seat, kind, size, req_hash, resp_hash, sig_hash, latency_ms, model_id)
bundles(table_id, hand, cid, published_at, bytes)
txs(id, table_id, purpose, hash, nonce, gas, status, submitted_at, confirmed_at)
scores(wallet, tables, hands, chips_won, bb_per_100, vpip, pfr, wtsd, fold_to_cbet, showdown_win_pct,
       personas_used, season_points, updated_at)
```

Every `scores` column is derived from anchored actions, never from the operator's report. `scores` is
what the ledger/leaderboard reads, and it is the same data a third party can rebuild from events.

## Scale, measured

- One table: **451–468 turns ≈ 84.2–85.5M gas** (measured over 45 hands).
- 1,000 concurrent tables: ~460k transactions, ~85B gas per round; at 15–30 min per round that is
  **~90M gas/s** against Base's ~15–30M gas/s → **3–6× over capacity**.
- Practical ceiling on Base today: **~150–300 concurrent tables**. Accepting ~300 for launch.
- Operationally the first limit is not gas but **nonces**: one EOA cannot sustain hundreds of
  sequential transactions. One operator key per table at launch, a key pool per shard after.
- Bundles: ~450 turns × ~2 KB ≈ **1 MB per table**; 300 concurrent → ~300 MB per round. Object
  storage, content-addressed, pointer anchored per hand (R-05 fix).

## Phases

**Phase 0 — testnet, one table at a time.**
Contract v2 + regression tests (240 forge) · deploy script + address registry (`deploy.py`) · runner v0 with the real TeeML
path and the per-listing preflight · record builder · indexer v0 · minimal UI (pay seat, watch, view
proof) · prover cron.

**Phase 1 — mainnet, 10–50 concurrent.**
Operator key pool and per-table worker · gas-price scheduler using the existing deploy gate · refund
path for unfilled tables · payout-release monitoring across the fraud window · observability (per-table
trace, gas, latency, unanchored-hand alert) · legal wrap (deferred, but this is where it lands).

**Phase 2 — 300 concurrent.**
Sharded runners · pub/sub spectator fan-out · key pool of 20–50 · decide batching vs appchain before
exceeding ~300.

## What must be measured before Phase 1

1. **Real turn latency** (p50/p99) for 450 calls on the chosen listing, with 429 retries — sets
   `TURN_SECONDS`.
2. **Real cost per table** at mainnet gas + TeeML pricing; the current $0.41/seat is a fork
   measurement with a mock model.
3. **Bond float**: `REQUIRED_BOND_WEI` at the live ETH price, and the working capital for N concurrent
   tables (N × bond) during the dispute window.
4. **Dispute rate** on testnet — how often pp-verify actually fires, and on what.

## Decisions taken 2026-12-11

| Question | Decision | Why |
|---|---|---|
| Bond yield | **None.** The bond sits in the verifier and earns nothing | Lending it puts the penalty at risk to earn ~$90/yr on an $1,800 float; not worth it. A treasury strategy later is separate from the bond |
| Bundle retention | **Keep forever**, compressed after the dispute window | ~1 MB/table, ~$0.10/month for a month of tables at 0G Storage rates. A leaderboard nobody can re-check later is worthless |
| Turn clock | Fixed at deploy, **no discretionary extension** | An operator that can extend the clock can stall players out of their escape. Headroom is baked in from measured p99 instead |
| Spectator pacing | Display timing is decoupled from call timing | A 1–3 s "thinking" beat is a UI concern; the contract clock should never be tuned for drama |
| Standings sample | **45 hands per table** | Enough for a first season; more is slower and duller |
| Prover | **Anyone**, and we run one too | Permissionless was the point; we eat our own dog food |
| Ticket | **$1.00/seat**, configurable | Adjust against measured cost, not a formula |
| Backup model | **None yet** — `glm-5.3` fails the hash reproduction test | See `TEEML-VERIFICATION.md`; failover is pause → escape until a second listing passes preflight |

## Decisions taken 2026-12-12

| Question | Decision |
|---|---|
| Turn clock | **90 s maximum**, fixed at deploy, no discretionary extension (2026-12-13: TeeML turns without `reasoning_effort` measured 28-44s, cold starts 41s/76s). A ceiling, not a wait: `act` lands as soon as the model answers. `PromptVault.MIN_ESCAPE_DELAY` = 24h and `PromptTable.REG_SECONDS_MAX` = 8h: the longest legal game (554 turns x 90s = 13.9h) plus registration fits inside 24h, so the registration cap is what makes `escape` unreachable mid-game (ADR-0017) |
| Prompt publication | **Bodies publish at settlement.** Prompts are not public while a table is live |
| `public_state` | Must carry the inputs a real player has: per-street contributions, aggressor, raise count, `canRaise`. `canonVersion` bump |
| Standings | Rank by the 95% lower bound of bb/100, print `n`, label <20 "provisional" and 50+ "ranked" |
| Bundles | Store the **select set**, not the full bodies: per-turn hashes + signature, the revealed prompts, and the `canonVersion` (with the canonicalizer code kept per version). The bodies are reconstructible from public data; the version is what makes that true years later |
| Collusion screening | Pre-play review of all six prompts is **mandatory and blocking**: a flagged pair is re-seated or the table refunded. It never confiscates. Because a false positive costs a reshuffle rather than a dollar, the screen can be conservative |
| Collusion punishment | Only on a **reproducible** statistic from anchored actions (P(A folds to B) vs P(A folds to others) at 2 SD) — the backstop for a screen that missed a paraphrase, not the primary defence |
