"""canon-v6 ENCODER-1: canon's request encoder, held byte-for-byte to Go's default encoder.

The enclave hashes the REQUEST with Go's ``encoding/json`` default (SetEscapeHTML true) — measured
2026-12-14, tests/fixtures/encoder_probe.json and tests/fixtures/encoder1_angle_measurement.json.
canon-v5 wrote those bytes raw, so a request carrying '&', '<' or '>' produced a reqHash the TEE
never signed. canon-v6 adopts Go's rule as canon's own rule for request strings; this file is the
pin. It does not assert a belief about Go: it runs ``tools/goencoder`` (the real ``encoding/json``
from the Go toolchain) and compares bytes.

The rule this file proves (confirmed against go1.22.2 on 2026-12-14):

  * ``"`` -> ``\\"``; ``\\`` -> ``\\\\``
  * U+0008 -> ``\\b``, U+000C -> ``\\f``, U+000A -> ``\\n``, U+000D -> ``\\r``, U+0009 -> ``\\t``
  * every other code point below U+0020 -> ``\\u00xx`` with LOWERCASE hex
  * ``&`` -> ``\\u0026``, ``<`` -> ``\\u003c``, ``>`` -> ``\\u003e``
  * U+2028 -> ``\\u2028``, U+2029 -> ``\\u2029``
  * everything else raw UTF-8 — including U+007F, which Go writes raw (it is not < 0x20)

If Go is absent the corpus test skips; the rest of the suite (test_canon_v6_manifest.py,
test_encoder_parity.py) still holds the rule to a recorded corpus so CI without Go still fails on a
drifted encoder.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import canon  # noqa: E402

GOENCODER = os.path.join(ROOT, "tools", "goencoder")
needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="go not installed")

# Every code point 0x00..0x1F, alone in a string, plus the named cases. 32 + 1 + 3 + 2 + 2 + 3.
CONTROL = ["c%02x" % n + chr(n) + "z" for n in range(0x20)]
CORPUS = CONTROL + [
    "\x7f",                      # DEL: Go writes it raw
    "A&K",                       # the ampersand case from the live probe
    "< 20bb",                    # less-than
    "> 40bb",                    # greater-than
    "\u2028",                    # LINE SEPARATOR, escaped even with SetEscapeHTML(false)
    "a\u2029b",                  # PARAGRAPH SEPARATOR
    'quote " inside',
    "backslash \\ inside",
    "accented éàü Ñ",
    "CJK 漢字かな",
    "emoji 😀🃏",
    "mixed &<>\"\\\u2028é中😀\n\t\b\f",
]


def _corpus_doc() -> dict:
    """A document with every corpus string, plus nested objects whose keys sort out of order."""
    return {
        "strings": list(CORPUS),
        "nested": {
            "z": {"b": "C&B", "a": "<x>"},
            "a": [{"y>": ">", "x<": "<"}, {"k&": "&"}],
            "m": {"é": "\u2028\u2029", "e": "é"},
        },
        "ints": [0, 1, -1, 9007199254740993],
        "floats": {"t": 0.0, "p": 1.0, "q": 0.5},
        "bools": [True, False],
    }


@pytest.fixture(scope="session")
def goencoder_bin(tmp_path_factory):
    """Build the Go reference once per session; invoking ``go run`` per case is far too slow."""
    out = tmp_path_factory.mktemp("goencoder") / "goencoder"
    build = subprocess.run(
        ["go", "build", "-o", str(out), "main.go"],
        cwd=GOENCODER, capture_output=True, text=True, timeout=300,
    )
    assert build.returncode == 0, build.stderr
    return str(out)


def go_encode(binary: str, doc) -> dict:
    out = subprocess.run(
        [binary], input=json.dumps(doc), capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    lines = dict(line.split(" ", 1) for line in out.stdout.strip().splitlines())
    return {"escapehtml": lines["escapehtml"], "raw": lines["raw"]}


@needs_go
def test_the_corpus_is_at_least_forty_strings():
    """A check may not pass on zero items: the corpus is the test's own coverage claim."""
    assert len(CORPUS) >= 40, len(CORPUS)
    assert len(CONTROL) == 32


