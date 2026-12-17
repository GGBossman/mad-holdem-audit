#!/usr/bin/env python3
"""AUD-5 F6 — an honest prompt the renderer normalised must not read as FRAUD.

envelope/2 does not paste the committed strategy into the user message byte for byte. It first
normalises it (`prompt_template._clean`): NFC, CRLF/CR -> LF, every line's whitespace runs
collapsed to one space, blank lines dropped. The chain, though, commits the RAW strategy:
promptHash is keccak256/sha256 over the committed UTF-8 bytes and promptLen is its length in
code points. A turn is honest when the published prompt hashes and measures to that commitment
AND its normalised form is the text the model read.

pp-verify used to require `raw_prompt in joined_messages`, so an honest prompt carrying a double
space, a CRLF or a decomposed accent was accused of F-STRATEGY ("registered but never played").
These tests run the real executable over a game whose six prompts are all honest and all
normalise to something other than their raw bytes:

  * the honest game verifies (the regression, red before the fix);
  * a body that genuinely omits the strategy still fails SILO (polarity: the check is not
    vacuous after the fix);
  * the prompt hash and length are still checked against the RAW bytes (a "fix" that digested
    the cleaned text would wrongly pass a prompt altered only by whitespace);
  * pp-verify's own copy of the cleaning rule equals `prompt_template._clean` on tricky strings
    (the pin: two implementations, ADR-0002, kept in step by a test rather than an import).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

import prompt_template as pt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PP = os.path.join(ROOT, "pp-verify")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import gen_verify_fixture as G  # noqa: E402  (the spec implementation the fixture is built from)

# Every prompt is honest and every one of them normalises to different text, so a raw-substring
# check must fail on all six. Between them they cover: a double space, CRLF, tabs, a blank-line
# run, leading/trailing spaces on a line, a trailing-space line end, a no-break space and a
# decomposed accent (NFC composes it).
TRICKY_PROMPTS = [
    "You are seat 0.  Bet big on dry boards.\r\nCheck back when the turn pairs the board."
    "\r\n\r\nRespect a check-raise.",
    "You are seat 1.\tOpen wide  in position.\r\n\tC-bet small,   fold to heat.   ",
    "  You are seat 2.\r\n  Trap with   monsters,\r\n\r\n\r\ncheck back marginal hands.  ",
    "You are seat 3. Cafe\u0301 style: a patient  nit.\r\nOnly premium holdings.",
    "You are seat 4. Loose\u00a0aggressive.\r\nThree-bet  light.",
    "You are seat 5.\r\n\r\nBalanced.\tMixes  checks and bets.\r\n",
]


def load_verifier():
    """Import pp-verify itself, for the pieces a subprocess cannot show you."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("pp_verify_module", PP)
    spec = importlib.util.spec_from_loader("pp_verify_module", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def game_with(prompts):
    """A clean game whose six committed strategies are `prompts`, hashes over the raw bytes."""
    original = list(G.PROMPTS)
    try:
        G.PROMPTS[:] = prompts
        return G.build_game()
    finally:
        G.PROMPTS[:] = original


def verify(game):
    handle, path = tempfile.mkstemp(prefix="pp-verify-clean-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(G.dumps(game))
        return subprocess.run([sys.executable, PP, "--fixture", path, "--json"],
                              capture_output=True, text=True)
    finally:
        os.unlink(path)


def failures(payload, code):
    for check in payload["checks"]:
        if check["code"] == code:
            return check["failures"]
    raise AssertionError(f"no {code} entry in the report")


def test_the_fixture_really_exercises_the_bug():
    """Precondition: every prompt is published raw, absent raw from the body, present cleaned."""
    game = game_with(TRICKY_PROMPTS)
    exercised = 0
    for hand in game["hands"]:
        for receipt in hand["receipts"]:
            raw = receipt["prompt"]
            cleaned = pt._clean(raw)
            assert cleaned != raw, "a prompt that needs no cleaning cannot show this bug"
            body = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
            joined = "\n".join(message["content"] for message in body["messages"])
            assert raw not in joined, "the renderer must not paste the raw prompt"
            assert cleaned in joined, "the cleaned prompt is what the model reads"
            exercised += 1
    assert exercised == 12


def test_honest_prompt_with_normalised_whitespace_verifies():
    """AUD-5 F6: the false FRAUD. Honest commitment, honest body, no cheating anywhere."""
    result = verify(game_with(TRICKY_PROMPTS))
    payload = json.loads(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload["verdict"] == "VERIFIED"
    assert payload["failed_codes"] == []
    assert payload["summary"] == {"checks": 12, "failed": 0, "skipped": 0}


def test_prompt_genuinely_absent_from_the_messages_still_fails():
    """Polarity control: after the fix, a strategy the model never read is still F-STRATEGY."""
    game = game_with(TRICKY_PROMPTS)
    receipt = game["hands"][0]["receipts"][3]
    body = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
    cleaned = pt._clean(receipt["prompt"])
    replaced = 0
    for message in body["messages"]:
        if cleaned in message["content"]:
            message["content"] = message["content"].replace(cleaned, "Play hard.")
            replaced += 1
    assert replaced == 1, "precondition: the strategy appears in exactly one message"
    receipt["body_hex"] = "0x" + G.cjson(body).encode().hex()
    G.recompute(game, rewrite_recorded=True)

    result = verify(game)
    payload = json.loads(result.stdout)
    assert result.returncode == 1, result.stdout + result.stderr
    assert payload["failed_codes"] == ["SILO"]
    said = " ".join(failures(payload, "SILO"))
    assert "never played" in said, said
    assert "NOT in the messages" in said, said


def test_digest_and_length_stay_on_the_raw_prompt():
    """Whitespace-only change to the published prompt: the commitment must still reject it.

    The cleaned text is identical to the honest one, so only a check that hashes the RAW bytes
    can catch this. A "fix" that digested the normalised string would pass it, which is why the
    digest and length checks are pinned here and not just in the code.
    """
    game = game_with(TRICKY_PROMPTS)
    receipt = game["hands"][0]["receipts"][2]
    receipt["prompt"] = " " + receipt["prompt"]  # same cleaned text, different raw bytes

    result = verify(game)
    payload = json.loads(result.stdout)
    assert result.returncode == 1, result.stdout + result.stderr
    assert payload["failed_codes"] == ["SILO"]
    said = " ".join(failures(payload, "SILO"))
    assert "not the prompt" in said, said


def test_pp_verify_does_not_import_the_renderer():
    """ADR-0002: pp-verify re-implements the rule; the test is what keeps the copies equal."""
    with open(PP, encoding="utf-8") as handle:
        source = handle.read()
    for banned in ("import prompt_template", "from prompt_template",
                   "import runner", "from runner", "import canon", "from canon"):
        assert banned not in source, f"pp-verify must not contain {banned!r}"


# The pin corpus: every whitespace/Unicode shape the renderer's rule touches, plus ordinary
# text that must survive untouched.
CLEAN_CASES = [
    "",
    "plain words",
    "double  space",
    "  leading and trailing  ",
    "crlf\r\nline\r\nend",
    "bare\rcarriage\rreturn",
    "tab\tseparated\twords",
    "blank\n\nlines\n\n\nhere",
    "  \n  \n",
    "line one  \n   line two",
    "trailing spaces   \nnext",
    "mixed\r\n\r\n doubles   and\t tabs ",
    "e\u0301 decomposed accent",
    "Cafe\u0301  au  lait",
    "no\u00a0break space",
    "\u3000ideographic\u3000space\u3000",
    "vertical\vtab\fand formfeed",
    "emoji 😀  double space",
    "nul\x00byte  pair",
    "single\nnewline",
    "ends with newline\n",
    "ß ﬁ  ligatures stay",
    "\r\n",
    "MOVE|1|F\none short sentence.",
]


def test_pp_verify_clean_equals_the_renderer_on_tricky_strings():
    verifier = load_verifier()
    assert len(CLEAN_CASES) >= 20
    for text in CLEAN_CASES:
        assert verifier.clean_prompt(text) == pt._clean(text), repr(text)
