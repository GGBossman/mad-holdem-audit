#!/usr/bin/env python3
"""GP-12 — the findings ledger is checkable.

`audit/FINDINGS.tsv` is the single source of finding status (ADR-0020). This lint is the part of
that claim a machine can enforce: a status is not a word someone typed, it is a claim with
evidence behind it.

    python3 ci/register_lint.py          # exit 0 or 1
    (also run by `python3 ci/gate.py` as check_findings_ledger)

It fails when:
  * a `fixed` row's commit does not exist, or touches only `docs/`/`audit/`;
  * a `fixed` row's test path, or the named test function in it, does not exist;
  * the named test is skipped (a pytest skip/xfail decorator, or `vm.skip` in Solidity);
  * an `accepted`/`property`/`superseded` row names no ADR that exists (a `property` row may
    instead cite a register line: `path#Lnn` or `path:nn`, and the line must exist);
  * a `deploy-guard` row names no test, or the tree has no `deploy.py`;
  * a `removed` row names no commit;
  * a finding id that appears in `audit/OPEN-FINDINGS.md` or `audit/archive/*.md` has no row.

Design rules from ADR-0005: no network, seconds, every message names the fix. The register scan
looks only at positions where a register names a finding (heading, table's first cell, a bold
lead on a bullet), not at every id-shaped token in prose: a source-lens id in a table cell or a
cross-reference is not a register entry.
"""
from __future__ import annotations

import glob
import os
import re
import subprocess

LEDGER = "audit/FINDINGS.tsv"
HEADER = ["finding_id", "severity", "status", "commit", "test", "adr", "evidence", "owner", "note"]
STATUSES = {"open", "fixed", "accepted", "deploy-guard", "property", "removed", "superseded"}
DOC_ONLY = ("docs/", "audit/")

# A register entry's id: the families the registers actually use. Order matters — the spaced
# spellings (`AUD-5 F2`, `C-01 F4`, `DELTA-2 F-1`) must win over their prefixes.
IDS = (r"(?:AUD-?\d+\s+F\d+(?:-\s*RESIDUAL)?"
       r"|C-01\s+F\d+"
       r"|DELTA-\d\s+F-\d+"
       r"|AUD\d+-(?:F|P)\d+(?:-RESIDUAL)?"
       r"|AUD\d+-\d\d"
       r"|D\d+-F-\d+"
       r"|D3-0\d"
       r"|D1-\d"
       r"|D-\d{1,2}"
       r"|R-\d\d"
       r"|POKER-F\d+"
       r"|C01-F\d+"
       r"|C-01"
       r"|CANRAISE-1|ENCODER-1|CONFISCATE-LABEL|STATE-PARITY"
       r"|ERASURE-RESIDUAL|INDEXER-DECODE|PROBE-F2-DELETED|G-0\d)")
ENTRY_PATTERNS = (
    re.compile(rf"^#{{1,4}}\s+({IDS})"),
    re.compile(rf"^\|\s*({IDS})\s*\|"),
    re.compile(rf"^\s*[-*]\s+(?:~~)?\*\*({IDS})"),
    re.compile(r"^\|\s*(F-\d+)\s*\|"),  # DELTA-2's own table uses bare F-n
)
SKIP_PATTERNS = (
    re.compile(r"pytest\.mark\.(skip|xfail)"),
    re.compile(r"@unittest\.skip"),
    re.compile(r"vm\.skip\s*\(\s*(?!false)"),
)


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _norm_id(tok, filename):
    """Map a register's spelling to the ledger's id (ADR-0020: dedupe normalisation variants)."""
    tok = re.sub(r"\s+", " ", tok.strip()).replace("(UNNAMED)-", "")
    m = re.match(r"^AUD-?(\d)\s+F(\d+)", tok)
    if m:
        return f"AUD{m.group(1)}-F{m.group(2)}"
    m = re.match(r"^C-01\s+F(\d+)", tok)
    if m:
        return f"C01-F{m.group(1)}"
    m = re.match(r"^DELTA-(\d)\s+F-(\d+)", tok)
    if m:
        return f"D{m.group(1)}-F-{m.group(2)}"
    if filename == "DELTA-2.md" and re.match(r"^F-\d+$", tok):
        return "D2-F-" + tok[2:]
    return tok


def register_ids(root, registers=None):
    """{finding_id: 'file:line'} for every id a register presents as an entry."""
    if registers is None:
        registers = ["audit/OPEN-FINDINGS.md"] + sorted(
            glob.glob(os.path.join(root, "audit/archive/*.md")))
    else:
        registers = [r if os.path.isabs(r) else os.path.join(root, r) for r in registers]
    found = {}
    for path in registers:
        if not os.path.exists(path):
            continue
        name = os.path.basename(path)
        for line_no, line in enumerate(_read(path).splitlines(), 1):
            for pattern in ENTRY_PATTERNS:
                m = pattern.match(line)
                if not m:
                    continue
                if pattern is ENTRY_PATTERNS[-1] and name != "DELTA-2.md":
                    continue
                fid = _norm_id(m.group(1), name)
                found.setdefault(fid, f"{os.path.relpath(path, root)}:{line_no}")
                break
    return found


def _git(root, *args):
    return subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True)


