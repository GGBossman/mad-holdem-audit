#!/usr/bin/env python3
"""Gate — the checks that make the ADRs real.

    python3 ci/gate.py            # blocking gate: exit 0 or 1
    python3 ci/gate.py --report   # also print what is built / to-build / advisory
    python3 ci/gate.py --relock   # rewrite ci/spec-lock.json after an intended spec change

Design rules (ADR-0005):
  * Every check here passes on main today, and can be made to pass by following its message.
  * A check that would fire on a false positive is not a check; it is noise that trains people
    to ignore red. Anything not mechanically decidable stays human.
  * No network. Seconds, not minutes, so nobody is tempted to skip it.

The checks:
  1. structure    — the registry is well-formed and every ADR it names exists
  2. built paths  — a path marked `built` has a test that exists and passes
  3. drift lock   — a guard file may not change without that path's spec_version moving
  4. registry set — adding or removing a path requires a new ADR
  5. no skips     — skip/xfail/.only markers are not allowed in files a path owns
  6. verifier     — pp-verify must not import the runner (ADR-0002)
  7. findings     — audit/FINDINGS.tsv is the status source and every claim in it has proof (GP-12)
  8. report       — what is unbuilt, and evidence that predates the locked format
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

import yaml

REGISTRY = "docs/GOLDEN-PATHS.yaml"
LOCK = "ci/spec-lock.json"

STATUSES = {"built", "to-build", "deferred"}
CODE_SUFFIXES = (".py", ".sol", ".ts", ".tsx", ".js", ".mjs", ".sh")
SKIP_PATTERNS = [
    (re.compile(r"pytest\.mark\.(skip|xfail)"), "pytest skip/xfail marker"),
    (re.compile(r"\b(it|test|describe)\.(skip|only)\("), "test skip/only"),
    (re.compile(r"vm\.skip\s*\(\s*(?!false)"), "foundry vm.skip"),
    (re.compile(r"#\[ignore\]"), "#[ignore]"),
    (re.compile(r"\bxit\(|\bxdescribe\("), "mocha skip"),
]
ADVISORY_EVIDENCE = re.compile(r"^(sim/)?runs/[^/]+/.*\.json$")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class Report:
    def __init__(self):
        self.failures = []
        self.advisories = []
        self.built = []
        self.tobuild = []
        self.deferred = []

    def fail(self, check, message, fix):
        self.failures.append({"check": check, "message": message, "fix": fix})

    def advise(self, check, message, fix=""):
        self.advisories.append({"check": check, "message": message, "fix": fix})

    @property
    def ok(self):
        return not self.failures


def load_registry(root):
    with open(os.path.join(root, REGISTRY)) as f:
        return yaml.safe_load(f)


def load_lock(root):
    path = os.path.join(root, LOCK)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


REQUIRED = ("id", "name", "status", "spec_version", "entry", "changes",
            "owns", "guards", "adr", "test", "why")


def check_structure(root, reg, rep):
    ids = []
    for p in reg.get("paths", []):
        pid = p.get("id", "<no id>")
        missing = [k for k in REQUIRED if not p.get(k)]
        if missing:
            rep.fail("structure", f"{pid} is missing {', '.join(missing)}",
                     "fill the field; every path names its entry, state, owners, adr and test")
        if p.get("status") not in STATUSES:
            rep.fail("structure", f"{pid} has status {p.get('status')!r}",
                     f"use one of {sorted(STATUSES)}")
        if p.get("status") == "deferred" and not p.get("deferred_because"):
            rep.fail("structure", f"{pid} is deferred with no deferred_because",
                     "state why it is out of scope, or mark it to-build")
        adr = p.get("adr")
        if adr and not os.path.exists(os.path.join(root, adr)):
            rep.fail("structure", f"{pid} names {adr}, which does not exist",
                     "write the ADR or point at the right one")
        if pid in ids:
            rep.fail("structure", f"duplicate path id {pid}", "ids must be unique")
        ids.append(pid)
    return ids


def check_built(root, reg, rep):
    for p in reg["paths"]:
        status = p.get("status")
        if status == "deferred":
            rep.deferred.append(p["id"])
            continue
        if status != "built":
            rep.tobuild.append(p["id"])
            continue
        test = p.get("test")
        path = os.path.join(root, test) if test else None
        if not path or not os.path.exists(path):
            rep.fail("built", f"{p['id']} is marked built but {test} does not exist",
                     "write the test, or set status: to-build until it exists")
            continue
        if not test.endswith(".py"):
            rep.advise("built", f"{p['id']} test {test} is not python; run it in its own job")
            rep.built.append(p["id"])
            continue
        r = subprocess.run([sys.executable, test], cwd=root, capture_output=True, text=True)
        if r.returncode != 0:
            tail = (r.stdout + r.stderr).strip().splitlines()[-6:]
            rep.fail("built", f"{p['id']} proof {test} failed",
                     "command: python3 " + test + "\n       " + "\n       ".join(tail))
        else:
            rep.built.append(p["id"])


def check_drift(root, reg, lock, rep):
    if lock is None:
        rep.fail("drift", f"{LOCK} missing", "run: python3 ci/gate.py --relock")
        return
    locked = lock.get("paths", {})
    for p in reg["paths"]:
        pid = p["id"]
        entry = locked.get(pid)
        if entry is None:
            rep.fail("drift", f"{pid} is in the registry but not the lock",
                     "run: python3 ci/gate.py --relock (and commit the registry change with its ADR)")
            continue
        version_bumped = p["spec_version"] != entry.get("spec_version")
        for guard in p["guards"]:
            gpath = os.path.join(root, guard)
            if not os.path.exists(gpath):
                rep.advise("drift", f"{pid} guard {guard} does not exist yet")
                continue
            now = sha256_file(gpath)
            before = entry.get("guards", {}).get(guard)
            if before is None:
                rep.fail("drift", f"{pid} adds guard {guard} that was never locked",
                         "run: python3 ci/gate.py --relock")
            elif now != before and not version_bumped:
                rep.fail(
                    "drift",
                    f"{guard} changed but {pid}'s spec_version is still {p['spec_version']}",
                    f"re-read what {pid} promises in {guard}. If the promise changed, bump "
                    f"spec_version in {REGISTRY} and run: python3 ci/gate.py --relock. "
                    f"If the code drifted by accident, revert it.",
                )


def _adr_files(root, reg):
    """ADR basenames on disk. A count cannot distinguish 'added' from 'renamed' (ADR-0014)."""
    adr_dir = os.path.join(root, reg.get("adr", "docs/adr"))
    if not os.path.isdir(adr_dir):
        return set()
    return {f for f in os.listdir(adr_dir) if f.endswith(".md")}


def check_registry_set(root, reg, lock, ids, rep):
    if lock is None:
        return
    before = set(lock.get("ids", []))
    now = set(ids)
    if before == now:
        return
    added, removed = sorted(now - before), sorted(before - now)
    locked = lock.get("adr_files")
    if locked is None:
        # A lock from before ADR-0014 cannot answer this question at all. Fail closed so the
        # upgrade does not quietly disable the check for one commit.
        rep.fail(
            "registry",
            f"golden path set changed (added {added or 'none'}, removed {removed or 'none'}) and "
            f"{LOCK} records no ADR filenames, so no new ADR can be demonstrated",
            "write an ADR, then run: python3 ci/gate.py --relock",
        )
        return
    new_adrs = sorted(_adr_files(root, reg) - set(locked))
    if not new_adrs:
        rep.fail(
            "registry",
            f"golden path set changed (added {added or 'none'}, removed {removed or 'none'}) "
            f"with no new ADR under {reg.get('adr')}",
            "write an ADR explaining why a path was added or removed, then run "
            "python3 ci/gate.py --relock",
        )


def check_skips(root, reg, rep):
    seen = set()
    for p in reg["paths"]:
        for rel in list(p["owns"]) + list(p["guards"]):
            base = os.path.join(root, rel)
            files = []
            if os.path.isfile(base):
                files = [base]
            elif os.path.isdir(base):
                for dirpath, _, names in os.walk(base):
                    if "/node_modules/" in dirpath or "/.venv/" in dirpath:
                        continue
                    files += [os.path.join(dirpath, n) for n in names if n.endswith(CODE_SUFFIXES)]
            for f in files:
                if f in seen or not f.endswith(CODE_SUFFIXES):
                    continue
                seen.add(f)
                try:
                    text = open(f, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                for pattern, label in SKIP_PATTERNS:
                    m = pattern.search(text)
                    if m:
                        rel_f = os.path.relpath(f, root)
                        line = text[: m.start()].count("\n") + 1
                        rep.fail("skips", f"{rel_f}:{line} has a {label}",
                                 "remove it; a golden path's proof may not be skipped (ADR-0005)")


def check_verifier_independence(root, rep):
    verifier = os.path.join(root, "pp-verify")
    if not os.path.exists(verifier):
        return
    banned = ("runner", "canon")
    hits = []
    targets = [verifier] if os.path.isfile(verifier) else [
        os.path.join(d, n) for d, _, ns in os.walk(verifier) for n in ns if n.endswith(".py")
    ]
    for f in targets:
        try:
            text = open(f, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            if line.strip().startswith(("import ", "from ")):
                for b in banned:
                    if re.search(rf"(^|[\s.]){b}([\s.]|$)", line):
                        hits.append(f"{os.path.relpath(f, root)}:{line_no}")
    if hits:
        rep.fail("verifier", "pp-verify imports the thing it verifies: " + ", ".join(hits),
                 "re-implement from docs/BUILD-SPEC.md; a verifier sharing code with the runner "
                 "proves only that they agree (ADR-0002)")


def check_evidence_format(root, reg, rep):
    """Advisory: pinned evidence recorded against a format that is not the locked one."""
    sim = os.path.join(root, "sim")
    if not os.path.isdir(sim):
        return
    try:
        sys.path.insert(0, sim)
        import poker_sim  # noqa: PLC0415
        locked = getattr(poker_sim, "FMT_V1_LOCKED", None)
    except Exception as e:  # noqa: BLE001 - advisory only, never block on this
        rep.advise("evidence", f"could not import poker_sim to compare formats: {e}")
        return
    if not locked:
        rep.advise("evidence", "poker_sim has no FMT_V1_LOCKED constant to compare against",
                   "add it so evidence can be checked against the locked format (GP-10)")
        return
    axes = ("hands", "stack", "payout", "ko_bounty")
    for dirpath, _, names in os.walk(os.path.join(sim, "runs")):
        # A run directory may declare files as deliberate pre-lock baselines in its
        # EVIDENCE-INDEX.json. Those are recorded honestly, so they are not re-flagged on every
        # run — a note that always fires is noise people learn to skip (ADR-0005).
        declared = set()
        index = os.path.join(dirpath, "EVIDENCE-INDEX.json")
        if os.path.exists(index):
            try:
                declared = set((json.load(open(index)).get("prelock_baselines") or {}).keys())
            except (OSError, ValueError):
                pass
        for n in names:
            if not n.endswith(".json") or n in declared:
                continue
            f = os.path.join(dirpath, n)
            try:
                data = json.load(open(f))
            except (OSError, ValueError):
                continue
            fmt = data.get("fmt") if isinstance(data, dict) else None
            if not isinstance(fmt, dict):
                continue
            diff = {a: fmt.get(a) for a in axes if a in fmt and fmt.get(a) != locked.get(a)}
            if diff:
                rep.advise(
                    "evidence",
                    f"{os.path.relpath(f, root)} was produced with {diff}, "
                    f"not the locked format",
                    "annotate the run as a pre-lock baseline, or re-run it on FMT_V1_LOCKED "
                    "before citing it for a locked-format claim",
                )


def check_findings_ledger(root, rep):
    """GP-12: audit/FINDINGS.tsv is the status source, and its statuses carry proof (ADR-0020)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import register_lint  # noqa: PLC0415 - a sibling check module, loaded by path

    for message, fix in register_lint.lint(root):
        rep.fail("findings", message, fix)


