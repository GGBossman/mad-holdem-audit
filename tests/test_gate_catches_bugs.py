#!/usr/bin/env python3
"""The gate must fail on each bug it claims to catch — and pass on the clean tree.

A guard nobody has seen fire is a belief, not a guard. Each test here builds a throwaway copy of
the repo, plants exactly one defect, and asserts the gate (a) fails, (b) fails for that reason,
and (c) names the fix. The first test asserts the untouched copy passes, so a gate that always
fails cannot hide behind the others.

Run: python3 tests/test_gate_catches_bugs.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# The gate runs built-path proofs; give the copy the same interpreter that has the sim's deps.
VENV_PY = os.path.join(ROOT, "sim", ".venv", "bin", "python")
if os.path.exists(VENV_PY):
    PY = VENV_PY


def copy_repo():
    d = tempfile.mkdtemp(prefix="pp-gate-")
    # ADR-0008: a contract path's proof runs its Foundry suite, so the copy must carry the contract
    # tree and the build artefacts (the sources are identical, so Foundry reuses the cache).
    for name in (
        # GP-12 (ADR-0020) reads audit/FINDINGS.tsv and checks every path a row cites (deploy.py for
        # deploy-guard rows, verify/ evidence), so the copy must carry them or the clean-tree test
        # fails for a reason that does not exist in the repo.
        "audit", "deploy.py", "verify",
        "docs", "ci", "tests", "contracts", "lib", "out", "cache", "tools", "services",
        "foundry.toml", "foundry.lock", "MAD-HOLDEM-CONCEPT.md", "BUILD-PROMPT-MAD-HOLDEM.md",
        "canon.py", "restrict.py", "cards.py", "pp-verify", "requirements.txt",
        # The fixture generator renders the real envelope, so the copy must carry the renderer.
        # A copy that omits it makes GP-06 fail for a reason that does not exist in the repo.
        "prompt_template.py",
    ):
        src = os.path.join(ROOT, name)
        dst = os.path.join(d, name)
        if os.path.isdir(src):
            shutil.copytree(
                src, dst, ignore=shutil.ignore_patterns("__pycache__", ".venv", "node_modules", "broadcast")
            )
        elif os.path.exists(src):
            shutil.copy2(src, dst)
    os.makedirs(os.path.join(d, "sim"))
    for name in ("poker_sim.py", "preflop.pkl"):
        src = os.path.join(ROOT, "sim", name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(d, "sim", name))
    shutil.copytree(os.path.join(ROOT, "sim", "runs"), os.path.join(d, "sim", "runs"))
    # GP-12 (ADR-0020) resolves `fixed` rows against git: the ledger names the commit that closed a
    # finding and the test that proves it, and the lint runs `git cat-file`/`git show`. A copy with
    # a fresh empty history fails every row ("commit does not exist") for a reason that is not in
    # the repo, so the fixture carries the real history (22 MB, cached).
    shutil.copytree(os.path.join(ROOT, ".git"), os.path.join(d, ".git"))
    return d


def gate(repo, *flags):
    r = subprocess.run([PY, "ci/gate.py", *flags], cwd=repo, capture_output=True, text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr


def edit(repo, rel, old, new):
    path = os.path.join(repo, rel)
    text = open(path).read()
    assert old in text, f"fixture drift: {old!r} not in {rel}"
    open(path, "w").write(text.replace(old, new, 1))


class TestGateCatchesBugs(unittest.TestCase):
    def setUp(self):
        self.repo = copy_repo()

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def test_clean_tree_passes(self):
        code, out = gate(self.repo)
        self.assertEqual(code, 0, out)
        self.assertIn("GATE PASSED", out)

    def test_drift_guard_file_changed_without_spec_bump(self):
        # The canonical bug: someone edits the locked format, spec_version stays.
        edit(self.repo, "MAD-HOLDEM-CONCEPT.md", "| Hands | **45**", "| Hands | **40**")
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("[drift]", out)
        self.assertIn("MAD-HOLDEM-CONCEPT.md changed", out)
        self.assertIn("bump spec_version", out)

    def test_drift_is_cleared_by_bump_plus_relock(self):
        """The documented fix actually works — otherwise the failure message is a lie."""
        edit(self.repo, "sim/poker_sim.py", "hands=45,", "hands=45,  ")  # whitespace-only edit
        self.assertEqual(gate(self.repo)[0], 1)
        reg = os.path.join(self.repo, "docs/GOLDEN-PATHS.yaml")
        text = open(reg).read()
        # The registry's live spec_version is the input, not a hard-coded 1: a rename that bumps every
        # path must not break the test that proves the documented fix works.
        m = re.search(r"  - id: GP-10\n(?:.*\n)*?    spec_version: (\d+)", text)
        self.assertIsNotNone(m, "GP-10 entry not found in the registry")
        current = int(m.group(1))
        anchor = "  - id: GP-10\n    name: Format constants match the locked table\n    status: built\n    spec_version: %d" % current
        self.assertIn(anchor, text)
        open(reg, "w").write(text.replace(anchor, anchor[:-len(str(current))] + str(current + 1)))
        self.assertEqual(gate(self.repo, "--relock")[0], 0)
        code, out = gate(self.repo)
        self.assertEqual(code, 0, out)

    def test_built_path_whose_proof_fails(self):
        # Constant drifts from the spec table: GP-10's proof must go red, and the gate with it.
        edit(self.repo, "sim/poker_sim.py", "    ko_bounty=0.0,\n)", "    ko_bounty=0.1,\n)")
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("[built] GP-10 proof tests/test_gp10_format_lock.py failed", out)

    def test_built_path_with_no_test(self):
        os.remove(os.path.join(self.repo, "tests/test_gp10_format_lock.py"))
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("marked built but tests/test_gp10_format_lock.py does not exist", out)
        self.assertIn("set status: to-build", out)

    def test_skip_marker_in_owned_file(self):
        with open(os.path.join(self.repo, "sim/poker_sim.py"), "a") as f:
            f.write("\nimport pytest\n@pytest.mark.skip\ndef _x(): pass\n")
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("[skips]", out)
        self.assertIn("pytest skip/xfail marker", out)

    def test_registry_path_removed_without_adr(self):
        reg = os.path.join(self.repo, "docs/GOLDEN-PATHS.yaml")
        text = open(reg).read()
        start = text.index("  - id: GP-09")
        end = text.index("  - id: GP-10")
        open(reg, "w").write(text[:start] + text[end:])
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("[registry]", out)
        self.assertIn("no new ADR", out)

    def test_registry_change_with_adr_is_allowed(self):
        reg = os.path.join(self.repo, "docs/GOLDEN-PATHS.yaml")
        text = open(reg).read()
        start, end = text.index("  - id: GP-09"), text.index("  - id: GP-10")
        open(reg, "w").write(text[:start] + text[end:])
        with open(os.path.join(self.repo, "docs/adr/0006-drop-gp09.md"), "w") as f:
            f.write("# ADR-0006 — drop GP-09\n\nReason recorded here.\n")
        code, out = gate(self.repo)
        self.assertNotIn("[registry]", out, out)

    def test_adr_reference_that_does_not_exist(self):
        edit(self.repo, "docs/GOLDEN-PATHS.yaml", "adr: docs/adr/0002-verifier-independence.md\n",
             "adr: docs/adr/0099-missing\n")
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("docs/adr/0099-missing, which does not exist", out)

    def _unbuilt(self, pid):
        """These checks are about the import rule, not about GP-06's proof. A stub verifier cannot
        satisfy the real proof, so the path is marked to-build in the copy before the gate runs."""
        reg = os.path.join(self.repo, "docs/GOLDEN-PATHS.yaml")
        text = open(reg).read()
        start = text.index(f"- id: {pid}")
        nxt = text.find("- id: ", start + 5)
        end = nxt if nxt != -1 else len(text)
        open(reg, "w").write(text[:start] + text[start:end].replace("status: built", "status: to-build", 1) + text[end:])

    def _verifier_tree(self):
        """The copy carries the real `pp-verify` file; these two checks need a directory of the
        same name to plant a module in. Replace whatever is there, deliberately."""
        target = os.path.join(self.repo, "pp-verify")
        if os.path.isdir(target):
            shutil.rmtree(target)
        elif os.path.exists(target):
            os.remove(target)
        os.makedirs(target)

    def test_verifier_importing_the_runner(self):
        self._unbuilt("GP-06")
        self._verifier_tree()
        with open(os.path.join(self.repo, "pp-verify", "verify.py"), "w") as f:
            f.write("import json\nfrom runner import build_request\n")
        code, out = gate(self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("[verifier] pp-verify imports the thing it verifies", out)
        self.assertIn("ADR-0002", out)

    def test_verifier_with_clean_imports_passes(self):
        self._unbuilt("GP-06")
        self._verifier_tree()
        with open(os.path.join(self.repo, "pp-verify", "verify.py"), "w") as f:
            f.write("import json\nimport hashlib\n# reimplements canonicalisation from BUILD-SPEC\n")
        code, out = gate(self.repo)
        self.assertEqual(code, 0, out)

    def test_every_failure_names_a_fix(self):
        """ADR-0005: 'check failed' with no remedy is a bug in the gate."""
        edit(self.repo, "MAD-HOLDEM-CONCEPT.md", "| Hands | **45**", "| Hands | **40**")
        with open(os.path.join(self.repo, "sim/poker_sim.py"), "a") as f:
            f.write("\n# it.only(\n")
        code, out = gate(self.repo)
        self.assertEqual(code, 1)
        numbered = [l for l in out.splitlines() if l[:1].isdigit() and ". [" in l]
        arrows = [l for l in out.splitlines() if l.strip().startswith("→")]
        self.assertTrue(numbered)
        self.assertGreaterEqual(len(arrows), len(numbered), out)

    def test_unknown_flag_is_refused(self):
        code, out = gate(self.repo, "--skip-checks")
        self.assertEqual(code, 2)
        self.assertIn("unknown flag", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
