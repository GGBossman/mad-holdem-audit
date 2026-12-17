#!/usr/bin/env python3
"""aud5 — build a pp-verify fixture from one REAL hand bundle on disk.

The bundle (e2e/artifacts/hand-NN.bundle.json) carries body/response/sig/leaf/public_state/prompt
for every published turn of a real 45-hand run. The run summary (e2e/last_run.json) carries the
seed, model id, params and canon version the table committed to.

What is real here: the bodies, responses, signatures, public_state and prompts — bytes a live TEE
signed. What is derived: the per-hand root, by folding the leaves in turn order with the recipe in
BUILD-SPEC 2.3 / PromptTable._apply. The bundle does not publish the anchored root, so this is the
only honest way to build an offline record from it (and it is the same fold pp-verify performs).

Used by test_parity_probes.py; not a shipped test itself.
"""
from __future__ import annotations

import glob
import importlib.machinery
import importlib.util
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ART = os.path.join(ROOT, "e2e", "artifacts")


def load_pp():
    path = os.path.join(ROOT, "pp-verify")
    loader = importlib.machinery.SourceFileLoader("pp_verify_aud5", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


PP = load_pp()
RUN = json.load(open(os.path.join(os.path.dirname(ART), "last_run.json")))
SEED = int(RUN["seed"], 16)


def hand_bundle(number: int) -> dict:
    return json.load(open(os.path.join(ART, f"hand-{number:02d}.bundle.json")))


def bundle_chain(bundle: dict) -> bytes:
    """Fold the hand's leaves exactly as PromptTable._apply does."""
    chain = b"\x00" * 32
    model = bytes.fromhex(RUN["model_id"][2:])
    params = bytes.fromhex(RUN["params_hash"][2:])
    for entry in sorted(bundle["entries"], key=lambda e: e["turn"]):
        if not entry.get("body"):
            # A timeout leaf: no body, no signature, kind 5 size 15.
            leaf = PP.leaf_for(b"\x00" * 32, b"\x00" * 32, model, params,
                               entry["turn"], entry["seat"], PP.KIND_TIMEOUT, PP.SIZE_NONE,
                               b"\x00" * 32)
        else:
            sig = bytes.fromhex(entry["sig"][2:])
            leaf = PP.leaf_for(PP.sha256(bytes.fromhex(entry["body"][2:])),
                               PP.sha256(bytes.fromhex(entry["response"][2:])),
                               model, params, entry["turn"], entry["seat"],
                               entry["kind"], entry["size"], PP.keccak256(sig))
        chain = PP.chain_step(chain, leaf)
    return chain


def recovered_signer(bundle: dict) -> bytes | None:
    for entry in bundle["entries"]:
        if not entry.get("body") or not entry.get("sig"):
            continue
        digest = PP.signer_digest(bytes.fromhex(entry["req_hash"][2:]),
                                  bytes.fromhex(entry["resp_hash"][2:]))
        return PP.ecrecover(digest, bytes.fromhex(entry["sig"][2:]))
    return None


def build(number: int = 1, *, tee_signer: bool = True, with_hole_cards: bool = True) -> dict:
    bundle = hand_bundle(number)
    entries = sorted(bundle["entries"], key=lambda e: e["turn"])
    prompts = {}
    for entry in entries:
        prompts.setdefault(entry["seat"], entry["prompt"])
    published = next(e["public_state"] for e in entries if e.get("public_state"))
    seats = []
    for index in range(6):
        prompt = prompts.get(index, "")
        seats.append({
            "seat": index,
            "wallet": "0x" + ("%040x" % (0xA0 + index)),
            "prompt_hash": "0x" + PP.keccak256(prompt.encode()).hex(),
            "prompt_len": len(prompt),
            "secret_commit": "0x" + PP.keccak256(b"\x00" * 32).hex(),
        })
    deck = PP.deck_for(SEED, number)
    hand = {
        "hand": number,
        "button": published["button"],
        "board": PP.board_for(deck),
        "chain": "0x" + bundle_chain(bundle).hex(),
        "chips": None,
        "hole_cards": [[c for c in PP.hole_for(deck, s)] for s in range(6)] if with_hole_cards else None,
        "receipts": [],
    }
    recorded = []
    for entry in entries:
        receipt = {
            "turn": entry["turn"],
            "seat": entry["seat"],
            "kind": entry["kind"],
            "size": entry["size"],
            "req_hash": entry["req_hash"],
            "resp_hash": entry["resp_hash"],
            "body_hex": entry["body"],
            "response_hex": entry["response"],
            "sig": entry.get("sig"),
            "leaf": entry.get("leaf"),
            "public_state": entry.get("public_state"),
            "prompt": entry.get("prompt"),
        }
        hand["receipts"].append(receipt)
        rec = {"hand": number, "turn": entry["turn"], "seat": entry["seat"],
               "kind": entry["kind"], "size": entry["size"]}
        if entry.get("sig"):
            rec["sig_hash"] = "0x" + PP.keccak256(bytes.fromhex(entry["sig"][2:])).hex()
        recorded.append(rec)
    signer = recovered_signer(bundle)
    return {
        "version": 2,
        "chain": {
            "chainId": RUN["chain_id"],
            "table": RUN["table"],
            "verifier": RUN["verifier"],
            "seed": RUN["seed"],
            "button0": SEED % 6,
            "model_id": RUN["model_id"],
            "params_hash": RUN["params_hash"],
            "params": RUN["params"],
            "canon_version": RUN["canon_version"],
            **({"tee_signer": "0x" + signer.hex()} if tee_signer and signer else {}),
        },
        "hand_count": 1,
        "seats": seats,
        "hands": [hand],
        "recorded": recorded,
    }