def check(root=".", relock=False, verbose=False):
    rep = Report()
    reg = load_registry(root)
    lock = load_lock(root)
    ids = check_structure(root, reg, rep)
    check_built(root, reg, rep)
    if not relock:
        check_drift(root, reg, lock, rep)
        check_registry_set(root, reg, lock, ids, rep)
    check_skips(root, reg, rep)
    check_verifier_independence(root, rep)
    check_evidence_format(root, reg, rep)
    check_findings_ledger(root, rep)

    if relock:
        new_lock = {
            "note": "generated by ci/gate.py --relock; commit with the spec change it records",
            "ids": ids,
            # ADR-0014: filenames, not a count. A count is satisfied by a number this very run
            # writes, so it could never fail.
            "adr_files": sorted(_adr_files(root, reg)),
            "paths": {
                p["id"]: {
                    "spec_version": p["spec_version"],
                    "guards": {g: sha256_file(os.path.join(root, g))
                               for g in p["guards"] if os.path.exists(os.path.join(root, g))},
                }
                for p in reg["paths"]
            },
        }
        with open(os.path.join(root, LOCK), "w") as f:
            json.dump(new_lock, f, indent=1, sort_keys=True)
            f.write("\n")
        if verbose:
            print(f"relocked {LOCK} for {len(ids)} paths")
    return rep


def main(argv):
    root = "."
    args = set(argv[1:])
    for a in args:
        if a not in {"--report", "--relock", "-v"}:
            print(f"unknown flag {a}", file=sys.stderr)
            return 2
    rep = check(root, relock="--relock" in args, verbose="-v" in args or "--relock" in args)

    if "--report" in args or not rep.ok:
        print(f"golden paths: {len(rep.built) + len(rep.tobuild) + len(rep.deferred)} total · "
              f"{len(rep.built)} built · {len(rep.tobuild)} to-build · {len(rep.deferred)} deferred")
        if rep.tobuild:
            print(f"  to-build: {', '.join(rep.tobuild)}")
        if rep.built:
            print(f"  built   : {', '.join(rep.built)}")

    for a in rep.advisories:
        print(f"  note [{a['check']}] {a['message']}")
        if a.get("fix"):
            print(f"       → {a['fix']}")

    if rep.failures:
        print(f"\nGATE FAILED — {len(rep.failures)} problem(s)\n")
        for i, f in enumerate(rep.failures, 1):
            print(f"{i}. [{f['check']}] {f['message']}")
            if f.get("fix"):
                print(f"   → {f['fix']}")
        return 1
    print("\nGATE PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
