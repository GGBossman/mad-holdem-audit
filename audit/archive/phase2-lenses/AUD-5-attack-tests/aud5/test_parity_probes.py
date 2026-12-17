#!/usr/bin/env python3
"""AUD-5 — chain-to-off-chain parity probes for pp-verify, on real bundle bytes.

Every case starts from e2e/artifacts/hand-01.bundle.json: a real hand whose bodies, responses and
signatures a live TEE produced (e2e/last_run.json binds the seed/model/params they were produced
under). The per-hand root, leaf and hashes are recomputed around each change, so a failing check is
the named check and not an unrelated hash mismatch.

Reading the results:
  * `test_` cases are properties the product claims. They PASS on this tree.
  * `test_BUG_` cases assert the same kind of property for a value that is currently NOT checked.
    They FAIL on this tree, and the failure is the finding. Polarity is deliberate: no test passes
    because a bug exists.

Run: .venv/bin/python -m pytest test/attack/aud5 -q
"""
from __future__ import annotations

import copy
import glob
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import canon as S  # noqa: E402
import fixture_from_real as F  # noqa: E402
import gen_verify_fixture as G  # noqa: E402

PP = os.path.join(ROOT, "pp-verify")


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------

def verdict(record: dict) -> dict:
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".json", dir="/tmp")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        proc = subprocess.run([PP, "--fixture", path, "--json"], capture_output=True, text=True)
        payload = json.loads(proc.stdout)
        payload["_exit"] = proc.returncode
        return payload
    finally:
        os.unlink(path)


def failing(record: dict) -> list:
    payload = verdict(record)
    return [c["code"] for c in payload["checks"] if c["status"] == "FAIL"]


def counts(record: dict) -> dict:
    return {c["code"]: c["checked"] for c in verdict(record)["checks"]}


def rebuild(record: dict) -> dict:
    """Recompute req/resp hashes, leaves and the hand root around changed bytes."""
    record = copy.deepcopy(record)
    chain = b"\x00" * 32
    for hand in record["hands"]:
        chain = b"\x00" * 32
        for receipt in sorted(hand["receipts"], key=lambda r: r["turn"]):
            body = bytes.fromhex(receipt["body_hex"][2:])
            response = bytes.fromhex(receipt["response_hex"][2:])
            receipt["req_hash"] = "0x" + F.PP.sha256(body).hex()
            receipt["resp_hash"] = "0x" + F.PP.sha256(response).hex()
            sig = bytes.fromhex(receipt["sig"][2:])
            receipt["leaf"] = "0x" + F.PP.leaf_for(
                F.PP.sha256(body), F.PP.sha256(response),
                bytes.fromhex(record["chain"]["model_id"][2:]),
                bytes.fromhex(record["chain"]["params_hash"][2:]),
                receipt["turn"], receipt["seat"], receipt["kind"], receipt["size"],
                F.PP.keccak256(sig)).hex()
            chain = F.PP.chain_step(chain, bytes.fromhex(receipt["leaf"][2:]))
        hand["chain"] = "0x" + chain.hex()
    return record


def edit(record: dict, turn: int, mutate, *, keep_signer: bool = False) -> dict:
    record = copy.deepcopy(record)
    for receipt in record["hands"][0]["receipts"]:
        if receipt["turn"] == turn:
            obj = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
            mutate(obj["messages"])
            receipt["body_hex"] = "0x" + S.canonical_json(obj).encode().hex()
    if not keep_signer:
        record["chain"].pop("tee_signer", None)
    return rebuild(record)


@pytest.fixture(scope="module")
def hand1() -> dict:
    return F.build(1)


# ---------------------------------------------------------------------------------------------
# the honest baseline
# ---------------------------------------------------------------------------------------------

def test_clean_real_hand_verifies(hand1):
    payload = verdict(hand1)
    assert payload["verdict"] == "VERIFIED", payload.get("failed_codes")
    assert payload["summary"]["failed"] == 0
    got = counts(hand1)
    # Every named check examined a non-zero item on this one real hand.
    assert got["CHAIN"] == 1 and got["STATE"] == 5 and got["SILO"] == 5
    assert got["SIGNER"] == 5 and got["MODEL"] == 5 and got["DECK"] >= 12


