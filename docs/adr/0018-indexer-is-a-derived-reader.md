# ADR-0018 — The indexer is a derived reader, and its checkpoint is per table

**Status:** accepted · 2026-12-14 (owner: Stephen)
**Law:** the chain is the public record (ADR-0004). The indexer is a cache of it, built only from
events, and every claim it makes must be reproducible by replaying those events from a known
block.

## What this adds

`services/indexer/follow.py` reads a PromptTable's logs, decodes them with `decode.py`, writes
through `store.Store`, and stores a checkpoint of `(chain_id, table address, last block, last log
index)`. `services/indexer/serve.py` serves `api.Reader` over stdlib `http.server`, including the
SSE stream `api.py` encodes.

## The three rules that make it safe to restart

1. **The checkpoint is per (chain, table).** One chain-wide cursor lets a busy table's position
   hold a quiet table behind it; two tables, two positions. The cursor moves only in the same
   transaction as the rows it describes.
2. **Every write is idempotent by natural key.** A restart re-reads the last `--reorg-depth`
   blocks on purpose, so `HandEnded` must not increment a counter — `hands_ended` and
   `unanchored_hands` are recounted from the `hands` rows. An increment turned every restart into
   a wrong number, and a settle monitor reads those columns.
3. **Finality is a lag, not a promise.** Only blocks at or below `latest - confirmations` are
   ingested. A reorg that *removes* a log is not unwound: rows for it stay, which is stated in
   `follow.py`'s docstring rather than hidden. Below the window the data is provisional; at or
   after it, the data is treated as final. A query that must be exact reads the chain.

## What must stay true

- The follower never infers a value the events do not carry (ADR-0009). Table metadata that no
  event has (token, entry fee, seats) is read from the contract's public getters, never guessed
  from config defaults.
- The API serves the database, not the node. If it is not indexed, it is not served, so a third
  party's replay and the spectator's view cannot disagree about what happened.
- The HTTP server is read-only and binds `127.0.0.1` unless `--bind` says otherwise. It has no
  auth; exposure is a deployment decision made in front of it, not by it.

## Operational surface (added 2026-12-14, same decision)

Deployability does not change the rules above; it removes the excuses for not running them.

- **Schema bootstrap.** `follow.py --init-schema` (and `serve.py --init-schema`) applies
  `schema.sql` inside one transaction under a `pg_advisory_xact_lock`, with `lock_timeout = 15s`.
  The SQL is re-runnable (`CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`), so both
  units may start at boot without racing each other or needing an operator to run psql first.
- **Backfill.** `--backfill` indexes a table that played before this service existed. Its start
  block is `block` from `deployments/<chain_id>.json` (the registry deploy.py writes), and it
  stops at `latest - confirmations` like every other pass. Backfill is a catch-up, never a licence
  to read unfinalised blocks.
- **Health.** The cursor row carries `last_error`, `last_error_at` and `last_ok_at`; a failed pass
  records why before the process exits, and the next success clears it. `services/indexer/status.py`
  prints cursor, head, lag, `unanchored_hands` and that error per table, and its exit status
  (2 lag, 3 unanchored, 4 both, 1 unreadable) is the alert contract for a systemd timer.
- **Process posture.** `deploy/` ships systemd units for the follower, the API and the status
  timer: `User=madholdem`, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`,
  a capability-free system-call profile, and `Restart=always` except for the oneshot check. Secrets
  (DSN, RPC URL) live only in `/etc/madholdem/indexer.env`, mode 0640, named by `EnvironmentFile=`.
- **The API is still unauthenticated.** The unit binds `127.0.0.1` literally and adds
  `IPAddressAllow=localhost`. Making it public means putting a TLS-terminating reverse proxy with
  authentication (nginx or Caddy) in front; the proxy, not this service, is the security boundary.
