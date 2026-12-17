"""The live lane's default output cap is 2500, and deploy commits exactly that.

docs/TOKEN-BUDGET-AB.md (2026-12-14) measured the 1500 cap truncating 3 of 20 hard states
(A1 answered 16/20, one 2,370-token rescue at 2500) while the 2500 arm answered 20/20. The cap
lives in the signed request body and in the table's PARAMS_HASH, so both the runner's default
and deploy.py's params must agree, and the hash must be keccak over the canonical JSON of that
exact dict.

Historical vectors elsewhere (tests/test_encoder_*, tests/fixtures/*) pin 1500 on purpose: they
are recorded bytes of past calls, not the live default, and must not move.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from eth_utils import keccak  # noqa: E402

import canon  # noqa: E402
import deploy  # noqa: E402
import runner  # noqa: E402

LIVE_PARAMS = {"max_tokens": 2500, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}


def test_runner_model_params_default_cap_is_2500():
    assert runner.ModelParams(name="glm-5.3-flash").max_tokens == 2500


def test_deploy_default_params_are_the_measured_2500_cap():
    assert deploy.DEFAULT_PARAMS == LIVE_PARAMS


def test_deploy_default_params_hash_is_keccak_of_the_canonical_2500_bytes():
    expected = keccak(canon.canonical_json_bytes(LIVE_PARAMS))
    assert deploy.params_hash_for() == expected
    # The main() path must use the same function on the same dict, not a second literal.
    assert deploy.params_hash_for(dict(deploy.DEFAULT_PARAMS)) == expected


def test_the_cap_is_visible_in_params_hash():
    """A table deployed with 1500 and one with 2500 must not share a PARAMS_HASH."""
    old = dict(LIVE_PARAMS, max_tokens=1500)
    assert deploy.params_hash_for(old) != deploy.params_hash_for()
