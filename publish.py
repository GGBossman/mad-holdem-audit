#!/usr/bin/env python3
"""publish.py — publish a finished table's hand bundles, and verify the on-chain refs.

Why this exists
---------------
`anchorHand(hand, bundleRef)` stores `keccak256` of the hand's bundle file, and `settle()` refuses
a hand with no ref (R-05: "the bundle was never published" otherwise has no on-chain referent).
Until this module nothing published the file the ref names, and nothing recomputed the ref — so
the anchor was decorative: a stranger could see a 32-byte commitment and had no bytes to check it
against, and pp-verify never read `bundleRef` at all.

What it does
------------
`publish` takes the artifacts directory the runner wrote (`hand-NN.bundle.json`, one per hand),
uploads each file to 0G Storage, and records `hand -> {ref, root, size}` in `published.json`.
`verify` re-downloads every recorded root and recomputes the ref, so a stored file that is not the
anchored one is named rather than trusted. `refs` compares the files against the chain directly,
which is the check pp-verify cannot do from a flattened bodies file.

The ref convention does not change: `bundleRef` stays `keccak256(file bytes)` (the contract's own
comment says "the content hash of the bundle file"). 0G Storage's own file id is its merkle root,
which is *not* derivable from that keccak, so `published.json` is the mapping a resolver needs —
and because the ref is recomputed from the bytes, a lying resolver is caught immediately. That is
why the resolver does not have to be trusted.

Retention: the protocol needs the bundle for the DISPUTE_WINDOW after settlement (the bond cannot
leave before `max(DISPUTE_WINDOW, FRAUD_WINDOW)`), and nothing on chain reads the ref after the
bond is gone. 0G Storage has no expiry — durability comes from miners keeping replicas because
PoRA pays them — so the store is long-lived, but the guarantee is the window, not permanence.

Usage
-----
    # publish every hand in an artifacts dir (needs a funded key on the chain that holds Flow)
    .venv/bin/python publish.py publish --artifacts runs/0g/<table> --table 0x.. --chain-id 16602 \
        --rpc https://evmrpc-testnet.0g.ai --key-file ~/.secrets/mad-holdem-testnet.key \
        --indexer https://indexer-storage-testnet-turbo.0g.ai --out runs/0g/<table>/published.json

    # before uploading: do the files still match the chain's refs?
    .venv/bin/python publish.py refs --artifacts runs/0g/<table> --table 0x.. \
        --rpc https://evmrpc-testnet.0g.ai

    # after uploading: do the stored bytes still hash to the recorded refs?
    .venv/bin/python publish.py verify --published runs/0g/<table>/published.json \
        --indexer https://indexer-storage-testnet-turbo.0g.ai

The storage client is `0g-storage-client` (Go). Set `ZG_STORAGE_CLIENT` to a binary path, or put it
on PATH. It is the only uploader: a wallet signs one chain transaction per file, so an inference
API key cannot do this (a router key is a bearer token for chat completions, not a signer).

One manifest, two writers
-------------------------
`record_published` is the same bookkeeping for a single hand, used by `runner.py --publish-to-0g`,
which uploads a table's bundles immediately BEFORE `settle()` (P-23) — the anchor at hand end
posts only the file's hash, so the root is needed once, at settlement. Both paths go through
`manifest`/`write_manifest`, so `follow.py --ingest-bundles` reads one shape whichever wrote it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUNDLE_RE = re.compile(r"^hand-(\d{2})\.bundle\.json$")
DEFAULT_CLIENT = "0g-storage-client"


# --------------------------------------------------------------------------- refs


def bundle_ref(path: Path) -> bytes:
    """The value `anchorHand` stores for this file: keccak256 of its bytes."""
    from eth_utils import keccak

    return keccak(Path(path).read_bytes())


def sha256_ref(path: Path) -> str:
    """A second, store-agnostic digest. Not on chain; used to spot a truncated file early."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def hand_bundles(artifacts: Path) -> dict[int, Path]:
    """Every `hand-NN.bundle.json` in a run's artifacts dir, keyed by hand number."""
    out: dict[int, Path] = {}
    for entry in sorted(Path(artifacts).iterdir()):
        m = BUNDLE_RE.match(entry.name)
        if not m or not entry.is_file():
            continue
        out[int(m.group(1))] = entry
    return out