def commit_problem(root, sha):
    if not sha:
        return "no commit named"
    if _git(root, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        return f"commit {sha} does not exist"
    shown = _git(root, "show", "--name-only", "--format=", sha)
    if shown.returncode != 0:
        return f"commit {sha} cannot be read"
    paths = [p for p in shown.stdout.splitlines() if p]
    if paths and all(p.startswith(DOC_ONLY) for p in paths):
        return f"commit {sha} touches only docs/audit ({len(paths)} file(s))"
    return None


def _function_block(text, name, style):
    """The named function's source, decorators included (Python) or brace-balanced (Solidity)."""
    if style == "py":
        m = re.search(rf"^([ \t]*)(?:async[ \t]+)?def[ \t]+{re.escape(name)}[ \t]*\(", text, re.M)
        if not m:
            return None
        start = m.start()
        # include contiguous decorator lines directly above the def
        before = text[:start].splitlines(keepends=True)
        take = 0
        while take < len(before) and re.match(r"^[ \t]*@", before[len(before) - 1 - take]):
            take += 1
        if take:
            start -= sum(len(line) for line in before[len(before) - take:])
        end = len(text)
        for nxt in re.finditer(rf"^[ \t]*(?:async[ \t]+)?def[ \t]+\w+", text[m.end():], re.M):
            end = m.end() + nxt.start()
            break
        return text[start:end]
    m = re.search(rf"function[ \t]+{re.escape(name)}[ \t]*\(", text)
    if not m:
        return None
    i = text.find("{", m.end())
    if i < 0:
        return None
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[m.start():j + 1]
    return None


def test_problem(root, spec):
    """None if the named test exists and is not skipped, else the reason."""
    if not spec:
        return "no test named"
    path, _, name = spec.partition("::")
    full = os.path.join(root, path)
    if not os.path.exists(full):
        return f"test file {path} does not exist"
    if not name:
        return None
    style = "py" if path.endswith(".py") else "sol"
    block = _function_block(_read(full), name.split("::")[-1], style)
    if block is None:
        return f"test {name} is not in {path}"
    for pattern in SKIP_PATTERNS:
        if pattern.search(block):
            return f"test {spec} is skipped"
    return None


def _locator_ok(root, evidence):
    """`path#Lnn` or `path:nn` pointing at a line that exists."""
    for raw in re.split(r"[;,\s]+", evidence or ""):
        m = re.match(r"^(?P<p>[^#:]+)(?:#L|:)(?P<n>\d+)$", raw.strip())
        if not m:
            continue
        path = os.path.join(root, m.group("p"))
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            if sum(1 for _ in f) >= int(m.group("n")):
                return True
    return False


def load_ledger(path):
    import csv
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def lint(root=".", ledger=None, registers=None):
    """Return [(message, fix)]. Empty means the ledger is consistent."""
    root = os.path.abspath(root)
    ledger = ledger or os.path.join(root, LEDGER)
    problems = []

    def fail(msg, fix):
        problems.append((msg, fix))

    if not os.path.exists(ledger):
        return [(f"{LEDGER} is missing", "create it: one row per finding id (ADR-0020)")]
    with open(ledger, encoding="utf-8") as f:
        header = f.readline().rstrip("\n").split("\t")
    if header != HEADER:
        return [(f"{os.path.basename(ledger)} header is {header}, not {HEADER}",
                 "use the exact columns ADR-0020 names, tab-separated")]

    rows = load_ledger(ledger)
    seen = set()
    for n, row in enumerate(rows, 2):
        fid = (row.get("finding_id") or "").strip()
        where = f"line {n}" + (f" ({fid})" if fid else "")
        if not fid:
            fail(f"{where}: empty finding_id", "name the finding, or delete the row")
            continue
        if fid in seen:
            fail(f"{where}: duplicate finding_id", "one row per id; merge the rows")
        seen.add(fid)
        status = (row.get("status") or "").strip()
        if status not in STATUSES:
            fail(f"{where}: status {status!r} is not one of {sorted(STATUSES)}",
                 "use a status ADR-0020 defines")
            continue
        commit = (row.get("commit") or "").strip()
        test = (row.get("test") or "").strip()
        adr = (row.get("adr") or "").strip()
        evidence = (row.get("evidence") or "").strip()
        if status == "fixed":
            why = commit_problem(root, commit)
            if why:
                fail(f"{where}: fixed but {why}",
                     "name the code commit that fixed it, or change the status")
            why = test_problem(root, test)
            if why:
                fail(f"{where}: fixed but {why}",
                     "name a test that exists (path or path::name); a renamed test is a dead claim")
        elif status == "removed":
            why = commit_problem(root, commit)
            if why:
                fail(f"{where}: removed but {why}", "name the commit that deleted it")
        elif status in ("accepted", "property", "superseded"):
            adrs = [a for a in re.split(r"[;,\s]+", adr) if a]
            missing = [a for a in adrs if not os.path.exists(os.path.join(root, a))]
            if (not adrs or missing) and not (status == "property" and _locator_ok(root, evidence)):
                fail(f"{where}: {status} with no ADR that exists ({adr or 'none named'})",
                     "point at the ADR that accepted it (ADR-0020), or cite a register line")
        elif status == "deploy-guard":
            if not os.path.exists(os.path.join(root, "deploy.py")):
                fail(f"{where}: deploy-guard but deploy.py is missing", "name the guard's file")
            why = test_problem(root, test)
            if why:
                fail(f"{where}: deploy-guard but {why}",
                     "name the deploy test that proves the guard")

    ledger_ids = {(r.get("finding_id") or "").strip() for r in rows}
    for fid, where in sorted(register_ids(root, registers).items()):
        if fid not in ledger_ids:
            fail(f"{where}: {fid} has no {LEDGER} row",
                 "add the row; a register entry without a status is the drift GP-12 exists to stop")
    return problems


def main():
    problems = lint(".")
    for msg, fix in problems:
        print(f"[findings] {msg}\n       → {fix}")
    if problems:
        print(f"\nREGISTER LINT FAILED — {len(problems)} problem(s)")
        return 1
    print("register lint: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