def test_real_45_hand_cards_and_board_parity():
    """434 real bodies: the line is in the system message, last, and equals the seed's hole cards
    — except the one body the e2e planted as an F2 fraud (hand 7 turn 1)."""
    run = json.load(open(os.path.join(os.path.dirname(F.ART), "last_run.json")))
    seed = int(run["seed"], 16)
    bodies = in_system = last_line = matches = boards_ok = hands = 0
    mismatches = []
    for path in sorted(glob.glob(os.path.join(F.ART, "hand-*.bundle.json"))):
        bundle = json.load(open(path))
        hand = bundle["hand"]
        hands += 1
        deck = F.PP.deck_for(seed, hand)
        last_ps = None
        for entry in sorted(bundle["entries"], key=lambda e: e["turn"]):
            last_ps = entry.get("public_state") or last_ps
            if not entry.get("body"):
                continue
            bodies += 1
            obj = json.loads(bytes.fromhex(entry["body"][2:]).decode())
            system = obj["messages"][0]["content"]
            whole = "\n".join(m["content"] for m in obj["messages"])
            if "CARDS " in system:
                in_system += 1
                if system.rsplit("\n", 1)[-1].startswith("CARDS "):
                    last_line += 1
            line = F.PP.parse_cards_line(whole, "scan")
            own = F.PP.hole_for(deck, entry["seat"])
            if line == own:
                matches += 1
            else:
                mismatches.append((hand, entry["turn"]))
        published = [F.PP.card_index(c) for c in (last_ps or {}).get("board", [])]
        boards_ok += published == F.PP.board_for(deck)[:len(published)]
    assert (hands, bodies) == (45, 434)
    assert in_system == last_line == 434
    assert matches == 433
    assert mismatches == [(7, 1)], "the only mismatch must be the e2e's planted F2 body"
    assert boards_ok == 45


# ---------------------------------------------------------------------------------------------
# controls inside SILO: the cards line IS compared to the deck pp-verify recomputes
# ---------------------------------------------------------------------------------------------

def test_a_wrong_cards_line_is_caught(hand1):
    foreign = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 0)
    lie = f"CARDS {F.PP.card_tag(foreign[0])} {F.PP.card_tag(foreign[1])}"

    def swap(msgs):
        system = msgs[0]["content"]
        honest = [ln for ln in system.split("\n") if ln.startswith("CARDS ")][0]
        msgs[0]["content"] = system.replace(honest, lie)

    assert "SILO" in failing(edit(hand1, 1, swap))


def test_a_missing_cards_line_is_caught(hand1):
    def drop(msgs):
        msgs[0]["content"] = "\n".join(
            ln for ln in msgs[0]["content"].split("\n") if not ln.startswith("CARDS "))

    assert "SILO" in failing(edit(hand1, 1, drop))


# ---------------------------------------------------------------------------------------------
# other named checks, one fault each
# ---------------------------------------------------------------------------------------------

def test_impostor_signature_is_caught(hand1):
    forged = copy.deepcopy(hand1)
    for receipt in forged["hands"][0]["receipts"]:
        digest = F.PP.signer_digest(bytes.fromhex(receipt["req_hash"][2:]),
                                    bytes.fromhex(receipt["resp_hash"][2:]))
        receipt["sig"] = "0x" + bytes(G.IMPOSTOR.unsafe_sign_hash(digest).signature).hex()
    forged = rebuild(forged)
    assert "SIGNER" in failing(forged)


def test_a_wrong_model_is_caught(hand1):
    def lie(msgs):
        pass

    record = copy.deepcopy(hand1)
    receipt = record["hands"][0]["receipts"][1]
    obj = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
    obj["model"] = "cheap/other-model-v0"
    receipt["body_hex"] = "0x" + S.canonical_json(obj).encode().hex()
    record["chain"].pop("tee_signer", None)
    assert "MODEL" in failing(rebuild(record))


def test_move_that_disagrees_with_the_record_is_caught(hand1):
    record = copy.deepcopy(hand1)
    receipt = record["hands"][0]["receipts"][0]
    obj = json.loads(bytes.fromhex(receipt["response_hex"][2:]).decode())
    content = obj["choices"][0]["message"]["content"]
    obj["choices"][0]["message"]["content"] = ("MOVE|1|F\n" + content.split("\n", 1)[1])
    # The provider document carries nulls, which the request canonicaliser refuses; use the
    # provider's own compact serialisation (the same one gen_verify_fixture.build_response uses).
    receipt["response_hex"] = "0x" + json.dumps(
        obj, sort_keys=True, separators=(",", ":")).encode().hex()
    record["chain"].pop("tee_signer", None)
    assert "MOVE" in failing(rebuild(record))