def compare_refs(chain_refs: dict[int, str], artifacts: Path) -> tuple[list[str], list[str]]:
    """Compare the chain's `bundleRef` per hand to the files on disk.

    Returns (problems, notes). A problem is a hand whose file is missing or whose bytes do not hash
    to the anchored value — either way the record cannot be proven from these files. A note is
    something true but not a failure (a hand the chain has not anchored yet).

    This is the check `pp-verify` cannot make from the flattened bodies file, because `bundleRef`
    is a hash of the *file*, and the flattened form is not the file.
    """
    problems: list[str] = []
    notes: list[str] = []
    files = hand_bundles(artifacts)
    for hand, ref in sorted(chain_refs.items()):
        ref = ref.lower().removeprefix("0x")
        if int(ref, 16) == 0:
            notes.append(f"hand {hand}: not anchored on chain, nothing to compare")
            continue
        path = files.get(hand)
        if path is None:
            problems.append(f"hand {hand}: the chain anchors 0x{ref} but there is no "
                            f"hand-{hand:02d}.bundle.json in {artifacts}")
            continue
        got = bundle_ref(path).hex()
        if got != ref:
            problems.append(f"hand {hand}: bundleRef 0x{ref} but {path.name} hashes to 0x{got}")
    for hand in sorted(set(files) - set(chain_refs)):
        notes.append(f"hand {hand}: file present but the chain has no ref for it")
    return problems, notes


# ------------------------------------------------------------------------ publish


class PublishError(RuntimeError):
    """A hand that could not be published. The rest of the batch still runs."""


# ------------------------------------------------------------------- the manifest


def published_entry(path: Path, root: str) -> dict:
    """One `published.json` hand entry: the file's ref, where it lives, and what it weighs.

    `ref` is recomputed from the bytes here, so an entry can only ever describe the file it names.
    """
    path = Path(path)
    return {"ref": bundle_ref(path).hex(), "root": root, "file": path.name,
            "size": path.stat().st_size, "sha256": sha256_ref(path)}


def read_manifest(out: Path) -> dict:
    """The existing `published.json`, or `{}`. A torn file must not stop a publish."""
    try:
        return json.loads(Path(out).read_text())
    except (OSError, ValueError):
        return {}


def manifest(hands: dict, *, table=None, chain_id=None, indexer=None) -> dict:
    """The `published.json` document: every hand plus what a resolver needs to check it."""
    hands = dict(sorted(hands.items(), key=lambda kv: int(kv[0])))
    return {
        "table": table,
        "chain_id": chain_id,
        "indexer": indexer,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ref": "keccak256(hand-NN.bundle.json)",
        "hands": hands,
        "failed": sorted(int(h) for h, e in hands.items() if e.get("error")),
        "published": sorted(int(h) for h, e in hands.items() if not e.get("error")),
    }


