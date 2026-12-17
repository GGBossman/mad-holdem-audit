"""A turn the inference provider will not answer is a lost turn, not a lost game.

Live 45-hand run at 789bdd2 (measurements/live45-attempt5-2026-12-14.log): hand 38, the 0G router
answered HTTP 429 `model_overloaded` eight times in a row; ZeroGModel raised RuntimeError and
play_turn/step/run let it end the table with seven hands to go. Same class as REG-RENDER-1 and the
missing-receipt crash: the permissionless actTimeout decides the turn and the game continues.
"""
from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import runner as r  # noqa: E402
import test_runner_never_rewrites_a_move as h  # noqa: E402


class _Overloaded:
    name = "mock/overloaded"
    reasoning_effort = ""

    def __init__(self, exc):
        self.exc, self.calls = exc, 0

    def respond(self, request):
        self.calls += 1
        raise self.exc


def _runner(exc):
    rr = h.make_runner([r.MockModel._fmt(h.CALL, h.NONE, "call")])
    rr.model = _Overloaded(exc)
    return rr


def _unavailable():
    cls = getattr(r, "ProviderUnavailable", RuntimeError)
    return cls("0G router refused the call after 8 attempts: HTTP 429 model_overloaded")


def test_an_overloaded_provider_loses_the_turn_not_the_game():
    rr = _runner(_unavailable())
    assert rr.play_turn() is False
    assert rr.chain.sent == [] and h.recorded(rr) == []


def test_the_abandoned_turn_is_not_retried_every_step():
    rr = _runner(_unavailable())
    for _ in range(5):
        rr.play_turn()
    assert rr.model.calls == 1, f"{rr.model.calls} calls for one abandoned turn"


def test_a_configuration_fault_still_stops_the_run():
    """No API key is the operator's bug, not a transient: it must surface, not time out."""
    rr = _runner(SystemExit("ZeroGModel: no 0G API key"))
    with pytest.raises(SystemExit):
        rr.play_turn()


def test_the_adapter_raises_the_transient_class(monkeypatch):
    """ZeroGModel's give-up error is ProviderUnavailable, so the runner can tell it apart."""
    import requests

    class _R:
        status_code, text, headers = 429, '{"error":{"code":"model_overloaded"}}', {}

    monkeypatch.setattr(requests, "post", lambda *a, **k: _R())
    monkeypatch.setattr(r.time, "sleep", lambda s: None)
    import time as _time
    monkeypatch.setattr(_time, "sleep", lambda s: None)
    m = object.__new__(r.ZeroGModel)
    m._key, m.model, m.provider_address, m.provider_identity = "k", "glm-5.3-flash", "", ""
    with pytest.raises(getattr(r, "ProviderUnavailable", type("Missing", (Exception,), {}))):
        m.respond({"request": b"{}"})
