-- Mad Holdem indexer schema. Derived from docs/PRODUCTION-PLAN.md §Data model.
--
-- Every column here is rebuilt from chain events, never from the operator's report. `scores` is
-- what a leaderboard reads, and it is the same data a third party can reconstruct, which is the
-- whole claim the product makes (ADR-0004, ADR-0009).
--
-- Money is stored in wei as NUMERIC, not REAL: a leaderboard that rounds chips is a leaderboard
-- that lies. Chips are integers on chain; wei needs 78 digits.

CREATE TABLE IF NOT EXISTS tables (
    address        CHAR(42) PRIMARY KEY,
    chain_id       INTEGER      NOT NULL,
    token          CHAR(42)     NOT NULL,
    verifier       CHAR(42)     NOT NULL,
    entry_fee      NUMERIC(78)  NOT NULL,
    bond_wei       NUMERIC(78)  NOT NULL,
    seats          SMALLINT     NOT NULL,
    hands          SMALLINT     NOT NULL,
    turn_seconds   INTEGER      NOT NULL,
    status         TEXT         NOT NULL DEFAULT 'open',
    operator_addr  CHAR(42),
    tee_signer     CHAR(42),
    model_id       CHAR(66),
    params_hash    CHAR(66),
    canon_version  CHAR(66),
    seed           CHAR(66),
    prompt_max     INTEGER,
    opened_at      TIMESTAMPTZ,
    sealed_at      TIMESTAMPTZ,
    settled_at     TIMESTAMPTZ,
    escaped_at     TIMESTAMPTZ,
    bundle_root    CHAR(66),
    -- Every hand the table ended, and every hand whose bundle we hold. A settle with
    -- unanchored_hands > 0 is the operator's failure, and the monitor reads this column.
    hands_ended    SMALLINT NOT NULL DEFAULT 0,
    unanchored_hands SMALLINT NOT NULL DEFAULT 0,
    pinned_hands   SMALLINT NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS tables_status ON tables (status);
CREATE INDEX IF NOT EXISTS tables_chain  ON tables (chain_id);

CREATE TABLE IF NOT EXISTS seats (
    table_id       CHAR(42) NOT NULL REFERENCES tables (address) ON DELETE CASCADE,
    seat           SMALLINT NOT NULL,
    wallet         CHAR(42) NOT NULL,
    prompt_hash    CHAR(66) NOT NULL,
    -- The prompt TEXT is deliberately nullable and NULL until settlement: bodies publish at
    -- settlement (decision 2026-12-12), so an indexer that stored it earlier would be the leak.
    prompt_text    TEXT,
    persona        TEXT,
    joined_at      TIMESTAMPTZ,
    PRIMARY KEY (table_id, seat)
);

CREATE INDEX IF NOT EXISTS seats_wallet ON seats (wallet);

CREATE TABLE IF NOT EXISTS hands (
    table_id    CHAR(42) NOT NULL REFERENCES tables (address) ON DELETE CASCADE,
    hand        SMALLINT NOT NULL,
    button      SMALLINT,
    board       TEXT,
    pot         NUMERIC(78),
    winner_mask SMALLINT,
    root        CHAR(66),
    bundle_ref  CHAR(66),
    -- `ended_at` is the block time of HandEnded; `anchored` is whether root != 0, which is what
    -- settle() requires. The monitor alerts on hands where anchored IS FALSE.
    ended_at    TIMESTAMPTZ,
    anchored    BOOLEAN NOT NULL DEFAULT FALSE,
    block_number BIGINT,
    PRIMARY KEY (table_id, hand)
);

CREATE TABLE IF NOT EXISTS turns (
    table_id   CHAR(42) NOT NULL REFERENCES tables (address) ON DELETE CASCADE,
    hand       SMALLINT NOT NULL,
    turn       SMALLINT NOT NULL,
    seat       SMALLINT NOT NULL,
    kind       SMALLINT NOT NULL,
    size       SMALLINT NOT NULL,
    req_hash   CHAR(66),
    resp_hash  CHAR(66),
    sig_hash   CHAR(66),
    latency_ms INTEGER,
    model_id   CHAR(66),
    block_number BIGINT,
    tx_hash    CHAR(66),
    at         TIMESTAMPTZ,
    PRIMARY KEY (table_id, hand, turn)
);

CREATE INDEX IF NOT EXISTS turns_seat ON turns (table_id, seat);

CREATE TABLE IF NOT EXISTS bundles (
    table_id     CHAR(42) NOT NULL REFERENCES tables (address) ON DELETE CASCADE,
    hand         SMALLINT NOT NULL,
    cid          TEXT,
    -- The stored bytes are the SELECT SET plus the canonicalizer for that version, not the full
    -- bodies (decision 2026-12-12). `canon_version` is what makes the bodies reconstructible
    -- years later, so it is NOT NULL and it is kept beside the bytes.
    canon_version CHAR(66) NOT NULL,
    bytes        BYTEA,
    published_at TIMESTAMPTZ,
    PRIMARY KEY (table_id, hand)
);

CREATE TABLE IF NOT EXISTS txs (
    id           BIGSERIAL PRIMARY KEY,
    table_id     CHAR(42) REFERENCES tables (address) ON DELETE CASCADE,
    purpose      TEXT NOT NULL,
    hash         CHAR(66),
    nonce        INTEGER,
    gas          NUMERIC(78),
    status       TEXT,
    submitted_at TIMESTAMPTZ,
    confirmed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS txs_purpose ON txs (table_id, purpose);

-- Standings. `n` and the lower bound are the honest pair: a 45-hand table cannot rank anyone on
-- bb/100, so the bound is what a leaderboard sorts by and `tables_n` is printed beside the name
-- (ADR-0009, decision 2026-12-11).
CREATE TABLE IF NOT EXISTS scores (
    wallet          CHAR(42) PRIMARY KEY,
    tables_played   INTEGER   NOT NULL DEFAULT 0,
    hands           INTEGER   NOT NULL DEFAULT 0,
    chips_won       NUMERIC(78) NOT NULL DEFAULT 0,
    bb_per_100      DOUBLE PRECISION,
    bb_per_100_lb95 DOUBLE PRECISION,
    vpip            DOUBLE PRECISION,
    pfr             DOUBLE PRECISION,
    wtsd            DOUBLE PRECISION,
    fold_to_cbet    DOUBLE PRECISION,
    showdown_win_pct DOUBLE PRECISION,
    personas_used   TEXT[],
    season_points   NUMERIC(78) NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The cursor. One row per (chain, table), so a restart replays from the last committed block and
-- never invents a gap: a crash mid-batch re-reads the batch, and every write is idempotent by key.
-- Keyed by address because one follower indexes several tables from the same node; a chain-wide
-- cursor would let a busy table hold a quiet one behind it.
CREATE TABLE IF NOT EXISTS indexer_cursor (
    chain_id     INTEGER NOT NULL,
    address      CHAR(42) NOT NULL DEFAULT '',
    last_block   BIGINT  NOT NULL,
    last_log_index INTEGER NOT NULL DEFAULT 0,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Health, written by the follower and read by `indexer_status`: the last exception that
    -- stopped a pass (cleared by the next one that succeeds) and when that was.
    last_error   TEXT,
    last_error_at TIMESTAMPTZ,
    last_ok_at   TIMESTAMPTZ,
    PRIMARY KEY (chain_id, address)
);

-- The schema is applied on every start (`--init-schema`), so these are written for databases
-- created before the health columns existed. ADD COLUMN IF NOT EXISTS is idempotent.
ALTER TABLE indexer_cursor ADD COLUMN IF NOT EXISTS last_error TEXT;
ALTER TABLE indexer_cursor ADD COLUMN IF NOT EXISTS last_error_at TIMESTAMPTZ;
ALTER TABLE indexer_cursor ADD COLUMN IF NOT EXISTS last_ok_at TIMESTAMPTZ;
