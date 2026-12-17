#!/usr/bin/env python3
"""Regenerate tests/fixtures/canon_v6_escape_corpus.json from the real Go encoder.

The corpus lives in tests/test_canon_v6_go_parity.py (one source, so the recorded fixture and the
Go-parity test can never drift by editing a list in two places). Run:

    .venv/bin/python tools/gen_canon_v6_corpus.py

Writes one case per corpus string: the exact bytes Go's encoding/json emits for {"s": <string>}
with SetEscapeHTML(true). A CI without Go compares canon.canonical_json to this file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_canon_v6_go_parity import CORPUS  # noqa: E402

OUT = os.path.join(ROOT, "tests", "fixtures", "canon_v6_escape_corpus.json")


def main() -> int:
    binary = "/tmp/goencoder_gen_corpus"
    build = subprocess.run(["go", "build", "-o", binary, "main.go"],
                           cwd=os.path.join(ROOT, "tools", "goencoder"),
                           capture_output=True, text=True)
    if build.returncode != 0:
        print(build.stderr, file=sys.stderr)
        return 2
    cases = []
    for item in CORPUS:
        out = subprocess.run([binary], input=json.dumps({"s": item}),
                             capture_output=True, text=True)
        if out.returncode != 0:
            print(out.stderr, file=sys.stderr)
            return 2
        rendered = dict(line.split(" ", 1) for line in out.stdout.strip().splitlines())
        cases.append({"input": item, "go_escapehtml": rendered["escapehtml"]})
    version = subprocess.run(["go", "version"], capture_output=True, text=True).stdout.split()[2]
    doc = {
        "purpose": ("Recorded Go encoding/json SetEscapeHTML(true) output for the canon-v6 corpus, "
                    "so a CI without Go still fails a drifted encoder."),
        "go_version": version,
        "generated_by": "tools/gen_canon_v6_corpus.py",
        "cases": cases,
    }
    with open(OUT, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    print(f"wrote {len(cases)} cases to {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
