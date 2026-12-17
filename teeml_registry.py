"""teeml_registry.py — read a provider's service record from 0G's InferenceServing contract.

Measured 2026-12-13 against 0G mainnet:
  InferenceServing  0x47340d900bdFec2BD393c626E12ea0656F938d84
  RPC               https://evmrpc.0g.ai
  selector          getService(address) = 0x15a52302
  return tuple      (address provider, string serviceType, string url, uint256 inPrice,
                     uint256 outPrice, uint256 updatedAt, string model, string verifiability,
                     string additionalInfo, address teeSigner, bool ack)

    python teeml_registry.py 0x2161583F7Ba3A01C011987e418f8cE957649348c
"""

from __future__ import annotations

import json
import sys
import urllib.request

INFERENCE_SERVING = "0x47340d900bdFec2BD393c626E12ea0656F938d84"
OG_MAINNET_RPC = "https://evmrpc.0g.ai"
GET_SERVICE_SELECTOR = "15a52302"

_cache: dict[str, dict] = {}


def _word(raw: bytes, i: int) -> bytes:
    return raw[i * 32:(i + 1) * 32]


def _as_address(word: bytes) -> str:
    return "0x" + word[12:].hex()


def _as_uint(word: bytes) -> int:
    return int.from_bytes(word, "big")


def _as_string_at(raw: bytes, head_word: int, struct_word: int) -> str:
    """Read a dynamic `string` whose head slot is at `head_word`.

    Solidity encodes these offsets relative to the START OF THE STRUCT, not the start of
    the return data, so the struct's own offset word (`struct_word`, normally 1) has to be
    added back. Measured on getService: word 2 = 0x160, and 0x160 past the struct base is
    the length word for "chatbot".
    """
    rel = _as_uint(_word(raw, head_word))
    off = struct_word * 32 + rel
    if off + 32 > len(raw):
        return ""
    length = _as_uint(raw[off:off + 32])
    if length == 0 or off + 32 + length > len(raw):
        return ""
    return raw[off + 32:off + 32 + length].decode("utf-8", errors="replace")


def get_service(provider: str, rpc: str | None = None) -> dict:
    """Return {provider, url, tee_signer, model, verifiability, service_type, ack}."""
    key = provider.lower()
    if key in _cache:
        return _cache[key]
    svc = _fetch(provider, rpc or OG_MAINNET_RPC)
    _cache[key] = svc
    return svc


def _fetch(provider: str, rpc: str) -> dict:
    addr = provider.lower().lstrip("0x")
    if len(addr) != 40:
        raise ValueError(f"not an address: {provider!r}")
    data = "0x" + GET_SERVICE_SELECTOR + "0" * 24 + addr
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "eth_call",
        "params": [{"to": INFERENCE_SERVING, "data": data}, "latest"],
    }
    req = urllib.request.Request(
        rpc,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "mad-holdem/1.0"},
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        resp = json.loads(r.read())
    if "error" in resp:
        raise RuntimeError(f"getService({provider}) failed: {resp['error']}")
    hexdata = resp["result"]
    if hexdata.startswith("0x"):
        hexdata = hexdata[2:]
    raw = bytes.fromhex(hexdata)
    if len(raw) < 32 * 12:
        raise RuntimeError(f"getService({provider}) returned {len(raw)} bytes — service missing?")

    # The tuple is returned behind an offset word (0x20) because it is a struct.
    base = _as_uint(_word(raw, 0)) // 32  # normally 1
    return {
        "provider": _as_address(_word(raw, base + 0)),
        "service_type": _as_string_at(raw, base + 1, base),
        "url": _as_string_at(raw, base + 2, base),
        "in_price": _as_uint(_word(raw, base + 3)),
        "out_price": _as_uint(_word(raw, base + 4)),
        "updated_at": _as_uint(_word(raw, base + 5)),
        "model": _as_string_at(raw, base + 6, base),
        "verifiability": _as_string_at(raw, base + 7, base),
        "additional_info": _as_string_at(raw, base + 8, base),
        "tee_signer": _as_address(_word(raw, base + 9)),
        "ack": bool(_as_uint(_word(raw, base + 10))),
    }


def preflight(provider: str, rpc: str | None = None) -> dict:
    """Assert this provider is a TeeML listing with a usable signer and URL."""
    svc = get_service(provider, rpc)
    problems = []
    if svc["verifiability"] != "TeeML":
        problems.append(f"verifiability is {svc['verifiability']!r}, not 'TeeML'")
    if not svc["url"].startswith("https://"):
        problems.append(f"url is not https: {svc['url']!r}")
    if len(svc["tee_signer"]) != 42 or int(svc["tee_signer"], 16) == 0:
        problems.append(f"tee_signer is not a usable address: {svc['tee_signer']!r}")
    if not svc["ack"]:
        problems.append("signer is not acknowledged on chain (ack == false)")
    if problems:
        raise ValueError(f"TeeML preflight failed for {provider}: " + "; ".join(problems))
    return svc


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "0x2161583F7Ba3A01C011987e418f8cE957649348c"
    print(json.dumps(preflight(target), indent=2, default=str))