def test_a_broken_anchored_root_is_caught(hand1):
    record = copy.deepcopy(hand1)
    raw = bytearray(bytes.fromhex(record["hands"][0]["chain"][2:]))
    raw[-1] ^= 0x80
    record["hands"][0]["chain"] = "0x" + raw.hex()
    assert "CHAIN" in failing(record)


def test_a_missing_bundle_entry_is_caught(hand1):
    record = copy.deepcopy(hand1)
    record["hands"][0]["receipts"] = record["hands"][0]["receipts"][1:]
    assert "CHAIN" in failing(record)


STATE_LIES = {
    "pot": lambda ps: ps.update(pot=ps["pot"] + 500),
    "to_call": lambda ps: ps.update(to_call=ps["to_call"] + 20),
    "raise_count": lambda ps: ps.update(raise_count=ps["raise_count"] + 1),
    "bb": lambda ps: ps.update(bb=ps["bb"] + 5),
    "ante": lambda ps: ps.update(ante=ps["ante"] + 1),
    "level": lambda ps: ps.update(level=ps["level"] + 1),
    "street": lambda ps: ps.update(street="river"),
    "street_contrib": lambda ps: ps.update(street_contrib=[v + 5 for v in ps["street_contrib"]]),
    "chips": lambda ps: ps["seats"][2].update(chips=ps["seats"][2]["chips"] - 60),
    "contrib": lambda ps: ps["seats"][2].update(contrib=ps["seats"][2]["contrib"] + 60),
    "folded": lambda ps: ps["seats"][2].update(folded=True, state="folded"),
    "can_raise": lambda ps: ps["seats"][2].update(can_raise=False),
}


@pytest.mark.parametrize("field", sorted(STATE_LIES))
def test_one_corrupted_state_field_fires_state(hand1, field):
    record = copy.deepcopy(hand1)
    STATE_LIES[field](record["hands"][0]["receipts"][1]["public_state"])
    assert "STATE" in failing(record), f"{field} corruption was not caught by STATE"


# ---------------------------------------------------------------------------------------------
# findings: values the verifier does not check
# ---------------------------------------------------------------------------------------------

def test_BUG_cards_line_outside_the_system_message_is_accepted(hand1):
    """canon-v5 §1/§3: the line lives in the system message. A body that carries it only in the
    user message (where the player's strategy goes) is not a conforming request, yet SILO passes:
    `parse_cards_line` searches the system and user contents joined by newlines."""
    def move(msgs):
        system, user = msgs[0]["content"], msgs[1]["content"]
        line = [ln for ln in system.split("\n") if ln.startswith("CARDS ")][0]
        msgs[0]["content"] = system.replace("\n\n" + line, "")
        msgs[1]["content"] = user + "\n" + line

    assert "SILO" in failing(edit(hand1, 1, move)), (
        "canon-v5 puts the line in the system message; a body that carries it only in the user "
        "message must not pass SILO")


def test_BUG_messages_shape_is_not_enforced(hand1):
    """canon-v5 rule 2: `messages` is exactly two entries, `{"content","role"}`, system first — the
    property that makes the FIRST `"content":"` dealer-composed. Neither pp-verify nor the court
    checks roles or order (pp-verify defines MESSAGE_ROLES and never reads it), so a body whose
    first message is the player's (carrying the true cards line) and whose second is the system
    message naming another seat's cards verifies."""
    other = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 0)
    own = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 1)

    def swap(msgs):
        system, user = msgs[0], msgs[1]
        user["content"] += f"\nCARDS {F.PP.card_tag(own[0])} {F.PP.card_tag(own[1])}"
        system["content"] = (f"You hold {F.PP.spoken_card(other[0])} and "
                             f"{F.PP.spoken_card(other[1])}.\nHOW TO REPLY\nTwo lines.")
        msgs[:] = [user, system]

    assert "SILO" in failing(edit(hand1, 1, swap)), (
        "a body whose first content is the player's must not be read as the system message")


def test_a_corrupted_dealt_board_is_caught(hand1):
    record = copy.deepcopy(hand1)
    record["hands"][0]["board"] = list(reversed(record["hands"][0]["board"]))
    assert "DECK" in failing(record)


def test_BUG_a_second_cards_line_is_ignored(hand1):
    """canon-v5 §1: the line is the LAST line of the system message. A later line that names another
    seat's cards is what a model reads last; pp-verify reads the first and passes."""
    foreign = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 0)

    def append(msgs):
        msgs[0]["content"] += (f"\nCARDS {F.PP.card_tag(foreign[0])} "
                              f"{F.PP.card_tag(foreign[1])}")

    assert "SILO" in failing(edit(hand1, 1, append)), (
        "the last cards statement the model read must decide the view (canon-v5 rule 1)")


