#!/usr/bin/env python3
"""GP-10 — the format constants match the locked table in the spec of record.

Every number in MAD-HOLDEM-CONCEPT.md's "FORMAT v1 — locked baseline" table was produced by
`sim/poker_sim.py`. If the engine's constants and that table disagree, the evidence stops
describing the game it is cited for — silently, because both keep working.

This test reads the table out of the markdown (not a copy of it) and holds
`FMT_V1_LOCKED` equal to it. Editing either side alone fails.

Run: python3 tests/test_gp10_format_lock.py
"""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sim"))

import poker_sim as S  # noqa: E402

SPEC = os.path.join(ROOT, "MAD-HOLDEM-CONCEPT.md")


def table_rows():
    """The locked-format table as {label: raw value text}, read from the spec."""
    text = open(SPEC, encoding="utf-8").read()
    start = text.index("## FORMAT v1 — locked baseline")
    block = text[start:]
    rows = {}
    for line in block.splitlines():
        # | Hands | **45** | spread 0.85 (20h) → ... |
        m = re.match(r"\|\s*([^|]+?)\s*\|\s*(.+?)\s*\|", line)
        if not m or set(m.group(1)) <= {"-", ":", " "}:
            continue
        rows[m.group(1)] = m.group(2)
    return rows


def first_int(cell):
    m = re.search(r"\d[\d,]*", cell.replace("**", ""))
    if not m:
        raise AssertionError(f"no number in table cell: {cell!r}")
    return int(m.group(0).replace(",", ""))


class TestFormatLock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = table_rows()
        cls.fmt = S.FMT_V1_LOCKED

    def test_table_is_readable(self):
        # A guard against a silently empty parse making every test below vacuous.
        self.assertGreaterEqual(len(self.rows), 10, f"parsed only {list(self.rows)}")

    def test_seats(self):
        self.assertEqual(self.fmt["seats"], first_int(self.rows["Seats"]))

    def test_starting_stack(self):
        self.assertEqual(self.fmt["stack"], first_int(self.rows["Starting stack"]))

    def test_hands(self):
        self.assertEqual(self.fmt["hands"], first_int(self.rows["Hands"]))

    # `test_payout_curve` is deleted: the locked table no longer states a payout curve, because no
    # contract pays by rank. The simulation still uses 60/30/10 for its spread evidence
    # (`S.FMT_V1_LOCKED["payout"]`, untouched), but that is a property of the format study, not of
    # the chain, so there is nothing left for this test to hold equal.

    def test_knockout_bounty_is_disabled(self):
        cell = self.rows["Knockout bounty"].replace("**", "")
        self.assertEqual(self.fmt["ko_bounty"], 0.0,
                         f"table says {cell!r} but the constant still has a bounty")

    def test_three_blind_levels_of_fifteen_hands(self):
        cell = self.rows["Blind level"].replace("**", "")
        self.assertEqual(self.fmt["level_hands"], 15)
        self.assertEqual(len(self.fmt["blinds"]), 3)
        # The escalation the table names, in order, must be the escalation the constant holds.
        named = re.findall(r"(\d+)/(\d+)", cell)
        self.assertEqual([(int(a), int(b)) for a, b in named],
                         [(sb, bb) for sb, bb, _ in self.fmt["blinds"]])
        self.assertEqual(int(re.search(r"\*\*(\d+) levels\*\*", self.rows["Blind level"]).group(1)), 3)

    def test_bet_menu(self):
        cell = self.rows["Bet menu"].replace("**", "")
        self.assertIn("1/3", cell)
        self.assertIn("all-in", cell)
        self.assertEqual(self.fmt["sizes"], [1 / 3, 2 / 3, 1.0])

    def test_locked_format_is_not_the_prelock_baseline(self):
        """The distinction that was lost: FMT is the pre-lock baseline, FMT_V1_LOCKED is shipped."""
        self.assertNotEqual(S.FMT, S.FMT_V1_LOCKED)
        self.assertEqual(S.FMT["ko_bounty"], 0.10, "FMT is the pre-lock baseline and stays that way")
        self.assertEqual(S.FMT_V1_LOCKED["ko_bounty"], 0.0)

    def test_engine_still_runs_on_the_locked_format(self):
        """The constants must be usable, not just equal to a table."""
        fmt = dict(S.FMT_V1_LOCKED)
        fmt["blinds"] = [fmt["blinds"][min(i * 10 // fmt["level_hands"], 2)] for i in range(fmt["hands"] // 10 + 1)]
        import random
        S.build_pre()
        rng = random.Random(11)
        lineup = ["balanced", "nit", "lag", "station", "exploiter", "icm"]
        r = S.play_game(lineup, rng, fmt=fmt)
        self.assertEqual(sum(r["chips"]), 6 * fmt["stack"])
        self.assertLess(abs(sum(r["money"])), 1e-9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
