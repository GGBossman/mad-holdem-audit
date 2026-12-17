"""Decode Mad Holdem's chain events into rows the indexer can write.

Hand-rolled ABI decoding rather than a web3 library: the indexer must be able to run with the
project's own venv and nothing else, and the events are fixed. Every topic/decode here is
cross-checked against `out/PromptTable.sol/PromptTable.json` by `tests/test_indexer_decode.py`,
which fails if an event signature in the ABI stops matching — the failure mode a hand-rolled
decoder is actually prone to is silent drift when the contract's event changes.

ADR-0004 / ADR-0009: the chain is the referee, so this module reads and never infers. Where the
plan's schema wants a value the events do not carry, the column stays NULL rather than being
derived from a guess.
"""

import json
import re

# keccak256("Event(type,name,...)") for every event the indexer consumes. Compared to the ABI at
# import time by the test, so a contract change that reorders an event fails loudly.
EVENT_SIGNATURES = {
    "Sealed": "Sealed(bytes32,uint8)",
    "Registered": "Registered(uint8,address,bytes32,uint16)",
    "DealCancelled": "DealCancelled(bytes32)",
    "HandStarted": "HandStarted(uint16,uint8,uint16,uint16,uint16)",
    "Acted": "Acted(uint16,uint16,uint8,uint8,uint8,uint32,uint32,bytes32,bytes32,bytes32)",
    "TimedOut": "TimedOut(uint16,uint16,uint8,uint8)",
    "StreetAdvanced": "StreetAdvanced(uint16,uint8,uint8[5],uint16)",
    "HandEnded": "HandEnded(uint16,uint8[5],uint8,uint32[6],bytes32)",
    "BundleAnchored": "BundleAnchored(uint16,bytes32)",
    "FraudConfirmed": "FraudConfirmed()",
    "TableSettled": "TableSettled(uint16,uint32[6])",
    "SettledWithoutPayout": "SettledWithoutPayout(uint16)",
    "TableAbandoned": "TableAbandoned(uint16)",
}

# Which arguments are indexed, per event. Every event that carries `hand` indexes it (so a
# per-hand log filter works), and Registered indexes seat+wallet. The test reads this from the ABI
# and fails if the two disagree — this table is the one thing a hand-rolled decoder gets wrong.
EVENT_INDEXED = {
    "Sealed": 0,
    "Registered": 2,
    "HandStarted": 1,
    "Acted": 1,
    "TimedOut": 1,
    "StreetAdvanced": 1,
    "HandEnded": 1,
    "BundleAnchored": 1,
    "FraudConfirmed": 0,
    "TableSettled": 0,
    "SettledWithoutPayout": 0,
    "TableAbandoned": 0,
    "DealCancelled": 0,
}


def _topics_count(event: str) -> int:
    return 1 + EVENT_INDEXED.get(event, 0)


def _word(data: bytes, index: int) -> bytes:
    start = index * 32
    if len(data) < start + 32:
        raise ValueError(f"event data is {len(data)} bytes, need {start + 32}")
    return data[start:start + 32]


def _uint(data: bytes, index: int) -> int:
    return int.from_bytes(_word(data, index), "big")


def _addr(data: bytes, index: int) -> str:
    return "0x" + _word(data, index)[12:].hex()


def _bytes32(data: bytes, index: int) -> str:
    return "0x" + _word(data, index).hex()


def _dynamic_string(data: bytes, offset_word: int) -> str:
    """A `string` argument: an offset to (length, bytes) from the start of the data section."""
    offset = _uint(data, offset_word)
    length = int.from_bytes(data[offset:offset + 32], "big")
    body = data[offset + 32:offset + 32 + length]
    if len(body) != length:
        raise ValueError(f"string claims {length} bytes, has {len(body)}")
    return body.decode("utf-8")


def _fixed_array(data: bytes, index: int, count: int) -> list:
    """A static uint8[N] argument occupies N words — ABI arrays are not packed."""
    return [_uint(data, index + i) for i in range(count)]


def _fixed_array32(data: bytes, index: int, count: int) -> list:
    return [_uint(data, index + i) for i in range(count)]