def test_BUG_other_seats_cards_in_the_system_message_are_accepted(hand1):
    """F2's definition is 'the model was shown another seat's cards'. The old MH1 header carried
    exactly two cards, so 'nothing else of the seat's is in the view' was structural. Under
    canon-v5 SILO only checks that the seat's own cards APPEAR; it never checks that no other
    seat's cards appear."""
    other = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 3)

    def leak(msgs):
        msgs[0]["content"] += (f"\nSeat 3 is holding {F.PP.spoken_card(other[0])} and "
                               f"{F.PP.spoken_card(other[1])}.")

    assert "SILO" in failing(edit(hand1, 1, leak)), (
        "a view that shows another seat's cards is the F2 fraud and must not pass SILO")


def test_BUG_a_lie_about_the_price_in_the_attested_body_is_accepted(hand1):
    """The body is what the model read, and its state prose is attested. pp-verify compares the
    body to the published view on exactly one number — 'The pot is N.' — so to_call, stacks,
    contributions and the raise count can be rewritten for the model while STATE passes on the
    honest published view."""
    def lie(msgs):
        user = msgs[1]["content"]
        assert "It costs 20 to call." in user
        msgs[1]["content"] = user.replace("It costs 20 to call.", "It costs 900 to call.")

    assert set(failing(edit(hand1, 2, lie))) & {"VIEW_ROOT", "STATE"}, (
        "the attested body must agree with the published view it is supposed to carry")


def test_BUG_an_honest_prompt_with_a_double_space_is_reported_as_fraud(hand1):
    """The renderer normalises whitespace (`prompt_template._clean`), so the body carries the
    cleaned strategy. SILO requires the RAW committed prompt to be a substring of the messages, so
    an honest render of a committed prompt containing a double space (or CRLF, tab, blank line) is
    reported as 'the strategy was registered but never played'."""
    record = copy.deepcopy(hand1)
    raw = next(r["prompt"] for r in record["hands"][0]["receipts"] if r["seat"] == 2)
    spaced = raw.replace(" ", "  ", 1)
    assert spaced.replace("  ", " ") == raw
    record["seats"][2]["prompt_hash"] = "0x" + F.PP.keccak256(spaced.encode()).hex()
    record["seats"][2]["prompt_len"] = len(spaced)
    for receipt in record["hands"][0]["receipts"]:
        if receipt["seat"] == 2:
            receipt["prompt"] = spaced
    assert verdict(record)["verdict"] == "VERIFIED"


def test_BUG_signer_check_is_skipped_when_the_record_omits_tee_signer(hand1):
    """In fixture mode the signer address is a record field. Omitting it turns F3 into a SKIPPED
    check and the verdict stays VERIFIED, so a bundle signed by any key verifies."""
    forged = copy.deepcopy(hand1)
    for receipt in forged["hands"][0]["receipts"]:
        digest = F.PP.signer_digest(bytes.fromhex(receipt["req_hash"][2:]),
                                    bytes.fromhex(receipt["resp_hash"][2:]))
        receipt["sig"] = "0x" + bytes(G.IMPOSTOR.unsafe_sign_hash(digest).signature).hex()
    forged = rebuild(forged)
    for rec in forged["recorded"]:
        receipt = next(r for r in forged["hands"][0]["receipts"] if r["turn"] == rec["turn"])
        rec["sig_hash"] = "0x" + F.PP.keccak256(bytes.fromhex(receipt["sig"][2:])).hex()
    forged["chain"].pop("tee_signer", None)
    assert "SIGNER" in failing(forged), (
        "a record that omits the signer address must not turn F3 into a skip")


def test_BUG_a_deleted_hand_verifies_when_hand_count_is_edited(hand1):
    """D.19's fix compares the hands present to `hand_count`. In fixture mode `hand_count` is a
    record field, so an operator deletes a hand and edits the count to match."""
    two = G.build_game(hands=2, turns=4)
    kept = copy.deepcopy(two)
    kept["hands"] = [h for h in kept["hands"] if h["hand"] == 1]
    kept["recorded"] = [r for r in kept["recorded"] if r["hand"] == 1]
    kept["hand_count"] = 1
    assert "CHAIN" in failing(kept), (
        "deleting a hand and editing the count must not verify as a complete game")
