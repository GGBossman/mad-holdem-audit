"""The court's grammar and the runner's grammar must agree, or the bond is a lottery.

AUD3-F1 made an unreadable-but-anchored response a violation. That is only safe while the two
independent parsers agree about what "readable" means:

  * the runner decides whether to ANCHOR a reply   (canon.parse_response, used by runner.py)
  * the court decides whether the anchored reply is punishable   (ReceiptVerifier, Solidity)

If the runner accepts a shape the court rejects, an honest operator loses a bond over a format it
had no way to know was unacceptable. The two cannot share code (ADR-0002; Solidity cannot import
Python), so both are held to one corpus, the way test_cards_spelling.py pins four card spellings.

WHAT THE CORPUS IS, AND IS NOT. It is every legal (kind, size) move rendered by
`MockModel._fmt`, which builds the provider's response-document shape (sorted keys, compact
separators, the newline escaped inside the JSON string). It is NOT a capture of a live 0G
response: none is committed to this repo. So this pin proves the court reads everything the
runner can accept from the mock lane. It cannot prove the live provider's bytes match that shape.
Closing that gap needs one real document captured into tests/fixtures/.

The Solidity side, tests/contracts/CourtConformance.t.sol, is GENERATED from the same function by
tools/gen_court_corpus.py; test_the_solidity_corpus_is_current fails if it drifts.
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for extra in (ROOT, os.path.join(ROOT, "tools")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import canon  # noqa: E402
import gen_court_corpus as gen  # noqa: E402


def test_the_corpus_has_one_body_per_legal_move():
    """A pin over a short list passes for the wrong reason. Name the count: 3 + 2*4 = 11."""
    bodies = [body for _, body, _, _ in gen.corpus()]
    assert len(bodies) == 11
    assert len(set(bodies)) == 11, "two moves rendered to the same bytes"


def test_the_runner_reads_every_legal_move_back_to_itself():
    bad = []
    for label, body, kind, size in gen.corpus():
        try:
            got = canon.parse_response(body)
        except ValueError as exc:
            bad.append((label, str(exc)[:80]))
            continue
        if got != (kind, size):
            bad.append((label, f"parsed {got}"))
    assert not bad, f"the runner cannot read its own moves: {bad}"


def test_the_corpus_uses_the_escaped_terminator():
    """A court accepting only a literal `0a` refuses every one of these (C-01, one byte in).

    The newline inside the JSON string is the two bytes backslash-n. Asserting it keeps the corpus
    from quietly turning into literal newlines if the generator is ever "simplified".
    """
    for label, body, _, _ in gen.corpus():
        assert b"\\n" in body and b"MOVE|" in body, label
        assert b"\n" not in body, f"{label}: a literal newline would defeat the point"


def test_every_body_the_last_e2e_anchored_is_readable():
    """Smoke check on whatever the last e2e produced; skips when no run has happened.

    e2e/artifacts is gitignored, so this is NOT a pinned corpus and asserts no count. It does not
    compare against the recorded move either: a run that plants an F4 fraud anchors a recorded
    move that differs from the body on purpose.
    """
    paths = sorted(glob.glob(os.path.join(ROOT, "e2e", "artifacts", "hand-*.bundle.json")))
    if not paths:
        pytest.skip("no e2e artifacts on disk; run e2e/run_e2e.py to produce them")
    unreadable, seen = [], 0
    for path in paths:
        for entry in json.load(open(path))["entries"]:
            raw = entry.get("response")
            if raw in (None, "", "0x"):
                continue
            seen += 1
            try:
                canon.parse_response(bytes.fromhex(raw[2:]))
            except ValueError as exc:
                unreadable.append((os.path.basename(path), entry["turn"], str(exc)[:60]))
    assert seen > 0, "artifacts exist but carry no responses"
    assert not unreadable, f"{len(unreadable)} anchored responses are unreadable: {unreadable[:3]}"


def test_the_solidity_corpus_is_current():
    """tests/contracts/CourtConformance.t.sol is generated; a stale copy would pin the wrong bytes."""
    out = subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "gen_court_corpus.py"), "--check"],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stdout + out.stderr
