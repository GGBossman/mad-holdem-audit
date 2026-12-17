"""Hold both parsers to a document neither of them wrote (AUD3-F1 residual).

The conformance corpus is generated from `MockModel._fmt`: the runner's own rendering of the
provider shape. That pins `canon.parse_response` against `JudgeParse` and nothing against the live
provider. This test consumes `tests/fixtures/0g_document.json`, captured once by
`tools/capture_0g_document.py` from a real 0G enclave call, and asserts:

  1. the recorded hashes still hash to the recorded canonical bytes (the fixture is not stale
     against its own evidence);
  2. the runner's parser reads the real document;
  3. the DOCUMENT SHAPE the court depends on holds in real bytes: `content` is a JSON string whose
     `MOVE|k|s` line is terminated by the escaped `\\n` (two bytes), not a literal newline.

It skips when the fixture is absent, and says so — a skip is not a pass, and the register already
records the gap as open until this fixture exists.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "0g_document.json")


@pytest.fixture(scope="module")
def doc():
    if not os.path.exists(FIXTURE):
        pytest.skip("no captured 0G document: run tools/capture_0g_document.py --provider 0x...")
    return json.load(open(FIXTURE, encoding="utf-8"))


def test_the_recorded_hashes_match_the_recorded_bytes(doc):
    import hashlib
    assert hashlib.sha256(doc["request_canonical"].encode()).hexdigest() == doc["req_hash"]
    assert hashlib.sha256(doc["response_canonical"].encode()).hexdigest() == doc["resp_hash"]
    signed_req, signed_resp = doc["signed_text"].split(":")
    assert (doc["req_hash"], doc["resp_hash"]) == (signed_req, signed_resp), (
        "the captured bytes are not the bytes the enclave signed"
    )


def test_the_runner_reads_the_real_document(doc):
    """The runner must read the live document, or an honest turn could never be anchored."""
    body = doc["response_canonical"].encode()
    kind, size = canon.parse_response(body)
    # Named, not ranged: the fixture records what this call actually answered, so a parser that
    # silently changed which field it reads would still fall inside 0..4 and prove nothing.
    import json
    content = json.loads(body)["choices"][0]["message"]["content"]
    head = content.split("\n")[0]
    want_kind, want_size = int(head.split("|")[1]), int(head.split("|")[2]) if head.split("|")[2] != "F" else 15
    assert (kind, size) == (want_kind, want_size), (
        f"parsed {(kind, size)} but the real document says {head!r}"
    )
    assert content != head, "this capture must carry trailing prose, or it is not the F3 shape"


def test_the_court_can_locate_the_move_in_real_bytes(doc):
    """`JudgeParse.move` searches the document for its content needle and reads `MOVE|k|s`."""
    raw = doc["response_canonical"].encode()
    needle = b'"content":"'
    assert needle in raw, "the court's needle is absent from real 0G bytes"
    start = raw.index(needle) + len(needle)
    assert raw[start:start + 5] == b"MOVE|", f"content does not start with MOVE|: {raw[start:start + 20]!r}"
    # The line must end in the ESCAPED terminator (backslash + n), the byte sequence the court's
    # terminator test accepts; a literal newline would end the JSON string instead.
    rest = raw[start:]
    assert b"\\n" in rest, f"real document does not use the escaped terminator: {rest[:40]!r}"
    # And the terminator must come before the JSON string closes, or the content region is cut short.
    assert rest.index(b"\\n") < rest.index(b'"}'), "the move line runs past the content string"


def test_the_request_carries_the_strategy_only_after_the_dealer_message(doc):
    """envelope-v2's whole point, checked on live bytes: the FIRST `"content":"` is the dealer's.

    The court locates a player's cards by reading the first content region of the hashed request.
    That is only safe while the strategy sits in a later message. The mock lane renders that shape
    by construction; this proves the real request does too.
    """
    req = doc["request_canonical"]
    assert req.count('"content":"') == 2, "expected exactly two messages in the real request"
    first = req[req.index('"content":"') + len('"content":"'):]
    assert first.lstrip().startswith("You are playing"), (
        f"the first content region is not the dealer's: {first[:60]!r}"
    )
    assert doc["strategy"].split(".")[0][:40] not in first[:300], (
        "the committed strategy appears in the dealer's message"
    )
    assert req.count("CARDS ") == 1, "the CARDS marker must appear exactly once"


def test_the_court_finds_exactly_one_cards_line_ending_the_system_message(doc):
    """`ReceiptVerifier` requires one marker that ends the system message, not merely one present."""
    req = doc["request_canonical"]
    start = req.index("CARDS ")
    tail = req[start:]
    # The system message ends at the closing quote before the user message begins.
    end = tail.index('"}')
    line = tail[:end]
    assert "\\n" not in line, f"a second line follows the CARDS line: {line[:80]!r}"


def test_the_real_document_names_a_signer_the_registry_agrees_with(doc):
    assert doc.get("signer"), "the fixture must record the receipt signer"
    if doc.get("tee_signer"):
        assert doc["signer"].lower() == doc["tee_signer"].lower()
