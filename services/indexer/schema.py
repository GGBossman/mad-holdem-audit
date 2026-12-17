"""Apply `schema.sql`, so a deploy does not depend on an operator remembering psql.

The SQL is written to be re-runnable (`CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`),
and it is applied under a transaction-scoped advisory lock. Two units that both start with
`--init-schema` at boot therefore serialise instead of racing: concurrent `CREATE TABLE IF NOT
EXISTS` is not safe in Postgres (the loser gets a duplicate-key error on its own catalog insert,
which is exactly the kind of boot-time flake nobody can reproduce).
"""

import os

# Any 64-bit constant. "MADHOLDEM" in ASCII is 9 bytes, so it is hashed the same way in SQL and
# here would be more code than it is worth; the value below is arbitrary but stable.
LOCK_KEY = 0x4D4144484F4C444D

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")


def sql():
    with open(SCHEMA_PATH, encoding="utf-8") as handle:
        return handle.read()


def apply(conn):
    """Apply the schema on `conn` and commit. Returns the number of statements sent.

    psycopg sends a parameterless multi-statement string as one simple query, so the file is not
    split by hand (a semicolon inside a string literal would make a naive splitter wrong).
    """
    statements = sql()
    with conn.transaction():
        # CREATE/ALTER take locks that a long-lived read transaction can hold off indefinitely.
        # A boot that hangs is worse than a boot that fails and is retried by systemd.
        conn.execute("SET LOCAL lock_timeout = '15s'")
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute(statements)
    return statements.count(";")


def apply_dsn(dsn):
    import services.indexer.store as store_module

    conn = store_module.connect(dsn)
    try:
        return apply(conn)
    finally:
        conn.close()
