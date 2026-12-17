#!/usr/bin/env python3
"""Run-directory guarantees for e2e/run_e2e.py — each run keeps its own evidence.

The guarantee under test: a run writes only into a directory it just created, `e2e/artifacts`
follows the newest run by an atomic symlink swap, and no code path in run_e2e.py deletes an
earlier run. Nothing here needs anvil; the whole file is stdlib + e2e/run_dirs.py.

Run: .venv/bin/python tests/test_e2e_run_dirs.py
"""
import ast
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
E2E = ROOT / "e2e"
sys.path.insert(0, str(E2E))

import run_dirs  # noqa: E402
from run_dirs import (  # noqa: E402
    ArtifactsDirInUse,
    create_run_dir,
    point_latest,
    prepare_artifacts_dir,
    run_id,
    write_run_json,
)


def _tree(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


class RunIdTest(unittest.TestCase):
    def test_shape_matches_the_design(self):
        t = datetime(2026, 12, 14, 14, 2, 37, tzinfo=timezone.utc)
        self.assertEqual(run_id(t, "789bdd2c0ffee", "0g", 45), "20261214T1402Z-789bdd2-0g-45h")

    def test_minute_and_commit_are_normalised(self):
        t = datetime(2026, 1, 2, 3, 4, 59, tzinfo=timezone.utc)
        self.assertEqual(run_id(t, "abc", "mock", 3), "20260102T0304Z-abc-mock-3h")

    def test_non_utc_start_is_converted(self):
        # 22:02 HKT on 14 Dec is 14:02 UTC: the id must be UTC regardless of host timezone.
        t = datetime(2026, 12, 14, 22, 2, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(run_id(t, "789bdd2", "mock", 45), "20261214T1402Z-789bdd2-mock-45h")

    def test_naive_time_is_refused(self):
        with self.assertRaises(ValueError):
            run_id(datetime(2026, 12, 14, 14, 2), "789bdd2", "0g", 45)

    def test_short_commit_reads_this_worktree(self):
        sha = run_dirs.short_commit(ROOT)
        self.assertRegex(sha, r"^[0-9a-f]{7}([0-9a-f]+)?$|^nogit$")

    def test_short_commit_falls_back_outside_git(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_dirs.short_commit(Path(d)), "nogit")


class CreateRunDirTest(unittest.TestCase):
    def test_creates_a_fresh_directory(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "runs"
            got = create_run_dir(base, "20261214T1402Z-789bdd2-mock-3h")
            self.assertEqual(got, base / "20261214T1402Z-789bdd2-mock-3h")
            self.assertTrue(got.is_dir())

    def test_a_collision_never_reuses_or_erases_the_first_run(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "runs"
            first = create_run_dir(base, "rid")
            (first / "hand-00.bundle.json").write_text('{"hand": 0}')
            (first / "run.json").write_text('{"run_id": "rid"}')
            before = _tree(first)

            second = create_run_dir(base, "rid")

            self.assertNotEqual(first, second)
            self.assertTrue(second.is_dir())
            self.assertEqual(_tree(first), before, "the earlier run's files must survive untouched")
            self.assertEqual(list(second.iterdir()), [], "the new run starts empty")

    def test_sibling_runs_are_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "runs"
            other = create_run_dir(base, "someone-elses-run")
            (other / "bodies.json").write_text("{}")
            for i in range(3):
                create_run_dir(base, "rid")
            self.assertTrue((other / "bodies.json").exists())

    def test_repeated_runs_in_one_minute_get_distinct_directories(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "runs"
            a = create_run_dir(base, "rid")
            b = create_run_dir(base, "rid")
            c = create_run_dir(base, "rid")
            self.assertEqual(len({a, b, c}), 3)
            self.assertEqual(sorted(p.name for p in base.iterdir()), ["rid", "rid-2", "rid-3"])


class PointLatestTest(unittest.TestCase):
    def _run(self, base: Path, name: str) -> Path:
        run = base / "runs" / name
        run.mkdir(parents=True)
        (run / "hand-00.bundle.json").write_text(json.dumps({"hand": 0, "run": name}))
        (run / "run.json").write_text(json.dumps({"run_id": name}))
        return run

    def test_swap_points_at_the_new_run_and_the_old_run_survives(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            link = base / "e2e" / "artifacts"
            first = self._run(base, "run-one")
            second = self._run(base, "run-two")

            point_latest(link, first)
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), first.resolve())
            before = _tree(first)

            point_latest(link, second)
            self.assertEqual(link.resolve(), second.resolve())

            # The point of the whole change: the first run's evidence is still there, complete.
            self.assertTrue(first.is_dir())
            self.assertEqual(_tree(first), before)
            self.assertEqual(json.loads((link / "hand-00.bundle.json").read_text())["run"], "run-two")

    def test_link_target_is_relative(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            run = self._run(base, "r1")
            link = base / "e2e" / "artifacts"
            point_latest(link, run)
            self.assertFalse(os.readlink(link).startswith("/"))

    def test_swap_over_an_existing_symlink_is_atomic(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            link = base / "e2e" / "artifacts"
            a, b = self._run(base, "a"), self._run(base, "b")
            point_latest(link, a)
            point_latest(link, b)
            # No temp symlink is left behind next to the final name.
            leftovers = [p.name for p in link.parent.iterdir() if p.name.startswith(".")]
            self.assertEqual(leftovers, [])

    def test_a_legacy_real_directory_is_kept_not_deleted(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            link = base / "e2e" / "artifacts"
            link.mkdir(parents=True)
            (link / "hand-00.bundle.json").write_text('{"legacy": true}')
            run = self._run(base, "new-run")

            point_latest(link, run)

            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), run.resolve())
            legacy = [p for p in link.parent.iterdir() if ".legacy-" in p.name]
            self.assertEqual(len(legacy), 1)
            self.assertTrue((legacy[0] / "hand-00.bundle.json").exists())


class ArtifactsDirOverrideTest(unittest.TestCase):
    def test_refuses_a_non_empty_directory_and_leaves_it_alone(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "evidence"
            target.mkdir()
            (target / "hand-00.bundle.json").write_text('{"stale": true}')
            before = _tree(target)
            with self.assertRaises(ArtifactsDirInUse) as ctx:
                prepare_artifacts_dir(target)
            self.assertEqual(ctx.exception.path, target)
            self.assertEqual(_tree(target), before)

    def test_refuses_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "not-a-dir"
            target.write_text("x")
            with self.assertRaises(ArtifactsDirInUse):
                prepare_artifacts_dir(target)

    def test_accepts_an_empty_existing_directory(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "made-for-this-run"
            target.mkdir()
            self.assertEqual(prepare_artifacts_dir(target), target)
            self.assertTrue(target.is_dir())

    def test_creates_a_missing_directory(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "a" / "b"
            self.assertEqual(prepare_artifacts_dir(target), target)
            self.assertTrue(target.is_dir())

    def test_a_symlink_to_a_non_empty_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            real = Path(d) / "real"
            real.mkdir()
            (real / "hand-00.bundle.json").write_text("{}")
            link = Path(d) / "link"
            link.symlink_to(real)
            with self.assertRaises(ArtifactsDirInUse):
                prepare_artifacts_dir(link)


class NoRmtreeTest(unittest.TestCase):
    """The source assertion: run_e2e.py has no destructive call at all.

    The old line deleted `e2e/artifacts` on every start, which destroyed the evidence of the
    run before it. A run dir is fresh by construction, so the script needs no deletion
    primitive; if one comes back, this test says so before a real game is lost.
    """

    SOURCE = E2E / "run_e2e.py"

    def test_no_rmtree_anywhere(self):
        tree = ast.parse(self.SOURCE.read_text(), filename=str(self.SOURCE))
        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name in {"rmtree", "rmdir", "removedirs"}:
                    offenders.append(f"{self.SOURCE.name}:{node.lineno}: {name}()")
        self.assertEqual(offenders, [], "run_e2e.py must never delete a directory")

    def test_shutil_is_not_imported(self):
        tree = ast.parse(self.SOURCE.read_text(), filename=str(self.SOURCE))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("shutil", imported)
        self.assertIn("run_dirs", imported, "run_e2e.py must take its directories from run_dirs")

    def test_artifacts_paths_go_through_the_run_dir(self):
        src = self.SOURCE.read_text()
        # The only literal e2e/artifacts in the script is the symlink that follows the newest
        # run; every writer uses `run_dir`/`art` instead.
        self.assertEqual(src.count('"artifacts"'), 1, src)
        self.assertEqual(src.count('"runs"'), 1, src)

    def test_the_helper_never_deletes_an_earlier_run(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            old = base / "old-run"
            old.mkdir()
            (old / "hand-00.bundle.json").write_text("{}")
            before = _tree(old)
            create_run_dir(base, "new-run")
            point_latest(base / "e2e" / "artifacts", old)
            create_run_dir(base, "new-run")
            point_latest(base / "e2e" / "artifacts", base / "new-run")
            self.assertEqual(_tree(old), before)


class RunJsonTest(unittest.TestCase):
    def test_writes_the_run_account(self):
        with tempfile.TemporaryDirectory() as d:
            started = datetime(2026, 12, 14, 14, 2, tzinfo=timezone.utc)
            ended = started + timedelta(seconds=97)
            doc = write_run_json(
                Path(d), run_id="20261214T1402Z-789bdd2-mock-3h",
                argv=["--hands", "3"], commit="789bdd2",
                started=started, ended=ended, exit_status="ok",
                canon_version="0xabc", params={"max_tokens": 96},
                params_hash="0xdef", table="0xT", verifier="0xV", vault="0xX",
                token="0xC", rpc="http://127.0.0.1:8620",
                pp_verify_verdict="VERDICT: FRAUD (MOVE)",
            )
            on_disk = json.loads((Path(d) / "run.json").read_text())
            self.assertEqual(on_disk, doc)
            self.assertEqual(on_disk["exit_status"], "ok")
            self.assertEqual(on_disk["start"], "2026-12-14T14:02:00Z")
            self.assertEqual(on_disk["end"], "2026-12-14T14:03:37Z")
            self.assertEqual(on_disk["seconds"], 97.0)
            self.assertEqual(on_disk["pp_verify_verdict"], "VERDICT: FRAUD (MOVE)")
            self.assertEqual(on_disk["table"], "0xT")
            self.assertEqual(on_disk["verifier"], "0xV")
            self.assertEqual(on_disk["argv"], ["--hands", "3"])
            self.assertFalse((Path(d) / ".run.json.tmp").exists())

    def test_a_failed_run_records_its_status(self):
        with tempfile.TemporaryDirectory() as d:
            t = datetime(2026, 12, 14, 14, 2, tzinfo=timezone.utc)
            write_run_json(Path(d), run_id="r", argv=[], commit="x", started=t, ended=t,
                           exit_status="error", error="Traceback ...")
            doc = json.loads((Path(d) / "run.json").read_text())
            self.assertEqual(doc["exit_status"], "error")
            self.assertIn("Traceback", doc["error"])


class ScriptRefusesStaleOverrideTest(unittest.TestCase):
    """Running the script with --artifacts-dir on a non-empty dir must exit before anvil."""

    def test_refusal_happens_before_any_chain_work(self):
        import subprocess
        # The script itself needs the venv (web3/eth_abi); the refusal must happen before any
        # of that matters, but Python imports the module before main() runs, so use the venv.
        venv_py = ROOT / ".venv" / "bin" / "python"
        interp = str(venv_py) if venv_py.exists() else sys.executable
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "used"
            target.mkdir()
            (target / "hand-00.bundle.json").write_text("{}")
            r = subprocess.run(
                [interp, str(E2E / "run_e2e.py"), "--artifacts-dir", str(target),
                 "--port", "8629"],
                capture_output=True, text=True, timeout=60, cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("refus", (r.stdout + r.stderr).lower())
            self.assertEqual((target / "hand-00.bundle.json").read_text(), "{}")
            self.assertNotIn("anvil", r.stdout.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
