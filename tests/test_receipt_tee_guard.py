"""ReceiptTee must refuse to anchor a signature the court would slash.

AUD3-F1/F2 made an anchored signature that will not recover to TEE_SIGNER a violation. The runner
is the only thing standing between an honest operator and that rule when the real enclave hands
back something unexpected, so the guard is pinned here, with controls in both directions.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3

import runner

N = runner._SECP256K1_N
ACCT = Account.create()
OTHER = Account.create()
REQ, RESP = b"\x11" * 32, b"\x22" * 32
TEXT = f"{REQ.hex()}:{RESP.hex()}"


def _sig(acct):
    return acct.sign_message(encode_defunct(text=TEXT)).signature


def _flip_to_high_s(sig):
    r, s, v = sig[:32], int.from_bytes(sig[32:64], "big"), sig[64]
    return r + (N - s).to_bytes(32, "big") + bytes([55 - v])  # 27<->28


def test_a_genuine_low_s_tee_signature_is_accepted():
    """Control: without it, 'refuses bad signatures' is satisfied by refusing everything."""
    assert runner._unrecoverable_reason(_sig(ACCT), TEXT, ACCT.address) is None


def test_the_high_s_twin_is_refused_and_really_is_the_same_signer():
    good = _sig(ACCT)
    twin = _flip_to_high_s(good)
    assert int.from_bytes(twin[32:64], "big") > N // 2, "precondition: the twin is high-s"
    # Precondition: the twin recovers to the same address, so only the malleability rule can refuse.
    assert Account.recover_message(encode_defunct(text=TEXT), signature=twin) == ACCT.address
    assert "high-s" in runner._unrecoverable_reason(twin, TEXT, ACCT.address)


def test_a_signature_from_another_key_is_refused():
    assert "not the TEE signer" in runner._unrecoverable_reason(_sig(OTHER), TEXT, ACCT.address)


def test_a_wrong_length_signature_is_refused():
    assert "65" in runner._unrecoverable_reason(_sig(ACCT)[:64], TEXT, ACCT.address)


def test_receipt_tee_refuses_to_anchor_a_high_s_signature():
    class Model:
        last_receipt = {"signature": {"text": TEXT, "signature": "0x" + _flip_to_high_s(_sig(ACCT)).hex()}}

    tee = runner.ReceiptTee(Model(), ACCT.address)
    try:
        tee.sign_receipt(REQ, RESP)
    except RuntimeError as exc:
        assert "refusing to anchor" in str(exc)
    else:
        raise AssertionError("an anchored high-s signature would be a slash; the runner must refuse it")


def test_receipt_tee_passes_a_good_signature_through_unchanged():
    good = _sig(ACCT)

    class Model:
        last_receipt = {"signature": {"text": TEXT, "signature": "0x" + good.hex()}}

    assert runner.ReceiptTee(Model(), ACCT.address).sign_receipt(REQ, RESP) == good
