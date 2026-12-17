#!/usr/bin/env python3
"""Shared runner for the golden-path proofs that live in Foundry.

The gate executes a path's `test` file and requires exit 0. For contract paths that file is this
thin wrapper: it runs the exact Foundry suite named here and fails if Foundry fails. Keeping the
wrapper in Python is what lets `ci/gate.py` treat every path the same way (ADR-0005).

`forge` is located on PATH or in ~/.foundry/bin; the suites are prebuilt in the tree, so a gate run
is seconds, not a compile.
"""
from __future__ import annotations

import os
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def forge() -> str:
    found = shutil.which("forge")
    if found:
        return found
    local = os.path.expanduser("~/.foundry/bin/forge")
    if os.path.exists(local):
        return local
    raise SystemExit("forge not found: install Foundry or put it on PATH")


def run(match_path: str, match_test: str | None = None, timeout: int = 600) -> int:
    """Run one Foundry suite and print its summary. Returns the process exit code."""
    cmd = [forge(), "test", "--match-path", match_path]
    if match_test:
        cmd += ["--match-test", match_test]
    env = dict(os.environ)
    env["PATH"] = os.path.expanduser("~/.foundry/bin") + os.pathsep + env.get("PATH", "")
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout, env=env)
    out = (r.stdout + r.stderr).strip()
    for line in out.splitlines():
        if line.startswith(("Suite result", "Ran ", "Error", "Compiler run failed")):
            print("   " + line)
    if r.returncode != 0:
        print(out[-4000:])
    return r.returncode


def report(name: str, codes: list[int]) -> int:
    bad = [c for c in codes if c != 0]
    print(f"{name}: {len(codes) - len(bad)}/{len(codes)} suites green")
    return 0 if not bad else 1
