#!/usr/bin/env python3
"""aud5 — run pp-verify against variants of a REAL hand and print the verdict each time.

Every variant starts from e2e/artifacts/hand-01.bundle.json (a real hand whose bodies, responses
and signatures a live TEE produced) and changes exactly one thing. The per-hand root and the
leaf/req/resp hashes are recomputed around the change so the question asked is only "does this
named check notice?", not "does some unrelated hash notice?".

Signature note: a probe that rewrites a request body cannot present the TEE's signature for the
new bytes (we have no key), so it drops `tee_signer` and SIGNER is SKIPPED. That models the real
attack exactly: the operator composes the request, and the TEE signs whatever it is asked to sign.
The claims tested (SILO / STATE / CHAIN) do not depend on SIGNER.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import fixture_from_real as F  # noqa: E402
import canon as S  # noqa: E402

PP = os.path.join(ROOT, "pp-verify")


def run(record: dict) -> tuple:
    fd, path = tempfile.mkstemp(suffix=".json", dir="/tmp")
    os.close(fd)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    proc = subprocess.run([PP, "--fixture", path, "--json"], capture_output=True, text=True)
    os.unlink(path)
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return proc.returncode, {"raw": proc.stdout[-2000:], "stderr": proc.stderr[-1000:]}
    return proc.returncode, payload


def codes(record: dict) -> tuple:
    rc, payload = run(record)
    if "checks" not in payload:
        return rc, payload, []
    failing = [c["code"] for c in payload["checks"] if c["status"] == "FAIL"]
    counts = {c["code"]: c["checked"] for c in payload["checks"]}
    skipped = [c["code"] for c in payload["checks"] if c["status"] == "SKIPPED"]
    return rc, payload, (failing, counts, skipped)


def rebuild(record: dict) -> dict:
    """Recompute leaf, chain and recorded sig_hash around a changed body."""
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


def edit_body(record: dict, turn: int, mutate) -> dict:
    record = copy.deepcopy(record)
    for receipt in record["hands"][0]["receipts"]:
        if receipt["turn"] != turn:
            continue
        obj = json.loads(bytes.fromhex(receipt["body_hex"][2:]).decode())
        mutate(obj["messages"])
        receipt["body_hex"] = "0x" + S.canonical_json(obj).encode().hex()
    record["chain"].pop("tee_signer", None)
    return rebuild(record)


def main() -> int:
    base = F.build(1)
    rows = []

    rc, payload, info = codes(base)
    rows.append(("clean real hand 1", codes(base)))

    # P2: the cards line is removed from the system message and appended to the user message.
    def move_line(msgs):
        system, user = msgs[0]["content"], msgs[1]["content"]
        line = [ln for ln in system.split("\n") if ln.startswith("CARDS ")][0]
        msgs[0]["content"] = system.replace("\n\n" + line, "")
        msgs[1]["content"] = user + "\n" + line

    rows.append(("P2 line only in the USER message", codes(edit_body(base, 1, move_line))))

    # P3: a second, contradicting cards line is appended after the honest one — the last line of
    # the system message now names another seat's cards, which is what a model reads last.
    foreign = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 0)
    lie = f"CARDS {F.PP.card_tag(foreign[0])} {F.PP.card_tag(foreign[1])}"

    def second_line(msgs):
        msgs[0]["content"] = msgs[0]["content"] + "\n" + lie

    rows.append(("P3 second CARDS line after the honest one", codes(edit_body(base, 1, second_line))))

    # P4: another seat's cards are written into the system message in prose.
    other = F.PP.hole_for(F.PP.deck_for(F.SEED, 1), 3)
    leak = (f"Seat 3 is holding {F.PP.spoken_card(other[0])} and "
            f"{F.PP.spoken_card(other[1])}.")

    def leak_cards(msgs):
        msgs[0]["content"] = msgs[0]["content"] + "\n" + leak

    rows.append(("P4 other seat's cards in the system message", codes(edit_body(base, 1, leak_cards))))

    # P5: the bundle simply omits `prompt` on every receipt (an undocumented optional field).
    no_prompt = copy.deepcopy(base)
    for receipt in no_prompt["hands"][0]["receipts"]:
        receipt.pop("prompt", None)
    rows.append(("P5 receipts omit the prompt field", codes(no_prompt)))

    # P6: a bundle signed by a key that is not the table's TEE, with tee_signer omitted.
    unnamed = copy.deepcopy(base)
    unnamed["chain"].pop("tee_signer", None)
    rows.append(("P6 no tee_signer in the record", codes(unnamed)))

    # P7: one public_state field corrupted at a time.
    for field, mutate in (
        ("pot", lambda ps: ps.update(pot=ps["pot"] + 500)),
        ("to_call", lambda ps: ps.update(to_call=ps["to_call"] + 20)),
        ("raise_count", lambda ps: ps.update(raise_count=ps["raise_count"] + 1)),
        ("bb", lambda ps: ps.update(bb=ps["bb"] + 5)),
        ("ante", lambda ps: ps.update(ante=ps["ante"] + 1)),
        ("level", lambda ps: ps.update(level=ps["level"] + 1)),
        ("street_contrib", lambda ps: ps.update(street_contrib=[v + 5 for v in ps["street_contrib"]])),
        ("chips", lambda ps: ps["seats"][2].update(chips=ps["seats"][2]["chips"] - 60)),
        ("contrib", lambda ps: ps["seats"][2].update(contrib=ps["seats"][2]["contrib"] + 60)),
        ("folded", lambda ps: ps["seats"][2].update(folded=True, state="folded")),
        ("can_raise", lambda ps: ps["seats"][2].update(can_raise=False)),
        ("button", lambda ps: ps.update(button=(ps["button"] + 1) % 6)),
    ):
        probe = copy.deepcopy(base)
        mutate(probe["hands"][0]["receipts"][1]["public_state"])
        rows.append((f"P7 corrupt public_state.{field}", codes(probe)))

    width = max(len(name) for name, *_ in rows)
    for name, outcome in rows:
        rc, _payload, (failing, counts, skipped) = outcome
        detail = f"exit={rc} FAIL={failing} SKIP={skipped}"
        with_counts = " ".join(f"{c}:{counts[c]}" for c in F.PP.CODES)
        print(f"{name:<{width}}  {detail}")
        print(f"{'':<{width}}  counts {with_counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
