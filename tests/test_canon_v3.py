"""The canon seam, canon-v4: the request is exactly the inference wire body.

Why this file exists
--------------------
v3 put the game facts the enclave must attest (seat, table, rnd, view_root, the committed prompt)
into the same document as the provider fields, on the theory that the enclave signs the body we
send. Measured against router-api.0g.ai: the broker drops every non-OpenAI key before the enclave
hashes and rewrites `reasoning_effort` opaquely, so a v3 body can never match the enclave's signed
`reqHash`.

v4's request is therefore the body the enclave actually sees — `model`, `messages`, `max_tokens`,
`temperature`, `top_p`, `stream` — and nothing else. The game facts move to `fields`, which the
bundle publishes and the chain anchors separately. `reqHash = sha256(request bytes)`.

The three facts that forced this (unchanged from v3):
1. The enclave signs `sha256(body) : sha256(response)`, EIP-191, over what it is *given*.
2. `PromptTable.act` anchors `reqHash`, and F3 recovers `TEE_SIGNER` from
   `"<reqHash>:<respHash>"` — so `reqHash` must be the enclave's own hash or every honest turn
   recovers a random address.
3. pp-verify re-renders `messages` from `public_state` plus the committed prompt, so the facts
   need not ride in the request to be checkable.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402

PS = {
    "ante": 0, "bb": 20, "board": [], "button": 1, "hand": 1, "level": 0, "pot": 30,
    "raise_count": 0, "street": "preflop", "street_contrib": [0] * 6, "to_call": 20,
    "seats": [{"can_raise": True, "chips": 2500, "contrib": 10, "folded": False, "seat": i,
               "state": "active", "street_contrib": 10} for i in range(6)],
}
PARAMS = {"max_tokens": 96, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}
TABLE = "0x" + "11" * 20


def build(**kw):
    args = dict(prompt="Play tight.", public_state=PS, seat=3, hole=(0, 1), model="glm-5.3-flash",
                params=PARAMS, seed=1, hand=1, turn=0, table=TABLE)
    args.update(kw)
    return canon.build_request(**args)


# ------------------------------------------------------------------ the body is the request


def test_the_request_starts_with_a_json_object():
    """No binary header. The enclave must be able to hash these exact bytes as the body."""
    req, _ = build()
    assert req.lstrip()[:1] == b"{", f"request starts with {req[:16]!r}, not a JSON object"


def test_the_request_is_exactly_the_six_wire_keys():
    req, _ = build()
    obj = json.loads(req.decode("utf-8"))
    assert set(obj) == set(canon.BODY_KEYS)
    assert set(obj) == {"model", "messages", "max_tokens", "temperature", "top_p", "stream"}


@pytest.mark.parametrize("key", [
    "canon", "envelope_version", "hand", "hole_cards", "params", "prompt", "public_state",
    "reasoning_effort", "rnd", "seat", "table", "turn", "turn_nonce", "view_root",
])
def test_no_game_fact_is_in_the_request(key):
    """The broker drops these, so a request that carries one can never reproduce the reqHash."""
    req, _ = build()
    assert key not in json.loads(req.decode("utf-8"))


def test_req_hash_is_sha256_of_the_whole_request():
    """The definition the enclave uses and the one F3 depends on."""
    req, fields = build()
    assert fields["req_hash"] == "0x" + hashlib.sha256(req).hexdigest()


def test_the_request_round_trips_through_the_strict_reader():
    req, fields = build()
    body = canon.parse_request(req)
    assert canon.canonical_json(body).encode("utf-8") == req
    assert fields["request"] == req
    assert fields["json"] == req.decode("utf-8")


# ------------------------------------------------------------------ nothing was lost


@pytest.mark.parametrize("key", [
    "canon", "hand", "hole_cards", "params", "prompt", "public_state", "rnd", "seat", "table",
    "turn", "turn_nonce", "view_root", "envelope_version", "psr", "rnd_bytes", "card_ids",
    "header", "json", "request", "req_hash",
])
def test_every_fact_the_bundle_needs_is_still_in_fields(key):
    _, fields = build()
    assert key in fields


def test_the_seat_and_cards_survive_in_the_fields():
    req, fields = build(seat=4, hole=(10, 23))
    # Not on the wire ...
    assert "seat" not in json.loads(req.decode("utf-8"))
    # ... but published for pp-verify to re-render the messages from.
    assert fields["seat"] == 4
    assert fields["hole_cards"] == [canon.card_to_str(10), canon.card_to_str(23)]
    assert fields["canon"] == canon.CANON_ID


def test_the_public_state_root_is_recomputed_from_the_published_state():
    _, fields = build()
    assert canon.public_state_root(fields["public_state"]) == fields["psr"]


def test_a_game_fact_in_the_body_is_rejected_by_parse_request():
    """A v3-style body must fail loudly, not be silently accepted with keys the broker drops."""
    req, _ = build()
    obj = json.loads(req.decode("utf-8"))
    obj["seat"] = 0
    bad = canon.canonical_json(obj).encode("utf-8")
    with pytest.raises(ValueError):
        canon.parse_request(bad)


def test_parse_request_rejects_the_old_header_form():
    """A v2 request must not be silently accepted as v4."""
    old = b"MH1|03|0001|" + b"0" * 64 + b"|" + b"0" * 64 + b"\n{}"
    with pytest.raises(ValueError):
        canon.parse_request(old)


# ------------------------------------------------------------------ determinism


def test_the_same_inputs_produce_byte_identical_requests():
    a, fa = build()
    b, fb = build()
    assert a == b
    assert fa["req_hash"] == fb["req_hash"]


def test_a_different_turn_changes_the_witnesses_but_not_the_request():
    """`turn` is not a wire field: it moves rnd/turn_nonce in the bundle, not the body hash."""
    a, fa = build(turn=0)
    b, fb = build(turn=1)
    assert a == b
    assert fa["req_hash"] == fb["req_hash"]
    assert fa["rnd"] != fb["rnd"]
    assert fa["turn_nonce"] != fb["turn_nonce"]
    # view_root commits to (seat, cards, psr); none of those depend on the turn.
    assert fa["view_root"] == fb["view_root"]


def test_the_request_has_no_trailing_newline():
    """A trailing byte would change the hash the enclave computes."""
    req, _ = build()
    assert not req.endswith(b"\n")


# ------------------------------------------------------------------ authority


@pytest.mark.parametrize("field,bad", [
    ("seat", 9),
    ("turn", -1),
    ("hole", (5, 5)),
])
def test_an_invalid_field_is_refused(field, bad):
    with pytest.raises((ValueError, TypeError)):
        build(**{field: bad})


def test_an_empty_model_is_refused():
    with pytest.raises(ValueError):
        build(model="")