def decode(event: str, topics: list, data: bytes) -> dict:
    """One log -> the row fields the indexer writes. Unknown events are the caller's job to skip."""
    if event not in EVENT_SIGNATURES:
        raise KeyError(event)
    if len(topics) != _topics_count(event):
        raise ValueError(f"{event}: {len(topics)} topics, expected {_topics_count(event)}")
    # The first indexed argument of every per-hand event is the hand number.
    hand = _uint_from_topic(topics[1]) if EVENT_INDEXED.get(event) else None
    if event == "Sealed":
        return {"seed": _bytes32(data, 0), "button": _uint(data, 1)}
    if event == "Registered":
        return {
            "seat": _uint_from_topic(topics[1]),
            "wallet": _addr_from_topic(topics[2]),
            "prompt_hash": _bytes32(data, 0),
            "prompt_len": _uint(data, 1),
        }
    if event == "DealCancelled":
        return {"reason": _bytes32(data, 0)}
    # `hand` is an indexed topic on every per-hand event, so data indices start after it.
    if event == "HandStarted":
        return {"hand": hand, "button": _uint(data, 0),
                "sb": _uint(data, 1), "bb": _uint(data, 2), "ante": _uint(data, 3)}
    if event == "Acted":
        return {"hand": hand, "turn": _uint(data, 0), "seat": _uint(data, 1),
                "kind": _uint(data, 2), "size": _uint(data, 3), "to": _uint(data, 4),
                "stack_after": _uint(data, 5), "req_hash": _bytes32(data, 6),
                "resp_hash": _bytes32(data, 7), "sig_hash": _bytes32(data, 8)}
    if event == "TimedOut":
        return {"hand": hand, "turn": _uint(data, 0), "seat": _uint(data, 1),
                "kind": _uint(data, 2)}
    if event == "StreetAdvanced":
        return {"hand": hand, "street": _uint(data, 0),
                "board": _fixed_array(data, 1, 5), "pot": _uint(data, 6)}
    if event == "HandEnded":
        return {"hand": hand, "board": _fixed_array(data, 0, 5),
                "winner_mask": _uint(data, 5), "chips": _fixed_array32(data, 6, 6),
                "receipt_chain": _bytes32(data, 12)}
    if event == "BundleAnchored":
        return {"hand": hand, "bundle_ref": _bytes32(data, 0)}
    if event == "FraudConfirmed":
        return {}
    if event == "TableSettled":
        return {"hands": _uint(data, 0), "chips": _fixed_array32(data, 1, 6)}
    if event == "SettledWithoutPayout":
        return {"hands": _uint(data, 0)}
    if event == "TableAbandoned":
        return {"hands": _uint(data, 0)}
    raise KeyError(event)


def _uint_from_topic(topic: str) -> int:
    return int(topic, 16)


def _addr_from_topic(topic: str) -> str:
    return "0x" + topic[-40:]


SUIT = "cdhs"          # the contract's packed encoding: rank*4 + suit (pp-verify / BUILD-SPEC 3.1)
RANK = "23456789TJQKA"

# The action vocabulary, spelled from the contract rather than guessed. A timeout is kind 5 and
# is spelled out because the API shows it as a distinct thing: a turn with no evidence.
KIND_NAMES = {0: "fold", 1: "check", 2: "call", 3: "bet", 4: "raise", 5: "timeout"}


def card_text(card: int) -> str:
    """Card 0..51 -> 'As' style. Same layout as pp-verify and canon (BUILD-SPEC 3.1)."""
    if not 0 <= card < 52:
        raise ValueError(f"card {card} is not 0..51")
    return RANK[card // 4] + SUIT[card % 4]


def board_text(board: list) -> str:
    return " ".join(card_text(c) for c in board)


def abi_event_signatures(path: str) -> dict:
    """The event signatures the compiled contract actually has, as {name: canonical type list}."""
    with open(path, encoding="utf-8") as handle:
        abi = json.load(handle)["abi"]
    out = {}
    for entry in abi:
        if entry.get("type") != "event":
            continue
        types = []
        for item in entry["inputs"]:
            if item["type"].startswith("tuple"):
                inner = ",".join(c["type"] for c in item["components"])
                types.append("(" + inner + ")")
            else:
                types.append(item["type"])
        out[entry["name"]] = f'{entry["name"]}({",".join(types)})'
    return out
