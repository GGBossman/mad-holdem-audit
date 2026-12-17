"""One evidence directory per e2e run — created fresh, never reused, never deleted.

Every run writes to `e2e/runs/<RUNID>/`, where RUNID is the UTC start minute, the short
commit, the model lane and the hand count:

    20261214T1402Z-789bdd2-0g-45h

The "no stale artifact can be mistaken for this game's evidence" guarantee holds by
construction: a run only ever writes into the directory it just created, so nothing an
earlier run left behind is visible to it. `e2e/artifacts` is a symlink to the newest run
directory, swapped atomically, so tools and docs that read
`e2e/artifacts/hand-NN.bundle.json` keep working.

This module is stdlib-only on purpose: `tests/test_e2e_run_dirs.py` imports it under any
Python, including the one the gate runs, and importing run_e2e.py would pull in web3.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

# Suffixes tried when a RUNID already exists (same minute, commit, lane and hand count:
# two runs started back-to-back, or a rerun after an instant failure). The first run keeps
# the bare id; later ones get `-2`, `-3`, ... — never the same directory twice.
_MAX_COLLISION_SUFFIX = 1000


class ArtifactsDirInUse(RuntimeError):
    """--artifacts-dir named a directory that already holds something."""

    def __init__(self, path: Path):
        super().__init__(str(path))
        self.path = Path(path)


def short_commit(root: Path, default: str = "nogit") -> str:
    """The worktree's HEAD, first 7 characters, or `default` when git cannot answer."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=str(root), capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return default
    sha = out.stdout.strip()
    if out.returncode != 0 or not sha:
        return default
    return sha


def run_id(started: datetime, commit: str, lane: str, hands: int) -> str:
    """`20261214T1402Z-789bdd2-0g-45h`: UTC minute, short commit, lane, hand count."""
    if started.tzinfo is None:
        raise ValueError("run_id needs a timezone-aware start time (the id is UTC)")
    stamp = started.astimezone(timezone.utc).strftime("%Y%m%dT%H%MZ")
    return f"{stamp}-{commit[:7]}-{lane}-{hands}h"


def create_run_dir(base: Path, rid: str) -> Path:
    """Create `base/rid` (or `base/rid-2`, ...) and return it.

    Never removes, truncates or reuses anything: `mkdir` without `exist_ok` is the whole
    guarantee. A collision means another run got there first, so this one takes a new name
    and leaves that run's evidence alone.
    """
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    for n in range(1, _MAX_COLLISION_SUFFIX + 1):
        candidate = base / (rid if n == 1 else f"{rid}-{n}")
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise RuntimeError(f"{base}: no free run directory for {rid} in {_MAX_COLLISION_SUFFIX} tries")


def prepare_artifacts_dir(path: Path) -> Path:
    """--artifacts-dir: use exactly this directory; refuse one that already holds files.

    An empty existing directory is fine (a caller may have made it for this run). Anything
    else is refused before a chain is even started, so two runs can never share evidence.
    """
    path = Path(path)
    if path.is_symlink() and not path.exists():
        raise ArtifactsDirInUse(path)  # dangling symlink: cannot be this run's fresh dir
    if path.exists():
        if not path.is_dir():
            raise ArtifactsDirInUse(path)
        if any(path.iterdir()):
            raise ArtifactsDirInUse(path)
    else:
        path.mkdir(parents=True, exist_ok=False)
    return path


def point_latest(link: Path, run_dir: Path, now: datetime | None = None) -> Path:
    """Point `link` at `run_dir` atomically: new symlink in a temp name, then os.replace.

    A reader either sees the old target or the new one, never a missing link. The target is
    stored relative, so moving the tree does not break it. If `link` is a real directory left
    by an older run_e2e (which made e2e/artifacts a directory), it is renamed aside — never
    deleted — because that may be someone's only copy of an earlier game.
    """
    link = Path(link)
    run_dir = Path(run_dir).resolve()
    link.parent.mkdir(parents=True, exist_ok=True)

    if link.is_dir() and not link.is_symlink():
        stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
        os.rename(link, link.with_name(f"{link.name}.legacy-{stamp}"))

    target = os.path.relpath(run_dir, link.parent)
    tmp = link.parent / f".{link.name}.tmp-{os.getpid()}"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    os.symlink(target, tmp)
    os.replace(tmp, link)
    return link


def write_run_json(
    run_dir: Path,
    *,
    run_id: str,
    argv: list[str],
    commit: str,
    started: datetime,
    ended: datetime,
    exit_status: str,
    canon_version: str | None = None,
    params: dict | None = None,
    params_hash: str | None = None,
    table: str | None = None,
    verifier: str | None = None,
    vault: str | None = None,
    token: str | None = None,
    rpc: str | None = None,
    pp_verify_verdict: str | None = None,
    error: str | None = None,
) -> dict:
    """Write (atomically) the run's own account of itself: what ran, on what, and how it ended."""
    def iso(t: datetime) -> str:
        return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    doc = {
        "run_id": run_id,
        "argv": list(argv),
        "commit": commit,
        "start": iso(started),
        "end": iso(ended),
        "seconds": round((ended - started).total_seconds(), 1),
        "exit_status": exit_status,
        "pp_verify_verdict": pp_verify_verdict,
        "canon_version": canon_version,
        "params": params,
        "params_hash": params_hash,
        "table": table,
        "verifier": verifier,
        "vault": vault,
        "token": token,
        "rpc": rpc,
    }
    if error:
        doc["error"] = error
    path = Path(run_dir) / "run.json"
    tmp = Path(run_dir) / ".run.json.tmp"
    tmp.write_text(json.dumps(doc, indent=1))
    os.replace(tmp, path)
    return doc
