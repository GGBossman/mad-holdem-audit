# Mad Holdem

Six players each write one prompt. The prompts lock at registration. Six AIs play no-limit Texas
Hold'em with them; you watch, and anyone can verify afterwards that no prompt cheated.

Supersedes Mad Table v1 (archived at `~/projects/_archive/mad-table-v1-2026-12-10/`, read its
`ARCHIVED.md` first if you are tempted to revive anything from it).

## Read in this order

1. **`MAD-HOLDEM-CONCEPT.md`** — the spec of record. FORMAT v1 is **locked**; its revision log
   records which rules were recommended, tested and then refused by the data.
2. **`BUILD-PROMPT-MAD-HOLDEM.md`** — the orchestration prompt. Hand it to the build session.
3. `sim/` — the format evidence: engine, five sweeps, ~20,000 games. `sim/runs/2026-12-10-format-v1/`
   is the pinned raw data. Read `poker_sim.py` for how the format behaves, **not** as a rules
   reference: it is a format study with a raise cap and simplified sizing that a real table cannot
   have.

## Locked format (one line)

6 seats · 2,500 start (50bb) · 45 hands · 3 blind levels (10/20, 15/30+5, 25/50+10) · the whole
escrow goes to the operator (no pot, no rake), held until the fraud window passes · **no knockout
bounty** · bet menu ⅓/⅔/1.0/all-in · verifiable per-decision randomness · duplicate dealing mandatory
for off-chain standings. (Show-a-card was removed by owner decision, ADR-0017, `dad584b`.)

## What "verifiable" means here

Four properties, three of which need no prompt text: inference (TEE signature over request/response
hashes), siloing (the attested system message's `CARDS` line checked against the dealt hole cards;
`view_root` left the wire body in canon-v3), action integrity
(parsed response equals the recorded move), and prompt integrity (the committed prompt was the one
used). Prompt integrity needs either the revealed body or an enclave-attested `prompt_ref`. That
ladder is in the concept doc under "Sealed prompts".

A turn is one transaction: `act` anchors the request/response hash pair in the hand's rolling chain,
and the hand's root is posted when the hand ends (ADR-0011). The runner publishes one bundle per
hand — leaf, body, response, signature for every turn — and `pp-verify` rebuilds each hand's chain
from that bundle and compares it to the anchored root. A proven fault forfeits the operator's
per-table bond; a hand that is not anchored blocks settlement.

Honest label: **verifiable operator** — trustless about outcomes, centralized about liveness.

## Where the build is

`contracts/` (PromptTable, PromptVault, ReceiptVerifier), `runner.py` (the dealer), `pp-verify`
(the independent verifier), `e2e/run_e2e.py` (a full 45-hand game on an anvil fork), `tests/` and
`ci/gate.py` (the green gate — 11 golden paths). Last 45-hand measurement: 84,365,366 gas over 466
turns at `7107a51` (after the show-card/commit-reveal removal). Current state and what is missing for
production: `docs/HANDOFF.md`. `PromptTable` compiles to 21,028 B of the 24,576-byte EIP-170 limit
(3,548 B spare); 19 ADRs are the decision record under `docs/adr/`. The spectator UI and the A1–A4
feeds are not built. Suite counts and the commands that produce them live in one place,
`docs/AUDIT-SCOPE.md` §9, because they change every batch.

**Status:** ADR-0017 cleanup — replay plus bond, nothing else on chain. The enforcement scope is
settled in `docs/adr/0017-minimal-enforcement.md`; the live findings register is
`audit/OPEN-FINDINGS.md`. The full path to a live product is `docs/PRODUCTION-PLAN.md`.

## Indexer deployment

`services/indexer/` is a derived reader: it follows one or more tables' events into Postgres and
serves a read-only API. `deploy/` is how it runs without an operator watching it.

```sh
# 1. A dedicated account, and a repo checked out where the units expect it.
sudo useradd --system --home /opt/mad-holdem --shell /usr/sbin/nologin madholdem
sudo git clone <repo> /opt/mad-holdem && cd /opt/mad-holdem && python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. The only place secrets live. root:madholdem 0640, never committed.
sudo install -d -o root -g madholdem -m 0750 /etc/madholdem
sudo install -o root -g madholdem -m 0640 deploy/indexer.env.example /etc/madholdem/indexer.env
sudoedit /etc/madholdem/indexer.env        # DSN, RPC URL, MADHOLDEM_TABLE, confirmations

# 3. Database. Create a non-superuser role that owns only this schema, then let the units
#    bootstrap it: --init-schema is idempotent, so no psql step is required.
#    CREATE ROLE madholdem LOGIN PASSWORD '...';
#    CREATE DATABASE madholdem OWNER madholdem;

# 4. Units and the two-minute health timer.
sudo cp deploy/madholdem-*.service deploy/madholdem-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now madholdem-indexer madholdem-indexer-api madholdem-indexer-status.timer

# 5. A table that finished before the indexer existed: one catch-up pass, start block taken from
#    the deploy.py registry (deployments/<chain_id>.json, written when the trio was deployed).
sudo -u madholdem sh -c 'set -a; . /etc/madholdem/indexer.env; \
  exec /opt/mad-holdem/deploy/follow --init-schema --backfill --table 0xTABLE'
```

Hardening is in the units, not in this paragraph: `User=madholdem`, `NoNewPrivileges=yes`,
`ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `ProtectProc=invisible`, an empty
`CapabilityBoundingSet`, a `@system-service` system-call filter, and `Restart=always` for the two
long-running units. The API unit additionally sets `IPAddressAllow=localhost`.

**Security posture — read this before exposing anything.** The API has **no authentication**. It
is read-only and it binds `127.0.0.1`, and the kernel-level `IPAddressAllow=localhost` means the
unit cannot accept an off-host connection even if someone edits `--bind`. To serve it publicly you
must put a reverse proxy in front: **nginx or Caddy terminating TLS and requiring authentication**
(HTTP Basic auth, or an OIDC gate such as oauth2-proxy). That proxy is the security boundary; the
Python server is not. For SSE (`/tables/{addr}/events`), disable proxy buffering
(`proxy_buffering off;` in nginx, `flush_interval -1` in Caddy).

**Monitoring.** `deploy/indexer-status` prints cursor block, chain head, lag, `unanchored_hands`
and the last recorded error per table. Exit `0` ok, `1` unreadable (DB/RPC/schema), `2` lag over
`MADHOLDEM_MAX_LAG`, `3` unanchored hands, `4` both. The shipped timer runs it every two minutes;
a non-zero exit marks the unit failed, so `systemctl --failed` or an `OnFailure=` hook alerts.
Keep `MADHOLDEM_MAX_LAG` above `MADHOLDEM_CONFIRMATIONS`, or every check is red by construction.

## Documents

- `docs/TEEML-VERIFICATION.md` — how a 0G TeeML receipt is verified, measured, with the limits.
- `docs/adr/0017-minimal-enforcement.md` — what stays on chain, and why everything else does not.
- `audit/OPEN-FINDINGS.md` — the live findings register; `docs/archive/` holds superseded records.
- `docs/PRODUCTION-PLAN.md` — services, data model, scale ceiling, phases.
- `docs/PERSONAS.md` — the ten presets (draft pending expert review).

## Sim quickstart

```
python3 -m venv sim/.venv && sim/.venv/bin/pip install treys numpy
cd sim && .venv/bin/python test_sim.py          # 300-game sanity: chips conserved, money zero-sum
.venv/bin/python run_stack_depth.py out.json 1200
```
