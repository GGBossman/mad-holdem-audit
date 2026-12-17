#!/usr/bin/env python3
"""aud5 — scan the 45 real hand bundles for card/line/message-shape facts.

Read-only over e2e/artifacts. Prints counts; every printed number is also used in audit/AUD-5.md.
Run: python3 test/attack/aud5/real_data_scan.py
"""
from __future__ import annotations

import glob
import importlib.machinery
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ART = os.path.join(ROOT, "e2e", "artifacts")


def load_pp():
    path = os.path.join(ROOT, "pp-verify")
    loader = importlib.machinery.SourceFileLoader("pp_under_test", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def main() -> int:
    pp = load_pp()
    run = json.load(open(os.path.join(os.path.dirname(ART), "last_run.json")))
    seed = int(run["seed"], 16)

    bodies = 0
    lines_total = 0
    line_last_of_system = 0
    line_in_system = 0
    line_in_user = 0
    line_matches_seed_hole = 0
    prose_matches_seed_hole = 0
    prose_sentence_exact = 0
    two_messages = 0
    system_first = 0
    roles_ok = 0
    other_seat_card_leak = 0
    board_matches_seed = 0
    hands = 0
    dup_cards = 0
    per_body_line_counts: dict = {}

    for path in sorted(glob.glob(os.path.join(ART, "hand-*.bundle.json"))):
        bundle = json.load(open(path))
        hand = bundle["hand"]
        hands += 1
        deck = pp.deck_for(seed, hand)
        board = pp.board_for(deck)
        last_ps = None
        for entry in sorted(bundle["entries"], key=lambda e: e["turn"]):
            if entry.get("public_state"):
                last_ps = entry["public_state"]
            body = entry.get("body") or ""
            if body in ("", "0x"):
                continue
            bodies += 1
            raw = bytes.fromhex(body[2:])
            obj = json.loads(raw.decode("utf-8"))
            msgs = obj.get("messages")
            if isinstance(msgs, list) and len(msgs) == 2:
                two_messages += 1
            if isinstance(msgs, list) and msgs and msgs[0].get("role") == "system":
                system_first += 1
            if isinstance(msgs, list) and all(set(m) == {"role", "content"} for m in msgs):
                roles_ok += 1
            system = msgs[0]["content"] if isinstance(msgs, list) and msgs else ""
            user = msgs[1]["content"] if isinstance(msgs, list) and len(msgs) > 1 else ""
            whole = "\n".join(m.get("content", "") for m in msgs) if isinstance(msgs, list) else ""

            n_cards = whole.count("CARDS ")
            per_body_line_counts[n_cards] = per_body_line_counts.get(n_cards, 0) + 1
            lines_total += n_cards
            if "CARDS " in system:
                line_in_system += 1
                # is the line the LAST line of the system message?
                last = system.rsplit("\n", 1)[-1]
                if last.startswith("CARDS "):
                    line_last_of_system += 1
            if "CARDS " in user:
                line_in_user += 1

            seat = entry["seat"]
            own = pp.hole_for(deck, seat)
            try:
                line_cards = pp.parse_cards_line(whole, "scan")
            except ValueError:
                line_cards = None
            if line_cards == own:
                line_matches_seed_hole += 1

            # The prose sentence the renderer writes: "Your hole cards: X, Y."
            marker = "Your hole cards: "
            at = user.find(marker)
            if at != -1:
                sentence = user[at + len(marker):].split("\n", 1)[0]
                want = f"{pp.spoken_card(own[0])}, {pp.spoken_card(own[1])}."
                if sentence == want:
                    prose_sentence_exact += 1
                if pp.spoken_card(own[0]) in sentence and pp.spoken_card(own[1]) in sentence:
                    prose_matches_seed_hole += 1

            # Does any OTHER seat's card appear in the messages (tag or spoken form)?
            for other_seat in range(6):
                if other_seat == seat:
                    continue
                for card in pp.hole_for(deck, other_seat):
                    if pp.card_tag(card) in whole or pp.spoken_card(card) in whole:
                        other_seat_card_leak += 1
                        break

        if last_ps is not None:
            published = [pp.card_index(c) for c in last_ps.get("board", [])]
            if published == board[:len(published)]:
                board_matches_seed += 1
            seen = [c for pair in [(pp.hole_for(deck, s)) for s in range(6)] for c in pair] + board
            if len(set(seen)) != len(seen):
                dup_cards += 1

    print(f"hands scanned                     {hands}")
    print(f"bodies scanned                    {bodies}")
    print(f"CARDS occurrences per body        {per_body_line_counts}")
    print(f"bodies with a CARDS line          {sum(v for k, v in per_body_line_counts.items() if k)}")
    print(f"line in system message            {line_in_system}")
    print(f"line is LAST line of system       {line_last_of_system}")
    print(f"line in user message              {line_in_user}")
    print(f"line == seed-dealt hole cards     {line_matches_seed_hole}")
    print(f"prose sentence == seed hole cards {prose_sentence_exact}")
    print(f"prose mentions both seed cards    {prose_matches_seed_hole}")
    print(f"exactly two messages              {two_messages}")
    print(f"messages[0] is system             {system_first}")
    print(f"messages keys exactly role/content{roles_ok}")
    print(f"other seat's card visible         {other_seat_card_leak}")
    print(f"published board == seed board     {board_matches_seed}")
    print(f"hands with duplicate cards        {dup_cards}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