def write_manifest(out: Path, doc: dict) -> None:
    """Write `published.json` atomically: a crash mid-write must not cost the other 44 hands."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n")
    os.replace(tmp, out)


def record_published(out: Path, hand: int, entry: dict, *, table=None, chain_id=None,
                     indexer=None) -> dict:
    """Merge ONE hand into `published.json`, in `publish_table`'s shape, and return the document.

    This is the per-hand writer `runner.py --publish-to-0g` uses: the runner uploads every hand
    bundle immediately before `settle()`, so the root has to be on disk before that transaction,
    not before the hand's anchor.
    """
    doc = read_manifest(out)
    hands = dict(doc.get("hands") or {})
    hands[str(int(hand))] = entry
    merged = manifest(hands,
                      table=table if table is not None else doc.get("table"),
                      chain_id=chain_id if chain_id is not None else doc.get("chain_id"),
                      indexer=indexer if indexer is not None else doc.get("indexer"))
    write_manifest(out, merged)
    return merged


def _client_binary() -> str:
    explicit = os.environ.get("ZG_STORAGE_CLIENT")
    if explicit:
        return explicit
    found = shutil.which(DEFAULT_CLIENT)
    if found:
        return found
    raise SystemExit(
        "0g-storage-client not found: install it with "
        "`go install github.com/0gfoundation/0g-storage-client@latest` and put GOBIN on PATH, "
        "or set ZG_STORAGE_CLIENT to the binary"
    )


def zerog_upload(client: str, path: Path, *, rpc: str, key: str, indexer: str,
                 gas_price_gwei: float | None = None, timeout: int = 600) -> str:
    """Upload one file and return its 0G Storage root. Raises PublishError on any failure.

    The client prints `file uploaded, root = 0x...` only after the log entry is on chain and every
    chunk is accepted; a nonzero exit or a missing root is a failure, never an empty success.
    """
    cmd = [client, "upload", "--url", rpc, "--key", key, "--indexer", indexer,
           "--file", str(path), "--finality-required"]
    if gas_price_gwei is not None:
        cmd += ["--max-gas-price", str(int(gas_price_gwei * 1e9))]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise PublishError(f"{path.name}: upload timed out after {timeout}s") from exc
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        tail = " | ".join(line for line in out.strip().splitlines()[-4:])
        raise PublishError(f"{path.name}: client exited {proc.returncode}: {tail}")
    for line in reversed(out.splitlines()):
        m = re.search(r"file uploaded, root = (0x[0-9a-fA-F]{64})", line)
        if m:
            return m.group(1).lower()
    tail = " | ".join(line for line in out.strip().splitlines()[-4:])
    raise PublishError(f"{path.name}: no root in the client output: {tail}")


def publish_table(artifacts: Path, *, upload, out: Path | None = None, table: str | None = None,
                  chain_id: int | None = None, indexer: str | None = None, hands=None,
                  log=print) -> dict:
    """Publish each hand bundle through `upload(path) -> root`; write `published.json`.

    Resumable by design: an existing `published.json` suppresses a hand whose recorded ref still
    matches the file on disk, so a batch that died at hand 31 does not re-upload 30 files. A failed
    hand is recorded as an error and the batch continues — one unreadable file must not lose the
    other 44.
    """
    artifacts = Path(artifacts)
    files = hand_bundles(artifacts)
    if not files:
        raise SystemExit(f"{artifacts}: no hand-NN.bundle.json files")
    if hands:
        wanted = {int(h) for h in hands}
        missing = sorted(wanted - set(files))
        if missing:
            raise SystemExit(f"{artifacts}: no bundle for hand(s) {missing}")
        files = {h: p for h, p in files.items() if h in wanted}

    doc: dict = {}
    if out and Path(out).exists():
        doc = read_manifest(out)
    published = dict(doc.get("hands") or {})

    for hand in sorted(files):
        path = files[hand]
        ref = bundle_ref(path).hex()
        prior = published.get(str(hand))
        if prior and prior.get("ref") == ref and prior.get("root"):
            log(f"hand {hand:02d}: already published ({prior['root']}), skipping")
            continue
        try:
            root = upload(path)
        except PublishError as exc:
            published[str(hand)] = {"ref": ref, "error": str(exc), "file": path.name,
                                    "size": path.stat().st_size}
            log(f"hand {hand:02d}: FAILED {exc}")
            continue
        published[str(hand)] = {"ref": ref, "root": root, "file": path.name,
                                "size": path.stat().st_size,
                                "sha256": sha256_ref(path)}
        log(f"hand {hand:02d}: {path.stat().st_size} B -> {root}")

    result = manifest(published, table=table, chain_id=chain_id, indexer=indexer)
    if out:
        write_manifest(out, result)
    return result


def zerog_download(client: str, root: str, dest: Path, *, indexer: str,
                   timeout: int = 600) -> None:
    """Download a file by root, validating every chunk. Raises PublishError on failure."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [client, "download", "--indexer", indexer, "--root", root, "--file", str(dest)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise PublishError(f"{root}: download timed out after {timeout}s") from exc
    if proc.returncode != 0 or not dest.exists():
        out = ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()[-4:]
        raise PublishError(f"{root}: download failed: {' | '.join(out)}")


def verify_published(published: Path, *, download, log=print) -> tuple[list[str], list[str]]:
    """Re-download every published root and recompute its ref.

    Returns (problems, notes). This is the check that makes the resolver untrusted: whatever served
    the bytes, they must hash to the value the table anchored.
    """
    doc = json.loads(Path(published).read_text())
    problems: list[str] = []
    notes: list[str] = []
    for hand_s, entry in sorted(doc.get("hands", {}).items(), key=lambda kv: int(kv[0])):
        hand = int(hand_s)
        if entry.get("error"):
            problems.append(f"hand {hand}: publication failed earlier: {entry['error']}")
            continue
        root, ref = entry.get("root"), entry.get("ref")
        if not root or not ref:
            problems.append(f"hand {hand}: published.json carries no root/ref")
            continue
        tmp = Path(published).parent / f".verify-hand-{hand:02d}.bundle.json"
        try:
            download(root, tmp)
        except PublishError as exc:
            problems.append(f"hand {hand}: {exc}")
            continue
        try:
            got = bundle_ref(tmp).hex()
        finally:
            tmp.unlink(missing_ok=True)
        if got != ref.lower().removeprefix("0x"):
            problems.append(f"hand {hand}: stored bytes hash to 0x{got}, the anchor is 0x{ref}")
        else:
            notes.append(f"hand {hand}: root {root} reproduces the anchor")
    return problems, notes


