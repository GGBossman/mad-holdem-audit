"""A turn whose TeeML receipt cannot be fetched must not end the game (live 45-hand run, 12-14).

`ReceiptTee.sign_receipt` refuses to anchor a turn with no enclave signature, which is right: an
anchored turn the court cannot recover is the operator's violation (AUD3-F1). But the refusal was
a RuntimeError that `play_turn`, `step` and `run` all let through, so ONE failed signature fetch on
hand 1 turn 4 ended a live 45-hand table. Same class as REG-RENDER-1: a turn the operator cannot
prove is a lost turn (the permissionless actTimeout checks or folds), never a lost game.

The fetch itself also made one attempt and swallowed every error silently, so a transient 5xx on
the provider's signature endpoint was indistinguishable from a missing ZG-Res-Key.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import runner as r  # noqa: E402
import test_runner_never_rewrites_a_move as h  # noqa: E402


class NoReceiptTee:
    """The live failure: the model answered, the signature fetch did not."""
    address = "0x" + "22" * 20

    def sign_receipt(self, req_hash, resp_hash):
        return r.ReceiptTee(model=object(), tee_signer=self.address).sign_receipt(req_hash, resp_hash)


def _runner_without_a_receipt():
    rr = h.make_runner([r.MockModel._fmt(h.CALL, h.NONE, "call")])
    rr.tee = NoReceiptTee()
    return rr


def test_a_missing_receipt_loses_the_turn_not_the_game():
    rr = _runner_without_a_receipt()
    assert rr.play_turn() is False, "an unprovable turn must fall to actTimeout"
    assert rr.chain.sent == [], "nothing may be anchored without a receipt"
    assert h.recorded(rr) == [], "nothing may be recorded without a receipt"


def test_run_survives_a_missing_receipt():
    rr = _runner_without_a_receipt()
    rr.step = lambda: "no move recorded; waiting for the timeout" if rr.play_turn() is False else "acted"
    r.Runner.run(rr, max_steps=2)  # must return, not raise


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise r.__dict__.get("_HTTPError", RuntimeError)(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class DriftTee:
    """A signature over a different pair: canonicalisation drift, systematic, must still stop."""
    address = "0x" + "22" * 20

    def sign_receipt(self, req_hash, resp_hash):
        raise RuntimeError("ReceiptTee: the enclave signed a different pair than we are anchoring.")


def test_a_canonicalisation_drift_still_stops_the_run():
    """Only a MISSING receipt degrades to a lost turn; a wrong one is a bug that must surface."""
    import pytest
    rr = h.make_runner([r.MockModel._fmt(h.CALL, h.NONE, "call")])
    rr.tee = DriftTee()
    with pytest.raises(RuntimeError, match="different pair"):
        rr.play_turn()
    assert rr.chain.sent == []


def test_signature_fetch_retries_a_transient_failure(monkeypatch):
    """One 503 from the provider's signature endpoint must not cost the turn."""
    import requests

    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return _Resp(503) if len(calls) == 1 else _Resp(200, {"text": "a:b", "signature": "0x00"})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(r.teeml_registry, "get_service", lambda p: {"url": "https://provider.example"})
    monkeypatch.setattr(r.time, "sleep", lambda s: None)
    m = object.__new__(r.ZeroGModel)
    m.model, m.provider_address = "glm-5.3-flash", "0x" + "33" * 20
    assert m._fetch_signature("key-1") == {"text": "a:b", "signature": "0x00"}
    assert len(calls) == 2, f"expected one retry after the 503, saw {len(calls)} attempt(s)"
