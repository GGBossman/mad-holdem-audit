#!/usr/bin/env python3
"""GP-04 — poker rules conformance.

The suite a poker player would write, not a coder: min-raise, short all-in without reopening,
side pots layered by contribution with the uncalled bet returned, odd chips clockwise from the
button, heads-up order (button posts SB, acts first preflop, last postflop), the bet menu clamped up
to the minimum legal size, the big blind's option, and a 7-card evaluator checked against 500
vectors produced by an independent implementation and cross-checked with `treys`.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _forge import report, run  # noqa: E402


def main() -> int:
    codes = [
        run("tests/contracts/PromptTableRules.t.sol"),
        run("tests/contracts/HandEval.t.sol"),
    ]
    return report("GP-04 nlhe conformance", codes)


if __name__ == "__main__":
    sys.exit(main())