# ----------------------------------------------------------------------- chain read


def chain_refs(rpc: str, table: str, heads: list[int] | None = None) -> dict[int, str]:
    """Read `bundleRef(hand)` for a table. `heads` limits the scan to specific hands."""
    from web3 import Web3

    w3 = Web3(Web3.HTTPProvider(rpc))
    abi = json.loads((ROOT / "out" / "PromptTable.sol" / "PromptTable.json").read_text())["abi"]
    c = w3.eth.contract(address=Web3.to_checksum_address(table), abi=abi)
    hands = heads if heads else range(1, int(c.functions.handCount().call()) + 1)
    out = {}
    for hand in hands:
        out[int(hand)] = "0x" + c.functions.bundleRef(int(hand)).call().hex()
    return out


# ----------------------------------------------------------------------------- cli


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("publish", help="upload every hand bundle and write published.json")
    p.add_argument("--artifacts", required=True)
    p.add_argument("--table")
    p.add_argument("--chain-id", type=int)
    p.add_argument("--rpc", default="https://evmrpc-testnet.0g.ai")
    p.add_argument("--indexer", required=True)
    p.add_argument("--key-file", required=True, help="mode-600 key file (bare hex or JSON)")
    p.add_argument("--out", help="default: <artifacts>/published.json")
    p.add_argument("--hand", action="append", type=int, help="only these hands (repeatable)")
    p.add_argument("--max-gas-price-gwei", type=float)

    r = sub.add_parser("refs", help="compare the chain's bundleRef to the files on disk")
    r.add_argument("--artifacts", required=True)
    r.add_argument("--table", required=True)
    r.add_argument("--rpc", required=True)

    v = sub.add_parser("verify", help="re-download published roots and recompute the refs")
    v.add_argument("--published", required=True)
    v.add_argument("--indexer", required=True)

    s = sub.add_parser("sha256", help="print sha256 of a file (store-agnostic digest)")
    s.add_argument("--file", required=True)
    return ap


def _read_key(path: str) -> str:
    raw = Path(path).read_text().strip()
    if raw.startswith("{"):
        raw = json.loads(raw).get("private_key", "")
    key = raw.strip()
    if not key.startswith("0x"):
        key = "0x" + key
    if not re.fullmatch(r"0x[0-9a-fA-F]{64}", key):
        raise SystemExit(f"{path}: not a 32-byte hex private key (or a JSON {{private_key}})")
    return key


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "publish":
        out = Path(args.out) if args.out else Path(args.artifacts) / "published.json"
        client = _client_binary()
        key = _read_key(args.key_file)
        result = publish_table(
            Path(args.artifacts), table=args.table, chain_id=args.chain_id,
            indexer=args.indexer, out=out, hands=args.hand,
            upload=lambda path: zerog_upload(client, path, rpc=args.rpc, key=key,
                                             indexer=args.indexer,
                                             gas_price_gwei=args.max_gas_price_gwei),
        )
        total = len(result["published"]) + len(result["failed"])
        print(f"publish: {len(result['published'])}/{total} hands published, "
              f"{len(result['failed'])} failed -> {out}")
        return 1 if result["failed"] else 0

    if args.cmd == "refs":
        refs = chain_refs(args.rpc, args.table)
        problems, notes = compare_refs(refs, Path(args.artifacts))
        for n in notes:
            print("note  ", n)
        for p in problems:
            print("FAIL  ", p)
        print(f"refs: {len(refs)} anchored hand(s), {len(problems)} problem(s)")
        return 1 if problems else 0

    if args.cmd == "verify":
        client = _client_binary()
        problems, notes = verify_published(
            Path(args.published),
            download=lambda root, dest: zerog_download(client, root, dest,
                                                       indexer=args.indexer))
        for n in notes:
            print("ok    ", n)
        for p in problems:
            print("FAIL  ", p)
        print(f"verify: {len(problems)} problem(s)")
        return 1 if problems else 0

    print(sha256_ref(Path(args.file)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
