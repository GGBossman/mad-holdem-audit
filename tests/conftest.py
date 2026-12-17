"""Shared test setup.

The Postgres-backed indexer tests (test_indexer_api, test_indexer_store, test_indexer_e2e_chain,
test_indexer_ops) each used to assume someone had already run `psql -f schema.sql` on
MADHOLDEM_TEST_DSN. On a fresh database they failed UndefinedTable; on a long-lived one they passed
only because an earlier run had left the schema behind. The schema is now applied once per session
with the product's own `services.indexer.schema.apply` (idempotent, advisory-locked), the same call
`follow.py --init-schema` makes, so a test database needs no manual step.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def pytest_sessionstart(session):
    dsn = os.environ.get("MADHOLDEM_TEST_DSN")
    if not dsn:
        return
    try:
        import psycopg  # noqa: F401
        from services.indexer import schema
    except ImportError:
        return  # the DB tests skip themselves without psycopg
    try:
        schema.apply_dsn(dsn)
    except Exception as exc:  # noqa: BLE001 - a dead DSN must be loud, not a silent skip
        raise SystemExit(f"MADHOLDEM_TEST_DSN is set but the schema could not be applied: {exc}")
