"""The wire body IS the anchored body (canon-v4), and there is nothing else in it.

canon-v3 removed the header so reqHash can be the enclave's own hash. v4 closes the remaining gap
measured against the broker: only OpenAI keys survive to the enclave, so the request may carry
exactly `model`, `messages`, `max_tokens`, `temperature`, `top_p`, `stream` — the body the provider
actually receives and hashes.

Why it is not enough to anchor the request and render separately
------------------------------------------------------------------
Before v3 the runner built a body (anchored, covering `prompt`) and then POSTed a different
object: a `messages` envelope constructed on the fly. `pp-verify`'s SILO check read the body's
`prompt`, so it passed while the model saw something else. The chain proved a prompt had been
*registered*, never that it had been *sent*.

So the body carries the provider fields itself, and the router receives those exact bytes. The
game facts — including `params`, the commitment `paramsHash` anchors — stay in `fields`, which the
bundle publishes. There is no second copy on the wire to disagree with them.

Number spelling matters: the broker re-marshals in Go, which prints an integral float as an
integer. `temperature`/`top_p` are therefore written as integers when integral (0, 1), and an
integral float spelled `.0` on the wire is rejected rather than silently re-hashed.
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
MSGS = [{"role": "system", "content": "You are a poker player."},
        {"role": "user", "content": "Decide."}]


def build(**kw):
    args = dict(prompt="Play tight.", public_state=PS, seat=3, hole=(0, 1), model="glm-5.3-flash",
                params=PARAMS, seed=1, hand=1, turn=0, table=TABLE, messages=MSGS)
    args.update(kw)
    return canon.build_request(**args)


def rewrite(mutate):
    """Build a body, mutate it, and re-serialise canonically — no other step."""
    req, _ = build()
    obj = json.loads(req)
    mutate(obj)
    return canon.canonical_json(obj).encode("utf-8")


# ------------------------------------------------------------------ the wire fields are present


def test_the_body_is_exactly_the_six_provider_keys():
    req, _ = build()
    obj = json.loads(req)
    assert set(obj) == {"model", "messages", "max_tokens", "temperature", "top_p", "stream"}
    assert obj["messages"] == MSGS
    assert obj["stream"] is False


def test_the_body_can_be_posted_verbatim():
    """No reshaping step between what we hash and what we send. That is the whole point."""
    req, fields = build()
    obj = json.loads(req)
    for key in ("model", "messages", "max_tokens", "temperature", "top_p", "stream"):
        assert key in obj, key
    assert fields["request"] == req
    assert canon.canonical_json(obj).encode("utf-8") == req


def test_the_wire_values_are_the_committed_params():
    req, fields = build()
    obj = json.loads(req)
    assert obj["max_tokens"] == fields["params"]["max_tokens"]
    assert obj["temperature"] == fields["params"]["temperature"]
    assert obj["top_p"] == fields["params"]["top_p"]
    # params stays a float-literal commitment in the bundle ...
    assert fields["params"] == PARAMS
    assert isinstance(fields["params"]["temperature"], float)
    # ... and is not duplicated onto the wire for the broker to drop.
    assert "params" not in obj


def test_an_integral_float_is_written_as_an_integer_on_the_wire():
    params = dict(PARAMS, temperature=1.0, top_p=1.0)
    req, fields = build(params=params)
    assert b'"temperature":1,' in req
    assert b'"top_p":1}' in req
    assert b"1.0" not in req
    body = canon.parse_request(req)
    assert body["temperature"] == 1 and isinstance(body["temperature"], int)
    assert body["top_p"] == 1 and isinstance(body["top_p"], int)
    # The commitment keeps its .0 so it remains a number-with-fraction.
    assert fields["params"]["temperature"] == 1.0
    assert isinstance(fields["params"]["temperature"], float)


def test_an_integral_float_spelled_with_a_dot_zero_is_refused():
    """Go would print 1, so 1.0 cannot be the bytes the enclave hashes."""
    bad = rewrite(lambda obj: obj.__setitem__("temperature", 1.0))
    assert b'"temperature":1.0' in bad
    with pytest.raises(ValueError, match="must be written as the integer"):
        canon.parse_request(bad)


def test_zero_is_written_as_zero_not_zero_point_zero():
    req, fields = build(params=dict(PARAMS, temperature=0.0))
    assert b'"temperature":0,' in req
    assert b'"temperature":0.0' not in req
    assert canon.parse_request(req)["temperature"] == 0
    assert fields["params"]["temperature"] == 0.0


def test_a_non_integral_float_keeps_its_decimal():
    req, _ = build()
    assert b'"temperature":0.7' in req
    assert b'"top_p":0.95' in req


@pytest.mark.parametrize("key,value", [("temperature", 3), ("top_p", 1.5)])
def test_a_probability_outside_its_range_is_refused(key, value):
    with pytest.raises(ValueError):
        canon.parse_request(rewrite(lambda obj: obj.__setitem__(key, value)))


def test_a_streaming_request_is_refused():
    """Streaming would mean the enclave signs one thing and we read another."""
    with pytest.raises(ValueError):
        canon.parse_request(rewrite(lambda obj: obj.__setitem__("stream", True)))


# ------------------------------------------------------------------ the envelope is anchored


def test_the_messages_are_covered_by_req_hash():
    """Change one character of the rendered prompt and the anchored hash moves."""
    a, _ = build()
    b, _ = build(messages=[MSGS[0], {"role": "user", "content": "Decide!"}])
    assert a != b
    assert hashlib.sha256(a).digest() != hashlib.sha256(b).digest()


def test_messages_may_not_be_empty():
    with pytest.raises(ValueError):
        build(messages=[])


def test_a_message_needs_a_known_role_and_text():
    for bad in ([{"role": "tool", "content": "x"}], [{"role": "user"}],
                [{"role": "user", "content": 5}], ["not an object"],
                [{"role": "user", "content": "x", "name": "n"}]):
        with pytest.raises((ValueError, TypeError)):
            build(messages=bad)


def test_envelope_version_is_a_bundle_fact_not_a_wire_key():
    req, fields = build(envelope_version="envelope-v1")
    assert "envelope_version" not in json.loads(req)
    assert fields["envelope_version"] == "envelope-v1"
    with pytest.raises(ValueError, match="unknown key"):
        canon.parse_request(rewrite(lambda obj: obj.__setitem__("envelope_version", "env")))


# ------------------------------------------------------------------ nothing regressed


def test_req_hash_still_covers_the_whole_body():
    req, fields = build()
    assert fields["req_hash"] == "0x" + hashlib.sha256(req).hexdigest()


def test_a_v3_body_carrying_game_facts_is_refused():
    """A v3 request from before this change must fail, not be silently accepted."""
    def add_facts(obj):
        obj.update({"canon": "mad-holdem/canon/v3", "seat": 3, "params": PARAMS})
    with pytest.raises(ValueError, match="unknown key"):
        canon.parse_request(rewrite(add_facts))


def test_a_body_missing_a_provider_field_is_refused():
    for key in ("model", "messages", "max_tokens", "temperature", "top_p", "stream"):
        with pytest.raises(ValueError, match="missing key"):
            canon.parse_request(rewrite(lambda obj, k=key: obj.pop(k)))