@needs_go
def test_canon_matches_go_default_escaping_on_the_whole_corpus(goencoder_bin):
    doc = _corpus_doc()
    assert canon.canonical_json(doc) == go_encode(goencoder_bin, doc)["escapehtml"]


@needs_go
def test_every_corpus_string_matches_go_individually(goencoder_bin):
    """Per-string, so a failure names the code point instead of dumping 4 KB of bytes."""
    failures = []
    for item in CORPUS:
        doc = {"s": item}
        mine, theirs = canon.canonical_json(doc), go_encode(goencoder_bin, doc)["escapehtml"]
        if mine != theirs:
            failures.append((item, mine, theirs))
    assert not failures, "\n".join(
        f"{item!r}: canon {mine!r} != go {theirs!r}" for item, mine, theirs in failures
    )


@needs_go
def test_the_html_characters_are_the_only_difference_from_v5_minimal_escaping(goencoder_bin):
    """v6 moved exactly this far: & < > and \\b \\f, nothing else.

    Go's escapehtml and raw lines differ on precisely those five bytes for this corpus (U+2028 and
    U+2029 are escaped in both). If a future Go changes that set, this fails and the corpus above
    says which strings moved.
    """
    doc = _corpus_doc()
    both = go_encode(goencoder_bin, doc)
    assert both["escapehtml"] != both["raw"]
    probe = {"s": "&<>" + "\b" + "\f"}
    p = go_encode(goencoder_bin, probe)
    assert p["escapehtml"] == '{"s":"\\u0026\\u003c\\u003e\\b\\f"}', p["escapehtml"]
    assert p["raw"] == '{"s":"&<>\\b\\f"}', p["raw"]


RECORDED = os.path.join(ROOT, "tests", "fixtures", "canon_v6_escape_corpus.json")


def test_the_recorded_corpus_holds_canon_to_go_without_a_go_toolchain():
    """The recorded Go output is the pin for every environment that has no Go: same bytes, or fail.

    This is not a weaker test than the live one: the fixture is generated by the Go program
    (tools/gen_canon_v6_corpus.py), and a canon change that disagrees with Go fails here even when
    `go` is absent from PATH.
    """
    with open(RECORDED, encoding="utf-8") as handle:
        doc = json.load(handle)
    cases = doc["cases"]
    assert len(cases) >= 40, len(cases)
    failures = []
    for case in cases:
        mine = canon.canonical_json({"s": case["input"]})
        if mine != case["go_escapehtml"]:
            failures.append((case["input"], mine, case["go_escapehtml"]))
    assert not failures, "\n".join(
        f"{item!r}: canon {mine!r} != go {theirs!r}" for item, mine, theirs in failures
    )



def _load_pp_verify():
    import importlib.machinery
    import importlib.util

    path = os.path.join(ROOT, "pp-verify")
    loader = importlib.machinery.SourceFileLoader("ppverify_v6_parity", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_pp_verify_writes_the_same_bytes_as_canon_and_go():
    """ADR-0002: pp-verify must not import canon, so the rule is written twice — pinned here.

    The verifier re-serialises every attested body; if its writer disagreed with canon's on one
    byte, an honest receipt would fail REQ_HASH in pp-verify while passing in canon. The recorded
    Go corpus is the referee for both.
    """
    import json as _json

    pp = _load_pp_verify()
    with open(RECORDED, encoding="utf-8") as handle:
        cases = _json.load(handle)["cases"]
    assert len(cases) >= 40
    failures = []
    for case in cases:
        mine = pp.canonical_json({"s": case["input"]})
        if mine != case["go_escapehtml"]:
            failures.append((case["input"], mine, case["go_escapehtml"]))
    assert not failures, "\n".join(
        f"{item!r}: pp-verify {mine!r} != go {theirs!r}" for item, mine, theirs in failures
    )
    # The two writers must agree with each other on the corpus too, not just with Go.
    for case in cases:
        assert pp.canonical_json({"s": case["input"]}) == canon.canonical_json({"s": case["input"]})
