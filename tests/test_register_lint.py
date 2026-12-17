#!/usr/bin/env python3
"""GP-12 proof: the findings ledger lint fails on each way a status can lie, and passes the real one.

    python3 tests/test_register_lint.py
    .venv/bin/python -m pytest tests/test_register_lint.py -q -p no:randomly

Each test builds a throwaway ledger in a temp dir and asks `ci/register_lint.lint` about it. The
commit/test checks resolve against the real repo (a ledger row names a commit and a test that must
exist here), so the temp ledger can cite real objects — that is the point: a wrong commit or a
renamed test must fail exactly as it would in `audit/FINDINGS.tsv`.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ci"))

import register_lint  # noqa: E402

COLUMNS = register_lint.HEADER

# Commits from this repo's history, used to exercise the commit rules.
CODE_COMMIT = "b5bca2c"          # P-01: contracts/PromptTable.sol + a Foundry test
DOCS_ONLY_COMMIT = "62cfaad"     # P-26: docs/adr/0015 only
MISSING_COMMIT = "deadbeef" * 5


def row(**kw):
    base = dict(finding_id="R-99", severity="Low", status="open", commit="", test="", adr="",
                evidence="", owner="-", note="temp row")
    base.update(kw)
    return base


class LintCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def ledger(self, rows):
        path = os.path.join(self.tmp.name, "FINDINGS.tsv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\t".join(COLUMNS) + "\n")
            for r in rows:
                f.write("\t".join(str(r[c]) for c in COLUMNS) + "\n")
        return path

    def failures(self, rows, registers=None):
        return register_lint.lint(ROOT, ledger=self.ledger(rows), registers=registers or [])

    def assert_names(self, failures, needle):
        text = "\n".join(m for m, _ in failures)
        self.assertIn(needle, text)

    # --- each rule, one ledger that breaks only it -------------------------------------------

    def test_a_fixed_row_whose_commit_does_not_exist_fails(self):
        fails = self.failures([row(finding_id="FIX-1", status="fixed", commit=MISSING_COMMIT,
                                   test="tests/test_cards_spelling.py")])
        self.assert_names(fails, "FIX-1")
        self.assert_names(fails, "does not exist")

    def test_a_fixed_row_closed_by_a_docs_only_commit_fails(self):
        fails = self.failures([row(finding_id="FIX-2", status="fixed", commit=DOCS_ONLY_COMMIT,
                                   test="tests/test_cards_spelling.py")])
        self.assert_names(fails, "FIX-2")
        self.assert_names(fails, "touches only docs/audit")

    def test_a_fixed_row_whose_test_path_does_not_exist_fails(self):
        fails = self.failures([row(finding_id="FIX-3", status="fixed", commit=CODE_COMMIT,
                                   test="tests/test_no_such_file.py")])
        self.assert_names(fails, "FIX-3")
        self.assert_names(fails, "does not exist")

    def test_a_fixed_row_whose_named_test_is_gone_fails(self):
        fails = self.failures([row(
            finding_id="FIX-4", status="fixed", commit=CODE_COMMIT,
            test="tests/test_cards_spelling.py::test_a_test_that_was_renamed_away")])
        self.assert_names(fails, "FIX-4")
        self.assert_names(fails, "is not in tests/test_cards_spelling.py")

    def test_a_fixed_row_whose_named_test_is_skipped_fails(self):
        path = self.write("test_skipped.py",
                          "import pytest\n\n"
                          "@pytest.mark.skip(reason='not today')\n"
                          "def test_it_never_runs():\n"
                          "    assert False\n")
        fails = self.failures([row(finding_id="FIX-5", status="fixed", commit=CODE_COMMIT,
                                   test=f"{path}::test_it_never_runs")])
        self.assert_names(fails, "FIX-5")
        self.assert_names(fails, "is skipped")

    def test_an_accepted_row_without_an_adr_fails(self):
        fails = self.failures([row(finding_id="ACC-1", status="accepted")])
        self.assert_names(fails, "ACC-1")
        self.assert_names(fails, "accepted with no ADR")

    def test_a_property_row_without_adr_or_register_line_fails(self):
        fails = self.failures([row(finding_id="PROP-1", status="property")])
        self.assert_names(fails, "PROP-1")
        self.assert_names(fails, "property with no ADR")

    def test_a_property_row_may_cite_a_register_line_instead(self):
        fails = self.failures([row(finding_id="PROP-2", status="property",
                                   evidence="docs/BUILD-SPEC.md#L534")])
        self.assertEqual(fails, [])

    def test_a_removed_row_without_a_commit_fails(self):
        fails = self.failures([row(finding_id="REM-1", status="removed")])
        self.assert_names(fails, "REM-1")
        self.assert_names(fails, "removed but no commit named")

    def test_a_register_id_with_no_ledger_row_fails(self):
        register = self.write("REGISTER.md", "# temp register\n\n- **R-99** — a finding nobody logged\n")
        fails = self.failures([row(finding_id="R-98")], registers=[register])
        self.assert_names(fails, "R-99")
        self.assert_names(fails, "has no audit/FINDINGS.tsv row")

    def test_a_duplicate_finding_id_fails(self):
        fails = self.failures([row(finding_id="R-97"), row(finding_id="R-97")])
        self.assert_names(fails, "duplicate finding_id")

    def test_a_bad_status_fails(self):
        fails = self.failures([row(finding_id="R-96", status="probably-fine")])
        self.assert_names(fails, "is not one of")

    # --- the real ledger ----------------------------------------------------------------------

    def test_the_real_ledger_passes(self):
        self.assertEqual(register_lint.lint(ROOT), [])

    def test_the_real_ledger_covers_every_register_entry(self):
        ledger = register_lint.load_ledger(os.path.join(ROOT, register_lint.LEDGER))
        ids = {r["finding_id"] for r in ledger}
        for fid, where in register_lint.register_ids(ROOT).items():
            self.assertIn(fid, ids, f"{where} is not in the ledger")

    def test_the_ledger_is_the_agreed_119_rows(self):
        ledger = register_lint.load_ledger(os.path.join(ROOT, register_lint.LEDGER))
        self.assertEqual(len(ledger), 119)
        self.assertEqual(len({r["finding_id"] for r in ledger}), 119)


if __name__ == "__main__":
    unittest.main(verbosity=2)
